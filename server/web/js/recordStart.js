import { captureChoices, captureError } from './capture.js'
import { recorder } from './recorder.js'
import { h, icon, getPref, setPref, notice, fill } from './util.js'

export function preferredMode() {
  const choices = captureChoices(navigator)
  const saved = getPref('recordMode')
  if (saved === 'mic' || (['tab', 'system'].includes(saved) && choices[saved])) return saved
  return choices.system ? 'system' : 'mic'
}

export function prompt(mode = preferredMode()) {
  if (mode === 'system') return 'Pick “Entire screen”, turn on “Share system audio” and allow the mic.'
  if (mode === 'tab') return 'Pick the call tab, turn on “Share tab audio” and allow the mic.'
  return 'Allow the microphone. Only sound it picks up will be saved.'
}

export const startError = h('div', { 'aria-live': 'assertive' })
export const recordButton = h('button', { type: 'button', class: 'btn primary quick-record',
  onclick: () => startCall() }, icon('mic'), 'Record a call')

export async function startCall(mode = preferredMode(), title = '', error = startError) {
  if (recorder.active) return
  fill(startError)
  fill(error)
  try {
    if (!window.isSecureContext || !navigator.mediaDevices?.getUserMedia) throw new Error('Open Quill over HTTPS in a browser with microphone access.')
    // The picker must run in the click, before any route change or fetch.
    await recorder.start({ mode, title })
    setPref('recordMode', mode)
    location.hash = '#/new/recorder'
  } catch (ex) {
    if (!error.isConnected) return
    fill(error, notice('error', captureError(ex, mode), ' ',
      h('button', { type: 'button', class: 'btn', onclick: () => startCall(mode, title, error) }, 'Try again')))
  }
}

recorder.addEventListener('change', () => { recordButton.hidden = recorder.active })
