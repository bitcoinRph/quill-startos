import { api, listOf } from '../../api.js'
import { h, clear, notice } from '../../util.js'
import { loading } from './shared.js'
import { statusBadge } from '../meetings.js'

function modelProgress(hl) {
  const raw = hl.model_progress ?? hl.model_download_progress ?? (hl.model_download && (hl.model_download.progress ?? hl.model_download.percent))
  if (typeof raw === 'number') return raw > 1 ? raw / 100 : raw
  const d = hl.model_download
  if (d && d.total) return Math.min(1, (d.bytes || 0) / d.total)
  if (d && d.total_bytes) return (d.downloaded_bytes || 0) / d.total_bytes
  return null
}

export function render(panel) {
  let alive = true
  let timer = null
  const box = h('div')
  const botsBox = h('div')
  async function load() {
    try {
      const hl = await api.get('/health')
      if (!alive) return
      const p = modelProgress(hl)
      clear(box).append(h('dl', { class: 'kv' },
        h('dt', null, 'Server'), h('dd', null, h('span', { class: `badge ${hl.status === 'ok' ? 'ready' : 'processing'}` }, hl.status || 'unknown')),
        h('dt', null, 'Transcription engine'), h('dd', null, hl.engine || 'unknown'),
        h('dt', null, 'Model'), h('dd', null, hl.model || 'none'),
        h('dt', null, 'Model state'), h('dd', null,
          hl.model_ready ? h('span', { class: 'badge ready' }, 'ready')
            : h('div', null, h('span', { class: 'badge processing' }, 'downloading or loading'),
              p !== null ? h('div', { style: 'margin-top:6px;max-width:320px' }, h('progress', { value: p, max: 1, 'aria-label': 'Model download progress' }), h('span', { class: 'small muted' }, ` ${Math.round(p * 100)}%`)) : null,
              h('p', { class: 'small muted', style: 'margin:6px 0 0' }, 'The first start downloads the speech model (about 0.5 GB). Live and offline transcription start when it is ready.'))),
        h('dt', null, 'Transcription queue'), h('dd', null, `${hl.queue_depth ?? 0} waiting`),
        h('dt', null, 'Live meetings'), h('dd', null, String(hl.live_meetings ?? 0))))
    } catch (ex) { if (alive) clear(box).append(notice('error', ex.message)) }
    try {
      const bots = listOf(await api.get('/bot'), 'bots')
      if (!alive) return
      clear(botsBox).append(bots.length ? h('ul', { class: 'list' }, bots.map((b) => h('li', { style: 'padding:10px 14px' }, h('div', { class: 'row between' },
        h('a', { href: `#/meeting/${encodeURIComponent(b.meeting_id || b.id)}` }, b.title || b.url || b.meeting_id || b.id), statusBadge(b.state || b.status))))) : h('p', { class: 'muted' }, 'No bots are running.'))
    } catch { clear(botsBox) }
    if (alive) timer = setTimeout(load, 3000)
  }
  panel.append(h('div', { class: 'card' }, h('h2', null, 'Server status'), box), h('div', { class: 'card' }, h('h2', null, 'Active bots'), botsBox))
  box.append(loading())
  load()
  return () => { alive = false; clearTimeout(timer) }
}
