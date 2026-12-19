import { api, listOf, isMissing } from '../../api.js'
import { h, toast, field, busy, confirmDialog, fill, clear } from '../../util.js'
import { errBox, showErr, loading } from './shared.js'
import { notAvailable } from '../../components/states.js'
import { clearRecipeCache } from '../../components/chat.js'

const SCOPES = [['any', 'Meetings and Ask'], ['meeting', 'On a meeting'], ['library', 'In Ask']]

export function render(panel) {
  let alive = true
  let editing = null
  const box = h('div'), err = errBox(), formBox = h('div')

  function paintForm() {
    const name = h('input', { class: 'input', required: true, maxlength: 80, value: editing ? editing.name : '' })
    const prompt = h('textarea', { class: 'textarea', required: true, rows: 5, placeholder: 'For example: List every decision, who made it, and what it changes.' })
    prompt.value = editing ? editing.prompt : ''
    const scope = h('select', { class: 'select' }, SCOPES.map(([v, l]) => h('option', { value: v, selected: (editing ? editing.scope : 'any') === v }, l)))
    const save = h('button', { class: 'btn primary', type: 'submit' }, editing ? 'Save recipe' : 'Add recipe')
    fill(formBox, h('form', { onsubmit: async (e) => {
      e.preventDefault()
      busy(save, true, 'Saving')
      try {
        const body = { name: name.value.trim(), prompt: prompt.value, scope: scope.value }
        if (editing) await api.put(`/recipes/${encodeURIComponent(editing.id)}`, body); else await api.post('/recipes', body)
        editing = null; clearRecipeCache(); toast('Recipe saved', 'ok', 1800); paintForm(); load()
      } catch (ex) { showErr(err, ex); busy(save, false) }
    } }, h('h2', null, editing ? 'Edit recipe' : 'Add a recipe'), field('Name', name), field('Prompt', prompt, 'What Quill is asked when you press the recipe.'), field('Shown', scope),
    h('div', { class: 'row' }, save, editing ? h('button', { class: 'btn', type: 'button', onclick: () => { editing = null; paintForm() } }, 'Cancel') : null)))
  }

  async function load() {
    try {
      const list = listOf(await api.get('/recipes'), 'recipes')
      if (!alive) return
      fill(box, h('ul', { class: 'list' }, list.map((r) => h('li', null,
        h('div', { class: 'row between' }, h('div', { class: 'row' }, h('strong', null, r.name), h('span', { class: 'badge' }, r.builtin ? 'built-in' : 'custom'), h('span', { class: 'chip' }, (SCOPES.find(([v]) => v === r.scope) || [, r.scope])[1])),
          r.builtin ? null : h('div', { class: 'row' },
            h('button', { class: 'btn sm', type: 'button', 'aria-label': `Edit ${r.name}`, onclick: () => { editing = r; paintForm(); formBox.scrollIntoView({ block: 'nearest' }) } }, 'Edit'),
            h('button', { class: 'btn danger sm', type: 'button', 'aria-label': `Delete ${r.name}`, onclick: async () => {
              if (!await confirmDialog({ title: 'Delete this recipe?', body: r.name, confirm: 'Delete', danger: true })) return
              try { await api.del(`/recipes/${encodeURIComponent(r.id)}`); clearRecipeCache(); load() } catch (ex) { showErr(err, ex) }
            } }, 'Delete'))),
        h('details', { style: 'margin-top:6px' }, h('summary', { class: 'small muted', style: 'cursor:pointer' }, 'Show prompt'), h('p', { class: 'small', style: 'white-space:pre-wrap;margin:6px 0 0' }, r.prompt || ''))))))
    } catch (e) { if (alive) { fill(box, isMissing(e) ? notAvailable('Recipes') : h('p', { class: 'muted' }, e.message)); clear(formBox) } }
  }
  panel.append(h('div', { class: 'card' }, h('h2', null, 'Recipes'), h('p', { class: 'muted' }, 'Saved prompts that appear as one-tap buttons in Ask Quill.'), err, box), h('div', { class: 'card' }, formBox))
  box.append(loading())
  paintForm()
  load()
  return () => { alive = false }
}
