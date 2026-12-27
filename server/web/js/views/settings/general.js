import { api, isMissing } from '../../api.js'
import { h, toast, field, getPref, setPref, currentTheme, applyTheme, saveBlob, busy, fmtDate } from '../../util.js'
import { putSetting } from './shared.js'

export function render(panel) {
  let alive = true
  const me = h('input', { class: 'input', value: getPref('me', 'Me'), maxlength: 60, style: 'max-width:320px' })
  me.addEventListener('change', () => { setPref('me', me.value.trim() || 'Me'); toast('Saved', 'ok', 1500) })
  const theme = h('select', { class: 'select', 'aria-label': 'Theme', style: 'max-width:320px' }, ['system', 'light', 'dark'].map((t) => h('option', { value: t, selected: currentTheme() === t }, t[0].toUpperCase() + t.slice(1))))
  theme.addEventListener('change', () => applyTheme(theme.value))
  const roomsBox = h('div')
  const since = h('input', { class: 'input', type: 'date', id: 'export-since', style: 'max-width:200px' })
  const exportBtn = h('button', { class: 'btn', type: 'button', onclick: async () => {
    busy(exportBtn, true, 'Preparing')
    try { saveBlob(await api.get('/export', { query: { since: since.value || undefined }, as: 'blob' }), `quill-export-${new Date().toISOString().slice(0, 10)}.zip`) } catch (e) { toast(isMissing(e) ? 'Export is not available on this server yet.' : e.message, 'error') } finally { busy(exportBtn, false) }
  } }, 'Download .zip')

  panel.append(
    h('div', { class: 'card' }, h('h2', null, 'This browser'),
      field('Your name in recordings', me, 'Labels your microphone when you record from this browser. Stored only in this browser.'), field('Theme', theme)),
    roomsBox,
    h('div', { class: 'card' }, h('h2', null, 'Export everything'),
      h('p', { class: 'muted' }, 'One folder per meeting with notes.md, transcript.md, transcript.json and meta.json.'),
      field('Only meetings since', since, `Leave empty for every meeting. Today is ${fmtDate(new Date())}.`), exportBtn),
    h('div', { class: 'card' }, h('h2', null, 'Install as an app'),
      h('p', { class: 'muted' }, 'Quill works as an installable web app. In Chrome, Edge or Safari, open the browser menu and choose Install or Add to Home Screen. Recording needs the HTTPS address of your server.')))

  const config = api.get('/settings')
  config.then(({ auto_notes }) => {
    if (alive && auto_notes === false) roomsBox.append(h('div', { class: 'card' },
      h('h2', null, 'Notes are not written by themselves'),
      h('p', null, 'In StartOS, open Quill → Actions → Configure Notes LLM. Choose a model and turn on Write notes automatically. You can also start a draft by hand.')))
  }).catch(() => {})
  Promise.all([config, api.get('/jitsi')]).then(([{ settings }, info]) => {
    if (!alive || !('jitsi.default_domain' in settings) || !(info.domains || []).length) return
    const sel = h('select', { class: 'select', id: 'jitsi-dom', style: 'max-width:320px' }, (info.domains || []).map((d) => h('option', { value: d, selected: d === (settings['jitsi.default_domain'] || info.default_domain) }, d)))
    sel.addEventListener('change', async () => { try { await putSetting('jitsi.default_domain', sel.value); toast('Saved', 'ok', 1500) } catch (e) { toast(e.message, 'error') } })
    roomsBox.append(h('div', { class: 'card' }, h('h2', null, 'Meeting rooms'), field('Jitsi server for new rooms', sel, 'The servers come from the StartOS action Configure Jitsi.')))
  }).catch(() => { /* rooms are optional */ })
  return () => { alive = false }
}
