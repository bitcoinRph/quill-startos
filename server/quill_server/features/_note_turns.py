"""Bounded exchanges used by the private note checker. Never infer a reply across a long gap."""
import re


_REQUEST = re.compile(r"\b(?:(?:can|could|would|will) you|please|you (?:send|take|handle)|"
                      r"(?:send|mail|invoice|bring|tell|show) (?:me|us)|(?:need|want) you to|"
                      r"(?:hand|pass|assign|delegate) (?:it|this|that) to)\b", re.I)
_TAKE = re.compile(r"\b(?:i(?: will|['’]ll| can| accept)|will do|count me in|i['’]m on it|leave it (?:to|with) me|"
                   r"you(?:['’]ll| will) (?:get|have|receive)|i(?:['’]ve| have) got (?:it|this))\b", re.I)
_DECLINE = re.compile(r"\bi (?:can['’]t|cannot|won['’]t|will not|decline|am unable|can not)\b", re.I)
_YES = re.compile(r"^(?:yes|sure|okay|ok|absolutely|of course|fine|sounds good|agreed|makes sense|"
                  r"that works|let['’]s do (?:it|that)|perfect|right|deal|exactly|great)\b", re.I)
_ANSWER = re.compile(r"^(?:yes|no|let['’]s do it|we (?:should|will|can)|go with that|wait|do it)[.! ]*$", re.I)
_UNCLEAR = re.compile(r"\b(?:maybe|not sure|don['’]t know|haven['’]t decided|depends|undecided|perhaps)\b", re.I)
_NEGATIVE = re.compile(r"^(?:no(?:pe)?\b|not (?:that|anymore)|never mind|forget (?:it|that)|scratch (?:that|it)|"
                       r"cancel (?:it|that)|please don['’]t|i (?:can['’]t|cannot) change|we won['’]t)|"
                       r"\b(?:no longer|there (?:is|will be) no|off the table|not approved|leave it off|"
                       r"keep the \w+[,;]|rejected|withdrawn|just kidding|joking|only kidding)\b", re.I)
_CHAT = re.compile(r"\b(?:(?:hear|see) (?:me|us|my|the screen)|sound check|mic(?:rophone)? check|test(?:ing)? the mic|"
                   r"how are you|how was your|can you believe|half[ -]?time|score[ds]?|won (?:by|the|their|\d)|"
                   r"lost by|final score|nil|weather|degrees|sunny|rain(?:ing)?|snow(?:ing)?|forecast|minus \w+|"
                   r"years? old|year-old|aged? \w+|turned \w+ today)\b", re.I)
_SOCIAL = re.compile(r"\b(?:kids?|family|husband|wife|son|daughter|vacation|dinner|weekend|game|bet|restaurant|drove)\b", re.I)


def close(rows, i, j):
    return j < len(rows) and rows[j]['start_ms'] - rows[i]['start_ms'] <= 20000


def matches(owner, row):
    speaker = row['speaker'].strip().casefold()
    return owner in (speaker, speaker.partition(' ')[0])


_PROMISE = re.compile(r"^(?:(?:yes|ok(?:ay)?|sure|fine|great|so)[,!. ]+)?(?:i(?: will|['’]ll)|"
                      r"you(?: will|['’]ll) (?:get|have|receive))\b", re.I)
_HEDGE = re.compile(r"\b(?:if|unless|when|while|until|before|not|never|or|might|try|hope|aim|plan to|"
                    r"last|was|were|had|already|yesterday|every|instead|but|for|during|since|then|"
                    r"regarding|about|scheduled|starting|won['’]t|can['’]t|away|out of town)\b", re.I)
_BACK_OUT = re.compile(r"\b(?:no|not|out|away|unavailable|unable|can['’]t|cannot|won['’]t|instead|"
                       r"scratch that|cancel|forget it|never mind|can you|could you|changed my mind|"
                       r"decline|refuse|take that back|back out)\b", re.I)


def commitment_sentences(name, linked, rows, facts, terms):
    """Only a speaker's own promise or a request accepted on the very next turn."""
    if len(linked) != 1:
        return
    i, = linked
    own = matches(name, rows[i])
    pair = exchange(i, rows, facts, terms) if not own else None
    if not own and (pair != (i, i+1) or not matches(name, rows[i+1])):
        return
    if not own:
        answer = rows[i+1]['text'].strip()
        if _HEDGE.search(answer) or _UNCLEAR.search(answer):
            return
        # A reply can start another promise using the very same verb.
        rest = facts[i+1].terms - {w for d in facts[i+1].days for w in d.words.casefold().split()}
        rest -= {'yes', 'sure', 'okay', 'fine', 'absolutely', 'agreed', 'course', 'will'}
        if rest - terms or (rest and not terms <= rest and not re.search(r'\b(?:it|that|this|them)\b', answer, re.I)):
            return
    end = i if own else i+1
    for j in range(i, min(len(rows), end+3)):
        if close(rows, end, j) and matches(name, rows[j]) and _BACK_OUT.search(rows[j]['text']):
            return
    for j in range(i, end+1):
        for sentence in re.split(r'(?<=[.!?;])\s+', rows[j]['text'].strip()):
            if _HEDGE.search(sentence) or _UNCLEAR.search(sentence):
                continue
            if matches(name, rows[j]):
                if _PROMISE.match(sentence) and '?' not in sentence:
                    yield sentence, j != i
            elif _REQUEST.search(sentence):
                yield sentence, False


def exchange(i, rows, facts, terms):
    """Return (request, acceptance). The requester can also make a separate promise."""
    for k in range(i, min(i + 3, len(rows))):
        text = rows[k]['text']
        if not _REQUEST.search(text) or not close(rows, i, k + 1):
            continue
        for j in range(k + 1, min(k + 3, len(rows))):
            reply = rows[j]
            if not close(rows, i, j) or rows[k]['speaker'] == reply['speaker']:
                continue
            answer = reply['text'].strip()
            if _DECLINE.search(answer) or _UNCLEAR.search(answer) or answer.endswith('?'):
                break
            if not (_TAKE.search(answer) or _YES.match(answer)):
                break
            if not terms & (facts[k].terms | facts[j].terms):
                break
            if k != i:
                # The turn after a promise can start a different task. A
                # common verb or a count alone cannot transfer ownership.
                common = terms & facts[i].terms & (facts[k].terms | facts[j].terms)
                if not common - {'one', 'send', 'take', 'make', 'today', 'tomorrow'} or not _TAKE.search(answer):
                    break
            # An unrelated promise with a day is not an acceptance. Allow a
            # short assent or a reference back to the thing requested.
            if not terms & facts[j].terms and not re.search(r'\b(?:it|that|this|them|those)\b', answer, re.I):
                rest = facts[j].terms - {'yes', 'sure', 'okay', 'fine', 'absolutely', 'agreed', 'course', 'will'}
                if rest - {w for d in facts[j].days for w in d.words.casefold().split()}:
                    break
            if _YES.match(answer) and not _TAKE.search(answer) and re.search(r'\b(?:but|except)\b', answer, re.I):
                break
            return k, j
    return None


def owner_evidence(name, linked, rows, facts, terms):
    """An explicit speaker or hand-off beats mere presence on the call."""
    for i in sorted(linked):
        pair = exchange(i, rows, facts, terms)
        if pair:
            k, j = pair
            if matches(name, rows[j]):
                return False, j
            # Distinguish a separate promise in the same turn from the request.
            if matches(name, rows[k]) and terms & facts[k].terms - facts[j].terms and _TAKE.search(rows[k]['text']):
                request = _REQUEST.search(rows[k]['text'])
                if request and not terms.intersection(re.findall(r'\w+', rows[k]['text'][request.start():].lower().split(',')[0])):
                    return False, k
            return True, j
    if len(linked) != 1:
        return None, None
    i, = linked
    row = rows[i]
    text = row['text']
    if _DECLINE.search(text) and matches(name, row):
        return True, i
    if _REQUEST.search(text):
        if close(rows, i, i+1) and matches(name, rows[i+1]) and _DECLINE.search(rows[i+1]['text']):
            return True, i+1
        if matches(name, row) and not _TAKE.search(text):
            return True, i
    if _TAKE.search(text) and not _DECLINE.search(text):
        return not matches(name, row), i
    if _UNCLEAR.search(text) or re.search(r'\b(?:somebody|someone|anyone) (?:has|needs|ought) to\b', text, re.I):
        return True, i
    return None, None


def settled(linked, rows, facts, terms):
    for i in linked:
        if not close(rows, i, i+2) or '?' not in rows[i]['text']:
            continue
        answer, assent = rows[i+1:i+3]
        if answer['speaker'] == rows[i]['speaker'] or assent['speaker'] != rows[i]['speaker']:
            continue
        topic = terms & facts[i].terms - {'time', 'thing', 'issue', 'question', 'need', 'want', 'now'}
        reply = answer['text'].strip()
        if (topic and _YES.match(assent['text'].strip()) and '?' not in reply and not _UNCLEAR.search(reply)
                and not re.search(r'\b(?:might|could|possibly|unsure|decide later)\b', reply, re.I)
                and (topic & facts[i+1].terms or _ANSWER.match(reply))):
            return answer
    return None


def rejected(rows, facts):
    """Map an offer to its refusal, not to an arbitrary later negative remark."""
    refused = {}
    for i, f in enumerate(facts[:-1]):
        if not (f.days or f.numbers or _REQUEST.search(rows[i]['text'])):
            continue
        for j in range(i+1, min(i+3, len(rows))):
            text = rows[j]['text'].strip()
            if not close(rows, i, j) or not _NEGATIVE.search(text):
                continue
            if j == i+1 or ('joking' in facts[j].terms and f.terms & facts[j].terms):
                refused[i] = j
                break
    return refused


def chatter(text):
    return bool(_CHAT.search(text))


def low_priority(text):
    return bool(_SOCIAL.search(text))
