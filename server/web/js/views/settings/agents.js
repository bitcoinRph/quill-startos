import { api } from '../../api.js'
import { h, icon, clear, copyText, notice, field } from '../../util.js'
import { session } from './shared.js'

export function render(panel) {
  const origin = location.origin
  const keyIn = h('input', { class: 'input', type: 'password', autocomplete: 'off', placeholder: 'qk_…  (optional)', value: session.key, style: 'max-width:420px' })
  const snippets = h('div', { class: 'stack' })
  const snippet = (label, text) => h('div', null, h('div', { class: 'label', style: 'margin-bottom:6px' }, label),
    h('div', { class: 'snippet' }, h('pre', { tabindex: '0' }, text), h('button', { class: 'btn sm', type: 'button', onclick: () => copyText(text, 'Snippet copied') }, icon('copy'), 'Copy')))
  function paint() {
    const key = keyIn.value.trim() || '<your-api-key>'
    const cmd = `claude mcp add --transport http quill ${origin}/mcp --header "Authorization: Bearer ${key}"`
    const json = JSON.stringify({ mcpServers: { quill: { type: 'http', url: `${origin}/mcp`, headers: { Authorization: `Bearer ${key}` } } } }, null, 2)
    clear(snippets).append(snippet('Claude Code', cmd), snippet('Any MCP client (JSON config)', json))
  }
  keyIn.addEventListener('input', paint)
  paint()
  panel.append(h('div', { class: 'card' },
    h('h2', null, 'Connect your agents'),
    h('p', { class: 'muted' }, 'Quill speaks MCP over HTTP at ', h('code', null, `${origin}/mcp`), '. Agents such as Claude Code, Codex, Hermes Agent and OpenClaw can then list meetings, read transcripts live, send the bot to a call and save the notes they write.'),
    h('ol', { style: 'padding-left:1.2em' }, h('li', null, 'Create an API key under ', h('a', { href: '#/settings/keys' }, 'API keys'), '.'),
      h('li', null, 'Paste it below to fill in the snippets (it stays in this page only), or replace ', h('code', null, '<your-api-key>'), ' yourself.'),
      h('li', null, 'Run the command or add the JSON to your agent\'s MCP configuration.')),
    field('API key', keyIn, 'Only used to fill in the snippets on this page. It is never sent anywhere or stored.'),
    snippets,
    notice('info', 'The agent must be able to reach this address. If it runs on another machine, use the same address you open this page with (HTTPS or your .local address).')))
  return null
}

