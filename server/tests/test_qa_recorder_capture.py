"""Browser capture policy in Node, plus a real Chromium share through to Quill's WAVs."""
from __future__ import annotations

import shutil
import subprocess
from pathlib import Path

import numpy as np
import pytest
import soundfile as sf

from .bot.botkit import chromium_path
from .conftest import ADMIN, TEST_WAV, requires_parakeet, speech_pcm, wait_for


@pytest.mark.skipif(not shutil.which("node"), reason="node is not installed")
@pytest.mark.parametrize("script", ["qa_recorder_capture.mjs", "qa_recorder_silence.mjs"])
def test_recorder_rules(script):
    subprocess.run(["node", str(Path(__file__).with_name(script))], check=True, timeout=60)


@requires_parakeet
def test_real_shared_tab_and_stub_mic(live_server):
    playwright = pytest.importorskip("playwright.sync_api")
    base, state = live_server
    with playwright.sync_playwright() as p:
        exe = chromium_path() or p.chromium.executable_path
        if not Path(exe).is_file():
            pytest.skip("Chromium is not installed")
        browser = p.chromium.launch(
            executable_path=exe, headless=True, ignore_default_args=["--mute-audio"],
            args=["--auto-select-tab-capture-source-by-title=QuillTestSpeaker", "--autoplay-policy=no-user-gesture-required"],
        )
        try:
            ctx = browser.new_context(service_workers="block")
            assert ctx.request.post(f"{base}/api/v1/auth/login", data={"password": ADMIN}).ok
            speaker = ctx.new_page()
            speaker.route(f"{base}/clip.wav", lambda r: r.fulfill(path=TEST_WAV, content_type="audio/wav"))
            speaker.route(f"{base}/speaker", lambda r: r.fulfill(
                content_type="text/html", body="<title>QuillTestSpeaker</title>"))
            speaker.goto(f"{base}/speaker")
            # Loop a decoded buffer. An HTML audio element can insert a gap on
            # each seek, shifting the speech relative to the reference below.
            speaker.evaluate("""async () => {
                const ctx = new AudioContext()
                const source = ctx.createBufferSource()
                source.buffer = await ctx.decodeAudioData(await (await fetch('/clip.wav')).arrayBuffer())
                source.loop = true
                source.connect(ctx.destination)
                source.start()
                await ctx.resume()
            }""")

            page = ctx.new_page()
            # Expose the Windows choice on Linux. Do not stub the picker or shared audio.
            page.add_init_script("""
                Object.defineProperty(navigator, 'userAgentData', {value: {platform:'Windows'}})
                navigator.mediaDevices.getUserMedia = async () => {
                  const ctx = new AudioContext()
                  const out = ctx.createMediaStreamDestination()
                  const tone = ctx.createOscillator()
                  tone.frequency.value = 730
                  if (!window.silentMic) tone.connect(out)
                  tone.start()
                  await ctx.resume()
                  return out.stream
                }
            """)
            page.goto(f"{base}/#/new/recorder")
            page.get_by_text("Start recording", exact=True).wait_for()
            assert page.get_by_role("radio", name="Any meeting app").is_checked(timeout=3000)
            page.get_by_text("Start recording", exact=True).click()
            # Playwright's wait_for_function uses eval, blocked by Quill's CSP.
            assert wait_for(lambda: page.evaluate("__quillRecorder.conn === 'open'")
                            or page.locator('[role=alert]').count(), 15)
            assert not page.locator('[role=alert]').count(), page.locator('[role=alert]').all_text_contents()
            mid = page.evaluate("__quillRecorder.meetingId")
            assert page.evaluate("__quillRecorder.streams[1].getVideoTracks().every(t => t.readyState === 'ended')")
            assert wait_for(lambda: page.evaluate("__quillRecorder.elapsedMs() > 6500"), 15)
            page.get_by_text("Stop recording", exact=True).click()
            assert wait_for(lambda: state.meetings.require(mid)["status"] == "ready")
            page.wait_for_url("**/#/meeting/*")

            # Leave the recorder and fast-forward just the silence clock. Real
            # worklet frames must cross both thresholds without stopping capture.
            page.evaluate("window.silentMic = true; location.hash = '#/new/recorder'")
            page.get_by_role("radio", name="Microphone only").check()
            page.get_by_text("Start recording", exact=True).click()
            assert wait_for(lambda: page.evaluate("__quillRecorder.conn === 'open'"), 15)
            quiet_id = page.evaluate("__quillRecorder.meetingId")
            # The server opens the track on the first audio batch, not on socket open.
            assert wait_for(lambda: page.evaluate("__quillRecorder.queue('mic').confirmed > 0"), 10)
            page.evaluate("location.hash = '#/meetings'")
            page.locator('.rec-bar').wait_for(state="detached")
            def advance_quiet_to(ms):
                page.evaluate("""ms => {
                    const watch = __quillRecorder.silence
                    const frames = (ms - watch.quietMs) / 100
                    for (let i = 0; i < frames; i++) watch.frame('mic', 0)
                }""", ms)

            advance_quiet_to(899_900)
            page.locator('#toasts').get_by_text('still recording').wait_for(timeout=5000)
            assert page.evaluate("__quillRecorder.phase === 'recording'")
            advance_quiet_to(2_699_900)
            assert wait_for(lambda: page.evaluate('__quillRecorder.silence.quietMs >= 2700000'), 10)
            assert page.evaluate("__quillRecorder.phase === 'recording'")
            assert state.meetings.require(quiet_id)["status"] == "live"
            assert page.url.endswith('#/meetings')
            page.evaluate("location.hash = '#/new/recorder'")
            page.get_by_text('Stop recording', exact=True).click()
            assert wait_for(lambda: state.meetings.require(quiet_id)["status"] == "ready")
            assert not page.locator('#toasts').get_by_text('still recording').count()
            page.wait_for_url(f"{base}/#/meeting/{quiet_id}")
            assert page.evaluate("__quillRecorder.phase === 'idle' && !__quillRecorder.streams.length")
        finally:
            browser.close()

    folder = state.meetings.session_path(state.meetings.require(mid))
    mic, rate = sf.read(folder / "mic.wav")
    system, shared_rate = sf.read(folder / "system.wav")
    assert rate == shared_rate == 16000
    assert len(mic) > 5 * rate and len(system) > 5 * rate
    # The mic's test tone must not leak into the shared track.
    for signal, is_mic in [(mic, True), (system, False)]:
        spectrum = abs(np.fft.rfft(signal[rate:2 * rate]))
        assert (abs(spectrum.argmax() - 730) < 3) == is_mic
    # Match the repeating speech clip by its 10 ms energy envelope, at any phase.
    def envelope(samples):
        blocks = samples[:len(samples) // 160 * 160].reshape(-1, 160)
        return np.sqrt(np.mean(blocks ** 2, axis=1))

    # The model's original clip is 24 kHz; compare with its 16 kHz PCM.
    clip = np.frombuffer(speech_pcm(), dtype='<i2').astype(float)
    reference = np.tile(envelope(clip), 2)
    recorded = envelope(system[rate:4 * rate])
    assert max(np.corrcoef(recorded, window)[0, 1]
               for window in np.lib.stride_tricks.sliding_window_view(reference, len(recorded))) > 0.75
