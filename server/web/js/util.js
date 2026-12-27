// Small DOM and formatting helpers shared by every view.

export function h(tag, attrs, ...kids) {
  const el = document.createElement(tag)
  if (attrs) {
    for (const [k, v] of Object.entries(attrs)) {
      if (v === undefined || v === null || v === false) continue
      if (k === 'class') el.className = v
      else if (k === 'dataset') Object.assign(el.dataset, v)
      else if (k.startsWith('on') && typeof v === 'function') el.addEventListener(k.slice(2).toLowerCase(), v)
      else if (k in el && !k.includes('-') && k !== 'list') {
        try { el[k] = v } catch { el.setAttribute(k, v === true ? '' : v) }
      } else el.setAttribute(k, v === true ? '' : v)
    }
  }
  append(el, kids)
  return el
}

export function append(el, kids) {
  for (const k of kids.flat(Infinity)) {
    if (k === null || k === undefined || k === false) continue
    el.append(k instanceof Node ? k : document.createTextNode(String(k)))
  }
  return el
}

export function fill(el, ...kids) { clear(el); return append(el, kids) }

export function clear(el) {
  while (el.firstChild) el.removeChild(el.firstChild)
  return el
}

const P = (d) => `<svg viewBox="0 0 24 24">${d}</svg>`
const ICONS = {
  home: P('<path d="M3 11.5 12 4l9 7.5M5.5 10v10h13V10"/>'),
  list: P('<path d="M8 6h13M8 12h13M8 18h13M3.5 6h.01M3.5 12h.01M3.5 18h.01"/>'),
  plus: P('<path d="M12 5v14M5 12h14"/>'),
  gear: P('<circle cx="12" cy="12" r="3"/><path d="M19.4 15a1.7 1.7 0 0 0 .3 1.8l.1.1a2 2 0 1 1-2.8 2.8l-.1-.1a1.7 1.7 0 0 0-1.8-.3 1.7 1.7 0 0 0-1 1.5V21a2 2 0 1 1-4 0v-.1a1.7 1.7 0 0 0-1.1-1.5 1.7 1.7 0 0 0-1.8.3l-.1.1a2 2 0 1 1-2.8-2.8l.1-.1a1.7 1.7 0 0 0 .3-1.8 1.7 1.7 0 0 0-1.5-1H3a2 2 0 1 1 0-4h.1a1.7 1.7 0 0 0 1.5-1.1 1.7 1.7 0 0 0-.3-1.8l-.1-.1a2 2 0 1 1 2.8-2.8l.1.1a1.7 1.7 0 0 0 1.8.3H9a1.7 1.7 0 0 0 1-1.5V3a2 2 0 1 1 4 0v.1a1.7 1.7 0 0 0 1 1.5 1.7 1.7 0 0 0 1.8-.3l.1-.1a2 2 0 1 1 2.8 2.8l-.1.1a1.7 1.7 0 0 0-.3 1.8V9a1.7 1.7 0 0 0 1.5 1H21a2 2 0 1 1 0 4h-.1a1.7 1.7 0 0 0-1.5 1z"/>'),
  search: P('<circle cx="11" cy="11" r="7"/><path d="m21 21-4.3-4.3"/>'),
  sun: P('<circle cx="12" cy="12" r="4"/><path d="M12 2v2M12 20v2M4.9 4.9l1.4 1.4M17.7 17.7l1.4 1.4M2 12h2M20 12h2M4.9 19.1l1.4-1.4M17.7 6.3l1.4-1.4"/>'),
  moon: P('<path d="M21 12.8A9 9 0 1 1 11.2 3a7 7 0 0 0 9.8 9.8z"/>'),
  auto: P('<circle cx="12" cy="12" r="9"/><path d="M12 3a9 9 0 0 1 0 18z" fill="currentColor"/>'),
  logout: P('<path d="M9 21H5a2 2 0 0 1-2-2V5a2 2 0 0 1 2-2h4M16 17l5-5-5-5M21 12H9"/>'),
  info: P('<circle cx="12" cy="12" r="9"/><path d="M12 11v5M12 8h.01"/>'),
  warn: P('<path d="M10.3 3.9 1.8 18a2 2 0 0 0 1.7 3h17a2 2 0 0 0 1.7-3L13.7 3.9a2 2 0 0 0-3.4 0zM12 9v4M12 17h.01"/>'),
  mic: P('<rect x="9" y="2" width="6" height="12" rx="3"/><path d="M5 11a7 7 0 0 0 14 0M12 18v4"/>'),
  stop: P('<rect x="6" y="6" width="12" height="12" rx="2" fill="currentColor"/>'),
  copy: P('<rect x="9" y="9" width="12" height="12" rx="2"/><path d="M5 15V5a2 2 0 0 1 2-2h10"/>'),
  chevron: P('<path d="m6 9 6 6 6-6"/>'),
  video: P('<rect x="2.5" y="6" width="13" height="12" rx="2"/><path d="m15.5 10.5 6-3.5v10l-6-3.5"/>'),
  ask: P('<path d="M21 12a8 8 0 0 1-11.6 7.1L4 20.5l1.4-4.6A8 8 0 1 1 21 12z"/><path d="M9.5 10a2.5 2.5 0 1 1 3.5 2.3c-.6.3-1 .8-1 1.5M12 16.5h.01"/>'),
  check: P('<rect x="3.5" y="3.5" width="17" height="17" rx="3"/><path d="m8 12 3 3 5-6"/>'),
  users: P('<circle cx="9" cy="8" r="3.5"/><path d="M2.5 20a6.5 6.5 0 0 1 13 0M16 4.6a3.5 3.5 0 0 1 0 6.8M18 14a6.5 6.5 0 0 1 3.5 6"/>'),
  flag: P('<path d="M5 21V4M5 4h11l-2 4 2 4H5"/>'),
  play: P('<path d="M7 4.5v15l13-7.5z" fill="currentColor"/>'),
  pause: P('<path d="M8 5v14M16 5v14" stroke-width="3"/>'),
  share: P('<circle cx="18" cy="5" r="2.5"/><circle cx="6" cy="12" r="2.5"/><circle cx="18" cy="19" r="2.5"/><path d="m8.2 10.8 7.6-4.4M8.2 13.2l7.6 4.4"/>'),
  mail: P('<rect x="3" y="5" width="18" height="14" rx="2"/><path d="m3.5 7 8.5 6 8.5-6"/>'),
  send: P('<path d="M21 3 10 14M21 3l-7 18-4-7-7-4z"/>'),
  download: P('<path d="M12 3v12M7 10l5 5 5-5M4 20h16"/>'),
  more: P('<path d="M5 12h.01M12 12h.01M19 12h.01" stroke-width="3"/>'),
  x: P('<path d="M6 6l12 12M18 6 6 18"/>'),
  link: P('<path d="M10 14a4 4 0 0 0 5.7 0l3-3a4 4 0 0 0-5.7-5.7l-1 1M14 10a4 4 0 0 0-5.7 0l-3 3a4 4 0 0 0 5.7 5.7l1-1"/>'),
  trash: P('<path d="M4 7h16M10 11v6M14 11v6M6 7l1 13h10l1-13M9 7V4h6v3"/>'),
  edit: P('<path d="M4 20h4L19.5 8.5a2.1 2.1 0 0 0-3-3L5 17z"/>'),
  calendar: P('<rect x="3.5" y="5" width="17" height="15" rx="2"/><path d="M3.5 10h17M8 3v4M16 3v4"/>'),
  keyboard: P('<rect x="2.5" y="6" width="19" height="12" rx="2"/><path d="M6 10h.01M10 10h.01M14 10h.01M18 10h.01M7 14h10"/>'),
  back: P('<path d="M11 6v12L3 12zM21 6v12l-8-6z"/>'),
  fwd: P('<path d="M13 6v12l8-6zM3 6v12l8-6z"/>'),
  sparkle: P('<path d="M12 3l1.8 5.2L19 10l-5.2 1.8L12 17l-1.8-5.2L5 10l5.2-1.8zM19 16l.8 2.2L22 19l-2.2.8L19 22l-.8-2.2L16 19l2.2-.8z"/>'),
}
export function icon(name) {
  const s = document.createElement('span')
  s.className = 'ic'
  s.setAttribute('aria-hidden', 'true')
  s.innerHTML = ICONS[name] || '' // static strings above, never user data
  return s
}

export function debounce(fn, ms) {
  let t = null
  let lastArgs = []
  const d = (...args) => { lastArgs = args; clearTimeout(t); t = setTimeout(() => { t = null; fn(...lastArgs) }, ms) }
  d.flush = () => { if (t) { clearTimeout(t); t = null; fn(...lastArgs) } }
  d.cancel = () => { clearTimeout(t); t = null }
  d.pending = () => t !== null
  return d
}

export function toMs(v) {
  if (v === null || v === undefined || v === '') return null
  if (typeof v === 'number') return v < 1e11 ? v * 1000 : v
  const t = Date.parse(v)
  return Number.isNaN(t) ? null : t
}

export function fmtDate(v) {
  const ms = toMs(v)
  if (ms === null) return ''
  const d = new Date(ms)
  const now = new Date()
  const time = d.toLocaleTimeString([], { hour: 'numeric', minute: '2-digit' })
  const y = new Date(now); y.setDate(y.getDate() - 1)
  if (d.toDateString() === now.toDateString()) return `Today, ${time}`
  if (d.toDateString() === y.toDateString()) return `Yesterday, ${time}`
  const opts = d.getFullYear() === now.getFullYear() ? { month: 'short', day: 'numeric' } : { year: 'numeric', month: 'short', day: 'numeric' }
  return `${d.toLocaleDateString([], opts)}, ${time}`
}

export function fmtDuration(ms) {
  if (!ms || ms < 0) return ''
  const s = Math.round(ms / 1000)
  if (s < 60) return `${s} s`
  const m = Math.round(s / 60)
  if (m < 60) return `${m} min`
  return `${Math.floor(m / 60)} h ${String(m % 60).padStart(2, '0')} min`
}

export function parseClock(text) {
  const p = String(text).split(':').map(Number)
  return p.reduce((a, n) => a * 60 + n, 0) * 1000
}

export function fmtDay(v) {
  const ms = toMs(v)
  if (ms === null) return ''
  const d = new Date(ms)
  const now = new Date()
  const t = new Date(now); t.setDate(t.getDate() + 1)
  if (d.toDateString() === now.toDateString()) return 'Today'
  if (d.toDateString() === t.toDateString()) return 'Tomorrow'
  return d.toLocaleDateString([], { weekday: 'long', month: 'short', day: 'numeric' })
}

export function fmtTime(v) {
  const ms = toMs(v)
  return ms === null ? '' : new Date(ms).toLocaleTimeString([], { hour: 'numeric', minute: '2-digit' })
}

export function switchEl(label, checked, onChange) {
  const input = h('input', { type: 'checkbox', checked, onchange: () => onChange(input.checked, input) })
  return h('label', { class: 'switch' }, input, h('span', { class: 'small' }, label))
}

export function fmtClock(ms) {
  const s = Math.max(0, Math.floor((ms || 0) / 1000))
  const hh = Math.floor(s / 3600)
  const mm = Math.floor((s % 3600) / 60)
  const ss = s % 60
  return hh ? `${hh}:${String(mm).padStart(2, '0')}:${String(ss).padStart(2, '0')}` : `${mm}:${String(ss).padStart(2, '0')}`
}

export function fmtBytes(n) {
  if (!Number.isFinite(n)) return ''
  const u = ['B', 'KB', 'MB', 'GB']
  let i = 0
  while (n >= 1024 && i < u.length - 1) { n /= 1024; i++ }
  return `${n.toFixed(i ? 1 : 0)} ${u[i]}`
}

export function slug(s) {
  return (s || 'meeting').toLowerCase().replace(/[^a-z0-9]+/g, '-').replace(/^-+|-+$/g, '').slice(0, 60) || 'meeting'
}

export function toast(msg, kind = 'info', ms = 5000) {
  const host = document.getElementById('toasts')
  if (!host) return
  const el = h('div', { class: `toast ${kind}` }, msg)
  host.append(el)
  setTimeout(() => el.remove(), kind === 'error' ? Math.max(ms, 7000) : ms)
  return el
}

export async function copyText(text, what = 'Copied') {
  try {
    await navigator.clipboard.writeText(text)
  } catch {
    const ta = h('textarea', { value: text, 'aria-hidden': 'true', style: 'position:fixed;opacity:0;top:0' })
    document.body.append(ta)
    ta.select()
    try { document.execCommand('copy') } catch { /* nothing else to try */ }
    ta.remove()
  }
  toast(`${what} to clipboard`, 'ok', 2200)
}

export function saveBlob(blob, filename) {
  const url = URL.createObjectURL(blob)
  const a = h('a', { href: url, download: filename })
  document.body.append(a)
  a.click()
  a.remove()
  setTimeout(() => URL.revokeObjectURL(url), 5000)
}

// Native modal <dialog>: focus is trapped, Escape closes, and focus returns to the opener.
export function modal(title, content, { wide = false, kind = '', actions = null, label = null } = {}) {
  const titleId = `dlg-${Math.random().toString(36).slice(2, 8)}`
  const close = h('button', { class: 'btn ghost icon-btn sm', type: 'button', 'aria-label': 'Close', onclick: () => dlg.close() }, icon('x'))
  const dlg = h('dialog', { class: `${wide ? 'wide' : ''} ${kind}`.trim(), 'aria-labelledby': titleId },
    h('div', { class: 'dlg' }, h('div', { class: 'dlg-head' }, h('h2', { id: titleId }, title), close), content, actions ? h('div', { class: 'dlg-actions' }, actions) : null))
  if (label) dlg.setAttribute('aria-label', label)
  dlg.addEventListener('close', () => { dlg.dispatchEvent(new CustomEvent('dismissed')); dlg.remove() })
  dlg.addEventListener('click', (e) => { if (e.target === dlg) dlg.close() })
  document.body.append(dlg)
  dlg.showModal()
  return dlg
}

export function confirmDialog({ title, body, confirm = 'Confirm', danger = false }) {
  return new Promise((resolve) => {
    let ok = false
    const yes = h('button', { class: `btn ${danger ? 'danger solid' : 'primary'}`, type: 'button', onclick: () => { ok = true; dlg.close() } }, confirm)
    const no = h('button', { class: 'btn', type: 'button', autofocus: true, onclick: () => dlg.close() }, 'Cancel')
    const dlg = modal(title, h('p', { class: 'muted' }, body), { actions: [no, yes] })
    dlg.addEventListener('dismissed', () => resolve(ok))
  })
}

// A disclosure menu built on <details>: keyboard accessible, closes on Escape or outside click.
export function menu(label, items, { align = 'right', cls = 'btn' } = {}) {
  const summary = h('summary', { class: cls, 'aria-haspopup': 'true' }, label, icon('chevron'))
  const list = h('div', { class: 'menu-list', role: 'group' })
  const root = h('details', { class: 'menu' }, summary, list)
  if (align === 'left') list.style.right = 'auto'
  for (const it of items) {
    if (it === '-') { list.append(h('hr')); continue }
    list.append(h('button', { type: 'button', class: it.danger ? 'danger' : '', onclick: () => { root.open = false; it.onclick() } }, it.label))
  }
  const away = (e) => { if (!root.isConnected) document.removeEventListener('click', away); else if (!root.contains(e.target)) root.open = false }
  document.addEventListener('click', away)
  root.addEventListener('keydown', (e) => { if (e.key === 'Escape' && root.open) { root.open = false; summary.focus() } })
  return root
}

export function notice(kind, ...kids) {
  return h('div', { class: `notice ${kind === 'info' ? '' : kind}`, role: kind === 'error' ? 'alert' : null },
    icon(kind === 'info' || kind === 'ok' ? 'info' : 'warn'), h('div', { class: 'grow' }, kids))
}

export function field(label, control, hint) {
  const id = control.id || `f${Math.random().toString(36).slice(2, 8)}`
  control.id = id
  return h('div', { class: 'field' }, h('label', { for: id }, label), control, hint ? h('div', { class: 'hint' }, hint) : null)
}

export function busy(btn, on, text) {
  if (on) { btn._kids = [...btn.childNodes]; btn.disabled = true; btn.replaceChildren(h('span', { class: 'spinner' }), ' ', text || btn.textContent) }
  else { btn.disabled = false; if (btn._kids) btn.replaceChildren(...btn._kids) }
}

export function getPref(key, fallback = '') {
  try { return localStorage.getItem(`quill.${key}`) ?? fallback } catch { return fallback }
}
export function setPref(key, value) {
  try { localStorage.setItem(`quill.${key}`, value) } catch { /* storage blocked */ }
}

// Accessible tab bar (roving tabindex, arrow keys). Panels are managed by the caller.
export function tabList({ label, tabs, selected, onSelect, cls = '' }) {
  const el = h('div', { class: `tabs ${cls}`, role: 'tablist', 'aria-label': label })
  const buttons = new Map()
  function mark(id) {
    for (const [k, b] of buttons) { b.setAttribute('aria-selected', String(k === id)); b.tabIndex = k === id ? 0 : -1 }
  }
  for (const t of tabs) {
    const b = h('button', { class: 'tab', type: 'button', role: 'tab', id: `tab-${label.replace(/\W+/g, '')}-${t.id}`, dataset: { tab: t.id }, onclick: () => { mark(t.id); onSelect(t.id) } }, t.label)
    buttons.set(t.id, b)
    el.append(b)
  }
  el.addEventListener('keydown', (e) => {
    const vis = [...buttons.entries()].filter(([, b]) => b.offsetParent !== null)
    const i = vis.findIndex(([, b]) => b === document.activeElement)
    if (i < 0) return
    let n = null
    if (e.key === 'ArrowRight') n = (i + 1) % vis.length
    else if (e.key === 'ArrowLeft') n = (i - 1 + vis.length) % vis.length
    else if (e.key === 'Home') n = 0
    else if (e.key === 'End') n = vis.length - 1
    if (n === null) return
    e.preventDefault()
    const [id, b] = vis[n]
    b.focus(); mark(id); onSelect(id)
  })
  mark(selected)
  return {
    el, mark,
    setCount(id, n) {
      const b = buttons.get(id)
      if (!b) return
      b.querySelector('.count')?.remove()
      if (n) b.append(h('span', { class: 'count' }, String(n)))
    },
  }
}

export const THEMES = ['system', 'light', 'dark']
export function currentTheme() { const t = getPref('theme', 'system'); return THEMES.includes(t) ? t : 'system' }
export function applyTheme(t) {
  if (t === 'system') document.documentElement.removeAttribute('data-theme')
  else document.documentElement.setAttribute('data-theme', t)
  setPref('theme', t)
}

// A stable colour slot (0 to 7) per speaker name, the same in every view.
export function speakerColor(name) {
  let n = 0
  for (const ch of String(name || '')) n = (n * 31 + ch.codePointAt(0)) >>> 0
  return `var(--sp${n % 8})`
}

export function initials(name) {
  const parts = String(name || '?').trim().split(/\s+/)
  return ((parts[0]?.[0] || '?') + (parts.length > 1 ? parts[parts.length - 1][0] : '')).toUpperCase()
}
