import assert from 'node:assert/strict'
import test from 'node:test'
import { PcmQueue } from '../web/js/pcmQueue.js'
import { watchRecorderAlerts } from '../web/js/recorderAlerts.js'

test('the durable cursor can retreat into or beyond the rescue window', () => {
  for (const kept of [0, 54321]) {
    const q = new PcmQueue('mic')
    for (let i = 0; i < 60; i++) {
      q.append(new Int16Array(1600).fill(i).buffer, i * 100)
      q.ack((i + 1) * 1600, i * 100)
    }
    q.append(new Int16Array(1600).fill(60).buffer, 6000)
    assert.ok(q.ack(kept, 6100))
    const first = q.frames[0].first
    if (kept) assert.equal(first, kept)
    else assert.ok(first > 0 && first <= 48000)
    for (const f of q.frames) assert.equal(new Int16Array(f.pcm)[0], Math.floor(f.first / 1600))
    assert.equal(q.bytes, (97600 - first) * 2)
  }
})

test('a stalled ACK is visible in another tab', () => {
  globalThis.document = {}
  const recorder = Object.assign(new EventTarget(), { phase: 'recording', conn: 'open', label: 'Waiting for the server to save audio' })
  watchRecorderAlerts(recorder)('New meeting')
  assert.match(document.title, /Waiting for the server/)
})
