// Global keyboard shortcuts. Single keys work only when no field has focus and no dialog is open.
import { h, modal } from '../util.js'
import { SHORTCUTS } from './commands.js'

let pageKeys = {}
export const setPageKeys = (map) => { pageKeys = map || {} }

const typing = (t) => !!t && (/^(INPUT|TEXTAREA|SELECT)$/.test(t.tagName) || t.isContentEditable)

export function showShortcutHelp() {
  const body = h('div', { class: 'stack' }, SHORTCUTS.map(([group, rows]) => h('section', null, h('h3', { style: 'margin-bottom:6px' }, group),
    h('dl', { class: 'kv keys' }, rows.flatMap(([k, d]) => [h('dt', null, h('kbd', null, k)), h('dd', null, d)])))))
  modal('Keyboard shortcuts', body)
}

export function installShortcuts({ openPalette, newRoom, go }) {
  let chord = 0
  let chordTimer = null
  document.addEventListener('keydown', (e) => {
    if ((e.ctrlKey || e.metaKey) && e.key.toLowerCase() === 'k') { e.preventDefault(); openPalette(); return }
    if (e.ctrlKey || e.metaKey || e.altKey || typing(e.target) || document.querySelector('dialog[open]')) return
    const key = e.key
    if (chord) {
      chord = 0
      clearTimeout(chordTimer)
      const to = { h: '#/', m: '#/meetings', q: '#/ask', a: '#/actions', p: '#/people', s: '#/settings' }[key]
      if (to) { e.preventDefault(); go(to) }
      return
    }
    if (key === 'g') { chord = 1; chordTimer = setTimeout(() => { chord = 0 }, 1200); return }
    if (key === '?') { e.preventDefault(); showShortcutHelp(); return }
    if (key === '/') { const q = document.getElementById('gsearch'); if (q && q.offsetParent) { e.preventDefault(); q.focus() } else { e.preventDefault(); openPalette() } return }
    if (key === 'n') { newRoom(); return }
    if (key === 'r') { go('#/new/recorder'); return }
    if (key === 'u') { go('#/new/upload'); return }
    if (pageKeys[key]) { e.preventDefault(); pageKeys[key]() }
  })
}
