"""Run the recorder in the served app. Only the input device and the outage are simulated."""
import base64
import shutil
import subprocess
from pathlib import Path

import numpy as np
import pytest
import soundfile as sf

from quill_server import live
from quill_server.asr import build_engine
from quill_server.audio import decode_pcm16

from .conftest import ADMIN, TEST_WAV, requires_parakeet, requires_vad, wait_for
from .test_qa_recorder_alerts import chromium, recorder_page  # noqa: F401 (fixtures)


@pytest.mark.skipif(not shutil.which('node'), reason='node is not installed')
def test_delivery_rules():
    subprocess.run(['node', '--expose-gc', str(Path(__file__).with_name('recorder_delivery.mjs'))],
                   check=True, timeout=60)


def start(page):
    page.get_by_role('radio', name='Microphone only').check()
    page.get_by_label('Title', exact=True).fill('Workshop')
    page.get_by_text('Start recording', exact=True).click()
    assert wait_for(lambda: page.evaluate("__quillRecorder.label === 'Recording'"), 10)
    return page.evaluate('__quillRecorder.meetingId')


def disconnect(page):
    # Hang only the next socket in this tab. The server sees a real disconnect.
    page.evaluate('''() => {
        window.Online = WebSocket
        window.WebSocket = class { static OPEN = 1; readyState = 0; close() {} }
        __quillRecorder._dropSocket()
    }''')
    assert wait_for(lambda: page.evaluate('__quillRecorder.queueBytes >= 32000'), 5)
    assert page.evaluate("__quillRecorder.label !== 'Recording'")


def restore(page):
    page.evaluate("WebSocket = Online; window.dispatchEvent(new Event('online'))")


@requires_parakeet
def test_recognized_soft_speech_clears_warning(recorder_page, live_server):
    page = recorder_page
    _, state = live_server
    # Use the actual local recognizer instead of the fixture's fake engine.
    state.worker.engine = build_engine(state.config, state.models)
    start(page)
    clip = decode_pcm16(TEST_WAV).astype(np.float32)
    frames = np.pad(clip, (0, -len(clip) % 1600)).reshape(-1, 1600)
    peak = np.sqrt(np.mean(frames ** 2, axis=1)).max()
    for target in (0.0045, 0.003, 0.0015):
        pcm = (frames * (32768 * target / peak)).astype('<i2').tobytes()
        count = page.evaluate('''encoded => {
            const r = __quillRecorder
            const n = r.segments.length
            for (let i = 0; i < 9000; i++) r.silence.frame('mic', 0)
            const bytes = Uint8Array.from(atob(encoded), c => c.charCodeAt(0))
            for (let i = 0; i < bytes.length; i += 3200) {
                const pcm = bytes.slice(i, i + 3200).buffer
                const rms = Math.sqrt(new Int16Array(pcm).reduce((s,x) => s+x*x,0)/1600)/32768
                if (rms >= 0.005) throw Error('Clip is too loud')
                r.onFrame({id: 'mic', rms, pcm})
            }
            if (!r.warning.includes('15 minutes')) throw Error('Expected quiet warning')
            return n
        }''', base64.b64encode(pcm).decode())
        assert wait_for(lambda: page.evaluate('n => __quillRecorder.segments.length > n', count), 60)
        assert page.evaluate("__quillRecorder.warning === '' && __quillRecorder.silence.quietMs < 900000")
        words = len(page.evaluate('__quillRecorder.segments.at(-1).text').split())
        print(f'Max RMS {target}: {words} words, warning cleared')
        assert words > 5
    page.get_by_text('Stop recording', exact=True).click()
    assert wait_for(lambda: page.evaluate("__quillRecorder.phase === 'idle'"), 10)


@requires_vad
def test_audio_after_a_quiet_break(recorder_page, live_server):
    page = recorder_page
    _, state = live_server
    mid = start(page)
    # Fast-forward just the quiet clock. Cross the threshold on a real frame.
    page.evaluate('''() => {
        const w = __quillRecorder.silence
        const frames = (899900 - w.quietMs) / 100
        for (let i = 0; i < frames; i++) w.frame('mic', 0)
    }''')
    page.locator('#toasts').get_by_text('still recording').wait_for()
    assert page.evaluate("__quillRecorder.phase === 'recording'")
    page.evaluate('''() => {
        for (let i = 0; i < 100; i++) __quillRecorder.onFrame({
            id: 'mic', rms: 0.038, pcm: new Int16Array(1600).fill(1234).buffer
        })
    }''')
    page.get_by_text('Stop recording', exact=True).click()
    assert wait_for(lambda: state.meetings.require(mid)['status'] == 'ready', 10)
    path = state.meetings.session_path(state.meetings.require(mid))
    samples = sum(int((sf.read(path / s['file'], dtype='int16')[0] == 1234).sum())
                  for s in state.meetings.tracks(mid)[0]['segments'])
    print(f'After minute 15: sent 10 s, stored {samples / 16000} s')
    assert samples == 160000


@requires_vad
def test_offline_stop_download_then_retry(recorder_page, live_server):
    page = recorder_page
    _, state = live_server
    mid = start(page)
    disconnect(page)
    page.get_by_text('Stop recording', exact=True).click()
    page.locator('.rec-bar').get_by_text('Saving the last').wait_for()
    page.get_by_text('Download the unsaved audio').wait_for(timeout=25000)
    pending, total = page.evaluate('''() => {
        const q = __quillRecorder.queue('mic')
        return [q.bytes / 2, q.next]
    }''')
    assert pending >= 16000
    assert not page.evaluate('__quillRecorder.streams.length')
    assert state.meetings.require(mid)['status'] == 'live'
    with page.expect_download() as download:
        page.get_by_text('Download the unsaved audio').click()
    info = sf.info(download.value.path())
    assert info.samplerate == 16000 and info.frames == pending
    assert page.evaluate('__quillRecorder.queueBytes') == pending * 2
    restore(page)
    page.get_by_role('button', name='Try again').click()
    assert wait_for(lambda: state.meetings.require(mid)['status'] == 'ready', 10)
    assert sum(s['frames_written'] for s in state.meetings.tracks(mid)[0]['segments']) == total
    page.wait_for_url(f'**/#/meeting/{mid}')


@requires_vad
def test_grace_ends_then_links_continued_call(recorder_page, live_server, monkeypatch):
    page = recorder_page
    _, state = live_server
    monkeypatch.setattr(live, 'BROWSER_GRACE_S', 0.2)
    old = start(page)
    disconnect(page)
    assert wait_for(lambda: state.meetings.require(old)['status'] == 'ready', 10)
    pending = page.evaluate('__quillRecorder.queueBytes')
    restore(page)
    assert wait_for(lambda: page.evaluate('__quillRecorder.meetingId') != old, 10)
    mid = page.evaluate('__quillRecorder.meetingId')
    assert state.meetings.require(mid)['title'] == 'Workshop (continued)'
    page.locator('#toasts').get_by_text('first meeting closed').wait_for()
    assert wait_for(lambda: page.evaluate("__quillRecorder.label === 'Recording'"), 5)
    page.get_by_text('Stop recording', exact=True).click()
    assert wait_for(lambda: state.meetings.require(mid)['status'] == 'ready', 10)
    assert state.meetings.tracks(mid)[0]['segments'][0]['frames_written'] * 2 >= pending
    page.wait_for_url(f'**/#/meeting/{mid}')
    page.evaluate("location.hash = '#/meetings'")
    first = page.locator(f'.mrow[href="#/meeting/{old}"]')
    first.get_by_text('Ready', exact=True).wait_for()
    assert 'Incomplete recording' not in first.inner_text()
    first.click()
    link = page.locator('.mpage').get_by_role('link', name='Next part of this call')
    link.wait_for()
    assert link.get_attribute('href') == f'#/meeting/{mid}'
    assert 'Incomplete recording' not in page.locator('.mpage').inner_text()
    assert 'Ready' in page.locator('.mpage').text_content()


@requires_vad
def test_mic_reopen_fails_saves_and_keeps_reason(recorder_page, live_server):
    page = recorder_page
    _, state = live_server
    mid = start(page)
    page.evaluate('''() => {
        navigator.mediaDevices.getUserMedia = async () => { throw new Error('No mic') }
        __quillRecorder.streams[0].getAudioTracks()[0].dispatchEvent(new Event('ended'))
    }''')
    page.locator('#toasts').get_by_text('could not reopen the microphone').wait_for()
    assert 'Microphone lost' in page.title()
    assert page.evaluate("__quillRecorder.phase === 'recording'")
    assert state.meetings.require(mid)['status'] == 'live'
    page.get_by_text('Stop recording', exact=True).click()
    assert wait_for(lambda: state.meetings.require(mid)['status'] == 'ready', 10)
    assert state.meetings.require(mid)['capture_status'] == 'incomplete'
    assert wait_for(lambda: page.evaluate("__quillRecorder.phase === 'idle' && !__quillRecorder.streams.length"), 10)
    page.wait_for_url(f'**/#/meeting/{mid}')
    assert 'Microphone lost' in page.title()
    page.locator('#toasts').get_by_role('button', name='Dismiss').click()
    assert wait_for(lambda: page.title() == 'Workshop · Quill', 5)


@requires_vad
def test_session_lost_without_signout_click(recorder_page, live_server):
    page = recorder_page
    _, state = live_server
    mid = start(page)
    page.context.clear_cookies()
    page.wait_for_url('**/#/signin', timeout=15000)
    assert page.evaluate("__quillRecorder.phase === 'recording' && __quillRecorder.streams.length > 0")
    assert state.meetings.require(mid)['status'] == 'live'
    page.get_by_text('Sign in again to see this call. It is still being recorded.', exact=True).wait_for()
    assert 'Workshop' not in page.locator('body').inner_text()
    page.locator('input[type=password]').fill(ADMIN)
    page.get_by_role('button', name='Sign in', exact=True).click()
    page.get_by_text('Stop recording', exact=True).click()
    assert wait_for(lambda: state.meetings.require(mid)['status'] == 'ready', 10)
    assert wait_for(lambda: page.evaluate("__quillRecorder.phase === 'idle' && !__quillRecorder.streams.length"), 10)
    page.wait_for_url(f'**/#/meeting/{mid}')
