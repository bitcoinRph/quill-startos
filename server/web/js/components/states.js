// Loading, empty and "not available" states shared by every view.
import { h, icon, notice } from '../util.js'
import { isMissing, isNoLlm } from '../api.js'

export function skeleton(rows = 3) {
  const box = h('div', { class: 'skeleton', 'aria-busy': 'true', 'aria-label': 'Loading' })
  const widths = ['', 'w80', 'w60', 'w40']
  for (let i = 0; i < rows; i++) box.append(h('span', { class: `skel ${widths[i % widths.length]}` }))
  return box
}

export function listSkeleton(rows = 5) {
  return h('ul', { class: 'list', 'aria-busy': 'true', 'aria-label': 'Loading' }, Array.from({ length: rows }, () => h('li', null, h('span', { class: 'skel w60' }), h('span', { class: 'skel w40' }))))
}

// One clear next action: pass {href, label} or {onclick, label}.
export function empty(title, text, action) {
  const a = action && (action.href
    ? h('a', { class: 'btn primary', href: action.href }, action.icon ? icon(action.icon) : null, action.label)
    : h('button', { class: 'btn primary', type: 'button', onclick: action.onclick }, action.icon ? icon(action.icon) : null, action.label))
  return h('div', { class: 'empty' }, h('h2', null, title), text ? h('p', null, text) : null, a ? h('div', { class: 'row' }, a) : null)
}

export const noLlmFix = () => h('span', null, 'Connect an LLM in the StartOS action ', h('strong', null, 'Configure Notes LLM'), ', or let your agent write notes over MCP.')

export function noLlm(what = 'This needs a language model.') {
  return notice('warn', h('strong', null, `${what} `), noLlmFix(), ' ', h('a', { href: '#/settings/agents' }, 'Connect an agent'))
}

export function notAvailable(feature) {
  return notice('info', h('strong', null, `${feature} is not available on this server yet. `), 'Update Quill to the latest version in StartOS to turn it on.')
}

// Turn an error from a feature endpoint into the right explanation, or a plain error with Retry.
export function explainError(e, { feature = 'This feature', retry = null } = {}) {
  if (isNoLlm(e)) return noLlm()
  if (isMissing(e)) return notAvailable(feature)
  if (e && e.code === 'no_smtp') return notice('warn', h('strong', null, 'Email is not set up. '), 'Set an SMTP server for Quill in StartOS, then try again.')
  return notice('error', e.message || String(e), retry ? [' ', h('button', { class: 'btn sm', type: 'button', onclick: retry }, 'Retry')] : null)
}
