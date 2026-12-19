// Ask Quill: a chat that streams answers from POST /ask (Server-Sent Events over a POST response).
// Used on the meeting page, in the meeting-room drawer and on the Ask page.
import { api, stream, listOf, isMissing, isNoLlm } from '../api.js'
import { h, icon, fill, fmtClock, clear } from '../util.js'
import { renderMarkdown } from '../md.js'
import { noLlm, notAvailable } from './states.js'

let recipeCache = null
export async function loadRecipes() {
  if (recipeCache) return recipeCache
  try { recipeCache = listOf(await api.get('/recipes'), 'recipes') } catch { recipeCache = [] }
  return recipeCache
}
export const clearRecipeCache = () => { recipeCache = null }

export function createChat({ meetingId = null, onCite, onThread = () => {}, history = false, placeholder = 'Ask about this meeting' }) {
  let threadId = null
  let ctrl = null
  let streaming = false
  const log = h('div', { class: 'chat-log', role: 'log', 'aria-live': 'polite', 'aria-label': 'Conversation' })
  const input = h('textarea', { class: 'textarea chat-input', rows: 1, placeholder, 'aria-label': 'Question for Quill', maxlength: 2000 })
  const send = h('button', { class: 'btn primary', type: 'submit' }, icon('send'), 'Ask')
  const recipes = h('div', { class: 'chips recipes', role: 'group', 'aria-label': 'Saved prompts' })
  const histSel = h('select', { class: 'select', 'aria-label': 'Earlier conversations', onchange: () => { if (histSel.value) openThread(histSel.value); else reset() } })
  const head = history ? h('div', { class: 'chat-head row' }, histSel, h('button', { class: 'btn sm', type: 'button', onclick: () => reset() }, icon('plus'), 'New chat')) : null
  const form = h('form', { class: 'chat-form', onsubmit: (e) => { e.preventDefault(); if (streaming) return; const q = input.value.trim(); if (q) ask(q) } }, input, send)
  const el = h('div', { class: 'chat' }, head, log, recipes, form)

  input.addEventListener('keydown', (e) => { if (e.key === 'Enter' && !e.shiftKey && !e.isComposing) { e.preventDefault(); form.requestSubmit() } })
  input.addEventListener('input', () => { input.style.height = 'auto'; input.style.height = `${Math.min(input.scrollHeight, 140)}px` })

  function resolveCite(ms, title, citations) {
    const same = citations.filter((c) => !title || c.title === title)
    const hit = same.find((c) => Math.abs(c.start_ms - ms) < 1500) || same[0]
    return { meeting_id: hit ? hit.meeting_id : meetingId, start_ms: ms, title: title || (hit && hit.title) || '' }
  }

  function answerNode(text, citations) {
    const box = h('div', { class: 'md chat-answer' })
    box.append(renderMarkdown(text))
    box.addEventListener('click', (e) => { const b = e.target.closest('button.cite'); if (b) onCite(resolveCite(Number(b.dataset.ms), b.dataset.title || '', citations)) })
    return box
  }

  function sources(citations) {
    if (!citations.length) return null
    return h('div', { class: 'chips sources', 'aria-label': 'Sources' }, citations.map((c) => h('button', { class: 'chip cite', type: 'button', onclick: () => onCite({ meeting_id: c.meeting_id, start_ms: c.start_ms, title: c.title }) },
      c.title ? `${c.title} ` : '', fmtClock(c.start_ms))))
  }

  function addMessage(role, content, citations = []) {
    const body = role === 'user' ? h('p', null, content) : answerNode(content, citations)
    const msg = h('div', { class: `msg ${role}` }, h('div', { class: 'bubble' }, body, role === 'assistant' ? sources(citations) : null))
    log.append(msg)
    msg.scrollIntoView({ block: 'nearest' })
    return msg
  }

  function setStreaming(on) {
    streaming = on
    fill(send, icon(on ? 'stop' : 'send'), on ? 'Stop' : 'Ask')
    send.type = on ? 'button' : 'submit'
    send.onclick = on ? () => ctrl && ctrl.abort() : null
    input.disabled = false
  }

  async function ask(question, recipe = null) {
    log.querySelector('.chat-empty')?.remove()
    addMessage('user', question)
    input.value = ''
    input.style.height = 'auto'
    const msg = h('div', { class: 'msg assistant' }, h('div', { class: 'bubble' }, h('p', { class: 'muted thinking' }, h('span', { class: 'spinner' }), ' Thinking')))
    log.append(msg)
    msg.scrollIntoView({ block: 'nearest' })
    const bubble = msg.firstChild
    let text = ''
    let citations = []
    let frame = 0
    const paint = () => { frame = 0; fill(bubble, answerNode(text, citations)) }
    ctrl = new AbortController()
    setStreaming(true)
    try {
      await stream('/ask', { question, meeting_id: meetingId || undefined, thread_id: threadId || undefined, recipe_id: recipe ? recipe.id : undefined }, {
        signal: ctrl.signal,
        onEvent: (name, d) => {
          if (name === 'delta') { text += d.text || ''; if (!frame) frame = requestAnimationFrame(paint) }
          else if (name === 'done') {
            citations = d.citations || []
            if (d.thread_id && d.thread_id !== threadId) { threadId = d.thread_id; onThread(threadId); if (history) loadHistory(threadId) }
          } else if (name === 'error') throw Object.assign(new Error(d.message || 'Quill could not answer.'), { code: d.code })
        },
      })
      cancelAnimationFrame(frame)
      fill(bubble, text ? answerNode(text, citations) : h('p', { class: 'muted' }, 'No answer came back. Try rephrasing the question.'), sources(citations))
    } catch (e) {
      cancelAnimationFrame(frame)
      if (e.name === 'AbortError') {
        fill(bubble, text ? answerNode(text, citations) : h('p', { class: 'muted' }, 'Stopped.'), text ? h('p', { class: 'small muted' }, 'Stopped.') : null)
      } else if (isNoLlm(e)) { msg.remove(); log.append(h('div', { class: 'msg system' }, noLlm('Ask Quill needs a language model.'))) }
      else if (isMissing(e)) { msg.remove(); log.append(h('div', { class: 'msg system' }, notAvailable('Ask Quill'))) }
      else fill(bubble, h('p', { class: 'chat-err' }, e.message), h('button', { class: 'btn sm', type: 'button', onclick: () => { msg.previousSibling?.remove(); msg.remove(); ask(question, recipe) } }, 'Try again'))
    } finally { setStreaming(false); ctrl = null; msg.scrollIntoView({ block: 'nearest' }) }
  }

  function showEmpty() {
    fill(log, h('div', { class: 'chat-empty' }, h('p', null, meetingId ? 'Ask anything about this meeting. Answers cite the moment they come from.' : 'Ask anything across all your meetings. Answers link to the meeting and the time.')))
  }

  function reset() { threadId = null; onThread(null); showEmpty(); if (history) histSel.value = ''; input.focus() }

  async function openThread(id) {
    fill(log, h('span', { class: 'skel' }), h('span', { class: 'skel w60' }))
    try {
      const t = await api.get(`/ask/threads/${encodeURIComponent(id)}`)
      threadId = id
      onThread(id)
      clear(log)
      for (const m of listOf(t, 'messages')) addMessage(m.role === 'user' ? 'user' : 'assistant', m.content || '', m.citations || m.citations_json || [])
      if (!log.children.length) showEmpty()
      log.scrollTop = log.scrollHeight
    } catch (e) { fill(log, h('p', { class: 'chat-err' }, e.message)) }
  }

  async function loadHistory(selected) {
    if (!history) return
    try {
      const list = listOf(await api.get('/ask/threads', { query: { meeting_id: meetingId } }), 'threads')
      fill(histSel, h('option', { value: '' }, list.length ? 'New conversation' : 'No earlier conversations'),
        ...list.map((t) => h('option', { value: t.id, selected: t.id === selected }, t.title || 'Untitled conversation')))
    } catch { fill(histSel, h('option', { value: '' }, 'History unavailable')) }
  }

  loadRecipes().then((all) => {
    const scope = meetingId ? ['meeting', 'any'] : ['library', 'any']
    for (const r of all.filter((x) => scope.includes(x.scope))) {
      recipes.append(h('button', { class: 'chip recipe', type: 'button', title: r.prompt, onclick: () => { if (!streaming) ask(r.name, r) } }, r.name))
    }
  })
  showEmpty()
  loadHistory(null)

  return { el, ask, reset, openThread, focus: () => input.focus(), get threadId() { return threadId }, destroy: () => { if (ctrl) ctrl.abort() } }
}
