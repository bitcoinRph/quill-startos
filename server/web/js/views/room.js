// Meeting room: the Jitsi call (IFrame API, loaded from the user's own Jitsi server) beside the live transcript and notes.
import { api, listOf, eventsUrl, isMissing } from '../api.js'
import { h, icon, toast, copyText, confirmDialog, tabList, getPref, busy, fill, clear } from '../util.js'
import { createTranscriptList, normalizeSegment } from '../components/transcriptList.js'
import { createNotesBox } from '../components/notesBox.js'
import { createChat } from '../components/chat.js'
import { loadSegments } from '../segments.js'
import { notAvailable, skeleton } from '../components/states.js'
import { roomHash, rememberRoom } from '../flows.js'

const wide = window.matchMedia('(min-width: 1000px)')

function loadJitsiApi(domain) {
  if (window.JitsiMeetExternalAPI && window.__jitsiDomain === domain) return Promise.resolve()
  return new Promise((resolve, reject) => {
    const s = document.createElement('script')
    s.src = `https://${domain}/external_api.js`
    s.async = true
    s.onload = () => { window.__jitsiDomain = domain; resolve() }
    s.onerror = () => { s.remove(); reject(new Error(`Could not load the Jitsi API from ${domain}.`)) }
    document.head.append(s)
  })
}

export function render(root, route, app) {
  root.classList.add('full')
  const [, domain, room] = route.parts
  let meetingId = route.query.m || null
  let alive = true
  let jitsi = null
  let es = null
  let botTimer = null
  let paused = false
  let rejoining = false
  let ended = false
  const inviteUrl = `https://${domain}/${encodeURIComponent(room)}`
  app.setTitle(`Room ${room}`)

  const callEl = h('div', { class: 'room-call', 'aria-label': 'Video call' })
  const statusLine = h('div', { class: 'room-status small', 'aria-live': 'polite' })
  const transcript = createTranscriptList({ nameOf: (s) => s.speaker || 'Speaker', emptyText: 'Waiting for speech…' })
  const notes = createNotesBox(() => meetingId)
  const notesWrap = h('div', { class: 'room-notes' }, h('div', { class: 'pane-head' }, h('h2', null, 'My notes'), notes.state), notes.area)
  const trWrap = h('div', { class: 'room-tr' }, h('div', { class: 'pane-head' }, h('h2', null, 'Live transcript')), transcript.el)
  const btn = (label, ic, fn, cls = '') => h('button', { class: `btn ${cls}`, type: 'button', onclick: fn }, icon(ic), h('span', { class: 'lbl' }, label))
  const markBtn = btn('Mark moment', 'flag', () => mark())
  const pauseBtn = btn('Pause', 'pause', () => togglePause())
  const stopBtn = btn('Stop', 'stop', () => stop(), 'danger')
  const askBtn = btn('Ask Quill', 'ask', () => { drawer.showModal(); chat && chat.focus() })
  const botBar = h('div', { class: 'room-bot', 'aria-live': 'polite' })
  const controls = h('div', { class: 'room-controls' }, markBtn, pauseBtn, stopBtn, askBtn)

  let chat = null
  const drawer = h('dialog', { class: 'drawer', 'aria-label': 'Ask Quill' })
  function buildChat() {
    chat = createChat({ meetingId, history: true, placeholder: 'Ask about this meeting so far', onCite: (c) => { drawer.close(); transcript.scrollToMs(c.start_ms) } })
    fill(drawer, h('div', { class: 'dlg-head', style: 'padding:14px 16px 0' }, h('h2', null, 'Ask Quill'), h('button', { class: 'btn ghost icon-btn sm', type: 'button', 'aria-label': 'Close', onclick: () => drawer.close() }, icon('x'))), chat.el)
  }
  drawer.addEventListener('click', (e) => { if (e.target === drawer) drawer.close() })

  const tabs = tabList({ label: 'Room sections', selected: 'call', tabs: [{ id: 'call', label: 'Call' }, { id: 'transcript', label: 'Transcript' }, { id: 'notes', label: 'Notes' }], cls: 'room-tabs',
    onSelect: (id) => { sel = id; layout() } })
  let sel = 'call'
  function layout() {
    const w = wide.matches
    tabs.el.hidden = w
    callEl.hidden = !w && sel !== 'call'
    trWrap.hidden = !w && sel !== 'transcript'
    notesWrap.hidden = !w && sel !== 'notes'
    side.hidden = !w && sel === 'call'
    tabs.mark(sel)
  }
  wide.addEventListener('change', layout)

  const invite = h('div', { class: 'room-invite' }, h('span', { class: 'small muted' }, 'Invite link'), h('code', { class: 'trunc', title: inviteUrl }, inviteUrl),
    h('button', { class: 'btn sm', type: 'button', onclick: () => copyText(inviteUrl, 'Invite link copied') }, icon('copy'), 'Copy'))
  const side = h('div', { class: 'room-side' }, trWrap, notesWrap)
  root.append(h('div', { class: 'room' },
    h('div', { class: 'room-bar' }, h('div', { class: 'grow' }, h('h1', { class: 'room-title trunc' }, `Room ${room}`), statusLine), controls),
    botBar, tabs.el,
    h('div', { class: 'room-main' }, h('div', { class: 'room-left' }, invite, callEl), side)), drawer)
  layout()

  // ---------- the call
  async function startCall() {
    fill(callEl, skeleton(3))
    let info
    try { info = await api.get('/jitsi') } catch (e) {
      fill(callEl, isMissing(e) ? notAvailable('Meeting rooms') : h('p', { class: 'muted pad' }, e.message))
      return
    }
    if (!alive) return
    if (!info.enabled || !(info.domains || []).includes(domain)) {
      fill(callEl, h('div', { class: 'empty' }, h('h2', null, 'This Jitsi server is not allowed'),
        h('p', null, `Quill only opens rooms on the Jitsi servers you list in StartOS, so ${domain} cannot be embedded.`), h('p', { class: 'small' }, `Allowed: ${(info.domains || []).join(', ') || 'none'}. Set them with the StartOS action Configure Jitsi.`)))
      return
    }
    try { await loadJitsiApi(domain) } catch (e) {
      fill(callEl, h('div', { class: 'empty' }, h('h2', null, 'The call could not load'), h('p', null, e.message), h('p', { class: 'small' }, 'Check that the Jitsi server is reachable from this device.'), h('div', { class: 'row' }, h('a', { class: 'btn primary', href: inviteUrl, target: '_blank', rel: 'noopener noreferrer' }, 'Open the room in a new tab'))))
      return
    }
    if (!alive) return
    clear(callEl)
    jitsi = new window.JitsiMeetExternalAPI(domain, { roomName: room, parentNode: callEl, width: '100%', height: '100%', userInfo: { displayName: getPref('me', 'Me') || 'Me' } })
    jitsi.addListener('readyToClose', () => { statusLine.textContent = 'You left the call.' })
  }

  // ---------- the notetaker and the meeting
  async function sendBot() {
    try {
      const m = await api.post('/bot/join', { url: inviteUrl })
      meetingId = m.meeting_id || m.id
      const hash = roomHash(domain, room, meetingId)
      rememberRoom(meetingId, hash)
      history.replaceState(null, '', hash)
      attach()
    } catch (e) { toast(e.message, 'error') }
  }

  function paintBot(state) {
    if (!meetingId) {
      fill(botBar, h('div', { class: 'notice warn' }, icon('warn'), h('div', { class: 'grow' }, 'The notetaker is not in this room, so nothing is transcribed.'),
        h('button', { class: 'btn sm primary', type: 'button', onclick: (e) => { busy(e.currentTarget, true, 'Sending'); sendBot() } }, 'Send the notetaker')))
      return
    }
    // While the bot rejoins after losing the call its state is still `joined`, but nothing is recorded.
    const listening = state === 'joined' && !rejoining
    const label = ended ? 'Meeting ended' : paused ? 'Paused' : state === 'lobby' ? 'Waiting in the lobby: admit the notetaker' : listening ? 'Notetaker is listening' : state === 'joined' ? 'Notetaker lost the call and is rejoining: this part is not recorded' : state ? `Notetaker: ${state}` : 'Notetaker is starting'
    fill(statusLine, h('span', { class: `dot${listening && !paused && !ended ? ' pulse' : ''}`, style: `color:var(${ended ? '--faint' : paused ? '--warn' : listening ? '--live' : '--warn'})` }), ` ${label}`)
    fill(botBar, ended ? h('div', { class: 'notice ok' }, icon('info'), h('div', { class: 'grow' }, 'The meeting ended. Notes are on the way.'), h('a', { class: 'btn sm primary', href: `#/meeting/${encodeURIComponent(meetingId)}` }, 'Open meeting')) : '')
  }

  async function pollBot() {
    if (!meetingId) return
    try {
      const b = listOf(await api.get('/bot'), 'bots').find((x) => (x.meeting_id || x.id) === meetingId)
      if (!alive) return
      paused = !!(b && b.paused)
      rejoining = !!(b && b.reconnecting)
      fill(pauseBtn, icon(paused ? 'play' : 'pause'), h('span', { class: 'lbl' }, paused ? 'Resume' : 'Pause'))
      const state = b ? (b.state || b.status) : null
      if (!b && !ended) { /* the bot is gone: the meeting status event reports why */ }
      paintBot(state)
    } catch { /* keep the last state */ }
  }

  async function mark() {
    if (!meetingId) return toast('Send the notetaker first, so there is a meeting to mark.', 'error')
    try { await api.post(`/meetings/${encodeURIComponent(meetingId)}/highlights`, {}); toast('Moment marked', 'ok', 1500) } catch (e) { toast(isMissing(e) ? 'Marked moments are not available on this server yet.' : e.message, 'error') }
  }

  async function togglePause() {
    if (!meetingId) return toast('Send the notetaker first.', 'error')
    try { await api.post(`/bot/${encodeURIComponent(meetingId)}/${paused ? 'resume' : 'pause'}`); pollBot() } catch (e) { toast(isMissing(e) ? 'Pause is not available on this server yet.' : e.message, 'error') }
  }

  async function stop() {
    if (!meetingId) { location.hash = '#/'; return }
    if (!await confirmDialog({ title: 'Stop the notetaker?', body: 'The notetaker leaves the room and the meeting is transcribed. The call itself keeps running.', confirm: 'Stop', danger: true })) return
    try { await api.post(`/bot/${encodeURIComponent(meetingId)}/leave`) } catch { try { await api.post(`/meetings/${encodeURIComponent(meetingId)}/stop`) } catch (e) { return toast(e.message, 'error') } }
    ended = true
    paintBot(null)
  }

  function attach() {
    if (!meetingId) { paintBot(null); return }
    notes.area.disabled = false
    buildChat()
    api.get(`/meetings/${encodeURIComponent(meetingId)}`, { query: { include: 'notes' } }).then((m) => {
      if (!alive) return
      app.setTitle(m.title || `Room ${room}`)
      notes.set(m.user_notes_md)
      if (['processing', 'ready'].includes(m.status)) { ended = true; paintBot(null) }
    }).catch(() => {})
    loadSegments(meetingId, (page) => transcript.setItems(page)).then((all) => { if (alive) { transcript.setItems(all); transcript.scrollToEnd() } }).catch(() => {})
    es = new EventSource(eventsUrl(meetingId), { withCredentials: true })
    const on = (name, fn) => es.addEventListener(name, (e) => { try { fn(JSON.parse(e.data)) } catch { /* ignore a bad frame */ } })
    on('segment', (d) => transcript.upsert(normalizeSegment(d.segment || d)))
    on('partial', (d) => transcript.setPartial(d.track_id, d))
    on('highlight', (d) => toast(`Moment marked${d.highlight && d.highlight.text ? `: ${d.highlight.text}` : ''}`, 'ok', 1800))
    on('status', (d) => { if (['processing', 'ready'].includes(d.status)) { ended = true; paintBot(null) } })
    pollBot()
    botTimer = setInterval(pollBot, 3000)
  }

  if (!meetingId) { notes.area.disabled = true; notes.area.placeholder = 'Send the notetaker to start a meeting, then take notes here.'; paintBot(null) }
  else rememberRoom(meetingId, location.hash)
  attach()
  startCall()
  app.setKeys({ m: () => mark() })

  return () => {
    alive = false
    if (es) es.close()
    clearInterval(botTimer)
    notes.flush()
    if (chat) chat.destroy()
    if (jitsi) { try { jitsi.dispose() } catch { /* already gone */ } }
    wide.removeEventListener('change', layout)
  }
}
