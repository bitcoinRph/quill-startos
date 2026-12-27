"""Small English value readers. Consume a whole expression once, never its substrings."""
from __future__ import annotations

import calendar
import re
from datetime import date, timedelta
from typing import NamedTuple


_SMALL = dict(zip('zero one two three four five six seven eight nine ten eleven twelve thirteen fourteen '
                  'fifteen sixteen seventeen eighteen nineteen'.split(), range(20)))
_TENS = dict(zip('twenty thirty forty fifty sixty seventy eighty ninety'.split(), range(20, 100, 10)))
_SCALE = {'hundred': 100, 'thousand': 1000, 'million': 1000000}
_DIGITS = {k: str(v) for k, v in _SMALL.items() if v < 10} | {'oh': '0'}
_SIMPLE = {'half': '0.5', 'dozen': '12', 'twice': '2', 'couple': '2', 'quarter': '0.25'}
_START = _SMALL.keys() | _TENS.keys() | _SIMPLE.keys() | {'a', 'oh', 'noon', 'midnight'}
_FRACTIONS = {'1/2': '0.5', '1/4': '0.25', '3/4': '0.75', '1/3': '1/3'}
_DENOMINATORS = {'half': 2, 'halves': 2, 'quarter': 4, 'fourth': 4, 'fifth': 5, 'eighth': 8, 'tenth': 10}
_CURRENCY = {name: symbol for symbol, names in (
    ('$', 'dollar dollars usd bucks buck'), ('€', 'euro euros eur'), ('£', 'pound pounds gbp')
) for name in names.split()}
_MULT = {'k': 3, 'm': 6, 'million': 6, 'thousand': 3}
_CODE = re.compile(r'\b(?:dial|call|phone|mobile|number|code|pin|extension|reach me|tel)\b', re.I)
_MONEY = re.compile(r'[$£€]|\b(?:usd|dollars?|bucks?|price|costs?|rent|fee|budget|deposit|paid|pay)\b', re.I)
_QUANTITY = re.compile(r'\b(?:cents?|percent|each|per|hours?|days?|minutes?|weeks?|months?|years?|people|staff|'
                       r'calls?|copies|orders?|boxes|items?|units?|seats?|pallets?|square|dozen|deadline|by|due|within)\b|%', re.I)
_TOKEN = re.compile(r'[aApP]\.[mM]\b\.?|\d{1,2}:[0-5]\d(?=\b|[aApP]\.?[mM]\b)|\d+(?:/\d+)+|\d+(?:\.\d+){2,}(?:,\d+)?|\d+\.\d{3},\d+|'
                    r'\d+(?:,\d{3})*(?:\.\d+)?(?:st|nd|rd|th)?|[^\W\d_]+|[^\w\s-]')


class Number(NamedTuple):
    key: str
    words: str
    # An empty display means no quantity or price cue for the omissions list.
    display: str
    alternatives: tuple[str, ...] = ()
    currency: str = ''
    period: str = ''
    endpoint: bool = False

    @property
    def readings(self):
        return (self.key, *self.alternatives)

    def keys(self, *, source=False):
        # Unspecified units can match either side. Explicit units must agree.
        if not self.currency:
            if self.words.lower().endswith(('%', 'percent', 'per cent')):
                yield '%' + self.key
                # A sub-unit percentage and a fraction differ by a factor of 100.
                if self.key.startswith('0.'):
                    return
            elif self.key.startswith('0.'):
                yield '%' + _scale(self.key, 2).rstrip('.')
        for key in self.readings:
            unit = self.currency
            if ':' in key:
                hour, minute = key.split(':')
                h = int(hour)
                unit = self.period or ('pm' if h > 12 else 'am' if h == 0 else '')
                key = f'{h % 12 or 12}:{minute}'
            yield unit + key
            if source and unit:
                yield key
            # A note with a named unit may also match a source without one.
            if (source and not unit and not self.words.lower().endswith(('%', 'percent', 'per cent'))) or (not source and unit):
                yield '?' + key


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
    # Only convert exact, terminating ratios. Do not round a third to 33%.
    numerator = 1 if w[start] == 'a' else _SMALL.get(w[start])
    if numerator:
        denominator = _DENOMINATORS.get(w[start + 1].removesuffix('s'))
        end = start + 2
        if w[start + 1:start + 3] == ['out', 'of']:
            denominator = _SMALL.get(w[start + 3])
            end = start + 4
        elif w[start + 1] == 'in':
            denominator = _SMALL.get(w[start + 2])
            end = start + 3
        if denominator in (2, 4, 5, 8, 10) and numerator < denominator:
            return str(numerator / denominator), end
    if w[start] == 'a' and w[start + 1] in ('third', 'couple'):
        return _SIMPLE.get(w[start + 1], '1/3'), start + 2
    if w[start] in _SIMPLE:
        return _SIMPLE[w[start]], start + 1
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
    # Add the entire hundreds group only once its multiplier is known.
    total = 0
    limit = 1000000000
    while True:
        if w[i] == 'hundred':
            n *= 100
            i += 1
            j = i + (w[i] == 'and')
            if w[j] in _SMALL or w[j] in _TENS:
                rest, i = _pair(w, j)
                n += rest
        if w[i] not in ('million', 'thousand') or _SCALE[w[i]] >= limit:
            break
        limit = _SCALE[w[i]]
        total += n * limit
        i += 1
        n = 0
        j = i + (w[i] == 'and')
        if w[j] not in _SMALL and w[j] not in _TENS:
            break
        n, i = _pair(w, j)
    return str(total + n), i


def _code(words, i, cue):
    # Preserve leading zeroes. Bound lookahead even for a line of 50,000 digits.
    parts = []
    end = j = i
    while j < i + 40:
        token = words[j]
        if cue and (token in _TENS or _SMALL.get(token, 0) >= 10):
            value, j = _pair(words, j)
            parts.append(str(value))
            end = j
            continue
        if token in _DIGITS:
            parts.append(_DIGITS[token])
        elif len(token) <= 4 and token.isascii() and token.isdigit():
            parts.append(token)
        elif token in ('(', ')', ',', '…', '—', '–') or (cue and token in ('.', 'pause')):
            j += 1
            continue
        else:
            break
        j += 1
        end = j
    digits = ''.join(parts)
    if len(digits) >= (4 if cue else 6) and len(parts) > 1 and (cue or len(parts) >= 3 or len(digits) <= 8):
        return digits, end
    return '', i


def _clock(w, start):
    special = {'noon': 'pm', 'midnight': 'am'}
    if w[start] in special:
        return '12:00', start + 1, special[w[start]]
    i = start + (w[start:start + 2] == ['a', 'quarter'])
    if w[i] in ('quarter', 'half'):
        minute, j = (15 if w[i] == 'quarter' else 30), i + 1
    elif re.fullmatch('[0-9]{1,2}', w[i]):
        minute, j = int(w[i]), i + 1
    else:
        minute, j = _pair(w, i)
    if not minute or minute >= 60:
        return None
    j += w[j] in ('minute', 'minutes')
    if w[j] not in ('to', 'till', 'til', 'past', 'after'):
        return None
    token = w[j + 1]
    hour = 12 if token in special else int(token) if re.fullmatch('[0-9]{1,2}', token) else _SMALL.get(token, 0)
    if (not 1 <= hour <= 12 or _QUANTITY.fullmatch(w[j + 2]) or w[j + 2] in _CURRENCY
            or w[j + 2] in _SCALE or w[j + 2] == 'working' or w[start-1] == 'from'):
        return None  # e.g. five to ten seats
    period = special.get(token, '')
    end = j + 2
    if w[j] in ('to', 'till', 'til'):
        # The stated period belongs to the upcoming hour, not the result.
        if hour == 12 and w[end] in ('am', 'pm'):
            period = w[end]
            end += 1
        hour, minute = (hour - 1) or 12, 60 - minute
        if period:
            period = 'am' if period == 'pm' else 'pm'
    return f'{hour}:{minute:02}', end, period


def _group(w, start):
    n, i = _pair(w, start)
    if n and (w[i] in _TENS or _SMALL.get(w[i], 0) >= 10 or
              (w[i] in ('oh', 'zero') and w[i + 1] in _DIGITS)):
        if w[i] in ('oh', 'zero'):
            rest, end = int(_DIGITS[w[i + 1]]), i + 2
        else:
            rest, end = _pair(w, i)
        readings = [str(n * 100 + rest), f'{n}.{rest:02}'.rstrip('0').rstrip('.')]
        if n <= 12 and rest < 60:
            readings.insert(0, f'{n}:{rest:02}')
        return readings[0], end, tuple(readings[1:])
    return *_spoken(w, start), ()


def _scale(key, places):
    whole, _, tail = key.partition('.')
    result = (whole + tail[:places].ljust(places, '0')).lstrip('0') or '0'
    return result + ('.' + tail[places:] if tail[places:] else '')


def _price(w, i, key, currency):
    named = w[i] in _CURRENCY
    if named:
        currency = _CURRENCY[w[i]]
        i += 1
    if w[i] in ('cent', 'cents') and key.isdigit() and len(key) <= 2:
        return ('0.' + key.zfill(2)).rstrip('0').rstrip('.'), i + 1, currency or '$'
    if currency and key.isdigit():
        j = i + (w[i] == 'and')
        if re.fullmatch('[0-9]{1,2}', w[j]):
            cents, end = int(w[j]), j + 1
        else:
            cents, end = _pair(w, j)
        explicit = w[end] in ('cent', 'cents')
        if cents is not None and (explicit or (named and j == i and cents >= 10 and w[end] not in _SCALE)):
            return f'{key}.{cents:02}'.rstrip('0').rstrip('.'), end + int(explicit), currency
    return key, i, currency


def numbers(text: str) -> list[Number]:
    matches = list(_TOKEN.finditer(text))
    words = [m[0].lower().replace('.', '') if m[0][0] in 'aApP' else m[0].lower() for m in matches] + [''] * 5
    out = []
    last = -1
    i = 0
    while i < len(matches):
        raw = words[i]
        start = i
        if raw not in _START and not ('0' <= raw[0] <= '9'):
            i += 1
            continue
        a = matches[start].start()
        before = text[max(0, a - 40):a]
        cue = bool(_CODE.search(before))
        key, i = _code(words, i, cue) if cue or raw in _DIGITS or raw.isdigit() else ('', i)
        alternatives = ()
        period = ''
        clock = None if key else _clock(words, i)
        if clock:
            key, i, period = clock
        elif not key:
            if raw in _START:
                key, i, alternatives = _group(words, i)
            else:
                i += 1
                if not raw.isascii() or raw.endswith(('st', 'nd', 'rd', 'th')):
                    continue
                if raw.count('.') > 1 or '/' in raw and raw not in _FRACTIONS or '.' in raw and ',' in raw.partition('.')[2]:
                    continue
                key = _FRACTIONS.get(raw, raw.replace(',', ''))
                if '.' in key:
                    key = key.rstrip('0').rstrip('.')
                elif ':' in key:
                    key = '0' + key[2:] if key.startswith('00') else key.lstrip('0')
                elif len(key) <= 2 and re.fullmatch('[0-5][0-9]', words[i]) and (
                        words[i + 1] in ('am', 'pm') or words[start - 1] == 'at'):
                    key = f'{int(key)}:{words[i]}'
                    i += 1
        if not key or (a and text[a - 1].isalnum()):
            continue
        currency = ''
        prefix = words[start - 1]
        if prefix in ('$', '€', '£', 'usd', 'eur', 'gbp'):
            currency = _CURRENCY.get(prefix, prefix)
            a = matches[start - 1].start()
        if words[i] in _MULT and key.replace('.', '').isdigit() and (
                words[i] != 'm' or matches[i].start() == matches[i - 1].end()):
            if not currency and words[i] == 'k' and '.' in raw:
                i += 1  # leave bare decimal k of unknown unit alone
                continue
            key = _scale(key, _MULT[words[i]])
            i += 1
        if words[i:i + 2] == ['in', 'the'] and words[i + 2] in ('morning', 'afternoon', 'evening'):
            period = 'am' if words[i + 2] == 'morning' else 'pm'
        elif words[i] in ('am', 'pm'):
            period = words[i]
            i += 1
        if key.isdigit() and len(key) <= 2 and 1 <= int(key) <= 12:
            if period:
                key = f'{int(key)}:00'
            elif prefix in ('at', 'around', 'until', 'before', 'after', 'by') or words[i] == 'o':
                alternatives = (f'{int(key)}:00',)
        if period and ':' in key:
            alternatives = ()
        unit_word = words[i]
        key, i, currency = _price(words, i, key, currency)
        if words[i:i + 2] == ['per', 'cent']:
            unit_word = 'percent'
            i += 2
        elif words[i] in ('%', 'percent', 'dollars', 'usd'):
            i += 1
        b = matches[i - 1].end()
        if b < len(text) and text[b].isalnum():
            continue
        context = text[max(0, a - 30):b + 25]
        # Prefer the adjacent unit over a nearby price ("3 seats at $100").
        direct = bool(currency)
        unit = _QUANTITY.fullmatch(unit_word)
        quantity = unit or (key != '1' and unit_word.endswith('s'))
        monthly = words[i] in ('a', 'per') and words[i + 1] == 'month'
        money = direct or (not quantity and (monthly or _MONEY.search(context) or
                           (words[i - 1] == 'hundred' and _MONEY.search(text[max(0, a - 65):a]))))
        display = ''
        whole, dot, cents = key.partition('.')
        if not direct and (unit_word in ('problems', 'things') or
                           unit_word == 'minutes' and before.lower().endswith('about ')):
            pass
        elif key == '1' and raw == 'one' and not (direct or unit):
            pass  # A pronoun like “which one?” isn't evidence of a quantity.
        elif money and alternatives:
            display = text[a:b]
        elif money and len(whole) <= 12 and whole.isdigit() and len(cents) <= 2:
            symbol = currency or '$'
            display = f'{symbol}{int(whole):,}' + ('.' + cents.ljust(2, '0') if dot else '')
        elif _QUANTITY.search(context) or (quantity and len(unit_word) > 3):
            display = key + ('%' if unit_word in ('%', 'percent') else '')
        elif 3 <= len(whole) <= 12 and whole.isdigit() and not whole.startswith('0') and not cue:
            display = key  # a magnitude is worth reviewing; don't guess a currency
        number = Number(key, text[a:b], text[a:b] if alternatives and display else display, alternatives, currency, period)
        if out and text[last:a].strip().lower() in ('and', 'to', '–', '-'):
            prev = out[-1]
            before_pair = text[max(0, last-len(prev.words)-32):last-len(prev.words)].lower().rstrip()
            if text[last:a].strip().lower() != 'and' or before_pair.endswith('between'):
                scale = next((_MULT[t] for t in words[start:i] if t in _MULT), None)
                if scale and prev.key.isdigit() and len(prev.key) < 4:
                    full = _scale(prev.key, scale)
                    prev = prev._replace(key=full, display=full, currency=prev.currency or currency)
                if (before_pair.endswith('from') and prev.key.isdigit() and key.isdigit()
                        and len(prev.key) <= 2 and len(key) <= 2 and 1 <= int(key) < int(prev.key) <= 12):
                    prev = prev._replace(alternatives=(f'{prev.key}:00',))
                    number = number._replace(alternatives=(f'{key}:00',))
                out[-1] = prev._replace(endpoint=True)
                number = number._replace(endpoint=not before_pair.endswith(('up from', 'down from')))
        out.append(number)
        last = b
    return out


def join_numbers(segments, hidden):
    """A segment break within one spoken number is not a second price."""
    rows = list(segments)
    for i in range(1, len(rows)):
        left, right = rows[i-1:i+1]
        if i in hidden or i-1 in hidden or left['speaker'] != right['speaker'] or right['start_ms'] - left['start_ms'] > 8000:
            continue
        a, b = left['text'].rstrip(), right['text'].lstrip()
        if not a or not b or a.rsplit(None, 1)[-1].lower() not in _START | _SCALE.keys():
            continue
        first = b.split(None, 1)[0].lower().rstrip('.,')
        if first not in _TENS and first not in _SMALL and first not in _SCALE:
            continue
        joined = a[-96:] + ' ' + b[:96]
        boundary = min(len(a), 96)
        for n in numbers(joined):
            start = joined.find(n.words)
            if start < boundary and start + len(n.words) > boundary+1:
                # Only carry the continuation sentence back to the first
                # timestamp, never the speaker's next question or promise.
                first, *rest = re.split(r'(?<=[.!?;])\s+', b, maxsplit=1)
                rows[i-1] = dict(left, text=a + ' ' + first)
                rows[i] = dict(right, text=rest[0] if rest else '')
                break
    return rows


_MONTHS = dict(zip('january february march april may june july august september october november december'.split(), range(1, 13)))
_WEEK = dict(zip('monday tuesday wednesday thursday friday saturday sunday'.split(), range(7)))
_REL = {'today': 0, 'tonight': 0, 'day after tomorrow': 2, 'tomorrow': 1, 'yesterday': -1}
_ORD = dict(zip('first second third fourth fifth sixth seventh eighth ninth tenth eleventh twelfth thirteenth '
                'fourteenth fifteenth sixteenth seventeenth eighteenth nineteenth twentieth'.split(), range(1, 21)))
_ORD.update({'twenty ' + name: 20 + n for name, n in _ORD.items() if n < 10})
_ORD.update({'thirtieth': 30, 'thirty first': 31})
_MONTH = '|'.join(_MONTHS)
_DAY = r'(?:\d{1,2}(?:st|nd|rd|th)?|' + '|'.join(_ORD).replace(' ', r'[ -]') + ')'
_ORDINAL = re.compile(r'\b(?:\d{1,2}(?:st|nd|rd|th)|' + '|'.join(_ORD).replace(' ', r'[ -]') + r')\b', re.I | re.ASCII)


def ordinals(text):
    return {int(t[:-2]) if t[0].isdecimal() else _ORD[t.lower().replace('-', ' ')] for t in _ORDINAL.findall(text)}


def nearby_months(days):
    return {_MONTHS[w] for d in days for w in d.words.lower().split() if w in _MONTHS}


def scaled_keys(numbers, words):
    """Support shorthand only in the presence of one unambiguous local scale."""
    scales = {_MULT[w.rstrip('s')] for w in words if w.rstrip('s') in _MULT}
    if len(scales) != 1:
        return
    power, = scales
    for n in numbers:
        if (not n.currency and n.key.isdigit() and 0 < len(n.key) <= 3 and not n.alternatives
                and not n.words.endswith(('%', 'percent'))):
            yield from n._replace(key=n.key + '0'*power).keys(source=True)


_WEEKS = {'a': 1, **_SMALL, **_TENS}
_WEEKS.update({f'{t} {u}': n + m for t, n in _TENS.items() for u, m in _SMALL.items() if 0 < m < 10})
_DATE = re.compile(
    rf'\b(?:(?P<iso>\d{{4}}-\d\d-\d\d)|(?:(?P<weeks>{"|".join(_WEEKS).replace(" ", "[ -]")}|\d{{1,3}}) +weeks?|(?P<fortnight>a fortnight)) +'
    rf'(?:from +(?P<anchor>today|tomorrow|now)|(?:on|from|come) +(?P<target>{"|".join(_WEEK)}))|'
    rf'(?P<rel>{"|".join(_REL)})|'
    rf'in (?P<count>{"|".join(_SMALL)}|\d{{1,3}}) (?P<unit>weeks?|days?)|'
    r"(?P<eve>new year['’]?s eve)|(?P<end>end of (?:the |this )?month)|"
    rf'(?:(?P<mod>next|last|this) +)?(?P<weekday>{"|".join(_WEEK)})|'
    rf'(?:(?P<month>{_MONTH}) +(?:the +)?(?P<day>{_DAY})|(?P<ordinal>{_DAY}) +of +(?P<after>{_MONTH}))'
    rf'(?:,? +(?P<year>\d{{4}}|next year))?|(?P<bare>{_MONTH})|'
    rf'(?P<partial>(?:the |by |on ){_DAY}|\d{{1,2}}(?:st|nd|rd|th))(?! +of +(?:{_MONTH})))\b', re.I | re.ASCII)
_DATE_CUES = _MONTHS.keys() | _WEEK.keys() | _REL.keys() | {'in', 'eve', 'month', 'the', 'on', 'by', 'from'}
_DIGIT = re.compile('[0-9]')


class Day(NamedTuple):
    words: str
    when: date | None
    weekday: int | None = None
    problem: str = ''
    ordinal: int | None = None


def _read_date(m, base):
    words = m[0]
    if m['weeks'] or m['fortnight']:
        t = (m['weeks'] or 'two').lower().replace('-', ' ')
        weeks = int(t) if t.isdigit() else _WEEKS[t]
        days = (_WEEK[m['target'].lower()] - base.weekday()) % 7 if m['target'] else int(m['anchor'].lower() == 'tomorrow')
        if m['target'] and not days:
            return Day(words, None, base.weekday())  # the count could start today or next week
        return Day(words, base + timedelta(weeks=weeks, days=days))
    if m['partial']:
        return Day(words, None, ordinal=next(iter(ordinals(words))))
    if m['eve']:
        return Day(words, date(base.year, 12, 31))
    if m['end']:
        return Day(words, base.replace(day=calendar.monthrange(base.year, base.month)[1]))
    if m['count']:
        t = m['count'].lower()
        n = int(t) if t.isdigit() else _SMALL[t]
        return Day(words, base + timedelta(days=n * (7 if m['unit'].lower().startswith('week') else 1)))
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
        prefix = m.string[max(0, m.start() - 40):m.start()]
        if mod == 'next' and delta > 0 or re.search(r'\b(?:weeks?|fortnight) +(?:from|after|on|come) +$', prefix, re.I):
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
    if tokens.isdisjoint(_DATE_CUES) and not ('-' in text and numeric or _DIGIT.search(text)):
        return numbers(text) if numeric else [], []
    days = []
    parts = []
    end = 0
    for m in _DATE.finditer(text):
        if m['partial'] and (not ordinals(m[0]) or text[m.end():m.end() + 6].lower().startswith((' year', ' week', ' time'))):
            continue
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
