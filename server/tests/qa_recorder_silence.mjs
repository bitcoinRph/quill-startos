import assert from 'node:assert/strict'
import test from 'node:test'
import { SilenceWatch, stopMessage } from '../web/js/silence.js'

const voice = 0.03
const room = 0.002 // not digital zero

test('do not promise a save when the server is processing, offline or failed', () => {
  assert.match(stopMessage('ready'), /saved/i)
  assert.match(stopMessage('processing'), /finishing/i)
  for (const status of ['failed', undefined]) assert.match(stopMessage(status), /could not confirm/i)
})

test('a quiet mic does not trigger a missing-side warning or flash it mid-frame', () => {
  const w = new SilenceWatch(true)
  frames(w, 800, 0.009, room)
  assert.equal(w.warning, '')
  w.frame('mic', 0.01)
  assert.equal(w.warning, '')
  w.frame('system', voice)
  assert.equal(w.warning, '')
  frames(w, 1200, 0.01, room)
  assert.match(w.warning, /other side/i)
})

function frames(watch, count, mic, system) {
  for (let i = 0; i < count; i++) {
    if (mic !== undefined) watch.frame('mic', mic)
    if (system !== undefined) watch.frame('system', system)
  }
}

test('warn at 45 s from start, clear on sound, warn again after 120 s without it', () => {
  const w = new SilenceWatch(true)
  frames(w, 449, voice, room)
  assert.equal(w.warning, '')
  frames(w, 1, voice, room)
  assert.match(w.warning, /other side/i)
  frames(w, 1, voice, voice)
  assert.equal(w.warning, '')
  frames(w, 1199, voice, 0)
  assert.equal(w.warning, '')
  frames(w, 1, voice, 0)
  assert.match(w.warning, /other side/i)
  frames(w, 1, room, voice)
  assert.equal(w.warning, '')
})

test('no missing-side warning for listeners, two voices, mic only, or an ended share', () => {
  const w = new SilenceWatch(true)
  for (const mic of [room, voice]) {
    for (let i = 0; i < 1600; i++) {
      w.frame('system', voice)
      w.frame('mic', mic)
      assert.equal(w.warning, '')
    }
  }
  frames(w, 1400, room, room)
  assert.equal(w.warning, '')
  frames(w, 1, voice, room)
  assert.match(w.warning, /other side/i)
  w.end('system')
  assert.equal(w.warning, '')
  for (const single of [w, new SilenceWatch(false)]) {
    frames(single, 9100, voice)
    assert.equal(single.warning, '')
    assert.ok(!single.stopped)
  }
})

test('warn at 15 min and keep recording past 45 min with one or two tracks', () => {
  for (const shared of [false, true]) {
    const w = new SilenceWatch(shared)
    const quiet = n => frames(w, n, room, shared ? room : undefined)
    quiet(8999)
    assert.equal(w.warning, '')
    quiet(1)
    assert.match(w.warning, /still recording/i)
    quiet(17999)
    assert.ok(!w.stopped)
    quiet(1)
    assert.equal(w.quietMs, 2_700_000)
    assert.ok(!w.stopped)
    assert.match(w.warning, /still recording/i)
    quiet(1)
    assert.equal(w.quietMs, 2_700_100)
  }
})

test('sound on either side clears the warning even at 45 min', () => {
  const w = new SilenceWatch(true)
  for (const [mic, system] of [[0, 0.005], [0.005, 0]]) {
    frames(w, 26999, 0.0049, 0)
    assert.match(w.warning, /still recording/i)
    frames(w, 1, mic, system)
    assert.equal(w.warning, '')
    assert.ok(!w.stopped)
  }
  w.end('mic')
  frames(w, 27000, undefined, room)
  assert.equal(w.quietMs, 2_700_000)
  assert.ok(!w.stopped)
  assert.match(w.warning, /still recording/i)
})

test('after sharing ends, a quiet mic warns without stopping', async (t) => {
  globalThis.document = { baseURI: 'http://quill.test/', addEventListener() {} }
  globalThis.window = { addEventListener() {} }
  const { recorder } = await import('../web/js/recorder.js')
  t.after(() => recorder.reset())
  recorder.phase = 'recording'
  recorder.tracks = ['mic', 'system'].map(kind => ({ kind, track_id: kind, active: true }))
  recorder.silence = new SilenceWatch(true)
  t.mock.method(recorder, 'sendBinary', () => {})
  const stop = t.mock.method(recorder, 'stop', () => {})
  const tick = () => recorder.onFrame({ id: 'mic', rms: room, pcm: new ArrayBuffer(0) })
  recorder.onTrackEnded(recorder.tracks[1])
  for (let i = 0; i < 26999; i++) tick()
  assert.equal(stop.mock.callCount(), 0)
  tick()
  assert.equal(stop.mock.callCount(), 0)
  assert.equal(recorder.phase, 'recording')
  assert.match(recorder.warning, /still recording/i)
})

test('a long pause advances neither clock and silence never stops recording', async () => {
  globalThis.document = { baseURI: 'http://quill.test/', addEventListener() {} }
  globalThis.window = { addEventListener() {} }
  const { recorder } = await import('../web/js/recorder.js')
  recorder.phase = 'recording'
  recorder.silence = new SilenceWatch(true)
  recorder.sendBinary = () => {}
  let stops = 0
  recorder.stop = async () => { stops++ }
  const tick = (n, rms = 0) => {
    for (let i = 0; i < n; i++) {
      for (const id of ['mic', 'system']) recorder.onFrame({ id, rms: id === 'mic' ? rms : 0, pcm: new ArrayBuffer(0) })
    }
  }
  const pause = () => { recorder.setPaused(true); tick(12000); recorder.setPaused(false) }
  tick(449, voice)
  pause()
  assert.equal(recorder.silence.warning, '')
  tick(1, voice)
  assert.match(recorder.silence.warning, /other side/i)
  tick(26999)
  pause()
  assert.equal(recorder.silence.quietMs, 2_699_900)
  assert.equal(stops, 0)
  tick(1)
  assert.equal(stops, 0)
  tick(30)
  assert.equal(stops, 0)
  assert.equal(recorder.phase, 'recording')
  assert.equal(recorder.silence.quietMs, 2_703_000)
  assert.match(recorder.warning, /still recording/i)
})

test('call with a muted microphone warns and recovers', () => {
  const watch = new SilenceWatch(true)
  frames(watch, 36000, 0, voice)
  assert.match(watch.warning, /Quill hears the call but not your microphone/)
  assert.ok(!watch.stopped)
  frames(watch, 1, voice, voice)
  assert.equal(watch.warning, '')
})

test('a partial or segment resets quiet even with every level below the meter threshold', () => {
  const watch = new SilenceWatch(true)
  for (const id of ['mic', 'system']) {
    frames(watch, 26999, 0.0015, 0.003)
    assert.match(watch.warning, /15 minutes/)
    watch.speech(id)
    assert.equal(watch.quietMs, 0)
    assert.equal(watch.warning, '')
    assert.ok(!watch.stopped)
  }
})
