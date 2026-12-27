// Browser recorder: captures mic (and optionally shared sound), turns it into 16 kHz PCM16
// with an AudioWorklet and streams it over the live WebSocket (server-spec section 6).
// One shared instance survives navigation so a recording is never tied to a view.
import { api, liveUrl } from './api.js'
import { displayOptions, missingAudio } from './capture.js'
import { SilenceWatch, stopMessage } from './silence.js'
import { debounce, fmtClock, getPref, saveBlob } from './util.js'
import { PcmQueue, unsavedWav } from './pcmQueue.js'

const micOptions = { audio: { echoCancellation: true, noiseSuppression: true, autoGainControl: true, channelCount: 1 } }
const sleep = ms => new Promise(resolve => setTimeout(resolve, ms))

class Recorder extends EventTarget {
  constructor() {
    super()
    this.reset()
    document.addEventListener('visibilitychange', () => {
      if (document.visibilityState === 'visible' && this.phase === 'recording') this.acquireWake()
    })
    window.addEventListener('beforeunload', (e) => {
      if (this.active) { e.preventDefault(); e.returnValue = '' }
    })
    window.addEventListener('online', () => {
      if (this.sending && (this.conn !== 'open' || this.queueBytes)) this.connect()
    })
  }

  reset() {
    clearTimeout(this.reconnectTimer)
    clearInterval(this.watchTimer)
    this.phase = 'idle' // idle | starting | recording | stopping | unsaved
    this.run = {}
    this.meetingId = null
    this.title = ''
    this.mode = 'mic'
    this.segments = []
    this.paused = false
    this.silence = null
    this.warning = ''
    this.levels = {}
    this.tracks = [] // {track_id, kind, speaker, label, sample_rate, active}
    this.conn = 'closed' // closed | connecting | open | reconnecting
    this.addressError = ''
    this.attempt = 0
    this.notes = ''
    this.notice = ''
    this.writeWarning = ''
    this.startedAt = null
    this.endedAt = null
    this.origin = 0
    this.ws = null
    this.queues = new Map()
    this.gaps = []
    this.continuing = false
    this.creating = false
    this.stopTask = null
    this.stopSent = false
    this.stopReason = ''
    this.serverStatus = null
    this._saveNotes = null
    this.ctx = null
    this.nodes = []
    this.streams = []
    this.wake = null
    this.reconnectTimer = null
    this.watchTimer = null
    this.serverDone = false
  }

  get active() { return this.phase !== 'idle' }
  get sending() { return !this.serverDone && !this.addressError && ['recording', 'stopping'].includes(this.phase) }
  get queueBytes() { return [...this.queues.values()].reduce((n, q) => n + q.bytes, 0) }
  get secondsLeft() { return Math.ceil(Math.max(0, ...[...this.queues.values()].map(q => q.bytes)) / 32000) }
  get tail() { return this.secondsLeft === 1 ? 'last second' : `last ${this.secondsLeft} seconds` }
  elapsedMs() { return this.startedAt == null ? 0 : Math.round((this.endedAt ?? performance.now()) - this.startedAt) - this.origin }
  queue(id) {
    if (!this.queues.has(id)) this.queues.set(id, new PcmQueue(id))
    return this.queues.get(id)
  }
  get label() {
    if (this.phase === 'stopping') return this.queueBytes ? `Saving the ${this.tail}` : 'Finishing the meeting'
    if (this.phase === 'unsaved') return 'Not saved'
    if (this.phase !== 'recording') return 'Starting'
    if (this.addressError) return 'This address cannot record'
    if (this.paused) return 'Paused'
    if (this.conn !== 'open') return this.attempt ? `Reconnecting (attempt ${this.attempt})` : 'Connecting'
    const now = performance.now()
    const live = this.tracks.filter(t => t.active)
    if (!live.length || (this.ctx && this.ctx.state !== 'running') || live.some(t => !t.received || now - t.lastFrame >= 3000)) return 'Waiting for sound'
    for (const t of live) {
      const q = this.queue(t.track_id)
      if (q.lastAck == null || now - q.lastAck > 2000 || q.bytes > 64000) return 'Waiting for the server to save audio'
    }
    return 'Recording'
  }
  get soundLabel() {
    // ACKs prove delivery, not sound. Only a new share resets heard.
    const label = this.label
    if (label === 'Recording' && this.tracks.some(t => t.active && t.track_id === 'system' && !t.heard)) return 'Waiting for call sound'
    return label
  }
  emit(type, detail) { this.dispatchEvent(new CustomEvent(type, { detail })) }
  change() {
    this.run.label = this.label
    this.emit('change')
  }

  async start({ title, mode }) {
    if (this.active) throw new Error('A recording is already running.')
    this.reset()
    this.phase = 'starting'
    const run = this.run
    const check = () => { if (run.cancelled) throw new Error('Recording cancelled.') }
    this.title = title
    this.mode = mode
    this.change()
    try {
      // getDisplayMedia needs a fresh user gesture, so ask for it before anything else awaits.
      const display = mode === 'mic' ? null : await this.pickShare()
      if (display) {
        this.streams = [display]
        check()
      }
      const mic = await navigator.mediaDevices.getUserMedia(micOptions)
      this.streams = [mic, display].filter(Boolean)
      check()
      // The user can end the share while the microphone prompt is still open.
      if (display && !display.active) throw new Error('Sound sharing stopped. Start again and keep sharing sound.')
      const me = (getPref('me', 'Me') || 'Me').trim()
      this.tracks = [{ track_id: 'mic', kind: 'mic', speaker: 'me', label: me, sample_rate: 16000, active: true, stream: mic }]
      if (display) this.tracks.push({ track_id: 'system', kind: 'system', speaker: 'them', label: 'Them', sample_rate: 16000, active: true, stream: new MediaStream(display.getAudioTracks()) })

      const meeting = await api.post('/meetings', { title, source: 'browser' })
      this.run.address = meeting.recording_address
      this.defaultTitle = !title.trim()
      this.title = meeting.title || title
      this.meetingId = meeting.id
      check()

      const Ctx = window.AudioContext || window.webkitAudioContext
      this.ctx = new Ctx({ latencyHint: 'interactive' })
      await this.ctx.resume()
      await this.ctx.audioWorklet.addModule(new URL('./worklet.js', import.meta.url).href)
      check()
      this.startedAt = performance.now()
      for (const t of this.tracks) this.attachInput(t)
      this.silence = new SilenceWatch(!!display)
      this.phase = 'recording'
      this.watchTimer = setInterval(() => this.watch(), 500)
      this.connect()
      this.acquireWake()
      this.change()
      return this.meetingId
    } catch (err) {
      await this.teardownCapture()
      const id = this.meetingId
      if (id) api.del(`/meetings/${encodeURIComponent(id)}`).catch(() => {}) // do not leave an empty meeting behind
      this.reset()
      this.change()
      throw err
    }
  }

  async pickShare() {
    const mode = this.mode
    let display
    try { display = await navigator.mediaDevices.getDisplayMedia(displayOptions(mode)) }
    catch (e) {
      if (e.name === 'NotAllowedError') throw new Error(missingAudio('', mode))
      throw e
    }
    const video = display.getVideoTracks()
    const surface = video[0]?.getSettings?.().displaySurface
    video.forEach(t => t.stop())
    if (!display.getAudioTracks().some(t => t.readyState !== 'ended')) throw new Error(missingAudio(surface, mode))
    return display
  }

  async retryShare() {
    const track = this.tracks.find(t => t.kind === 'system')
    if (!track || this.phase !== 'recording' || track.picking) return
    track.picking = true
    let next
    try {
      // Keep the mic, meeting, and old source running through the picker.
      next = await this.pickShare()
      const current = () => this.phase === 'recording' && this.tracks.includes(track)
      if (!current()) return
      const old = this.nodes.find(n => n.id === 'system')
      if (old) {
        await this.drain(old)
        if (!current()) return
        this.disconnectInput(old)
      }
      track.stream.getTracks().forEach(t => t.stop())
      track.stream = new MediaStream(next.getAudioTracks())
      this.attachInput(track)
      this.streams[1] = next
      next = null
      const q = this.queue('system')
      this.reportGap('system', q.nextMs)
      q.nextMs = Math.max(q.nextMs, this.elapsedMs())
      q.lastAck = null
      this.silence.time.system = this.silence.now
      this.notice = 'Sound sharing restarted. Some call audio may be missing.'
      this.change()
    } finally {
      track.picking = false
      next?.getTracks().forEach(t => t.stop())
    }
  }

  attachInput(t) {
    const stream = t.stream
    if (!stream.active) throw new Error('The sound source stopped. Please try again.')
    const src = this.ctx.createMediaStreamSource(stream)
    const node = new AudioWorkletNode(this.ctx, 'pcm16k', { numberOfInputs: 1, numberOfOutputs: 1, channelCount: 1, channelCountMode: 'explicit', processorOptions: { id: t.track_id } })
    const mute = this.ctx.createGain()
    mute.gain.value = 0
    src.connect(node).connect(mute).connect(this.ctx.destination)
    const input = { id: t.track_id, src, node, mute, resumes: [] }
    // The worklet's port is ordered. Drain the pre-pause tail before ending
    // the piece, even when Pause and Resume are clicked in quick succession.
    node.port.onmessage = e => {
      if (e.data === 'flushed') input.finish?.()
      else if (e.data === 'paused') this.pauseBoundary(t)
      else if (e.data === 'resumed') this.pauseBoundary(t, input.resumes.shift() - this.origin)
      else if (t.stream === stream && (t.active || input.finish)) {
        // A disconnected source can still have pre-end PCM on its ordered port.
        if (this.paused || !t.active) this.sendBinary(t.track_id, e.data.pcm)
        else this.onFrame(e.data)
      }
    }
    if (this.paused) node.port.postMessage('pause')
    this.nodes.push(input)
    t.lastFrame = performance.now()
    t.received = false
    t.heard = null
    t.active = true
    stream.getAudioTracks().forEach(mt => mt.addEventListener('ended', () => {
      if (t.stream === stream) this.onTrackEnded(t)
    }))
  }

  async onTrackEnded(t) {
    if (!t.active || this.phase !== 'recording' || !this.tracks.includes(t)) return
    t.active = false
    this.levels[t.track_id] = 0
    const input = this.nodes.find(n => n.id === t.track_id)
    t.stream?.getTracks().forEach(mt => mt.stop())
    if (input) {
      this.change()
      await this.drain(input)
      if (this.phase !== 'recording' || !this.tracks.includes(t)) return
      this.disconnectInput(input)
    }
    this.reportGap(t.track_id, this.queue(t.track_id).nextMs)
    if (t.kind === 'mic') {
      this.notice = 'The microphone stopped. Trying to open it again.'
      this.change()
      let mic
      let expired = false
      try {
        const opening = navigator.mediaDevices.getUserMedia(micOptions).then(s => {
          if (expired) s.getTracks().forEach(mt => mt.stop())
          return s
        })
        mic = await Promise.race([opening, sleep(8000)])
        expired = true
        if (!mic || this.phase !== 'recording' || !this.tracks.includes(t)) throw new Error('Microphone unavailable')
        t.stream = mic
        this.streams[0] = mic
        this.attachInput(t)
        const q = this.queue(t.track_id)
        q.lastAck = null
        q.nextMs = Math.max(q.nextMs, this.elapsedMs())
        this.notice = 'The microphone stopped and reopened. Your voice may be missing for a moment.'
        this.emit('incident', { message: this.notice, title: 'Microphone reopened' })
        this.change()
        return
      } catch {
        mic?.getTracks().forEach(mt => mt.stop())
        if (this.phase !== 'recording' || !this.tracks.includes(t)) return
      }
    }
    this.silence.end(t.track_id)
    this.warning = this.silence.warning
    this.notice = t.kind === 'system' ? 'Sound sharing stopped.' : 'Quill could not reopen the microphone.'
    this.emit('incident', { message: this.notice, title: t.kind === 'system' ? 'Sharing stopped' : 'Microphone lost' })
    this.change()
  }

  onFrame({ id, pcm, rms }) {
    const t = this.tracks.find(t => t.track_id === id)
    if (t && !t.active || !['recording', 'stopping'].includes(this.phase)) return
    if (this.paused) { this.levels[id] = 0; return }
    if (t) {
      t.lastFrame = performance.now()
      t.received = true
      if (!t.heard && rms > 0) {
        t.heard = true
        if (id === 'system') this.change()
      }
      if (t.stalled) {
        const q = this.queue(id)
        q.nextMs = Math.max(q.nextMs, this.elapsedMs() - pcm.byteLength / 32)
        t.stalled = false
        if (!this.tracks.some(track => track.stalled && track.active)) {
          this.notice = 'Sound resumed. Part of the recording may be missing.'
          this.emit('incident', { topic: 'sound', title: 'Sound resumed', message: this.notice, silent: true })
        }
        this.change()
      }
    }
    const level = Math.min(1, Math.sqrt(rms) * 1.6)
    this.levels[id] = level
    this.emit('level')
    this.sendBinary(id, pcm)
    if (this.phase !== 'recording' || !this.silence) return
    this.silence.frame(id, rms)
    if (this.warning !== this.silence.warning) {
      this.warning = this.silence.warning
      this.change()
    }
  }

  get gap() { return this.gaps[0] ?? null }

  reportGap(id, at) {
    const gap = { type: 'gap', track_id: id, at_ms: Math.round(at) }
    if (this.gaps.some(g => g.track_id === id && g.at_ms === gap.at_ms)) return
    this.gaps.push(gap)
    this.sendJSON(gap)
  }

  sendBinary(id, pcm) {
    const q = this.queue(id)
    const at = q.nextMs
    if (!q.append(pcm, performance.now()) && !q.full) {
      q.full = true
      this.reportGap(id, at)
      q.lossAt = fmtClock(at)
      this.notice = `Memory is full. Quill is losing ${id === 'mic' ? 'microphone' : 'shared'} sound. Loss began at ${q.lossAt}. Keep this tab open.`
      this.emit('incident', { topic: `full-${id}`, message: this.notice, title: 'Sound is being lost' })
      this.change()
    }
    this.pump()
  }

  sendJSON(obj) {
    if (this.ws && this.ws.readyState === WebSocket.OPEN) { this.ws.send(JSON.stringify(obj)); return true }
    return false
  }

  disconnect() {
    clearTimeout(this.reconnectTimer)
    const ws = this.ws
    this.ws = null
    this.conn = 'closed'
    if (ws) ws.close()
  }

  describe(t) {
    this.sendJSON({ type: 'track', track_id: t.track_id, kind: t.kind, speaker: t.speaker, label: t.label, sample_rate: 16000, elapsed_ms: this.elapsedMs() })
  }

  pump() {
    if (this.ws?.readyState !== WebSocket.OPEN || this.conn !== 'open') return
    for (const q of this.queues.values()) q.pump(this.ws)
  }

  confirm(q, samples) {
    const advanced = samples > q.confirmed
    if (!q.ack(samples, this.lastReply)) return false
    if (advanced && this.writeWarning) {
      if (this.notice === this.writeWarning) this.notice = ''
      this.writeWarning = ''
      this.change()
    }
    return true
  }

  connect() {
    if (!this.sending || this.creating) return
    this.disconnect()
    this.conn = this.attempt ? 'reconnecting' : 'connecting'
    this.change()
    if (this.continuing) return this.createContinuation()
    this.lastReply = this.lastPing = performance.now()
    this.run.id ??= crypto.randomUUID().replaceAll('-', '')
    const ws = new WebSocket(liveUrl(this.meetingId), ['quill.pcm.v2', `quill.recorder.${this.run.id}`])
    ws.binaryType = 'arraybuffer'
    this.ws = ws
    const begin = (stored) => {
      if (this.ws !== ws) return
      if (stored) {
        for (const [id, q] of this.queues) {
          const samples = stored[id] ?? 0
          if (samples < q.confirmed) this.notice = 'The server lost some saved sound. Quill is sending what this tab still has.'
          this.confirm(q, samples)
        }
      }
      for (const t of this.tracks) this.describe(t)
      for (const gap of this.gaps) this.sendJSON(gap)
      for (const q of this.queues.values()) q.reconnect(performance.now())
      this.conn = 'open'
      this.stopSent = false
      this.pump()
      if (this.notes) this.sendJSON({ type: 'note', markdown: this.notes })
      this.change()
    }
    // Negotiate the durable prefix before sending even the first frame.
    ws.onopen = () => { if (!ws.protocol) begin() }
    ws.onmessage = (ev) => {
      if (this.ws !== ws || typeof ev.data !== 'string') return
      let msg
      try { msg = JSON.parse(ev.data) } catch { return }
      this.lastReply = performance.now()
      if (msg.type === 'ready' && this.conn !== 'open') return begin(msg.stored)
      if (msg.type === 'stop_requested') {
        if (this.phase === 'recording') this.stop('Recording stopped in another tab.')
        return
      }
      if (this.silence && (msg.type === 'partial' || msg.type === 'segment')) {
        this.silence.speech(msg.track_id ?? msg.segment?.track_id)
        if (this.warning !== this.silence.warning) {
          this.warning = this.silence.warning
          this.change()
        }
      }
      if (msg.type === 'ack') {
        const q = this.queues.get(msg.track_id)
        if (q && this.confirm(q, msg.samples)) {
          this.attempt = 0
          this.progress = this.lastReply
          if (q.full && q.bytes <= 599 * 32000) {
            q.full = false
            this.notice = `Memory filled up. Some ${msg.track_id === 'mic' ? 'microphone' : 'shared'} sound was lost starting at ${q.lossAt}.`
            this.emit('incident', { topic: `full-${msg.track_id}`, title: 'Sound was lost', message: this.notice, silent: true })
            this.change()
          }
          this.pump()
        }
      } else if (msg.type === 'partial') this.emit('partial', msg)
      else if (msg.type === 'highlight') this.emit('highlight', msg.highlight)
      else if (msg.type === 'segment' && msg.segment) {
        const s = msg.segment
        const i = this.segments.findIndex((x) => x.seq === s.seq)
        if (i >= 0) this.segments[i] = s
        else this.segments.push(s)
        this.emit('segment', s)
      } else if (msg.type === 'status') {
        this.lastStatus = msg
        this.emit('status', msg)
        if (['processing', 'ready', 'failed'].includes(msg.status)) this.closed(msg)
      } else if (msg.type === 'error') {
        if (msg.code === 'recorder_busy') {
          this.disconnect()
          this.serverDone = true
          this.notice = msg.message
          this.emit('incident', { title: 'Another recorder is active', message: this.notice })
          this.stop()
          return
        }
        if (msg.code === 'meeting_closed') return this.closed(msg)
        this.notice = msg.message || 'The server reported an error.'
        if (msg.code === 'write_failed') this.writeWarning = this.notice
        this.change()
      }
    }
    ws.onclose = (e) => {
      if (this.ws !== ws) return
      if (e.code === 4403) {
        this.disconnect()
        this.addressError = this.run.address ? `Open Quill at ${this.run.address}.` : 'Check the address for Quill.'
        this.change()
        return
      }
      if (e.code === 4409 || e.code === 4404) return this.closed({})
      this.scheduleReconnect()
    }
  }

  scheduleReconnect() {
    this.disconnect()
    if (!this.sending) return
    this.attempt += 1
    this.conn = 'reconnecting'
    const delay = Math.min(this.phase === 'stopping' ? 2000 : 8000, 500 * 2 ** Math.min(this.attempt - 1, 4)) + Math.random() * 300
    this.reconnectTimer = setTimeout(() => this.connect(), delay)
    this.change()
  }

  watch() {
    if (!this.sending) return
    const now = performance.now()
    if (this.phase === 'recording' && !this.paused) {
      const wasStalled = this.tracks.some(t => t.active && t.stalled)
      for (const t of this.tracks) {
        if (!t.active || now - t.lastFrame < 3000 || t.stalled) continue
        t.stalled = true
        this.reportGap(t.track_id, this.queue(t.track_id).nextMs)
      }
      if (!wasStalled && this.tracks.some(t => t.active && t.stalled)) {
        this.ctx?.resume().catch(() => {})
        this.notice = 'Sound stopped reaching Quill. Check the sound settings in this tab.'
        this.emit('incident', { topic: 'sound', title: 'Sound stopped', message: this.notice })
        this.change()
      }
    }
    // Status and pong do not prove writes. Any forward progress per track
    // buys another interval, independent of how far transcription lags.
    const stuck = [...this.queues.values()].some(q => q.waitingSince != null && now - q.waitingSince >= 10000)
    if (this.ws && (now - this.lastReply >= 10000 || this.conn === 'open' && stuck)) {
      this.attempt++
      this.connect()
    } else if (this.conn === 'open') {
      this.pump()
      if (now - this.lastPing >= 4000) { this.lastPing = now; this.sendJSON({ type: 'ping' }) }
    }
    if (this.run.label !== this.label) this.change()
  }

  closed(msg) {
    this.disconnect()
    for (const [id, samples] of Object.entries(msg.stored || {})) this.queues.get(id)?.ack(samples, performance.now())
    if (msg.reason === 'stopped' || (this.phase === 'stopping' && !this.queueBytes && !this.nodes.length)) {
      this.serverDone = true
      this.serverStatus = msg.status || 'processing'
      if (this.phase === 'recording') this.stop('Recording stopped in another tab.')
      return
    }
    this.continuing = true
    this.previous = msg.reason === 'expired' ? this.meetingId : null
    this.connect()
  }

  async createContinuation() {
    this.creating = true
    const run = this.run
    const title = `${this.title.replace(/ \(continued\)$/, '').slice(0, 188)} (continued)`
    try {
      const name = this.defaultTitle ? { fallback_title: title } : { title }
      const meeting = await api.post('/meetings', {
        ...name, source: 'browser', continued_from: this.previous, recorder: `quill.recorder.${run.id}`,
      }, { signal: AbortSignal.timeout(8000) })
      if (this.run !== run) return
      const origin = Math.min(this.elapsedMs(), ...[...this.queues.values()].map(q => q.frames[0]?.at ?? Infinity))
      for (const q of this.queues.values()) q.rebase(origin)
      this.origin += origin
      this.gaps = this.gaps.filter(g => g.at_ms >= origin).map(g => ({ ...g, at_ms: g.at_ms - origin }))
      this.meetingId = meeting.id
      this.title = title
      this.segments = []
      this.continuing = this.creating = false
      this.notice = 'The first meeting closed. Quill started a new meeting marked “(continued)” for the remaining sound.'
      this.emit('incident', { title: 'Meeting continued', message: this.notice })
      this.connect()
    } catch {
      if (this.run !== run) return
      this.creating = false
      this.scheduleReconnect()
    }
  }

  // Close immediately only if no unsent frames would be stranded. Across
  // drops the time jump itself starts the new piece on the server.
  setPaused(on) {
    if (this.phase !== 'recording' || this.paused === !!on) return
    this.paused = !!on
    for (const t of this.tracks) {
      if (!t.active) continue
      const input = this.nodes.find(n => n.id === t.track_id)
      if (input) {
        if (!on) input.resumes.push(this.elapsedMs() + this.origin)
        input.node.port.postMessage(on ? 'pause' : 'resume')
      } else this.pauseBoundary(t, on ? null : this.elapsedMs())
      this.levels[t.track_id] = 0
      t.received = false
      t.lastFrame = performance.now()
    }
    this.emit('level')
    this.change()
  }

  pauseBoundary(t, resumeAt = null) {
    const q = this.queue(t.track_id)
    if (resumeAt == null) {
      if (q.caughtUp) this.sendJSON({ type: 'track_end', track_id: t.track_id })
    } else {
      q.nextMs = Math.max(q.nextMs, resumeAt)
      this.describe(t)
    }
  }

  async mark() {
    if (!this.meetingId) return null
    return api.post(`/meetings/${encodeURIComponent(this.meetingId)}/highlights`, { at_ms: this.elapsedMs() })
  }

  setNotes(markdown) {
    this.notes = markdown
    if (!this._saveNotes) {
      this._saveNotes = debounce(() => {
        this.sendJSON({ type: 'note', markdown: this.notes })
        if (this.meetingId) api.patch(`/meetings/${encodeURIComponent(this.meetingId)}`, { user_notes_md: this.notes }).catch(() => {})
      }, 900)
    }
    this._saveNotes()
  }

  async acquireWake() {
    try {
      if (!('wakeLock' in navigator) || (this.wake && !this.wake.released)) return
      this.wake = await navigator.wakeLock.request('screen')
    } catch { /* not allowed or unsupported: the page just may sleep */ }
  }

  disconnectInput(n) {
    n.node.port.onmessage = null
    try { n.src.disconnect(); n.node.disconnect(); n.mute.disconnect() } catch { /* already gone */ }
    this.nodes = this.nodes.filter(input => input !== n)
  }

  drain(n) {
    // Stop and device loss can race. Share the barrier so neither can close
    // the port on the other, or receive audio from a new source in the tail.
    if (!n.drain) {
      try { n.src.disconnect() } catch { /* source already detached */ }
      n.drain = new Promise(resolve => {
        const failed = () => {
          this.reportGap(n.id, this.queue(n.id).nextMs)
          n.finish()
        }
        const timeout = setTimeout(failed, 1000)
        n.finish = () => { clearTimeout(timeout); resolve() }
        try { n.node.port.postMessage('flush') } catch { failed() }
      })
    }
    return n.drain
  }

  async teardownCapture() {
    const flushes = this.nodes.map(n => this.drain(n))
    this.streams.forEach((s) => s.getTracks().forEach((t) => t.stop()))
    this.streams = []
    await Promise.all(flushes)
    for (const n of this.nodes) this.disconnectInput(n)
    if (this.ctx) { try { await this.ctx.close() } catch { /* closed */ } this.ctx = null }
    if (this.wake) { try { await this.wake.release() } catch { /* released */ } this.wake = null }
  }

  stop(reason = '') {
    if (this.phase === 'starting') {
      this.run.cancelled = true
      this.streams.forEach(s => s.getTracks().forEach(t => t.stop()))
      return Promise.resolve(null)
    }
    if (this.phase === 'idle') return Promise.resolve(null)
    if (this.stopTask) return this.stopTask
    if (reason) this.stopReason = reason
    this.stopTask = this.finish().finally(() => { this.stopTask = null })
    return this.stopTask
  }

  async finish() {
    this.phase = 'stopping'
    this.endedAt ??= performance.now()
    this.change()
    if (this._saveNotes) this._saveNotes.flush()
    await this.teardownCapture()
    this.progress = performance.now()
    if (this.conn !== 'open') this.connect()
    while (this.sending && performance.now() - this.progress < 15000) {
      if (!this.queueBytes && !this.stopSent && this.conn === 'open') {
        for (const t of this.tracks) this.sendJSON({ type: 'track_end', track_id: t.track_id })
        if (this.notes) this.sendJSON({ type: 'note', markdown: this.notes })
        this.stopSent = this.sendJSON({ type: 'stop' })
      }
      await sleep(50)
    }
    this.disconnect()
    const id = this.meetingId
    if (this.stopReason) {
      const result = stopMessage(this.queueBytes ? null : this.serverStatus)
      this.emit('autostop', { id, message: `${this.stopReason} ${result}` })
    }
    this.stopReason = ''
    if (!this.serverDone || this.queueBytes) {
      this.phase = 'unsaved'
      if (this.addressError) this.notice = `This address cannot record. ${this.addressError} Download any unsaved sound before leaving.`
      else if (this.serverDone) this.notice = `The meeting ended. The ${this.tail} of sound is still in this tab only. Download it before you leave.`
      else if (this.queueBytes) this.notice = `Quill could not confirm the ${this.tail}. Keep this tab open to save the sound.`
      else this.notice = 'Sound was saved, but Quill could not confirm the meeting ended.'
      this.change()
      return null
    }
    this.reset()
    this.change()
    return id
  }

  download() {
    if (this.queueBytes) saveBlob(unsavedWav([...this.queues.values()]), 'unsaved-audio.wav')
  }

  // test hook for the dev mock: force the socket to drop so reconnect can be exercised
  _dropSocket() { if (this.ws) this.ws.close(4000, 'test drop') }
}

export const recorder = new Recorder()
window.__quillRecorder = recorder // handy for debugging in the console
