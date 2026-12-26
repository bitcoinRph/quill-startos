// "My notes": a textarea that saves itself to the meeting.
import { api } from '../api.js'
import { h, debounce, toast } from '../util.js'

// The draft editor shares the control, never the personal notes autosave.
export function createNotesArea(label, placeholder = '') {
  return h('textarea', { class: 'notes-area', 'aria-label': label, placeholder })
}

export function createNotesBox(meeting, { placeholder = 'Type your own notes here. They save by themselves and go into the AI notes with the transcript.' } = {}) {
  const area = createNotesArea('Your notes', placeholder)
  const state = h('span', { class: 'savestate small muted', 'aria-live': 'polite' })
  const idOf = typeof meeting === 'function' ? meeting : () => meeting
  let dirty = false
  const save = debounce(async () => {
    if (!idOf()) return
    state.textContent = 'Saving…'
    const value = area.value
    try {
      await api.patch(`/meetings/${encodeURIComponent(idOf())}`, { user_notes_md: value })
      dirty = area.value !== value
      state.textContent = dirty ? '' : 'Saved'
    } catch (e) { state.textContent = 'Not saved'; toast(`Could not save notes: ${e.message}`, 'error') }
  }, 800)
  area.addEventListener('input', () => { dirty = true; state.textContent = 'Editing…'; save() })
  area.addEventListener('blur', () => save.flush())
  return {
    area, state,
    set(value) { if (document.activeElement !== area || !dirty) area.value = value || '' },
    flush: () => save.flush(),
  }
}
