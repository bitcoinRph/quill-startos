// Actions: every action item, filtered by owner and state.
import { api, listOf, isMissing } from '../api.js'
import { h, getPref, fill } from '../util.js'
import { actionList, addActionForm } from '../components/actionItems.js'
import { listSkeleton, empty, notAvailable, explainError } from '../components/states.js'

const saved = { done: 'false', owner: '' }
const STATES = [['false', 'Open'], ['true', 'Done'], ['', 'All']]

export function render(root, route, app) {
  app.setTitle('Actions')
  let alive = true
  let items = []
  let cursor = null
  let hasMore = false
  const owners = new Set()
  const ownerSel = h('select', { class: 'select', 'aria-label': 'Filter by owner', onchange: () => { saved.owner = ownerSel.value; load(true) } })
  const seg = h('div', { class: 'segmented', role: 'group', 'aria-label': 'Show' }, STATES.map(([v, label]) => h('button', { class: 'seg-btn', type: 'button', 'aria-pressed': String(saved.done === v), dataset: { v }, onclick: () => {
    saved.done = v
    seg.querySelectorAll('button').forEach((b) => b.setAttribute('aria-pressed', String(b.dataset.v === v)))
    load(true)
  } }, label)))
  const box = h('div', { 'aria-live': 'polite' })
  const more = h('div', { class: 'row', style: 'justify-content:center;margin-top:12px' })

  root.append(h('div', { class: 'page-head' }, h('div', null, h('h1', null, 'Actions'), h('p', { class: 'muted' }, 'Everything you or someone else committed to, from all meetings.'))),
    addActionForm({ onAdded: () => load(true) }), h('div', { class: 'toolbar' }, seg, ownerSel), box, more)
  box.append(listSkeleton(5))

  function paintOwners() {
    fill(ownerSel, h('option', { value: '' }, 'Everyone'), ...[...owners].sort().map((o) => h('option', { value: o, selected: o === saved.owner }, o)))
  }

  async function load(reset) {
    try {
      const res = await api.get('/actions', { query: { done: saved.done, owner: saved.owner, limit: 50, cursor: reset ? undefined : cursor } })
      if (!alive) return
      const got = listOf(res, 'actions')
      items = reset ? got : items.concat(got)
      cursor = res && res.cursor
      hasMore = !!(res && res.has_more)
      for (const i of items) if (i.owner) owners.add(i.owner)
      paintOwners()
      fill(box, items.length ? actionList(items, { myName: getPref('me', 'Me'), onRemove: () => load(true), onChange: (i) => { if ((saved.done === 'false' && i.done) || (saved.done === 'true' && !i.done)) setTimeout(() => load(true), 400) } })
        : empty(saved.done === 'false' ? 'Nothing open' : 'No action items here', saved.owner ? `No ${saved.done === 'false' ? 'open ' : ''}items for ${saved.owner}.` : 'Action items from your meeting notes appear here, or add one above.'))
      fill(more, hasMore ? h('button', { class: 'btn', type: 'button', onclick: () => load(false) }, 'Load more') : '')
    } catch (e) { if (alive) fill(box, isMissing(e) ? notAvailable('Action items') : explainError(e, { retry: () => load(true) })) }
  }
  load(true)
  return () => { alive = false }
}
