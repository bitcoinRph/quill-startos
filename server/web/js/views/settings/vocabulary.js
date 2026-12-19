import { api, listOf, isMissing } from '../../api.js'
import { h, field, busy, icon, fill, clear } from '../../util.js'
import { errBox, showErr, loading } from './shared.js'
import { notAvailable } from '../../components/states.js'

export function render(panel) {
  let alive = true
  const box = h('div'), err = errBox()
  const heard = h('input', { class: 'input', required: true, maxlength: 80, placeholder: 'quill pen' })
  const written = h('input', { class: 'input', required: true, maxlength: 80, placeholder: 'Quill' })
  const add = h('button', { class: 'btn primary', type: 'submit' }, 'Add word')
  async function load() {
    try {
      const entries = listOf(await api.get('/vocabulary'), 'entries')
      if (!alive) return
      fill(box, entries.length ? h('ul', { class: 'list' }, entries.map((x) => h('li', { class: 'row between nowrap' },
        h('div', { class: 'grow' }, h('span', { class: 'muted' }, x.heard), ' ', icon('fwd'), ' ', h('strong', null, x.written)),
        h('button', { class: 'btn danger sm', type: 'button', 'aria-label': `Remove ${x.heard}`, onclick: async () => { try { await api.del(`/vocabulary/${encodeURIComponent(x.id)}`); load() } catch (e) { showErr(err, e) } } }, 'Remove'))))
        : h('p', { class: 'muted' }, 'No corrections yet.'))
    } catch (e) { if (alive) fill(box, isMissing(e) ? notAvailable('Vocabulary') : h('p', { class: 'muted' }, e.message)) }
  }
  const form = h('form', { class: 'two-col', onsubmit: async (e) => {
    e.preventDefault()
    busy(add, true, 'Adding')
    try { await api.post('/vocabulary', { heard: heard.value.trim(), written: written.value.trim() }); heard.value = ''; written.value = ''; clear(err); load(); heard.focus() } catch (ex) { showErr(err, ex) } finally { busy(add, false) }
  } }, field('When the transcript says', heard), field('Write it as', written), h('div', null, err, add))
  panel.append(h('div', { class: 'card' }, h('h2', null, 'Vocabulary'),
    h('p', { class: 'muted' }, 'Names and terms the speech model gets wrong. Each correction replaces whole words, ignoring capitals, before a line is saved. The written forms also go into the notes prompts.'), form),
  h('div', { class: 'card' }, box))
  box.append(loading())
  load()
  return () => { alive = false }
}
