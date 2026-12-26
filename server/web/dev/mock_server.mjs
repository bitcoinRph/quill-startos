#!/usr/bin/env node
// Dev-only mock of the Quill server: the contract in docs/quill-0.2.md and docs/server-spec.md.
// Zero dependencies: node:http plus a tiny RFC 6455 WebSocket implementation.
//   node mock_server.mjs [--port 8099]      password: MOCK_PASSWORD (default "quill")
//   MOCK_NO_LLM=1  every LLM feature answers 409 no_llm (notes, ask, follow-up).
// Test hooks: GET /__mock/state, POST /__mock/drop, POST /__mock/reset,
//   POST /__mock/config {noLlm, missing: ["/calendar", ...]} (a missing prefix answers 404 like an old server).
import http from 'node:http'
import crypto from 'node:crypto'
import fs from 'node:fs'
import path from 'node:path'
import { fileURLToPath, pathToFileURL } from 'node:url'

const HERE = path.dirname(fileURLToPath(import.meta.url))
const WEB_ROOT = path.resolve(HERE, '..')
const GUID = '258EAFA5-E914-47DA-95CA-C5AB0DC85B11'
const JITSI = 'jitsi.example.com'

const LINES_ME = ['Thanks everyone for joining.', 'Let me share where we are on the roadmap.', 'The first milestone is the browser recorder.', 'I think we can ship it next week.', 'Can you take the action item on the docs?']
const LINES_THEM = ['Sounds good to me.', 'What about the Jitsi bot?', 'I will write the setup guide today.', 'We should test on a phone as well.', 'Agreed, let us add that to the list.']
const WORDS = ['budget', 'roadmap', 'recorder', 'latency', 'release', 'customer', 'pricing', 'onboarding', 'backlog', 'security', 'storage', 'migration']

const b62 = 'ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789'
const newId = (p) => `${p}_${Array.from(crypto.randomBytes(14), (b) => b62[b % 62]).join('')}`
const ulid = () => (Date.now().toString(36) + crypto.randomBytes(8).toString('hex')).toUpperCase().slice(0, 26)
const iso = (offsetMs = 0) => new Date(Date.now() + offsetMs).toISOString()

function wavBuffer(seconds = 30, rate = 16000) {
  const n = seconds * rate
  const buf = Buffer.alloc(44 + n * 2)
  buf.write('RIFF', 0); buf.writeUInt32LE(36 + n * 2, 4); buf.write('WAVEfmt ', 8)
  buf.writeUInt32LE(16, 16); buf.writeUInt16LE(1, 20); buf.writeUInt16LE(1, 22)
  buf.writeUInt32LE(rate, 24); buf.writeUInt32LE(rate * 2, 28); buf.writeUInt16LE(2, 32); buf.writeUInt16LE(16, 34)
  buf.write('data', 36); buf.writeUInt32LE(n * 2, 40)
  for (let i = 0; i < n; i++) {
    const t = i / rate
    const v = Math.sin(2 * Math.PI * (220 + 40 * Math.floor(t)) * t) * 0.15 * (0.6 + 0.4 * Math.sin(t * 3))
    buf.writeInt16LE(Math.round(v * 32767), 44 + i * 2)
  }
  return buf
}

const BUILTIN_RECIPES = [
  ['Catch me up', 'Summarize what I missed so far.', 'meeting'], ['Decisions', 'List the decisions made.', 'meeting'],
  ['Action items', 'List every action item with its owner.', 'any'], ['Open questions', 'What is still unanswered?', 'any'],
  ['Follow-up email', 'Draft a follow-up email.', 'meeting'], ['Coach me', 'Give me feedback on how I ran this meeting.', 'meeting'],
  ['What changed since last time', 'Compare with the previous meeting on this topic.', 'library'],
].map(([name, prompt, scope], i) => ({ id: `rcp_builtin${i}`, name, prompt, scope, builtin: true }))

function seed() {
  const meetings = new Map()
  const add = (m) => { meetings.set(m.id, { user_notes_md: '', ai_notes_md: '', ai_notes_source: null, attendees: [], tracks: [], segments: [], highlights: [], error: null, ...m }); return meetings.get(m.id) }
  const seg = (m, track, speaker, start, text) => m.segments.push({ seq: m.segments.length, track_id: track, speaker, start_ms: start, end_ms: start + 2600 + text.length * 20, text })

  const a = add({ id: 'MOCKREADY0000000000000001', title: 'Product roadmap review', status: 'ready', source: 'browser', started_at: iso(-3 * 3600e3), created_at: iso(-3 * 3600e3), duration_ms: 50_000,
    attendees: ['Priya', 'Sam'],
    user_notes_md: '- Ship recorder first\n- Ask Priya about docs\n', ai_notes_source: 'agent',
    ai_notes_md: '## Summary\nThe team reviewed the **Q4 roadmap** and agreed the browser recorder ships first [0:04].\n\n## Decisions\n- Recorder ships next week [0:12]\n- Jitsi bot follows in the next sprint [0:21]\n\n## Action items\n- [ ] **Priya**: write the setup guide (due 2026-12-24) [0:29]\n- [x] **Sam**: confirm the HTTPS address [0:33]\n- [ ] **Me**: share the notes\n\nSee [the spec](https://example.com/spec) for details. Reach us at [help](mailto:help@example.com).',
    tracks: [{ id: 'mic', kind: 'mic', speaker: 'Me', label: 'Me', started_offset_ms: 0, segments: [{ file: 'mic-0.opus', start_offset_ms: 0 }, { file: 'mic-1.opus', start_offset_ms: 25_000 }] },
      { id: 'system', kind: 'system', speaker: 'Them', label: 'Them', started_offset_ms: 400, segments: [{ file: 'system-0.opus', start_offset_ms: 400 }] }] })
  for (let i = 0; i < 14; i++) {
    const me = i % 2 === 0
    seg(a, me ? 'mic' : 'system', me ? 'Me' : 'Them', 1000 + i * 3500, (me ? LINES_ME : LINES_THEM)[i % 5] + (i === 6 ? ' This is a longer sentence to check how wrapping looks on a narrow phone screen with several words in a row.' : ''))
  }
  a.highlights.push({ id: newId('hlt'), at_ms: 12_000, text: 'Ship date agreed', author: 'Me', created_at: iso(-2 * 3600e3) })

  const b = add({ id: 'MOCKREADY0000000000000002', title: 'Weekly engineering sync', status: 'ready', source: 'bot', started_at: iso(-26 * 3600e3), created_at: iso(-26 * 3600e3), duration_ms: 3_420_000,
    attendees: ['Alice', 'Bob', 'Chen'], ai_notes_md: '### Highlights\n1. Latency is down 30% [0:07]\n2. The release is on Thursday [0:12]\n\n> Alice: "ship it"', ai_notes_source: 'llm',
    tracks: ['Alice', 'Bob', 'Chen'].map((n, i) => ({ id: `p${i + 1}`, kind: 'participant', speaker: n, label: n, started_offset_ms: i * 1500, segments: [{ file: `p${i + 1}-0.opus`, start_offset_ms: i * 1500 }] })) })
  for (let i = 0; i < 12; i++) { const s = ['Alice', 'Bob', 'Chen'][i % 3]; seg(b, `p${(i % 3) + 1}`, s, 2000 + i * 5000, [...LINES_ME, ...LINES_THEM][i % 10]) }

  const live = add({ id: 'MOCKLIVE00000000000000003', title: 'Design critique (live)', status: 'live', source: 'bot', started_at: iso(-12 * 60e3), created_at: iso(-12 * 60e3), duration_ms: 0,
    tracks: [{ id: 'p1', kind: 'participant', speaker: 'Dana', label: 'Dana', started_offset_ms: 0, segments: [{ file: 'p1-0.opus', start_offset_ms: 0 }] }] })
  for (let i = 0; i < 3; i++) seg(live, 'p1', 'Dana', 1000 + i * 4000, LINES_THEM[i])

  add({ id: 'MOCKPROC00000000000000004', title: 'Customer call recording', status: 'processing', source: 'upload', started_at: iso(-5 * 60e3), created_at: iso(-5 * 60e3), duration_ms: 0 })
  add({ id: 'MOCKFAIL00000000000000005', title: 'broken-file.m4a', status: 'failed', source: 'upload', created_at: iso(-50 * 3600e3), error: 'ffmpeg could not decode the file (moov atom not found).' })

  const big = add({ id: 'MOCKBIG0000000000000000006', title: 'All-hands marathon (5000 lines)', status: 'ready', source: 'upload', started_at: iso(-40 * 86400e3), created_at: iso(-40 * 86400e3), duration_ms: 5000 * 3000,
    ai_notes_md: '## Summary\nA very long meeting used to check the transcript stays fast [1:30].', ai_notes_source: 'llm',
    tracks: [{ id: 'u1', kind: 'upload', speaker: 'Upload', label: 'Upload', started_offset_ms: 0, segments: [{ file: 'u1-0.opus', start_offset_ms: 0 }] }] })
  for (let i = 0; i < 5000; i++) seg(big, 'u1', ['Alex', 'Blake', 'Casey'][i % 3], i * 3000, `Line ${i + 1} about ${WORDS[i % WORDS.length]} and ${WORDS[(i * 7 + 3) % WORDS.length]}${i === 2500 ? ' with a zebra crossing' : ''}.`)

  for (let i = 0; i < 4; i++) add({ id: `MOCKOLD${i}`.padEnd(26, '0'), title: ['Standup', '1:1 with Sam', 'Retro', 'Sales call: Acme'][i], status: 'ready', source: ['browser', 'bot', 'upload', 'bot'][i], created_at: iso(-(3 + i) * 86400e3), started_at: iso(-(3 + i) * 86400e3), duration_ms: (15 + i * 9) * 60e3 })
  return meetings
}

function seedExtras() {
  const day = 86400e3
  const state = {
    actions: [
      { id: newId('act'), meeting_id: 'MOCKREADY0000000000000001', text: 'Write the setup guide', owner: 'Priya', due: '2026-12-24', done: false, source_ms: 29_000, origin: 'notes' },
      { id: newId('act'), meeting_id: 'MOCKREADY0000000000000001', text: 'Confirm the HTTPS address', owner: 'Sam', due: null, done: true, source_ms: 33_000, origin: 'notes' },
      { id: newId('act'), meeting_id: 'MOCKREADY0000000000000001', text: 'Share the notes', owner: 'Me', due: null, done: false, source_ms: null, origin: 'notes' },
      { id: newId('act'), meeting_id: 'MOCKREADY0000000000000002', text: 'Cut the release branch', owner: 'Bob', due: '2026-12-18', done: false, source_ms: 12_000, origin: 'notes' },
      { id: newId('act'), meeting_id: null, text: 'Renew the domain name', owner: 'Me', due: null, done: false, source_ms: null, origin: 'user' },
    ].map((x, i) => ({ created_at: iso(-i * 3600e3), updated_at: iso(-i * 3600e3), ...x })),
    people: [
      { id: newId('per'), name: 'Priya Raman', email: 'priya@acme.example', company: 'acme.example', notes: 'Owns the docs.', meetingIds: ['MOCKREADY0000000000000001'] },
      { id: newId('per'), name: 'Sam Ortiz', email: 'sam@acme.example', company: 'acme.example', notes: '', meetingIds: ['MOCKREADY0000000000000001', 'MOCKOLD1000000000000000000'] },
      { id: newId('per'), name: 'Alice', email: '', company: '', notes: '', meetingIds: ['MOCKREADY0000000000000002'] },
      { id: newId('per'), name: 'Alice W.', email: '', company: '', notes: '', meetingIds: ['MOCKREADY0000000000000002'] },
    ],
    voices: [{ id: newId('vce'), name: 'Priya Raman', samples: 4, created_at: iso(-9 * day), updated_at: iso(-2 * day) }],
    vocabulary: [{ id: newId('voc'), heard: 'start nine', written: 'Start9' }],
    recipes: [...BUILTIN_RECIPES, { id: newId('rcp'), name: 'Customer pains', prompt: 'List every pain point the customer mentioned.', scope: 'any', builtin: false }],
    threads: [],
    shares: [],
    destinations: [{ id: newId('dst'), kind: 'slack', name: 'Team channel', config: { url: 'hooks.slack.com' }, active: true, last_status: 'ok', last_error: null, last_sent_at: iso(-day) }],
    feeds: [{ id: newId('cal'), name: 'Work calendar', url: 'https://calendar.example.com/work.ics', auto_join: false, last_sync: iso(-600e3), last_error: null }],
    settings: { 'ai.agent_brief': '', 'speakers.enabled': true, 'speakers.match_threshold': 0.5, 'jitsi.default_domain': JITSI },
  }
  const feed = state.feeds[0].id
  const at = (h) => iso(h * 3600e3)
  state.events = [
    { id: newId('evt'), feed_id: feed, title: 'Sprint planning', starts_at: at(1), ends_at: at(2), url: `https://${JITSI}/sprint-planning`, attendees: ['priya@acme.example', 'sam@acme.example'], auto_join: null, meeting_id: null, state: 'pending' },
    { id: newId('evt'), feed_id: feed, title: 'Customer interview: Acme', starts_at: at(27), ends_at: at(28), url: `https://${JITSI}/acme-interview`, attendees: [], auto_join: true, meeting_id: null, state: 'pending' },
    { id: newId('evt'), feed_id: feed, title: 'Lunch with Chen', starts_at: at(29), ends_at: at(30), url: null, attendees: [], auto_join: null, meeting_id: null, state: 'pending' },
  ]
  return state
}

export async function startMock({ port = 0, password = process.env.MOCK_PASSWORD || 'quill', noLlm: noLlmInit = !!process.env.MOCK_NO_LLM } = {}) {
  let meetings = seed()
  let X = seedExtras()
  const cfg = { noLlm: noLlmInit, missing: [] }
  const keys = [{ id: 'k1', name: 'Claude Code on laptop', prefix: 'qk_a1b2c3', created_at: iso(-9 * 86400e3), last_used_at: iso(-3600e3), revoked_at: null }]
  const webhooks = [{ id: 'w1', url: 'https://example.com/hooks/quill', events: ['meeting.ended', 'notes.ready'], active: true }]
  const templates = [
    { id: 'general', name: 'General meeting', builtin: true, prompt: 'Summarize the meeting with Summary, Decisions and Action items.' },
    { id: 'standup', name: 'Standup', builtin: true, prompt: 'List what each person did, will do, and blockers.' },
    { id: 'one-on-one', name: '1:1', builtin: true, prompt: 'Capture topics, feedback and follow-ups.' },
    { id: 'custom1', name: 'Customer discovery', builtin: false, prompt: 'Extract pains, current tools and budget signals.' },
  ]
  const bots = new Map() // meeting_id -> {joinedAt, left, paused}
  const sse = new Map()
  const wsConns = new Set()
  const wsStats = {}
  const wav = wavBuffer()
  const sessions = new Set()
  const drafts = new WeakMap() // never spread private text into meeting responses

  const send = (res, status, body, headers = {}) => {
    res.writeHead(status, { 'Content-Type': 'application/json', ...headers })
    res.end(body === undefined ? '' : JSON.stringify(body))
  }
  const fail = (res, status, code, message) => send(res, status, { error: { code, message } })
  const readBody = (req) => new Promise((r) => { const c = []; req.on('data', (d) => c.push(d)); req.on('end', () => r(Buffer.concat(c))) })
  const readJson = async (req) => { const b = await readBody(req); try { return b.length ? JSON.parse(b.toString()) : {} } catch { return {} } }
  const cookie = (req) => Object.fromEntries((req.headers.cookie || '').split(';').map((c) => c.trim().split('=')).filter((p) => p[0]))
  const authed = (req, url) => {
    const c = cookie(req)
    if (c.quill_session && sessions.has(c.quill_session)) return true
    return /^Bearer (qk_|mock)/.test(req.headers.authorization || '') || !!(url && url.searchParams.get('token'))
  }
  const speakerStats = (m) => {
    const by = new Map()
    for (const s of m.segments) { const e = by.get(s.speaker) || { speaker: s.speaker, talk_ms: 0, segments: 0, voice_id: null }; e.talk_ms += Math.max(0, s.end_ms - s.start_ms); e.segments++; by.set(s.speaker, e) }
    for (const e of by.values()) e.voice_id = X.voices.find((v) => v.name === e.speaker)?.id || null
    return [...by.values()].sort((p, q) => q.talk_ms - p.talk_ms)
  }
  const view = (m, full) => {
    const { segments, highlights, ...rest } = m
    const out = { ...rest }
    if (!full) delete out.tracks
    else { out.has_audio = m.tracks.length > 0; out.speaker_stats = speakerStats(m) }
    return out
  }
  const broadcast = (id, event, data) => { for (const res of sse.get(id) || []) res.write(`event: ${event}\ndata: ${JSON.stringify(data)}\n\n`) }
  const setStatus = (m, status) => { m.status = status; broadcast(m.id, 'status', { status }) }
  const apiSeg = (s) => ({ seq: s.seq, track: s.track_id, speaker: s.speaker, start_ms: s.start_ms, end_ms: s.end_ms, text: s.text })

  function addSegment(m, track_id, speaker, text, startMs) {
    const s = { seq: m.segments.length, track_id, speaker, start_ms: startMs, end_ms: startMs + 1800 + text.length * 15, text }
    m.segments.push(s)
    broadcast(m.id, 'segment', { segment: { ...apiSeg(s), track_id } })
    return s
  }
  const partial = (m, track_id, speaker, text, start_ms) => broadcast(m.id, 'partial', { type: 'partial', track_id, speaker, start_ms, end_ms: start_ms + 1500, text })

  // live demo meeting: every 3 s a partial line, then its final segment 1.5 s later
  let liveTick = 0
  const liveTimer = setInterval(() => {
    const m = meetings.get('MOCKLIVE00000000000000003')
    if (!m || m.status !== 'live' || !(sse.get(m.id) || new Set()).size || m.segments.length > 60) return
    const text = [...LINES_ME, ...LINES_THEM][liveTick++ % 10]
    const start = 1000 + m.segments.length * 4000
    partial(m, 'p1', 'Dana', text.split(' ').slice(0, 3).join(' '), start)
    setTimeout(() => { if (m.status === 'live') addSegment(m, 'p1', 'Dana', text, start) }, 1500)
  }, 3000)

  function stopMeeting(m) {
    if (!['live', 'scheduled'].includes(m.status)) return
    setStatus(m, 'processing')
    setTimeout(() => { m.duration_ms = m.duration_ms || 60_000; m.ended_at = iso(); setStatus(m, 'ready') }, 1200)
  }
  const botState = (b) => { const age = Date.now() - b.joinedAt; return b.left ? 'ended' : age < 2000 ? 'starting' : age < 4000 ? 'lobby' : 'joined' }
  const newMeeting = (b, source) => {
    const id = ulid()
    meetings.set(id, { id, title: b.title || 'Untitled meeting', status: 'scheduled', source, created_at: iso(), started_at: iso(), duration_ms: 0, attendees: b.attendees || [], user_notes_md: '', ai_notes_md: '', ai_notes_source: null, tracks: [], segments: [], highlights: [], error: null })
    return meetings.get(id)
  }
  const page = (url, all) => {
    const limit = Number(url.searchParams.get('limit') || 50), off = Number(url.searchParams.get('cursor') || 0)
    return { slice: all.slice(off, off + limit), has_more: off + limit < all.length, cursor: off + limit < all.length ? String(off + limit) : null }
  }
  const actionView = (a) => ({ ...a, meeting_title: a.meeting_id ? meetings.get(a.meeting_id)?.title ?? null : null })
  const personView = (p) => {
    const ms = p.meetingIds.map((id) => meetings.get(id)).filter(Boolean)
    const { meetingIds, ...rest } = p
    return { ...rest, meetings: ms.length, last_met: ms.map((m) => m.started_at).sort().at(-1) || null }
  }
  const citationsFor = (mid) => {
    const m = (mid && meetings.get(mid)) || meetings.get('MOCKREADY0000000000000001')
    return { m, citations: [{ meeting_id: m.id, title: m.title, start_ms: 4_500 }, { meeting_id: m.id, title: m.title, start_ms: 12_000 }] }
  }

  // ---- routes: [method, "/path/:param", handler(ctx)] ; ctx = {req, res, url, p, body()}
  const routes = []
  const on = (method, pattern, handler) => routes.push([method, new RegExp(`^${pattern.replace(/:(\w+)/g, '(?<$1>[^/]+)')}$`), handler])
  const meetingOr404 = (c) => { const m = meetings.get(decodeURIComponent(c.p.id)); if (!m) { fail(c.res, 404, 'not_found', 'Meeting not found.'); return null } return m }
  const llmGate = (c) => { if (cfg.noLlm) { fail(c.res, 409, 'no_llm', 'No LLM configured.'); return false } return true }
  const sleep = (ms) => new Promise((r) => setTimeout(r, ms))

  on('GET', '/auth/me', (c) => send(c.res, 200, { authenticated: true }))
  on('GET', '/jitsi', (c) => send(c.res, 200, { enabled: true, domains: [JITSI], default_domain: X.settings['jitsi.default_domain'] || JITSI, bot_name: 'Quill' }))
  on('POST', '/jitsi/rooms', async (c) => { const b = await c.body(); const room = (b.name || `calm-amber-otter-${Math.floor(Math.random() * 900 + 100)}`).replace(/\s+/g, '-'); return send(c.res, 200, { domain: JITSI, room, url: `https://${JITSI}/${room}` }) })

  // meetings
  on('GET', '/meetings', (c) => {
    const q = (c.url.searchParams.get('q') || '').toLowerCase(), st = c.url.searchParams.get('status'), so = c.url.searchParams.get('source')
    const all = [...meetings.values()].filter((x) => (!q || (x.title || '').toLowerCase().includes(q)) && (!st || x.status === st) && (!so || x.source === so))
      .sort((a, b) => Date.parse(b.created_at) - Date.parse(a.created_at))
    const { slice, has_more, cursor } = page(c.url, all)
    send(c.res, 200, { meetings: slice.map((x) => view(x)), has_more, cursor })
  })
  on('POST', '/meetings', async (c) => { const b = await c.body(); send(c.res, 201, view(newMeeting(b, b.source || 'api'), true)) })
  on('GET', '/meetings/:id', (c) => { const m = meetingOr404(c); if (m) send(c.res, 200, view(m, true)) })
  on('PATCH', '/meetings/:id', async (c) => {
    const m = meetingOr404(c); if (!m) return
    const b = await c.body()
    if (typeof b.title === 'string') m.title = b.title
    if (typeof b.user_notes_md === 'string') m.user_notes_md = b.user_notes_md
    if (b.speakers) {
      for (const s of m.segments) if (b.speakers[s.speaker]) s.speaker = b.speakers[s.speaker]
      for (const t of m.tracks) if (b.speakers[t.speaker]) { t.speaker = b.speakers[t.speaker]; t.label = t.speaker }
    }
    send(c.res, 200, view(m, true))
  })
  on('DELETE', '/meetings/:id', (c) => { const m = meetingOr404(c); if (!m) return; meetings.delete(m.id); send(c.res, 204) })
  on('POST', '/meetings/:id/stop', (c) => { const m = meetingOr404(c); if (!m) return; stopMeeting(m); send(c.res, 200, view(m)) })
  on('POST', '/meetings/:id/retranscribe', (c) => {
    const m = meetingOr404(c); if (!m) return
    setStatus(m, 'processing')
    setTimeout(() => {
      if (drafts.has(m)) drafts.get(m).stale = true
      setStatus(m, 'ready')
    }, 1500)
    send(c.res, 202, view(m))
  })
  on('POST', '/meetings/:id/audio', async (c) => {
    const m = meetingOr404(c); if (!m) return
    const body = (await readBody(c.req)).toString('latin1')
    const sp = /name="speaker"\r\n\r\n([^\r]*)/.exec(body)?.[1] || 'Speaker'
    const fn = /filename="([^"]*)"/.exec(body)?.[1] || 'audio'
    const tid = `u${m.tracks.length + 1}`
    m.tracks.push({ id: tid, kind: 'upload', speaker: sp, label: sp, started_offset_ms: 0, segments: [{ file: `${tid}-0.opus`, start_offset_ms: 0 }] })
    setStatus(m, 'processing')
    setTimeout(() => { addSegment(m, tid, sp, `Transcribed text from ${fn}.`, m.segments.length * 4000); m.duration_ms = 30_000; setStatus(m, 'ready') }, 1500)
    send(c.res, 202, { job_id: ulid(), track_id: tid })
  })
  on('GET', '/meetings/:id/audio/:track', (c) => {
    const m = meetingOr404(c); if (!m) return
    const t = m.tracks.find((x) => x.id === decodeURIComponent(c.p.track))
    if (!t) return fail(c.res, 404, 'no_audio', 'No audio for this track.')
    const n = Number(c.url.searchParams.get('segment') || 0)
    const sg = (t.segments || [])[n]
    if (!sg && n > 0) return fail(c.res, 404, 'no_audio', 'No such segment.')
    const common = { 'Content-Type': 'audio/wav', 'Accept-Ranges': 'bytes', 'X-Quill-Offset-Ms': String(sg ? sg.start_offset_ms : t.started_offset_ms || 0) }
    const range = /bytes=(\d*)-(\d*)/.exec(c.req.headers.range || '')
    if (range) {
      const s = range[1] ? Number(range[1]) : 0, e = range[2] ? Number(range[2]) : wav.length - 1
      c.res.writeHead(206, { ...common, 'Content-Range': `bytes ${s}-${e}/${wav.length}`, 'Content-Length': e - s + 1 })
      return c.res.end(wav.subarray(s, e + 1))
    }
    c.res.writeHead(200, { ...common, 'Content-Length': wav.length })
    c.res.end(wav)
  })
  on('GET', '/meetings/:id/transcript', (c) => {
    const m = meetingOr404(c); if (!m) return
    const fmt = c.url.searchParams.get('format') || 'json'
    const t = (ms, sep = '.') => { const d = new Date(ms).toISOString(); return d.slice(11, 19) + sep + d.slice(20, 23) }
    if (fmt === 'json') {
      const since = Number(c.url.searchParams.get('since_seq') || 0), limit = Number(c.url.searchParams.get('limit') || 100000)
      const segs = m.segments.filter((s) => s.seq >= since).slice(0, limit)
      return send(c.res, 200, { meeting_id: m.id, segments: segs.map(apiSeg), next_seq: segs.length ? segs.at(-1).seq + 1 : since })
    }
    const lines = {
      md: () => `# ${m.title}\n\n` + m.segments.map((s) => `**${s.speaker}** [${t(s.start_ms)}]: ${s.text}`).join('\n\n'),
      txt: () => m.segments.map((s) => `${s.speaker}: ${s.text}`).join('\n'),
      srt: () => m.segments.map((s, i) => `${i + 1}\n${t(s.start_ms, ',')} --> ${t(s.end_ms, ',')}\n${s.speaker}: ${s.text}\n`).join('\n'),
      vtt: () => 'WEBVTT\n\n' + m.segments.map((s) => `${t(s.start_ms)} --> ${t(s.end_ms)}\n<v ${s.speaker}>${s.text}\n`).join('\n'),
    }
    c.res.writeHead(200, { 'Content-Type': fmt === 'vtt' ? 'text/vtt' : 'text/plain; charset=utf-8' })
    c.res.end((lines[fmt] || lines.txt)())
  })
  on('GET', '/meetings/:id/events', (c) => {
    const m = meetingOr404(c); if (!m) return
    c.res.writeHead(200, { 'Content-Type': 'text/event-stream', 'Cache-Control': 'no-cache', Connection: 'keep-alive' })
    c.res.write(': connected\n\n')
    const since = Number(c.url.searchParams.get('since_seq') ?? c.req.headers['last-event-id'] ?? -1)
    for (const s of m.segments) if (s.seq > since && since >= 0) c.res.write(`event: segment\ndata: ${JSON.stringify({ segment: { ...apiSeg(s), track_id: s.track_id } })}\n\n`)
    if (!sse.has(m.id)) sse.set(m.id, new Set())
    sse.get(m.id).add(c.res)
    const ka = setInterval(() => c.res.write(': ka\n\n'), 15000)
    c.req.on('close', () => { clearInterval(ka); sse.get(m.id)?.delete(c.res) })
  })
  const conflict = (c) => fail(c.res, 409, 'notes_conflict', 'Notes changed. Reload and check the latest draft.')
  const admin = (c) => sessions.has(cookie(c.req).quill_session)
  const signIn = (c) => fail(c.res, 401, 'session_required', 'Sign in as admin.')
  const stage = (c, m, markdown) => {
    if (!markdown?.trim()) return fail(c.res, 400, 'bad_request', 'The draft cannot be empty.')
    const draft = { markdown, version: newId('rev'), status: 'draft', source: 'llm', stale: false }
    drafts.set(m, draft)
    send(c.res, 200, draft, { 'Cache-Control': 'no-store' })
  }
  on('GET', '/meetings/:id/notes/draft', (c) => {
    const m = meetingOr404(c)
    if (m) send(c.res, 200, { draft: drafts.get(m) || null, auto_notes: false }, { 'Cache-Control': 'no-store' })
  })
  on('PATCH', '/meetings/:id/notes/draft', async (c) => {
    const m = meetingOr404(c); if (!m) return
    if (!admin(c)) return signIn(c)
    const b = await c.body()
    const draft = drafts.get(m)
    if (!draft || draft.stale || draft.version !== b.version) return conflict(c)
    stage(c, m, b.markdown)
  })
  on('DELETE', '/meetings/:id/notes/draft', (c) => {
    const m = meetingOr404(c); if (!m) return
    if (!admin(c)) return signIn(c)
    if (drafts.get(m)?.version !== c.url.searchParams.get('version')) return conflict(c)
    drafts.delete(m)
    send(c.res, 204)
  })
  on('POST', '/meetings/:id/notes/generate', async (c) => {
    const m = meetingOr404(c); if (!m || !llmGate(c)) return
    const b = await c.body()
    if (b.version && !admin(c)) return signIn(c)
    const before = m.ai_notes_md
    const t = templates.find((x) => x.id === b.template_id) || templates[0]
    await sleep(700)
    if (before !== m.ai_notes_md || b.version !== drafts.get(m)?.version) return conflict(c)
    stage(c, m, `## ${t.name}\n\nGenerated from ${m.segments.length} transcript segments.\n\n- **Decision:** ship the recorder first [0:00:04]\n- **Next:** write the guide [0:00:12]\n\n## Action items\n- [ ] **Priya**: send the agenda [0:00:20]`)
  })
  on('POST', '/meetings/:id/notes/draft/publish', async (c) => {
    const m = meetingOr404(c); if (!m) return
    if (!admin(c)) return signIn(c)
    const b = await c.body()
    if (!b.version || b.version !== drafts.get(m)?.version || drafts.get(m).stale) return conflict(c)
    if (!b.markdown?.trim()) return fail(c.res, 400, 'bad_request', 'Enter notes before saving.')
    drafts.delete(m)
    m.ai_notes_md = b.markdown
    m.ai_notes_source = 'llm'
    broadcast(m.id, 'notes', { source: 'llm' })
    send(c.res, 200, view(m, true))
  })
  on('PUT', '/meetings/:id/notes', async (c) => {
    const m = meetingOr404(c); if (!m) return
    const b = await c.body()
    if (drafts.has(m) || b.version) return conflict(c)
    if (b.source === 'llm') return stage(c, m, b.markdown)
    m.ai_notes_md = b.markdown || ''; m.ai_notes_source = b.source || 'user'
    send(c.res, 200, view(m, true))
  })
  on('POST', '/meetings/:id/follow-up', (c) => {
    const m = meetingOr404(c); if (!m || !llmGate(c)) return
    send(c.res, 200, { subject: `Follow-up: ${m.title}`, body_markdown: `Hi all,\n\nThanks for your time. Here is what we agreed:\n\n- The recorder ships first\n- Priya writes the setup guide\n\nBest,\nMe` })
  })
  on('GET', '/meetings/:id/highlights', (c) => { const m = meetingOr404(c); if (m) send(c.res, 200, { highlights: m.highlights }) })
  on('POST', '/meetings/:id/highlights', async (c) => {
    const m = meetingOr404(c); if (!m) return
    const b = await c.body()
    const h = { id: newId('hlt'), at_ms: b.at_ms ?? Math.max(0, Date.now() - Date.parse(m.started_at || m.created_at)), text: b.text || '', author: b.author || 'Me', created_at: iso() }
    m.highlights.push(h)
    broadcast(m.id, 'highlight', { type: 'highlight', highlight: h })
    send(c.res, 201, h)
  })
  on('DELETE', '/meetings/:id/highlights/:hid', (c) => { const m = meetingOr404(c); if (!m) return; m.highlights = m.highlights.filter((h) => h.id !== c.p.hid); send(c.res, 204) })
  on('POST', '/meetings/:id/speakers/identify', (c) => { const m = meetingOr404(c); if (m) send(c.res, 200, view(m, true)) })

  // shares
  on('GET', '/meetings/:id/shares', (c) => { const m = meetingOr404(c); if (m) send(c.res, 200, { shares: X.shares.filter((s) => s.meeting_id === m.id).map(({ token, token_sha256, ...s }) => s) }) })
  on('POST', '/meetings/:id/shares', async (c) => {
    const m = meetingOr404(c); if (!m) return
    const b = await c.body()
    const token = crypto.randomBytes(24).toString('base64url').slice(0, 32)
    const s = { id: newId('shr'), token, meeting_id: m.id, include_transcript: !!b.include_transcript, expires_at: b.expires_in_days ? iso(b.expires_in_days * 86400e3) : null, created_at: iso(), revoked_at: null }
    X.shares.push(s)
    send(c.res, 201, { id: s.id, url: `http://${c.req.headers.host}/#/s/${token}`, token })
  })
  on('DELETE', '/shares/:id', (c) => { const s = X.shares.find((x) => x.id === c.p.id); if (!s) return fail(c.res, 404, 'not_found', 'Share not found.'); s.revoked_at = iso(); send(c.res, 204) })
  on('POST', '/meetings/:id/send', async (c) => {
    const m = meetingOr404(c); if (!m) return
    const b = await c.body()
    if (b.email_to) return fail(c.res, 409, 'no_smtp', 'Email is not set up. Add SMTP details in StartOS.')
    const d = X.destinations.find((x) => x.id === b.destination_id)
    if (!d) return fail(c.res, 404, 'not_found', 'Destination not found.')
    if (d.kind === 'email') return fail(c.res, 409, 'no_smtp', 'Email is not set up. Add SMTP details in StartOS.')
    send(c.res, 200, { ok: true, destination_id: d.id })
  })

  // search
  on('GET', '/search', (c) => {
    const q = (c.url.searchParams.get('q') || '').toLowerCase()
    const hits = []
    if (q) outer: for (const x of meetings.values()) for (const s of x.segments) {
      const i = s.text.toLowerCase().indexOf(q)
      if (i >= 0) { hits.push({ meeting_id: x.id, title: x.title, seq: s.seq, start_ms: s.start_ms, speaker: s.speaker, snippet: `${s.text.slice(0, i)}**${s.text.slice(i, i + q.length)}**${s.text.slice(i + q.length)}` }); if (hits.length >= 50) break outer }
    }
    send(c.res, 200, { hits: hits.slice(0, Number(c.url.searchParams.get('limit') || 10)) })
  })

  // bot
  on('POST', '/bot/join', async (c) => {
    const b = await c.body()
    let host = ''
    try { host = new URL(b.url).hostname } catch { return fail(c.res, 400, 'bad_url', 'That is not a valid URL.') }
    if (host !== JITSI) return fail(c.res, 400, 'domain_not_allowed', `Host ${host} is not in the allowed Jitsi domains.`)
    const m = newMeeting({ title: b.title || 'Jitsi meeting' }, 'bot')
    bots.set(m.id, { joinedAt: Date.now(), left: false, paused: false, url: b.url })
    send(c.res, 201, view(m))
  })
  on('GET', '/bot', (c) => send(c.res, 200, { enabled: true, domains: [JITSI], bots: [...bots].filter(([, b]) => !b.left).map(([id, b]) => ({ meeting_id: id, state: botState(b), paused: b.paused, url: b.url })) }))
  on('POST', '/bot/:id/leave', (c) => { const b = bots.get(c.p.id); if (b) b.left = true; const m = meetings.get(c.p.id); if (m) stopMeeting(m); send(c.res, 200, { ok: true }) })
  on('POST', '/bot/:id/pause', (c) => { const b = bots.get(c.p.id); if (!b) return fail(c.res, 404, 'not_found', 'No bot in that meeting.'); b.paused = true; send(c.res, 200, { ok: true, paused: true }) })
  on('POST', '/bot/:id/resume', (c) => { const b = bots.get(c.p.id); if (!b) return fail(c.res, 404, 'not_found', 'No bot in that meeting.'); b.paused = false; send(c.res, 200, { ok: true, paused: false }) })

  // calendar
  on('GET', '/calendar/feeds', (c) => send(c.res, 200, { feeds: X.feeds }))
  on('POST', '/calendar/feeds', async (c) => { const b = await c.body(); const f = { id: newId('cal'), name: b.name || 'Calendar', url: b.url, auto_join: !!b.auto_join, last_sync: null, last_error: null }; X.feeds.push(f); send(c.res, 201, f) })
  on('PATCH', '/calendar/feeds/:id', async (c) => { const f = X.feeds.find((x) => x.id === c.p.id); if (!f) return fail(c.res, 404, 'not_found', 'Feed not found.'); Object.assign(f, await c.body()); send(c.res, 200, f) })
  on('DELETE', '/calendar/feeds/:id', (c) => { X.feeds = X.feeds.filter((x) => x.id !== c.p.id); send(c.res, 204) })
  on('POST', '/calendar/feeds/:id/sync', (c) => { const f = X.feeds.find((x) => x.id === c.p.id); if (!f) return fail(c.res, 404, 'not_found', 'Feed not found.'); f.last_sync = iso(); send(c.res, 200, f) })
  on('GET', '/calendar/events', (c) => send(c.res, 200, { events: X.events.map((e) => ({ ...e })) }))
  on('PATCH', '/calendar/events/:id', async (c) => { const e = X.events.find((x) => x.id === c.p.id); if (!e) return fail(c.res, 404, 'not_found', 'Event not found.'); const b = await c.body(); if ('auto_join' in b) e.auto_join = b.auto_join; send(c.res, 200, e) })

  // action items
  on('GET', '/actions', (c) => {
    const sp = c.url.searchParams
    let all = X.actions.filter((a) => (!sp.get('done') || String(a.done) === sp.get('done')) && (!sp.get('owner') || a.owner === sp.get('owner')) && (!sp.get('meeting_id') || a.meeting_id === sp.get('meeting_id')))
    all = all.sort((a, b) => Number(a.done) - Number(b.done))
    const { slice, has_more, cursor } = page(c.url, all)
    send(c.res, 200, { actions: slice.map(actionView), has_more, cursor })
  })
  on('POST', '/actions', async (c) => {
    const b = await c.body()
    if (!b.text) return fail(c.res, 422, 'invalid', 'text is required')
    const a = { id: newId('act'), meeting_id: b.meeting_id || null, text: b.text, owner: b.owner || null, due: b.due || null, done: false, source_ms: null, origin: 'user', created_at: iso(), updated_at: iso() }
    X.actions.unshift(a); send(c.res, 201, actionView(a))
  })
  on('PATCH', '/actions/:id', async (c) => { const a = X.actions.find((x) => x.id === c.p.id); if (!a) return fail(c.res, 404, 'not_found', 'Action item not found.'); const b = await c.body(); for (const k of ['done', 'text', 'owner', 'due']) if (k in b) a[k] = b[k]; a.updated_at = iso(); send(c.res, 200, actionView(a)) })
  on('DELETE', '/actions/:id', (c) => { X.actions = X.actions.filter((x) => x.id !== c.p.id); send(c.res, 204) })

  // ask
  on('POST', '/ask', async (c) => {
    if (!llmGate(c)) return
    const b = await c.body()
    const { m, citations } = citationsFor(b.meeting_id)
    let th = b.thread_id && X.threads.find((t) => t.id === b.thread_id)
    if (!th) { th = { id: newId('ask'), meeting_id: b.meeting_id || null, title: String(b.question || '').slice(0, 60), created_at: iso(), updated_at: iso(), messages: [] }; X.threads.unshift(th) }
    const answer = b.question === 'Fail please' ? null : `Here is what **${m.title}** says about "${b.question}".\n\n- The recorder ships first [${m.title}, 0:04]\n- Priya owns the setup guide [0:12]\n\nAsk again to dig deeper.`
    c.res.writeHead(200, { 'Content-Type': 'text/event-stream', 'Cache-Control': 'no-cache' })
    th.messages.push({ id: newId('msg'), role: 'user', content: b.question, citations: [], created_at: iso() })
    if (answer === null) { c.res.write(`event: error\ndata: ${JSON.stringify({ code: 'llm_failed', message: 'The language model did not answer.' })}\n\n`); return c.res.end() }
    let aborted = false
    c.req.on('close', () => { aborted = true })
    for (const part of answer.match(/.{1,14}/gs)) { if (aborted) return; c.res.write(`event: delta\ndata: ${JSON.stringify({ text: part })}\n\n`); await sleep(30) }
    const msgId = newId('msg')
    th.messages.push({ id: msgId, role: 'assistant', content: answer, citations, created_at: iso() })
    th.updated_at = iso()
    c.res.write(`event: done\ndata: ${JSON.stringify({ thread_id: th.id, message_id: msgId, citations })}\n\n`)
    c.res.end()
  })
  on('GET', '/ask/threads', (c) => { const mid = c.url.searchParams.get('meeting_id'); send(c.res, 200, { threads: X.threads.filter((t) => !mid || t.meeting_id === mid).map(({ messages, ...t }) => t) }) })
  on('GET', '/ask/threads/:id', (c) => { const t = X.threads.find((x) => x.id === c.p.id); if (!t) return fail(c.res, 404, 'not_found', 'Thread not found.'); send(c.res, 200, t) })
  on('DELETE', '/ask/threads/:id', (c) => { X.threads = X.threads.filter((x) => x.id !== c.p.id); send(c.res, 204) })
  on('GET', '/recipes', (c) => send(c.res, 200, { recipes: X.recipes }))
  on('POST', '/recipes', async (c) => { const b = await c.body(); const r = { id: newId('rcp'), name: b.name, prompt: b.prompt, scope: b.scope || 'any', builtin: false }; X.recipes.push(r); send(c.res, 201, r) })
  on('PUT', '/recipes/:id', async (c) => { const r = X.recipes.find((x) => x.id === c.p.id); if (!r) return fail(c.res, 404, 'not_found', 'Recipe not found.'); if (r.builtin) return fail(c.res, 403, 'read_only', 'Built-in recipes are read-only.'); Object.assign(r, await c.body()); send(c.res, 200, r) })
  on('DELETE', '/recipes/:id', (c) => { const r = X.recipes.find((x) => x.id === c.p.id); if (!r) return fail(c.res, 404, 'not_found', 'Recipe not found.'); if (r.builtin) return fail(c.res, 403, 'read_only', 'Built-in recipes are read-only.'); X.recipes = X.recipes.filter((x) => x !== r); send(c.res, 204) })

  // people
  on('GET', '/people', (c) => {
    const q = (c.url.searchParams.get('q') || '').toLowerCase()
    const all = X.people.filter((p) => !q || p.name.toLowerCase().includes(q) || (p.email || '').toLowerCase().includes(q)).map(personView)
    const { slice, has_more, cursor } = page(c.url, all)
    send(c.res, 200, { people: slice, has_more, cursor })
  })
  on('GET', '/people/:id', (c) => {
    const p = X.people.find((x) => x.id === c.p.id); if (!p) return fail(c.res, 404, 'not_found', 'Person not found.')
    send(c.res, 200, { ...personView(p), meetings: p.meetingIds.map((id) => meetings.get(id)).filter(Boolean).map((m) => view(m)), actions: X.actions.filter((a) => !a.done && a.owner && p.name.startsWith(a.owner)).map(actionView) })
  })
  on('PATCH', '/people/:id', async (c) => { const p = X.people.find((x) => x.id === c.p.id); if (!p) return fail(c.res, 404, 'not_found', 'Person not found.'); const b = await c.body(); for (const k of ['name', 'email', 'company', 'notes']) if (k in b) p[k] = b[k]; send(c.res, 200, personView(p)) })
  on('POST', '/people/:id/merge', async (c) => {
    const p = X.people.find((x) => x.id === c.p.id), b = await c.body(), into = X.people.find((x) => x.id === b.into)
    if (!p || !into) return fail(c.res, 404, 'not_found', 'Person not found.')
    into.meetingIds = [...new Set([...into.meetingIds, ...p.meetingIds])]; X.people = X.people.filter((x) => x !== p)
    send(c.res, 200, personView(into))
  })

  // voices, vocabulary, settings
  on('GET', '/voices', (c) => send(c.res, 200, { voices: X.voices }))
  on('POST', '/voices', async (c) => {
    const b = await c.body()
    if (!b.name || !b.meeting_id) return fail(c.res, 422, 'invalid', 'name and meeting_id are required')
    if (String(b.speaker).toLowerCase() === 'them') return fail(c.res, 409, 'no_voice_data', 'No voice data for that speaker yet.')
    const v = { id: newId('vce'), name: b.name, samples: 3, created_at: iso(), updated_at: iso() }
    X.voices.push(v); send(c.res, 201, v)
  })
  on('PATCH', '/voices/:id', async (c) => { const v = X.voices.find((x) => x.id === c.p.id); if (!v) return fail(c.res, 404, 'not_found', 'Voice not found.'); Object.assign(v, await c.body(), { updated_at: iso() }); send(c.res, 200, v) })
  on('DELETE', '/voices/:id', (c) => { X.voices = X.voices.filter((x) => x.id !== c.p.id); send(c.res, 204) })
  on('GET', '/vocabulary', (c) => send(c.res, 200, { entries: X.vocabulary }))
  on('POST', '/vocabulary', async (c) => { const b = await c.body(); if (!b.heard || !b.written) return fail(c.res, 422, 'invalid', 'heard and written are required'); const e = { id: newId('voc'), heard: b.heard, written: b.written }; X.vocabulary.push(e); send(c.res, 201, e) })
  on('DELETE', '/vocabulary/:id', (c) => { X.vocabulary = X.vocabulary.filter((x) => x.id !== c.p.id); send(c.res, 204) })
  on('GET', '/settings', (c) => send(c.res, 200, { settings: X.settings }))
  on('PUT', '/settings/:key', async (c) => { const b = await c.body(); X.settings[decodeURIComponent(c.p.key)] = b.value; send(c.res, 200, { key: c.p.key, value: b.value }) })

  // destinations
  on('GET', '/destinations', (c) => send(c.res, 200, { destinations: X.destinations }))
  on('POST', '/destinations', async (c) => {
    const b = await c.body()
    const cfg2 = b.kind === 'slack' ? { url: (() => { try { return new URL(b.config.url).host } catch { return '' } })() } : { to: b.config?.to || [] }
    const d = { id: newId('dst'), kind: b.kind, name: b.name, config: cfg2, active: b.active !== false, last_status: null, last_error: null, last_sent_at: null }
    X.destinations.push(d); send(c.res, 201, d)
  })
  on('PATCH', '/destinations/:id', async (c) => { const d = X.destinations.find((x) => x.id === c.p.id); if (!d) return fail(c.res, 404, 'not_found', 'Destination not found.'); const b = await c.body(); for (const k of ['name', 'active']) if (k in b) d[k] = b[k]; send(c.res, 200, d) })
  on('DELETE', '/destinations/:id', (c) => { X.destinations = X.destinations.filter((x) => x.id !== c.p.id); send(c.res, 204) })
  on('POST', '/destinations/:id/test', (c) => {
    const d = X.destinations.find((x) => x.id === c.p.id); if (!d) return fail(c.res, 404, 'not_found', 'Destination not found.')
    if (d.kind === 'email') { d.last_status = 'error'; d.last_error = 'SMTP is not set'; return fail(c.res, 409, 'no_smtp', 'Email is not set up. Add SMTP details in StartOS.') }
    d.last_status = 'ok'; d.last_sent_at = iso(); send(c.res, 200, { ok: true })
  })

  // export, keys, webhooks, templates
  on('GET', '/export', (c) => { c.res.writeHead(200, { 'Content-Type': 'application/zip', 'Content-Disposition': 'attachment; filename="quill-export.zip"' }); c.res.end(Buffer.from('504b0506000000000000000000000000000000000000', 'hex')) })
  on('GET', '/keys', (c) => send(c.res, 200, { items: keys }))
  on('POST', '/keys', async (c) => {
    const b = await c.body(), secret = `qk_${crypto.randomBytes(18).toString('hex')}`
    keys.push({ id: ulid(), name: b.name || 'key', prefix: secret.slice(0, 9), created_at: iso(), last_used_at: null, revoked_at: null })
    send(c.res, 201, { ...keys.at(-1), key: secret })
  })
  on('DELETE', '/keys/:id', (c) => { const k = keys.find((x) => x.id === c.p.id); if (k) k.revoked_at = iso(); send(c.res, 204) })
  on('GET', '/webhooks', (c) => send(c.res, 200, { items: webhooks }))
  on('POST', '/webhooks', async (c) => { const b = await c.body(); webhooks.push({ id: ulid(), url: b.url, events: b.events || [], active: true }); send(c.res, 201, { ...webhooks.at(-1), secret: b.secret || `whsec_${crypto.randomBytes(12).toString('hex')}` }) })
  on('DELETE', '/webhooks/:id', (c) => { const i = webhooks.findIndex((x) => x.id === c.p.id); if (i >= 0) webhooks.splice(i, 1); send(c.res, 204) })
  on('GET', '/templates', (c) => send(c.res, 200, { items: templates }))
  on('POST', '/templates', async (c) => { const b = await c.body(); templates.push({ id: ulid(), name: b.name, prompt: b.prompt, builtin: false }); send(c.res, 201, templates.at(-1)) })
  on('PUT', '/templates/:id', async (c) => {
    const t = templates.find((x) => x.id === c.p.id); if (!t) return fail(c.res, 404, 'not_found', 'Template not found.')
    if (t.builtin) return fail(c.res, 403, 'read_only', 'Built-in templates are read-only.')
    Object.assign(t, await c.body()); send(c.res, 200, t)
  })
  on('DELETE', '/templates/:id', (c) => {
    const i = templates.findIndex((x) => x.id === c.p.id); if (i < 0) return fail(c.res, 404, 'not_found', 'Template not found.')
    if (templates[i].builtin) return fail(c.res, 403, 'read_only', 'Built-in templates are read-only.')
    templates.splice(i, 1); send(c.res, 204)
  })

  const TYPES = { '.html': 'text/html', '.js': 'text/javascript', '.css': 'text/css', '.svg': 'image/svg+xml', '.json': 'application/json', '.webmanifest': 'application/manifest+json', '.png': 'image/png', '.ico': 'image/x-icon' }
  const server = http.createServer(async (req, res) => {
    const url = new URL(req.url, 'http://localhost')
    const p = url.pathname
    const method = req.method
    try {
      if (p === '/__mock/state') return send(res, 200, { ws: wsStats, sockets: wsConns.size, config: cfg, meetings: [...meetings.values()].map((m) => ({ id: m.id, status: m.status, segments: m.segments.length, user_notes_md: m.user_notes_md, highlights: m.highlights.length })) })
      if (p === '/__mock/drop' && method === 'POST') { for (const c of wsConns) c.close(4000); return send(res, 200, { dropped: wsConns.size }) }
      if (p === '/__mock/reset' && method === 'POST') { meetings = seed(); X = seedExtras(); cfg.noLlm = noLlmInit; cfg.missing = []; bots.clear(); for (const k of Object.keys(wsStats)) delete wsStats[k]; return send(res, 200, { ok: true }) }
      if (p === '/__mock/config' && method === 'POST') { Object.assign(cfg, await readJson(req)); return send(res, 200, cfg) }

      if (p === '/health') return send(res, 200, { status: 'ok', model_ready: !process.env.MOCK_MODEL_LOADING, model_progress: process.env.MOCK_MODEL_LOADING ? 0.42 : undefined, engine: 'parakeet', model: 'parakeet-tdt-0.6b-v3-int8', queue_depth: [...meetings.values()].filter((m) => m.status === 'processing').length, live_meetings: [...meetings.values()].filter((m) => m.status === 'live').length })

      if (p.startsWith('/api/v1/')) {
        const r = p.slice('/api/v1'.length)
        if (r === '/auth/login' && method === 'POST') {
          const b = await readJson(req)
          if (b.password !== password) return fail(res, 401, 'invalid_credentials', 'Wrong password.')
          const sid = crypto.randomBytes(12).toString('hex'); sessions.add(sid)
          return send(res, 200, { ok: true }, { 'Set-Cookie': `quill_session=${sid}; Path=/; HttpOnly; SameSite=Strict` })
        }
        if (r === '/auth/logout' && method === 'POST') { sessions.delete(cookie(req).quill_session); return send(res, 200, { ok: true }, { 'Set-Cookie': 'quill_session=; Path=/; Max-Age=0' }) }
        const pub = /^\/public\/shares\/([^/]+)$/.exec(r)
        if (pub && method === 'GET') {
          const s = X.shares.find((x) => x.token === pub[1])
          if (!s || s.revoked_at || (s.expires_at && Date.parse(s.expires_at) < Date.now())) return fail(res, 404, 'not_found', 'This link is not valid any more.')
          const m = meetings.get(s.meeting_id)
          if (!m) return fail(res, 404, 'not_found', 'This link is not valid any more.')
          const out = { title: m.title, started_at: m.started_at, duration_ms: m.duration_ms, speakers: [...new Set(m.segments.map((x) => x.speaker))], notes_md: m.ai_notes_md || '' }
          if (s.include_transcript) out.transcript = m.segments.map((x) => ({ speaker: x.speaker, start_ms: x.start_ms, text: x.text }))
          return send(res, 200, out)
        }
        if (!authed(req, url)) return fail(res, 401, 'unauthorized', 'Sign in required.')
        if (cfg.missing.some((pre) => r.startsWith(pre))) return send(res, 404, { detail: 'Not Found' })
        for (const [mth, re, fn] of routes) {
          if (mth !== method) continue
          const mt = re.exec(r)
          if (mt) return await fn({ req, res, url, p: { ...mt.groups }, body: () => readJson(req) })
        }
        return send(res, 404, { detail: 'Not Found' })
      }

      // ---- static files with index.html fallback (the dev folder itself is never served)
      let file = path.join(WEB_ROOT, decodeURIComponent(p))
      if (!file.startsWith(WEB_ROOT) || file.startsWith(HERE)) file = path.join(WEB_ROOT, 'index.html')
      if (!fs.existsSync(file) || fs.statSync(file).isDirectory()) file = path.join(WEB_ROOT, 'index.html')
      res.writeHead(200, { 'Content-Type': `${TYPES[path.extname(file)] || 'application/octet-stream'}${/^(text|application\/(json|manifest))/.test(TYPES[path.extname(file)] || '') ? '; charset=utf-8' : ''}`, 'Cache-Control': 'no-store' })
      fs.createReadStream(file).pipe(res)
    } catch (err) {
      console.error(err)
      if (!res.headersSent) fail(res, 500, 'internal', String(err.message || err))
    }
  })

  // ---------------------------------------------------------------- WebSocket (live ingest)
  server.on('upgrade', (req, socket) => {
    const url = new URL(req.url, 'http://localhost')
    const mm = /^\/api\/v1\/meetings\/([^/]+)\/live$/.exec(url.pathname)
    const m = mm && meetings.get(decodeURIComponent(mm[1]))
    if (!mm || !m || !authed(req, url)) { socket.write(`HTTP/1.1 ${m ? 401 : 404} Not Found\r\nConnection: close\r\n\r\n`); return socket.destroy() }
    const accept = crypto.createHash('sha1').update(req.headers['sec-websocket-key'] + GUID).digest('base64')
    socket.write(`HTTP/1.1 101 Switching Protocols\r\nUpgrade: websocket\r\nConnection: Upgrade\r\nSec-WebSocket-Accept: ${accept}\r\n\r\n`)
    const conn = new WsConn(socket)
    wsConns.add(conn)
    const stats = (wsStats[m.id] ||= {})
    const tracks = new Map()
    conn.send({ type: 'ready', meeting_id: m.id, session_offset_ms: 0 })
    conn.onText = (raw) => {
      let msg
      try { msg = JSON.parse(raw) } catch { return conn.send({ type: 'error', code: 'bad_json', message: 'Invalid JSON.' }) }
      if (msg.type === 'track') {
        tracks.set(msg.track_id, msg)
        const st = (stats[msg.track_id] ||= { registrations: 0, frames: 0, bytes: 0, badFrames: 0, unknownTrack: 0, sampleRate: null, kind: null, speaker: null, label: null, samples: 0, ended: false })
        Object.assign(st, { registrations: st.registrations + 1, sampleRate: msg.sample_rate, kind: msg.kind, speaker: msg.speaker, label: msg.label, ended: false })
        if (!m.tracks.some((t) => t.id === msg.track_id)) m.tracks.push({ id: msg.track_id, kind: msg.kind, speaker: msg.speaker, label: msg.label, started_offset_ms: 0, segments: [{ file: `${msg.track_id}-0.opus`, start_offset_ms: 0 }] })
        if (m.status === 'scheduled') { m.status = 'live'; m.started_at = iso(); conn.send({ type: 'status', status: 'live', lag_ms: 0 }) }
      } else if (msg.type === 'track_end') { if (stats[msg.track_id]) stats[msg.track_id].ended = true }
      else if (msg.type === 'note') m.user_notes_md = msg.markdown || ''
      else if (msg.type === 'ping') conn.send({ type: 'pong' })
      else if (msg.type === 'stop') {
        conn.send({ type: 'status', status: 'processing', lag_ms: 0 }); setStatus(m, 'processing')
        setTimeout(() => { m.duration_ms = Math.max(...Object.values(stats).map((s) => s.samples / 16), 1000); setStatus(m, 'ready'); conn.send({ type: 'status', status: 'ready', lag_ms: 0 }); conn.close(1000) }, 2500)
      }
    }
    conn.onBinary = (buf) => {
      const n = buf[0]
      const id = buf.subarray(1, 1 + n).toString('utf8')
      const st = stats[id]
      if (!st || !tracks.has(id)) { (stats._unknown ||= { count: 0 }).count++; return }
      const pcm = buf.length - 1 - n
      if (n === 0 || pcm <= 0 || pcm % 2 !== 0 || pcm < 640 || pcm > 16000) { st.badFrames++; return }
      st.frames++; st.bytes += pcm; st.samples += pcm / 2
      // a partial line for every ~0.8 s of audio, the final segment for every ~1.6 s
      if (st.bytes - (st.partialAt || 0) >= 25600) {
        st.partialAt = st.bytes
        const t = tracks.get(id)
        conn.send({ type: 'partial', track_id: id, speaker: t.speaker, start_ms: Math.round(st.samples / 16 - 800), end_ms: Math.round(st.samples / 16), text: 'Working on the next' })
      }
      if (st.bytes - (st.emitted || 0) >= 51200) {
        st.emitted = st.bytes
        const t = tracks.get(id)
        const lines = t.kind === 'mic' ? LINES_ME : LINES_THEM
        const s = addSegment(m, id, t.speaker, lines[m.segments.length % lines.length], Math.round((st.samples / 16) - 1600))
        conn.send({ type: 'segment', segment: { ...apiSeg(s), track_id: id } })
      }
    }
    conn.onClose = () => wsConns.delete(conn)
  })

  await new Promise((r) => server.listen(port, '127.0.0.1', r))
  const actual = server.address().port
  return {
    url: `http://127.0.0.1:${actual}`, port: actual, password, wsStats, meetings: () => meetings,
    close: () => new Promise((r) => { clearInterval(liveTimer); for (const c of wsConns) c.socket.destroy(); for (const set of sse.values()) for (const x of set) x.end(); server.close(() => r()); server.closeAllConnections?.() }),
  }
}

class WsConn {
  constructor(socket) {
    this.socket = socket; this.buf = Buffer.alloc(0); this.frag = []; this.fragOp = 0
    socket.on('data', (d) => { this.buf = Buffer.concat([this.buf, d]); this.parse() })
    socket.on('close', () => this.onClose && this.onClose())
    socket.on('error', () => {})
  }
  parse() {
    for (;;) {
      const b = this.buf
      if (b.length < 2) return
      const fin = !!(b[0] & 0x80), op = b[0] & 0x0f, masked = !!(b[1] & 0x80)
      let len = b[1] & 0x7f, off = 2
      if (len === 126) { if (b.length < 4) return; len = b.readUInt16BE(2); off = 4 }
      else if (len === 127) { if (b.length < 10) return; len = Number(b.readBigUInt64BE(2)); off = 10 }
      if (b.length < off + (masked ? 4 : 0) + len) return
      let payload
      if (masked) { const mask = b.subarray(off, off + 4); off += 4; payload = Buffer.from(b.subarray(off, off + len)); for (let i = 0; i < len; i++) payload[i] ^= mask[i & 3] }
      else payload = b.subarray(off, off + len)
      this.buf = b.subarray(off + len)
      if (op === 8) { this.close(1000); return }
      if (op === 9) { this.frame(10, payload); continue }
      if (op === 10) continue
      if (op === 1 || op === 2) { this.fragOp = op; this.frag = [payload] } else if (op === 0) this.frag.push(payload)
      if (fin) {
        const full = Buffer.concat(this.frag); this.frag = []
        if (this.fragOp === 1) this.onText && this.onText(full.toString('utf8')); else this.onBinary && this.onBinary(full)
      }
    }
  }
  frame(op, payload) {
    if (this.socket.destroyed) return
    const n = payload.length
    const head = n < 126 ? Buffer.from([0x80 | op, n]) : n < 65536 ? Buffer.from([0x80 | op, 126, n >> 8, n & 255]) : (() => { const h = Buffer.alloc(10); h[0] = 0x80 | op; h[1] = 127; h.writeBigUInt64BE(BigInt(n), 2); return h })()
    this.socket.write(Buffer.concat([head, payload]))
  }
  send(obj) { this.frame(1, Buffer.from(JSON.stringify(obj))) }
  close(code = 1000) {
    if (this.closing) return
    this.closing = true
    const p = Buffer.alloc(2); p.writeUInt16BE(code); this.frame(8, p); setTimeout(() => this.socket.end(), 50)
  }
}

if (process.argv[1] && import.meta.url === pathToFileURL(process.argv[1]).href) {
  const i = process.argv.indexOf('--port')
  const port = i > 0 ? Number(process.argv[i + 1]) : 8099
  const mock = await startMock({ port })
  console.log(`Quill mock server on ${mock.url}  (password: ${mock.password})`)
}
