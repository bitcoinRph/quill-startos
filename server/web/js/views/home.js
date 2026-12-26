// Home: what is live, what is coming up, recent meetings and open action items.
import { api, listOf, isMissing } from '../api.js'
import { h, icon, fmtDate, fmtDuration, fmtDay, fmtTime, switchEl, toast, getPref, busy, fill } from '../util.js'
import { joinWithBot } from '../flows.js'
import { recorder } from '../recorder.js'
import { prompt } from '../recordStart.js'
import { listSkeleton, empty, skeleton } from '../components/states.js'
import { actionList } from '../components/actionItems.js'
import { statusBadge, captureWarning } from './meetings.js'

export function render(root, route, app) {
  app.setTitle('Home')
  let alive = true
  let timer = null
  const live = h('div', { class: 'live-slot', 'aria-live': 'polite' })
  const upcoming = h('div')
  const calendar = h('section', { 'aria-labelledby': 'h-up', hidden: true }, h('h2', { id: 'h-up', class: 'section-title' }, 'Upcoming'), upcoming)
  const actions = h('div')
  const recent = h('div')
  const drafts = h('section', { 'aria-label': 'Drafts to review', hidden: true })

  root.append(
    h('div', { class: 'page-head' }, h('h1', null, 'Home'),
      h('a', { class: 'btn', href: '#/new/recorder' }, icon('mic'), 'More ways to record')),
    !recorder.active && h('p', { class: 'muted' }, 'Tell everyone first. ', prompt()),
    live, drafts,
    h('div', { class: 'home-grid' },
      calendar,
      h('section', { 'aria-labelledby': 'h-act' }, h('div', { class: 'row between' }, h('h2', { id: 'h-act', class: 'section-title' }, 'Open action items'), h('a', { class: 'small', href: '#/actions' }, 'See all')), actions)),
    h('section', { 'aria-labelledby': 'h-rec' }, h('div', { class: 'row between' }, h('h2', { id: 'h-rec', class: 'section-title' }, 'Recent meetings'), h('a', { class: 'small', href: '#/meetings' }, 'See all')), recent))
  upcoming.append(skeleton(3)); actions.append(skeleton(3)); recent.append(listSkeleton(4))

  async function loadLive() {
    const slots = []
    try {
      for (const m of listOf(await api.get('/meetings', { query: { status: 'live', limit: 5 } }), 'meetings')) {
        let room = ''
        try { room = getPref(`room.${m.id}`, '') } catch { room = '' }
        slots.push(banner('Live now', m.title || 'Untitled meeting', room || `#/meeting/${encodeURIComponent(m.id)}`, room ? 'Open room' : 'Open meeting', `#/meeting/${encodeURIComponent(m.id)}`))
      }
    } catch { /* the banner is optional */ }
    // A share picker can close while the live-meetings request is in flight.
    if (recorder.active) slots.unshift(banner(recorder.soundLabel, recorder.title || 'Recorder', '#/new/recorder', 'Open recorder'))
    if (alive) fill(live, ...slots)
  }

  function banner(kicker, title, href, label, secondary) {
    return h('div', { class: 'live-banner' }, h('span', { class: 'dot pulse' }),
      h('div', { class: 'grow' }, h('div', { class: 'small' }, kicker), h('div', { class: 'live-title trunc' }, title)),
      secondary ? h('a', { class: 'btn sm', href: secondary }, 'Transcript') : null,
      h('a', { class: 'btn primary sm', href }, label))
  }

  async function loadUpcoming() {
    const bot = await api.get('/bot').catch(() => null)
    if (!alive || !bot?.enabled) return
    calendar.hidden = false
    try {
      const [ev, fd] = await Promise.all([api.get('/calendar/events'), api.get('/calendar/feeds').catch(() => null)])
      if (!alive) return
      const feeds = new Map(listOf(fd, 'feeds').map((f) => [f.id, f]))
      const events = listOf(ev, 'events')
      if (!events.length) {
        fill(upcoming, empty('Nothing on the calendar', feeds.size ? 'No events in the next 7 days.' : 'Add a calendar feed and Quill joins your Jitsi meetings by itself.', feeds.size ? null : { href: '#/settings/calendar', label: 'Add a calendar feed', icon: 'calendar' }))
        return
      }
      const groups = new Map()
      for (const e of events) { const d = fmtDay(e.starts_at); groups.set(d, [...(groups.get(d) || []), e]) }
      fill(upcoming, ...[...groups].map(([day, list]) => h('div', { class: 'ev-day' }, h('h3', { class: 'small muted' }, day), h('ul', { class: 'list' }, list.map((e) => eventRow(e, feeds.get(e.feed_id)))))))
    } catch (e) {
      fill(upcoming, isMissing(e)
        ? empty('Calendar is not available yet', 'Update Quill in StartOS to see upcoming meetings here.')
        : empty('Could not load the calendar', e.message, { onclick: loadUpcoming, label: 'Try again' }))
    }
  }

  function eventRow(e, feed) {
    const auto = e.auto_join ?? (feed ? !!feed.auto_join : false)
    const join = e.url && !e.meeting_id ? h('button', { class: 'btn sm', type: 'button', onclick: async (ev) => {
      const btn = ev.currentTarget
      busy(btn, true, 'Joining')
      try { location.hash = await joinWithBot(e.url, e.title) } catch (err) { toast(err.message, 'error'); busy(btn, false) }
    } }, icon('video'), 'Join now') : null
    return h('li', { class: 'ev' },
      h('div', { class: 'ev-time mono' }, fmtTime(e.starts_at)),
      h('div', { class: 'grow' }, h('div', { class: 'ev-title' }, e.title || 'Untitled event'),
        h('div', { class: 'small muted' }, `${fmtTime(e.starts_at)} to ${fmtTime(e.ends_at)}`, (e.attendees || []).length ? `, ${(e.attendees || []).length} ${(e.attendees || []).length === 1 ? 'attendee' : 'attendees'}` : '', e.url ? '' : ', no Jitsi link')),
      h('div', { class: 'ev-tools' },
        e.meeting_id ? h('a', { class: 'btn sm', href: `#/meeting/${encodeURIComponent(e.meeting_id)}` }, 'Open') : join,
        e.url ? switchEl('Auto-join', auto, async (on, input) => {
          try { await api.patch(`/calendar/events/${encodeURIComponent(e.id)}`, { auto_join: on }) } catch (err) { input.checked = !on; toast(err.message, 'error') }
        }) : null))
  }

  async function loadActions() {
    try {
      const res = await api.get('/actions', { query: { done: 'false', limit: 8 } })
      if (!alive) return
      const items = listOf(res, 'actions')
      fill(actions, items.length ? actionList(items, { myName: getPref('me', 'Me'), onRemove: loadActions, onChange: (i) => { if (i.done) loadActions() } })
        : empty('Nothing open', 'Action items from your meeting notes show up here.'))
    } catch (e) {
      fill(actions, isMissing(e) ? empty('Action items are not available yet', 'Update Quill in StartOS to track them here.') : empty('Could not load action items', e.message, { onclick: loadActions, label: 'Try again' }))
    }
  }

  // Names from the session-only list belong to this view, not the meeting
  // objects used for links, search and exports. Either list may arrive first.
  let draftNames = new Map()
  const recentTitles = new Map()
  function recentTitle(m) {
    const el = h('span', { class: 'mtitle trunc' }, draftNames.get(m.id) || m.title || 'Untitled meeting')
    recentTitles.set(m.id, { el, title: m.title })
    return el
  }

  async function loadRecent() {
    try {
      const items = listOf(await api.get('/meetings', { query: { limit: 6 } }), 'meetings')
      if (!alive) return
      fill(recent, items.length
        ? h('ul', { class: 'list' }, items.map((m) => h('li', { class: 'link' }, h('a', { class: 'mrow', href: `#/meeting/${encodeURIComponent(m.id)}` },
          recentTitle(m), statusBadge(m.status),
          captureWarning(m) ? h('span', { class: 'small' }, captureWarning(m)) : null,
          h('span', { class: 'mmeta small muted' }, fmtDate(m.started_at || m.created_at), m.duration_ms ? ` · ${fmtDuration(m.duration_ms)}` : '')))))
        : empty('No meetings yet', 'Choose Record a call to start.'))
    } catch (e) { fill(recent, empty('Could not load meetings', e.message, { onclick: loadRecent, label: 'Try again' })) }
  }

  let previous = ''
  async function loadDrafts() {
    try {
      const items = listOf(await api.get('/meetings/drafts'), 'meetings')
      const key = JSON.stringify(items)
      if (!alive || key === previous) return
      previous = key
      draftNames = new Map(items.map(m => [m.id, m.title]))
      for (const [id, { el, title }] of recentTitles) el.textContent = draftNames.get(id) || title || 'Untitled meeting'
      drafts.hidden = !items.length
      fill(drafts, h('h2', { class: 'section-title' }, `${items.length} ${items.length === 1 ? 'draft' : 'drafts'} to review`),
        h('ul', { class: 'list' }, items.map(m => h('li', { class: 'link' },
          h('a', { class: 'mrow', href: `#/meeting/${encodeURIComponent(m.id)}` },
            h('span', { class: 'mtitle' }, m.title), h('span', { class: 'small muted' }, fmtDate(m.started_at || m.created_at)))))))
    } catch { /* Keep the last list during an outage. */ }
  }

  loadLive(); loadDrafts(); loadUpcoming(); loadActions(); loadRecent()
  timer = setInterval(() => { if (!document.hidden) { loadLive(); loadDrafts() } }, 10000)
  const onRec = () => {
    if (!recorder.active) fill(live)
    loadLive()
  }
  recorder.addEventListener('change', onRec)
  return () => { alive = false; clearInterval(timer); recorder.removeEventListener('change', onRec) }
}
