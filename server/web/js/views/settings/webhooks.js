import { api, listOf } from '../../api.js'
import { h, icon, clear, toast, copyText, confirmDialog, notice, field, busy } from '../../util.js'
import { errBox, showErr, loading } from './shared.js'

const EVENTS = ['meeting.started', 'meeting.ended', 'transcript.ready', 'notes.ready']
export function render(panel) {
  let alive = true
  const box = h('div'), err = errBox(), created = h('div', { 'aria-live': 'polite' })
  const url = h('input', { class: 'input', type: 'url', required: true, placeholder: 'https://example.com/hooks/quill' })
  const secret = h('input', { class: 'input', autocomplete: 'off', placeholder: 'Leave empty to let Quill generate one' })
  const boxes = EVENTS.map((ev) => [ev, h('input', { type: 'checkbox', id: `ev-${ev}`, checked: true })])
  const btn = h('button', { class: 'btn primary', type: 'submit' }, 'Add webhook')
  const form = h('form', { onsubmit: async (e) => {
    e.preventDefault()
    clear(err)
    const events = boxes.filter(([, b]) => b.checked).map(([ev]) => ev)
    if (!events.length) return showErr(err, new Error('Choose at least one event.'))
    busy(btn, true, 'Adding')
    try {
      const body = { url: url.value.trim(), events, active: true }
      if (secret.value.trim()) body.secret = secret.value.trim()
      const w = await api.post('/webhooks', body)
      url.value = ''; secret.value = ''
      clear(created)
      if (w && w.secret) created.append(h('div', { class: 'notice ok', style: 'display:block' }, h('strong', null, 'Signing secret (shown once):'),
        h('div', { class: 'secret', style: 'margin-top:8px' }, h('code', null, w.secret), h('button', { class: 'btn sm', type: 'button', onclick: () => copyText(w.secret, 'Secret copied') }, icon('copy'), 'Copy'))))
      load()
    } catch (ex) { showErr(err, ex) } finally { busy(btn, false) }
  } },
  field('Endpoint URL', url), field('Signing secret', secret, 'Deliveries follow Standard Webhooks: webhook-id, webhook-timestamp and webhook-signature headers.'),
  h('fieldset', { style: 'border:0;padding:0;margin:0 0 12px' }, h('legend', { class: 'label', style: 'padding:0;margin-bottom:6px' }, 'Events'),
    h('div', { class: 'events-grid' }, boxes.map(([ev, b]) => h('div', { class: 'check' }, b, h('label', { for: `ev-${ev}`, class: 'mono small' }, ev))))),
  btn)

  async function load() {
    try {
      const list = listOf(await api.get('/webhooks'), 'webhooks')
      if (!alive) return
      clear(box).append(list.length ? h('div', { class: 'tablewrap' }, h('table', { class: 't' },
        h('thead', null, h('tr', null, ['URL', 'Events', ''].map((x) => h('th', { scope: 'col' }, x)))),
        h('tbody', null, list.map((w) => h('tr', null,
          h('td', { class: 'mono small' }, w.url),
          h('td', null, h('div', { class: 'chips' }, (w.events || []).map((ev) => h('span', { class: 'chip' }, ev)))),
          h('td', null, h('button', { class: 'btn danger sm', type: 'button', 'aria-label': `Delete webhook ${w.url}`, onclick: async () => {
            if (!await confirmDialog({ title: 'Delete this webhook?', body: w.url, confirm: 'Delete', danger: true })) return
            try { await api.del(`/webhooks/${encodeURIComponent(w.id)}`); toast('Webhook deleted', 'ok', 2000); load() } catch (ex) { showErr(err, ex) }
          } }, 'Delete'))))))) : h('p', { class: 'muted' }, 'No webhooks yet.'))
    } catch (ex) { if (alive) showErr(err, ex) }
  }
  panel.append(h('div', { class: 'card' }, h('h2', null, 'Add a webhook'), form, err, created),
    h('div', { class: 'card' }, h('h2', null, 'Webhooks'), box))
  box.append(loading())
  load()
  return () => { alive = false }
}

