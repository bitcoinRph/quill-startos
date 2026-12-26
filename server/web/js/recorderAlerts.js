import { getPref, setPref } from './util.js'
import { warningTitle } from './silence.js'

const PREF = 'recorderAlerts'

export function alertPermission() {
  const api = window.Notification
  if (typeof api !== 'function' || typeof api.requestPermission !== 'function') return 'unsupported'
  return api.permission
}

export function alertsEnabled() {
  return getPref(PREF) === 'on' && alertPermission() === 'granted'
}

// Called only by the desktop alerts switch, never by the recording button.
export async function setAlertsEnabled(on) {
  let permission = alertPermission()
  if (on && permission === 'default') {
    try { permission = await window.Notification.requestPermission() } catch { permission = 'default' }
  }
  setPref(PREF, on && permission === 'granted' ? 'on' : 'off')
}

function notify(body, meetingId) {
  try {
    if (!alertsEnabled()) return
    // A chime could be picked up by system capture and cancel the quiet stop.
    const alert = new window.Notification('Quill', { body, silent: true })
    alert.onclick = () => {
      window.focus()
      if (meetingId) window.location.hash = `#/meeting/${encodeURIComponent(meetingId)}`
      alert.close()
    }
    return alert
  } catch { /* Some browsers expose the API but reject page notifications. */ }
}

// One watcher for the whole app. Keep the current page title even while a
// warning covers it. Only fixed recorder text may appear on a shared screen.
export function watchRecorderAlerts(recorder) {
  let pageTitle = ''
  let warning = ''
  let current
  function paintTitle() {
    const title = (!recorder.paused && warning) || pageTitle
    const text = title ? `${title} · Quill` : 'Quill'
    if (document.title !== text) document.title = text
  }
  recorder.addEventListener('change', () => {
    const next = recorder.phase === 'recording' ? warningTitle(recorder.warning) : ''
    const changed = next !== warning
    warning = next
    paintTitle()
    if (changed || recorder.paused) {
      current?.close()
      current = null
    }
    // A pause hides the warning without starting a second alert on resume.
    if (changed && warning && !recorder.paused) current = notify(recorder.warning)
  })
  recorder.addEventListener('autostop', ({ detail }) => {
    notify('Recording stopped after 15 minutes of silence. Click to open the meeting.', detail.id)
  })
  return (title) => { pageTitle = title; paintTitle() }
}
