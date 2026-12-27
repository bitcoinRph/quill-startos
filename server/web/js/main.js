// App shell, hash router and global chrome (sidebar, search, palette, shortcuts, theme).
import { api, onUnauthorized } from './api.js'
import { h, icon, clear, debounce, modal, THEMES, currentTheme, applyTheme, fmtClock, confirmDialog, fill } from './util.js'
import { recorder } from './recorder.js'
import { recordButton, startError, prompt } from './recordStart.js'
import { watchRecorderAlerts } from './recorderAlerts.js'
import { newMeetingRoom } from './flows.js'
import { NAV, commands } from './components/commands.js'
import { installShortcuts, setPageKeys, showShortcutHelp } from './components/shortcuts.js'
import { openPalette } from './components/palette.js'
import { searchAll, resultOption } from './components/search.js'

const shell = document.getElementById('shell')
const VIEWS = {
  '': () => import('./views/home.js'),
  meetings: () => import('./views/meetings.js'),
  library: () => import('./views/meetings.js'),
  meeting: () => import('./views/meeting.js'),
  room: () => import('./views/room.js'),
  ask: () => import('./views/ask.js'),
  actions: () => import('./views/actions.js'),
  people: () => import('./views/people.js'),
  new: () => import('./views/new.js'),
  settings: () => import('./views/settings/index.js'),
  signin: () => import('./views/signin.js'),
  s: () => import('./views/share.js'),
}
const CHROMELESS = new Set(['signin', 's'])

let cleanup = null
let main = null
let navEls = {}
let recPills = []
let token = 0
let activeHash = location.hash

export function parseHash() {
  const raw = location.hash.replace(/^#\/?/, '')
  const [path, qs = ''] = raw.split('?')
  const parts = path.split('/').filter(Boolean).map(decodeURIComponent)
  // Links the server writes (chat messages, the Granola-compatible API) use #/meetings/<id>.
  if (parts[0] === 'meetings' && parts[1]) parts[0] = 'meeting'
  return { name: parts[0] || '', parts, query: Object.fromEntries(new URLSearchParams(qs)) }
}

const app = {
  setTitle: watchRecorderAlerts(recorder),
  go(hash) { location.hash = hash },
  setKeys: setPageKeys,
  beforeLeave: null,
  signedIn() {
    locked = false
    toasts.hidden = false
    if (recorder.sending) recorder.connect()
    if (recorder.active) location.hash = '#/new/recorder'
    return recorder.active
  },
}

const sessions = window.BroadcastChannel && new BroadcastChannel('quill-session')

function anotherRecorder() {
  if (!sessions) return false
  return new Promise(resolve => {
    const id = crypto.getRandomValues(new Uint32Array(4)).join('-')
    function finish(found) {
      clearTimeout(timer)
      sessions.removeEventListener('message', reply)
      resolve(found)
    }
    function reply({ data }) { if (data?.recording === id) finish(true) }
    const timer = setTimeout(() => finish(false), 400)
    sessions.addEventListener('message', reply)
    sessions.postMessage({ recordingCheck: id })
  })
}

async function signOut() {
  if (app.beforeLeave && !await app.beforeLeave()) return
  if (!recorder.active && await anotherRecorder() && !await confirmDialog({
    title: 'Another tab is recording',
    body: 'If the connection drops after you sign out, Quill can’t save more sound until you sign back in. The recording tab can hold up to 10 minutes.',
    confirm: 'Sign out', danger: true,
  })) return
  if (recorder.active) {
    if (!await confirmDialog({ title: 'Sign out?', body: 'Quill will stop and save the recording before signing you out. If it can’t save, you’ll stay signed in.', confirm: 'Sign out', danger: true })) return
    await recorder.stop()
    if (recorder.active && recorder.phase !== 'starting') return
  }
  try { await api.post('/auth/logout', undefined, { quiet401: true }) } catch { return }
  app.beforeLeave = null
  sessions?.postMessage('signed-out')
  location.hash = '#/signin'
}

function themeButton(cls) {
  const b = h('button', { class: cls, type: 'button', onclick: () => { applyTheme(THEMES[(THEMES.indexOf(currentTheme()) + 1) % THEMES.length]); sync() } })
  function sync() {
    const t = currentTheme()
    fill(b, icon(t === 'dark' ? 'moon' : t === 'light' ? 'sun' : 'auto'), cls.includes('side-btn') ? h('span', null, `Theme: ${t}`) : null)
    b.title = `Theme: ${t}. Click to change.`
    b.setAttribute('aria-label', `Theme: ${t}. Click to change.`)
  }
  sync()
  return b
}

function globalSearch() {
  const input = h('input', { id: 'gsearch', class: 'gs-input', type: 'search', role: 'combobox', 'aria-expanded': 'false', 'aria-controls': 'gs-list', 'aria-autocomplete': 'list', placeholder: 'Search meetings, notes and transcripts', 'aria-label': 'Search meetings, notes and transcripts', 'aria-keyshortcuts': '/', autocomplete: 'off' })
  const list = h('div', { class: 'gs-list', id: 'gs-list', role: 'listbox', 'aria-label': 'Search results', hidden: true })
  let items = []
  let active = -1
  let ctrl = null
  const show = (on) => { list.hidden = !on; input.setAttribute('aria-expanded', String(on)) }
  const mark = () => {
    list.querySelectorAll('[role=option]').forEach((n, i) => n.setAttribute('aria-selected', String(i === active)))
    input.setAttribute('aria-activedescendant', active >= 0 ? `gs-${active}` : '')
  }
  const run = debounce(async () => {
    const q = input.value.trim()
    if (q.length < 2) { show(false); return }
    if (ctrl) ctrl.abort()
    ctrl = new AbortController()
    try {
      items = await searchAll(q, ctrl.signal)
      active = -1
      fill(list, ...(items.length ? items.map((it, i) => resultOption(it, `gs-${i}`)) : [h('div', { class: 'pal-empty muted' }, 'No matches')]),
        h('div', { class: 'gs-foot small muted' }, 'Press Enter to see every meeting that matches'))
      show(true)
    } catch (e) { if (e.name !== 'AbortError') show(false) }
  }, 200)
  input.addEventListener('input', run)
  input.addEventListener('keydown', (e) => {
    if (e.key === 'ArrowDown' && items.length) { e.preventDefault(); active = (active + 1) % items.length; mark() }
    else if (e.key === 'ArrowUp' && items.length) { e.preventDefault(); active = (active - 1 + items.length) % items.length; mark() }
    else if (e.key === 'Enter') {
      e.preventDefault()
      const q = input.value.trim()
      location.hash = active >= 0 ? items[active].href : `#/meetings${q ? `?q=${encodeURIComponent(q)}` : ''}`
      show(false); input.blur()
    } else if (e.key === 'Escape') { if (!list.hidden) show(false); else { input.value = ''; input.blur() } }
  })
  list.addEventListener('mousedown', (e) => { // mousedown, so the click lands before blur hides the list
    const opt = e.target.closest('[role=option]')
    if (opt) { e.preventDefault(); location.hash = opt.dataset.href; show(false); input.value = ''; input.blur() }
  })
  input.addEventListener('blur', () => setTimeout(() => show(false), 120))
  return h('div', { class: 'gsearch', role: 'search' }, icon('search'), input, list)
}

function moreSheet() {
  const link = (n) => h('a', { class: 'sheet-link', href: n.hash, onclick: () => dlg.close() }, icon(n.icon), n.label)
  const btn = (label, ic, fn) => h('button', { class: 'sheet-link', type: 'button', onclick: () => { dlg.close(); fn() } }, icon(ic), label)
  const dlg = modal('More', h('div', { class: 'sheet-list' },
    ...NAV.filter((n) => ['#/actions', '#/people', '#/settings'].includes(n.hash)).map(link),
    btn('New meeting room', 'video', newMeetingRoom),
    btn('Upload audio', 'download', () => { location.hash = '#/new/upload' }),
    btn('Change theme', 'sun', () => { applyTheme(THEMES[(THEMES.indexOf(currentTheme()) + 1) % THEMES.length]) }),
    btn('Sign out', 'logout', signOut)), { kind: 'sheet' })
}

function buildShell() {
  clear(shell)
  navEls = {}
  const link = (n, cls = '') => { const a = h('a', { href: n.hash, class: cls }, icon(n.icon), h('span', null, n.label)); (navEls[n.hash] ||= []).push(a); return a }
  const pill = () => { const a = h('a', { class: 'rec-pill', href: '#/new/recorder', hidden: true, 'aria-label': 'Recording in progress. Open the recorder.' }, h('span', { class: 'dot pulse' }), h('span', { class: 'rec-time' }, '0:00')); recPills.push(a); return a }
  recPills = []
  const cmds = () => commands({ showHelp: showShortcutHelp })
  main = h('main', { id: 'app', tabindex: '-1' })

  shell.append(h('div', { class: 'app' },
    h('aside', { class: 'side', 'aria-label': 'Sidebar' },
      h('a', { class: 'brand', href: '#/' }, h('img', { src: 'favicon.svg', alt: '', width: 24, height: 24 }), 'Quill'),
      h('nav', { class: 'side-nav', 'aria-label': 'Main' }, NAV.map((n) => link(n))),
      h('div', { class: 'side-foot' }, pill(),
        themeButton('btn ghost side-btn'),
        h('button', { class: 'btn ghost side-btn', type: 'button', onclick: showShortcutHelp }, icon('keyboard'), h('span', null, 'Shortcuts')),
        h('button', { class: 'btn ghost side-btn', type: 'button', onclick: signOut }, icon('logout'), h('span', null, 'Sign out')))),
    h('div', { class: 'mainwrap' },
      h('header', { class: 'topbar' },
        h('a', { class: 'brand brand-phone', href: '#/' }, h('img', { src: 'favicon.svg', alt: '', width: 24, height: 24 }), 'Quill'),
        globalSearch(),
        h('button', { class: 'btn ghost icon-btn search-phone', type: 'button', 'aria-label': 'Search', onclick: () => openPalette(cmds()) }, icon('search')),
        pill(),
        recordButton),
      startError,
      main),
    h('nav', { class: 'bottomnav', 'aria-label': 'Main' },
      link(NAV[0]), link(NAV[1]),
      h('a', { class: 'bn-rec', href: '#/new/recorder', 'aria-label': 'Record' }, icon('mic'), h('span', null, 'Record')),
      link(NAV[2], 'bn-ask'),
      h('button', { class: 'bn-more', type: 'button', onclick: moreSheet }, icon('more'), h('span', null, 'More')))))
}

function updateRecPills() {
  const label = recorder.active ? recorder.soundLabel : ''
  const time = fmtClock(recorder.elapsedMs())
  const timer = document.querySelector('.rec-bar .timer')
  if (timer) timer.textContent = time
  for (const p of recPills) {
    p.hidden = !recorder.active
    const live = label === 'Recording'
    p.setAttribute('aria-label', `${label}. Open the recorder.`)
    p.querySelector('.dot').classList.toggle('pulse', live)
    const t = p.querySelector('.rec-time')
    t.textContent = live ? `${label} · ${time}` : label
  }
}
recorder.addEventListener('change', updateRecPills)
setInterval(() => { if (recorder.active) updateRecPills() }, 250)

// Keep warnings outside the current route. A user returning from a call may
// have missed a timed toast, so keep the stop reason until they dismiss it.
const toasts = document.getElementById('toasts')
// Compare actual UI files, not a package number. Never reload a tab that
// may hold audio or edits, even when the server has already been updated.
const updateNotice = h('div', { class: 'toast', hidden: true }, 'Quill was updated. Reload this page.')
toasts.append(updateNotice)
let initialUI, updated = false
function showUpdate() { updateNotice.hidden = !updated || recorder.active }
async function checkUI() {
  if (updated || document.hidden) return
  try {
    const response = await fetch(new URL('js/main.js', document.baseURI), { method: 'HEAD', cache: 'no-store', credentials: 'omit' })
    const ui = response.headers.get('X-Quill-UI')
    if (!response.ok || !ui) return
    initialUI ??= ui
    updated = initialUI !== ui
    showUpdate()
  } catch { /* check again when online */ }
}
recorder.addEventListener('change', showUpdate)
document.addEventListener('visibilitychange', checkUI)
window.addEventListener('online', checkUI)
setInterval(checkUI, 60000)
checkUI()
const soundWarning = h('div', { class: 'toast', hidden: true })
toasts.append(soundWarning)
recorder.addEventListener('change', () => {
  const text = recorder.phase === 'recording' && !recorder.paused ? recorder.warning : ''
  if (soundWarning.textContent !== text) soundWarning.textContent = text
  soundWarning.hidden = !text
})
const incidents = new Map()
function keepNotice({ detail }) {
  const dismiss = () => {
    message.remove()
    incidents.delete(detail.topic)
    recorder.emit('dismiss', detail)
  }
  if (detail.topic) {
    incidents.get(detail.topic)?.()
    incidents.set(detail.topic, dismiss)
  }
  const message = h('div', { class: 'toast' }, detail.message,
    h('div', { class: 'row' },
      detail.id ? h('a', { class: 'btn sm', href: `#/meeting/${encodeURIComponent(detail.id)}`, onclick: dismiss }, 'Open meeting') : null,
      h('button', { class: 'btn sm', type: 'button', onclick: dismiss }, 'Dismiss')))
  toasts.append(message)
}
recorder.addEventListener('autostop', keepNotice)
recorder.addEventListener('incident', keepNotice)

const saveWarning = h('div', { class: 'toast', hidden: true })
toasts.append(saveWarning)
recorder.addEventListener('change', () => {
  saveWarning.hidden = !['unsaved', 'stopping'].includes(recorder.phase)
  if (saveWarning.hidden) return
  if (recorder.phase === 'stopping') { saveWarning.textContent = recorder.label; return }
  const retry = async () => {
    const id = await recorder.stop()
    if (id) location.hash = `#/meeting/${encodeURIComponent(id)}`
  }
  const discard = async () => {
    if (await confirmDialog({ title: 'Discard unsaved audio?', body: 'This will clear the sound left in this tab. You can’t undo this.', confirm: 'Discard', danger: true }) && recorder.phase === 'unsaved') {
      recorder.reset()
      recorder.change()
    }
  }
  fill(saveWarning, recorder.notice, h('div', { class: 'row' },
    !recorder.serverDone && !recorder.addressError ? h('button', { class: 'btn sm', type: 'button', onclick: retry }, 'Try again') : null,
    recorder.queueBytes ? h('button', { class: 'btn sm', type: 'button', onclick: () => recorder.download() }, 'Download the unsaved audio') : null,
    h('button', { class: 'btn sm', type: 'button', onclick: discard }, 'Discard')))
})

let locked = false
function sessionEnded() {
  if (locked || location.hash.startsWith('#/s/')) return
  locked = true
  app.beforeLeave = null
  token++
  setPageKeys(null)
  document.querySelectorAll('dialog').forEach(d => d.close())
  toasts.hidden = true
  clear(shell)
  app.setTitle('Sign in')
  try { sessionStorage.setItem('quill.returnTo', location.hash || '#/') } catch { /* private mode */ }
  if (location.hash !== '#/signin') location.hash = '#/signin'
  else route()
}
onUnauthorized(sessionEnded)
sessions?.addEventListener('message', ({ data }) => {
  if (data === 'signed-out') sessionEnded()
  if (data?.recordingCheck && recorder.active) sessions.postMessage({ recording: data.recordingCheck })
})
// An existing WebSocket outlives its cookie. Detect expiry even without a page change.
setInterval(async () => {
  if (!recorder.active || location.hash.startsWith('#/s/')) return
  const run = recorder.run
  try {
    const auth = await api.get('/auth/me', { signal: AbortSignal.timeout(8000) })
    if (run === recorder.run && auth.authenticated === false) sessionEnded()
    else if (locked && auth.authenticated) app.signedIn()
  } catch { /* an outage is not a sign-out */ }
}, 10000)

async function route() {
  if (locked && location.hash !== '#/signin' && !location.hash.startsWith('#/s/')) {
    location.replace('#/signin')
    return
  }
  const mine = ++token
  // Hash navigation does not fire beforeunload. Keep the editor mounted until
  // the server acknowledges the last edit, even on Back or a keyboard shortcut.
  if (app.beforeLeave) {
    const leave = await app.beforeLeave()
    if (mine !== token) return
    if (!leave) { history.replaceState(null, '', activeHash); return }
    app.beforeLeave = null
  }
  activeHash = location.hash
  if (cleanup) { try { cleanup() } catch (e) { console.warn(e) } cleanup = null }
  setPageKeys(null)
  const r = parseHash()
  const loader = VIEWS[r.name] || VIEWS.meetings
  const bare = CHROMELESS.has(r.name)
  let view
  try { view = await loader() } catch (e) { console.error(e); clear(shell).append(h('p', { style: 'padding:24px' }, 'Quill could not load this page. Reload to try again.')); return }
  if (mine !== token) return
  if (bare) {
    clear(shell)
    main = h('main', { id: 'app', tabindex: '-1', class: 'bare' })
    shell.append(main)
    navEls = {}
    recPills = []
  } else if (!document.querySelector('.app')) buildShell()
  const key = { library: '#/meetings', meeting: '#/meetings', room: '#/', new: '' }[r.name] ?? `#/${r.name}`
  for (const [hash, els] of Object.entries(navEls)) for (const el of els) { if (hash === key) el.setAttribute('aria-current', 'page'); else el.removeAttribute('aria-current') }
  clear(main)
  clear(startError)
  recordButton.title = prompt()
  app.setTitle('')
  const holder = h('div', { class: bare ? 'bare-wrap' : 'wrap' })
  main.append(holder)
  const dispose = view.render(holder, r, app)
  cleanup = typeof dispose === 'function' ? dispose : null
  window.scrollTo(0, 0)
  main.focus({ preventScroll: true })
  updateRecPills()
}

installShortcuts({ openPalette: () => openPalette(commands({ showHelp: showShortcutHelp })), newRoom: newMeetingRoom, go: (hash) => { location.hash = hash } })
window.addEventListener('hashchange', route)
route()

if ('serviceWorker' in navigator && window.isSecureContext) {
  window.addEventListener('load', () => navigator.serviceWorker.register('sw.js').catch(() => { /* the app works without it */ }))
}
