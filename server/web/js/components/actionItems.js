// Action item rows: check off, edit in place, delete. Used on Home, Actions, the meeting page and person pages.
import { api } from '../api.js'
import { h, icon, toast, fmtClock, confirmDialog, fill } from '../util.js'

const today = () => new Date().toISOString().slice(0, 10)

export function dueChip(item) {
  if (!item.due) return null
  const late = !item.done && item.due < today()
  return h('span', { class: `chip${late ? ' warn' : ''}`, title: late ? 'Overdue' : 'Due date' }, icon('calendar'), late ? `Overdue ${item.due}` : item.due)
}

export function actionRow(item, { onChange = () => {}, onRemove = () => {}, showMeeting = true, myName = '' } = {}) {
  const li = h('li', { class: `act${item.done ? ' done' : ''}`, dataset: { id: item.id } })

  async function patch(fields) {
    try { Object.assign(item, await api.patch(`/actions/${encodeURIComponent(item.id)}`, fields)); onChange(item) } catch (e) { toast(e.message, 'error'); throw e }
  }

  function view() {
    const box = h('input', { type: 'checkbox', checked: !!item.done, 'aria-label': `Mark done: ${item.text}`, onchange: async () => {
      const next = box.checked
      try { await patch({ done: next }) } catch { box.checked = !next; return }
      li.classList.toggle('done', !!item.done)
    } })
    const mine = myName && item.owner && item.owner.toLowerCase() === myName.toLowerCase()
    fill(li, 
      h('div', { class: 'act-check' }, box),
      h('div', { class: 'act-body' },
        h('div', { class: 'act-text' }, item.text),
        h('div', { class: 'chips' },
          item.owner ? h('span', { class: `chip${mine ? ' accent' : ''}` }, icon('users'), item.owner) : null,
          dueChip(item),
          showMeeting && item.meeting_id ? h('a', { class: 'chip', href: `#/meeting/${encodeURIComponent(item.meeting_id)}${item.source_ms ? `?t=${item.source_ms}` : ''}` }, item.meeting_title || 'Meeting', item.source_ms ? ` ${fmtClock(item.source_ms)}` : '') : null)),
      h('div', { class: 'act-tools' },
        h('button', { class: 'btn ghost icon-btn sm', type: 'button', 'aria-label': `Edit: ${item.text}`, onclick: edit }, icon('edit')),
        h('button', { class: 'btn ghost icon-btn sm', type: 'button', 'aria-label': `Delete: ${item.text}`, onclick: remove }, icon('trash'))))
  }

  function edit() {
    const text = h('input', { class: 'input', value: item.text, 'aria-label': 'Task', maxlength: 500 })
    const owner = h('input', { class: 'input', value: item.owner || '', 'aria-label': 'Owner', placeholder: 'Owner', maxlength: 80 })
    const due = h('input', { class: 'input', type: 'date', value: item.due || '', 'aria-label': 'Due date' })
    const save = async (e) => {
      e.preventDefault()
      if (!text.value.trim()) return
      try { await patch({ text: text.value.trim(), owner: owner.value.trim() || null, due: due.value || null }); view() } catch { /* toast shown */ }
    }
    fill(li, h('form', { class: 'act-edit', onsubmit: save }, text, owner, due,
      h('div', { class: 'row' }, h('button', { class: 'btn primary sm', type: 'submit' }, 'Save'), h('button', { class: 'btn sm', type: 'button', onclick: view }, 'Cancel'))))
    text.focus()
  }

  async function remove() {
    if (!await confirmDialog({ title: 'Delete this action item?', body: item.text, confirm: 'Delete', danger: true })) return
    try { await api.del(`/actions/${encodeURIComponent(item.id)}`); li.remove(); onRemove(item) } catch (e) { toast(e.message, 'error') }
  }

  view()
  return li
}

export function actionList(items, opts) {
  return h('ul', { class: 'list acts' }, items.map((i) => actionRow(i, opts)))
}

// A one-line form that adds an item (to a meeting when meetingId is given).
export function addActionForm({ meetingId = null, onAdded }) {
  const text = h('input', { class: 'input', placeholder: 'Add an action item', 'aria-label': 'New action item', maxlength: 500 })
  const owner = h('input', { class: 'input add-owner', placeholder: 'Owner', 'aria-label': 'Owner', maxlength: 80 })
  const due = h('input', { class: 'input add-due', type: 'date', 'aria-label': 'Due date' })
  return h('form', { class: 'act-add', onsubmit: async (e) => {
    e.preventDefault()
    if (!text.value.trim()) return
    try {
      const body = { text: text.value.trim() }
      if (meetingId) body.meeting_id = meetingId
      if (owner.value.trim()) body.owner = owner.value.trim()
      if (due.value) body.due = due.value
      const created = await api.post('/actions', body)
      text.value = ''; owner.value = ''; due.value = ''
      onAdded(created)
      text.focus()
    } catch (err) { toast(err.message, 'error') }
  } }, text, owner, due, h('button', { class: 'btn primary', type: 'submit' }, icon('plus'), 'Add'))
}
