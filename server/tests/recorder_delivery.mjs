import assert from 'node:assert/strict'
import test from 'node:test'
import { PcmQueue, unsavedWav } from '../web/js/pcmQueue.js'
import { SilenceWatch } from '../web/js/silence.js'

let now = 0
const events = new EventTarget()
globalThis.document = { baseURI: 'http://quill.test/', addEventListener() {} }
globalThis.window = events
Object.defineProperty(globalThis, 'performance', { value: { now: () => now } })
class Socket {
  static OPEN = 1
  readyState = 1
  bufferedAmount = 0
  sent = []
  send(data) { this.sent.push(typeof data === 'string' ? JSON.parse(data) : data) }
  receive(msg) { this.onmessage({ data: JSON.stringify(msg) }) }
  ack(id, samples) { this.receive({ type: 'ack', track_id: id, samples }) }
  close() { this.readyState = 3 }
}
globalThis.WebSocket = Socket
const { recorder: r } = await import('../web/js/recorder.js')
const ids = ['mic', 'system']
const audio = ws => ws.sent.filter(x => x instanceof Uint8Array).map(bytes => {
  const view = new DataView(bytes.buffer, bytes[0] + 1)
  return [Number(view.getBigUint64(0)), view.getUint32(8), view.getInt16(12, true)]
})
function setup(t) {
  now = 0
  r.reset()
  r.phase = 'recording'
  r.meetingId = 'test'
  r.startedAt = 0
  r.tracks = ids.map(id => ({ track_id: id, kind: id, active: true, lastFrame: 0 }))
  r.connect()
  r.ws.onopen()
  t.after(() => { r.disconnect(); r.reset() })
  return r.ws
}
function pair(value) {
  now += 100
  for (const id of ids) r.onFrame({ id, rms: 0.1, pcm: new Int16Array(1600).fill(id === 'mic' ? value : -value).buffer })
}

test('pause drains a partial frame, excludes paused samples, and flush is a final barrier', async () => {
  let Worklet
  const output = []
  globalThis.AudioWorkletProcessor = class { port = { postMessage: data => output.push(data) } }
  globalThis.registerProcessor = (_, ctor) => { Worklet = ctor }
  globalThis.sampleRate = 16000
  await import('../web/js/worklet.js')
  const w = new Worklet({ processorOptions: { id: 'mic' } })
  const feed = v => w.process([[new Float32Array(750).fill(v)]])
  feed(0.25)
  w.port.onmessage({ data: 'pause' })
  for (let i = 0; i < 10; i++) feed(1)
  w.port.onmessage({ data: 'resume' })
  feed(-0.25)
  w.port.onmessage({ data: 'flush' })
  assert.equal(feed(1), false)
  assert.deepEqual(output.map(x => x.pcm ? x.pcm.byteLength : x), [1500, 'paused', 'resumed', 1500, 'flushed'])
  assert.ok(new Int16Array(output[0].pcm).every(x => x === 8191))
  assert.ok(new Int16Array(output[3].pcm).every(x => x === -8192))
})

test('two drops, lost ACK, pause while offline, drop midway through replay, wall clock jumps', t => {
  const initial = setup(t)
  t.mock.method(Date, 'now', () => 0)
  pair(1)
  assert.notEqual(r.label, 'Recording')
  for (const id of ids) initial.ack(id, 1600)
  assert.equal(r.label, 'Recording')
  pair(2)
  initial.ack('system', 3200)
  initial.onclose({})
  pair(3)
  r.setPaused(true)
  now += 4900
  pair(99)
  Date.now.mock.mockImplementation(() => 8e12)
  r.setPaused(false)
  pair(4)
  events.dispatchEvent(new Event('online'))
  const second = r.ws
  second.onopen()
  assert.deepEqual(audio(second), [[1600, 100, 2], [3200, 200, 3], [4800, 5300, 4], [3200, 200, -3], [4800, 5300, -4]])
  second.ack('mic', 4800)
  second.onclose({})
  pair(5)
  events.dispatchEvent(new Event('online'))
  r.ws.onopen()
  initial.ack('mic', 8000) // stale sockets cannot discard a frame
  assert.deepEqual(audio(r.ws), [[4800, 5300, 4], [6400, 5400, 5], [3200, 200, -3], [4800, 5300, -4], [6400, 5400, -5]])
  for (const id of ids) r.ws.ack(id, 8000)
  assert.equal(r.queueBytes, 0)
})

test('two independent full buffers under backpressure, exact WAV and bounded memory', async t => {
  const ws = setup(t)
  ws.bufferedAmount = 4000000
  global.gc?.()
  const start = process.memoryUsage()
  for (let i = 1; i <= 6000; i++) pair(i)
  assert.equal(r.queueBytes, 38400000)
  assert.equal(audio(ws).length, 0)
  assert.equal(r.gap, null)
  pair(6001)
  assert.match(r.notice, /losing.*10:00/)
  assert.equal(r.queueBytes, 38400000)
  global.gc?.()
  const end = process.memoryUsage()
  console.log('Full queues: additional bytes', Object.fromEntries(['arrayBuffers', 'heapUsed', 'rss'].map(k => [k, end[k] - start[k]])))
  const wav = new DataView(await unsavedWav([...r.queues.values()]).arrayBuffer())
  assert.equal(wav.getUint32(40, true), 38400000)
  assert.equal(wav.getInt16(44, true), 1)
  assert.equal(wav.getInt16(wav.byteLength - 2, true), -6000)
  ws.bufferedAmount = 0
  r.pump()
  assert.equal(audio(ws).length, 64)
  ws.ack('mic', 1600)
  pair(6002)
  assert.equal(r.queue('mic').frames.at(-1).at, 600100)
  assert.equal(r.queue('system').next, 9600000)
})

test('two hours in fast time: sample counter and time agree; no retained ACKed frames', () => {
  const queues = ids.map(id => new PcmQueue(id))
  let frames = 0
  const sink = { bufferedAmount: 0, send(bytes) {
    const view = new DataView(bytes.buffer, 1 + bytes[0])
    assert.equal(Number(view.getBigUint64(0)), Math.floor(frames / 2) * 1600)
    assert.equal(view.getUint32(8), Math.floor(frames / 2) * 100)
    frames++
  } }
  for (let i = 0; i < 72000; i++) {
    for (const q of queues) {
      q.append(new ArrayBuffer(3200), i * 100)
      q.pump(sink)
      q.ack((i + 1) * 1600, i * 100)
    }
  }
  assert.equal(frames, 144000)
  assert.ok(queues.every(q => q.frames.length === 0 && q.bytes === 0 && q.nextMs === 7200000))
})

test('slow but progressing writes stay connected; pongs cannot mask stuck writes', t => {
  const ws = setup(t)
  for (let i = 1; i <= 320; i++) {
    pair(i)
    if (i % 80 === 0) for (const id of ids) ws.ack(id, (i / 80) * 1600)
    r.watch()
    assert.equal(r.ws, ws)
  }
  assert.notEqual(r.label, 'Recording')
  for (let i = 0; i < 100; i++) {
    pair(i)
    ws.receive({ type: 'pong' })
    r.watch()
  }
  assert.notEqual(r.ws, ws)
  assert.equal(r.conn, 'reconnecting')
})

test('both kinds of speech messages clear the live warning', t => {
  const ws = setup(t)
  r.silence = new SilenceWatch(true)
  for (const msg of [{ type: 'partial', track_id: 'mic' }, { type: 'segment', segment: { seq: 1, track_id: 'system' } }]) {
    for (let i = 0; i < 9000; i++) for (const id of ids) r.silence.frame(id, 0.0015)
    r.warning = r.silence.warning
    assert.match(r.warning, /15 minutes/)
    ws.receive(msg)
    assert.equal(r.warning, '')
    assert.equal(r.silence.quietMs, 0)
  }
})

test('a continuation after a torn write starts with the first missing sample', () => {
  const q = new PcmQueue('mic')
  q.append(Int16Array.from({ length: 1600 }, (_, i) => i).buffer, 0)
  q.ack(501, 0)
  assert.equal(q.bytes, 2198)
  q.rebase(q.frames[0].at)
  const ws = new Socket()
  q.pump(ws)
  assert.deepEqual(audio(ws), [[0, 0, 501]])
})

test('a lost input drains its pre-end tail, then ignores dead frames', async t => {
  const ws = setup(t)
  r.silence = new SilenceWatch(true)
  const track = r.tracks[1]
  track.stream = { active: true, getTracks: () => [], getAudioTracks: () => [] }
  class Node {
    connect(other) { return other }
    disconnect() {}
    gain = {}
    port = { postMessage: command => {
      if (command !== 'flush') return
      this.port.onmessage({ data: { id: 'system', pcm: new Int16Array(500).fill(-2).buffer } })
      this.port.onmessage({ data: 'flushed' })
    } }
  }
  globalThis.AudioWorkletNode = Node
  r.ctx = { createMediaStreamSource: () => new Node(), createGain: () => new Node() }
  r.attachInput(track)
  pair(1)
  await r.onTrackEnded(track)
  assert.equal(track.active, false)
  pair(3)
  assert.deepEqual(audio(ws), [[0, 0, 1], [0, 0, -1], [1600, 100, -2], [1600, 100, 3]])
})
