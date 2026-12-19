import { toast, h, field, busy } from '../../util.js'
import { getSettings, putSetting } from './shared.js'
import { notAvailable, noLlmFix } from '../../components/states.js'

const MAX = 4000

export function render(panel) {
  let alive = true
  getSettings(true).then((s) => {
    if (!alive) return
    if (!('ai.agent_brief' in s)) { panel.append(notAvailable('The agent brief')); return }
    const brief = h('textarea', { class: 'textarea', id: 'brief', rows: 9, maxlength: MAX, placeholder: 'I run product at Acme, a 40-person company that sells scheduling software. My team: Priya (design), Sam (engineering). Customers call us "accounts", not "clients".' })
    brief.value = s['ai.agent_brief'] || ''
    const count = h('span', { class: 'small muted' }, `${brief.value.length} of ${MAX}`)
    brief.addEventListener('input', () => { count.textContent = `${brief.value.length} of ${MAX}` })
    const save = h('button', { class: 'btn primary', type: 'button', onclick: async () => {
      busy(save, true, 'Saving')
      try { await putSetting('ai.agent_brief', brief.value); toast('Brief saved', 'ok', 1800) } catch (e) { toast(e.message, 'error') } finally { busy(save, false) }
    } }, 'Save brief')
    panel.append(h('div', { class: 'card' }, h('h2', null, 'Agent brief'),
      h('p', { class: 'muted' }, 'Facts about you and your company. Quill adds them to every notes, follow-up and Ask prompt, so answers use your names and terms. It still uses only what the transcript and notes say.'),
      field('About me and my company', brief), h('div', { class: 'row between' }, count, save)),
    h('div', { class: 'card' }, h('h2', null, 'Language model'), h('p', { class: 'muted' }, noLlmFix(), ' Notes, Ask and follow-up emails need one of the two.')))
  }).catch((e) => panel.append(notAvailable(e.message || 'Settings')))
  return () => { alive = false }
}
