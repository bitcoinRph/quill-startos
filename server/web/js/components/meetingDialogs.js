// Dialogs on the meeting page: share link, follow-up email draft, send to a destination.
import { api, listOf } from '../api.js'
import { h, icon, modal, toast, copyText, busy, fmtDate, field, fill } from '../util.js'
import { explainError, skeleton } from './states.js'
import { checkList } from './noteChecks.js'

export function openShare(meeting) {
  const enc = encodeURIComponent(meeting.id)
  const created = h('div', { 'aria-live': 'polite' })
  const listBox = h('div', null, skeleton(2))
  const withTr = h('input', { type: 'checkbox', id: 'share-tr' })
  const expiry = h('select', { class: 'select', id: 'share-exp' },
    h('option', { value: '' }, 'Never expires'), h('option', { value: '7' }, 'In 7 days'), h('option', { value: '30' }, 'In 30 days'))
  const make = h('button', { class: 'btn primary', type: 'button', onclick: async () => {
    busy(make, true, 'Creating')
    try {
      const res = await api.post(`/meetings/${enc}/shares`, { include_transcript: withTr.checked, expires_in_days: expiry.value ? Number(expiry.value) : undefined })
      const url = res.url || `${location.origin}/#/s/${res.token}`
      fill(created, h('div', { class: 'notice ok' }, h('div', { class: 'grow' }, h('strong', null, 'Link ready. Copy it now: it is shown only once.'),
        h('div', { class: 'secret', style: 'margin-top:8px' }, h('code', null, url), h('button', { class: 'btn sm', type: 'button', onclick: () => copyText(url, 'Link copied') }, icon('copy'), 'Copy link')))))
      load()
    } catch (e) { fill(created, explainError(e, { feature: 'Sharing' })) } finally { busy(make, false) }
  } }, icon('link'), 'Create link')

  async function load() {
    try {
      const shares = listOf(await api.get(`/meetings/${enc}/shares`), 'shares')
      fill(listBox, shares.length ? h('ul', { class: 'list' }, shares.map((s) => {
        const state = s.revoked_at ? 'Revoked' : s.expires_at && Date.parse(s.expires_at) < Date.now() ? 'Expired' : 'Active'
        return h('li', { class: 'row between' },
          h('div', null, h('div', null, `Created ${fmtDate(s.created_at)}`), h('div', { class: 'small muted' }, `${s.include_transcript ? 'Notes and transcript' : 'Notes only'}${s.expires_at ? `, expires ${fmtDate(s.expires_at)}` : ''}`)),
          h('div', { class: 'row' }, h('span', { class: `badge ${state === 'Active' ? 'ok' : ''}` }, state),
            state === 'Active' ? h('button', { class: 'btn danger sm', type: 'button', onclick: async () => { try { await api.del(`/shares/${encodeURIComponent(s.id)}`); toast('Link revoked', 'ok', 1800); load() } catch (e) { toast(e.message, 'error') } } }, 'Revoke') : null))
      })) : h('p', { class: 'muted' }, 'No links yet.'))
    } catch (e) { fill(listBox, explainError(e, { feature: 'Sharing', retry: load })); make.disabled = true }
  }

  modal('Share this meeting', h('div', null,
    h('p', { class: 'muted' }, 'Anyone with the link can read the notes without signing in. Audio and your private notes are never shared.'),
    h('div', { class: 'check', style: 'margin-bottom:10px' }, withTr, h('label', { for: 'share-tr' }, 'Include the transcript')),
    field('Expires', expiry), make, created, h('h3', { style: 'margin:18px 0 8px' }, 'Links for this meeting'), listBox))
  load()
}

export function openFollowUp(meeting) {
  const enc = encodeURIComponent(meeting.id)
  const body = h('div', null, skeleton(4))
  modal('Follow-up email', body, { wide: true })
  async function generate() {
    fill(body, skeleton(4))
    try {
      const res = await api.post(`/meetings/${enc}/follow-up`, {})
      const subject = h('input', { class: 'input', value: res.subject || '' })
      const text = h('textarea', { class: 'textarea', rows: 14 }, res.body_markdown || '')
      text.value = res.body_markdown || ''
      const mailto = () => `mailto:?subject=${encodeURIComponent(subject.value)}&body=${encodeURIComponent(text.value).slice(0, 1800)}`
      fill(body, h('p', null, 'AI draft. Check it before you send it.'), checkList(res, true),
        field('Subject', subject), field('Message', text),
        h('div', { class: 'row' },
          h('button', { class: 'btn primary', type: 'button', onclick: () => copyText(`${subject.value}\n\n${text.value}`, 'Email copied') }, icon('copy'), 'Copy email'),
          h('a', { class: 'btn', href: '#', onclick: (e) => { e.currentTarget.href = mailto() } }, icon('mail'), 'Open in email app'),
          h('button', { class: 'btn ghost', type: 'button', onclick: generate }, 'Write it again')))
    } catch (e) { fill(body, explainError(e, { feature: 'Follow-up emails', retry: generate })) }
  }
  generate()
}

export function openSend(meeting) {
  const enc = encodeURIComponent(meeting.id)
  const box = h('div', null, skeleton(2))
  modal('Send notes', box)
  const result = h('div', { 'aria-live': 'polite' })
  async function post(payload, btn) {
    busy(btn, true, 'Sending')
    try { await api.post(`/meetings/${enc}/send`, payload); fill(result, h('div', { class: 'notice ok' }, h('div', { class: 'grow' }, 'Sent.'))) } catch (e) { fill(result, explainError(e, { feature: 'Sending notes' })) } finally { busy(btn, false) }
  }
  api.get('/destinations').then((res) => {
    const dests = listOf(res, 'destinations').filter((d) => d.active !== false)
    const sel = h('select', { class: 'select', id: 'send-dest', 'aria-label': 'Destination' }, dests.map((d) => h('option', { value: d.id }, `${d.name} (${d.kind})`)))
    const go = h('button', { class: 'btn primary', type: 'button', disabled: !dests.length, onclick: () => post({ destination_id: sel.value }, go) }, icon('send'), 'Send')
    const to = h('input', { class: 'input', id: 'send-to', type: 'text', placeholder: 'ana@example.com, ben@example.com', autocomplete: 'off' })
    const mail = h('button', { class: 'btn', type: 'button', onclick: () => { const list = to.value.split(/[,\s;]+/).filter(Boolean); if (list.length) post({ email_to: list }, mail) } }, icon('mail'), 'Email')
    fill(box, 
      dests.length ? h('div', null, field('Send to a destination', sel), go) : h('p', { class: 'muted' }, 'No destinations yet. ', h('a', { href: '#/settings/destinations' }, 'Add Slack or email in Settings'), '.'),
      h('hr', { style: 'margin:16px 0' }), field('Or email these addresses', to, 'Separate addresses with commas.'), mail, result)
  }).catch((e) => fill(box, explainError(e, { feature: 'Destinations' })))
}
