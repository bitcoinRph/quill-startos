// Small helpers every settings page uses.
import { api } from '../../api.js'
import { h, clear, notice } from '../../util.js'

export const errBox = () => h('div', { 'aria-live': 'assertive' })
export const showErr = (box, e) => clear(box).append(notice('error', e.message || String(e)))
export const loading = () => h('p', { class: 'muted' }, h('span', { class: 'spinner' }), ' Loading…')

let cache = null
// GET /settings gives {settings: {key: value}}; a key only exists when its feature does.
export async function getSettings(fresh = false) {
  if (!cache || fresh) cache = (await api.get('/settings')).settings || {}
  return cache
}
export async function putSetting(key, value) {
  const res = await api.put(`/settings/${encodeURIComponent(key)}`, { value })
  if (cache) cache[key] = res.value
  return res.value
}

// A key created in this page session, only used to fill the agent snippets.
export const session = { key: '' }
