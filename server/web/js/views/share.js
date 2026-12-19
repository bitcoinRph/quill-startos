// Public share page (#/s/<token>): notes and, if the owner chose, the transcript. No sign-in, no app chrome,
// and it only calls GET /public/shares/<token>.
import { publicGet } from '../api.js'
import { h, icon, fmtDate, fmtDuration, THEMES, currentTheme, applyTheme, debounce, fill } from '../util.js'
import { mdElement } from '../md.js'
import { skeleton } from '../components/states.js'
import { createTranscriptList } from '../components/transcriptList.js'

export function render(root, route, app) {
  const token = route.parts[1]
  let alive = true
  app.setTitle('Shared meeting')
  const body = h('div', { class: 'share-body' }, skeleton(5))
  const theme = h('button', { class: 'btn ghost sm', type: 'button', onclick: () => { applyTheme(THEMES[(THEMES.indexOf(currentTheme()) + 1) % THEMES.length]); paintTheme() } })
  const paintTheme = () => fill(theme, icon(currentTheme() === 'dark' ? 'moon' : currentTheme() === 'light' ? 'sun' : 'auto'), `Theme: ${currentTheme()}`)
  paintTheme()
  root.append(h('div', { class: 'share' },
    h('header', { class: 'share-top' }, h('span', { class: 'brand' }, h('img', { src: 'favicon.svg', alt: '', width: 22, height: 22 }), 'Quill'), theme),
    body,
    h('footer', { class: 'share-foot small muted' }, 'Shared from Quill, a private meeting notetaker. This page shows only what the owner chose to share.')))

  publicGet(`/public/shares/${encodeURIComponent(token)}`).then((s) => {
    if (!alive) return
    app.setTitle(s.title || 'Shared meeting')
    let list = null
    const segs = Array.isArray(s.transcript) ? s.transcript : (s.transcript && s.transcript.segments) || null
    const jump = (ms) => { if (list) { list.el.scrollIntoView({ block: 'nearest' }); list.scrollToMs(ms) } }
    const meta = [fmtDate(s.started_at), fmtDuration(s.duration_ms), (s.speakers || []).length ? (s.speakers || []).join(', ') : ''].filter(Boolean)
    const parts = [h('h1', { class: 'share-title' }, s.title || 'Untitled meeting'), h('p', { class: 'muted' }, meta.join(' · '))]
    parts.push(s.notes_md && s.notes_md.trim()
      ? h('article', { class: 'share-notes' }, mdElement(s.notes_md, { citations: !!segs, onCite: jump }))
      : h('p', { class: 'muted' }, 'This meeting has no notes yet.'))
    if (segs) {
      list = createTranscriptList({ nameOf: (x) => x.speaker || 'Speaker', emptyText: 'The transcript is empty.' })
      list.setItems(segs.map((x, i) => ({ ...x, seq: i })))
      const q = h('input', { class: 'input', type: 'search', 'aria-label': 'Search the transcript', placeholder: 'Search the transcript' })
      q.addEventListener('input', debounce(() => list.setFilter({ q: q.value }), 200))
      parts.push(h('section', { class: 'share-tr', 'aria-label': 'Transcript' }, h('h2', null, 'Transcript'), h('div', { class: 'ttools' }, q), h('div', { class: 'share-tr-list' }, list.el)))
    }
    fill(body, ...parts)
  }).catch((e) => {
    if (!alive) return
    fill(body, h('div', { class: 'empty' }, h('h1', null, e.status === 404 ? 'This link is not available' : 'This page could not load'),
      h('p', null, e.status === 404 ? 'The owner may have revoked it, or it has expired. Ask them for a new link.' : e.message)))
  })
  return () => { alive = false }
}
