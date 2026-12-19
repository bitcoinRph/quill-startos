// One transport over every audio track of a meeting. Each track is a lane with its own <audio> element;
// lanes play together from a shared position on the session clock. A track is stored as segment files,
// each starting at start_offset_ms (the server's X-Quill-Offset-Ms), so a lane switches file at the boundary.
import { audioUrl } from '../api.js'
import { h, icon, fmtClock, fill } from '../util.js'

const TICK_MS = 200
const DRIFT_S = 0.45

export function createPlayer({ meetingId, tracks, durationMs = 0, onTime = () => {} }) {
  const lanes = tracks.map((t) => {
    const list = Array.isArray(t.segments) && t.segments.length ? t.segments : [{}]
    const segs = list.map((s, i) => ({ i, off: s.start_offset_ms ?? t.started_offset_ms ?? 0 })).sort((a, b) => a.off - b.off)
    const el = new Audio()
    el.preload = 'metadata'
    return { id: t.id, label: t.label || t.speaker || t.id, segs, el, cur: -1, failed: false, muted: false }
  })
  let duration = durationMs
  let pos = 0
  let playing = false
  let last = 0
  let rate = 1
  let timer = null
  let dragging = false

  const playBtn = h('button', { class: 'btn primary icon-btn', type: 'button', 'aria-label': 'Play', onclick: () => api.toggle() }, icon('play'))
  const cur = h('span', { class: 'ptime mono', 'aria-hidden': 'true' }, '0:00')
  const total = h('span', { class: 'ptime mono muted', 'aria-hidden': 'true' }, fmtClock(duration))
  const range = h('input', { class: 'pscrub', type: 'range', min: 0, max: Math.max(1, duration), step: 500, value: 0, 'aria-label': 'Seek audio' })
  const speed = h('select', { class: 'select pspeed', 'aria-label': 'Playback speed' }, [0.75, 1, 1.25, 1.5, 2].map((r) => h('option', { value: r, selected: r === 1 }, `${r}×`)))
  const note = h('span', { class: 'small muted', role: 'status' })
  const laneBox = h('div', { class: 'plane-toggles' }, lanes.length > 1 ? lanes.map((l) => h('label', { class: 'chip lane' },
    h('input', { type: 'checkbox', checked: true, 'aria-label': `Hear ${l.label}`, onchange: (e) => { l.muted = !e.target.checked; l.el.muted = l.muted } }), l.label)) : [])
  const el = h('div', { class: 'player', role: 'group', 'aria-label': 'Audio player' },
    h('button', { class: 'btn ghost icon-btn sm', type: 'button', 'aria-label': 'Back 10 seconds', onclick: () => api.skip(-10) }, icon('back')),
    playBtn,
    h('button', { class: 'btn ghost icon-btn sm', type: 'button', 'aria-label': 'Forward 10 seconds', onclick: () => api.skip(10) }, icon('fwd')),
    cur, range, total, speed, laneBox, note, lanes.map((l) => l.el))

  range.addEventListener('input', () => { dragging = true; cur.textContent = fmtClock(Number(range.value)) })
  range.addEventListener('change', () => { dragging = false; api.seek(Number(range.value), playing) })
  speed.addEventListener('change', () => { rate = Number(speed.value); for (const l of lanes) l.el.playbackRate = rate })

  for (const l of lanes) {
    l.el.addEventListener('error', () => {
      if (!l.el.getAttribute('src')) return
      l.failed = true
      if (lanes.every((x) => x.failed)) { api.pause(); note.textContent = 'The audio is not available. It may have been removed by the retention setting.' }
    })
  }

  function loadSegment(l, idx, localS) {
    l.cur = idx
    l.el.src = audioUrl(meetingId, l.id, l.segs[idx].i)
    l.el.muted = l.muted
    l.el.playbackRate = rate
    l.el.addEventListener('loadedmetadata', () => { try { l.el.currentTime = localS } catch { /* not seekable yet */ } if (playing) l.el.play().catch(() => {}) }, { once: true })
    l.el.load()
  }

  function syncLanes(forceSeek) {
    for (const l of lanes) {
      if (l.failed) continue
      let idx = -1
      for (let i = 0; i < l.segs.length; i++) if (l.segs[i].off <= pos) idx = i
      if (idx < 0) { if (!l.el.paused) l.el.pause(); continue }
      const localS = (pos - l.segs[idx].off) / 1000
      if (l.cur !== idx) loadSegment(l, idx, localS)
      else if (l.el.readyState > 0 && (forceSeek || (playing && Math.abs(l.el.currentTime - localS) > DRIFT_S && !l.el.ended))) {
        if (!(l.el.ended && !forceSeek)) l.el.currentTime = localS
      }
      if (playing && l.el.paused && l.el.readyState > 0 && !(l.el.ended && !forceSeek)) l.el.play().catch(() => {})
    }
  }

  function tick() {
    const now = performance.now()
    if (playing) {
      const lead = lanes.find((l) => !l.failed && l.cur >= 0 && !l.el.paused && !l.el.ended && l.el.readyState >= 3)
      pos = lead ? lead.el.currentTime * 1000 + lead.segs[lead.cur].off : pos + (now - last) * rate
      if (duration && pos >= duration + 400) { api.pause(); pos = duration }
    }
    last = now
    if (playing) syncLanes(false)
    paint()
  }

  function paint() {
    if (!dragging) { range.value = String(Math.min(pos, Number(range.max))); cur.textContent = fmtClock(pos) }
    onTime(pos)
  }

  const api = {
    el,
    get playing() { return playing },
    get position() { return pos },
    get usable() { return lanes.some((l) => !l.failed) },
    setDuration(ms) { if (ms > duration) { duration = ms; range.max = String(ms); total.textContent = fmtClock(ms) } },
    seek(ms, play = true) {
      pos = Math.max(0, duration ? Math.min(ms, duration) : ms)
      last = performance.now()
      if (play && !playing) api.play(false)
      syncLanes(true)
      paint()
    },
    skip(sec) { api.seek(pos + sec * 1000, playing) },
    play(sync = true) {
      if (!api.usable) return
      playing = true
      last = performance.now()
      fill(playBtn, icon('pause'))
      playBtn.setAttribute('aria-label', 'Pause')
      clearInterval(timer)
      timer = setInterval(tick, TICK_MS)
      if (sync) syncLanes(true)
    },
    pause() {
      playing = false
      clearInterval(timer)
      for (const l of lanes) l.el.pause()
      fill(playBtn, icon('play'))
      playBtn.setAttribute('aria-label', 'Play')
    },
    toggle() { if (playing) api.pause(); else api.play() },
    destroy() { api.pause(); for (const l of lanes) { l.el.removeAttribute('src'); l.el.load() } },
  }
  return api
}
