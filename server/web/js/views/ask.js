// Ask: chat across all meetings, with thread history and citations that open the meeting at the cited time.
import { api, listOf, isMissing } from '../api.js'
import { h, icon, toast, confirmDialog, fmtDate, fill } from '../util.js'
import { createChat } from '../components/chat.js'
import { notAvailable } from '../components/states.js'

export function render(root, route, app) {
  app.setTitle('Ask')
  let alive = true
  let threads = []
  let current = route.parts[1] || null
  const rail = h('ul', { class: 'thread-list', 'aria-label': 'Conversations' })
  const select = h('select', { class: 'select thread-select', 'aria-label': 'Conversations', onchange: () => { if (select.value) open(select.value); else chat.reset() } })
  const chat = createChat({
    meetingId: null, placeholder: 'Ask across all your meetings',
    onCite: (c) => { if (c.meeting_id) location.hash = `#/meeting/${encodeURIComponent(c.meeting_id)}?t=${c.start_ms}`; else toast('That source is not linked to a meeting.', 'error') },
    onThread: (tid) => { current = tid; paint(); if (tid && !threads.some((t) => t.id === tid)) loadThreads() },
  })

  root.append(h('div', { class: 'page-head' }, h('div', null, h('h1', null, 'Ask'), h('p', { class: 'muted' }, 'Questions across every meeting. Answers cite the meeting and the time.')),
    h('div', { class: 'row' }, h('button', { class: 'btn', type: 'button', onclick: () => { chat.reset(); location.hash = '#/ask' } }, icon('plus'), 'New chat'))),
  h('div', { class: 'ask-grid' }, h('aside', { class: 'ask-rail', 'aria-label': 'History' }, h('h2', { class: 'section-title' }, 'History'), rail, select), h('section', { class: 'ask-main', 'aria-label': 'Conversation' }, chat.el)))

  function paint() {
    fill(rail, ...(threads.length ? threads.map((t) => h('li', { class: t.id === current ? 'on' : '' },
      h('button', { class: 'thread', type: 'button', 'aria-current': t.id === current ? 'true' : null, onclick: () => open(t.id) }, h('span', { class: 'trunc' }, t.title || 'Untitled conversation'), h('span', { class: 'small muted' }, fmtDate(t.updated_at || t.created_at))),
      h('button', { class: 'btn ghost icon-btn sm', type: 'button', 'aria-label': `Delete conversation: ${t.title || 'Untitled'}`, onclick: () => remove(t) }, icon('trash')))) : [h('li', { class: 'small muted pad' }, 'No conversations yet.')]))
    fill(select, h('option', { value: '' }, threads.length ? 'New conversation' : 'No conversations yet'), ...threads.map((t) => h('option', { value: t.id, selected: t.id === current }, t.title || 'Untitled conversation')))
  }
  function open(tid) { current = tid; paint(); chat.openThread(tid); history.replaceState(null, '', `#/ask/${encodeURIComponent(tid)}`) }
  async function remove(t) {
    if (!await confirmDialog({ title: 'Delete this conversation?', body: t.title || 'Untitled conversation', confirm: 'Delete', danger: true })) return
    try { await api.del(`/ask/threads/${encodeURIComponent(t.id)}`); threads = threads.filter((x) => x.id !== t.id); if (current === t.id) { chat.reset(); history.replaceState(null, '', '#/ask') } paint() } catch (e) { toast(e.message, 'error') }
  }
  async function loadThreads() {
    try { threads = listOf(await api.get('/ask/threads'), 'threads').filter((t) => !t.meeting_id); if (alive) paint() } catch (e) {
      if (isMissing(e) && alive) fill(root, h('div', { class: 'page-head' }, h('h1', null, 'Ask')), notAvailable('Ask Quill'))
    }
  }
  paint()
  loadThreads()
  if (current) chat.openThread(current)
  return () => { alive = false; chat.destroy() }
}
