import { api } from '../api.js'
import { recorder } from '../recorder.js'
import { h, field, busy, notice, fill, clear } from '../util.js'

export function render(root, route, app) {
  app.setTitle('Sign in')
  const status = h('p', { class: 'muted', role: 'status', 'aria-live': 'polite', 'aria-atomic': 'true', style: 'margin-bottom:18px' })
  function updateStatus() {
    let text = 'Self-hosted meeting notes. Sign in to continue.'
    if (recorder.phase === 'recording') {
      text = recorder.conn !== 'open'
        ? 'Quill cannot save this call until you sign in. This tab holds up to 10 minutes of sound. Keep it open.'
        : recorder.paused ? 'Recording is paused. Sign in to resume.'
          : 'Sign in again to see this call. It is still being recorded.'
      if (recorder.addressError) text = `This address cannot record. ${recorder.addressError} Sign in here to download unsaved sound.`
      if ([...recorder.queues.values()].some(q => q.full)) text += ' This tab is full. Quill is losing sound.'
      else if (recorder.tracks.some(t => !t.active || t.stalled)) text += ' Some sound is missing. Check your microphone and sound sharing.'
    } else if (recorder.phase === 'unsaved' || recorder.phase === 'stopping') {
      text = 'Keep this tab open. Sign in to finish saving the call.'
    }
    if (status.textContent !== text) status.textContent = text
  }
  recorder.addEventListener('change', updateStatus)
  updateStatus()
  const err = h('div', { 'aria-live': 'assertive' })
  const pw = h('input', { class: 'input', type: 'password', name: 'password', autocomplete: 'current-password', required: true, autofocus: true })
  const btn = h('button', { class: 'btn primary lg', type: 'submit', style: 'width:100%' }, 'Sign in')
  const form = h('form', { onsubmit: async (e) => {
    e.preventDefault()
    clear(err)
    busy(btn, true, 'Signing in')
    try {
      await api.post('/auth/login', { password: pw.value }, { quiet401: true })
      let back = '#/'
      try { back = sessionStorage.getItem('quill.returnTo') || '#/'; sessionStorage.removeItem('quill.returnTo') } catch { /* private mode */ }
      if (!app.signedIn()) location.hash = back.startsWith('#/signin') ? '#/' : back
    } catch (ex) {
      fill(err, notice('error', ex.status === 401 ? 'That password is not correct.' : ex.message))
      pw.select()
    } finally { busy(btn, false) }
  } },
  field('Password', pw, 'The admin password you set with the "Set Admin Password" action in StartOS.'),
  err, btn)

  root.append(h('div', { class: 'signin' }, h('div', { class: 'card' },
    h('div', { class: 'brand' }, h('img', { src: 'favicon.svg', alt: '', width: 30, height: 30 }), 'Quill'),
    status, form)))

  // Already signed in (valid cookie)? skip the form.
  let alive = true
  api.get('/auth/me', { quiet401: true }).then(auth => {
    if (alive && auth.authenticated && !app.signedIn()) location.hash = '#/'
  }).catch(() => {})
  return () => { alive = false; recorder.removeEventListener('change', updateStatus) }
}
