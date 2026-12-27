// One draft, two views. The existing textarea is the only buffer sent to autosave or publish.
import { h, fill, icon, fmtClock, parseClock } from '../util.js'
import { inline } from '../md.js'
import { checkList, warningText } from './noteChecks.js'

const button = (label, onclick, cls = '') => h('button', { type: 'button', class: `btn ${cls}`, onclick }, label)
const pageSize = 12
const quoteKey = i => JSON.stringify([i.kind, i.at_ms, i.speaker, i.quote, i.detail, i.context])
const clock = /\[((?:\d+:)?\d+:\d\d(?:\s*,\s*(?:\d+:)?\d+:\d\d)*)\]/g
const marker = /^(\s*(?:#{1,6}|[-*+]|\d+[.)])\s+(?:\[[ xX]\]\s+)?)/
const value = /^(?:zero|oh|one|two|three|four|five|six|seven|eight|nine|ten|eleven|twelve|thirteen|fourteen|fifteen|sixteen|seventeen|eighteen|nineteen|twenty|thirty|forty|fifty|sixty|seventy|eighty|ninety|hundred|thousand|million|half|twice|dozen|quarter|couple|percent|first|second|third|fourth|fifth|sixth|seventh|eighth|ninth|tenth|\w+teenth|\w+tieth|eleventh|twelfth|monday|tuesday|wednesday|thursday|friday|saturday|sunday|today|tonight|tomorrow|yesterday|january|february|march|april|may|june|july|august|september|october|november|december)$/i

// Only decorate text nodes. Never compile a pattern or construct HTML from a name or claim.
function highlight(root, names) {
  const walker = document.createTreeWalker(root, NodeFilter.SHOW_TEXT)
  const nodes = []
  while (walker.nextNode()) nodes.push(walker.currentNode)
  for (const node of nodes) {
    const text = node.data
    const pieces = []
    let offset = 0
    for (const m of text.matchAll(/[$£€]?\d+(?:[.,:]\d+)*[%kKmM]?|\p{L}+/gu)) {
      if (!/\d/.test(m[0]) && !value.test(m[0]) && !names.has(m[0].toLowerCase())) continue
      pieces.push(text.slice(offset, m.index), h('mark', null, m[0]))
      offset = m.index + m[0].length
    }
    if (pieces.length) node.replaceWith(...pieces, text.slice(offset))
  }
}

function sentence(item) {
  if (item.context) {
    const prefix = `[${item.context}] `
    return item.quote.startsWith(prefix) ? item.quote.slice(prefix.length) : item.quote
  }
  // Two prices can be in different sentences at the same timestamp.
  if (item.said && Intl.Segmenter) {
    for (const part of new Intl.Segmenter('en', { granularity: 'sentence' }).segment(item.quote)) {
      if (part.segment.includes(item.said)) return part.segment.trim()
    }
  }
  return item.quote
}

// Quick edits retain list markers, task owners and citations. A pasted full
// line can supply its own; Edit as text always exposes the exact source.
function lineEditor(row) {
  const raw = row.raw.slice(row.prefix.length)
  const task = /\[[ xX]\]/.test(row.prefix)
  const owner = task && raw.match(/^\*\*([^*]+)\*\*:/)?.[1]
  const links = raw.match(clock) || []
  const plain = raw.replace(clock, '').replace(/ +([.,;])/g, '$1').trim()
  const value = owner ? plain.replace(`**${owner}**:`, `${owner}:`) : plain
  function format(line) {
    if (line === value) return row.raw
    if (!line.trim()) return ''
    if (task && !marker.test(line)) line = line.replace(/^(\p{L}[^*:\n]*):(?=\s|$)/u, '**$1**:')
    if (line.trim() && links.length && !line.match(clock)) line += ' ' + links.join(' ')
    return marker.test(line) ? line : row.prefix + line
  }
  return { value, format }
}

function quoteLine(item, quote) {
  const time = fmtClock(item.at_ms)
  const stamp = time.split(':').length === 2 ? `0:${time.padStart(5, '0')}` : time
  const clean = text => text.replace(/[\r\n]+/g, ' ').replaceAll('[', '［').replaceAll(']', '］')
  const context = item.context ? `［${clean(item.context)}］ ` : ''
  return `- ${context}${clean(item.speaker || 'Speaker')}: "${clean(quote)}" [${stamp}]`
}

function coveredLine(item) {
  // Cover just the highlighted amount. A second number in this very
  // sentence may be on the next page. Keep the topic for repeated prices.
  if (item.kind !== 'number' || item.context) return quoteLine(item, sentence(item))
  const text = sentence(item)
  const at = text.indexOf(item.said)
  const words = s => s.replace(/[$£€]?\d+(?:[.,:]\d+)*[%kKmM]?|\p{L}+/gu,
    part => /\d/.test(part) || value.test(part) ? '' : part)
  return at < 0 ? item.detail : `- ${words(text.slice(0, at))}${item.said}${words(text.slice(at + item.said.length))}`
}

function appendQuote(lines, item, quote) {
  const target = item.kind === 'number' ? /budget|cost|pric|financ|amount/i : /follow.up|next steps/i
  let start = lines.findIndex(line => /^#+ /.test(line) && target.test(line))
  if (start < 0) start = lines.findIndex(line => /^#+ (?:Key points|Details|From the call)/i.test(line))
  if (start < 0) {
    lines.push('', '## From the call')
    start = lines.length - 1
  }
  let end = start + 1
  while (end < lines.length && !/^#+ /.test(lines[end])) end++
  while (end > start + 1 && !lines[end - 1].trim()) end--
  lines.splice(end, 0, quoteLine(item, quote))
  return end + 1
}

export function createDraftReview({ editor, save, saveState, segments, audio, play, nameOf, flush, showTools, more }) {
  const heading = h('h3', null, 'AI draft — check against the transcript')
  const author = h('span', { class: 'small muted' })
  const summary = h('strong', { role: 'status' })
  const jump = button('Next to check', next, 'review-next')
  jump.setAttribute('aria-label', 'Next to check')
  const back = button('←', () => { location.hash = '#/meetings' }, 'phone-review ghost')
  back.setAttribute('aria-label', 'Back to meetings')
  const options = button(icon('more'), showTools, 'phone-review ghost')
  options.setAttribute('aria-label', 'Meeting tools and sections')
  const toSave = button('Save', () => {
    save.scrollIntoView({ block: 'center' })
    save.focus({ preventScroll: true })
  }, 'phone-review')
  toSave.setAttribute('aria-label', 'Go to save options')
  const toggle = button('Edit as text', () => mode(editor.hidden), 'ghost')
  const missing = button('', () => left.hidden ? showLeft(true) : returnToLine(), 'review-missing ghost')
  const feedback = h('span', { class: 'small', role: 'status' })
  const undo = button('Undo', restore, 'sm')
  const unlinked = h('span', { class: 'small muted' })
  const header = h('div', { class: 'review-summary' }, summary,
    h('div', { class: 'small muted' }, 'No mark does not mean a line is right. Read the tasks and the numbers.'), missing, unlinked,
    h('div', { class: 'row between' }, heading, author))
  const toolbar = h('div', { class: 'row review-nav' }, back, jump, toggle, toSave, options, undo, feedback)
  const left = h('div', { class: 'review-left', hidden: true })
  const added = h('div', { class: 'small', role: 'status' })
  const list = h('div', { class: 'review-lines' })
  const checks = h('div', { class: 'draft-checks', hidden: true })
  const body = h('div', { class: 'review-body' }, toolbar, saveState, left, list, checks, editor)
  editor.autocomplete = 'off'
  let draft, checked, editing, opened, deleted, readOnly
  let cursor = 0
  let lines = []
  let rows = new Map()
  let issues = new Map()
  let source = [], transcript, following
  let pending = false
  let extra = [], shown = pageSize, lastLine = 0, returnLine = 0
  let pendingAdd = null
  list.addEventListener('focusin', e => {
    lastLine = Number(e.target.closest('[data-line]')?.dataset.line) || lastLine
  })

  function showLeft(open) {
    left.hidden = !open
    added.textContent = ''
    missing.setAttribute('aria-expanded', String(open))
    if (open) {
      returnLine = editing?.row.number || lastLine || cursor || rows.keys().next().value
      left.scrollIntoView({ block: 'start' })
      left.querySelector('button')?.focus({ preventScroll: true })
    }
  }

  function returnToLine() {
    showLeft(false)
    const row = editor.hidden && rows.get(returnLine)
    const target = !editor.hidden ? editor : editing?.input || row?.claim || (missing.hidden ? toggle : missing)
    target.focus({ preventScroll: true })
    target.scrollIntoView({ block: 'center' })
  }

  function mode(text) {
    if (editing) finish(false)
    editor.hidden = checks.hidden = !text
    list.hidden = jump.hidden = text
    toggle.textContent = text ? 'View notes' : 'Edit as text'
    if (text) {
      showLeft(false)
      editor.focus()
    } else {
      draw()
      toggle.focus()
    }
  }

  function playAt(ms) {
    if (!audio()) return null
    const start = Math.max(0, ms - 3000)
    const b = button([icon('play'), 'Play'], () => play(start), 'sm')
    b.setAttribute('aria-label', `Play from ${fmtClock(start)}`)
    return b
  }

  function excerpt(row, pieces) {
    const box = h('div', { class: 'review-excerpt', role: 'region', 'aria-label': `Source for line ${row.number}` })
    const names = new Set()
    for (const s of pieces) {
      for (const word of nameOf(s).match(/\p{L}+/gu) || []) names.add(word.toLowerCase())
      const sourceWords = new Set(s.text.toLowerCase().match(/\p{L}+/gu))
      for (const word of row.raw.match(/\p{Lu}\p{L}+/gu) || []) {
        if (sourceWords.has(word.toLowerCase())) names.add(word.toLowerCase())
      }
    }
    highlight(row.claim, names)
    if (!pieces.length) return fill(box, 'No transcript line at this time. Check your notes or marked moments.')
    for (const [i, s] of pieces.entries()) {
      const who = h('strong', null, nameOf(s))
      const words = h('div', null, s.text)
      highlight(who, names)
      highlight(words, names)
      const time = h('span', { class: 'mono' }, fmtClock(s.start_ms))
      box.append(h('div', { class: i === 0 && 'review-source' },
        h('div', { class: 'row small' }, time, who, i === 0 && playAt(s.start_ms)), words))
    }
    return box
  }

  function collapse() {
    if (!opened) return
    const { row } = opened
    row.claim.setAttribute('aria-expanded', 'false')
    row.el.classList.remove('is-open')
    for (const mark of row.claim.querySelectorAll('mark')) mark.replaceWith(mark.textContent)
    opened = null
    decorate(row)
  }

  function expand(row, time = row.link ?? row.times[0], force = false) {
    const same = opened?.row === row && opened.time === time
    collapse()
    if (same && !force) return
    const data = segments()
    const index = row.link != null && time === row.link ? row.following.source
      : data.findIndex(s => Math.floor(s.start_ms / 1000) === time / 1000)
    // Unlike the automatic preview, the requested transcript includes every turn.
    const pieces = index < 0 ? [] : data.slice(index, index + 3)
    opened = { row, time, pieces }
    cursor = row.number
    row.claim.setAttribute('aria-expanded', 'true')
    row.el.classList.add('is-open')
    decorate(row)
    fill(evidence(row), excerpt(row, pieces))
    row.el.scrollIntoView({ block: 'start' })
  }

  function marked() {
    return [...rows.values()].filter(row => row.el.classList.contains('needs-check'))
  }

  function next() {
    if (editing) finish(false)
    const all = marked()
    const row = all.find(r => r.number > cursor) || all[0]
    if (!row) return
    row.claim.focus({ preventScroll: true })
    expand(row, undefined, true)
  }

  function totals() {
    const n = editor.hidden ? marked().length : [...issues.values()].filter(info => !checked.includes(info.key)).length
    const count = editor.hidden ? [...rows.values()].filter(row => !row.heading).length
      : draft.markdown.split('\n').filter(s => s.trim() && !s.trim().startsWith('#')).length
    const omitted = (draft.left_out?.length || 0) + (draft.left_out_more || 0)
    summary.textContent = draft.warnings?.some(w => w.kind === 'check_unavailable')
      ? 'I couldn’t check this draft. Compare it with the call.'
      : !n && !omitted ? 'I found nothing to flag, but please read the notes because I can miss things.'
        : !n ? 'No lines marked.' : n === 1 ? '1 line needs a look.' : `${n} of ${count} lines need a look.`
    missing.textContent = `${omitted} ${omitted === 1 ? 'thing was' : 'things were'} said but ${omitted === 1 ? 'is' : 'are'} not in the notes.`
    missing.hidden = !omitted
    jump.disabled = !n
    save.textContent = 'Save reviewed notes' + (n ? ` (${n} ${n === 1 ? 'line' : 'lines'} not yet looked at)` : '')
    undo.hidden = !deleted || readOnly
  }

  // Most lines never need a source panel or a warning. Keep the claim and
  // all its keyboard controls in the document; attach details only when used.
  function evidence(row) {
    if (!row.evidence) {
      row.evidence = h('div')
      row.el.append(row.evidence)
    }
    return row.evidence
  }

  function context(row, warnings) {
    const info = row.raw === source[row.number - 1] && !draft.stale && following?.[row.number]
    row.following = info
    const anchor = info && transcript[info.source]
    row.link = anchor ? Math.floor(anchor.start_ms / 1000) * 1000 : null
    if (opened?.row === row) return opened.pieces
    if (row.evidence) fill(row.evidence)
    if (!anchor || editing?.row === row || !transcript[info.source + info.spans.length]) return []
    const turns = transcript.slice(info.source + 1, info.source + 1 + info.spans.length)
    // An existing exchange mark already gives both quotations.
    if (warnings.some(w => w.proposal && turns[0].text.includes(w.proposal) && turns[1]?.start_ms === w.at_ms)) return []
    const shown = turns.flatMap((s, i) => {
      if (!info.spans[i]) return []
      const [start, end] = info.spans[i]
      const chars = Array.from(s.text)
      const words = chars.slice(start, end).join('')
      return { ...s, text: (start ? '... ' : '') + words + (end < chars.length ? ' ...' : '') }
    })
    evidence(row).append(h('div', { class: 'review-context small muted' }, h('div', null, 'Said right after'),
      shown.map(s => h('div', null, h('strong', null, nameOf(s)), ': ', s.text))))
    return shown
  }

  function decorate(row) {
    const info = issues.get(row.number)
    const active = info && source[row.number - 1] === row.raw
    const done = active && checked.includes(info.key)
    const shown = context(row, active && !done ? info.items : [])
    row.el.classList.toggle('needs-check', !!active && !done)
    if (!active) {
      row.claim.removeAttribute('aria-describedby')
      row.reason?.remove()
      return
    }
    if (!row.reason) row.reason = h('div', { id: `review-reason-${row.number}`, class: 'review-reason small' })
    if (!row.reason.parentNode) row.main.after(row.reason)
    const label = done ? 'Checked' : 'Check this line'
    const control = button(done ? 'Check again' : 'It’s right, keep it', () => {
      checked = done ? checked.filter(k => k !== info.key) : [...checked, info.key]
      pending = true
      decorate(row)
      totals()
      row.claim.focus({ preventScroll: true })
      flush()
    }, 'sm')
    control.disabled = readOnly || !info.key
    const reasons = info.items.map(w => {
      if (w.quote && shown.some(s => s.start_ms === w.at_ms && s.speaker === w.speaker &&
          (s.text.includes(w.quote) || w.quote.includes(s.text)))) {
        return warningText({ ...w, proposal: null, quote: null })
      }
      if (w.proposal && shown.some(s => s.text.includes(w.proposal))) return warningText({ ...w, proposal: null })
      if (['owner_unknown', 'withdrawn', 'settled_question', 'other_date_in_line', 'summary_conflict'].includes(w.kind)) return warningText(w)
      if (w.kind === 'no_source') return 'This line has no time link.'
      if (w.kind === 'changed_after') return w.proposal || !w.quote ? warningText(w) : `Changed later at ${fmtClock(w.at_ms)}: “${w.quote}”`
      return warningText(w.kind === 'number_elsewhere' ? w : { ...w, quote: null })
    })
    fill(row.reason, h('div', { class: 'row' }, icon(done ? 'check' : 'warn'),
      h('strong', { class: 'grow' }, label), control), !done && reasons.join(' '))
    row.claim.setAttribute('aria-describedby', row.reason.id)
  }

  function makeRow(raw, number) {
    const prefix = raw.match(marker)?.[0] || ''
    const heading = prefix.trim().startsWith('#')
    const task = /\[[ xX]\]/.test(prefix)
    const times = []
    const text = raw.slice(prefix.length).replace(clock, (_, group) => {
      times.push(...group.split(',').map(parseClock))
      return ''
    }).replace(/ +([.,;])/g, '$1').trim()
    const claim = button([], () => expand(row), 'review-claim ghost')
    // Keep the entire sentence tappable; links and time buttons can't nest in a button.
    if (text.length > 4096 || text.startsWith('“')) claim.textContent = text
    else {
      const content = inline(text, { citations: false })
      for (const a of content.querySelectorAll('a')) a.replaceWith(...a.childNodes)
      claim.append(content)
    }
    if (!claim.textContent) claim.textContent = 'Source'
    claim.setAttribute('aria-expanded', 'false')
    const edit = button('Edit', () => begin(row), 'ghost sm')
    edit.disabled = readOnly
    const bullet = task ? h('span', { 'aria-label': /x/i.test(prefix) ? 'Done' : 'Task' }, /x/i.test(prefix) ? '☑' : '☐')
      : !heading && prefix ? h('span', { 'aria-hidden': 'true' }, /^\d/.test(prefix.trim()) ? prefix.trim() : '•') : null
    const title = heading ? h('h4', null, claim) : claim
    const main = h('div', { class: 'review-main' }, bullet, title, times.map(ms => {
      const b = button(fmtClock(ms), () => expand(row, ms), 'cite')
      b.setAttribute('aria-label', `Show source at ${fmtClock(ms)}`)
      return b
    }), edit)
    const el = h(prefix && !heading ? 'li' : 'div', { class: 'review-line', dataset: { line: number } }, main)
    const row = { el, number, heading, raw, prefix, times, main, edit, claim }
    rows.set(number, row)
    decorate(row)
    return row
  }

  function draw() {
    collapse()
    rows = new Map()
    lines = editor.value.split('\n')
    const fragment = document.createDocumentFragment()
    let group
    lines.forEach((raw, index) => {
      if (!raw.trim()) { group = null; return }
      const row = makeRow(raw, index + 1)
      if (row.el.tagName === 'LI') {
        const tag = /^\s*\d/.test(raw) ? 'ol' : 'ul'
        if (group?.localName !== tag) fragment.append(group = h(tag))
        group.append(row.el)
      } else {
        group = null
        fragment.append(row.el)
      }
    })
    list.replaceChildren(fragment)
    totals()
  }

  function write(value) {
    editor.value = value
    editor.dispatchEvent(new Event('input'))
  }

  function begin(row) {
    if (editing) {
      finish(false)
      row = rows.get(row.number)
      if (!row) return
    }
    const { value, format } = lineEditor(row)
    const input = h('textarea', { class: 'textarea', rows: 3, autocomplete: 'off', 'aria-label': `Edit line ${row.number}`, value })
    editing = { row, input, original: editor.value }
    if (row.evidence && opened?.row !== row) fill(row.evidence)
    input.oninput = () => {
      const contents = input.value.split('\n').map(format)
      write([...lines.slice(0, row.number - 1), ...contents, ...lines.slice(row.number)].join('\n'))
    }
    input.onkeydown = e => {
      if (readOnly || e.isComposing || !['Escape', 'Enter'].includes(e.key)) return
      if (e.key === 'Enter' && e.shiftKey) return
      e.preventDefault()
      finish(e.key === 'Escape')
    }
    function addBelow() {
      const end = input.value.indexOf('\n', input.selectionEnd)
      const at = end < 0 ? input.value.length : end
      input.setRangeText('\n', at, at, 'end')
      input.dispatchEvent(new Event('input'))
      input.focus()
    }
    row.main.hidden = true
    row.form = h('div', { class: 'review-form' }, input,
      row.times.length ? h('div', { class: 'small muted' }, `Source: ${row.times.map(fmtClock).join(', ')}`) : null,
      h('div', { class: 'row' },
      button('Save line', () => finish(false)), button('Add a line below', addBelow),
      button('Cancel', () => finish(true), 'ghost'),
      button('Delete line', () => remove(row), 'ghost danger')))
    row.el.prepend(row.form)
    input.focus()
  }

  function finish(cancel) {
    const { original, row } = editing
    editing = null
    if (cancel) write(original)
    draw()
    const focus = rows.get(row.number)?.claim || toggle
    focus.focus()
    flush()
  }

  function remove(row) {
    deleted = { index: row.number - 1, raw: editing.input.value.split('\n').map(lineEditor(row).format).join('\n') }
    editing = null
    lines.splice(deleted.index, 1)
    write(lines.join('\n'))
    draw()
    feedback.textContent = 'Line deleted.'
    undo.focus()
    flush()
  }

  function restore() {
    if (editing) finish(false)
    const current = editor.value ? editor.value.split('\n') : []
    const { index, raw } = deleted
    deleted = null
    current.splice(index, 0, raw)
    write(current.join('\n'))
    feedback.textContent = 'Line restored.'
    mode(false)
    rows.get(index + 1)?.claim.focus()
    flush()
  }

  function focusAdd(index) {
    const cards = [...left.querySelectorAll('article')]
    const buttons = cards.map(card => card.querySelector('.review-add:enabled'))
    const target = buttons.slice(index).find(Boolean) || buttons.findLast(Boolean) || left.querySelector('button')
    if (added.textContent) {
      const card = target.closest('article')
      if (card) card.before(added)
      else left.prepend(added)
    }
    target.focus({ preventScroll: true })
    target.scrollIntoView({ block: 'center' })
    return target
  }

  function paintLeft() {
    const loaded = [...(draft.left_out || []), ...extra]
    const items = loaded.slice(0, shown)
    const remaining = loaded.length - items.length + (draft.left_out_more || 0) - extra.length
    const status = h('span', { class: 'small', role: 'status' })
    const nextPage = button('Show more', async () => {
      const current = draft
      nextPage.disabled = true
      try {
        if (items.length === loaded.length) {
          const covered = ['## From the call', ...items.map(coveredLine)]
          const result = await more(current.version, covered.join('\n'))
          if (draft !== current || !left.contains(nextPage)) return
          const seen = new Set(items.map(quoteKey))
          const page = result.items.filter(i => !seen.has(quoteKey(i))).slice(0, remaining)
          if (!page.length) {
            status.textContent = 'I couldn’t find the rest. Check the transcript.'
            return
          }
          extra.push(...page)
        }
        shown = items.length + pageSize
        paintLeft()
        if (!left.hidden) {
          const first = left.querySelectorAll('article')[items.length]
          first.focus({ preventScroll: true })
          first.scrollIntoView({ block: 'center' })
        }
      } catch (err) {
        status.textContent = err.code === 'notes_conflict' ? err.message : 'Could not load more. Try again.'
        nextPage.disabled = false
      }
    })
    const focused = left.contains(document.activeElement)
    // At the page boundary the next Add may arrive only with the save reply.
    const index = pendingAdd?.target === document.activeElement ? pendingAdd.index
      : [...left.querySelectorAll('article')].findIndex(card => card.contains(document.activeElement))
    pendingAdd = null
    fill(left, h('div', { class: 'row between' }, h('h3', null, 'Left out'),
      button('Close', returnToLine, 'ghost sm')), items.map(item => {
      const quote = sentence(item)
      const add = button('Add', () => {
        if (editing) finish(false)
        const current = editor.value.split('\n')
        const inserted = appendQuote(current, item, quote)
        if (inserted <= returnLine) returnLine++
        if (inserted <= cursor) cursor++
        write(current.join('\n'))
        draw()
        const card = add.closest('article')
        const index = [...left.querySelectorAll('article')].indexOf(card)
        card.remove()
        added.textContent = `Added quote at ${fmtClock(item.at_ms)}.`
        pendingAdd = { index, target: focusAdd(index) }
        flush()
      }, 'sm review-add')
      add.disabled = readOnly || editor.value.includes(`${item.speaker}: "${quote}"`)
      const at = item.said ? quote.indexOf(item.said) : -1
      const words = at < 0 ? quote : [quote.slice(0, at), h('mark', null, item.said), quote.slice(at + item.said.length)]
      const old = item.earlier
      return h('article', { tabindex: -1 }, old && h('div', null,
        h('strong', null, 'Check both times. The number may have changed.'),
        h('div', { class: 'row small' }, fmtClock(old.at_ms), old.speaker, playAt(old.at_ms)), '“', old.quote, '”'),
      item.context && h('strong', null, item.context),
      h('div', { class: 'row small' }, h('span', { class: 'mono' }, fmtClock(item.at_ms)),
        h('strong', { class: 'grow' }, item.speaker), playAt(item.at_ms), !item.no_add && add), h('div', null, '“', words, '”'))
    }), remaining > 0 && nextPage, status)
    if (focused && index >= 0) focusAdd(index)
    else if (focused) {
      left.querySelector('button').focus({ preventScroll: true })
      if (added.textContent) left.prepend(added)
    }
  }

  function hints() {
    issues = new Map()
    source = draft.markdown.split('\n')
    following = draft.following
    transcript = segments()
    let inSummary = false
    unlinked.hidden = !source.some(raw => {
      if (/^\s*#/.test(raw)) {
        inSummary = /^\s*#+\s*(?:summary|overview|recap)\s*$/i.test(raw)
        return false
      }
      return inSummary && raw.trim() && !raw.match(clock)
    })
    unlinked.textContent = unlinked.hidden ? '' : 'Some summary text has no time links.'
    for (const w of draft.warnings || []) {
      if (!w.line) continue
      if (!issues.has(w.line)) issues.set(w.line, { items: [], key: draft.review_keys?.[w.line] })
      issues.get(w.line).items.push(w)
    }
    fill(checks, checkList(draft))
    paintLeft()
    for (const row of rows.values()) decorate(row)
    totals()
  }

  return {
    header, body, toolbar, toggle, undo, feedback,
    get checked() { return checked },
    get dirty() { return pending },
    selectText() { mode(true); editor.select() },
    update(current) {
      checks.style.visibility = editor.value === current.markdown ? '' : 'hidden'
      if (draft !== current) {
        draft = current
        readOnly = editor.readOnly
        checked = draft.checked || []
        editing = deleted = null
        pending = false
        cursor = 0
        lastLine = 0
        shown = pageSize
        extra = []
        feedback.textContent = ''
        author.textContent = draft.source === 'agent' ? 'By an agent' : 'By the notes model'
        showLeft(false)
        hints()
        mode(false)
      } else if (readOnly !== editor.readOnly) {
        readOnly = editor.readOnly
        for (const b of body.querySelectorAll('.review-main > .btn:last-child, .review-form button')) b.disabled = readOnly
        if (editing) editing.input.readOnly = readOnly
        hints()
      } else if (transcript !== segments()) {
        transcript = segments()
        for (const row of rows.values()) if (following?.[row.number]) decorate(row)
      }
    },
    saved(current, sent) {
      // A save refreshes the first page. Keep the rest of the open list,
      // minus added quotes and anything promoted to the first page.
      if (added.textContent) {
        const first = new Set((current.left_out || []).map(quoteKey))
        extra = extra.filter(i => !first.has(quoteKey(i)) && !current.markdown.includes(quoteLine(i, sentence(i))))
      } else {
        shown = pageSize
        extra = []
      }
      draft = current
      if (sent === checked) {
        checked = draft.checked || []
        pending = false
      }
      if (editor.value === draft.markdown) hints()
    },
  }
}
