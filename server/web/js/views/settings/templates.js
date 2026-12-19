import { api, listOf } from '../../api.js'
import { h, clear, toast, confirmDialog, field, busy } from '../../util.js'
import { errBox, showErr, loading } from './shared.js'

export function render(panel) {
  let alive = true
  let editing = null
  const box = h('div'), err = errBox(), formBox = h('div')

  function paintForm() {
    clear(formBox)
    const name = h('input', { class: 'input', required: true, maxlength: 80, value: editing ? editing.name : '' })
    const prompt = h('textarea', { class: 'textarea', required: true, rows: 7, value: editing ? editing.prompt : '', placeholder: 'Instructions for the model, e.g. "Write concise notes with: Summary, Decisions, Action items (owner, due date)."' })
    const save = h('button', { class: 'btn primary', type: 'submit' }, editing ? 'Save template' : 'Add template')
    formBox.append(h('form', { onsubmit: async (e) => {
      e.preventDefault()
      busy(save, true, 'Saving')
      try {
        const body = { name: name.value.trim(), prompt: prompt.value }
        if (editing) await api.put(`/templates/${encodeURIComponent(editing.id)}`, body)
        else await api.post('/templates', body)
        editing = null
        toast('Template saved', 'ok', 1800)
        paintForm(); load()
      } catch (ex) { showErr(err, ex); busy(save, false) }
    } }, h('h2', null, editing ? 'Edit template' : 'Add a custom template'), field('Name', name), field('Prompt', prompt),
    h('div', { class: 'row' }, save, editing ? h('button', { class: 'btn', type: 'button', onclick: () => { editing = null; paintForm() } }, 'Cancel') : null)))
  }

  async function load() {
    try {
      const list = listOf(await api.get('/templates'), 'templates')
      if (!alive) return
      clear(box).append(h('ul', { class: 'list' }, list.map((t) => h('li', { style: 'padding:12px 14px' },
        h('div', { class: 'row between' },
          h('div', { class: 'row' }, h('strong', null, t.name), t.builtin ? h('span', { class: 'badge' }, 'built-in') : h('span', { class: 'badge ready' }, 'custom')),
          t.builtin ? null : h('div', { class: 'row' },
            h('button', { class: 'btn sm', type: 'button', 'aria-label': `Edit ${t.name}`, onclick: () => { editing = t; paintForm(); formBox.scrollIntoView({ block: 'nearest' }) } }, 'Edit'),
            h('button', { class: 'btn danger sm', type: 'button', 'aria-label': `Delete ${t.name}`, onclick: async () => {
              if (!await confirmDialog({ title: 'Delete this template?', body: t.name, confirm: 'Delete', danger: true })) return
              try { await api.del(`/templates/${encodeURIComponent(t.id)}`); toast('Template deleted', 'ok', 1800); load() } catch (ex) { showErr(err, ex) }
            } }, 'Delete'))),
        h('details', { style: 'margin-top:6px' }, h('summary', { class: 'small muted', style: 'cursor:pointer' }, 'Show prompt'),
          h('pre', { class: 'small', style: 'white-space:pre-wrap;margin:6px 0 0;font-family:var(--font)' }, t.prompt || ''))))))
    } catch (ex) { if (alive) showErr(err, ex) }
  }
  panel.append(h('div', { class: 'card' }, h('h2', null, 'Note templates'),
    h('p', { class: 'muted' }, 'Templates tell the notes LLM how to write up a meeting. Built-in templates are read-only; add your own below.'), err, box),
  h('div', { class: 'card' }, formBox))
  box.append(loading())
  paintForm()
  load()
  return () => { alive = false }
}

