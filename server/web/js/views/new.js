import { api, listOf, upload } from '../api.js'
import { h, icon, clear, fmtClock, fmtBytes, toast, notice, field, busy, tabList, getPref, fill, switchEl } from '../util.js'
import { parseJitsiUrl, roomHash, rememberRoom, newMeetingRoom } from '../flows.js'
import { recorder } from '../recorder.js'
import { captureChoices } from '../capture.js'
import { preferredMode, prompt, startCall } from '../recordStart.js'
import { alertPermission, alertsEnabled, setAlertsEnabled } from '../recorderAlerts.js'
import { createTranscriptList } from '../components/transcriptList.js'

const TABS = [{ id: 'recorder', label: 'Record here' }, { id: 'bot', label: 'Join a meeting for me' }, { id: 'upload', label: 'Upload a file' }]
const defaultTitle = () => `Meeting ${new Date().toLocaleString([], { month: 'short', day: 'numeric', hour: 'numeric', minute: '2-digit' })}`

export function render(root, route, app) {
  const tab = !recorder.active && TABS.some(t => t.id === route.parts[1]) ? route.parts[1] : 'recorder'
  const panel = h('div', { role: 'tabpanel', 'aria-label': TABS.find((t) => t.id === tab).label })
  const tabs = tabList({ label: 'Ways to start a meeting', cls: 'start-tabs', tabs: TABS, selected: tab, onSelect: (id) => { location.hash = `#/new/${id}` } })
  const heading = h('h1')
  const room = h('button', { class: 'btn', type: 'button', onclick: newMeetingRoom }, icon('video'), 'New meeting room')
  function paintHeader() {
    const status = { recording: 'Recording', stopping: 'Saving recording', unsaved: 'Check your recording' }[recorder.phase]
    const title = status || 'New meeting'
    tabs.el.hidden = room.hidden = !!status
    if (heading.textContent !== title) {
      heading.textContent = title
      app.setTitle(title)
    }
  }
  paintHeader()
  recorder.addEventListener('change', paintHeader)
  root.append(h('div', { class: 'page-head' }, heading, room), tabs.el, panel)
  const dispose = { bot: botPanel, recorder: recorderPanel, upload: uploadPanel }[tab](panel)
  return () => { recorder.removeEventListener('change', paintHeader); dispose?.() }
}

// ---------------------------------------------------------------- Jitsi bot
function botPanel(panel) {
  let alive = true
  let timer = null
  const url = h('input', { class: 'input', type: 'url', name: 'url', required: true, placeholder: 'https://jitsi.example.com/TeamSync', autocomplete: 'off' })
  const title = h('input', { class: 'input', name: 'title', placeholder: 'Weekly sync (optional)', maxlength: 200 })
  const pw = h('input', { class: 'input', type: 'password', name: 'password', autocomplete: 'off', placeholder: 'Only if the room has one' })
  const err = h('div', { 'aria-live': 'assertive' })
  const btn = h('button', { class: 'btn primary', type: 'submit' }, 'Send the bot')
  const stateBox = h('div', { 'aria-live': 'polite' })
  let lastUrl = ''
  const roomOf = (mid) => { const j = parseJitsiUrl(lastUrl); if (!j) return ''; const hash = roomHash(j.domain, j.room, mid); rememberRoom(mid, hash); return hash }

  const form = h('form', { class: 'card', onsubmit: async (e) => {
    e.preventDefault()
    clear(err)
    busy(btn, true, 'Sending')
    try {
      const body = { url: url.value.trim() }
      lastUrl = body.url
      if (title.value.trim()) body.title = title.value.trim()
      if (pw.value) body.password = pw.value
      const res = await api.post('/bot/join', body)
      const m = res.meeting || res
      watch(m.id || m.meeting_id)
      form.hidden = true
    } catch (ex) { err.append(notice('error', ex.message)) } finally { busy(btn, false) }
  } },
  h('h2', null, 'Send the notetaker bot to a Jitsi meeting'),
  h('p', { class: 'muted' }, 'The bot joins as a silent participant, posts a recording notice in the chat, and transcribes everyone by name. Only the Jitsi servers you allowed in StartOS are accepted.'),
  field('Meeting URL', url), field('Title', title), field('Room password', pw), err, btn)

  function watch(meetingId) {
    const step = ['starting', 'lobby', 'joined']
    async function poll() {
      try {
        const bots = listOf(await api.get('/bot'), 'bots')
        const b = bots.find((x) => (x.meeting_id || x.id) === meetingId)
        const state = (b && (b.state || b.status)) || 'starting'
        clear(stateBox).append(h('div', { class: 'card' },
          h('div', { class: 'row between' }, h('h2', { style: 'margin:0' }, 'Bot status'), h('span', { class: `badge ${state}` }, state)),
          h('div', { class: 'steps', style: 'margin:12px 0' }, step.map((s) => h('span', { class: `badge ${step.indexOf(s) <= step.indexOf(state) ? 'ready' : ''}` }, s))),
          state === 'lobby' ? h('p', { class: 'muted' }, 'The bot is waiting in the lobby. Admit "Quill Notetaker" from your Jitsi meeting.') : null,
          state === 'joined' ? h('p', { class: 'muted' }, 'The bot is in the meeting and transcribing.') : null,
          b && b.error ? notice('error', b.error) : null,
          h('div', { class: 'row' },
            h('a', { class: 'btn primary', href: roomOf(meetingId) || `#/meeting/${encodeURIComponent(meetingId)}` }, roomOf(meetingId) ? 'Open room' : 'Open meeting'),
            roomOf(meetingId) ? h('a', { class: 'btn', href: `#/meeting/${encodeURIComponent(meetingId)}` }, 'Open meeting') : null,
            ['ended', 'failed'].includes(state) ? null : h('button', { class: 'btn', type: 'button', onclick: async () => {
              try { await api.post(`/bot/${encodeURIComponent(meetingId)}/leave`); toast('The bot is leaving', 'ok') } catch (ex) { toast(ex.message, 'error') }
            } }, 'Make bot leave'))))
        if (['ended', 'failed'].includes(state)) return
      } catch (ex) { if (ex.status === 401) return }
      if (alive) timer = setTimeout(poll, 2500)
    }
    poll()
  }

  const info = h('div', { 'aria-live': 'polite' })
  panel.append(info, form, stateBox)
  api.get('/bot').then((r) => {
    if (!alive || !r || r.enabled === undefined) return
    if (r.enabled === false) {
      btn.disabled = true
      info.append(notice('warn', h('strong', null, 'The Jitsi bot is turned off. '), 'Set the Jitsi servers it may join with the "Configure Jitsi" action of the Quill service in StartOS. Until then, use the browser recorder or upload audio.'))
    } else if (r.domains && r.domains.length) {
      info.append(h('p', { class: 'hint' }, `Allowed Jitsi servers: ${r.domains.join(', ')}`))
    }
  }).catch(() => {})
  return () => { alive = false; clearTimeout(timer) }
}

// ---------------------------------------------------------------- Browser recorder
function desktopAlerts() {
  const hint = h('div', { class: 'hint', 'aria-live': 'polite' })
  const toggle = switchEl('Desktop alerts', alertsEnabled(), async (on, input) => {
    input.disabled = true
    await setAlertsEnabled(on)
    input.checked = alertsEnabled()
    input.disabled = false
    explain(on && !input.checked)
  })
  function explain(failed) {
    const permission = alertPermission()
    toggle.hidden = permission === 'unsupported' || permission === 'denied'
    if (permission === 'unsupported') hint.textContent = 'This browser does not support desktop alerts.'
    else if (permission === 'denied') hint.textContent = 'Your browser blocked desktop alerts for Quill.'
    else if (failed) hint.textContent = 'Desktop alerts are off. You can still see warnings in this tab.'
    else hint.textContent = 'Get an alert if sound is missing or another tab stops the call. Alerts can show on a shared screen.'
  }
  explain(false)
  return h('div', { class: 'field' }, toggle, hint)
}

function recorderPanel(panel) {
  const secure = window.isSecureContext
  const choices = captureChoices(navigator)
  const canMic = !!(navigator.mediaDevices && navigator.mediaDevices.getUserMedia)
  let mode = preferredMode()
  let view = null // 'idle' | 'live'
  let tr = null
  const els = {}

  const nameOf = (s) => (/^me$/i.test(s.speaker) ? (getPref('me', 'Me') || 'Me') : /^them$/i.test(s.speaker) ? 'Them' : s.speaker || 'Speaker')

  function idleUI() {
    const title = h('input', { class: 'input', placeholder: defaultTitle(), maxlength: 200 })
    const err = h('div', { 'aria-live': 'assertive' })
    const start = h('button', { class: 'btn primary lg', type: 'button', disabled: !secure || !canMic }, icon('mic'), 'Start recording')
    const radio = (value, t, d, disabled) => h('label', { class: `radio-card${disabled ? ' disabled' : ''}` },
      h('input', { type: 'radio', name: 'mode', value, checked: mode === value, disabled, onchange: () => { mode = value; showHelp() } }),
      h('span', null, h('span', { class: 't' }, t), h('span', { class: 'muted small' }, d)))
    const help = h('div', { 'aria-live': 'polite' })
    function showHelp() {
      clear(help)
      help.append(notice('info', prompt(mode), mode === 'system' ? ' This includes alerts.' : ''))
    }
    showHelp()
    start.addEventListener('click', async () => {
      clear(err)
      busy(start, true, 'Starting')
      await startCall(mode, title.value.trim(), err)
      busy(start, false)
    })
    return h('div', { class: 'card' },
      h('h2', null, 'Record in this browser'),
      h('p', null, 'Quill does not join the call, so no one else sees it. You must tell everyone you’re recording.'),
      secure ? null : notice('warn', h('strong', null, 'Recording needs a secure (HTTPS) connection. '),
        'Your browser blocks microphone access on plain http:// pages. Open Quill from its HTTPS address instead: in StartOS go to your Quill service, open Interfaces, and use the https:// (or .local) address. If the browser warns about the certificate, install your server\'s root CA on this device first.'),
      canMic ? null : notice('warn', 'This browser does not provide microphone capture.'),
      h('div', { class: 'radio-cards', role: 'radiogroup', 'aria-label': 'What to record', style: 'margin-bottom:12px' },
        radio('mic', 'Microphone only', 'Just what your microphone hears.', false),
        radio('tab', 'Microphone + tab audio', choices.tab ? 'Your voice and sound from one tab.' : 'Try Chrome or Edge on a computer.', !choices.tab),
        choices.system && radio('system', 'Any meeting app', 'Your microphone and all sound from this computer.', false)),
      help, field('Title', title), desktopAlerts(), err, start)
  }

  function liveUI() {
    els.status = h('span', { class: 'row', style: 'gap:6px;font-weight:600' })
    els.timer = h('time', { class: 'timer', role: 'timer' }, '0:00')
    els.meters = h('div', { class: 'meters' })
    els.fills = {}
    for (const t of recorder.tracks) {
      const fill = h('div', { class: 'bar-fill' })
      els.fills[t.track_id] = fill
      els.meters.append(h('div', { class: 'meter' }, h('span', { class: 'small muted', style: 'min-width:54px' }, t.kind === 'mic' ? 'Mic' : 'Shared audio'),
        h('div', { class: 'bar-track', 'aria-hidden': 'true' }, fill)))
    }
    els.notice = h('div', { 'aria-live': 'polite' })
    els.stop = h('button', { class: 'btn danger solid lg stop', type: 'button', onclick: async () => {
      busy(els.stop, true, 'Stopping')
      try { const id = await recorder.stop(); if (id) location.hash = `#/meeting/${encodeURIComponent(id)}` } catch (ex) { toast(ex.message, 'error'); busy(els.stop, false) }
    } }, icon('stop'), 'Stop recording')
    tr = createTranscriptList({ nameOf, emptyText: 'Listening… the transcript appears here a few seconds after people speak.' })
    tr.setItems(recorder.segments)
    els.pause = h('button', { class: 'btn lg', type: 'button', onclick: () => recorder.setPaused(!recorder.paused) })
    els.mark = h('button', { class: 'btn lg', type: 'button', onclick: async () => { try { await recorder.mark(); toast('Moment marked', 'ok', 1500) } catch (ex) { toast(ex.status === 404 ? 'Marked moments are not available on this server yet.' : ex.message, 'error') } } }, icon('flag'), 'Mark moment')
    els.notes = h('textarea', { class: 'textarea', 'aria-label': 'Your notes', placeholder: 'Take notes while you record. They are saved with the meeting.', value: recorder.notes,
      oninput: (e) => recorder.setNotes(e.target.value) })
    return h('div', null,
      h('div', { class: 'row between', style: 'margin-bottom:8px' }, h('h2', null, recorder.title || 'Recorder')),
      h('div', { class: 'card rec-bar' }, els.status, els.timer, els.meters, els.mark, els.pause, els.stop),
      els.notice,
      h('div', { class: 'rec-grid' },
        h('section', { class: 'card flat rec-tr', 'aria-label': 'Live transcript' }, h('div', { class: 'pane-head' }, h('h2', null, 'Live transcript')), tr.el),
        h('section', { class: 'card flat', 'aria-label': 'Notes' }, h('div', { class: 'pane-head' }, h('h2', null, 'My notes')), els.notes)))
  }

  function paintStatus() {
    if (!els.status) return
    const c = recorder.conn
    const label = recorder.label
    const bad = label !== 'Recording'
    els.pause.disabled = els.mark.disabled = els.stop.disabled = recorder.phase !== 'recording'
    els.stop.hidden = recorder.phase === 'unsaved'
    fill(els.pause, icon(recorder.paused ? 'play' : 'pause'), recorder.paused ? 'Resume' : 'Pause')
    clear(els.status).append(h('span', { class: `dot ${bad ? '' : 'pulse'}`, style: `color:var(${bad ? '--warn' : '--danger'})` }), label)
    clear(els.notice)
    if (recorder.addressError) els.notice.append(notice('warn', `${recorder.addressError} This tab holds up to 10 minutes. Press Stop to download the unsaved sound.`))
    else if (recorder.phase === 'recording' && (c !== 'open' || label.startsWith('Waiting for the server'))) els.notice.append(notice('warn', 'Waiting for the server. This tab can hold up to 10 minutes of sound. Keep it open.'))
    if (recorder.notice) els.notice.append(notice('warn', recorder.notice))
    if (label === 'Recording' && recorder.waitingForShare) {
      const retry = h('button', { class: 'btn sm', type: 'button', onclick: async () => {
        retry.disabled = true
        try { await recorder.retryShare() }
        catch (e) { toast(e.message, 'error') }
        finally { retry.disabled = false }
      } }, 'Try again')
      els.notice.append(notice('warn', `No call sound yet. ${prompt(recorder.mode)} `, retry))
    }
  }

  function paint() {
    const want = recorder.active && recorder.phase !== 'starting' ? recorder.meetingId : 'idle'
    if (want !== view) {
      view = want
      clear(panel)
      panel.append(want === 'idle' ? idleUI() : liveUI())
    }
    paintStatus()
  }

  const onChange = () => paint()
  const onSeg = (e) => { if (tr) tr.upsert(e.detail) }
  const onPartial = (e) => { if (tr) tr.setPartial(e.detail.track_id, e.detail) }
  const onLevel = () => {
    for (const [id, fill] of Object.entries(els.fills || {})) {
      const v = recorder.levels[id] || 0
      fill.style.width = `${Math.round(v * 100)}%`
      fill.classList.toggle('hot', v > 0.85)
    }
  }
  recorder.addEventListener('change', onChange)
  recorder.addEventListener('segment', onSeg)
  recorder.addEventListener('partial', onPartial)
  recorder.addEventListener('level', onLevel)
  paint()
  if (els.timer) els.timer.textContent = fmtClock(recorder.elapsedMs())

  return () => {
    recorder.removeEventListener('change', onChange)
    recorder.removeEventListener('segment', onSeg)
    recorder.removeEventListener('partial', onPartial)
    recorder.removeEventListener('level', onLevel)
  }
}

// ---------------------------------------------------------------- Upload
function uploadPanel(panel) {
  let files = [] // {file, speaker, status, progress, error}
  let meetingId = null
  let busyUpload = false

  const input = h('input', { type: 'file', multiple: true, accept: 'audio/*,video/*,.m4a,.mp3,.wav,.ogg,.opus,.flac,.webm,.mp4', class: 'sr-only', id: 'file-input', onchange: () => { addFiles(input.files); input.value = '' } })
  const title = h('input', { class: 'input', placeholder: defaultTitle(), maxlength: 200 })
  const list = h('div', { 'aria-live': 'polite' })
  const err = h('div', { 'aria-live': 'assertive' })
  const go = h('button', { class: 'btn primary', type: 'button', disabled: true, onclick: run }, 'Upload and transcribe')
  const drop = h('label', { class: 'dropzone', for: 'file-input', style: 'display:block;cursor:pointer' },
    h('strong', { style: 'color:var(--text)' }, 'Choose audio files'), ' or drop them here', h('div', { class: 'small' }, 'Anything ffmpeg can read: mp3, m4a, wav, ogg, flac, webm, mp4'))
  drop.addEventListener('dragover', (e) => { e.preventDefault(); drop.classList.add('over') })
  drop.addEventListener('dragleave', () => drop.classList.remove('over'))
  drop.addEventListener('drop', (e) => { e.preventDefault(); drop.classList.remove('over'); addFiles(e.dataTransfer.files) })

  function addFiles(fl) {
    for (const f of fl) files.push({ file: f, speaker: `Speaker ${files.length + 1}`, status: 'ready', progress: 0 })
    paint()
  }

  function paint() {
    clear(list)
    files.forEach((f, i) => {
      const sp = h('input', { class: 'input', value: f.speaker, 'aria-label': `Speaker label for ${f.file.name}`, disabled: busyUpload || f.status === 'done', oninput: (e) => { f.speaker = e.target.value } })
      list.append(h('div', { class: 'filerow' },
        h('div', null, h('div', { class: 'fname', title: f.file.name }, f.file.name), h('div', { class: 'small muted' }, fmtBytes(f.file.size),
          f.status === 'uploading' ? h('progress', { value: f.progress, max: 1, 'aria-label': `Uploading ${f.file.name}` }) : null,
          f.status === 'done' ? ' · uploaded' : null, f.status === 'error' ? h('span', { style: 'color:var(--danger)' }, ` · ${f.error}`) : null)),
        sp,
        h('button', { class: 'btn ghost sm', type: 'button', disabled: busyUpload || f.status === 'done', 'aria-label': `Remove ${f.file.name}`, onclick: () => { files.splice(i, 1); paint() } }, 'Remove')))
    })
    go.disabled = busyUpload || !files.length || files.every((f) => f.status === 'done')
  }

  async function run() {
    clear(err)
    busyUpload = true
    busy(go, true, 'Uploading')
    paint()
    try {
      if (!meetingId) { const m = await api.post('/meetings', { title: title.value.trim(), source: 'upload' }); meetingId = m.id }
      for (const f of files) {
        if (f.status === 'done') continue
        f.status = 'uploading'; f.error = ''; paint()
        const fd = new FormData()
        fd.append('file', f.file, f.file.name)
        fd.append('speaker', (f.speaker || '').trim() || 'Speaker')
        try {
          await upload(`/meetings/${encodeURIComponent(meetingId)}/audio`, fd, (p) => { f.progress = p; const pr = list.querySelectorAll('progress')[files.indexOf(f)]; if (pr) pr.value = p })
          f.status = 'done'
        } catch (ex) { f.status = 'error'; f.error = ex.message; throw ex }
      }
      toast('Uploaded. Transcription started.', 'ok')
      location.hash = `#/meeting/${encodeURIComponent(meetingId)}`
    } catch (ex) {
      err.append(notice('error', ex.message))
    } finally { busyUpload = false; busy(go, false); paint() }
  }

  panel.append(h('div', { class: 'card' },
    h('h2', null, 'Upload recordings'),
    h('p', { class: 'muted' }, 'Add one file per speaker or channel (for example your mic and the other side separately) and give each a speaker label. A single mixed file works too.'),
    field('Title', title), input, drop, list, err, h('div', { class: 'row', style: 'margin-top:12px' }, go)))
  paint()
}
