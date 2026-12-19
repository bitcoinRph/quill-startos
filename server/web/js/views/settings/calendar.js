import { api, listOf, isMissing } from '../../api.js'
import { h, icon, toast, field, busy, fmtDate, switchEl, confirmDialog, fill, clear } from '../../util.js'
import { errBox, showErr, loading } from './shared.js'
import { notAvailable } from '../../components/states.js'

export function render(panel) {
  let alive = true
  const box = h('div'), err = errBox()
  const name = h('input', { class: 'input', required: true, maxlength: 80, placeholder: 'Work calendar' })
  const url = h('input', { class: 'input', type: 'url', required: true, placeholder: 'https://calendar.example.com/feed.ics', autocomplete: 'off' })
  const auto = h('input', { type: 'checkbox', id: 'cal-auto', checked: true })
  const add = h('button', { class: 'btn primary', type: 'submit' }, 'Add feed')
  const host = (u) => { try { return new URL(u).host } catch { return '' } }

  async function load() {
    try {
      const feeds = listOf(await api.get('/calendar/feeds'), 'feeds')
      if (!alive) return
      fill(box, feeds.length ? h('ul', { class: 'list' }, feeds.map((f) => h('li', null,
        h('div', { class: 'row between' },
          h('div', null, h('strong', null, f.name), h('div', { class: 'small muted' }, `${host(f.url)} · ${f.last_sync ? `synced ${fmtDate(f.last_sync)}` : 'not synced yet'}`)),
          h('div', { class: 'row' },
            switchEl('Auto-join', !!f.auto_join, async (on, input) => { try { await api.patch(`/calendar/feeds/${encodeURIComponent(f.id)}`, { auto_join: on }) } catch (e) { input.checked = !on; toast(e.message, 'error') } }),
            h('button', { class: 'btn sm', type: 'button', onclick: async (e) => {
              const btn = e.currentTarget
              busy(btn, true, 'Syncing')
              try { await api.post(`/calendar/feeds/${encodeURIComponent(f.id)}/sync`); toast('Calendar synced', 'ok', 1800) } catch (ex) { toast(ex.message, 'error') }
              load()
            } }, 'Sync now'),
            h('button', { class: 'btn danger sm', type: 'button', 'aria-label': `Remove ${f.name}`, onclick: async () => {
              if (!await confirmDialog({ title: 'Remove this calendar feed?', body: f.name, confirm: 'Remove', danger: true })) return
              try { await api.del(`/calendar/feeds/${encodeURIComponent(f.id)}`); load() } catch (ex) { showErr(err, ex) }
            } }, 'Remove'))),
        f.last_error ? h('div', { class: 'notice error', style: 'margin:8px 0 0' }, icon('warn'), h('div', { class: 'grow' }, `Last sync failed: ${f.last_error}`)) : null)))
        : h('p', { class: 'muted' }, 'No calendar feeds yet. Add the secret iCal link of your calendar below.'))
    } catch (e) { if (alive) fill(box, isMissing(e) ? notAvailable('Calendar feeds') : h('p', { class: 'muted' }, e.message)) }
  }

  const form = h('form', { onsubmit: async (e) => {
    e.preventDefault()
    busy(add, true, 'Adding')
    try { await api.post('/calendar/feeds', { name: name.value.trim(), url: url.value.trim(), auto_join: auto.checked }); name.value = ''; url.value = ''; clearErr(); toast('Feed added', 'ok', 1800); load() } catch (ex) { showErr(err, ex) } finally { busy(add, false) }
  } }, field('Name', name), field('iCal link (http or https)', url, 'Feeds sync every 5 minutes. Events with a link on one of your Jitsi servers get the notetaker automatically when auto-join is on.'),
  h('div', { class: 'check', style: 'margin-bottom:12px' }, auto, h('label', { for: 'cal-auto' }, 'Auto-join meetings from this feed')), err, add)
  const clearErr = () => clear(err)
  panel.append(h('div', { class: 'card' }, h('h2', null, 'Calendar feeds'), box), h('div', { class: 'card' }, h('h2', null, 'Add a feed'), form))
  box.append(loading())
  load()
  return () => { alive = false }
}
