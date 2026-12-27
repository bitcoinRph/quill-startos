"""Subject-scoped schedule evidence. Keep the spoken precision; never infer a task date here."""
import re
from collections import defaultdict
from typing import NamedTuple

from . import _note_claims as claims
from ._note_turns import close
from ._note_values import Number, _MONEY, _MONTHS, _WEEK, ordinals


_EVENT = re.compile(r'\b(?:open(?:s|ing)?|clos(?:e|es|ing)|starts?|begins?|ends?|finish(?:es)?|runs?|'
                    r'arriv(?:e|es|al)|leaves?(?! [^.;!?]{0,36}\bbefore\b)|depart(?:s|ure)?|lands?|comes?|coming|be there|be here|'
                    r'check[ -]?in|pick[ -]?up|drop[ -]?off|ship(?:s|ment)?|deliver(?:s|y)?|visit[s]?|'
                    r'meet(?:s|ing)?|appointment|event|session|conference|interview|tour|next call|'
                    r'booked|scheduled|set for|takes? place|due|deadline|by(?! the way))\b', re.I)
_WHEN = re.compile(r'\b(?:(?:is|are|will be)(?: on| at| for)?|until|have an? [\w -]{1,40} (?:on|at))\s*(?:the )?$', re.I)
_PAST = re.compile(r'\b(?:was|were|had|yesterday|ago|last|earlier|previously|already|used to|met|took place|'
                   r'started|opened|closed|ended|began|went|arrived|came|left|departed|delivered|visited)\b', re.I)
_UNSET = re.compile(r"\?|\b(?:if|unless|maybe|perhaps|might|could|would|should|possibly|tentative|unsure|"
                    r"or|not|never|\w+n['’]t|originally|old|suggest|proposed|instead of|rather than)\b", re.I)
_CANCEL = re.compile(r"\b(?:cancel(?:led|ed)?|scrap|scratch|forget|called off|withdrawn|postponed|off the table|"
                     r"no longer|is (?:off|out|wrong)|won['’]t work|doesn['’]t work|never mind)\b", re.I)
_CURRENT = re.compile(r"\b(?:(?:this|today['’]s|our current) (?:call|meeting|recording|conversation)|"
                      r"(?:call|meeting) (?:we['’]re on|started)|right now|it['’]s now|good (?:morning|evening))\b", re.I)
_CHANGE = re.compile(r"\b(?:rescheduled?|moved?|push(?:ed)?|shift(?:ed)?|changed?|now|instead|"
                     r"actually|sorry|correction|make (?:that|it)|i mean|^no(?=[,.:]))\b", re.I)
_NEGATED = re.compile(r"\b(?:not|never|ignore|don't)(?: use)?\s+", re.I)
_REQUEST = re.compile(r'^(?:actually[, ]+)?(?:move|push|reschedule|change)\b', re.I)
_GENERIC = set('at on now scheduled schedule set booked time date going come comes coming here there will '
               'morning evening afternoon night instead correction move moved push pushed shift shifted changed '
               'change rescheduled reschedule start starts begin begins end ends happens takes place mean '
               'cancel cancelled canceled called off scrap scratch forget postponed still next wrong use ignore'.split())
_ROLES = {word: role for role, words in {
    'open': 'open opens opening', 'close': 'close closes closing', 'due': 'deadline due',
    'meet': 'meet meets meeting meetings', 'visit': 'visit visits', 'deliver': 'delivery deliver delivers',
    'arrive': 'arrival arrive arrives', 'depart': 'leaves leave depart departs departure',
}.items() for word in words.split()}
_SHORT: dict[str, str] = {word[:3]: word for word in (*_WEEK, *_MONTHS) if len(word) > 3}
_SHORT.update(tues='tuesday', thurs='thursday', sept='september')
_ABBR = re.compile(r'\b(' + '|'.join(_SHORT) + r')\b\.?', re.I)
_DAY_FIRST = re.compile(r'\b(\d{1,2}(?:st|nd|rd|th)?) +(' + '|'.join(_MONTHS) + r')\b', re.I)
_NUMERIC = re.compile(r'\b(0?[1-9]|1[012])/(\d{1,2})(?:/(\d{4}))?\b(?!/)', re.ASCII)
_MONTH_NAMES = tuple(_MONTHS)
_BREAK = re.compile(r'(?<=[.!?;])\s+|,?\s+(?:and|but)\s+', re.I)


class Topic(NamedTuple):
    names: frozenset
    roles: frozenset

    def matches(self, other):
        # Shared scheduling verbs alone don't identify two named events.
        if self.roles and other.roles and self.roles.isdisjoint(other.roles):
            return False
        if self.names and other.names:
            return not self.names.isdisjoint(other.names)
        return bool(self.roles & other.roles or self == other)


def _topic(f):
    words = claims.subject(f) - _GENERIC
    roles = {_ROLES[w] for w in words if w in _ROLES}
    if 'meeting' in f.spoken.split():  # a search stopword
        roles.add('meet')
    return Topic(frozenset(words - _ROLES.keys()), frozenset(roles))


def clocks(f, *, shorthand=False):
    money = _MONEY.search(f.spoken) and not re.search(r'\bat\b', f.spoken)
    for n in f.numbers:
        if n.currency or n.words.endswith('%'):
            continue
        if n.alternatives and money:
            continue  # a spoken group may be a price, not an hour and minutes
        key = next((k for k in n.readings if ':' in k), None)
        if not key and shorthand and re.fullmatch(r'0?[1-9]|1[0-2]', n.key) and not n.display:
            key = n.key + ':00'
        if key and int(key.partition(':')[0]) < 24:
            yield n._replace(key=key, alternatives=())


def _keys(value, spoken):
    if isinstance(value, Number):
        yield from value.keys(source=spoken)
    elif value.when:
        yield value.when
        yield ('partial' if spoken else 'full', value.when.day)
    elif value.ordinal:
        yield ('full' if spoken else 'partial', value.ordinal)
        yield ('ordinal', value.ordinal)
    elif value.weekday is not None:
        yield ('weekday', value.weekday)


class Index:
    """A note must put the time and its subject together, not just in the same draft."""
    def __init__(self):
        self.notes = defaultdict(set)

    def record(self, text, lookup):
        text = _ABBR.sub(lambda m: _SHORT[m[1].lower()], text)
        text = _DAY_FIRST.sub(r'\1 of \2', text)
        text = _NUMERIC.sub(lambda m: f'{_MONTH_NAMES[int(m[1])-1]} {m[2]} {m[3] or ""}', text)
        for clause in _BREAK.split(text):
            fact = lookup(clause)
            if not fact.days and not fact.numbers:
                continue
            topic = _topic(fact)
            self._remember(topic, (*fact.days, *clocks(fact, shorthand=True)))

    def _remember(self, topic, values):
        for value in values:
            for key in _keys(value, False):
                self.notes[key].add(topic)

    def missing(self, slot):
        for value in slot.values:
            if not any(slot.topic.matches(t) for key in _keys(value, True) for t in self.notes.get(key, ())):
                yield value.words
        self._remember(slot.topic, slot.values)  # one quote per equivalent mention


class Slot(NamedTuple):
    topic: Topic
    values: tuple

    def offer(self, add, segment, words):
        rank = 0 if self.topic.names or self.topic.roles - {'due'} else 1
        row = claims.corrected_quote(segment)
        text = re.sub(r'^no[,.:]\s*', '', row['text'], flags=re.I)
        add(rank, ('deadline', self), dict(row, text=text), 'deadline', ', '.join(words), words[0],
            no_add=bool(_REQUEST.match(text)))


def slots(parts, base):
    """Keep a short correction attached to its event. A distant change must name it."""
    active, last, blocked = {}, {}, set()
    rows = [row for _, row, _ in parts]
    for i, (_, row, f) in enumerate(parts):
        text = row['text']
        change = _CHANGE.search(text)
        recent = active.get(i-1) if i and close(rows, i-1, i) else None
        shorthand = bool(change and recent and any(isinstance(v, Number) for v in recent.values))
        times = tuple(clocks(f, shorthand=shorthand))
        days = [d for d in f.days if d.when or d.ordinal or d.weekday is not None]
        cancel = _CANCEL.search(text)
        if not (days or times or cancel):
            continue
        topic = _topic(f)
        if recent and _NEGATED.search(text):
            old = {key for v in recent.values for key in _keys(v, True)}
            cancel = cancel or any(key in old for w in (*days, *times) for key in _keys(w, False))
        previous = None
        if cancel or change:
            previous = max((last[w] for w in topic.names if w in last and last[w] in active
                            and topic.matches(active[last[w]].topic)), default=None)
            if previous is None and recent:
                prior = recent.topic
                if not topic.names or not prior.names or topic.matches(prior):
                    previous = i-1
            if previous is not None:
                topic = active.pop(previous).topic
                blocked.add(previous)
        if (cancel and not change or _CURRENT.search(text)
                or _PAST.search(text) and not change or any(d.when and d.when < base for d in days)):
            if days or times:
                blocked.add(i)
            continue
        if not (days or times) or _UNSET.search(text):
            continue
        prefix = text.partition((days or times)[0].words)[0]
        if not (previous is not None or _EVENT.search(text) or topic.names and _WHEN.search(prefix)
                or days and len(ordinals(text)) > 1):
            continue
        active[i] = Slot(topic, (*days, *times))
        for word in topic.names:
            last[word] = i
    return active, blocked
