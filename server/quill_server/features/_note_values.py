"""Small English value readers. Consume a whole expression once, never its substrings."""
from __future__ import annotations

import re
from datetime import date, timedelta
from typing import NamedTuple


_SMALL = dict(zip('zero one two three four five six seven eight nine ten eleven twelve thirteen fourteen '
                  'fifteen sixteen seventeen eighteen nineteen'.split(), range(20)))
_TENS = dict(zip('twenty thirty forty fifty sixty seventy eighty ninety'.split(), range(20, 100, 10)))
_SCALE = {'hundred': 100, 'thousand': 1000, 'million': 1000000}
_DIGITS = {k: str(v) for k, v in _SMALL.items() if v < 10} | {'oh': '0'}
_START = _SMALL.keys() | _TENS.keys() | {'a', 'half', 'dozen', 'oh'}
_MONEY = re.compile(r'[$£€]|\b(?:usd|dollars?|bucks?|price|costs?|rent|fee|budget|deposit|paid|pay|a month|per month)\b', re.I)
_QUANTITY = re.compile(r'\b(?:cents?|percent|each|per|hours?|days?|minutes?|weeks?|months?|years?|people|staff|'
                       r'calls?|copies|orders?|boxes|items?|units?|seats?|pallets?|square|dozen|deadline|by|due|within)\b|%', re.I)
_TOKEN = re.compile(r'\d{1,2}:[0-5]\d\b|\d+(?:/\d+)+|\d+(?:\.\d+){2,}(?:,\d+)?|\d+\.\d{3},\d+|'
                    r'\d+(?:,\d{3})*(?:\.\d+)?(?:st|nd|rd|th)?|[^\W\d_]+|[^\w\s-]')


class Number(NamedTuple):
    key: str
    words: str
    # An empty display means no quantity or price cue for the omissions list.
    display: str


def _pair(w, i):
    if w[i] in _TENS:
        units = _SMALL.get(w[i + 1], 0)
        if 0 < units < 10:
            return _TENS[w[i]] + units, i + 2
        return _TENS[w[i]], i + 1
    if w[i] == 'a' and w[i + 1] in _SCALE.keys() | {'dozen'}:
        return 1, i + 1
    return _SMALL.get(w[i]), i + 1


def _spoken(w, start):
    if w[start] == 'half':
        return '0.5', start + 1
    if w[start] == 'dozen':
        return '12', start + 1
    n, i = _pair(w, start)
    if n is None:
        return '', i
    if w[i] == 'dozen':
        return str(n * 12), i + 1
    if w[i] == 'point' and w[i + 1] in _DIGITS:
        end = i + 1
        while w[end] in _DIGITS:
            end += 1
        return (f'{n}.' + ''.join(_DIGITS[x] for x in w[i + 1:end])).rstrip('0').rstrip('.'), end
    if w[i:i + 3] == ['and', 'a', 'half']:
        return f'{n}.5', i + 3
    # Spoken pairs: "two fifty", "thirty two fifty". A clock needs a
    # plausible hour and minute, not e.g. "three eighty".
    if w[i] in _TENS or 10 <= _SMALL.get(w[i], 0) < 20:
        rest, end = _pair(w, i)
        if 0 < n < 12 and rest < 60 and w[end] not in ('a', 'each', 'dollars', 'per'):
            return f'{n}:{rest:02}', end
        if n != rest:
            return str(n * 100 + rest), end
    total = 0
    for scale in ('hundred', 'million', 'hundred', 'thousand', 'hundred'):
        if w[i] != scale:
            continue
        n *= _SCALE[scale]
        i += 1
        if w[i] == 'thousand' or w[i] == 'million':
            continue
        total += n
        n = 0
        j = i + (w[i] == 'and')
        if w[j] not in _SMALL and w[j] not in _TENS:
            break
        n, i = _pair(w, j)
    return str(total + n), i


def _code(words, i):
    # Preserve leading zeroes. Bound lookahead even for a line of 50,000 digits.
    parts = []
    j = i
    while j < i + 40:
        token = words[j]
        if token in _DIGITS:
            parts.append(_DIGITS[token])
        elif len(token) <= 4 and token.isascii() and token.isdigit():
            parts.append(token)
        elif token in ('(', ')'):
            pass
        else:
            break
        j += 1
    digits = ''.join(parts)
    if len(digits) >= 6 and len(parts) > 1 and (len(parts) >= 3 or len(digits) <= 8):
        return digits, j
    return '', i


def numbers(text: str) -> list[Number]:
    matches = list(_TOKEN.finditer(text))
    words = [m[0].lower() for m in matches] + [''] * 5
    out = []
    i = 0
    while i < len(matches):
        raw = words[i]
        start = i
        if raw not in _START and not ('0' <= raw[0] <= '9'):
            i += 1
            continue
        key, i = _code(words, i) if raw in _DIGITS or raw.isdigit() else ('', i)
        if not key:
            if raw in _START:
                key, i = _spoken(words, i)
            else:
                i += 1
                if not raw.isascii() or raw.endswith(('st', 'nd', 'rd', 'th')):
                    continue
                if raw.count('.') > 1 or '/' in raw and raw != '1/2' or '.' in raw and ',' in raw.partition('.')[2]:
                    continue
                key = '0.5' if raw == '1/2' else raw.replace(',', '')
                if '.' in key:
                    key = key.rstrip('0').rstrip('.')
                elif ':' in key:
                    key = key.lstrip('0') or '0'
        if not key:
            continue
        a, b = matches[start].start(), matches[i - 1].end()
        if (a and text[a - 1].isalnum()) or (b < len(text) and text[b].isalnum() and words[i] not in ('am', 'pm', 'usd')):
            continue  # mixed IDs and unsupported compact forms
        if start and words[start - 1] in ('$', '€', '£'):
            a = matches[start - 1].start()
        if words[i] in ('%', 'percent', 'dollars', 'usd'):
            b = matches[i].end()
        context = text[max(0, a - 30):b + 25]
        # Prefer the adjacent unit over a nearby price ("3 seats at $100").
        direct = text[a] in '€£$' or words[i] in ('dollar', 'dollars', 'usd', 'bucks')
        unit = _QUANTITY.fullmatch(words[i])
        quantity = unit or (key != '1' and words[i].endswith('s'))
        money = direct or (not quantity and (_MONEY.search(context) or
                           (words[i - 1] == 'hundred' and _MONEY.search(text[max(0, a - 65):a]))))
        display = ''
        whole, dot, cents = key.partition('.')
        if key == '1' and raw == 'one' and not (direct or unit):
            pass  # A pronoun like “which one?” isn't evidence of a quantity.
        elif money and len(whole) <= 9 and whole.isdigit() and len(cents) <= 2:
            symbol = text[a] if text[a] in '€£' else '$'
            display = f'{symbol}{int(whole):,}' + ('.' + cents.ljust(2, '0') if dot else '')
        elif _QUANTITY.search(context) or (quantity and len(words[i]) > 3):
            display = key + ('%' if words[i] in ('%', 'percent') else '')
        out.append(Number(key, text[a:b], display))
    return out


_MONTHS = dict(zip('january february march april may june july august september october november december'.split(), range(1, 13)))
_WEEK = dict(zip('monday tuesday wednesday thursday friday saturday sunday'.split(), range(7)))
_REL = {'today': 0, 'tonight': 0, 'tomorrow': 1, 'yesterday': -1}
_ORD = dict(zip('first second third fourth fifth sixth seventh eighth ninth tenth eleventh twelfth thirteenth '
                'fourteenth fifteenth sixteenth seventeenth eighteenth nineteenth twentieth'.split(), range(1, 21)))
_ORD.update({'twenty ' + name: 20 + n for name, n in _ORD.items() if n < 10})
_ORD.update({'thirtieth': 30, 'thirty first': 31})
_MONTH = '|'.join(_MONTHS)
_DAY = r'(?:\d{1,2}(?:st|nd|rd|th)?|' + '|'.join(_ORD).replace(' ', r'[ -]') + ')'
_ORDINAL = re.compile(r'\b(?:\d{1,2}(?:st|nd|rd|th)|' + '|'.join(_ORD).replace(' ', r'[ -]') + r')\b', re.I | re.ASCII)


def ordinals(text):
    return {int(t[:-2]) if t[0].isdecimal() else _ORD[t.lower().replace('-', ' ')] for t in _ORDINAL.findall(text)}


_DATE = re.compile(
    rf'\b(?:(?P<iso>\d{{4}}-\d\d-\d\d)|(?P<rel>{"|".join(_REL)})|'
    rf'(?:(?P<mod>next|last|this) +)?(?P<weekday>{"|".join(_WEEK)})|'
    rf'(?:(?P<month>{_MONTH}) +(?:the +)?(?P<day>{_DAY})|(?P<ordinal>{_DAY}) +of +(?P<after>{_MONTH}))'
    rf'(?:,? +(?P<year>\d{{4}}|next year))?|(?P<bare>{_MONTH}))\b', re.I | re.ASCII)
_DATE_CUES = _MONTHS.keys() | _WEEK.keys() | _REL.keys()
_DIGIT = re.compile('[0-9]')


class Day(NamedTuple):
    words: str
    when: date | None
    weekday: int | None = None
    problem: str = ''


def _read_date(m, base):
    words = m[0]
    if m['iso']:
        return Day(words, date.fromisoformat(words))
    if m['bare']:
        return Day(words, None)
    if m['rel']:
        return Day(words, base + timedelta(days=_REL[words.lower()]))
    if m['weekday']:
        weekday = _WEEK[m['weekday'].lower()]
        delta = weekday - base.weekday()
        mod = (m['mod'] or '').lower()
        if m.string[max(0, m.start() - 16):m.start()].lower().endswith(('week from ', 'weeks from ', 'week after ')):
            return Day(words, None, weekday, 'ambiguous')
        if mod == 'next' and delta > 0:
            return Day(words, None, weekday, 'ambiguous')
        if mod == 'last':
            delta = delta % 7 - 7
        elif mod == 'next' or not mod:
            delta = delta % 7 or (7 if mod else 0)
        return Day(words, base + timedelta(days=delta), weekday)
    month = _MONTHS[(m['month'] or m['after']).lower()]
    token = (m['day'] or m['ordinal']).lower().replace('-', ' ')
    day = _ORD[token] if token in _ORD else int(token.rstrip('stndrh'))
    year = base.year
    if m['year']:
        year = int(m['year']) if m['year'].isdigit() else year + 1
    elif base.month >= 11 and month <= 2:
        year += 1  # year boundary; don't silently roll a missed deadline forward a year
    return Day(words, date(year, month, day))


def read(text: str, base: date, tokens: set[str]) -> tuple[list[Number], list[Day]]:
    numeric = not tokens.isdisjoint(_START) or _DIGIT.search(text)
    if tokens.isdisjoint(_DATE_CUES) and not ('-' in text and numeric):
        return numbers(text) if numeric else [], []
    days = []
    parts = []
    end = 0
    for m in _DATE.finditer(text):
        if m['bare'] and m[0] in ('may', 'march'):
            continue
        try:
            day = _read_date(m, base)
        except (ValueError, OverflowError):
            day = Day(m[0], None, problem='invalid')
        parts.append(text[end:m.start()])
        end = m.end()
        days.append(day)
    parts.append(text[end:])
    return numbers(' ; '.join(parts)) if numeric else [], days
