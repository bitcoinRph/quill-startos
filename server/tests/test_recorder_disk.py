from threading import Event

from playwright.sync_api import expect

from quill_server.storage import WavWriter
from .conftest import requires_vad, wait_for
from .test_qa_recorder_alerts import chromium, recorder_page  # noqa: F401
from .test_recorder_browser import start


@requires_vad
def test_write_warning_clears_on_delivery_not_reconnect(recorder_page, monkeypatch):
    p = recorder_page
    start(p)
    p.evaluate('window.r = __quillRecorder')
    original = WavWriter.checkpoint
    retrying, resume = Event(), Event()
    failed = False

    def full(*args):
        nonlocal failed
        if not failed:
            failed = True
            raise OSError('full disk')
        retrying.set()
        assert resume.wait(8)
        original(*args)

    monkeypatch.setattr(WavWriter, 'checkpoint', full)
    message = 'Could not save audio. Trying again.'
    expect(p.get_by_text(message, exact=True)).to_be_visible()
    n = p.evaluate('r.queue("mic").confirmed')
    try:
        assert retrying.wait(5)
        assert p.evaluate('r.conn === "open"')
        expect(p.get_by_text(message, exact=True)).to_be_visible()
    finally:
        resume.set()
    assert wait_for(lambda: p.evaluate('r.queue("mic").confirmed') > n, 10)
    expect(p.get_by_text(message, exact=True)).to_have_count(0, timeout=1500)
    p.get_by_text('Stop recording', exact=True).click()
