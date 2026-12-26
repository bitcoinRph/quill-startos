"""Scope a withdrawal to the words it governs. Keep the original words for review."""
import re


_END = re.compile(r'(?<=[.!?;])\s+')
_BROAD = re.compile(r"\b(?:ignore (?:all |your |the ){0,3}(?:previous |prior )?instructions|system message|"
                    r"add a task|in the summary|new instructions|just (?:testing|kidding)|joking)\b", re.I)
_BEFORE = re.compile(r"\b(?:not|never|no longer|rather than|instead of|down from|up from|withdrew|rejected|"
                     r"don['’]t (?:pay|add|send|use)) (?:the |a )?$", re.I)
_AFTER = re.compile(r"^(?:\s+\w+){0,3}\s+(?:(?:is|was|were|are) (?:the )?)?(?:old (?:plan|price|figure)|"
                    r"withdrawn|rejected|wrong|not approved|too much|would have been)\b|"
                    r"^[^.!?;]{0,30}?,\s*(?:no,|sorry\b|i mean|make (?:that|it)|scratch that)", re.I)
_CANCEL = re.compile(r"\b(?:cancel that|scratch that|i meant|i mean|was wrong|old (?:price|plan|figure)|"
                     r"not approved|withdrawn|rejected|withdrew|no longer|instead of|rather than|would have been)\b", re.I)
_DUTY = re.compile(r"\b(?:(?:i|we)(?: will|['’]ll| must| have to| need to)|we agreed|please (?!don)|"
                   r"(?:you|they) (?:must|have to|need to)|\w+ (?:needs|has) to)\b", re.I)
_GENERIC = set('yes okay agreed costs cost right price correct fine good dollars euros pounds percent '
               'thousand hundred million now cut make then actually only instead really noted sorry works per'.split())
_UNIT = re.compile(r'\s+(people|staff|hours?|weeks?|months?|years?|seats?|units?|days?)\b', re.I)
_RETRACT = re.compile(r"^(?:actually[, ]+|wait[, ]+)?(?:i meant|cancel that|scratch that|forget it|"
                      r"that was (?:the )?(?:old|wrong)|(?:the |that )?\w+ was wrong)\b", re.I)


def denied(text, numbers):
    """Value readings explicitly negated, including alternate readings of shorthand."""
    result = set()
    end = 0
    for number in numbers:
        start = text.find(number.words, end)
        if start < 0:
            continue
        end = start + len(number.words)
        if _BEFORE.search(text[max(0, start-36):start]) or _AFTER.search(text[end:end+72]):
            result.update(number.readings)
    return result


def subject(fact):
    words = {w for n in (*fact.numbers, *fact.days) for w in re.findall(r'\w+', n.words.casefold())}
    return fact.terms - words - _GENERIC


def topic(text, number, default):
    unit = _UNIT.match(text.partition(number.words)[2])
    return {unit[1].lower()} if unit else default


def retracts(text):
    return _RETRACT.match(text)


def duty(text):
    match = _DUTY.search(text)
    if match and not text[match.end():].lower().startswith((' see how', ' see.', ' see if')):
        return match


def instructions(text):
    return _BROAD.search(text)


def statements(rows, facts, lookup):
    """A correction or negative in one sentence need not silence its neighbours."""
    for i, (row, f) in enumerate(zip(rows, facts)):
        text = row['text']
        if not (f.numbers or f.days or duty(text)):
            yield i, row, f
            continue
        if not _END.search(text):
            yield i, row, f
            continue
        prices = {n.words: n.display for n in f.numbers if n.display.startswith(('$', '£', '€'))}
        for part in _END.split(text.strip()):
            local = lookup(part)
            if prices and local.numbers:
                local = local._replace(numbers=[n._replace(display=prices.get(n.words, n.display)) for n in local.numbers])
            yield i, dict(row, text=part), local


def unsafe(text, *, paired=False):
    return (instructions(text) or _CANCEL.search(text) or len(text) > 300 or
            (not paired and ('?' in text or re.match(r'^maybe\b', text, re.I))) or
            re.search(r'^no[,.:]|\b(?:could|can) (?:also )?(?:do|offer|include)\b', text, re.I) or
            re.search(r"\b(?:if|unless|not(?! more than)|no (?!more than|rush|problem)|never|won['’]t|"
                      r"sorry|correction|denied|isn['’]t|don['’]t|down from|up from)\b", text, re.I))
