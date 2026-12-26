// Use the worklet's raw RMS, not the amplified meter. Ignore faint room noise
// and mic hiss below 0.5% of full scale. This detects sound, not speech.
const SOUND = 0.005
// Require a stronger mic signal before warning a listener about the other side.
const MIC_ACTIVITY = 0.01
const FRAME_MS = 100
const MISSING = 'Quill hears your mic but not the other side. Check that you’re sharing sound from the call.'
const NO_MIC = 'Quill hears the call but not your microphone. Check that your mic is on.'
const QUIET = 'No sound for 15 minutes. Quill will stop and save after 45 quiet minutes unless it hears sound.'

export function warningTitle(warning) {
  if (warning === MISSING) return 'No sound from the other side'
  if (warning === NO_MIC) return 'No sound from your microphone'
  if (warning === QUIET) return 'Recording will stop'
  return ''
}

export function stopMessage(status) {
  const why = 'Quill stopped recording after 45 minutes of silence.'
  if (status === 'ready') return `${why} Quill saved the recording.`
  if (status === 'processing') return `${why} Your server is finishing the recording.`
  return `${why} Check the meeting. Quill could not confirm the save.`
}

// Count captured audio, not wall time. A pause sends no frames here. When two
// ports deliver in either order, wait for both before deciding a period was quiet.
export class SilenceWatch {
  constructor(shared) {
    this.time = { mic: 0, system: shared ? 0 : Infinity }
    this.last = { mic: 0, system: 0 }
    this.firstMic = 0
    this.firstCall = 0
    this.micSignal = 0
    this.lastSpeech = 0
    this.stopped = false
  }

  end(id) { this.time[id] = Infinity }

  // Recognition can hear words below the level threshold. Count them at
  // receipt, even if the result was delayed by replay or transcription.
  speech(id) {
    if (this.stopped || !Number.isFinite(this.now)) return
    this.lastSpeech = this.now
    if (id === 'mic' || id === 'system') this.last[id] = Math.max(this.last[id], this.now)
  }

  frame(id, rms) {
    if (this.stopped || !Number.isFinite(this.time[id])) return
    this.time[id] += FRAME_MS
    if (rms >= SOUND) this.last[id] = this.time[id]
    if (id === 'mic' && rms > 0) this.micSignal = this.time.mic
    if (id === 'system' && rms >= SOUND && this.firstCall <= this.last.mic) this.firstCall = this.time.system
    // Only the first mic activity since the last shared sound matters. Its
    // matching system frame may still be waiting in the other port's queue.
    if (id === 'mic' && rms >= MIC_ACTIVITY && this.firstMic <= this.last.system) this.firstMic = this.time.mic
    if (this.quietMs >= 2_700_000) this.stopped = true
  }

  get now() { return Math.min(this.time.mic, this.time.system) }
  get quietMs() { return this.now - Math.max(this.last.mic, this.last.system, this.lastSpeech) }

  get warning() {
    if (this.stopped || !Number.isFinite(this.now)) return ''
    if (this.quietMs >= 900_000) return QUIET
    if (!Number.isFinite(this.time.system) || !Number.isFinite(this.time.mic)) return ''
    // Digital mute is clear quickly. Give a listener with faint room noise
    // longer before suggesting a mic check.
    if (this.firstCall > this.last.mic && this.last.system - this.firstCall >= 45000 &&
        (this.now - this.micSignal >= 45000 || this.now - this.last.mic >= 180000)) return NO_MIC
    const limit = this.last.system ? 120_000 : 45_000
    const spoke = this.firstMic > this.last.system && this.firstMic <= this.now
    return spoke && this.now - this.last.system >= limit ? MISSING : ''
  }
}
