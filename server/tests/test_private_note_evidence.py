"""Only the draft view can see warnings. Digest lines stay in SQLite."""
from io import BytesIO
from zipfile import ZipFile

from playwright.sync_api import expect, sync_playwright

from quill_server.bot.session import CHROMIUM_ARGS
from quill_server.features.ask.context import ContextBuilder
from quill_server.mcp_server import QuillTools

from .bot.botkit import chromium_path
from .conftest import ADMIN, seed_meeting, state_of, wait_for
from .test_note_review import Effects, login, running


WARNINGS = [{"kind": "unknown_time", "line": 1, "detail": "warningcanary <img src=x>"}]


def test_private_evidence_survives_edits_but_never_follows_publication(make_client):
    effects = Effects()
    c = make_client(webhook_client=effects.client)
    s = state_of(c)
    mid = seed_meeting(c, [("Jo", 0, 60000, "Invite the whole team. " * 25)])
    path = f"/api/v1/meetings/{mid}"
    review = path + "/notes/draft"
    login(c)
    assert c.put(path + "/notes", json={"markdown": "Original"}).is_success
    token = c.post(path + "/shares", json={}).json()["token"]
    c.portal.call(s.hooks.drain)
    effects.watch(s)
    sub = c.portal.call(s.bus.subscribe, mid)
    meetings = s.meetings
    draft = meetings.store_draft(meetings.notes_snapshot(mid), "draftcanary", warnings=WARNINGS, digest="digestcanary")
    assert c.get(review).json()["draft"] == draft
    assert draft["warnings"] == WARNINGS and "digestcanary" not in str(draft)
    edited = c.patch(review, json={"version": draft["version"], "markdown": "draftcanary edit"}).json()
    assert edited["warnings"] == WARNINGS and c.get(review).json()["draft"] == edited
    assert s.db.scalar("SELECT digest_md FROM note_drafts WHERE meeting_id=?", (mid,)) == "digestcanary"
    effects.silent()
    assert sub.queue.empty()

    def private(value):
        for key in ("warnings_json", "digest_md", "warningcanary", "digestcanary", "draftcanary"):
            assert key not in str(value)

    def check_views(published):
        for url in (path + "?include=notes", "/api/v1/public/shares/" + token, "/v1/notes/" + mid):
            r = c.get(url)
            assert r.is_success and published in r.text
            private(r.text)
        tools = QuillTools(s)
        private(tools.get_meeting(mid))
        private(tools.meeting_notes_prompt(mid))
        ctx = ContextBuilder(s)
        private(ctx.meeting(mid, "Invite").text + ctx.library("Invite").text)
        for word in ("warningcanary", "digestcanary", "draftcanary"):
            assert not c.get("/api/v1/meetings", params={"q": word}).json()["meetings"]
            assert not c.get("/api/v1/search", params={"q": word}).json()["hits"]
            assert mid not in tools.search_meetings(word)
        with ZipFile(BytesIO(c.get("/api/v1/export").content)) as archive:
            data = b"".join(archive.read(name) for name in archive.namelist())
            assert published.encode() in data
            private(data)
        for file in meetings.session_path(meetings.require(mid)).rglob("*"):
            if file.is_file():
                private(file.read_bytes())

    check_views("Original")
    result = c.post(review + "/publish", json={"version": edited["version"], "markdown": "Reviewed"})
    assert result.is_success
    private(result.text)
    assert wait_for(lambda: len(effects.sent) == 3, 5)
    assert effects.events and not sub.queue.empty()
    while not sub.queue.empty():
        private(sub.queue.get_nowait())
    private(effects.events)
    private(effects.sent)
    assert c.get(review).json()["draft"] is None
    check_views("Reviewed")


def test_warnings_are_text_above_editor_and_replacement_resets_evidence(tmp_path):
    with running(tmp_path, Effects()) as (c, s), sync_playwright() as pw:
        mid = s.meetings.create("Invite", "api")["id"]
        s.meetings.replace_segments(mid, [dict(speaker="Jo", start_ms=0, end_ms=60000, text="Send the invite. " * 30)])
        s.meetings.complete(mid, engine="fake", model="fixture")
        first = s.meetings.store_draft(s.meetings.notes_snapshot(mid), "Check", warnings=WARNINGS, digest="private")
        browser = pw.chromium.launch(args=list(CHROMIUM_ARGS), executable_path=chromium_path())
        page = browser.new_page(service_workers="block")
        assert page.request.post(str(c.base_url) + "/api/v1/auth/login", data={"password": ADMIN}).ok
        page.goto(f"{c.base_url}/#/meetings/{mid}")
        page.get_by_role('button', name='Edit as text').click()
        item = page.locator(".draft-review .draft-checks li")
        expect(item).to_contain_text("warningcanary <img src=x>")
        expect(item.locator("img")).to_have_count(0)
        assert item.bounding_box()["y"] < page.get_by_role("textbox", name="AI draft").bounding_box()["y"]
        browser.close()
        login(c)
        path = f"/api/v1/meetings/{mid}/notes"
        fresh = c.post(path + "/generate", json={"version": first["version"]}).json()
        assert fresh["warnings"] == [] and fresh == c.get(path + "/draft").json()["draft"]
        assert s.db.scalar("SELECT digest_md FROM note_drafts WHERE meeting_id=?", (mid,)) == ""
