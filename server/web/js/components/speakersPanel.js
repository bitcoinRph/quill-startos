// Speakers: rename, remember a voice, and see who talked how long.
import { api, isMissing } from '../api.js'
import { h, icon, toast, fmtDuration, speakerColor, busy, fill } from '../util.js'
import { notAvailable, explainError } from './states.js'

const GENERIC = /^(me|them|speaker \d+|speaker)$/i

export function createSpeakersPanel({ meetingId, onRenamed, onReload }) {
  const el = h('div', { class: 'spk-panel' })
  const enc = encodeURIComponent(meetingId)

  async function rename(raw, to) {
    try { await api.patch(`/meetings/${enc}`, { speakers: { [raw]: to } }); toast('Speaker renamed', 'ok', 1800); onRenamed() } catch (e) { toast(e.message, 'error') }
  }

  async function remember(name, raw, btn) {
    busy(btn, true, 'Saving')
    try {
      await api.post('/voices', { name, meeting_id: meetingId, speaker: raw })
      toast(`Quill will recognise ${name} in future meetings`, 'ok')
      onReload()
    } catch (e) {
      busy(btn, false)
      if (e.code === 'no_voice_data') toast('There is no voice data for this speaker. Turn on speaker recognition in Settings, then identify voices again.', 'error', 8000)
      else if (isMissing(e)) toast('Voice recognition is not available on this server yet.', 'error')
      else toast(e.message, 'error')
    }
  }

  async function identify(btn) {
    busy(btn, true, 'Matching')
    try {
      const res = await api.post(`/meetings/${enc}/speakers/identify`)
      const problems = res?.identification?.problems || []
      if (problems.length) toast(`Voice matching was not complete: ${problems.join(' ')}`, 'error', 9000)
      else toast('Voices matched again', 'ok', 1800)
      onReload()
    } catch (e) { busy(btn, false); toast(isMissing(e) ? 'Voice recognition is not available on this server yet.' : e.message, 'error') }
  }

  return {
    el,
    // rows: [{raw, name, talk_ms, segments, voice_id}]
    paint(rows, { live }) {
      const total = rows.reduce((a, r) => a + r.talk_ms, 0) || 1
      if (!rows.length) { fill(el, h('p', { class: 'muted' }, 'Speakers appear here once someone has spoken.')); return }
      const idBtn = h('button', { class: 'btn sm', type: 'button', disabled: live, onclick: (e) => identify(e.currentTarget) }, icon('users'), 'Match voices again')
      fill(el, 
        h('ul', { class: 'list' }, rows.map((r, i) => {
          const input = h('input', { class: 'input', value: r.name, maxlength: 80, 'aria-label': `Name for ${r.name}`, id: `spk-${i}` })
          const save = () => { const v = input.value.trim(); if (v && v !== r.name) rename(r.raw, v) }
          input.addEventListener('change', save)
          input.addEventListener('keydown', (e) => { if (e.key === 'Enter') { e.preventDefault(); save() } })
          return h('li', { class: 'spk-row' },
            h('div', { class: 'row nowrap' }, h('span', { class: 'spk-dot', style: `background:${speakerColor(r.name)}` }), h('div', { class: 'grow' }, input)),
            h('div', { class: 'spk-bar', role: 'img', 'aria-label': `${r.name} talked for ${fmtDuration(r.talk_ms) || 'under a second'}, ${Math.round((r.talk_ms / total) * 100)} percent` }, h('span', { style: `width:${Math.max(2, (r.talk_ms / total) * 100)}%;background:${speakerColor(r.name)}` })),
            h('div', { class: 'row between' },
              h('span', { class: 'small muted' }, `${fmtDuration(r.talk_ms) || '0 s'} talking, ${r.segments} lines`),
              r.voice_id ? h('span', { class: 'chip accent' }, icon('check'), 'Voice remembered')
                : h('button', { class: 'btn sm', type: 'button', disabled: live || GENERIC.test(r.name), title: GENERIC.test(r.name) ? 'Give this speaker a name first' : 'Recognise this voice in future meetings', onclick: (e) => remember(input.value.trim() || r.name, r.raw, e.currentTarget) }, 'Remember this voice')))
        })),
        h('div', { class: 'row', style: 'margin-top:12px' }, idBtn),
        h('p', { class: 'hint', style: 'margin-top:10px' }, 'A voice profile is stored only on this server, and only when you press Remember this voice. Delete profiles under Settings, Voices.'))
    },
    showUnavailable: () => fill(el, notAvailable('Speakers')),
    showError: (e) => fill(el, explainError(e, { feature: 'Speakers' })),
  }
}
