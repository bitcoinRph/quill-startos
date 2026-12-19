// A windowed transcript list: only the rows near the viewport are in the DOM, so 5,000 segments stay
// smooth. Live updates touch one row; partial lines live in a small tail outside the window.
import { h, fmtClock, speakerColor } from '../util.js'

// Segments arrive with track_id (API, SSE, WebSocket) or track (transcript.json); keep one name.
export function normalizeSegment(s) {
  if (s.track_id === undefined && s.track !== undefined) s.track_id = s.track
  return s
}

const EST = 62 // estimated row height until a row has been measured
const OVERSCAN = 500

export function createTranscriptList({ onSeek = null, nameOf = (s) => s.speaker || 'Speaker', emptyText = 'No transcript yet.' } = {}) {
  const spacer = h('div', { class: 'vl-spacer' })
  const layer = h('div', { class: 'vl-layer' })
  const tail = h('div', { class: 'vl-tail', 'aria-live': 'off' })
  const emptyEl = h('div', { class: 'tr-empty', hidden: true })
  spacer.append(layer)
  const el = h('div', { class: 'tr', role: 'region', 'aria-label': 'Transcript', tabindex: '0' }, spacer, tail, emptyEl)

  let items = []
  let view = []
  let offsets = [0]
  const heights = new Map() // seq -> measured height
  const rendered = new Map() // seq -> element
  const bySeq = new Map()
  let filter = { q: '', speaker: '' }
  let activeSeq = -1
  let seekOn = !!onSeek
  let empty = emptyText
  let moments = new Map() // seq -> [highlight]
  let momentList = []
  let stick = false
  let raf = 0
  let width = 0
  const partials = new Map()

  const heightOf = (s) => heights.get(s.seq) ?? EST

  function recompute() {
    const q = filter.q.trim().toLowerCase()
    view = (q || filter.speaker) ? items.filter((s) => (!filter.speaker || nameOf(s) === filter.speaker) && (!q || (s.text || '').toLowerCase().includes(q))) : items
    offsets = new Array(view.length + 1)
    offsets[0] = 0
    for (let i = 0; i < view.length; i++) offsets[i + 1] = offsets[i] + heightOf(view[i])
    spacer.style.height = `${offsets[view.length]}px`
    emptyEl.hidden = view.length > 0 || partials.size > 0
    emptyEl.textContent = items.length ? 'No lines match your search.' : empty
  }

  function indexAt(y) { // first row whose bottom edge is below y
    let lo = 0
    let hi = view.length
    while (lo < hi) { const mid = (lo + hi) >> 1; if (offsets[mid + 1] <= y) lo = mid + 1; else hi = mid }
    return lo
  }

  function textNode(text) {
    const q = filter.q.trim()
    const span = h('span', { class: 'txt' })
    if (!q) { span.textContent = text; return span }
    const lower = text.toLowerCase()
    const needle = q.toLowerCase()
    let from = 0
    for (let at = lower.indexOf(needle); at >= 0; at = lower.indexOf(needle, from)) {
      if (at > from) span.append(text.slice(from, at))
      span.append(h('mark', null, text.slice(at, at + needle.length)))
      from = at + needle.length
    }
    span.append(text.slice(from))
    return span
  }

  const sigOf = (seg, first) => `${first}|${seg.text}|${nameOf(seg)}|${filter.q}|${seekOn}|${(moments.get(seg.seq) || []).map((m) => m.id).join()}`

  function buildRow(seg, first) {
    const t = fmtClock(seg.start_ms)
    const ts = seekOn
      ? h('button', { class: 'ts', type: 'button', 'aria-label': `Play from ${t}`, onclick: () => onSeek(seg) }, t)
      : h('span', { class: 'ts' }, t)
    const body = h('div', { class: 'body' })
    if (first) body.append(h('span', { class: 'spk', style: `--c:${speakerColor(nameOf(seg))}` }, nameOf(seg)))
    body.append(textNode(seg.text || ''))
    for (const m of moments.get(seg.seq) || []) body.append(h('div', { class: 'moment' }, h('span', { class: 'moment-tag' }, 'Moment'), m.text ? ` ${m.text}` : ''))
    const row = h('div', { class: `seg${first ? ' first' : ''}${seg.seq === activeSeq ? ' active' : ''}${moments.has(seg.seq) ? ' has-moment' : ''}`, dataset: { seq: seg.seq } }, ts, body)
    row._sig = sigOf(seg, first)
    return row
  }

  function render() {
    raf = 0
    const top = el.scrollTop
    const bottom = top + el.clientHeight
    const a = Math.max(0, indexAt(top - OVERSCAN))
    const b = Math.min(view.length, indexAt(bottom + OVERSCAN) + 1)
    const keep = new Set()
    for (let i = a; i < b; i++) {
      const seg = view[i]
      const first = i === 0 || nameOf(view[i - 1]) !== nameOf(seg)
      keep.add(seg.seq)
      let row = rendered.get(seg.seq)
      const sig = sigOf(seg, first)
      if (row && row._sig !== sig) { row.remove(); row = null }
      if (!row) { row = buildRow(seg, first); rendered.set(seg.seq, row); layer.append(row) }
      row.style.transform = `translateY(${offsets[i]}px)`
    }
    for (const [seq, row] of rendered) if (!keep.has(seq)) { row.remove(); rendered.delete(seq) }
    // measure what is on screen; a changed height shifts everything below it
    let changed = false
    for (const [seq, row] of rendered) {
      const hgt = row.offsetHeight
      if (hgt && Math.abs((heights.get(seq) ?? EST) - hgt) > 1) { heights.set(seq, hgt); changed = true }
    }
    if (changed) { recompute(); schedule() }
    else if (stick) { el.scrollTop = el.scrollHeight; stick = false }
  }

  function schedule() { if (!raf) raf = requestAnimationFrame(render) }

  const nearBottom = () => el.scrollHeight - el.scrollTop - el.clientHeight < 90

  el.addEventListener('scroll', schedule, { passive: true })
  if (typeof ResizeObserver !== 'undefined') {
    new ResizeObserver(() => {
      if (Math.abs(el.clientWidth - width) > 12) { width = el.clientWidth; heights.clear(); recompute() }
      schedule()
    }).observe(el)
  }

  function sortInto(seg) {
    let lo = 0
    let hi = items.length
    while (lo < hi) { const mid = (lo + hi) >> 1; if (items[mid].start_ms < seg.start_ms || (items[mid].start_ms === seg.start_ms && items[mid].seq <= seg.seq)) lo = mid + 1; else hi = mid }
    items.splice(lo, 0, seg)
  }

  function placeMoments() {
    moments = new Map()
    for (const m of momentList) {
      let target = null
      for (const s of items) { if (s.start_ms <= m.at_ms) target = s; else break }
      if (target) moments.set(target.seq, [...(moments.get(target.seq) || []), m])
    }
  }

  function dropRendered() { for (const row of rendered.values()) row.remove(); rendered.clear() }

  const api = {
    el,
    setItems(list) {
      items = [...list].sort((a, b) => (a.start_ms - b.start_ms) || (a.seq - b.seq))
      bySeq.clear()
      for (const s of items) bySeq.set(s.seq, s)
      placeMoments(); dropRendered(); recompute(); schedule()
    },
    upsert(seg) {
      const was = nearBottom()
      const old = bySeq.get(seg.seq)
      if (old) Object.assign(old, seg)
      else { bySeq.set(seg.seq, seg); sortInto(seg) }
      api.setPartial(seg.track_id, null)
      if (!old) { placeMoments(); }
      recompute()
      stick = was && !filter.q && !filter.speaker
      schedule()
    },
    setPartial(trackId, p) {
      const was = nearBottom()
      let node = partials.get(trackId)
      if (!p || !p.text) { if (node) { node.remove(); partials.delete(trackId) } }
      else {
        if (!node) { node = h('div', { class: 'seg partial', 'aria-hidden': 'true' }, h('span', { class: 'ts' }, ''), h('div', { class: 'body' }, h('span', { class: 'spk' }), h('span', { class: 'txt' }))); partials.set(trackId, node); tail.append(node) }
        node.querySelector('.ts').textContent = fmtClock(p.start_ms)
        const spk = node.querySelector('.spk')
        spk.textContent = nameOf(p)
        spk.style.setProperty('--c', speakerColor(nameOf(p)))
        node.querySelector('.txt').textContent = p.text
      }
      emptyEl.hidden = view.length > 0 || partials.size > 0
      if (was && !filter.q && !filter.speaker) el.scrollTop = el.scrollHeight
    },
    setFilter(f) { filter = { q: f.q ?? filter.q, speaker: f.speaker ?? filter.speaker }; dropRendered(); recompute(); el.scrollTop = 0; schedule() },
    setHighlights(list) { momentList = [...list]; placeMoments(); dropRendered(); recompute(); schedule() },
    setEmptyText(t) { empty = t; recompute() },
    setSeekEnabled(on) { const v = !!onSeek && on; if (v !== seekOn) { seekOn = v; dropRendered(); schedule() } },
    setActive(seq, follow = false) {
      if (seq === activeSeq) return
      const prev = rendered.get(activeSeq)
      if (prev) prev.classList.remove('active')
      activeSeq = seq
      const row = rendered.get(seq)
      if (row) row.classList.add('active')
      if (follow && seq >= 0) {
        const i = view.findIndex((s) => s.seq === seq)
        if (i >= 0 && (offsets[i] < el.scrollTop || offsets[i + 1] > el.scrollTop + el.clientHeight)) { el.scrollTop = Math.max(0, offsets[i] - el.clientHeight / 3); schedule() }
      }
    },
    // The row nearest to a time on the session clock; scrolls it into view and flashes it.
    scrollToMs(ms) {
      if (filter.q || filter.speaker) { filter = { q: '', speaker: '' }; dropRendered(); recompute() }
      let lo = 0
      let hi = view.length
      while (lo < hi) { const mid = (lo + hi) >> 1; if (view[mid].end_ms < ms) lo = mid + 1; else hi = mid }
      const i = Math.min(lo, view.length - 1)
      if (i < 0) return null
      el.scrollTop = Math.max(0, offsets[i] - 48)
      render()
      const row = rendered.get(view[i].seq)
      if (row) { row.classList.add('flash'); setTimeout(() => row.classList.remove('flash'), 2200) }
      return view[i]
    },
    scrollToSeq(seq) { const s = bySeq.get(seq); return s ? api.scrollToMs(s.start_ms) : null },
    scrollToEnd() { el.scrollTop = el.scrollHeight },
    segmentAt(ms) { // the item playing at a time (for the active highlight)
      let lo = 0
      let hi = items.length
      while (lo < hi) { const mid = (lo + hi) >> 1; if (items[mid].start_ms <= ms) lo = mid + 1; else hi = mid }
      const s = items[lo - 1]
      return s && ms < s.end_ms + 600 ? s : null
    },
    get items() { return items },
    get shown() { return view.length },
    get renderedCount() { return rendered.size },
  }
  recompute()
  return api
}
