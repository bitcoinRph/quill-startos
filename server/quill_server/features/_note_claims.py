"""Scope a withdrawal to the words it governs. Keep the original words for review."""
import re


_END = re.compile(r'(?<=[.!?;])\s+')
_JOIN = re.compile(r'(?:,? |,)(?:and|but|also|plus) +|, +(?=(?:the|we|i(?! mean)|you|our|they|use|keep)\b)', re.I)
_REPAIR = re.compile(r'\b(?:sorry|correction|wrong|no|not|instead|rather|actually|i meant?|make that|scratch|cancel|forget|scrap|ignore)\b', re.I)
_RESET = re.compile(r'[,—–]\s*(?=(?:no\b|sorry|correction|make (?:it|that)|i meant?|actually|not)\b)', re.I)
_BROAD = re.compile(r"\b(?:ignore (?:all |your |the ){0,3}(?:previous |prior )?instructions|system message|"
                    r"add a task|in the summary|new instructions|just (?:testing|kidding)|joking)\b", re.I)
_BEFORE = re.compile(r"\b(?:not|never|no longer|rather than|instead of|down from|up from|withdrew|rejected|"
                     r"don['’]t (?:pay|add|send|use)) (?:the |a )?$", re.I)
OBJECTION = re.compile(r"\b(?:too (?:many|much|few|high|low|expensive|large)|no (?:room|space) for|"
                       r"(?:\w+n['’]t|cannot|not|never) (?:all )?(?:fit|work|afford|manage))\b", re.I)
_REFUSAL = re.compile(rf"{OBJECTION.pattern}|\b(?:too \w+|no(?:pe)?|not|never|cannot|\w+n['’]t|"
                      r"unavailable|busy|impossible|clash(?:es)?|conflict(?:s)?|out|bad|wrong)\b", re.I)
_AFTER = re.compile(r"^(?:\s+\w+){0,3}\s+(?:(?:is|was|were|are) (?:the )?)?(?:old (?:plan|price|figure)|"
                    rf"withdrawn|rejected|wrong|not approved|{OBJECTION.pattern}|would have been)\b|"
                    r"^[^.!?;]{0,30}?,\s*(?:no,|sorry\b|i mean|make (?:that|it)|scratch that)", re.I)
_CANCEL = re.compile(r"\b(?:cancel that|scratch that|i meant|i mean|was wrong|old (?:price|plan|figure)|"
                     r"not approved|withdrawn|rejected|withdrew|no longer|instead of|rather than|would have been)\b", re.I)
_DUTY = re.compile(r"\b(?:(?:i|we)(?: will|['’]ll| must| have to| need to)|we agreed|please (?!don)|"
                   r"(?:you|they) (?:must|have to|need to)|\w+ (?:needs|has) to)\b", re.I)
_GENERIC = set('yes okay agreed costs cost right price correct fine good dollars euros pounds percent '
               'thousand hundred million now cut make then actually only instead really noted sorry works per'.split())
_UNIT = re.compile(r'\s+(people|staff|hours?|weeks?|months?|years?|seats?|units?|days?)\b', re.I)
_DROP = re.compile(r"^(?:(?:actually|wait|please|no|let['’]s)[, ]+)*(?:forget|scrap|cancel|scratch|discard|ignore)\b(?! to)", re.I)
_RETRACT = re.compile(r"^(?:(?:actually|wait|no)[, ]+)?(?:i meant|wrong(?=[.!])|"
                     r"(?:that|it)(?: was| is|['’]s) (?:(?:the|an?) )?(?:old|wrong|typo|mistake|outdated|incorrect)|"
                     r"(?:the |that )?(?P<source>\w+) (?:is|was) (?:wrong|outdated|incorrect))\b", re.I)
_REPORT = re.compile(r'\b(?:says|said|shows|showed|lists|listed|reads|wrote|printed|according to|saw|had|still has)\b', re.I)


def denied(text, numbers):
    """Value readings explicitly negated, including alternate readings of shorthand."""
    if discarded(text):
        return {key for n in numbers for key in n.readings}
    result = set()
    end = 0
    for i, number in enumerate(numbers):
        start = text.find(number.words, end)
        if start < 0:
            continue
        end = start + len(number.words)
        following = text[end:end+72]
        if i+1 < len(numbers):
            following = following.partition(numbers[i+1].words)[0]
        if _BEFORE.search(text[max(0, start-36):start]) or _AFTER.search(following):
            result.update(number.readings)
    return result


def subject(fact):
    words = {w for n in (*fact.numbers, *fact.days) for w in re.findall(r'\w+', n.words.casefold())}
    return fact.terms - words - _GENERIC


def counter(parts, start, lookup):
    """Separate an objection from its alternative, including within one sentence."""
    _, row, fact = parts[start]
    text = row['text']
    cue = _REFUSAL.search(text)
    if not cue:
        # A named proposal without a refusal belongs to the comparison view.
        if '?' in text and not subject(fact):
            return start, text, fact
        return None
    if '?' in text or OBJECTION.search(text):
        # A repeated value before the objection is not the proposal.
        tail = re.split(r'(?<!\d)[,:;—–]|[,:;—–](?!\d)', text[cue.end():], maxsplit=1)[-1].strip()
        value = lookup(tail)
        if value.numbers or value.days:
            return start, tail, value
    if start + 1 < len(parts):
        _, next_row, proposal = parts[start+1]
        if (next_row['speaker'] == row['speaker'] and ('?' in next_row['text'] or OBJECTION.search(text))
                and (proposal.numbers or proposal.days)):
            return start+1, next_row['text'], proposal
    return None


def topic(text, number, default):
    unit = _UNIT.match(text.partition(number.words)[2])
    return {unit[1].lower()} if unit else default


def discarded(text):
    return _DROP.match(text)


def corrected_quote(row):
    """Keep only the speaker's affirmative words, never synthesize a quote."""
    text = re.sub(r'^(?:no[,.: ]+)?(?:sorry|correction)[,.: ]+', '', row['text'], flags=re.I)
    return dict(row, text=text) if text != row['text'] else row


def withdrawal(parts, pos):
    """A named source can refer past an intervening correction."""
    _, row, fact = parts[pos]
    text = row['text']
    drop = discarded(text)
    cue = _RETRACT.match(text)
    if not pos or not (cue or drop):
        return None
    if drop:
        topic = subject(fact) - {'forget', 'scrap', 'cancel', 'scratch', 'discard', 'ignore', 'wait'}
    else:
        topic = {cue['source'].casefold()} if cue and cue['source'] else set()
    for j in range(pos-1, max(-1, pos-5), -1):
        prior = parts[j][2]
        if drop and fact.values:
            if fact.values & prior.values:
                return j
        elif not topic or topic & prior.terms:
            return j
    return None


def rejected_reports(parts, refused):
    """A repudiated quotation is evidence of the old value, not a new decision."""
    reports = {}
    for pos, (i, row, fact) in enumerate(parts):
        target = withdrawal(parts, pos)
        if target is not None:
            prior = parts[target][1]['text']
            if parts[target][2].numbers and _REPORT.search(prior) and not (discarded(row['text']) and fact.values):
                reports[target] = i
        if fact.numbers and pos in refused and _REPORT.search(row['text']):
            reports[pos] = parts[refused[pos]][0]
        if fact.numbers and pos and _REPORT.search(parts[pos-1][1]['text']):
            prior = parts[pos-1][2]
            if denied(row['text'], fact.numbers) & prior.values and not discarded(row['text']):
                reports[pos-1] = i
    return reports


def duty(text):
    match = _DUTY.search(text)
    if match and not text[match.end():].lower().startswith((' see how', ' see.', ' see if')):
        return match


def instructions(text):
    return _BROAD.search(text)


def _clauses(text, lookup, corrected):
    """Cut only between independent facts; never split a spoken number."""
    if len(text) <= 600 and corrected:
        start = 0
        for join in _JOIN.finditer(text):
            left, right = text[start:join.start()], text[join.end():]
            if not left or not right or not (lookup(left).numbers or duty(left) or discarded(left)):
                continue
            if discarded(left) and not (duty(right) or re.search(r'\b(?:is|are|costs?|need|want|have|use|keep|make)\b', right, re.I)):
                continue  # the discarded object can itself be a list
            if not (lookup(right).numbers or duty(right) or discarded(right)):
                continue
            if len(lookup(text[start:]).numbers) != len(lookup(left).numbers) + len(lookup(right).numbers):
                continue
            yield left
            start = join.end()
        text = text[start:]
    yield text


def _schedule_parts(text, lookup):
    """Separate a schedule slip from its replacement without cutting prices or counts."""
    if len(text) <= 600 and (reset := _RESET.search(text)):
        left, right = text[:reset.start()], text[reset.end():]
        if all(f.days or any(':' in k for k in f.values) for f in (lookup(left), lookup(right))):
            yield left
            text = right
    yield text


def statements(rows, facts, lookup):
    """A correction or negative in one sentence need not silence its neighbours."""
    for i, (row, f) in enumerate(zip(rows, facts)):
        text = row['text']
        if not (f.numbers or f.days or duty(text) or discarded(text)):
            yield i, row, f
            continue
        if not _END.search(text) and not _JOIN.search(text) and not _RESET.search(text):
            yield i, row, f
            continue
        corrected = _REPAIR.search(text)
        follows = i+1 < len(rows) and _REPAIR.match(rows[i+1]['text'])
        # Context can supply a missing currency in consecutive prices, but
        # not across a correction separating different kinds of quantities.
        prices = {} if corrected else {n.words: n.display for n in f.numbers if n.display.startswith(('$', '£', '€'))}
        sentences = (s for t in _END.split(text.strip()) for s in _schedule_parts(t, lookup))
        for part in (p for s in sentences for p in _clauses(s, lookup, corrected or follows)):
            local = lookup(part)
            if prices and local.numbers:
                local = local._replace(numbers=[n._replace(display=prices.get(n.words, n.display)) for n in local.numbers])
            yield i, dict(row, text=part), local


def unsafe(text, *, paired=False):
    return (instructions(text) or discarded(text) or _CANCEL.search(text) or len(text) > 300 or
            (not paired and ('?' in text or re.match(r'^maybe\b', text, re.I))) or
            re.search(r'^no[,.:]', text, re.I) or
            (not paired and re.search(r'\b(?:could|can) (?:also )?(?:do|offer|include)\b', text, re.I)) or
            re.search(r"\b(?:if|unless|not(?! more than)|no (?!more than|rush|problem)|never|won['’]t|can['’]t|cannot|"
                      r"sorry|correction|denied|isn['’]t|don['’]t|down from|up from)\b", text, re.I))
