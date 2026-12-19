import { api, listOf } from '../../api.js'
import { h, icon, clear, fmtDate, toast, copyText, confirmDialog, notice, field, busy } from '../../util.js'
import { errBox, showErr, loading, session } from './shared.js'

export function render(panel) {
  let alive = true
  const box = h('div'), err = errBox(), created = h('div', { 'aria-live': 'polite' })
  const name = h('input', { class: 'input', placeholder: 'e.g. Claude Code on laptop', maxlength: 80, required: true })
  const btn = h('button', { class: 'btn primary', type: 'submit' }, 'Create key')
  const form = h('form', { class: 'row', style: 'align-items:flex-end;margin-bottom:12px', onsubmit: async (e) => {
    e.preventDefault()
    busy(btn, true, 'Creating')
    try {
      const k = await api.post('/keys', { name: name.value.trim() })
      const secret = k.key || k.secret || k.token || k.api_key
      session.key = secret || ''
      name.value = ''
      clear(created).append(h('div', { class: 'notice ok', style: 'display:block' },
        h('strong', null, 'Copy your new key now. It is shown only once.'),
        h('div', { class: 'secret', style: 'margin-top:8px' }, h('code', null, secret || '(the server did not return the secret)'),
          h('button', { class: 'btn sm', type: 'button', onclick: () => copyText(secret, 'Key copied') }, icon('copy'), 'Copy')),
        h('p', { class: 'small', style: 'margin:8px 0 0' }, h('a', { href: '#/settings/agents' }, 'Use it to connect an agent'))))
      load()
    } catch (ex) { showErr(err, ex) } finally { busy(btn, false) }
  } }, h('div', { class: 'field', style: 'margin:0;flex:1;min-width:220px' }, h('label', { for: 'key-name' }, 'New API key name'), Object.assign(name, { id: 'key-name' })), btn)

  async function load() {
    try {
      const list = listOf(await api.get('/keys'), 'keys')
      if (!alive) return
      clear(box).append(list.length ? h('div', { class: 'tablewrap' }, h('table', { class: 't' },
        h('thead', null, h('tr', null, ['Name', 'Key', 'Created', 'Last used', ''].map((x) => h('th', { scope: 'col' }, x)))),
        h('tbody', null, list.map((k) => h('tr', null,
          h('td', null, k.name, k.revoked_at ? h('span', { class: 'badge failed', style: 'margin-left:6px' }, 'revoked') : null),
          h('td', { class: 'mono' }, k.prefix ? `${k.prefix}…` : ''),
          h('td', null, fmtDate(k.created_at)), h('td', null, k.last_used_at ? fmtDate(k.last_used_at) : 'never'),
          h('td', null, k.revoked_at ? null : h('button', { class: 'btn danger sm', type: 'button', 'aria-label': `Revoke key ${k.name}`, onclick: async () => {
            if (!await confirmDialog({ title: 'Revoke this key?', body: `Anything using "${k.name}" will stop working immediately.`, confirm: 'Revoke', danger: true })) return
            try { await api.del(`/keys/${encodeURIComponent(k.id)}`); toast('Key revoked', 'ok', 2000); load() } catch (ex) { showErr(err, ex) }
          } }, 'Revoke'))))))) : h('p', { class: 'muted' }, 'No API keys yet.'))
    } catch (ex) { if (alive) showErr(err, ex) }
  }
  panel.append(h('div', { class: 'card' }, h('h2', null, 'API keys'),
    h('p', { class: 'muted' }, 'Keys let agents and scripts call the REST API and MCP. Treat them like passwords.'), form, err, created),
    h('div', { class: 'card' }, box))
  box.append(loading())
  load()
  return () => { alive = false }
}

