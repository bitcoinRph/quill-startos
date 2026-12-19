// Loads a meeting's transcript page by page with since_seq, so a long meeting shows its first lines at once.
import { api, listOf } from './api.js'
import { normalizeSegment } from './components/transcriptList.js'

const PAGE = 1000

export async function loadSegments(meetingId, onPage = () => {}) {
  const enc = encodeURIComponent(meetingId)
  const all = []
  let since = 0
  for (;;) {
    let doc
    try { doc = await api.get(`/meetings/${enc}/transcript`, { query: { format: 'json', since_seq: since, limit: PAGE } }) } catch (e) { if (e.status === 404 || e.status === 409) break; throw e }
    const page = listOf(doc, 'segments').map(normalizeSegment)
    all.push(...page)
    onPage(all)
    const next = doc && typeof doc.next_seq === 'number' ? doc.next_seq : Math.max(since, ...page.map((s) => s.seq))
    if (page.length < PAGE || next <= since) break
    since = next
  }
  return all
}
