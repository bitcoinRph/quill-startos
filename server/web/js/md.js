// A small, safe Markdown renderer. It builds DOM nodes with createElement and createTextNode only, so
// raw HTML in the source stays text. Links must be http, https or mailto. Citations such as [12:30],
// [1:02:03] and [Title, 12:30] become buttons (class "cite", data-ms); the caller handles the click.
import { parseClock, fmtClock } from './util.js'

const el = (tag, cls) => { const n = document.createElement(tag); if (cls) n.className = cls; return n }
const txt = (s) => document.createTextNode(s)

export function safeHref(raw) {
  let u
  try { u = new URL(raw) } catch { return null }
  return ['http:', 'https:', 'mailto:'].includes(u.protocol) ? u.href : null
}

const TIME = '(?:\\d{1,2}:)?\\d{1,2}:\\d{2}'
const INLINE = new RegExp([
  '(`+)([^`]+?)\\1', // 1,2 code
  '\\[([^\\]\\n]{1,200})\\]\\(([^)\\s]{1,2000})\\)', // 3,4 link
  `\\[(?:([^\\[\\]\\n]{1,120}?),\\s*)?(${TIME})\\]`, // 5,6 citation
  '\\*\\*([^*\\n]+?)\\*\\*', // 7 strong
  '__([^_\\n]+?)__', // 8 strong
  '~~([^~\\n]+?)~~', // 9 del
  '(?<![\\w*])\\*([^*\\s][^*\\n]*?)\\*(?![\\w*])', // 10 em
  '(?<![\\w])_([^_\\s][^_\\n]*?)_(?!\\w)', // 11 em
].join('|'))

export function inline(src, opts = {}, depth = 0) {
  const out = document.createDocumentFragment()
  let rest = String(src)
  while (rest) {
    const m = INLINE.exec(rest)
    if (!m) { out.append(txt(rest)); break }
    if (m.index) out.append(txt(rest.slice(0, m.index)))
    rest = rest.slice(m.index + m[0].length)
    const sub = (s) => (depth < 4 ? inline(s, opts, depth + 1) : txt(s))
    if (m[2] !== undefined) { const c = el('code'); c.textContent = m[2]; out.append(c) }
    else if (m[3] !== undefined) {
      const href = safeHref(m[4])
      if (!href) out.append(txt(m[3]))
      else {
        const a = el('a')
        a.href = href
        if (!href.startsWith('mailto:')) { a.target = '_blank'; a.rel = 'noopener noreferrer' }
        a.append(sub(m[3]))
        out.append(a)
      }
    } else if (m[6] !== undefined) {
      if (opts.citations === false) out.append(txt(m[0]))
      else {
        const ms = parseClock(m[6])
        const b = el('button', 'cite')
        b.type = 'button'
        b.dataset.ms = String(ms)
        if (m[5]) b.dataset.title = m[5]
        b.textContent = m[5] ? `${m[5]} ${fmtClock(ms)}` : fmtClock(ms)
        b.setAttribute('aria-label', `Jump to ${fmtClock(ms)}${m[5] ? ` in ${m[5]}` : ''}`)
        out.append(b)
      }
    } else if (m[7] !== undefined || m[8] !== undefined) { const s = el('strong'); s.append(sub(m[7] ?? m[8])); out.append(s) }
    else if (m[9] !== undefined) { const d = el('del'); d.append(sub(m[9])); out.append(d) }
    else { const e = el('em'); e.append(sub(m[10] ?? m[11])); out.append(e) }
  }
  return out
}

const LIST_RE = /^(\s*)([-*+]|\d+[.)])\s+(.*)$/

function buildList(items, st, opts) {
  const base = items[st.i].indent
  const list = el(items[st.i].ordered ? 'ol' : 'ul')
  while (st.i < items.length && items[st.i].indent >= base) {
    const it = items[st.i++]
    const li = el('li')
    const task = /^\[( |x|X)\]\s+(.*)$/.exec(it.text)
    if (task) {
      li.className = 'task'
      const box = el('input')
      box.type = 'checkbox'
      box.disabled = true
      box.checked = task[1] !== ' '
      box.setAttribute('aria-label', box.checked ? 'Done' : 'Not done')
      const body = el('span')
      body.append(inline(task[2], opts))
      li.append(box, body)
    } else li.append(inline(it.text, opts))
    if (st.i < items.length && items[st.i].indent > it.indent) li.append(buildList(items, st, opts))
    list.append(li)
  }
  return list
}

export function renderMarkdown(text, opts = {}) {
  const lines = String(text || '').replace(/\r\n?/g, '\n').split('\n')
  const out = document.createDocumentFragment()
  let i = 0
  while (i < lines.length) {
    const line = lines[i]
    if (!line.trim()) { i++; continue }
    if (/^\s*```/.test(line)) {
      const buf = []
      i++
      while (i < lines.length && !/^\s*```/.test(lines[i])) buf.push(lines[i++])
      i++
      const pre = el('pre'); const code = el('code'); code.textContent = buf.join('\n'); pre.append(code); out.append(pre)
      continue
    }
    const head = /^(#{1,6})\s+(.*?)\s*#*\s*$/.exec(line)
    if (head) { const n = Math.min(6, head[1].length + 2); const hd = el(`h${n}`); hd.append(inline(head[2], opts)); out.append(hd); i++; continue }
    if (/^\s*([-*_])(\s*\1){2,}\s*$/.test(line)) { out.append(el('hr')); i++; continue }
    if (/^\s*>/.test(line)) {
      const buf = []
      while (i < lines.length && /^\s*>/.test(lines[i])) buf.push(lines[i++].replace(/^\s*>\s?/, ''))
      const bq = el('blockquote'); bq.append(renderMarkdown(buf.join('\n'), opts)); out.append(bq)
      continue
    }
    if (LIST_RE.test(line)) {
      const items = []
      while (i < lines.length && lines[i].trim()) {
        const m = LIST_RE.exec(lines[i])
        if (m) items.push({ indent: m[1].replace(/\t/g, '    ').length, ordered: /\d/.test(m[2]), text: m[3] })
        else if (/^\s+\S/.test(lines[i]) && items.length) items[items.length - 1].text += ` ${lines[i].trim()}`
        else break
        i++
      }
      out.append(buildList(items, { i: 0 }, opts))
      continue
    }
    const buf = []
    while (i < lines.length && lines[i].trim() && !/^(#{1,6}\s|\s*```|\s*>|\s*([-*_])(\s*\2){2,}\s*$)/.test(lines[i]) && !LIST_RE.test(lines[i])) buf.push(lines[i++].trim())
    if (!buf.length) buf.push(lines[i++])
    const p = el('p'); p.append(inline(buf.join(' '), opts)); out.append(p)
  }
  return out
}

// A container holding rendered Markdown. onCite(ms, title, button) is called for citation clicks.
export function mdElement(text, { cls = 'md', citations = true, onCite = null } = {}) {
  const box = el('div', cls)
  box.append(renderMarkdown(text, { citations }))
  if (onCite) box.addEventListener('click', (e) => { const b = e.target.closest('button.cite'); if (b && box.contains(b)) onCite(Number(b.dataset.ms), b.dataset.title || '', b) })
  return box
}
