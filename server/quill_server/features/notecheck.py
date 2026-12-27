"""Private review hints from text alone. No model calls, storage or cross-call cache."""
from __future__ import annotations

import hashlib
import json
import re
from collections import Counter, defaultdict
from datetime import date
from decimal import Decimal
from typing import NamedTuple

from . import _note_claims as claims
from . import _note_events as events
from ._note_repair import split_owner
from ._note_turns import (_CHAT, _YES, accepting, action_text, close, commitment_sentences, delivery, low_priority,
                          matches, owner_evidence, rejected, settled)
from ._note_values import _QUANTITY, Day, Number, join_numbers, nearby_months, ordinals, read, scaled_keys
from ._text import CLOCK_PATTERN, STOPWORDS, parse_clock

_LINK = re.compile(rf'\[({CLOCK_PATTERN}(?:\s*,\s*{CLOCK_PATTERN})*)\]')
_TASK = re.compile(r'^[-*+]\s+\[[ xX]\]\s+(.+)$')
_DUE = re.compile(r'\(\s*due:?\s*(\d{4}-\d\d-\d\d)\s*\)', re.I)
_COMMIT = re.compile(r"\b(?:(?:i|we)(?: will|['’]ll)|we agreed|can you)\b", re.I)
_SELF = re.compile(r"\bi(?: will|['’]ll| can['’]t| cannot)\b", re.I)
_REVISION = re.compile(r'\b(?:(?:move[sd]?|change[sd]?|cut|raised?|reduced?|push(?:ed)?) (?:\w+ ){0,4}to|'
                       r'(?:is|are) now|make (?:it|that)|rather than|instead of|not .{1,36}? but|, not)\b', re.I)
_CORRECTION = re.compile(r"\b(?:actually|instead|let['’]s say|make (?:it|that)|correction|correct that|sorry|"
                         r"was wrong|^no[,.:]|now[,.:])", re.I)
_HISTORY = re.compile(r'\b(?:earlier|before|was|were|not|rather than|originally|previously)\b', re.I)
_LOWER_BOUND = re.compile(r"\b(?:(?<!day )after|(?:once .{0,35}|when .{0,35})past|"
                          r"(?:cannot|can not|not|never|no|\w+n['’]t)(?:\s+\w+){0,6}\s+"
                          r"(?:before|until|(?:earlier|sooner)\s+than))\b", re.I)
_PAST = re.compile(r'\b(?:old|first(?! of)|initial|earlier|original(?:ly)?|propos(?:al|ed)|declined|refused|'
                   r'ruled out|rejected|previous(?:ly)?|instead of|was not|not approved|against|no signing)\b', re.I)
_NONE = re.compile(r'^(?:[^:]{1,60}:\s*)?(?:none\b|nothing (?:was )?(?:stated|noted|assigned)|'
                   r'(?:there (?:are|were) )?no (?:open |new |further )?(?:questions|tasks|actions|action items|decisions|issues|updates|next steps)\b)|'
                   r'\b(?:not (?:stated|mentioned|recorded)|do not exist)\.?$', re.I)
_TENTATIVE = re.compile(r'\b(?:maybe|perhaps|what about|how about|could we|possibly)\b|\?', re.I)
_AGREED = re.compile(r'\b(?:it is$|agreed|settled|final|confirmed|deal|go with|then$|yes$|works(?: for me)?$|sounds good|is fine$)\b|'
                     r"^(?:yes|yep|ok(?:ay)?|fine|sure|great|perfect|done|that works|let[’']s do (?:it|that))\b", re.I)
_WORD = re.compile(r'\w+')
_ROLE = re.compile(r'^(?:team lead|manager|director|dr\.?|professor) +')


def _links(line):
    times = (parse_clock(t) for group in _LINK.findall(line) for t in group.split(','))
    return _LINK.sub(' ', line).strip(), list(dict.fromkeys(times))


def review_keys(markdown, warnings, segments):
    """Identify the exact claim, warning and speech shown together, not a mutable line number."""
    by_time = defaultdict(list)
    for i, segment in enumerate(segments):
        by_time[segment['start_ms'] // 1000 * 1000].append(i)
    issues = defaultdict(list)
    for warning in warnings:
        if 'line' in warning:
            issues[warning['line']].append({k: v for k, v in warning.items() if k != 'line'})
    lines = markdown.split('\n')
    counts = Counter(lines)
    keys = {}
    for line, group in issues.items():
        if not 1 <= line <= len(lines):
            continue
        words = lines[line - 1]
        _, times = _links(words)
        times.extend(w['at_ms'] // 1000 * 1000 for w in group if 'at_ms' in w)
        indices = {j for t in times for i in by_time[t] for j in range(i, min(i + 3, len(segments)))}
        evidence = [(s['speaker'], s['start_ms'], s['text']) for i in sorted(indices) for s in [segments[i]]]
        # Don't silently transfer a check to a duplicate if one copy disappears.
        identity = [words, line if counts[words] > 1 else None, group, evidence]
        keys[str(line)] = hashlib.sha256(json.dumps(identity, sort_keys=True).encode()).hexdigest()
    return keys


def _terms(text):
    return {w for w in _WORD.findall(text.casefold()) if len(w) > 2 and w not in STOPWORDS}


class Facts(NamedTuple):
    numbers: list[Number]
    days: list[Day]
    values: set[str]
    terms: set[str]
    spoken: str


def scan(text, base):
    words = _WORD.findall(text.casefold())
    tokens = set(words)
    nums, days = read(text, base, tokens)
    terms = {w for w in tokens if len(w) > 2 and w not in STOPWORDS}
    return Facts(nums, days, {key for n in nums for key in n.readings}, terms, ' '.join(words))


def _dates(days):
    return {d.when for d in days if d.when}


def _deadline(days, base):
    """Never select a convenient one of several deadlines."""
    useful = [d for d in days if d.when or d.problem]
    if not useful:
        return None, ''
    if problem := next((d.problem for d in useful if d.problem), None):
        return None, problem
    explicit = _dates(d for d in useful if d.weekday is None)
    weekdays = {d.weekday for d in useful if d.weekday is not None}
    if not explicit and len(useful) > 1 and len({d.words.lower() for d in useful}) == 1:
        return None, 'ambiguous'  # repeated weekday or recurring task
    partial = [d.ordinal for d in days if d.ordinal]
    if partial:
        if len(partial) != 1 or len(useful) != 1 or not weekdays:
            return None, 'ambiguous'
        try:
            explicit.add(base.replace(day=partial[0]))
        except ValueError:
            return None, 'invalid'
    if len(explicit) == 1 and weekdays:
        when, = explicit
        if weekdays != {when.weekday()}:
            return None, 'disagree'
    elif len(_dates(useful)) > 1:
        return None, 'several'
    else:
        when = useful[0].when
    return (None, 'past') if when < base else (when, '')


def _action_words(part):
    return part.terms - {w for d in part.days for w in _terms(d.words)}


def _ends_with_day(sentence, days, due, base):
    if _deadline(days, base)[0] != due or any(d.weekday == base.weekday() for d in days):
        return False
    prefix, _, suffix = sentence.partition(days[0].words)
    # Allow two descriptions of one day, not a day inside a noun phrase.
    for day in days[1:]:
        gap, _, suffix = suffix.partition(day.words)
        if gap.strip(' ,'):
            return False
    if suffix.strip(' .,?!;') or re.search(r'\b(?:from|since|until|between|prior to|as of)\s*$', prefix, re.I):
        return False
    if re.search(r'\b(?:invite|invitation|book|schedule|reserve|arrange)\b', prefix, re.I):
        return bool(re.search(r'\bby\s*$', prefix, re.I))
    return True


_RESULTS = {'send': 'sent', 'pay': 'paid', 'write': 'written', 'make': 'made', 'build': 'built',
            'do': 'done', 'give': 'given', 'buy': 'bought', 'take': 'taken', 'run': 'run', 'set': 'set'}


def _result_matches(action, verb, objects):
    """A promised result can name the task's verb after its object."""
    match = re.fullmatch(r'have (.+?) (\w+) by', action.strip(), re.I)
    if match:
        result = match[2].casefold()
        regular = verb.removesuffix('e') + 'ed'
        if re.search(r'[^aeiou]y$', verb):
            regular = verb[:-1] + 'ied'
        if result != _RESULTS.get(verb, regular) and not (
                re.search(r'[aeiou][bdgmnprt]$', verb) and result == verb + verb[-1] + 'ed'):
            return False
    elif verb in {'return', 'send', 'give', 'deliver', 'mail', 'email'}:
        match = re.fullmatch(r'get (.+?) back to you(?: by| on)?', action.strip(), re.I)
    return bool(match and objects and _terms(match[1]) == objects)


def _promised(owner, linked, segments, facts, written, due, base, lookup, solo):
    name = _ROLE.sub('', owner.casefold())
    task = _action_words(written) - {'due'}
    if not task or not linked:
        return False
    verb = written.spoken.partition(' ')[0]
    for request, answer, dictated in commitment_sentences(name, linked, segments, facts, task, solo):
        if dictated and answer.casefold().partition(' ')[0] != verb:
            continue
        dated = False
        for words, reply in ((request, False), (answer, bool(request))):
            if not words:
                continue
            sentence = action_text(words)
            part = lookup(sentence)
            action = sentence.partition(part.days[0].words)[0] if part.days else sentence
            if re.search(r'\b(?:and|because|which|whose|where|due to|from (?!me\b))\b', action, re.I):
                break
            if part.days:
                if not _ends_with_day(sentence, part.days, due, base):
                    break
                dated = True
                if not dictated and _result_matches(action, verb, task - {verb, 'back'}):
                    continue
            subject = _action_words(part)
            pronoun = re.search(r'\b(?:it|them|this|that|those)\b', sentence, re.I)
            if reply and re.match(r'have\b', action, re.I) and 'ready' in subject:
                subject.remove('ready')
                if subject and subject == task - {verb}:
                    continue
            if delivery(words) and subject and subject == task - {verb}:
                if reply or verb in {'send', 'mail', 'email', 'deliver', 'provide', 'share', 'return'}:
                    continue
            # An assent may omit the whole task. A pronoun can stand in for
            # the object, but a different verb or object is a new promise.
            if (reply and not subject) or (pronoun and subject == {verb}):
                continue
            if task != subject and not (len(subject) >= 2 and subject < task):
                break
        else:
            if dated:
                return True
    return False


def _owner_issue(owner, roster, initials, linked, segments, speech, facts, terms):
    if not owner:
        return True, None
    name = _ROLE.sub('', owner.casefold())
    # A short label and its one expanded form can refer to the same
    # speaker. Still require the expanded label on the cited promise.
    if initials[name] > 1 and not (initials[name] == 2 and name in roster and len(linked) == 1
                                  and segments[min(linked)]['speaker'].casefold().startswith(name + ' ')):
        return True, None
    source = segments[next(iter(linked))] if len(linked) == 1 else None
    issue, i = owner_evidence(name, linked, segments, facts, terms)
    if issue is not None:
        return issue, segments[i]
    if name in roster or initials[name] == 1:
        return False, None
    # In a solo dictation one first-name label isn't a participant list.
    if (len(roster) == 1 and ' ' not in next(iter(roster)) and ' ' not in name and source
            and not _COMMIT.search(source['text']) and not _SELF.search(source['text'])):
        return False, None
    return ' ' + ' '.join(_WORD.findall(name)) + ' ' not in speech, None


def _missing_date(written, said, partial, months=()):
    names = {d.words.casefold() for d in said}
    actual = _dates(said)
    weekdays = {d.weekday() for d in actual}
    for day in written:
        if day.ordinal and (day.ordinal in partial or any(d.ordinal == day.ordinal for d in said)
                            or any(d.day == day.ordinal for d in actual)):
            continue
        if day.words.casefold() in names or day.weekday in weekdays or day.when in actual:
            continue
        if (day.when and day.when.day in partial and len(months) == 1 and day.when.month not in months
                and not re.fullmatch(r'\d{4}-\d\d-\d\d', day.words)):
            return day.words
        if day.when and day.when.day in partial and (any(d.ordinal == day.when.day for d in said)
                                                    or not any(d.month == day.when.month for d in actual)):
            continue
        if not day.when and not day.problem and any(name.startswith(day.words.casefold() + ' ') for name in names):
            continue
        return day.words
    return ''


def _evidence(segment):
    text = segment['text']
    return dict(at_ms=segment['start_ms'], speaker=segment['speaker'], quote='' if claims.instructions(text) else text[:300])


def _old_days(segments, facts, questions):
    """Index explicit replacements, including a later denial of the old day number."""
    retired = {}
    previous = defaultdict(list)
    for i, f in enumerate(facts):
        if not f.days or i in questions:
            continue
        text = segments[i]['text']
        change = _REVISION.search(text) or _CORRECTION.search(text)
        if change and i and facts[i-1].days and _dates(f.days) - _dates(facts[i-1].days):
            retired[i-1] = i
        end = 0
        for day in f.days:
            key = day.ordinal or (day.when and day.when.day)
            if not key:
                continue
            start = text.find(day.words, end)
            end = start + len(day.words)
            before = text[max(0, start-20):start].rstrip().lower()
            if before.endswith(('not', 'instead of', 'rather than')):
                for j in previous.pop(key, []):
                    if i != j and (change or i-j <= 3):
                        retired[j] = i
            else:
                previous[key].append(i)
    return retired


def _agreement(text):
    return (_AGREED.search(text.strip(' .!')) and not _TENTATIVE.search(text)
            and not re.search(r"\b(?:no|not|never|if|unless|but|\w+n['’]t)\b", text, re.I))


def _offer_topic(fact):
    return claims.subject(fact) - {'try', 'better', 'maybe', 'perhaps', 'let', 'use', 'need', 'order', 'want',
                                  'prefer', 'suggest', 'propose', 'less', 'fewer', 'keep', 'raise', 'lower',
                                  'rather', 'work', 'might', 'easier', 'sounds', 'just', 'stick',
                                  'confirmed', 'final', 'settled', 'deal', 'correction', 'great', 'perfect', 'sure', 'yep', 'done'}


class Offer(NamedTuple):
    number: Number
    earlier: dict | None = None
    mixed: bool = False
    confirmed: bool = False


class Replacements(NamedTuple):
    retired: set[int]
    offers: dict[int, Offer]
    targeted: set[int]


class Move(NamedTuple):
    before: Number | Day
    after: Number | Day
    proposal: int
    answer: int
    quote: dict
    question: str
    context: str

    def matches(self, source, written):
        value = _single(written, self.before)
        if not value or not _same(self.before, value):
            return False
        if not (topic := _offer_topic(written)):
            return True
        if _scheduled(self.before):
            return events.topic_of(source).matches(events.topic_of(written))
        return not _offer_topic(source) or bool(_offer_topic(source) & topic)


def _scheduled(value):
    return isinstance(value, Day) or ':' in value.key


def _single(f, prior=None):
    """Interpret a short answer in the units of a single preceding claim."""
    if len(f.numbers) + len(f.days) != 1 or prior and bool(f.days) != isinstance(prior, Day):
        return None
    if f.days:
        day, = f.days
        return day if day.when or day.ordinal else None
    n, = f.numbers
    if n.words.lower().endswith(('%', 'percent', 'per cent')):
        return None
    clock = next(events.clocks(f, shorthand=bool(prior and _scheduled(prior))), None)
    if not prior or _scheduled(prior):
        return clock if prior else clock or n
    if clock or n.currency and n.currency != (prior.currency or prior.display[:1]):
        return None
    return n._replace(currency=prior.currency) if prior.currency else n


def _same(before, after):
    return not set(events._keys(before, spoken=True)).isdisjoint(events._keys(after, spoken=False))


def _reports_change(source, written, value):
    """Only the old value is retired in 'up/down from X to Y'."""
    if len(written.numbers) != 2 or not written.numbers[0].endpoint:
        return False
    old, new = written.numbers
    return any(a.endpoint and not b.endpoint and value in a.readings and _same(a, old) and _same(b, new)
               for a, b in zip(source.numbers, source.numbers[1:]))


_UNIT = re.compile(r'\s+(minute|hour|day|week)s?\b', re.I)
_NEXT_WORD = re.compile(r'\s+(\w+)')


def _duration(text, value, end=None):
    if isinstance(value, Number) and not value.currency and re.fullmatch(r'\d{1,9}(?:\.\d{1,6})?', value.key):
        unit = _UNIT.match(text, end) if end is not None else _UNIT.match(text.partition(value.words)[2])
        if unit:
            return unit[0], Decimal(value.key) * {'minute': 1, 'hour': 60, 'day': 1440, 'week': 10080}[unit[1].lower()]


def _typed_values(text, fact, *, spoken=False, shorthand=False, price=False):
    for day in fact.days:
        if day.when or day.ordinal or day.weekday is not None:
            yield 'weekday' if day.weekday is not None else 'date', events._keys(day, spoken)
    clocks = {n.words: n for n in events.clocks(fact, shorthand=shorthand)}
    topic = _offer_topic(fact) if price else set()
    end = 0
    for n in fact.numbers:
        # Equal numbers in the same line can have different units.
        start = text.find(n.words, end)
        if start < 0:
            continue
        end = start + len(n.words)
        word = n.words.lower()
        if (word.endswith(('%', 'percent', 'per cent')) or word in ('twice', 'quarter')
                or word == 'one' and not n.display and not n.alternatives):
            continue
        if span := _duration(text, n, end):
            yield 'duration', (span[1],)
        elif price and n.alternatives and ':' in n.key and not re.search(r'\bat\b', fact.spoken):
            yield 'bare', n.keys(source=spoken)
        elif n.words in clocks:
            yield 'clock', clocks[n.words].keys(source=spoken)
        else:
            kind = 'money' if n.currency or n.display.startswith(('$', '£', '€')) else 'count'
            if price and kind == 'count':
                # Keep named quantities separate: “50 tickets” but not “50 works”.
                after = _NEXT_WORD.match(text, end)
                word = after[1].casefold() if after else ''
                if not (_QUANTITY.fullmatch(word) or word.endswith('s') and word in topic):
                    kind = 'bare'
            yield kind, n.keys(source=spoken)


def _values(body, written):
    values = defaultdict(set)
    for kind, keys in _typed_values(body, written):
        values[kind].update(keys)
    if 'money' in values:
        values['bare'] = values['money'].union(values.get('count', ()))
    return values


def _different(written, text, fact):
    values = _typed_values(text, fact, spoken=True, shorthand='clock' in written, price='money' in written)
    return any(kind in written and written[kind].isdisjoint(keys) for kind, keys in values)


def _following(body, written, times, index, rows, lookup, task, hidden):
    """One window per line. Index the original transcript, not the checker's joined speech."""
    values = _values(body, written)
    if not (values or task):
        return
    cited = set(times)
    for group in (index[t] for t in times if t in index):
        # A link has only second precision. Prefer the speaker who said the
        # line's value, otherwise start after the whole cited moment.
        i = group[-1]
        for j in group[:-1]:
            text = rows[j]['text']
            if any(kind in values and not values[kind].isdisjoint(keys)
                   for kind, keys in _typed_values(text, lookup(text), spoken=True)):
                i = j
                break
        spans, show, awaiting = [], False, task
        for j, row in enumerate(rows[i+1:i+3], i+1):
            if j in hidden:
                spans.append(None)
                continue
            text = row['text']
            reply = lookup(text)
            changed = _different(values, text, reply)
            if j <= group[-1] or row['start_ms'] // 1000 * 1000 not in cited:
                show |= changed
                if awaiting and row['speaker'] != rows[i]['speaker']:
                    awaiting = False
                    show |= not _assent(text, _single(reply), written.terms, task=written)
            part = text if len(text) <= 160 else next((s for s in claims._END.split(text)
                         if not changed or _different(values, s, lookup(s))), text)
            start = text.index(part)
            spans.append([start, start + len(part)])
        if show:
            return dict(source=i, spans=spans)


def _assent(text, echo, topic, *, task=None):
    """Require the entire reply to be an echo or a short affirmation."""
    if '?' in text or len(text) > 120 or len(text.split()) > 10:
        return False
    if task:
        if action_text(text).strip(' .!').casefold() == task.spoken:
            return True
        if echo and not any(_same(v, echo) for v in (*task.days, *task.numbers)):
            return False
    if echo:
        text = ' '.join(w for w in text.replace(echo.words, '', 1).lower().split() if w.strip(' ,.!') not in topic)
    rest = text.strip(' ,.!').casefold().removesuffix(' for me')
    if not rest:
        return bool(echo)
    return all(_YES.fullmatch(part) or echo and _AGREED.fullmatch(part) or
               task and re.fullmatch(r"thanks|thank you|i(?: will|['’]ll)(?: do it)?", part) or
               re.fullmatch(r'ye[ap]|yeah|yup|sure thing|all ?right|will do|done|deal|definitely|works|(?:is )?good', part)
               for part in re.split(r'\s*[,!.]+\s*', rest))


def _counters(parts, segments, lookup, base):
    """Read the last clause of a nearby question, then check who answered it."""
    rows = [s for _, s, _ in parts]
    moves, aside, withheld = {}, set(), {}
    for i, (start, source, old) in enumerate(parts[:-1]):
        other = rows[i+1]['speaker']
        if i in aside or not other or not source['speaker'] or source['speaker'] == other:
            continue
        before = _single(old)
        if not before or claims.unsafe(source['text'], paired=True) or not close(rows, i, i+1):
            continue
        j = i+1
        while (close(rows, i, j+1) and parts[j+1][0] <= start+3 and rows[j+1]['speaker'] == other
               and '?' not in rows[j]['text']):
            j += 1
        k = j+1
        reply_turn = parts[i+1][0]
        text = rows[j]['text'].strip()
        if text.endswith('?'):
            text = re.split(r'(?<!\d)[,:;—–]|[,:;—–](?!\d| \d{4}\b)', text)[-1].strip()
        elif (_scheduled(before) or not claims.OBJECTION.search(rows[i+1]['text'])
              or accepting(segments[reply_turn]['text'])):
            continue
        elif parts[j][0] == reply_turn and not lookup(segments[reply_turn]['text']).values - old.values:
            withheld[i] = reply_turn  # one reply without a counteroffer, even across sentences
            continue
        fact = lookup(text)
        if not (fact.days or fact.numbers) or claims.instructions(rows[j]['text']) or k < len(parts) and parts[k][0] == parts[j][0]:
            continue
        after = _single(fact, before)
        topic = _offer_topic(old)
        span, proposed = _duration(source['text'], before), _duration(text, after)
        if span and proposed:
            topic.discard(span[0].strip().lower())
            topic.add(proposed[0].strip().lower())
        if (not after or _same(before, after) or span and proposed and span[1] == proposed[1]
                or len(text.split()) > 9 or _offer_topic(fact) - topic
                or events.topic_of(fact).roles - events.topic_of(old).roles or claims.unsafe(text, paired=True)
                or re.search(r'\b(?:who|what|when|where|why|which|how)\b(?! about\b)', text, re.I)):
            if text.endswith('?') and not _REVISION.search(text):
                aside.update(range(i+1, k))  # not an independent correction either
            continue
        if isinstance(after, Day) and after.when and after.when < base:
            continue
        if not re.match(r'^(?:maybe|perhaps)\b', text, re.I):
            aside.update(range(i+1, k))
            if not _scheduled(before):
                withheld[i] = None
        if not close(rows, j, k):
            continue
        stamp = parts[k][0]
        reply = segments[stamp]
        answer = lookup(reply['text'])
        echo = _single(answer, after)
        if echo and _same(after, echo):
            aside.add(k)
        elif answer.numbers or answer.days:
            continue
        if reply['speaker'] != source['speaker'] or not _assent(reply['text'], echo, topic):
            continue
        if proposed and echo and not _duration(reply['text'], echo):
            echo = None  # retain the unit in the question rather than quoting a bare number
        label = before.words + (span[0] if span and proposed else '')
        context = source['text'].replace(label, '…', 1).strip(' .,;:!')
        quote = reply if echo else dict(rows[j], text=f'[{context}] {text}')
        moves[i] = Move(before, echo or after, parts[j][0], stamp, quote, text, context)
        aside.update(range(i+1, k+1))
        withheld.pop(i, None)
    return moves, aside, withheld


def _replacements(parts, gone, reports, moves, withheld):
    """Pair a counteroffer with its source, not every number in the vicinity."""
    segments = [s for _, s, _ in parts]
    facts = [f for _, _, f in parts]
    retired, offers, targeted = set(reports), {}, {parts[p][0] for p in reports}
    retired.update(withheld)
    for i, target in withheld.items():
        if target is not None:
            gone[parts[i][0]].update(dict.fromkeys(facts[i].values, target))
    for j, later in enumerate(facts):
        if not j or not later.numbers or j in offers or j in retired or j in moves:
            continue
        text = segments[j]['text']
        denied = claims.denied(text, later.numbers)
        active = [n for n in later.numbers if n.key not in denied]
        if len(active) != 1 or any(':' in k for k in active[0].readings):
            continue  # not a single replacement, or a clock tracked with its event
        new, = active
        topic = _offer_topic(later)
        correction = _CORRECTION.search(text) or _REVISION.search(text) or _agreement(text)
        uncertain = _TENTATIVE.search(text)
        # Questions are resolved by the speaker-aware exchange above, never by adjacency alone.
        confirmed = False
        if '?' not in text and close(segments, j, j+1) and _agreement(segments[j+1]['text']):
            reply = facts[j+1]
            if reply.numbers:
                confirmed = len(reply.numbers) == 1 and new.key in reply.values
            else:
                confirmed = not (named := _offer_topic(reply)) or bool(named & topic)
        if not (correction or uncertain or confirmed):
            continue
        for i in range(j - 1, max(-1, j - 4), -1):
            old = facts[i]
            if not old.numbers:
                continue
            if i in retired or len(old.numbers) != 1 or not close(segments, i, j) or old.numbers[0].key in new.readings:
                break
            prior = old.numbers[0]
            prior_topic = _offer_topic(old)
            shared = prior_topic & topic
            repeated = prior.key in later.values
            if not shared and not repeated and (i != j-1 or topic and prior_topic):
                continue  # a nearer price for a different subject
            if denied and prior.key not in denied:
                continue
            if any(':' in k for k in prior.readings) or (prior.currency and new.currency and prior.currency != new.currency):
                break
            # Don't retire an unrelated topic on the strength of a bare 'actually'.
            if not (prior.display or i in offers or confirmed or shared):
                break
            if not (shared or confirmed or repeated or not topic
                    or re.match(r"^(?:let['’]s say|make (?:it|that)|correction|no[,.:])", text, re.I)):
                break
            retired.add(i)
            if confirmed or not uncertain:
                gone[parts[i][0]].update(dict.fromkeys(prior.readings, parts[j][0]))
                targeted.add(parts[j][0])
            if confirmed and facts[j+1].numbers:
                retired.add(j)
                offers[j+1] = Offer(facts[j+1].numbers[0], confirmed=True)
            else:
                earlier = _evidence(segments[i]) if uncertain and not confirmed else None
                offers[j] = Offer(new, earlier, repeated, confirmed)
            break
    return Replacements(retired, offers, targeted)


OMISSION_PAGE_SIZE = 12


def omission_page(items, offset=0, limit=OMISSION_PAGE_SIZE):
    return items[offset:offset + limit]


def _omissions(rows, parts, used, mentioned, terms, digest, base, refused, schedule, obsolete, replacements,
               rejected_parts, reports, moves, lookup, limit):
    """Rank before truncating. Repeated mentions and a digest of the same fact get one entry."""
    buckets = [[], [], [], [], []]
    seen, covered = set(), set()
    by_time, turns = {}, defaultdict(list)
    retired, offers, targeted = replacements
    slots, blocked = events.slots(parts, base, moves)
    retired.update(blocked)
    dropped = {k for k, row in enumerate(rows) if claims.discarded(next(
        (s['text'] for s in rows[k+1:k+3] if s['speaker'] == row['speaker']), ''))}
    denied = [claims.denied(s['text'], f.numbers) for _, s, f in parts]
    # A bare rejection applies to the last proposition. A named or repeated
    # value can disambiguate earlier propositions at the same timestamp.
    for i, (k, segment, f) in enumerate(parts):
        if i in reports:
            continue
        text = segment['text']
        whole = rows[k]['text']
        if k in dropped and not (claims.discarded(text) or claims.instructions(whole)):
            retired.discard(i)  # show the original quote, but never let the reader add it
            continue
        denied[i].update(f.values.intersection(obsolete.get(k, ())))
        if (claims.discarded(text) or claims.instructions(whole)
                or (i in rejected_parts and parts[rejected_parts[i]][0] not in targeted)
                or (k in refused and text == whole and refused[k] not in targeted)):
            retired.add(i)
        elif (f.numbers or f.days) and not denied[i]:
            turns[k].append((text, f))
        if i in blocked:
            continue
        withdrawn = f.values if i in retired else denied[i]
        if withdrawn:
            for j in range(max(0, i-3), i):
                prior = parts[j][2]
                common = withdrawn & prior.values
                if common and (claims.subject(f) & claims.subject(prior) or not claims.subject(f)
                               or not claims.subject(prior) or re.search(r'\bwithdrew\b', text, re.I)):
                    denied[j].update(common)

    def present(n, topic):
        return any(not topic or not noted or topic & noted for key in n.keys(source=True)
                   for noted in mentioned.get(key, ()))

    def order_series(k, j):
        # A run of evenly stepped inventory commands isn't a correction.
        # Require a third matching turn; a pair alone is still in doubt.
        for start in range(max(0, j-2), min(k+1, len(rows)-2)):
            group = rows[start:start+3]
            if any(r['speaker'] != rows[k]['speaker'] for r in group):
                continue
            orders = [m for r in group if (m := re.fullmatch(
                r'(order|pack|ship|send) (\d{1,9}) (\w+)[.!]?', r['text'].casefold()))]
            if len(orders) == 3 and len({(m[1], m[3]) for m in orders}) == 1:
                a, b, c = (int(m[2]) for m in orders)
                if b - a == c - b != 0:
                    return True
        return False

    def contested(k, text):
        # Compare the quote, not every fact that happened to share its timestamp.
        fact = lookup(text)
        values, topic = _values(text, fact), _offer_topic(fact)
        for j in range(k+1, min(k+3, len(rows))):
            for words, later in turns[j]:
                if not values or not _different(values, words, later):
                    continue
                other = _offer_topic(later)
                # A speaker listing bare quantities or echoing another topic isn't revising a named item.
                inventory = 'count' in values and text.startswith(fact.numbers[0].words)
                if rows[j]['speaker'] == rows[k]['speaker'] and (
                        not topic & other or inventory or 'count' in values and order_series(k, j)):
                    continue
                if not events.topic_of(later).additional and (other <= topic or topic <= other):
                    return True
        return False

    def add(k, rank, key, segment, kind, detail, said='', *, confirmed=False, **extra):
        text = segment['text']
        # Judge the quoted sentence, not its turn. A weather aside doesn't
        # turn a price or a promise into small talk.
        if low_priority(text) and not claims.duty(text) and not any(
                n.currency or n.display.startswith(('$', '£', '€')) for n in lookup(text).numbers):
            rank = 4
            if kind == 'number' and _CHAT.search(text):
                extra['no_add'] = True
        if key not in seen:
            seen.add(key)
            covered.add(segment['start_ms'] // 1000 * 1000)
            if limit is None or len(buckets[rank]) < limit:
                item = dict(kind=kind, detail=detail[:180], **_evidence(segment), **extra)
                if k in dropped or claims.unsafe(text, paired=confirmed or extra.get('earlier')) or contested(k, text):
                    item['no_add'] = True
                if said and (confirmed or said != detail or not any(c.isdigit() for c in said)):
                    item['said'] = said
                if said and said not in item['quote']:
                    start = max(0, text.find(said) - 60)
                    item['quote'] = text[start:start + max(300, len(said) + 60)]
                buckets[rank].append(item)

    for i, (k, segment, f) in enumerate(parts):
        stamp = segment['start_ms'] // 1000 * 1000
        topic = claims.subject(f)
        if i in moves and i not in retired:
            covered.add(stamp)
            move = moves[i]
            quote = move.quote
            # An added echo need not name its subject. Only count that exact
            # quotation at its own timestamp, not the same words elsewhere.
            at = quote['start_ms'] // 1000 * 1000
            spoken = quote['text'].removeprefix(f'[{move.context}] ')
            saved = f'{quote["speaker"]}: "{spoken}"'
            if any(s.replace('[', '［').replace(']', '］') in used.get(at, ())
                   for s in (saved, f'[{move.context}] {saved}')):
                continue
            value = move.after
            extra = dict(confirmed=True, context=move.context)
            if _scheduled(value):
                slot = events.Slot(events.topic_of(f), (value,))
                if list(schedule.missing(slot)):
                    add(move.answer, 0, ('deadline', slot), quote, 'deadline', value.words, value.words, **extra)
            elif not present(value, _offer_topic(f)):
                add(move.answer, 0, ('revision', value.key, frozenset(_offer_topic(f))), quote, 'number',
                    value.display or value.key, value.words, **extra)
            continue
        if i in retired or i in offers:
            covered.add(stamp)  # no second Add via a commitment or a digest
            if i not in retired:
                n, earlier, mixed, confirmed = offers[i]
                topic = _offer_topic(f)
                if confirmed and (objection := claims.OBJECTION.search(segment['text'])):
                    rest = segment['text'][objection.end():].lstrip(' ,:;—-')
                    if n.words in rest:
                        segment = dict(segment, text=rest)
                        topic &= _terms(rest)
                    else:
                        mixed = True
                known = present(n, topic)
                if (not known or earlier) and n.key not in denied[i]:
                    if not mixed and not earlier and (confirmed or n.display):
                        segment = claims.corrected_quote(segment)
                    # An explicitly hedged, named alternative remains a quote
                    # of a possibility. A bare figure needs actual assent.
                    tentative = topic and re.match(r'^(?:maybe|perhaps)\b', segment['text'], re.I)
                    add(k, 0, ('revision', n.key, frozenset(topic)), segment, 'number', n.display or n.key, n.words,
                        earlier=earlier, no_add=bool(known or mixed or earlier and not tentative), confirmed=confirmed)
            continue
        text = segment['text']
        if not text or denied[i]:
            covered.add(stamp)
        else:
            by_time[stamp] = k, segment
        commitment = claims.duty(text)
        if not (commitment or f.numbers or f.days):
            continue
        slot = slots.get(i)
        if slot and not denied[i]:
            covered.add(stamp)
            if words := list(schedule.missing(slot)):
                slot.offer(add, k, segment, words)
                continue  # the same quote would add the other facts too
        # An abbreviated correction can inherit the quantity cue without
        # repeating its unit. Keep a mixed quote read-only.
        revised = len(f.numbers) == 2 and f.numbers[0].display and f.numbers[0].key in denied[i]
        times = {n.words for n in events.clocks(f)}
        missing = [n for n in f.numbers if (n.display or revised) and n.key not in denied[i] and n.words not in times
                   and not present(n, claims.topic(text, n, topic))]
        for n in missing:
            display = n.display or n.key
            rank = 0 if display[0] in '$£€' or n.currency or n.alternatives else 2
            add(k, rank, (display, frozenset(topic)), segment, 'number', display, n.words,
                **({'no_add': True} if denied[i] else {}))
        if commitment and not (missing or denied[i] or slot):
            content = _terms(re.split(r'[,.;!?]', text[commitment.end():], maxsplit=1)[0])
            conditional = re.split(r'\b(?:if|unless|before)\b', text[commitment.end():], maxsplit=1, flags=re.I)
            if content and (len(content & terms) * 2 < len(content) or len(conditional) > 1 and _terms(conditional[0]) - terms):
                add(k, 1, ('commitment', segment['speaker'], frozenset(content)), segment, 'commitment', text)
    for line in digest.splitlines():
        body, times = _links(line)
        if not body or not times or not used.keys().isdisjoint(times) or _terms(body) <= terms:
            continue
        source = next((by_time[t] for t in times if t in by_time and t not in covered), None)
        if source:
            add(source[0], 3, ('digest', body.casefold()), source[1], 'digest', body)
    top = [item for group in buckets for item in group][:limit]
    return top, len(seen) - len(top)


def _obsolete(parts, rows, revisions, reports):
    """Index replaced values for both the checker and Add. Never retire a whole turn."""
    gone = defaultdict(dict)
    last, by_value = {}, {}
    for pos, (i, segment, fact) in enumerate(parts):
        text = segment['text']
        if pos in reports:
            asserted = fact.values - claims.denied(text, fact.numbers)
            gone[i].update(dict.fromkeys(asserted, reports[pos]))
            continue
        target = claims.withdrawal(parts, pos)
        if target is not None and target not in reports and parts[target][2].numbers:
            j, _, prior = parts[target]
            old = set(prior.numbers[-1].readings)
            if claims.discarded(text) and fact.values:
                old = prior.values & fact.values
            gone[j].update(dict.fromkeys(old, i))
        if not fact.values:
            continue
        denied = claims.denied(text, fact.numbers)
        # A shorthand denial may repeat the scale only on the last item.
        denied.update(scaled_keys((n for n in fact.numbers if n.key in denied), fact.terms))
        for value in denied:
            gone[i][value] = i
            if value not in by_value:
                continue
            j, prior = by_value[value]
            if (i-j <= 2 and len(prior.numbers) == 1
                    and (not claims.subject(fact) or claims.subject(fact) & claims.subject(prior)
                         or re.match(r'^no[,.!]', text, re.I))):
                gone[j][value] = i
        if claims.instructions(rows[i]['text']):
            gone[i].update(dict.fromkeys(fact.values, i))
            continue
        topic = claims.subject(fact)
        current = fact.values - denied
        by_value.update(dict.fromkeys(current, (i, fact)))
        for word in topic:
            if word in revisions and word in last and _REVISION.search(text):
                j, prior = last[word]
                if (len(prior.numbers) == 1 and current and prior.values.isdisjoint(current)
                        and not any(events.clocks(prior))):
                    gone[j].update(dict.fromkeys(prior.values, i))
            if current:
                last[word] = i, fact
    return gone


def _changed(linked, written, facts, segments, corrections, revisions):
    if not linked or not (written.values or written.days):
        return None
    for i in linked:
        source = facts[i]
        old = written.values & source.values
        days = _dates(written.days) & _dates(source.days)
        if not old and not days:
            continue
        # A bare correction must be close. Farther away require a repeated
        # subject and an explicit change like "the budget was cut to ...".
        subjects = claims.subject(written) & claims.subject(source)
        candidates = set(range(i + 1, min(len(facts), i + 4))) & corrections.keys()
        candidates.update(j for word in subjects for j in revisions.get(word, ()) if j > i)
        for j, text, later in (change for k in sorted(candidates - linked) for change in corrections[k]):
            repeated = subjects & claims.subject(later)
            if j > i + 1 and not repeated:
                continue
            if (old and old <= later.values - claims.denied(text, later.numbers)
                    and not (later.numbers and later.numbers[0].key not in old
                             and re.match(r"(?:let['’]s say|make (?:it|that)|correction)", text, re.I))):
                continue  # the later turn repeats the final value
            if old and later.values - written.values and (later.values - source.values or old - later.values):
                if not (old & later.values or repeated or not claims.subject(later)
                        or re.search(r'\b(?:make (?:it|that)|correction|instead|now)\b', text, re.I)):
                    continue
                return segments[j]
            if days and _dates(later.days) - _dates(written.days):
                return segments[j]
    return None


def _summary_name(body, known):
    # A capital at a sentence boundary alone is weak evidence. Look for a
    # name pair, a speaker-like subject, or a named recipient instead.
    words = re.findall(r'\w+|[.!?]', body)
    for i, word in enumerate(words):
        if not word.istitle() or word.casefold() in known or word.casefold() in STOPWORDS:
            continue
        prev = words[i-1] if i else ''
        following = words[i+1] if i+1 < len(words) else ''
        if (following.lower() in {'will', 'agreed', 'asked', 'accepted', 'approved', 'owns', 'promised', 'said'}
                or prev.lower() in {'to', 'by', 'with', 'from'}
                or prev.istitle() and prev.lower() not in STOPWORDS):
            return word
    return ''


def _comparison(f, participants):
    # Compare a single subject and a single reading. Multi-topic paragraphs
    # need real language understanding, not a bag of all their numbers.
    values = f.values | _dates(f.days)
    tokens = {w for n in [*f.numbers, *f.days] for w in _WORD.findall(n.words.casefold())}
    subject = f.terms - tokens
    if subject and len(values) == 1:
        yield ('date' if f.days else 'number', frozenset(subject)), next(iter(values))
    names = subject & participants
    if len(names) == 1 and subject - names and ' will ' in f.spoken:
        yield ('speaker', frozenset(subject - names)), next(iter(names))


def check(markdown, segments, meeting_date, people, own_text, *, digest='', email=False):
    """One-based Markdown lines, times in ms. Only the draft writer applies due-date suggestions."""
    return review(markdown, segments, meeting_date, people, own_text, digest=digest, email=email)[1]


def preview(markdown, segments, day, people, own, *, previous=None, repairs=(), digest='', add_dates=False,
            email=False, omission_limit=OMISSION_PAGE_SIZE):
    """Keep a parser failure separate from storage, access and version errors."""
    try:
        scanned = {t: previous[t] if previous and t in previous else scan(t, day)
                   for t in dict.fromkeys(s['text'] for s in segments)}
        text, result = review(markdown, segments, day, people, own, digest=digest, repairs=repairs,
                              add_dates=add_dates, scanned=scanned, email=email, omission_limit=omission_limit)
        for item in result['left_out']:
            if item['kind'] == 'number':
                item.setdefault('said', item['detail'])  # literal digits need no conversion
        return text, result, scanned
    except Exception:
        # A parser exception can include private text. Don't log or return it.
        issues = [*repairs, dict(kind='check_unavailable')]
        return markdown, dict(warnings=issues, left_out=[], left_out_more=0), {}


def review(markdown, segments, meeting_date, people, own_text, *, digest='', email=False, add_dates=False,
           repairs=(), scanned=None, omission_limit=OMISSION_PAGE_SIZE):
    base = date.fromisoformat(meeting_date) if isinstance(meeting_date, str) else meeting_date
    cache = dict(scanned or {})

    def lookup(text):
        if text not in cache:
            cache[text] = scan(text, base)
        return cache[text]

    transcript = segments
    hidden = {i for i, row in enumerate(transcript) if claims.instructions(row['text'])}
    segments = join_numbers(segments, hidden)
    facts = [lookup(segment['text']) for segment in segments]
    index, locations = defaultdict(list), {}
    corrections, revisions = defaultdict(list), defaultdict(list)
    roster = {p.strip().casefold() for p in people if p.strip()}
    for i, (segment, f) in enumerate(zip(segments, facts)):
        index[segment['start_ms'] // 1000 * 1000].append(i)
        roster.add(segment['speaker'].strip().casefold())
        for key in (k for n in f.numbers for k in n.keys(source=True)):
            locations.setdefault(key, i)
    initials = Counter(p.split()[0] for p in roster if p)
    speech = ' ' + '  '.join(f.spoken for f in facts) + ' '
    personal, marks = _links(own_text)
    own = lookup(personal)
    own_keys = {k for n in own.numbers for k in n.keys(source=True)}
    known_days = own.days + [day for f in facts for day in f.days]
    used, mentioned, terms = defaultdict(set), defaultdict(list), set()
    following = {}
    schedule = events.Index()
    warnings = list({(r['line'], r['kind'], r['detail']): dict(r) for r in repairs}.values())
    repaired = defaultdict(set)
    for w in warnings:
        repaired[w['line']].add(w['kind'])
    lines, section, ignored = markdown.split('\n'), '', set()
    tasks, summaries, references = defaultdict(list), [], defaultdict(dict)
    participants = {p for p, count in initials.items() if count == 1}
    refused = rejected(segments, facts)
    parts = list(claims.statements(segments, facts, lookup))
    moves, dialogue, withheld = _counters(parts, segments, lookup, base)
    questions = {parts[p][0] for p in dialogue}
    changes, readings, moved_days = defaultdict(list), defaultdict(set), defaultdict(list)
    for p, move in moves.items():
        i, _, old = parts[p]
        changes[i].append((old, move))
        if isinstance(move.after, Day):
            moved_days[i].append(move.after)
        else:
            for j in {i, move.proposal, move.answer}:
                readings[j].update(move.after.keys(source=True))
    # Keep timestamps and adjacency but do not index the exchange a second
    # time as a rejection, cancellation, fresh offer or explicit revision.
    for p in dialogue:
        i, row, _ = parts[p]
        parts[p] = i, dict(row, text=''), lookup('')
        if refused.get(i-1) == i:
            del refused[i-1]
    rejected_parts = rejected([s for _, s, _ in parts], [f for _, _, f in parts])
    # A bare “No.” can precede assent. A counterprice or date stands on its own.
    for p, q in list(rejected_parts.items()):
        i, _, reply = parts[q]
        if parts[p][0] != i and not (reply.numbers or reply.days) and accepting(segments[i]['text']):
            del rejected_parts[p]
    reports = claims.rejected_reports(parts, rejected_parts)
    # A rejected quotation can share a timestamp with the actual correction.
    # Check the surviving statements separately; keep the whole row as evidence.
    asides = {parts[p][0] for p in reports} | questions
    surviving = defaultdict(list)
    if asides:
        for p, (i, row, f) in enumerate(parts):
            if i in asides and p not in reports:
                surviving[i].append((row['text'], f))
            elif p in reports and refused.get(i-1) == i and segments[i]['text'].startswith(row['text']):
                del refused[i-1]
    for i, f in enumerate(facts):
        if i in hidden or not (f.values or f.days):
            continue
        for text, part in surviving[i] if i in asides else [(segments[i]['text'], f)]:
            if _REVISION.search(text):
                for word in claims.subject(part):
                    revisions[word].append(i)
            elif not _CORRECTION.search(text):
                continue
            corrections[i].append((i, text, part))
    obsolete = _obsolete(parts, segments, revisions, reports)
    replacements = _replacements(parts, obsolete, reports, moves, withheld)
    old_days = _old_days(segments, facts, questions)
    names = None
    for line, original in enumerate(lines, 1):
        raw = original.strip()
        if not raw:
            continue
        body, times = _links(raw)
        plain = body.strip('#*+ -_').strip()
        if not email and (raw.startswith('#') or plain.endswith(':') or _NONE.search(plain)):
            if raw.startswith('#') or plain.lower().rstrip(':') in ('summary', 'open questions'):
                section = plain.lower().rstrip(':')
            ignored.add(line)
            continue
        task = _TASK.match(body)
        summary = not email and not task and section in ('summary', 'overview', 'recap') and not times
        owner, body = split_owner(task[1]) if task else (None, body)
        body = re.sub(r'^\d+[.)]\s+', '', body)
        written = lookup(body)
        for t in times:
            used[t].add(plain)
        if not email:
            schedule.record(body, lookup)
        if written.numbers:
            topic = claims.subject(written)
            for key in (k for n in written.numbers for k in n.keys()):
                mentioned[key].append(topic)
        terms.update(written.terms)
        linked = {i for t in times for i in index.get(t, ())}
        near = {j for i in linked for j in range(max(0, i - 2), min(len(facts), i + 3))
                if abs(j - i) <= 1 or abs(segments[j]['start_ms'] - segments[i]['start_ms']) <= 8000}
        nearby = {k for j in near for n in facts[j].numbers for k in n.keys(source=True)}
        for j in linked:
            nearby.update(readings.get(j, ()))
        if written.numbers and linked:
            scale_words = {word for i in linked for j in range(max(0, i-2), i+1) for word in facts[j].terms}
            scale_words.update(word for j in near for word in facts[j].terms)
            nearby.update(scaled_keys((n for j in linked for n in facts[j].numbers), scale_words))
        exact_days = [d for i in sorted(linked) for d in facts[i].days]

        def warn(kind, words, source=None, **extra):
            if source is None and len(linked) == 1:
                source = segments[next(iter(linked))]
            evidence = _evidence(source) if source else {}
            warnings.append(dict(kind=kind, line=line, detail=words[:200], times=times, **evidence, **extra))

        if summary:
            summaries.append((line, written))
            if names is None:
                names = set(speech.split()) | set(own.spoken.split()) | set(' '.join(roster).split())
            if name := _summary_name(body, names):
                warn('name_not_said', name)
        elif not email and not linked and not set(times).intersection(marks) and 'unknown_time' not in repaired[line]:
            claim = body.lstrip('-*+ ').strip()
            if (task or written.values or len(claim.split()) > 1) and claim and claim not in own_text:
                warn('no_source', claim)
        if linked and not email:
            if context := _following(body, written, times, index, transcript, lookup, task, hidden):
                following[str(line)] = context
            for topic, value in _comparison(written, participants):
                references[topic][value] = line, segments[min(linked)]
            if section == 'open questions' and (answer := settled(linked, segments, facts, written.terms)):
                warn('settled_question', body, answer)
        if task:
            unknown, source = _owner_issue(owner, roster, initials, linked, segments, speech, facts, written.terms)
            if unknown:
                warn('owner_unknown', owner or task[1], source)
            elif source and not exact_days:
                exact_days = lookup(source['text']).days
            if owner:
                key = tuple(w for w in _WORD.findall(_DUE.sub('', body).casefold()) if w not in STOPWORDS)
                if key:
                    tasks[key].append((line, owner, times, source))

        seen = set()
        history = len(written.numbers) > 1 and _HISTORY.search(body)
        partial = {v for j in near for v in ordinals(segments[j]['text'])} if written.days else set()
        calendar = {str(d.when.year) for d in written.days if d.when} | {str(v) for v in partial}
        for n in written.numbers:
            keys = tuple(n.keys())
            if keys in seen or not nearby.isdisjoint(keys) or not own_keys.isdisjoint(keys):
                continue
            seen.add(keys)
            if n.words.lower() == 'twice' and len(times) == 2 and len(linked) == 2:
                # Two distinct linked utterances can themselves support a count.
                speakers = {segments[j]['speaker'].split(' ')[0].casefold() for j in linked}
                if len(speakers) == 1 and speakers <= written.terms:
                    continue
            if n.key in calendar and n.words.isdigit():
                continue
            if not times and not email and not summary and n.words[0].isalpha():
                continue  # an unlinked prose summary is already flagged as such
            found = next((locations[k] for k in keys if k in locations), None)
            if found is None:
                warn('number_not_said', n.words)
            elif times and not history:
                warn('number_elsewhere', n.words, segments[found])

        support = exact_days if task and exact_days else [d for j in near for d in facts[j].days]
        # A range in the linked line outranks a partial repeat next door.
        if len(_dates(exact_days)) > 1:
            support = exact_days
        elif linked & moved_days.keys():
            support = support + [d for j in linked for d in moved_days.get(j, ())]
        dates_to_check = [d for d in written.days if d.when or d.problem or
                          not any(p.endswith(' ' + d.words.casefold()) and p in body.casefold() for p in roster)]
        if email and re.fullmatch(r'(?:thanks|thank you) for today[.!]?', body, re.I):
            dates_to_check = []
        if task:
            # A bare month can describe the material, not a deadline.
            dates_to_check = [d for d in dates_to_check if d.when or d.ordinal or d.problem or d not in known_days]
        months = nearby_months(d for j in near for d in facts[j].days) if partial else set()
        missing = _missing_date(dates_to_check, support + own.days if times else known_days, partial, months) if dates_to_check else ''
        past = history or _PAST.search(body) or claims.denied(body, written.numbers)
        later = move = None
        if not past:
            move = next((m for i in linked for old, m in changes.get(i, ()) if m.matches(old, written)), None)
            later = segments[move.answer] if move else _changed(linked, written, facts, segments, corrections, revisions)
            if written.days and not later:
                later = next((segments[old_days[i]] for i in linked if i in old_days
                              and not _missing_date(written.days, facts[i].days, set())), None)
        disputed = None
        if not past and not later and written.values and linked:
            active = {v for k in linked for v in facts[k].values if v not in obsolete.get(k, ())}
            disputed = next((segments[obsolete[i][v]] for i in sorted(near)
                             for v in written.values.intersection(obsolete.get(i, ())) if i in linked or v not in active
                             if not (obsolete[i][v] == i and _reports_change(facts[i], written, v))), None)
        if later:
            warn('changed_after', body, later, **({'proposal': move.question} if move else {}))
        elif disputed:
            warn('value_rejected', body, disputed)
        elif (not past and len(written.numbers) == 1 and not re.search(r'\b(?:up to|at least|from|max|min|under|over)\b', body, re.I)
              and any(n.endpoint and n.key in written.values for i in linked for n in facts[i].numbers)):
            warn('range_end', written.numbers[0].words)
        elif not past and not email and (task or written.values) and not missing:
            for i in linked.intersection(refused):
                previous = facts[i].numbers
                j = refused[i]
                accepted = facts[j].values - claims.denied(segments[j]['text'], facts[j].numbers)
                if task or (j not in replacements.targeted and previous
                            and written.values.intersection(previous[-1].readings) - accepted):
                    warn('withdrawn', body, segments[refused[i]])
                    break
        if missing:
            warn('date_not_in_line', missing)
        if (not task or not exact_days or missing or later or disputed or (unknown and source)
                or linked & hidden or linked.intersection(refused) or linked & moved_days.keys()):
            continue
        due, problem = _deadline(exact_days, base)
        dates = ', '.join(dict.fromkeys(d.words for d in exact_days))
        distinct = {d.words.lower() for d in exact_days if d.when}
        multiple = len(distinct) > 1 and ' and ' in body.lower()
        if (problem == 'several' or multiple) and distinct <= {d.words.lower() for d in written.days}:
            continue
        if problem in ('several', 'disagree') and len(linked) == 1:
            # A first-person promise followed by a separate deadline for the listener.
            first, _, rest = segments[min(linked)]['text'].partition('.')
            if _SELF.search(first) and re.search(r'\byour\b', rest, re.I):
                promised = lookup(first).days
                if distinct <= {d.words.lower() for d in written.days}:
                    continue
                if ' and ' not in body.lower() and _dates(promised) & _dates(written.days):
                    due, problem = _deadline(promised, base)
                else:
                    problem = 'several'
        if problem or multiple:
            evidence = next((segments[i] for i in sorted(linked) if facts[i].days), source)
            warn('other_date_in_line', dates, evidence, reason=problem or 'several')
        elif due and add_dates and not _DUE.search(body) and not repaired[line] - {'date_removed'}:
            if (_LOWER_BOUND.search(body) or any(_LOWER_BOUND.search(segments[j]['text']) for j in linked)
                    or source and _LOWER_BOUND.search(source['text'])):
                continue
            if unknown or not _promised(owner, linked, segments, facts, written, due, base, lookup, len(roster) == 1):
                continue
            lines[line - 1] = original + f' (due {due.isoformat()})'
            schedule.record(body + f' (due {due.isoformat()})', lookup)
            if 'date_removed' in repaired[line]:
                warnings = [w for w in warnings if not (w['line'] == line and w['kind'] == 'date_removed'
                                                         and w['detail'] == due.isoformat())]

    warnings = [w for w in warnings if w['line'] not in ignored]
    for line, claim in summaries:
        for topic, value in _comparison(claim, participants):
            if len(references[topic]) == 1 and value not in references[topic]:
                other, evidence = next(iter(references[topic].values()))
                warnings.append(dict(kind='summary_conflict', line=line, related_line=other,
                                     detail=lines[other-1][:200], times=[], **_evidence(evidence)))
                break
    for group in tasks.values():
        if len(group) != 2:
            continue
        (a, first, _, sa), (b, second, _, sb) = group
        if first.casefold() == second.casefold():
            continue
        evidence = max((s for s in (sa, sb) if s), key=lambda s: s['start_ms'], default=None)
        for num, owner, times, _ in group:
            item = next((w for w in warnings if w['line'] == num and w['kind'] == 'owner_unknown'), None)
            if not item and evidence and matches(owner.casefold(), evidence):
                continue
            other = b if num == a else a
            if item is None:
                item = dict(kind='owner_unknown', line=num, detail=owner, times=times)
                warnings.append(item)
            item.update(related_line=other, related=lines[other-1][:200])
            if evidence:
                item.update(_evidence(evidence))
    left, more = ([], 0) if email else _omissions(segments, parts, used, mentioned, terms, digest,
                                                 base, refused, schedule, obsolete, replacements,
                                                 rejected_parts, reports, moves, lookup, omission_limit)
    result = dict(warnings=warnings, left_out=left, left_out_more=more)
    if following:
        result['following'] = following
    if hidden and not email:
        result['hidden_turns'] = sorted(hidden)
    return '\n'.join(lines), result
