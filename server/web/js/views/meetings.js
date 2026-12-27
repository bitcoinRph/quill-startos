// Meetings: search titles, transcripts, published notes and personal notes.
import { api, listOf } from '../api.js'
import { h, icon, debounce, fmtDate, fmtDuration, fmtClock, notice, fill, clear } from '../util.js'
import { listSkeleton, empty } from '../components/states.js'
import { snippetNode } from '../components/search.js'
import { newMeetingRoom } from '../flows.js'

const saved = { q: '', status: '', source: '' } // survives navigation within the session
export const SOURCES = { bot: 'Jitsi bot', browser: 'Browser', upload: 'Upload', import: 'Import', api: 'API' }
const PAGE = 25

export function captureWarning(m) {
  if (!m.capture_status || m.capture_status === 'complete') return ''
  if (m.capture_gap) {
    return 'Incomplete recording. ' + (m.capture_gaps || [m.capture_gap]).map(gap => {
      const input = gap.track === 'mic' ? 'Microphone' : 'Shared'
      return `${input} sound was interrupted at ${fmtClock(gap.at_ms)}.`
    }).join(' ')
  }
  if (m.capture_end === 'expired') return `Incomplete recording. The recorder lost its connection. Sound may be missing after ${fmtClock(m.duration_ms)}.`
  if (m.capture_status === 'recovered') return 'Recovered recording. Check for missing sound around the interruption.'
  return 'Incomplete recording. Some sound may be missing.'
}

export function statusBadge(status) {
  const label = { scheduled: 'Scheduled', live: 'Live', processing: 'Processing', ready: 'Ready', failed: 'Failed' }[status] || status || 'Unknown'
  return h('span', { class: `badge ${status || ''}` }, status === 'live' ? h('span', { class: 'dot pulse' }) : null, label)
}

export function render(root, route, app) {
  app.setTitle('Meetings')
  if (route.query.q !== undefined) saved.q = route.query.q
  let alive = true
  let items = []
  let cursor = null
  let hasMore = false
  let loadingMore = false
  let timer = null

  const q = h('input', { class: 'input', id: 'q', type: 'search', value: saved.q, placeholder: 'Search titles, notes and transcripts', 'aria-label': 'Search meetings', autocomplete: 'off' })
  const status = h('select', { class: 'select', 'aria-label': 'Filter by status' }, h('option', { value: '' }, 'All statuses'),
    ...['live', 'processing', 'ready', 'failed', 'scheduled'].map((s) => h('option', { value: s, selected: saved.status === s }, s[0].toUpperCase() + s.slice(1))))
  const source = h('select', { class: 'select', 'aria-label': 'Filter by source' }, h('option', { value: '' }, 'All sources'),
    ...Object.entries(SOURCES).map(([k, v]) => h('option', { value: k, selected: saved.source === k }, v)))
  const hitsBox = h('div')
  const listBox = h('div', { 'aria-live': 'polite' })
  const moreBox = h('div', { class: 'row', style: 'justify-content:center;margin-top:12px' })

  root.append(
    h('div', { class: 'page-head' }, h('h1', null, 'Meetings'), h('button', { class: 'btn primary', type: 'button', onclick: newMeetingRoom }, icon('video'), 'New meeting room')),
    h('div', { class: 'toolbar', role: 'search' }, h('div', { class: 'searchbox' }, icon('search'), q), status, source), hitsBox, listBox, moreBox)
  listBox.append(listSkeleton(6))

  function row(m) {
    const dur = m.status === 'live' ? 'In progress' : fmtDuration(m.duration_ms)
    return h('li', { class: 'link' }, h('a', { class: 'mrow', href: `#/meeting/${encodeURIComponent(m.id)}` },
      h('span', { class: 'mtitle trunc' }, m.title || 'Untitled meeting'), statusBadge(m.status),
      captureWarning(m) ? h('span', { class: 'small' }, captureWarning(m)) : null,
      h('span', { class: 'mmeta small muted' }, [SOURCES[m.source] || m.source, fmtDate(m.started_at || m.created_at), dur].filter(Boolean).join(' · '))))
  }

  function paintList(error) {
    clear(listBox)
    const filtering = saved.q || saved.status || saved.source
    if (error) listBox.append(notice('error', error, ' ', h('button', { class: 'btn sm', type: 'button', onclick: () => load(true) }, 'Retry')))
    else if (!items.length) {
      listBox.append(filtering
        ? empty('No meetings match', 'Try a different search or clear the filters.')
        : empty('No meetings yet', 'Start a meeting room, record in person or upload audio.', { onclick: newMeetingRoom, label: 'New meeting room', icon: 'video' }))
    } else {
      if (saved.q) listBox.append(h('h2', { class: 'section-title' }, 'Meetings'))
      listBox.append(h('ul', { class: 'list' }, items.map(row)))
    }
    fill(moreBox, hasMore ? h('button', { class: 'btn', type: 'button', disabled: loadingMore, onclick: () => load(false) }, loadingMore ? 'Loading' : 'Load more') : '')
  }

  async function load(reset = true) {
    if (!reset) { loadingMore = true; paintList() }
    try {
      const res = await api.get('/meetings', { query: { q: saved.q, status: saved.status, source: saved.source, limit: PAGE, cursor: reset ? undefined : cursor } })
      if (!alive) return
      items = reset ? listOf(res, 'meetings') : items.concat(listOf(res, 'meetings'))
      cursor = res && res.cursor
      hasMore = !!(res && res.has_more)
      loadingMore = false
      paintList()
      schedulePoll()
    } catch (e) { if (alive && e.status !== 401) { loadingMore = false; paintList(e.message) } }
  }

  async function loadHits() {
    clear(hitsBox)
    if (!saved.q) return
    try {
      const hits = listOf(await api.get('/search', { query: { q: saved.q, limit: 8 } }), 'hits')
      if (!alive || !hits.length) return
      hitsBox.append(h('h2', { class: 'section-title' }, 'In transcripts'), h('ul', { class: 'list' }, hits.map((x) => h('li', { class: 'link' },
        h('a', { class: 'hit', href: `#/meeting/${encodeURIComponent(x.meeting_id)}?t=${x.start_ms}` },
          h('div', { class: 'row between' }, h('strong', null, x.title || 'Meeting'), h('span', { class: 'small muted' }, `${x.speaker ? `${x.speaker} ` : ''}${fmtClock(x.start_ms)}`)),
          h('div', { class: 'snip' }, snippetNode(x.snippet)))))))
    } catch { /* hits are a bonus; the list still works */ }
  }

  function schedulePoll() {
    clearTimeout(timer)
    if (items.some((m) => ['live', 'processing', 'scheduled'].includes(m.status)) && !hasMore) {
      timer = setTimeout(() => { if (alive && !document.hidden) load(true); else schedulePoll() }, 8000)
    }
  }

  const apply = debounce(() => { saved.q = q.value.trim(); loadHits(); load(true) }, 300)
  q.addEventListener('input', apply)
  q.addEventListener('keydown', (e) => { if (e.key === 'Escape' && q.value) { q.value = ''; apply() } })
  status.addEventListener('change', () => { saved.status = status.value; load(true) })
  source.addEventListener('change', () => { saved.source = source.value; load(true) })

  load(true)
  loadHits()
  return () => { alive = false; clearTimeout(timer); apply.cancel() }
}
