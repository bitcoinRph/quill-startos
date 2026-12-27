"""Stopping from another tab must include both worklet tails, not start a continuation."""
import time

import numpy as np
import soundfile as sf

from quill_server.storage import WavWriter
from .conftest import requires_vad, wait_for
from .test_qa_recorder_alerts import chromium, recorder_page  # noqa: F401


@requires_vad
def test_remote_stop_during_checkpoint(recorder_page, live_server, monkeypatch):
    page = recorder_page
    base, state = live_server
    mid = page.evaluate('''async () => {
      const r = __quillRecorder
      r.pickShare = () => navigator.mediaDevices.getUserMedia({audio:true})
      window.counts = {mic: 0, system: 0}
      const send = r.sendBinary.bind(r)
      r.sendBinary = (id, data) => {
        const pcm = new Int16Array(data)
        for (let i = 0; i < pcm.length; i++) pcm[i] = ++counts[id]
        send(id, data)
      }
      return r.start({mode:'system', title:'Remote stop'})
    }''')
    assert wait_for(lambda: page.evaluate("__quillRecorder.label === 'Recording'"), 8)
    other = page.context.new_page()
    other.goto(f'{base}/#/meeting/{mid}')
    other.get_by_role('button', name='Stop meeting').click()
    original = WavWriter.checkpoint

    def slow(*args):
        time.sleep(0.35)
        original(*args)

    monkeypatch.setattr(WavWriter, 'checkpoint', slow)
    assert wait_for(lambda: page.evaluate('__quillRecorder.queueBytes > 12800'), 4)
    other.get_by_role('button', name='End meeting').click()
    assert wait_for(lambda: state.meetings.require(mid)['status'] == 'ready', 10)
    assert wait_for(lambda: page.evaluate("__quillRecorder.phase === 'idle'"), 4)
    assert state.db.scalar('SELECT COUNT(*) FROM meetings') == 1
    counts = page.evaluate('counts')
    folder = state.meetings.session_path(state.meetings.require(mid))
    for tid, n in counts.items():
        pcm = sf.read(folder / f'{tid}.wav', dtype='int16')[0]
        print('remote stop', tid, n, 'stored', len(pcm))
        assert n > 16000 and np.array_equal(pcm, np.arange(1, n + 1).astype('int16'))
