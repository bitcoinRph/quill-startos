import { api, listOf, isMissing } from '../../api.js'
import { h, icon, toast, field, busy, fmtDate, switchEl, confirmDialog, fill, clear } from '../../util.js'
import { errBox, showErr, loading } from './shared.js'
import { notAvailable, explainError } from '../../components/states.js'

export function render(panel) {
  let alive = true
  const box = h('div'), err = errBox(), testOut = h('div', { 'aria-live': 'polite' })
  const kind = h('select', { class: 'select', id: 'dst-kind' }, h('option', { value: 'slack' }, 'Slack, Mattermost or Discord webhook'), h('option', { value: 'email' }, 'Email'))
  const name = h('input', { class: 'input', required: true, maxlength: 80, placeholder: 'Team channel' })
  const hook = h('input', { class: 'input', type: 'url', placeholder: 'https://hooks.slack.com/services/…', autocomplete: 'off' })
  const to = h('input', { class: 'input', placeholder: 'ana@example.com, ben@example.com', autocomplete: 'off' })
  const hookField = field('Webhook URL', hook, 'Discord needs the /slack suffix on its webhook URL.')
  const toField = field('Send to', to, 'Separate addresses with commas. Email needs an SMTP server set in StartOS.')
  toField.hidden = true
  kind.addEventListener('change', () => { hookField.hidden = kind.value !== 'slack'; toField.hidden = kind.value !== 'email' })
  const add = h('button', { class: 'btn primary', type: 'submit' }, 'Add destination')

  const summary = (d) => d.kind === 'slack' ? (d.config && d.config.url ? d.config.url : 'Webhook') : ((d.config && d.config.to) || []).join(', ')
  async function load() {
    try {
      const list = listOf(await api.get('/destinations'), 'destinations')
      if (!alive) return
      fill(box, list.length ? h('ul', { class: 'list' }, list.map((d) => h('li', null,
        h('div', { class: 'row between' },
          h('div', { class: 'grow' }, h('div', { class: 'row' }, h('strong', null, d.name), h('span', { class: 'chip' }, d.kind)), h('div', { class: 'small muted trunc' }, summary(d)),
            h('div', { class: 'small muted' }, d.last_sent_at ? `Last sent ${fmtDate(d.last_sent_at)}${d.last_status ? `: ${d.last_status}` : ''}` : 'Nothing sent yet')),
          h('div', { class: 'row' },
            switchEl('Active', d.active !== false, async (on, input) => { try { await api.patch(`/destinations/${encodeURIComponent(d.id)}`, { active: on }) } catch (e) { input.checked = !on; toast(e.message, 'error') } }),
            h('button', { class: 'btn sm', type: 'button', onclick: async (e) => {
              const btn = e.currentTarget
              busy(btn, true, 'Testing')
              try { await api.post(`/destinations/${encodeURIComponent(d.id)}/test`); fill(testOut, h('div', { class: 'notice ok' }, icon('info'), h('div', { class: 'grow' }, `Test message sent to ${d.name}.`))) } catch (ex) { fill(testOut, explainError(ex, { feature: 'Destinations' })) } finally { busy(btn, false); load() }
            } }, 'Test'),
            h('button', { class: 'btn danger sm', type: 'button', 'aria-label': `Remove ${d.name}`, onclick: async () => {
              if (!await confirmDialog({ title: 'Remove this destination?', body: d.name, confirm: 'Remove', danger: true })) return
              try { await api.del(`/destinations/${encodeURIComponent(d.id)}`); load() } catch (ex) { showErr(err, ex) }
            } }, 'Remove'))),
        d.last_error ? h('div', { class: 'notice error', style: 'margin:8px 0 0' }, icon('warn'), h('div', { class: 'grow' }, `Last attempt failed: ${d.last_error}`)) : null)))
        : h('p', { class: 'muted' }, 'No destinations yet. Active destinations receive every meeting\'s notes when they are ready.'))
    } catch (e) { if (alive) fill(box, isMissing(e) ? notAvailable('Destinations') : h('p', { class: 'muted' }, e.message)) }
  }

  const form = h('form', { onsubmit: async (e) => {
    e.preventDefault()
    const config = kind.value === 'slack' ? { url: hook.value.trim() } : { to: to.value.split(/[,\s;]+/).filter(Boolean) }
    busy(add, true, 'Adding')
    try { await api.post('/destinations', { kind: kind.value, name: name.value.trim(), config, active: true }); name.value = ''; hook.value = ''; to.value = ''; clear(err); toast('Destination added', 'ok', 1800); load() } catch (ex) { showErr(err, ex) } finally { busy(add, false) }
  } }, field('Type', kind), field('Name', name), hookField, toField, err, add)
  panel.append(h('div', { class: 'card' }, h('h2', null, 'Destinations'), box, testOut), h('div', { class: 'card' }, h('h2', null, 'Add a destination'), form))
  box.append(loading())
  load()
  return () => { alive = false }
}
