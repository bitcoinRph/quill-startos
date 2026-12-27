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
    // A chime could be picked up by system capture and clear the warning.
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
  const notices = new Map()
  function paintTitle() {
    const reconnecting = recorder.phase === 'recording' && recorder.conn === 'reconnecting'
    const title = (!recorder.paused && warning) || [...notices.values()].at(-1) || (reconnecting ? '' : pageTitle)
    const waiting = recorder.phase === 'recording' && recorder.label?.startsWith('Waiting for the server')
    const prefix = reconnecting ? 'Reconnecting · ' : waiting ? 'Waiting for the server to save audio · ' : ''
    const locked = pageTitle === 'Sign in' && recorder.phase === 'recording'
    const text = locked ? `${recorder.paused ? 'Recording paused' : 'Recording'} · ${prefix}Sign in · Quill`
      : prefix + (title ? `${title} · Quill` : 'Quill')
    if (document.title !== text) document.title = text
  }
  recorder.addEventListener('change', () => {
    const next = recorder.phase === 'recording' ? warningTitle(recorder.warning) : ''
    // The elapsed time changes each minute, but it is the same silence.
    const changed = next !== warning && !(next.startsWith('No sound for ') && warning.startsWith('No sound for '))
    warning = next
    paintTitle()
    if (changed || recorder.paused) {
      current?.close()
      current = null
    }
    // A pause hides the warning without starting a second alert on resume.
    if (changed && warning && !recorder.paused) current = notify(recorder.warning)
  })
  function keep(detail, title) {
    notices.set(detail, title)
    paintTitle()
    if (!detail.silent) notify(detail.id ? 'Recording stopped. Click to open the meeting.' : title, detail.id)
  }
  recorder.addEventListener('autostop', ({ detail }) => keep(detail, 'Recording stopped'))
  recorder.addEventListener('incident', ({ detail }) => keep(detail, detail.title))
  recorder.addEventListener('dismiss', ({ detail }) => {
    notices.delete(detail)
    paintTitle()
  })
  return (title) => { pageTitle = title; paintTitle() }
}
