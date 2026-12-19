// Search shared by the top bar field and the command palette: meeting titles plus transcript matches.
import { api, listOf } from '../api.js'
import { h, fmtDate, fmtClock } from '../util.js'

// Snippets mark matches with <mark> or **bold**; everything else is shown as text.
export function snippetNode(text) {
  const out = document.createDocumentFragment()
  let on = false
  for (const p of String(text || '').split(/(<mark>|<\/mark>|\*\*)/i)) {
    if (/^<mark>$/i.test(p) || (p === '**' && !on)) { on = true; continue }
    if (/^<\/mark>$/i.test(p) || p === '**') { on = false; continue }
    if (p) out.append(on ? h('mark', null, p) : document.createTextNode(p))
  }
  return out
}

export async function searchAll(q, signal) {
  const [m, s] = await Promise.all([
    api.get('/meetings', { query: { q, limit: 5 }, signal }).catch((e) => { if (e.name === 'AbortError') throw e; return null }),
    api.get('/search', { query: { q, limit: 6 }, signal }).catch((e) => { if (e.name === 'AbortError') throw e; return null }),
  ])
  const meetings = listOf(m, 'meetings').map((x) => ({ kind: 'meeting', title: x.title || 'Untitled meeting', sub: fmtDate(x.started_at || x.created_at), href: `#/meeting/${encodeURIComponent(x.id)}` }))
  const hits = listOf(s, 'hits').map((x) => ({ kind: 'hit', title: x.title || 'Meeting', sub: `${x.speaker ? `${x.speaker} ` : ''}${fmtClock(x.start_ms)}`, snippet: x.snippet, href: `#/meeting/${encodeURIComponent(x.meeting_id)}?t=${x.start_ms}` }))
  return [...meetings, ...hits]
}

export function resultOption(item, id) {
  return h('div', { class: 'opt', role: 'option', id, dataset: { href: item.href || '' } },
    h('div', { class: 'opt-main' }, h('span', { class: 'opt-title trunc' }, item.title), h('span', { class: 'opt-sub small muted' }, item.sub || '')),
    item.snippet ? h('div', { class: 'opt-snip small muted trunc' }, snippetNode(item.snippet)) : null)
}
