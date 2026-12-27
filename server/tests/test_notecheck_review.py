"""Session and browser checks for the private review. No external requests."""
from io import BytesIO
from zipfile import ZipFile

from playwright.sync_api import expect, sync_playwright

from quill_server.bot.session import CHROMIUM_ARGS
from quill_server.features._note_repair import repair
from quill_server.features.ask.context import ContextBuilder
from quill_server.mcp_server import QuillTools
from quill_server.notes import DIGEST_HEADER

from .bot.botkit import chromium_path
from .conftest import ADMIN, seed_meeting, sign_in, state_of, use_key, wait_for
from .llm_fake import FakeLlm, LLM
from .test_note_review import Effects, running


SPEECH = [('Eve Lewis', 0, 5000, 'The pump costs four hundred and twenty dollars. The tank is twenty one hundred.'),
          ('Kim Moon', 11000, 16000, 'I will send the quote by Friday, January second.'),
          ('Eve Lewis', 25000, 32000, 'We paid three hundred a month for the rental.'),
          ('Kim Moon', 35000, 50000, 'We can return the tank. We have room for it in the garage until then. '
                                    'The delivery van is parked outside by the loading ramp.')]


def test_check_moves_with_the_line_and_rechecks_in_the_edit_transaction(make_client, monkeypatch):
    fake = FakeLlm('## Action items\n- [ ] **Kim**: Send quote [0:11]\n- Pump $999 [0:00]\nBad link [5:31]')
    c = make_client(notes_client=fake.client(), extras={'TIMEZONE': 'America/Chicago'}, **LLM)
    mid = seed_meeting(c, SPEECH, 'Plan 51')
    s = state_of(c)
    s.db.execute("UPDATE meetings SET started_at='2025-12-31T01:00:00Z' WHERE id=?", (mid,))
    path = f'/api/v1/meetings/{mid}'
    sign_in(c)
    assert c.patch(path, json={'user_notes_md': 'Check $65'}).is_success
    assert c.post(path + '/highlights', json={'at_ms': 8000, 'text': 'Part 594'}).is_success
    response = c.post(path + '/notes/generate')
    assert response.is_success, response.text
    draft = response.json()
    assert '(due 2026-01-02)' in draft['markdown']
    assert [e['detail'] for e in draft['left_out']][:3] == ['$420', '$2,100', '$300']
    assert {(w['kind'], w['line']) for w in draft['warnings']} == {('number_not_said', 3), ('unknown_time', 4)}
    review = path + '/notes/draft'
    assert c.get(review).json()['draft'] == draft
    from quill_server.features import notecheck
    real = notecheck.review
    checks = []

    def observed(*args, **kw):
        checks.append(s.db._conn.in_transaction)
        return real(*args, **kw)

    monkeypatch.setattr(notecheck, 'review', observed)
    text = 'Plan 51, $65, part 594 [0:08]\n' + draft['markdown']
    moved = c.patch(review, json={'version': draft['version'], 'markdown': text}).json()
    assert {(w['kind'], w['line']) for w in moved['warnings']} == {('number_not_said', 4), ('unknown_time', 5)}
    fixed = text.replace('$999', '$420').replace('Bad link', 'Tank $2,100 [0:00]\nRental $300 [0:25]')
    final = c.patch(review, json={'version': moved['version'], 'markdown': fixed}).json()
    assert not final['warnings'] and not final['left_out'] and final['markdown'] == fixed
    assert checks == [True, True] and len(fake.requests) == 1
    assert c.get(review).json()['draft'] == final
    assert c.post(review + '/publish', json={'version': final['version'], 'markdown': fixed}).is_success
    action, = c.get('/api/v1/actions').json()['actions']
    assert action['due'] == '2026-01-02' and action['source_ms'] == 11000


def test_dates_use_the_persons_day_not_utc(make_client):
    fake = FakeLlm('## Action items\n- [ ] **Kim**: Send quote [0:11]')
    c = make_client(notes_client=fake.client(), extras={'TIMEZONE': 'America/Chicago'}, **LLM)
    mid = seed_meeting(c, SPEECH + [('Kim', 60000, 65000, 'We should check all those details.')])
    db = state_of(c).db
    db.execute("UPDATE meetings SET started_at='2025-12-31T01:00:00Z' WHERE id=?", (mid,))
    db.execute("UPDATE segments SET text='I will send it tomorrow.' WHERE meeting_id=? AND start_ms=11000", (mid,))
    sign_in(c)
    assert '(due 2025-12-31)' in c.post(f'/api/v1/meetings/{mid}/notes/generate').json()['markdown']


def test_moved_question_and_trimmed_lines_keep_their_own_warning_numbers():
    text, warnings = repair('\n- [ ] **Someone**: Call bank [0:00]\n- Check [8:59]\n## Open questions', [0], [])
    assert [text.splitlines()[w['line'] - 1] for w in warnings] == ['- Call bank [0:00:00]', '- Check']


def test_multipart_loss_and_warnings_are_private(make_client, caplog):
    effects = Effects()
    def answer(body):
        prompt = FakeLlm.user_of(body)
        if DIGEST_HEADER in prompt:
            return '## Summary\n- Check [9:59:59]\n- Payment $999 [0:00]'
        return '[0:00:00] Pump $420\n[0:00:35] digestcanary return the tank\n' + ('[0:00:00] More about the pump.\n' * 70)

    fake = FakeLlm(answer)
    c = make_client(notes_client=fake.client(), webhook_client=effects.client, **LLM)
    s = state_of(c)
    mid = seed_meeting(c, SPEECH + [('Eve', 60000 + i * 1000, 60900 + i * 1000, 'Time for a break. ' * 8) for i in range(200)])
    path = f'/api/v1/meetings/{mid}'
    sign_in(c)
    assert c.put(path + '/notes', json={'markdown': 'Original'}).is_success
    share = c.post(path + '/shares', json={}).json()['token']
    c.portal.call(s.hooks.drain)
    effects.watch(s)
    sub = c.portal.call(s.bus.subscribe, mid)
    use_key(c)
    receipt = c.post(path + '/notes/generate').json()
    assert receipt['status'] == 'draft'
    assert 'left_out' not in receipt and 'warnings' not in receipt
    assert c.get(path + '/notes/draft').json()['draft'] is None
    sign_in(c)
    draft = c.get(path + '/notes/draft').json()['draft']
    assert '# Part 2' in draft['markdown'] and '$420' not in draft['markdown']
    assert '$420' in str(draft['left_out']) and 'digestcanary' in str(draft['left_out'])
    for w in draft['warnings']:
        line = draft['markdown'].splitlines()[w['line'] - 1]
        assert line == '- Check' if w['kind'] == 'unknown_time' else '$999' in line
    assert sub.queue.empty()
    effects.silent()
    tools = QuillTools(s)
    for publish in [False, True]:
        if publish:
            assert c.post(path + '/notes/draft/publish', json={'version': draft['version'], 'markdown': 'Reviewed'}).is_success
            assert wait_for(lambda: len(effects.sent) == 3, 5)
        views = [tools.get_meeting(mid), tools.meeting_notes_prompt(mid), ContextBuilder(s).meeting(mid, 'pump').text,
                 c.get('/api/v1/public/shares/' + share).text, c.get(path + '?include=notes').text,
                 c.get('/api/v1/search?q=digestcanary').text, effects.sent, effects.events, caplog.text]
        with ZipFile(BytesIO(c.get('/api/v1/export').content)) as archive:
            views.extend(archive.read(p) for p in archive.namelist())
        while not sub.queue.empty():
            views.append(sub.queue.get_nowait())
        for value in views:
            for marker in ('digestcanary', 'left_out', 'number_not_said', 'omissions_json', '9:59:59'):
                assert marker not in str(value)


def test_follow_up_checks_subject_and_body_only_for_session(make_client):
    fake = FakeLlm('Subject: Due Monday\n\nBudget: 90000 USD.\nDelivery Thursday.')
    c = make_client(notes_client=fake.client(), **LLM)
    mid = seed_meeting(c, SPEECH)
    url = f'/api/v1/meetings/{mid}/follow-up'
    key = c.post(url).json()
    assert set(key) == {'subject', 'body_markdown'}
    sign_in(c)
    result = c.post(url)
    assert result.headers['cache-control'] == 'no-store'
    email = result.json()
    assert [(w['line'], w['detail']) for w in email.pop('warnings')] == [(1, 'Monday'), (2, '90000 USD'), (3, 'Thursday')]
    assert email == key


def test_real_editor_repaints_checks_without_resetting_selection(tmp_path):
    with running(tmp_path, Effects()) as (c, state), sync_playwright() as pw:
        mid = state.meetings.create('Check', 'api')['id']
        state.meetings.replace_segments(mid, [dict(speaker='Ali', start_ms=0, end_ms=5000, text='$77 <img src=x>')])
        state.meetings.complete(mid, engine='fake', model='fixture')
        state.meetings.save_notes(mid, 'Price $90 [0:00]', 'agent')
        state.notes.llm = state.features['llm'] = type(state.notes.llm)(state.config, FakeLlm('Subject: Cost\n\n90000 USD').client())
        browser = pw.chromium.launch(args=list(CHROMIUM_ARGS), executable_path=chromium_path())
        page = browser.new_page(service_workers='block')
        assert page.request.post(str(c.base_url) + '/api/v1/auth/login', data={'password': ADMIN}).ok
        page.goto(f'{c.base_url}/#/meetings/{mid}')
        page.get_by_role('button', name='Edit as text').click()
        items = page.locator('.draft-review .draft-checks li')
        expect(items).to_have_count(2)
        expect(items.last).to_contain_text('<img src=x>')
        expect(items.locator('img')).to_have_count(0)
        editor = page.get_by_role('textbox', name='AI draft')
        editor.fill('Price $77 [0:00]')
        expect(items).to_have_count(0)
        expect(editor).to_be_focused()
        editor.fill('## Price\nPrice $95 [0:00]')
        expect(items.first).to_contain_text('Line 2:')
        expect(items.first).to_be_visible()
        page.get_by_role('button', name='Follow-up').click()
        warning = page.locator('li').filter(has_text='90000 USD')
        expect(warning).to_be_visible()
        assert warning.bounding_box()['y'] < page.locator('textarea').filter(visible=True).last.bounding_box()['y']
        browser.close()
