// One contiguous sample counter per track. Time on the meeting clock can jump
// (pause, suspended input, full queue); the sample counter never skips a byte.
const RATE = 16000
const CAPACITY = 600 * RATE
const WINDOW = 32 // bound copies in the WebSocket, including on fast replay

export class PcmQueue {
  constructor(id) {
    this.id = new TextEncoder().encode(id)
    this.frames = []
    this.recent = [] // short rollback window, never part of the unsaved download
    this.next = 0
    this.confirmed = 0
    this.sent = 0
    this.nextMs = 0
    this.lastAck = null
    this.waitingSince = null
  }

  get bytes() { return 2 * (this.next - this.confirmed) }
  get caughtUp() { return this.sent === this.frames.length }

  append(pcm, now) {
    const count = pcm.byteLength / 2
    if (!count) return true
    // Do not evict unconfirmed speech. Leave a time gap on overflow.
    const at = this.nextMs
    this.nextMs += count / 16
    if (this.bytes + pcm.byteLength > 2 * CAPACITY) return false
    if (!this.frames.length) this.waitingSince = now
    this.frames.push({ pcm, first: this.next, at: Math.round(at) })
    this.next += count
    return true
  }

  reconnect(now) {
    this.sent = 0
    this.lastAck = null
    this.waitingSince = this.bytes ? now : null
  }

  pump(ws) {
    while (this.sent < WINDOW && !this.caughtUp && ws.bufferedAmount < 256000) {
      const { pcm, first, at } = this.frames[this.sent]
      const offset = 1 + this.id.length
      const bytes = new Uint8Array(offset + 12 + pcm.byteLength)
      bytes[0] = this.id.length
      bytes.set(this.id, 1)
      const header = new DataView(bytes.buffer, offset)
      header.setBigUint64(0, BigInt(first))
      header.setUint32(8, at)
      bytes.set(new Uint8Array(pcm), offset + 12)
      ws.send(bytes)
      this.sent++
    }
  }

  ack(samples, now) {
    if (!Number.isSafeInteger(samples) || samples < 0 || samples === this.confirmed || samples > this.next) return false
    if (samples < this.confirmed) {
      this.frames = this.recent.concat(this.frames)
      this.recent = []
      this.sent = 0
      // If even the oldest frame is too new, its original index and time
      // tell the server exactly where to start a fresh piece.
      samples = Math.max(samples, this.frames[0]?.first ?? this.next)
    }
    // The closing cursor can fall inside a frame if the server died during
    // a write and grace expired. Don't repeat that prefix in a continuation.
    while (this.frames.length) {
      const f = this.frames[0]
      const end = f.first + f.pcm.byteLength / 2
      if (end > samples) {
        const skip = samples - f.first
        if (skip > 0) {
          this.recent.push({ ...f, pcm: f.pcm.slice(0, skip * 2) })
          f.pcm = f.pcm.slice(skip * 2)
          f.at += Math.floor(skip / 16)
          f.first = samples
        }
        break
      }
      this.recent.push(this.frames.shift())
      if (this.sent) this.sent--
    }
    this.confirmed = samples
    while (this.recent.length && this.recent[0].first < samples - 3 * RATE) this.recent.shift()
    this.lastAck = now
    this.waitingSince = this.bytes ? now : null
    return true
  }

  rebase(origin) {
    this.recent = []
    for (const frame of this.frames) {
      frame.first -= this.confirmed
      frame.at -= origin
    }
    this.nextMs = Math.max(0, this.nextMs - origin)
    this.next -= this.confirmed
    this.confirmed = this.sent = 0
    this.lastAck = null
  }
}

// One user-requested WAV, not multiple automatic downloads that a browser may
// block. Align channels by capture time; omit pauses where neither has samples.
export function unsavedWav(queues) {
  const channels = queues.length
  const chunks = []
  let size = 0
  const cursors = queues.map(q => q.frames.map(f => ({ at: f.at * 16, pcm: new Int16Array(f.pcm) })))
  while (cursors.some(c => c.length)) {
    const at = Math.min(...cursors.map(c => c[0]?.at ?? Infinity))
    const n = Math.min(...cursors.map(c => !c.length ? Infinity : c[0].at === at ? c[0].pcm.length : c[0].at - at))
    const chunk = new Int16Array(n * channels)
    cursors.forEach((c, i) => {
      if (c[0]?.at !== at) return
      const f = c[0]
      for (let j = 0; j < n; j++) chunk[j * channels + i] = f.pcm[j]
      f.at += n
      f.pcm = f.pcm.subarray(n)
      if (!f.pcm.length) c.shift()
    })
    chunks.push(chunk)
    size += chunk.byteLength
  }
  const header = new DataView(new ArrayBuffer(44))
  const word = (offset, value) => header.setUint32(offset, value, true)
  const short = (offset, value) => header.setUint16(offset, value, true)
  new Uint8Array(header.buffer).set(new TextEncoder().encode('RIFF    WAVEfmt '))
  word(4, 36 + size); word(16, 16); short(20, 1); short(22, channels)
  word(24, RATE); word(28, RATE * channels * 2); short(32, channels * 2); short(34, 16)
  new Uint8Array(header.buffer).set(new TextEncoder().encode('data'), 36)
  word(40, size)
  return new Blob([header, ...chunks], { type: 'audio/wav' })
}
