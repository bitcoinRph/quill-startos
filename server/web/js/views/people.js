// People: everyone from your meetings, and a page per person with their meetings, open actions and notes.
import { api, listOf, isMissing } from '../api.js'
import { h, icon, debounce, fmtDate, toast, field, busy, initials, modal, getPref, confirmDialog, fill } from '../util.js'
import { listSkeleton, empty, notAvailable, explainError, skeleton } from '../components/states.js'
import { actionList } from '../components/actionItems.js'
import { statusBadge } from './meetings.js'

export function render(root, route, app) {
  return route.parts[1] ? person(root, route.parts[1], app) : list(root, app)
}

function avatar(name) { return h('span', { class: 'avatar', 'aria-hidden': 'true' }, initials(name)) }

function list(root, app) {
  app.setTitle('People')
  let alive = true
  let items = []
  let cursor = null
  let hasMore = false
  const q = h('input', { class: 'input', type: 'search', placeholder: 'Search people', 'aria-label': 'Search people', autocomplete: 'off' })
  const box = h('div', { 'aria-live': 'polite' })
  const more = h('div', { class: 'row', style: 'justify-content:center;margin-top:12px' })
  root.append(h('div', { class: 'page-head' }, h('div', null, h('h1', null, 'People'), h('p', { class: 'muted' }, 'Added automatically from meeting attendees and named speakers.'))),
    h('div', { class: 'toolbar', role: 'search' }, h('div', { class: 'searchbox' }, icon('search'), q)), box, more)
  box.append(listSkeleton(6))

  async function load(reset) {
    try {
      const res = await api.get('/people', { query: { q: q.value.trim(), limit: 50, cursor: reset ? undefined : cursor } })
      if (!alive) return
      items = reset ? listOf(res, 'people') : items.concat(listOf(res, 'people'))
      cursor = res && res.cursor
      hasMore = !!(res && res.has_more)
      fill(box, items.length ? h('ul', { class: 'list' }, items.map((p) => h('li', { class: 'link' }, h('a', { class: 'prow', href: `#/people/${encodeURIComponent(p.id)}` },
        avatar(p.name), h('div', { class: 'grow' }, h('div', { class: 'ptitle trunc' }, p.name), h('div', { class: 'small muted trunc' }, [p.company, p.email].filter(Boolean).join(' · '))),
        h('div', { class: 'small muted pright' }, `${p.meetings || 0} meeting${p.meetings === 1 ? '' : 's'}`, p.last_met ? h('div', null, `Last ${fmtDate(p.last_met)}`) : null)))))
        : empty(q.value ? 'No one matches' : 'No people yet', q.value ? 'Try a different name.' : 'People appear after a meeting with named attendees or speakers.', q.value ? null : { href: '#/new/recorder', label: 'Record a meeting', icon: 'mic' }))
      fill(more, hasMore ? h('button', { class: 'btn', type: 'button', onclick: () => load(false) }, 'Load more') : '')
    } catch (e) { if (alive) fill(box, isMissing(e) ? notAvailable('People') : explainError(e, { retry: () => load(true) })) }
  }
  const apply = debounce(() => load(true), 250)
  q.addEventListener('input', apply)
  load(true)
  return () => { alive = false; apply.cancel() }
}

function person(root, id, app) {
  let alive = true
  const enc = encodeURIComponent(id)
  const body = h('div', null, skeleton(4))
  root.append(h('p', null, h('a', { href: '#/people' }, '← People')), body)

  async function load() {
    try {
      const res = await api.get(`/people/${enc}`)
      if (!alive) return
      const p = res.person || res
      app.setTitle(p.name)
      paint(p, Array.isArray(res.meetings) ? res.meetings : [], Array.isArray(res.actions) ? res.actions : [])
    } catch (e) { if (alive) fill(body, e.code === 'not_found' ? empty('Person not found', 'They may have been merged into someone else.', { href: '#/people', label: 'Back to people' }) : isMissing(e) ? notAvailable('People') : explainError(e, { retry: load })) }
  }

  function paint(p, meetings, actions) {
    const name = h('input', { class: 'input', value: p.name, id: 'p-name', maxlength: 120 })
    const email = h('input', { class: 'input', type: 'email', value: p.email || '', id: 'p-email', maxlength: 200 })
    const company = h('input', { class: 'input', value: p.company || '', id: 'p-company', maxlength: 200 })
    const notes = h('textarea', { class: 'textarea', id: 'p-notes', rows: 5, placeholder: 'Private notes about this person' })
    notes.value = p.notes || ''
    const save = h('button', { class: 'btn primary', type: 'button', onclick: async () => {
      busy(save, true, 'Saving')
      try { await api.patch(`/people/${enc}`, { name: name.value.trim() || p.name, email: email.value.trim(), company: company.value.trim(), notes: notes.value }); toast('Saved', 'ok', 1500); load() } catch (e) { toast(e.message, 'error') } finally { busy(save, false) }
    } }, 'Save')
    fill(body, 
      h('div', { class: 'person-head' }, avatar(p.name), h('div', { class: 'grow' }, h('h1', null, p.name), h('p', { class: 'muted' }, [p.company, p.email].filter(Boolean).join(' · ') || 'No details yet')),
        h('button', { class: 'btn', type: 'button', onclick: () => merge(p) }, 'Merge duplicate…')),
      h('div', { class: 'person-grid' },
        h('section', null,
          h('h2', { class: 'section-title' }, 'Meetings'),
          meetings.length ? h('ul', { class: 'list' }, meetings.map((m) => h('li', { class: 'link' }, h('a', { class: 'mrow', href: `#/meeting/${encodeURIComponent(m.id || m.meeting_id)}` },
            h('span', { class: 'mtitle trunc' }, m.title || 'Untitled meeting'), m.status ? statusBadge(m.status) : null, h('span', { class: 'mmeta small muted' }, fmtDate(m.started_at || m.created_at)))))) : empty('No meetings', 'Meetings with this person show up here.'),
          h('h2', { class: 'section-title' }, 'Open action items'),
          actions.length ? actionList(actions, { myName: getPref('me', 'Me'), onRemove: load }) : h('p', { class: 'muted' }, 'Nothing open for this person.')),
        h('section', null, h('h2', { class: 'section-title' }, 'Details'), h('div', { class: 'card' }, field('Name', name), field('Email', email), field('Company', company), field('Notes', notes), save))))
  }

  async function merge(p) {
    const q = h('input', { class: 'input', type: 'search', placeholder: 'Search for the person to keep', 'aria-label': 'Search for the person to keep', autocomplete: 'off' })
    const res = h('div', { class: 'stack' })
    const dlg = modal(`Merge ${p.name}`, h('div', null, h('p', { class: 'muted' }, `Pick the person to keep. ${p.name} is merged into them and disappears from the list.`), q, res))
    const find = debounce(async () => {
      try {
        const found = listOf(await api.get('/people', { query: { q: q.value.trim(), limit: 8 } }), 'people').filter((x) => x.id !== p.id)
        fill(res, ...(found.length ? found.map((x) => h('button', { class: 'btn', type: 'button', onclick: async () => {
          if (!await confirmDialog({ title: `Merge into ${x.name}?`, body: `${p.name} is merged into ${x.name}. This cannot be undone.`, confirm: 'Merge', danger: true })) return
          try { await api.post(`/people/${enc}/merge`, { into: x.id }); dlg.close(); toast('Merged', 'ok', 1800); location.hash = `#/people/${encodeURIComponent(x.id)}` } catch (e) { toast(e.message, 'error') }
        } }, `${x.name}${x.company ? `, ${x.company}` : ''}`)) : [h('p', { class: 'muted' }, 'No one else matches.')]))
      } catch (e) { fill(res, explainError(e)) }
    }, 250)
    q.addEventListener('input', find)
    find()
    q.focus()
  }
  load()
  return () => { alive = false }
}
