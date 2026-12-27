from pathlib import Path

from playwright.sync_api import expect

from .conftest import ADMIN
from .test_qa_recorder_alerts import chromium  # noqa: F401


NOTICE = 'Notes are not written by themselves'


def test_settings_explain_how_to_enable_drafts_without_enabling_them(live_server, chromium):
    url, state = live_server
    assert not state.config.auto_notes
    page = chromium.new_page(service_workers='block')
    assert page.request.post(url + '/api/v1/auth/login', data={'password': ADMIN}).ok
    page.goto(url + '/#/settings/general')
    expect(page.get_by_text(NOTICE, exact=True)).to_be_visible()
    expect(page.get_by_role('tabpanel')).to_contain_text('Configure Notes LLM')
    expect(page.get_by_role('tabpanel')).to_contain_text('Write notes automatically')
    assert not state.config.auto_notes
    page.close()


def test_package_explains_prior_automatic_off_value():
    package = Path(__file__).resolve().parents[2] / 'deploy/startos'
    release = (package / 'startos/versions/current.ts').read_text()
    assert NOTICE in release and 'Configure Notes LLM' in release
    for name in ('instructions.md', 'README.md'):
        text = (package / name).read_text()
        assert 'on by default with a' not in text and '0.2.2' in text
