// Meeting page: notes with citations, a windowed transcript, synced audio, speakers, Ask Quill and actions.
import { api, listOf, eventsUrl, isMissing, isNoLlm } from '../api.js'
import { h, icon, fmtDate, fmtDuration, fmtClock, toast, copyText, saveBlob, slug, confirmDialog, menu, notice, tabList, getPref, fill, clear, debounce } from '../util.js'
import { mdElement } from '../md.js'
import { normalizeSegment } from '../components/transcriptList.js'
import { createTranscriptPanel } from '../components/transcriptPanel.js'
import { createPlayer } from '../components/player.js'
import { createChat } from '../components/chat.js'
import { createNotesArea, createNotesBox } from '../components/notesBox.js'
import { createDraftReview } from '../components/draftReview.js'
import { loadSegments } from '../segments.js'
import { createSpeakersPanel } from '../components/speakersPanel.js'
import { openShare, openFollowUp, openSend } from '../components/meetingDialogs.js'
import { actionList, addActionForm } from '../components/actionItems.js'
import { explainError, noLlm, empty, notAvailable } from '../components/states.js'
import { statusBadge, SOURCES, captureWarning } from './meetings.js'

const FORMATS = { md: 'Markdown', txt: 'Plain text', srt: 'SRT subtitles', vtt: 'WebVTT' }
const PANELS = [
  { id: 'notes', label: 'Notes', grp: 'a' }, { id: 'mine', label: 'My notes', grp: 'a' }, { id: 'actions', label: 'Actions', grp: 'a' },
  { id: 'transcript', label: 'Transcript', grp: 'b' }, { id: 'ask', label: 'Ask Quill', grp: 'b' }, { id: 'speakers', label: 'Speakers', grp: 'b' },
]
const wide = window.matchMedia('(min-width: 1000px)')

export function render(root, route, app) {
  root.classList.add('full')
  const id = route.parts[1]
  const enc = encodeURIComponent(id)
  let alive = true
  let published
  let m = null
  let tracks = new Map()
  let player = null
  let es = null
  let esRetry = null
  let pollTimer = null
  let botTimer = null
  let templates = []
  let firstLoad = true
  let lastStatus = null
  let highlights = []
  let follow = true
  let notesGenError = null
  let connectionNotice = null
  const draftPath = `/meetings/${enc}/notes/draft`
  // Fetch the two independent snapshots while building the panes. The draft
  // is still applied only after the meeting opens and the view is current.
  const meetingInfo = () => api.get(`/meetings/${enc}`, { query: { include: 'notes,tracks' } })
  const opening = meetingInfo()
  const initialDraft = api.get(draftPath).catch(() => null)
  const editor = createNotesArea('AI draft')
  const suggestion = h('input', { class: 'input', 'aria-label': 'Suggested title', maxlength: 200, autocomplete: 'off' })
  let draft = null
  let reviewedSpeakers
  let draftTimer = null
  let job = null
  let generating = false
  const progress = h('p', { role: 'status', 'aria-live': 'polite' })
  let notesBusy = false
  let draftRequest = 0
  const seekTo0 = route.query.t !== undefined ? Number(route.query.t) : null
  const sel = { a: 'notes', b: 'transcript', n: 'notes' }

  const nameOf = (s) => {
    const sp = s.speaker || 'Speaker'
    if (/^(me|them)$/i.test(sp)) {
      const t = tracks.get(s.track_id)
      if (t && t.label && !/^(me|them)$/i.test(t.label)) return t.label
      return /^me$/i.test(sp) ? (getPref('me', 'Me') || 'Me') : 'Them'
    }
    return sp
  }

  // ---------- structure
  const tp = createTranscriptPanel({ nameOf, onSeek: (seg) => { if (player) player.seek(seg.start_ms, true) } })
  const titleInput = h('input', { class: 'title-input', 'aria-label': 'Meeting title', maxlength: 200 })
  const metaline = h('div', { class: 'metaline' })
  const tools = h('div', { class: 'tools' })
  const banner = h('div', { 'aria-live': 'polite' })
  const capture = h('div', { 'aria-live': 'polite' })
  const aiHead = h('div', { class: 'pane-head' })
  const aiBody = h('div', { class: 'pane-body notes-body' })
  const notesBox = createNotesBox(id)
  const actionsBox = h('div', { class: 'pane-body' })
  const momentsBox = h('div', { class: 'moments' })
  const speakers = createSpeakersPanel({ meetingId: id, onRenamed: () => load({ keepNotes: true, transcript: true }), onReload: () => load({ keepNotes: true, transcript: true }) })
  const chat = createChat({ meetingId: id, history: true, onCite: (c) => seekTo(c.start_ms) })
  const playerSlot = h('div', { class: 'mplayer', hidden: true })

  const panels = {
    notes: h('section', { class: 'mpanel', 'aria-label': 'Notes' }, aiHead, aiBody),
    mine: h('section', { class: 'mpanel', 'aria-label': 'My notes' }, h('div', { class: 'pane-head' }, h('h2', null, 'My notes'), notesBox.state), notesBox.area),
    actions: h('section', { class: 'mpanel', 'aria-label': 'Action items' }, actionsBox),
    transcript: h('section', { class: 'mpanel tr-panel', 'aria-label': 'Transcript' }, momentsBox, tp.el),
    ask: h('section', { class: 'mpanel', 'aria-label': 'Ask Quill' }, chat.el),
    speakers: h('section', { class: 'mpanel', 'aria-label': 'Speakers' }, h('div', { class: 'pane-body' }, speakers.el)),
  }
  const strip = (grp, selected, onSelect, cls) => tabList({ label: `Meeting sections ${cls}`, cls, selected, onSelect, tabs: PANELS.filter((p) => !grp || p.grp === grp).map((p) => ({ id: p.id, label: p.label })) })
  const stripA = strip('a', 'notes', (p) => select(p), 'strip-a')
  const stripB = strip('b', 'transcript', (p) => select(p), 'strip-b')
  const stripN = strip(null, 'notes', (p) => select(p), 'strip-n')
  const colA = h('div', { class: 'mcol' }, stripA.el, ...PANELS.filter((p) => p.grp === 'a').map((p) => panels[p.id]))
  const colB = h('div', { class: 'mcol' }, stripB.el, ...PANELS.filter((p) => p.grp === 'b').map((p) => panels[p.id]))

  const phone = matchMedia('(max-width: 860px)')
  const draftName = h('h1', { class: 'trunc' })
  const draftTime = h('span', { class: 'small muted' })
  const rename = h('button', { type: 'button', class: 'btn ghost sm', onclick: () => {
    titleInput.hidden = false
    titleInput.select()
  } }, 'Rename meeting')
  const privateHeading = h('div', { class: 'draft-heading', hidden: true }, draftName, draftTime, rename)
  const meetingHead = h('div', { class: 'mhead' }, privateHeading, titleInput, metaline, tools)
  const extras = h('div', { class: 'review-tools' })
  root.append(h('div', { class: 'mpage' },
    meetingHead, banner, stripN.el,
    h('div', { class: 'mcols' }, colA, colB), playerSlot))

  // Move the actual controls, never clone a title, selector or edit buffer.
  function arrangeReview() {
    const section = aiBody.querySelector('.draft-review')
    const compact = section && phone.matches && !panels.notes.hidden
    panels.notes.classList.toggle('reading', !!compact)
    if (compact) {
      section.prepend(review.toolbar, privateHeading)
      extras.append(review.toggle, aiHead, meetingHead, stripN.el)
      review.body.prepend(review.undo, review.feedback)
    } else if (extras.contains(meetingHead)) {
      meetingHead.prepend(privateHeading)
      banner.before(meetingHead)
      banner.after(stripN.el)
      aiBody.before(aiHead)
      review.toolbar.append(review.undo, review.feedback)
      review.toolbar.querySelector('.review-next').after(review.toggle)
      review.body.prepend(review.toolbar)
    }
    showName()
  }
  phone.addEventListener('change', arrangeReview)

  function layout() {
    const w = wide.matches
    stripA.el.hidden = stripB.el.hidden = !w
    stripN.el.hidden = w
    for (const p of PANELS) panels[p.id].hidden = !(w ? sel[p.grp] === p.id : sel.n === p.id)
    colA.hidden = PANELS.filter((p) => p.grp === 'a').every((p) => panels[p.id].hidden)
    colB.hidden = PANELS.filter((p) => p.grp === 'b').every((p) => panels[p.id].hidden)
    stripA.mark(sel.a); stripB.mark(sel.b); stripN.mark(sel.n)
    arrangeReview()
  }
  function select(pid) {
    const p = PANELS.find((x) => x.id === pid)
    // Opening Notes after a panel refresh shows the current flags just like
    // opening the meeting. A background save while typing does not.
    if (pid === 'notes' && panels.notes.hidden && draft && !saving && !dirty()) {
      reviewedSpeakers = draft.speaker_version
    }
    sel[p.grp] = pid
    sel.n = pid
    layout()
  }
  wide.addEventListener('change', layout)
  layout()

  // Never seed the public rename field (or the tab title) with a private name.
  function showName() {
    const compact = panels.notes.classList.contains('reading')
    const proposed = draft && !draft.stale && !draft.keep_title && suggestion.value.trim()
    privateHeading.hidden = !draft || (!compact && !proposed)
    titleInput.hidden = !!proposed && !compact && document.activeElement !== titleInput
    rename.hidden = compact
    draftTime.hidden = !compact
    draftName.textContent = proposed || m?.title || ''
    draftTime.textContent = compact ? fmtDate(m.started_at || m.created_at) : ''
  }
  titleInput.addEventListener('blur', showName)
  titleInput.addEventListener('change', async () => {
    const t = titleInput.value.trim() || 'Untitled meeting'
    try {
      await api.patch(`/meetings/${enc}`, { title: t })
      if (!alive) return
      m.title = t
      if (draft) { draft.keep_title = true; paintAi() }
      app.setTitle(t)
      toast('Title saved', 'ok', 1800)
    } catch (e) { toast(e.message, 'error'); titleInput.value = m.title }
  })

  // ---------- loading
  async function load({ keepNotes = false, transcript = false, initial = false } = {}) {
    try {
      const res = await (initial ? opening : meetingInfo())
      if (!alive) return
      m = res
      tracks = new Map(listOf(res.tracks).map((t) => [t.id ?? t.track_id, t]))
      const first = firstLoad
      const statusChanged = lastStatus !== null && lastStatus !== m.status
      lastStatus = m.status
      paintHeader()
      if (!keepNotes) notesBox.set(m.user_notes_md)
      if (first || statusChanged) job = null
      if (first || statusChanged || transcript) loadDraft(true, initial ? initialDraft : null)
      if (!draft || !transcript) paintAi()
      if (first || statusChanged || transcript) {
        await loadTranscript()
        // Don't detach an open review (and lose focus) as its sources arrive.
        if (draft) {
          updateSave()
          paintAiHead()
        } else paintAi()
      }
      paintSpeakers()
      paintPlayer()
      if (first) {
        firstLoad = false
        select(m.ai_notes_md ? 'notes' : (m.status === 'live' ? 'transcript' : 'notes'))
        if (wide.matches && m.status === 'live') select('transcript')
        loadActions(); loadHighlights()
        if (seekTo0 !== null && !Number.isNaN(seekTo0)) requestAnimationFrame(() => seekTo(seekTo0, { play: false }))
      } else if (statusChanged) loadActions()
      syncEvents(); syncBot()
    } catch (e) {
      if (!alive || e.status === 401) return
      if (e.status === 404 && firstLoad) { fill(root, empty('Meeting not found', 'It may have been deleted.', { href: '#/meetings', label: 'Back to meetings' })); return }
      fill(banner, notice('error', e.message, ' ', h('button', { class: 'btn sm', type: 'button', onclick: () => load() }, 'Retry')))
    }
  }

  async function loadTranscript() {
    const all = await loadSegments(id, (page) => tp.list.setItems(page))
    if (!alive) return
    tp.list.setItems(all)
    const live = m.status === 'live'
    tp.list.setEmptyText(live ? 'Waiting for speech…' : m.status === 'processing' ? 'Transcribing…' : m.status === 'scheduled' ? 'The meeting has not started yet.' : 'No transcript yet.')
    tp.setNames(namesOf())
    tp.paintCount()
    if (live) tp.list.scrollToEnd()
  }

  const namesOf = () => [...new Set(tp.list.items.map(nameOf))]

  function paintHeader() {
    app.setTitle(m.title || 'Meeting')
    if (document.activeElement !== titleInput) titleInput.value = m.title || ''
    const attendees = listOf(m.attendees).map((a) => (typeof a === 'string' ? a : a.name || a.email)).filter(Boolean)
    fill(metaline, statusBadge(m.status), h('span', null, SOURCES[m.source] || m.source || ''), h('span', null, fmtDate(m.started_at || m.created_at)),
      m.status !== 'live' && m.duration_ms ? h('span', null, fmtDuration(m.duration_ms)) : null,
      attendees.length ? h('span', { class: 'trunc' }, `${attendees.slice(0, 3).join(', ')}${attendees.length > 3 ? ` +${attendees.length - 3}` : ''}`) : null)
    const live = m.status === 'live'
    const exportItems = Object.entries(FORMATS).map(([ext, label]) => ({ label: `Transcript, ${label} (.${ext})`, onclick: () => exportTranscript(ext) }))
    exportItems.push({ label: 'Notes (Markdown)', onclick: () => saveBlob(new Blob([m.ai_notes_md || ''], { type: 'text/markdown' }), `${slug(m.title)}-notes.md`) }, '-',
      { label: 'Copy transcript', onclick: async () => copyText(await api.get(`/meetings/${enc}/transcript`, { query: { format: 'txt' }, as: 'text' }), 'Transcript copied') },
      { label: 'Copy my notes', onclick: () => copyText(notesBox.area.value, 'Notes copied') },
      { label: 'Copy AI notes', onclick: () => copyText(m.ai_notes_md || '', 'AI notes copied') })
    fill(tools,
      live ? h('button', { class: 'btn', type: 'button', onclick: mark }, icon('flag'), h('span', { class: 'lbl' }, 'Mark moment')) : null,
      h('button', { class: 'btn', type: 'button', onclick: () => openShare(m) }, icon('share'), h('span', { class: 'lbl' }, 'Share')),
      h('button', { class: 'btn', type: 'button', disabled: m.status !== 'ready', onclick: () => openFollowUp(m) }, icon('mail'), h('span', { class: 'lbl' }, 'Follow-up')),
      h('button', { class: 'btn', type: 'button', disabled: !m.has_ai_notes && !m.ai_notes_md, onclick: () => openSend(m) }, icon('send'), h('span', { class: 'lbl' }, 'Send')),
      menu([icon('download'), h('span', { class: 'lbl' }, 'Export')], exportItems),
      menu(icon('more'), [{ label: 'Re-transcribe audio', onclick: retranscribe }, '-', { label: 'Delete meeting', danger: true, onclick: del }], { cls: 'btn icon-btn' }))
    clear(banner)
    for (const [id, label] of [[m.continued_from, 'Previous part of this call'], [m.continued_in, 'Next part of this call']]) {
      if (id) banner.append(h('a', { href: `#/meeting/${encodeURIComponent(id)}` }, label))
    }
    fill(capture, captureWarning(m) ? notice('warn', captureWarning(m)) : null)
    if (!draft) banner.append(capture)
    if (m.status === 'processing') banner.append(notice('info', h('span', { class: 'spinner' }), ' Transcribing. This page updates by itself when it is done.'))
    else if (m.status === 'failed') banner.append(notice('error', h('strong', null, 'Processing failed. '), m.error || 'Unknown error.', ' ', h('button', { class: 'btn sm', type: 'button', onclick: retranscribe }, 'Try again')))
    else if (live) {
      const room = getPref(`room.${id}`, '')
      banner.append(notice('info', h('span', { class: 'dot pulse', style: 'color:var(--live)' }), ' Live. The transcript grows as people speak.', ' ',
        room ? h('a', { class: 'btn sm', href: room }, 'Open room') : null, ' ',
        h('button', { class: 'btn sm', type: 'button', onclick: () => endLive(m.source === 'bot' ? `/bot/${enc}/leave` : `/meetings/${enc}/stop`) }, m.source === 'bot' ? 'Make bot leave' : 'Stop meeting')))
    }
    if (m.source === 'bot' && ['scheduled', 'live'].includes(m.status)) banner.append(botBox)
  }
  const botBox = h('div', { class: 'card', 'aria-live': 'polite' })

  async function endLive(path) {
    if (!await confirmDialog({ title: 'End this meeting?', body: 'The meeting ends and the transcript is finalised.', confirm: 'End meeting', danger: true })) return
    try { await api.post(path); load({ keepNotes: true }) } catch (e) { toast(e.message, 'error') }
  }

  async function pollBot() {
    try {
      const b = listOf(await api.get('/bot'), 'bots').find((x) => (x.meeting_id || x.id) === id)
      const state = b ? (b.state || b.status || 'starting') : null
      fill(botBox, h('div', { class: 'row' }, h('strong', null, 'Notetaker bot'), state ? h('span', { class: `badge ${state}` }, state) : h('span', { class: 'muted' }, 'waiting to start'),
        b && b.paused ? h('span', { class: 'chip warn' }, 'paused') : null, b && b.error ? h('span', { class: 'muted' }, b.error) : null,
        state === 'lobby' ? h('span', { class: 'muted' }, 'Admit the notetaker from the Jitsi lobby.') : null))
    } catch { /* keep the last state */ }
  }
  function syncBot() {
    clearInterval(botTimer)
    botTimer = null
    if (m && m.source === 'bot' && ['scheduled', 'live'].includes(m.status)) { pollBot(); botTimer = setInterval(pollBot, 3000) }
  }

  // ---------- live events
  function syncEvents() {
    clearInterval(pollTimer)
    if (m && ['processing', 'scheduled'].includes(m.status)) pollTimer = setInterval(() => load({ keepNotes: true }), 5000)
    const needs = m && ['live', 'processing', 'scheduled'].includes(m.status)
    if (needs && !es) openEvents()
    else if (!needs && es) closeEvents()
  }
  function openEvents() {
    const last = Math.max(0, ...tp.list.items.map((s) => s.seq))
    es = new EventSource(eventsUrl(id, tp.list.items.length ? last : undefined), { withCredentials: true })
    const on = (name, fn) => es.addEventListener(name, (e) => { let d; try { d = JSON.parse(e.data) } catch { return } fn(d) })
    on('segment', (d) => { const s = normalizeSegment(d.segment || d); tp.list.upsert(s); tp.setNames(namesOf()); tp.paintCount(); paintSpeakers() })
    on('partial', (d) => tp.list.setPartial(d.track_id, d))
    on('highlight', (d) => { if (d.highlight && !highlights.some((x) => x.id === d.highlight.id)) { highlights.push(d.highlight); paintMoments() } })
    on('status', (d) => { const st = d.status || (d.meeting && d.meeting.status); if (st && m && st !== m.status) load({ keepNotes: true }) })
    on('notes', () => { load({ keepNotes: true }); loadActions() })
    es.onerror = () => { clearTimeout(esRetry); esRetry = setTimeout(() => { if (alive) load({ keepNotes: true }) }, 3000) }
  }
  function closeEvents() { if (es) es.close(); es = null; clearTimeout(esRetry) }

  // ---------- audio
  function paintPlayer() {
    if (m.status !== 'ready' && player) { player.destroy(); player = null; tp.list.setSeekEnabled(false) }
    const canPlay = m.status === 'ready' && tracks.size > 0 && m.has_audio !== false
    playerSlot.hidden = !canPlay
    if (!canPlay || player) return
    const lastEnd = Math.max(0, ...tp.list.items.map((s) => s.end_ms))
    player = createPlayer({ meetingId: id, tracks: [...tracks.values()], durationMs: Math.max(m.duration_ms || 0, lastEnd), onTime: (ms) => {
      const s = tp.list.segmentAt(ms)
      tp.list.setActive(s ? s.seq : -1, follow)
    } })
    fill(playerSlot, player.el, h('label', { class: 'switch follow' }, h('input', { type: 'checkbox', checked: follow, onchange: (e) => { follow = e.target.checked } }), h('span', { class: 'small' }, 'Follow')))
    playerSlot.hidden = false
    tp.list.setSeekEnabled(true)
  }

  function seekTo(ms, { play = true } = {}) {
    if (sel.b !== 'transcript' || (!wide.matches && sel.n !== 'transcript')) select('transcript')
    tp.list.scrollToMs(ms)
    if (player) player.seek(ms, play)
  }

  // ---------- notes
  const saveState = h('div', { class: 'small muted', 'aria-live': 'polite' })
  const save = h('button', { class: 'btn primary', type: 'button', onclick: () => changeDraft('publish') }, 'Save reviewed notes')
  const review = createDraftReview({ editor, save, saveState, nameOf, segments: () => tp.list.items,
    more: (version, offset) => api.post(`${draftPath}/left-out`, { version, offset }),
    showTools: () => { extras.scrollIntoView({ block: 'start' }); review.toggle.focus({ preventScroll: true }) },
    audio: () => m.has_audio && m.status === 'ready', play: ms => player?.seek(ms, true), flush: flushDraft })
  const sel2 = h('select', { class: 'select', 'aria-label': 'Notes template' })
  const autosave = debounce(flushDraft, 800)
  let saving = null
  let saveError = null
  let retryOnline = false
  const dirty = () => draft && editor.value.trim() && (review.dirty || editor.value !== draft.markdown || suggestion.value !== (draft.title || ''))
  const reviewBody = () => ({ version: draft.version, markdown: editor.value, title: suggestion.value })

  function updateSave() {
    if (!draft) return
    showName()
    editor.readOnly = notesBusy || draft.stale
    review.update(draft)
    suggestion.readOnly = editor.readOnly || !!draft.keep_title
    save.disabled = editor.readOnly || !editor.value.trim()
    if (saveError) fill(saveState, saveError)
    else if (!editor.value.trim()) saveState.textContent = 'Empty edit not saved. The last draft is kept.'
    else if (saving) saveState.textContent = 'Saving private draft…'
    else if (dirty()) saveState.textContent = 'Unsaved draft edits'
    else saveState.textContent = 'Draft saved · not published'
  }

  function failedSave(e) {
    retryOnline = e.code === 'network'
    const conflict = e.code === 'notes_conflict'
    if (conflict) draft.stale = true
    const help = conflict ? 'Then check the latest draft.' : e.status === 401 ? 'Sign in in another tab, then retry.' : 'Check your connection and retry.'
    saveError = notice('error', `Your edits are not saved. Copy them somewhere private before you reload. ${help} `,
      h('button', { class: 'btn sm', type: 'button', onclick: review.selectText }, 'Select my edits'),
      !conflict && h('button', { class: 'btn sm', type: 'button', onclick: flushDraft }, 'Retry draft save'))
  }

  // Never write two versions at once. An acknowledgement advances the version,
  // not the textarea: the reviewer may already have typed the next correction.
  async function saveEdits(beforeReview = false) {
    try {
      while (dirty() && (!notesBusy || beforeReview) && !draft.stale) {
        const sent = review.checked
        const body = reviewBody()
        // A text edit should not send old check keys back over a rename.
        if (review.dirty) body.checked = sent
        // Refresh the whole open list in checker order, including any promoted items.
        if (draft.left_out?.length > 12) body.left_out_limit = draft.left_out.length
        try {
          draft = await api.patch(draftPath, body, { quiet401: true, keepalive: true })
        } catch (err) {
          if (err.code !== 'notes_conflict' || !retryOnline) throw err
          // The write may have committed before its reply was lost. Compare
          // with the submitted snapshot, not edits typed during this request.
          const { draft: current } = await api.get(draftPath, { quiet401: true })
          if (!current || current.stale || current.markdown !== body.markdown || (current.title || '') !== body.title) throw err
          draft = current
        }
        review.saved(draft, sent)
        retryOnline = false
        if (connectionNotice && connectionNotice === notesGenError) {
          connectionNotice.remove()
          notesGenError = connectionNotice = null
        }
      }
    } catch (e) {
      autosave.cancel()
      failedSave(e)
    } finally {
      saving = null
      updateSave()
    }
  }

  function flushDraft() {
    autosave.cancel()
    if (saving || notesBusy || !dirty() || draft.stale) return saving
    saveError = null
    saving = saveEdits()
    updateSave()
    return saving
  }

  // Retry private edits only, never a failed publish or discard. The PATCH
  // still carries the version the reviewer saw before going offline.
  async function backOnline() {
    if (saving) await saving
    if (alive && (!saveError || retryOnline)) flushDraft()
  }
  window.addEventListener('online', backOnline)
  suggestion.oninput = editor.oninput = () => { saveError = null; updateSave(); autosave() }
  app.beforeLeave = async () => {
    if (saveError && dirty()) return confirmDialog({ title: 'Leave without saving?',
      body: 'Your edits are not saved. Copy them somewhere private before you leave.', confirm: 'Leave without saving', danger: true })
    await flushDraft()
    if (!dirty()) return true
    select('notes')
    saveState.scrollIntoView({ block: 'nearest' })
    return false
  }
  function saveWhenHidden() { if (document.hidden) flushDraft() }
  function warnBeforeLosingEdits(event) {
    if (!dirty() && !saving) return
    flushDraft()
    event.preventDefault()
    event.returnValue = true
  }
  document.addEventListener('visibilitychange', saveWhenHidden)
  window.addEventListener('pagehide', flushDraft)
  window.addEventListener('beforeunload', warnBeforeLosingEdits)

  function statusText() {
    if (!job) return 'Checking for a draft…'
    if (job.state === 'waiting') return 'Waiting for the transcript and speaker names.'
    if (job.state === 'writing') {
      const seconds = job.remaining_seconds
      const eta = seconds > 0 ? `, about ${seconds < 60 ? `${seconds} s` : `${Math.ceil(seconds / 60)} min`} left` : ''
      const part = job.parts > 1 ? `, part ${job.part} of ${job.parts}` : ''
      return `Writing notes${part}${eta}`
    }
    if (job.state === 'failed') {
      if (job.reason === 'interrupted') return 'Writing notes was interrupted. Try again.'
      if (/too long|too large|too big/i.test(job.reason)) return 'The text was too long for the notes model.'
      if (/changed|save|storage/i.test(job.reason)) return 'Quill could not save this draft. Try again.'
      return 'The notes model did not answer. Try again.'
    }
    if (job.state === 'too_short') return 'This call was too short for notes. The transcript is saved.'
    return generating ? 'Waiting for notes…' : ''
  }

  function pollDraft(delay = 1000) {
    clearTimeout(draftTimer)
    draftTimer = setTimeout(loadDraft, delay)
  }

  async function loadDraft(refresh = false, pending = null) {
    if (!alive || (!generating && (notesBusy || (draft && !refresh)))) return
    const request = ++draftRequest
    try {
      if (saving) await saving
      const res = (pending && await pending) || await api.get(draftPath)
      if (!alive || request !== draftRequest) return
      const last = job?.state
      job = res
      // A speaker edit can change the review, not the person's text. Never
      // replace a local edit or adopt another tab's changes as our own.
      if (draft && !generating) {
        if (!res.draft || saving || dirty() || saveError || draft.edit_version !== res.draft.edit_version) return
        if (draft.version === res.draft.version && draft.stale === res.draft.stale) return
        draft = res.draft
        review.saved(draft, review.checked)
        if (draft.stale) paintAi()
        else updateSave()
        return
      }
      if (res.draft && !generating) {
        draft = res.draft
        reviewedSpeakers = draft.speaker_version
        editor.value = draft.markdown
        suggestion.value = draft.title || ''
        paintAi()
      } else {
        // Starting the next part only changes the status line.
        if (last === res.state || generating || (last === 'waiting' && res.state === 'writing')) progress.textContent = statusText()
        else paintAi()
        if (generating || ['waiting', 'writing'].includes(res.state)) pollDraft()
      }
    } catch (e) {
      if (alive && request === draftRequest && e.status !== 401) {
        progress.textContent = 'Could not check the draft. Trying again…'
        pollDraft(3000)
      }
    }
  }

  function paintAiHead() {
    const ready = m.status === 'ready'
    const hasNotes = !!(m.ai_notes_md && m.ai_notes_md.trim())
    if (!sel2.length && templates.length) fill(sel2, templates.map(t => h('option', { value: t.id }, t.name)))
    const btn = h('button', { class: `btn ${hasNotes || draft ? '' : 'primary'}`, type: 'button',
      disabled: notesBusy || !ready || !templates.length || !tp.list.items.length, onclick: () => changeDraft('generate', sel2.value) },
    icon('sparkle'), notesBusy ? 'Working…' : draft ? 'Replace draft' : job?.state === 'failed' ? 'Try again' : hasNotes ? 'Regenerate' : 'Generate notes')
    const statusOnly = !ready || generating || (!draft && (!job || ['waiting', 'writing', 'too_short'].includes(job.state)))
    fill(aiHead, h('h2', null, 'Notes'), h('span', { class: 'grow' }))
    if (!statusOnly) {
      if (templates.length) aiHead.append(sel2)
      aiHead.append(btn)
      if (hasNotes) aiHead.append(h('button', { class: 'btn ghost sm icon-btn', type: 'button', title: 'Copy notes', 'aria-label': 'Copy notes', onclick: () => copyText(m.ai_notes_md, 'Notes copied') }, icon('copy')))
    }
    return { ready, hasNotes, statusOnly }
  }

  function paintAi() {
    const { ready, hasNotes, statusOnly } = paintAiHead()
    fill(aiBody, notesGenError || '')
    progress.textContent = !ready && job?.state !== 'waiting' ? 'Notes come after the transcript.' : statusText()
    if (!notesGenError && (generating || !draft || job?.state === 'failed')) aiBody.append(progress)
    if (!draft) banner.prepend(capture)
    if (draft) {
      updateSave()
      aiBody.append(h('section', { class: 'stack draft-review' },
        captureWarning(m) ? capture : null,
        review.header,
        draft.title || suggestion.value ? h('label', null, draft.keep_title ? 'Suggested title (your title stays)' : 'Suggested title', suggestion) : null,
        draft.stale ? notice('warn', 'This draft is out of date. Copy your edits before you replace it. ',
          h('button', { class: 'btn sm', type: 'button', onclick: review.selectText }, 'Select my edits'))
          : null,
        review.body,
        extras,
        h('span', { class: 'small' }, 'Saving publishes these notes to active destinations and share links. It also updates Actions.'),
        h('div', { class: 'row' }, save, h('button', { class: 'btn', type: 'button', disabled: notesBusy, onclick: () => changeDraft('discard') }, 'Discard draft'))))
    }
    arrangeReview()
    if (hasNotes) aiBody.append(h('h3', null, 'Published notes ', m.ai_notes_source ? h('span', { class: 'chip' }, `by ${m.ai_notes_source}`) : null),
      mdElement(m.ai_notes_md, { onCite: (ms) => seekTo(ms) }))
    else if (!draft && !notesGenError && !statusOnly && job?.state === 'none') {
      aiBody.append(empty('Make a private draft', 'Pick a template and choose Generate notes.'))
    }
  }

  async function publishReviewed() {
    // A name decision can arrive in a panel refresh, a PATCH reply, or only
    // when the server rejects publication. Never retry a publish on its own.
    if (reviewedSpeakers === draft.speaker_version) {
      try {
        await api.post(`${draftPath}/publish`, reviewBody(), { quiet401: true })
        return true
      } catch (err) {
        if (err.code !== 'notes_conflict') throw err
        const { draft: current } = await api.get(draftPath, { quiet401: true })
        if (!current || current.stale || current.edit_version !== draft.edit_version ||
            current.speaker_version === reviewedSpeakers) throw err
        if (!dirty()) {
          draft = current
          review.saved(draft, review.checked)
        }
      }
    }
    if (dirty()) {
      saveError = null
      await saveEdits(true)
    }
    if (!saveError) {
      reviewedSpeakers = draft.speaker_version
      notesGenError = notice('warn', 'A speaker name changed, so check the flags before saving again.')
    }
    return false
  }

  async function changeDraft(action, template) {
    if (notesBusy) return
    if (draft && action !== 'publish') {
      const label = action === 'discard' ? 'Discard draft' : 'Replace draft'
      if (!await confirmDialog({ title: `${label}?`, body: 'You will lose the current draft and your edits. Published notes will not change.', confirm: label, danger: true })) return
    }
    autosave.cancel()
    ++draftRequest
    notesBusy = true
    generating = action === 'generate'
    if (generating) { job = null; pollDraft(300) }
    notesGenError = null
    paintAi()
    try {
      // Finish an earlier PATCH before using its new version. A queued edit
      // needs no extra write: publish takes the text on screen directly.
      if (saving) {
        await saving
        if (saveError) return
      }
      const version = draft?.version
      if (action === 'generate') {
        draft = await api.post(`/meetings/${enc}/notes/generate`, { template_id: template || undefined, version }, { quiet401: !!draft })
        reviewedSpeakers = draft.speaker_version
        editor.value = draft.markdown
        suggestion.value = draft.title || ''
      } else {
        if (action === 'publish') {
          if (!await publishReviewed()) return
          if (alive) {
            published?.remove()
            published = toast('Reviewed notes published', 'ok')
            await load({ keepNotes: true })
            loadActions()
          }
        } else await api.del(draftPath, { query: { version }, quiet401: true })
        draft = null
        editor.value = ''
      }
      saveError = null
      job = { state: 'none' }
    } catch (e) {
      if (draft && e.code === 'notes_conflict') {
        failedSave(e)
      } else if (generating && !draft && !isNoLlm(e)) {
        job = { state: 'failed' }
        pollDraft(100)
      } else {
        notesGenError = isNoLlm(e) ? noLlm('Notes need a language model.') : explainError(e, { feature: 'Notes' })
        connectionNotice = e.code === 'network' ? notesGenError : null
        if (dirty()) autosave()
      }
    } finally {
      ++draftRequest
      generating = false
      notesBusy = false
      if (alive) {
        paintAi()
        const error = saveError || notesGenError
        error?.scrollIntoView({ block: 'nearest' })
      }
    }
  }

  // ---------- actions and moments
  async function loadActions() {
    try {
      const res = await api.get('/actions', { query: { meeting_id: id, limit: 100 } })
      if (!alive) return
      const items = listOf(res, 'actions')
      stripA.setCount('actions', items.filter((i) => !i.done).length); stripN.setCount('actions', items.filter((i) => !i.done).length)
      fill(actionsBox, 
        addActionForm({ meetingId: id, onAdded: loadActions }),
        items.length ? actionList(items, { showMeeting: false, myName: getPref('me', 'Me'), onChange: () => { const open = items.filter((i) => !i.done).length; stripA.setCount('actions', open); stripN.setCount('actions', open) }, onRemove: loadActions })
          : empty('No action items', 'Items from the notes appear here. You can add your own above.'))
    } catch (e) { fill(actionsBox, isMissing(e) ? notAvailable('Action items') : explainError(e, { retry: loadActions })) }
  }

  async function loadHighlights() {
    try { highlights = listOf(await api.get(`/meetings/${enc}/highlights`), 'highlights'); paintMoments() } catch { highlights = [] }
  }
  function paintMoments() {
    tp.list.setHighlights(highlights)
    if (!highlights.length) { clear(momentsBox); return }
    fill(momentsBox, h('details', { class: 'moments-box', open: highlights.length < 4 }, h('summary', null, icon('flag'), ` ${highlights.length} marked moment${highlights.length > 1 ? 's' : ''}`),
      h('ul', null, highlights.map((x) => h('li', null,
        h('button', { class: 'cite', type: 'button', onclick: () => seekTo(x.at_ms) }, fmtClock(x.at_ms)), h('span', { class: 'grow' }, x.text || 'Marked moment'),
        h('button', { class: 'btn ghost icon-btn sm', type: 'button', 'aria-label': `Remove moment at ${fmtClock(x.at_ms)}`, onclick: async () => {
          try { await api.del(`/meetings/${enc}/highlights/${encodeURIComponent(x.id)}`); highlights = highlights.filter((y) => y.id !== x.id); paintMoments() } catch (e) { toast(e.message, 'error') }
        } }, icon('x')))))))
  }
  async function mark() {
    try { const hl = await api.post(`/meetings/${enc}/highlights`, {}); if (!highlights.some((x) => x.id === hl.id)) highlights.push(hl); paintMoments(); toast('Moment marked', 'ok', 1500) } catch (e) { toast(isMissing(e) ? 'Marked moments are not available on this server yet.' : e.message, 'error') }
  }

  // ---------- speakers
  function paintSpeakers() {
    const items = tp.list.items
    const rows = new Map()
    const stats = Array.isArray(m.speaker_stats) ? m.speaker_stats : null
    if (stats) for (const st of stats) rows.set(st.speaker, { raw: st.speaker, name: nameOf({ speaker: st.speaker }), talk_ms: st.talk_ms || 0, segments: st.segments || 0, voice_id: st.voice_id })
    else for (const s of items) { const r = rows.get(s.speaker) || { raw: s.speaker, name: nameOf(s), talk_ms: 0, segments: 0, voice_id: null }; r.talk_ms += s.end_ms - s.start_ms; r.segments += 1; rows.set(s.speaker, r) }
    speakers.paint([...rows.values()].sort((a, b) => b.talk_ms - a.talk_ms), { live: m.status === 'live' })
    stripB.setCount('speakers', rows.size); stripN.setCount('speakers', rows.size)
  }

  // ---------- actions
  async function exportTranscript(ext) {
    try { saveBlob(await api.get(`/meetings/${enc}/transcript`, { query: { format: ext }, as: 'blob' }), `${slug(m.title)}.${ext}`) } catch (e) { toast(e.message, 'error') }
  }
  async function retranscribe() {
    if (!await confirmDialog({ title: 'Re-transcribe this meeting?', body: 'The stored audio is transcribed again and the current transcript is replaced.', confirm: 'Re-transcribe' })) return
    try { await api.post(`/meetings/${enc}/retranscribe`); toast('Re-transcription queued', 'ok'); load({ keepNotes: true }) } catch (e) { toast(e.message, 'error') }
  }
  async function del() {
    if (!await confirmDialog({ title: 'Delete this meeting?', body: 'The transcript, notes and audio are removed from the server. This cannot be undone.', confirm: 'Delete', danger: true })) return
    try { await api.del(`/meetings/${enc}`); toast('Meeting deleted', 'ok'); location.hash = '#/meetings' } catch (e) { toast(e.message, 'error') }
  }

  app.setKeys({
    k: () => player && player.toggle(), j: () => player && player.skip(-10), l: () => player && player.skip(10),
    f: () => { select('transcript'); tp.search.focus() }, a: () => { select('ask'); chat.focus() },
  })

  load({ initial: true })
  api.get('/templates').then((r) => { templates = listOf(r, 'templates'); if (m) paintAiHead() }).catch(() => {})

  return () => {
    alive = false
    phone.removeEventListener('change', arrangeReview)
    published?.remove()
    autosave.cancel()
    document.removeEventListener('visibilitychange', saveWhenHidden)
    window.removeEventListener('pagehide', flushDraft)
    window.removeEventListener('online', backOnline)
    window.removeEventListener('beforeunload', warnBeforeLosingEdits)
    closeEvents()
    clearInterval(botTimer); clearInterval(pollTimer)
    clearTimeout(draftTimer)
    notesBox.flush()
    tp.destroy(); chat.destroy()
    if (player) player.destroy()
    wide.removeEventListener('change', layout)
  }
}
