// Settings: one page, a tab per topic; each tab is its own module.
import { h, tabList } from '../../util.js'

const TABS = [
  { id: 'general', label: 'General', load: () => import('./general.js') },
  { id: 'calendar', label: 'Calendar', load: () => import('./calendar.js') },
  { id: 'destinations', label: 'Destinations', load: () => import('./destinations.js') },
  { id: 'voices', label: 'Voices', load: () => import('./voices.js') },
  { id: 'vocabulary', label: 'Vocabulary', load: () => import('./vocabulary.js') },
  { id: 'recipes', label: 'Recipes', load: () => import('./recipes.js') },
  { id: 'templates', label: 'Templates', load: () => import('./templates.js') },
  { id: 'ai', label: 'Agent brief', load: () => import('./ai.js') },
  { id: 'agents', label: 'Connect agents', load: () => import('./agents.js') },
  { id: 'keys', label: 'API keys', load: () => import('./keys.js') },
  { id: 'webhooks', label: 'Webhooks', load: () => import('./webhooks.js') },
  { id: 'status', label: 'Status', load: () => import('./status.js') },
]

export function render(root, route, app) {
  app.setTitle('Settings')
  const tab = TABS.find((t) => t.id === route.parts[1]) || TABS[0]
  let dispose = null
  let alive = true
  const panel = h('div', { role: 'tabpanel', 'aria-label': tab.label })
  const tabs = tabList({ label: 'Settings sections', cls: 'wrap', tabs: TABS, selected: tab.id, onSelect: (id) => { location.hash = `#/settings/${id}` } })
  root.append(h('div', { class: 'page-head' }, h('h1', null, 'Settings')), tabs.el, panel)
  tabs.el.querySelector('[aria-selected="true"]')?.scrollIntoView({ inline: 'center', block: 'nearest' })
  tab.load().then((mod) => { if (alive) dispose = mod.render(panel) })
  return () => { alive = false; if (typeof dispose === 'function') dispose() }
}
