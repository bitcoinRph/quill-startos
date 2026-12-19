import { api, listOf, isMissing } from '../../api.js'
import { h, toast, field, fmtDate, switchEl, confirmDialog, fill } from '../../util.js'
import { getSettings, putSetting, loading } from './shared.js'
import { notAvailable } from '../../components/states.js'

export function render(panel) {
  let alive = true
  const box = h('div')
  const speakerBox = h('div')

  async function load() {
    try {
      const voices = listOf(await api.get('/voices'), 'voices')
      if (!alive) return
      fill(box, voices.length ? h('ul', { class: 'list' }, voices.map((v) => {
        const name = h('input', { class: 'input', value: v.name, maxlength: 80, 'aria-label': `Name of voice ${v.name}` })
        name.addEventListener('change', async () => { try { await api.patch(`/voices/${encodeURIComponent(v.id)}`, { name: name.value.trim() }); toast('Saved', 'ok', 1500) } catch (e) { toast(e.message, 'error'); name.value = v.name } })
        return h('li', { class: 'row between nowrap' }, h('div', { class: 'grow' }, name, h('div', { class: 'small muted' }, `${v.samples || 0} sample${v.samples === 1 ? '' : 's'}, saved ${fmtDate(v.created_at)}`)),
          h('button', { class: 'btn danger sm', type: 'button', 'aria-label': `Forget voice ${v.name}`, onclick: async () => {
            if (!await confirmDialog({ title: `Forget ${v.name}'s voice?`, body: 'The voice profile is deleted and the person is no longer recognised. Names already in transcripts stay.', confirm: 'Forget voice', danger: true })) return
            try { await api.del(`/voices/${encodeURIComponent(v.id)}`); load() } catch (e) { toast(e.message, 'error') }
          } }, 'Forget'))
      })) : h('p', { class: 'muted' }, 'No voices yet. Open a meeting, name a speaker and press Remember this voice.'))
    } catch (e) { if (alive) fill(box, isMissing(e) ? notAvailable('Voice recognition') : h('p', { class: 'muted' }, e.message)) }
  }

  getSettings(true).then((s) => {
    if (!alive || !('speakers.enabled' in s)) return
    const thr = h('input', { type: 'range', id: 'spk-thr', min: 0.3, max: 0.9, step: 0.05, value: s['speakers.match_threshold'] ?? 0.5, style: 'width:min(320px,100%)' })
    const out = h('span', { class: 'mono' }, Number(thr.value).toFixed(2))
    thr.addEventListener('input', () => { out.textContent = Number(thr.value).toFixed(2) })
    thr.addEventListener('change', async () => { try { await putSetting('speakers.match_threshold', Number(thr.value)); toast('Saved', 'ok', 1500) } catch (e) { toast(e.message, 'error') } })
    speakerBox.append(h('div', { class: 'card' }, h('h2', null, 'Speaker recognition'),
      switchEl('Recognise speakers in new meetings', !!s['speakers.enabled'], async (on, input) => { try { await putSetting('speakers.enabled', on) } catch (e) { input.checked = !on; toast(e.message, 'error') } }),
      h('div', { style: 'margin-top:14px' }, field('Match threshold', h('div', { class: 'row' }, thr, out), 'Lower matches more people but guesses wrong more often. The default is 0.50. Voices are only ever stored when you ask.'))))
  }).catch(() => { /* settings are optional */ })

  panel.append(speakerBox, h('div', { class: 'card' }, h('h2', null, 'Remembered voices'),
    h('p', { class: 'muted' }, 'A voice profile is biometric data. It stays on this server and is created only when you press Remember this voice on a meeting.'), box))
  box.append(loading())
  load()
  return () => { alive = false }
}
