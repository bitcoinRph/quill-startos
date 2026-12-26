"""Private review hints from text alone. No model calls, storage or cross-call cache."""
from __future__ import annotations

import hashlib
import json
import re
from collections import Counter, defaultdict
from datetime import date
from typing import NamedTuple

from ._note_repair import split_owner
from ._note_values import Day, Number, ordinals, read
from ._text import CLOCK_PATTERN, STOPWORDS, parse_clock

_LINK = re.compile(rf'\[({CLOCK_PATTERN}(?:\s*,\s*{CLOCK_PATTERN})*)\]')
_TASK = re.compile(r'^[-*+]\s+\[[ xX]\]\s+(.+)$')
_DUE = re.compile(r'\(\s*due:?\s*(\d{4}-\d\d-\d\d)\s*\)', re.I)
_COMMIT = re.compile(r"\b(?:(?:i|we)(?: will|['’]ll)|we agreed|can you)\b", re.I)
_SELF = re.compile(r"\bi(?: will|['’]ll| can['’]t| cannot)\b", re.I)
_REVISION = re.compile(r'\b(?:move[sd]?|change[sd]?|cut|raised?|reduced?) to\b', re.I)
_CORRECTION = re.compile(r"\b(?:actually|instead|let['’]s say|make (?:it|that)|correction|correct that|sorry|"
                         r"was wrong|insists? on|^no[,.:]|now[,.:])", re.I)
_HISTORY = re.compile(r'\b(?:earlier|before|was|were|not|rather than|originally|previously)\b', re.I)
_DEADLINE = re.compile(r'\b(?:by|due|until|deadline|tomorrow|tonight)\b', re.I)
_LOWER_BOUND = re.compile(r"\b(?:(?<!day )after|(?:not|never|no|\w+n['’]t)\s+(?:before|until|(?:earlier|sooner)\s+than))\b", re.I)
_TENTATIVE = re.compile(r'\b(?:maybe|perhaps|what about|how about|could we|possibly)\b|\?', re.I)
_AGREED = re.compile(r'\b(?:it is|agreed|settled|final|confirmed|deal|go with)\b', re.I)
_WORD = re.compile(r'\w+')
_ROLE = re.compile(r'^(?:team lead|manager|director|dr\.?|professor) +')


def _links(line):
    times = []

    def collect(match):
        times.extend(parse_clock(t) for t in match[1].split(','))
        return ' '
    return _LINK.sub(collect, line).strip(), list(dict.fromkeys(times))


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
    for d in useful:
        if d.problem:
            return None, d.problem
    if len(useful) > 1 and all(d.weekday is not None for d in useful):
        # A repeated weekday can refer to different weeks or a recurring task.
        if len({d.words.lower() for d in useful}) == 1:
            return None, 'ambiguous'
    explicit = _dates(d for d in useful if d.weekday is None)
    weekdays = {d.weekday for d in useful if d.weekday is not None}
    if len(explicit) == 1 and weekdays:
        when, = explicit
        if weekdays != {when.weekday()}:
            return None, 'disagree'
    elif len(_dates(useful)) > 1:
        return None, 'several'
    else:
        when = useful[0].when
    return (None, 'past') if when < base else (when, '')


def _owner_issue(owner, roster, initials, linked, segments, speech):
    if not owner:
        return True, None
    name = _ROLE.sub('', owner.casefold())
    if initials[name] > 1:
        return True, None
    source = segments[next(iter(linked))] if len(linked) == 1 else None
    if source and _SELF.search(source['text']):
        speaker = source['speaker'].casefold()
        refusal = re.search(r"\bi (?:can['’]t|cannot)\b", source['text'], re.I)
        is_speaker = name in (speaker, speaker.partition(' ')[0])
        if is_speaker == bool(refusal):
            return True, source
    if name in roster or initials[name] == 1:
        return False, None
    # In a solo dictation one first-name label isn't a participant list.
    if (len(roster) == 1 and ' ' not in next(iter(roster)) and ' ' not in name and source
            and not _COMMIT.search(source['text']) and not _SELF.search(source['text'])):
        return False, None
    return ' ' + ' '.join(_WORD.findall(name)) + ' ' not in speech, None


def _missing_date(written, said, partial):
    names = {d.words.casefold() for d in said}
    actual = _dates(said)
    weekdays = {d.weekday() for d in actual}
    for day in written:
        if day.ordinal and (day.ordinal in partial or any(d.ordinal == day.ordinal for d in said)
                            or any(d.day == day.ordinal for d in actual)):
            continue
        if day.words.casefold() in names or day.weekday in weekdays:
            continue
        if day.when in actual:
            continue
        if day.when and day.when.day in partial and not any(d.month == day.when.month for d in actual):
            continue
        if not day.when and not day.problem and any(name.startswith(day.words.casefold() + ' ') for name in names):
            continue
        return day.words
    return ''


def _evidence(segment):
    return dict(at_ms=segment['start_ms'], speaker=segment['speaker'], quote=segment['text'][:300])


def _replacements(segments, facts):
    """Pair a counteroffer with its source, not every number in the vicinity."""
    retired, offers = set(), {}
    for j, later in enumerate(facts):
        if not j or not later.numbers:
            continue
        text = segments[j]['text']
        correction = _CORRECTION.search(text) or _REVISION.search(text) or _AGREED.search(text)
        uncertain = _TENTATIVE.search(text)
        if not correction and not uncertain:
            continue
        for i in range(j - 1, max(-1, j - 4), -1):
            old = facts[i]
            if not old.numbers:
                continue
            if i in retired or len(old.numbers) != 1:
                break
            prior = old.numbers[0]
            if not prior.display and i not in offers:
                break
            shared = (old.terms & later.terms) - {'the', 'and', 'for', 'will', 'have', 'that'}
            if not shared and not ((correction or uncertain) and i == j - 1 or prior.key in later.values):
                continue
            fresh = [n for n in later.numbers if n.key != prior.key]
            if len(fresh) != 1:
                break
            new = fresh[0]
            # A scheduling question can follow a settled count in the very
            # next turn. “At nine?” is not a counteroffer of nine calls.
            if any(':' in k for k in new.keys(source=True)) != any(':' in k for k in prior.keys(source=True)):
                break
            if prior.currency and new.currency and prior.currency != new.currency:
                break
            # Don't retire an unrelated topic on the strength of a bare 'actually'.
            confirmed = j + 1 < len(facts) and new.key in facts[j + 1].values and _AGREED.search(segments[j + 1]['text'])
            if not (shared or confirmed or prior.key in later.values or not new.display or
                    prior.currency and new.currency or _REVISION.search(text)):
                break
            retired.add(i)
            if confirmed and len(facts[j + 1].numbers) == 1:
                retired.add(j)
                offers[j + 1] = (facts[j + 1].numbers[0], None, False)
            else:
                earlier = _evidence(segments[i]) if uncertain and not confirmed else None
                offers[j] = (new, earlier, prior.key in later.values)
            break
    return retired, offers


def _omissions(segments, facts, used, mentioned, terms, digest):
    """Rank before truncating. Repeated mentions and a digest of the same fact get one entry."""
    buckets = [[], [], [], []]
    seen = set()
    covered = set()
    by_time = {}

    retired, offers = _replacements(segments, facts)

    def add(rank, key, segment, kind, detail, said='', **extra):
        if key not in seen:
            seen.add(key)
            covered.add(segment['start_ms'] // 1000 * 1000)
            if len(buckets[rank]) < 12:
                item = dict(kind=kind, detail=detail[:180], **_evidence(segment), **extra)
                if said and (said != detail or not any(c.isdigit() for c in said)):
                    item['said'] = said
                if said and said not in item['quote']:
                    start = max(0, segment['text'].find(said) - 60)
                    item['quote'] = segment['text'][start:start + max(300, len(said) + 60)]
                buckets[rank].append(item)

    for i, (segment, f) in enumerate(zip(segments, facts)):
        stamp = segment['start_ms'] // 1000 * 1000
        if i in retired or i in offers:
            covered.add(stamp)  # no second Add via a commitment or a digest
            if i not in retired:
                n, earlier, mixed = offers[i]
                present = not mentioned.isdisjoint(n.keys(source=True))
                if not present or earlier:
                    add(0, ('revision', i), segment, 'number', n.display or n.key, n.words,
                        earlier=earlier, no_add=bool(present or mixed))
            continue
        by_time[stamp] = segment
        text = segment['text']
        folded = text.casefold()
        missing = [n for n in f.numbers if n.display and mentioned.isdisjoint(n.keys(source=True))]
        for n in missing:
            rank = 0 if n.display[0] in '$£€' or n.currency or n.alternatives else 2
            add(rank, (n.display, folded), segment, 'number', n.display, n.words)
        if stamp in used or missing:
            continue
        commitment = _COMMIT.search(text)
        if commitment:
            content = _terms(re.split(r'[,.;!?]', text[commitment.end():], maxsplit=1)[0])
            if content and len(content & terms) * 2 < len(content):
                add(1, ('commitment', folded), segment, 'commitment', text)
        elif f.days and _DEADLINE.search(text) and not f.terms <= terms:
            add(1, ('deadline', text.casefold()), segment, 'deadline', ', '.join(d.words for d in f.days))
    for line in digest.splitlines():
        body, times = _links(line)
        if not body or not times or used.intersection(times) or _terms(body) <= terms:
            continue
        source = next((by_time[t] for t in times if t in by_time and t not in covered), None)
        if source:
            add(3, ('digest', body.casefold()), source, 'digest', body)
    top = [item for group in buckets for item in group][:12]
    return top, len(seen) - len(top)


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
        subjects = written.terms & source.terms
        candidates = set(range(i + 1, min(len(facts), i + 4))) & corrections
        for word in subjects:
            if word in revisions:
                candidates.update(j for j in revisions[word] if j > i)
        for j in sorted(candidates - linked):
            later = facts[j]
            if j > i + 1 and not (subjects & later.terms or old & later.values):
                continue
            if old and later.values - written.values and (later.values - source.values or old - later.values):
                return segments[j]
            if days and _dates(later.days) - _dates(written.days):
                return segments[j]
    return None


def check(markdown, segments, meeting_date, people, own_text, *, digest='', email=False):
    """One-based Markdown lines, times in ms. Only the draft writer applies due-date suggestions."""
    return review(markdown, segments, meeting_date, people, own_text, digest=digest, email=email)[1]


def preview(markdown, segments, day, people, own, *, previous=None, repairs=(), digest='', add_dates=False, email=False):
    """Keep a parser failure separate from storage, access and version errors."""
    scanned = {}
    try:
        for segment in segments:
            text = segment['text']
            if text not in scanned:
                scanned[text] = previous[text] if previous and text in previous else scan(text, day)
        text, result = review(markdown, segments, day, people, own, digest=digest, repairs=repairs,
                              add_dates=add_dates, scanned=scanned, email=email)
        for item in result['left_out']:
            if item['kind'] == 'number':
                item.setdefault('said', item['detail'])  # literal digits need no conversion
        return text, result, scanned
    except Exception:
        # A parser exception can include private text. Don't log or return it.
        issues = [*repairs, dict(kind='check_unavailable')]
        return markdown, dict(warnings=issues, left_out=[], left_out_more=0), {}


def review(markdown, segments, meeting_date, people, own_text, *, digest='', email=False, add_dates=False,
           repairs=(), scanned=None):
    base = date.fromisoformat(meeting_date) if isinstance(meeting_date, str) else meeting_date
    cache = {}

    def lookup(text):
        if text not in cache:
            cache[text] = scanned[text] if scanned and text in scanned else scan(text, base)
        return cache[text]

    facts = []
    index = defaultdict(list)
    locations = {}
    corrections = set()
    revisions = defaultdict(list)
    roster = {p.strip().casefold() for p in people if p.strip()}
    for i, segment in enumerate(segments):
        text = segment['text']
        index[segment['start_ms'] // 1000 * 1000].append(i)
        roster.add(segment['speaker'].strip().casefold())
        f = lookup(text)
        facts.append(f)
        for key in (k for n in f.numbers for k in n.keys(source=True)):
            locations.setdefault(key, i)
        if (f.values or f.days) and _CORRECTION.search(text):
            corrections.add(i)
        if (f.values or f.days) and (revision := _REVISION.search(text)):
            corrections.add(i)
            for word in _terms(text[:revision.start()]):
                revisions[word].append(i)
    initials = Counter(p.split()[0] for p in roster if p)
    speech = ' ' + '  '.join(f.spoken for f in facts) + ' '
    personal, marks = _links(own_text)
    own = lookup(personal)
    own_keys = {k for n in own.numbers for k in n.keys(source=True)}
    known_days = own.days + [day for f in facts for day in f.days]
    used, mentioned, terms = set(), set(), set()
    warnings = list({(r['line'], r['kind'], r['detail']): dict(r) for r in repairs}.values())
    repaired = defaultdict(set)
    for w in warnings:
        repaired[w['line']].add(w['kind'])
    lines = markdown.split('\n')
    for line, original in enumerate(lines, 1):
        raw = original.strip()
        if not raw or (not email and raw.startswith('#')):
            continue
        body, times = _links(raw)
        task = _TASK.match(body)
        owner = None
        if task:
            owner, body = split_owner(task[1])
        body = re.sub(r'^\d+[.)]\s+', '', body)
        written = lookup(body)
        used.update(times)
        mentioned.update(k for n in written.numbers for k in n.keys())
        terms.update(written.terms)
        linked = {i for t in times for i in index.get(t, ())}
        near = {j for i in linked for j in range(max(0, i - 2), min(len(facts), i + 3))
                if abs(j - i) <= 1 or abs(segments[j]['start_ms'] - segments[i]['start_ms']) <= 8000}
        nearby = {k for j in near for n in facts[j].numbers for k in n.keys(source=True)}
        exact_days = [d for i in sorted(linked) for d in facts[i].days]

        def warn(kind, words, source=None, **extra):
            if source is None and len(linked) == 1:
                source = segments[next(iter(linked))]
            evidence = _evidence(source) if source else {}
            warnings.append(dict(kind=kind, line=line, detail=words[:200], times=times, **evidence, **extra))

        if not email and not linked and not set(times).intersection(marks) and 'unknown_time' not in repaired[line]:
            claim = body.lstrip('-*+ ').strip()
            if (task or written.values or len(claim.split()) > 1) and claim and claim not in own_text:
                warn('no_source', claim)
        if task:
            unknown, source = _owner_issue(owner, roster, initials, linked, segments, speech)
            if unknown:
                warn('owner_unknown', owner or task[1], source)

        seen = set()
        history = len(written.numbers) > 1 and _HISTORY.search(body)
        partial = set()
        if written.days:
            for j in near:
                partial.update(ordinals(segments[j]['text']))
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
            if not times and not email and n.words[0].isalpha():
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
        dates_to_check = [d for d in written.days if d.when or d.problem or
                          not any(p.endswith(' ' + d.words.casefold()) and p in body.casefold() for p in roster)]
        if email and re.fullmatch(r'(?:thanks|thank you) for today[.!]?', body, re.I):
            dates_to_check = []
        missing = _missing_date(dates_to_check, support + own.days if times else known_days, partial) if dates_to_check else ''
        later = _changed(linked, written, facts, segments, corrections, revisions)
        if later:
            warn('changed_after', body, later)
        if missing:
            warn('date_not_in_line', missing)
        if not task or not exact_days or missing or later:
            continue
        due, problem = _deadline(exact_days, base)
        dates = ', '.join(dict.fromkeys(d.words for d in exact_days))
        if problem or len({d.words.lower() for d in exact_days if d.when}) > 1 and ' and ' in body.lower():
            warn('other_date_in_line', dates, segments[min(linked)], reason=problem or 'several')
        elif due and add_dates and not _DUE.search(body) and not repaired[line] - {'date_removed'}:
            if _LOWER_BOUND.search(body) or any(_LOWER_BOUND.search(segments[j]['text']) for j in linked):
                continue
            # An invitation's event date need not be the day to send it.
            if 'invite' in written.terms and not any(_DEADLINE.search(segments[j]['text']) for j in linked):
                continue
            lines[line - 1] = original + f' (due {due.isoformat()})'
            if 'date_removed' in repaired[line]:
                warnings = [w for w in warnings if not (w['line'] == line and w['kind'] == 'date_removed'
                                                         and w['detail'] == due.isoformat())]

    left, more = ([], 0) if email else _omissions(segments, facts, used, mentioned, terms, digest)
    return '\n'.join(lines), dict(warnings=warnings, left_out=left, left_out_more=more)
