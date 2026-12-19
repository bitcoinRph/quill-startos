// The transcript pane: search, speaker filter, count, then the windowed list.
import { h, icon, debounce, fill } from '../util.js'
import { createTranscriptList } from './transcriptList.js'

export function createTranscriptPanel({ nameOf, onSeek }) {
  const list = createTranscriptList({ nameOf, onSeek })
  const search = h('input', { class: 'input', id: 'tr-search', type: 'search', placeholder: 'Search this transcript', 'aria-label': 'Search this transcript', autocomplete: 'off' })
  const who = h('select', { class: 'select', 'aria-label': 'Filter by speaker' }, h('option', { value: '' }, 'Everyone'))
  const count = h('span', { class: 'small muted tr-count', 'aria-live': 'polite' })
  const apply = debounce(() => { list.setFilter({ q: search.value, speaker: who.value }); paintCount() }, 200)
  search.addEventListener('input', apply)
  who.addEventListener('change', () => { list.setFilter({ q: search.value, speaker: who.value }); paintCount() })
  search.addEventListener('keydown', (e) => { if (e.key === 'Escape' && search.value) { search.value = ''; apply() } })

  function paintCount() {
    const total = list.items.length
    count.textContent = !total ? '' : list.shown === total ? `${total} lines` : `${list.shown} of ${total} lines`
  }

  const el = h('div', { class: 'tpanel' },
    h('div', { class: 'ttools' }, h('div', { class: 'searchbox' }, icon('search'), search), who, count), list.el)

  return {
    el, list, search,
    setNames(names) {
      const cur = who.value
      fill(who, h('option', { value: '' }, 'Everyone'), ...names.map((n) => h('option', { value: n, selected: n === cur }, n)))
    },
    paintCount,
    destroy: () => apply.cancel(),
  }
}
