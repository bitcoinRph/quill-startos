"""Bounded exchanges used by the private note checker. Never infer a reply across a long gap."""
import re

from ._note_claims import duty


_REQUEST = re.compile(r"\b(?:(?:can|could|would|will) you|please|you (?:send|take|handle)|"
                      r"(?:send|mail|invoice|bring|tell|show) (?:me|us)|(?:need|want) you to|"
                      r"(?:hand|pass|assign|delegate) (?:it|this|that) to)\b", re.I)
_FUTURE = r"i(?: will|['’]ll| can(?!['’]t)|(?: am|['’]m) going to)|let me(?! know)"
_DELIVERY = r"you(?:['’]ll| will) (?:get|have|receive)"
_TAKE = re.compile(rf"\b(?:{_FUTURE}|{_DELIVERY}|i accept|will do|count me in|i['’]m on it|leave it (?:to|with) me|"
                   r"i(?:['’]ve| have) got (?:it|this))\b", re.I)
_DECLINE = re.compile(r"\bi (?:can['’]t|cannot|won['’]t|will not|decline|am unable|can not)\b", re.I)
_YES = re.compile(r"\b(?:yes|sure|okay|ok|absolutely|of course|fine|sounds good|agreed|makes sense|"
                  r"that works|let['’]s do (?:it|that)|perfect|right|deal|exactly|great)\b", re.I)
_ANSWER = re.compile(r"^(?:yes|no|let['’]s do it|we (?:should|will|can)|go with that|wait|do it)[.! ]*$", re.I)
_UNCLEAR = re.compile(r"\b(?:maybe|not sure|don['’]t know|haven['’]t decided|depends|undecided|perhaps)\b", re.I)
_NEGATION = re.compile(r"\b(?:no|nope|not|never|cannot|\w+n['’]t)\b", re.I)
_PROCEED = re.compile(r"\b(?:go ahead|book it)\b", re.I)
_NEGATIVE = re.compile(r"^(?:no\b(?!\s+(?:problem|worries|trouble|bother|rush|hurry|objection|issue|doubt|later than)\b)|"
                       r"nope\b|not (?:that|anymore)|never mind|forget (?:it|that)|scratch (?:that|it)|"
                       r"cancel (?:it|that)|please don['’]t|we won['’]t)|"
                       r"\b(?:no longer|off the table|not approved|rejected|withdrawn|just kidding|joking|only kidding)\b", re.I)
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


_PROMISE = re.compile(rf"^(?:{_FUTURE}|{_DELIVERY}|will do)\b", re.I)
_UPPER = re.compile(r'\b(?:no later than|(?:by|before) (?:the )?end of)\b', re.I)
_HEDGE = re.compile(r"\b(?:if|unless|when|while|until|before|not|never|or|might|try|hope|aim|plan to|"
                    r"last|was|were|had|already|yesterday|every|each|instead|but|for|during|since|then|"
                    r"could have|would have|possibly|probably|only|except|assuming|provided|subject to|"
                    r"regarding|about|scheduled|starting|won['’]t|can['’]t|away|out of town)\b", re.I)
_BACK_OUT = re.compile(r"\b(?:no(?! later than)|not|out|away|unavailable|unable|can['’]t|cannot|won['’]t|instead|"
                       r"scratch that|cancel|forget|scrap|never mind|can you|could you|changed my mind|"
                       r"decline|refuse|take that back|back out|lied|kidding|joking|don['’]t)\b", re.I)
_MOVE = re.compile(r'\b(?:move|push|change|postpone|delay|reschedule|make (?:it|that)|instead|scratch|cancel|scrap|forget)\b', re.I)
_DELEGATE = re.compile(r"\b(?:(?:he|she|they|we)(?: will| can|['’]ll)|"
                       r"(?:have|get|ask|let) (?:him|her|them|someone|somebody))\b", re.I)
_CONDITION = re.compile(r'^(?:only |but )?(?:if|unless|assuming|provided)\b', re.I)
_RESCHEDULE = re.compile(r'^(?:actually|correction|sorry|wait|rather|on|by|how about)\b', re.I)


def _answer_body(answer):
    yes = _YES.match(answer)
    return answer[yes.end() if yes else 0:].lstrip(' ,.!')


def action_text(sentence):
    """Remove the modal and deadline marker, not the action or its object."""
    body = _PROMISE.sub('', sentence, count=1).strip(' ,')
    if re.search(r'\bend of (?:the |this )?month\b', body, re.I):
        return body  # the end marker belongs to the date itself
    return _UPPER.sub('by', body)


def delivery(sentence):
    return re.match(_DELIVERY + r'\b', sentence, re.I)


def commitment_sentences(name, linked, rows, facts, terms, solo):
    """Return the request and answer together, even if only one is dated."""
    i = min(linked)
    end = i
    if not matches(name, rows[i]):
        if exchange(i, rows, facts, terms) != (i, i+1) or not matches(name, rows[i+1]):
            return
        end += 1
    elif i and exchange(i-1, rows, facts, terms) == (i-1, i):
        i -= 1
    if linked - {i, end} or len(linked) > 1 and rows[i]['start_ms'] // 1000 == rows[end]['start_ms'] // 1000:
        return
    if _BACK_OUT.search(rows[end]['text']):
        return
    for j in range(end+1, min(len(rows), end+3)):
        text = rows[j]['text'].strip()
        if not close(rows, end, j):
            continue
        if _MOVE.search(text) or _UNCLEAR.search(text) or _BACK_OUT.search(text) or _CONDITION.search(text):
            return
        if facts[j].days and (terms & facts[j].terms or _RESCHEDULE.match(text)):
            return
    request = ''
    if i != end:
        requests = [(s, m) for s in re.split(r'(?<=[.!?;])\s+', rows[i]['text']) if (m := _REQUEST.search(s))]
        if len(requests) != 1:
            return
        request, cue = requests[0]
        if _HEDGE.search(_UPPER.sub('by', request)) or _UNCLEAR.search(request):
            return
        request = request[cue.start():]
    speech = rows[end]['text'].strip()
    if (_HEDGE.search(_UPPER.sub('by', speech)) or _UNCLEAR.search(speech) or '?' in speech or _DELEGATE.search(speech)
            or re.search(r'\b(?:could|would|i may|should|weekly|usually|sometimes)\b', speech, re.I)):
        return
    if request:
        # Check all the answer's words, not just an opening assent.
        answer = _answer_body(speech)
        if not re.search(r'[.!?;]\s+', answer) and (_PROMISE.match(answer) or _YES.match(speech)):
            yield request, answer, False
        return
    sentences = re.split(r'(?<=[.!?;])\s+', speech)
    if sum(bool(_PROMISE.match(_answer_body(s))) for s in sentences) > 1:
        return
    for sentence in sentences:
        body = _answer_body(sentence)
        if _PROMISE.match(body):
            yield '', body, False
        elif (solo and sentence == speech and not _REQUEST.search(sentence)
              and re.search(r'\b(?:by|weeks? from)\b', sentence, re.I)):
            yield '', sentence, True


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
                rest -= {w for d in facts[j].days for w in d.words.casefold().split()}
                if rest - {w for cue in _UPPER.findall(answer.casefold()) for w in cue.split()}:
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
    if matches(name, row) and not facts[i].days and i and exchange(i-1, rows, facts, terms) == (i-1, i):
        return False, i-1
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


def accepting(text):
    return any(not _NEGATION.search(clause) and
               (_YES.search(clause) or _TAKE.search(clause) or duty(clause) or _PROCEED.search(clause))
               for clause in re.split(r'[,.;!?]', text))


def rejected(rows, facts):
    """Map an offer to its refusal, not to an arbitrary later negative remark."""
    refused = {}
    for i, f in enumerate(facts[:-1]):
        if not (f.days or f.numbers or _REQUEST.search(rows[i]['text'])):
            continue
        for j in range(i+1, min(i+3, len(rows))):
            text = rows[j]['text'].strip()
            if not close(rows, i, j) or not _NEGATIVE.search(text) or accepting(text):
                continue
            if j == i+1 or ('joking' in facts[j].terms and f.terms & facts[j].terms):
                refused[i] = j
                break
    return refused


def low_priority(text):
    return _CHAT.search(text) or _SOCIAL.search(text)
