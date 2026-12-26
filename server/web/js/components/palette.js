// Command palette (Ctrl/Cmd+K): commands first, then meetings and transcript matches as you type.
import { api, listOf } from '../api.js'
import { h, icon, modal, debounce, fmtDate, clear } from '../util.js'
import { searchAll, resultOption } from './search.js'

export function openPalette(cmds) {
  const input = h('input', { class: 'input pal-input', type: 'text', role: 'combobox', 'aria-expanded': 'true', 'aria-controls': 'pal-list', 'aria-autocomplete': 'list', placeholder: 'Type a command or search meetings, notes and transcripts', autocomplete: 'off', 'aria-label': 'Command palette' })
  const list = h('div', { class: 'pal-list', id: 'pal-list', role: 'listbox', 'aria-label': 'Results' })
  const dlg = modal('Command palette', h('div', null, input, list), { kind: 'palette', label: 'Command palette' })
  dlg.querySelector('.dlg-head').hidden = true
  let items = []
  let active = 0
  let ctrl = null

  function paint() {
    clear(list)
    let group = ''
    items.forEach((it, i) => {
      if (it.group !== group) { group = it.group; list.append(h('div', { class: 'pal-group', role: 'presentation' }, group)) }
      const node = it.cmd
        ? h('div', { class: 'opt', role: 'option', id: `pal-${i}` }, icon(it.cmd.icon || 'sparkle'), h('span', { class: 'opt-title grow' }, it.cmd.label), it.cmd.hint ? h('span', { class: 'small muted trunc' }, it.cmd.hint) : null, it.cmd.keys ? h('kbd', null, it.cmd.keys) : null)
        : resultOption(it, `pal-${i}`)
      node.setAttribute('aria-selected', String(i === active))
      node.addEventListener('mousemove', () => { if (active !== i) { active = i; mark() } })
      node.addEventListener('click', () => run(i))
      list.append(node)
    })
    if (!items.length) list.append(h('div', { class: 'pal-empty muted' }, 'No matches'))
    input.setAttribute('aria-activedescendant', items.length ? `pal-${active}` : '')
  }
  function mark() {
    list.querySelectorAll('[role=option]').forEach((n, i) => n.setAttribute('aria-selected', String(i === active)))
    input.setAttribute('aria-activedescendant', `pal-${active}`)
    list.querySelector(`#pal-${active}`)?.scrollIntoView({ block: 'nearest' })
  }
  function run(i) {
    const it = items[i]
    if (!it) return
    dlg.close()
    if (it.cmd) setTimeout(it.cmd.run, 0)
    else location.hash = it.href
  }

  const match = (q) => cmds.filter((c) => !q || c.label.toLowerCase().includes(q) || (c.hint || '').toLowerCase().includes(q)).map((cmd) => ({ group: 'Commands', cmd }))

  async function update() {
    const q = input.value.trim()
    if (ctrl) ctrl.abort()
    ctrl = new AbortController()
    items = match(q.toLowerCase())
    active = 0
    paint()
    try {
      if (q.length < 2) {
        const recent = listOf(await api.get('/meetings', { query: { limit: 5 }, signal: ctrl.signal }), 'meetings')
        items = [...items, ...recent.map((m) => ({ group: 'Recent meetings', kind: 'meeting', title: m.title || 'Untitled meeting', sub: fmtDate(m.started_at || m.created_at), href: `#/meeting/${encodeURIComponent(m.id)}` }))]
      } else {
        const found = await searchAll(q, ctrl.signal)
        items = [...items, ...found.map((f) => ({ ...f, group: f.kind === 'meeting' ? 'Meetings' : 'In transcripts' }))]
      }
      paint()
    } catch (e) { if (e.name !== 'AbortError') paint() }
  }
  const later = debounce(update, 180)
  input.addEventListener('input', () => { items = match(input.value.trim().toLowerCase()); active = 0; paint(); later() })
  input.addEventListener('keydown', (e) => {
    if (e.key === 'ArrowDown') { e.preventDefault(); active = (active + 1) % Math.max(1, items.length); mark() }
    else if (e.key === 'ArrowUp') { e.preventDefault(); active = (active - 1 + items.length) % Math.max(1, items.length); mark() }
    else if (e.key === 'Enter') { e.preventDefault(); run(active) }
  })
  dlg.addEventListener('dismissed', () => { later.cancel(); if (ctrl) ctrl.abort() })
  update()
  input.focus()
}
