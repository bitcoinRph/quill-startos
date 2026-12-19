#!/usr/bin/env node
// Playwright smoke test for the Quill web UI: every view and the main flows.
//   node smoke.mjs                          starts the mock server in-process (all checks)
//   SMOKE_BASE_URL=http://127.0.0.1:8080 SMOKE_PASSWORD=secret node smoke.mjs     real server (read-only subset)
// Needs `require('playwright')` to resolve (Chromium is pre-installed in this environment).
// The Jitsi script is answered by a fake from this file: no real Jitsi server is contacted.
import { createRequire } from 'node:module'
import fs from 'node:fs'
import os from 'node:os'
import path from 'node:path'
import { startMock } from './mock_server.mjs'

const require = createRequire(import.meta.url)
const { chromium } = require('playwright')

const REAL = !!process.env.SMOKE_BASE_URL
const PASSWORD = process.env.SMOKE_PASSWORD || 'quill'
const FAIL_DIR = process.env.SMOKE_FAIL_DIR || path.join(os.tmpdir(), 'quill-smoke')
fs.mkdirSync(FAIL_DIR, { recursive: true })
let mock = null
let base = process.env.SMOKE_BASE_URL
if (!REAL) { mock = await startMock({ port: 0, password: PASSWORD }); base = mock.url }

const READY = 'MOCKREADY0000000000000001'
const LIVE = 'MOCKLIVE00000000000000003'
const BIG = 'MOCKBIG0000000000000000006'
const JITSI_ORIGIN = 'https://jitsi.example.com'

const results = []
const consoleErrors = []
let current = ''

const ONLY = process.env.SMOKE_ONLY ? new RegExp(process.env.SMOKE_ONLY, 'i') : null
async function step(name, fn) {
  if (ONLY && !ONLY.test(name) && !/sign|password|unauthenticated/i.test(name)) return
  current = name
  try {
    await fn()
    results.push({ name, ok: true })
    console.log(`PASS  ${name}`)
  } catch (e) {
    results.push({ name, ok: false })
    console.log(`FAIL  ${name}\n      ${String(e.message || e).split('\n').slice(0, 3).join('\n      ')}`)
    await page.screenshot({ path: path.join(FAIL_DIR, `${results.length}-${name.replace(/\W+/g, '-').slice(0, 40)}.png`) }).catch(() => {})
  }
}
const mockOnly = (name, fn) => (REAL ? Promise.resolve() : step(name, fn))
const expect = (cond, msg = 'expectation failed') => { if (!cond) throw new Error(msg) }
const mockApi = (p, body) => fetch(`${base}${p}`, body ? { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(body) } : undefined).then((r) => r.json())

const FAKE_JITSI = `
window.__jitsiCalls = window.__jitsiCalls || []
window.JitsiMeetExternalAPI = class {
  constructor(domain, opts) { this.opts = opts; window.__jitsiCalls.push({ domain, room: opts.roomName }); const f = document.createElement('div'); f.className = 'fake-jitsi'; f.textContent = 'Fake call ' + domain + '/' + opts.roomName; opts.parentNode.append(f) }
  addListener() {}
  dispose() { window.__jitsiDisposed = (window.__jitsiDisposed || 0) + 1 }
}`

const browser = await chromium.launch({ args: ['--use-fake-ui-for-media-stream', '--use-fake-device-for-media-stream'] })
const context = await browser.newContext({ viewport: { width: 1440, height: 900 }, permissions: ['microphone', 'clipboard-read', 'clipboard-write'] })
const jitsiRequests = []
await context.route(`${JITSI_ORIGIN}/**`, (route) => { jitsiRequests.push(route.request().url()); route.fulfill({ status: 200, contentType: 'text/javascript', body: FAKE_JITSI }) })
const page = await context.newPage()

const external = []
page.on('request', (r) => { const u = new URL(r.url()); if (!['127.0.0.1', 'localhost'].includes(u.hostname) && u.protocol.startsWith('http')) external.push(r.url()) })
page.on('pageerror', (e) => consoleErrors.push(`pageerror in "${current}": ${e.message}`))
page.on('console', (m) => {
  if (m.type() !== 'error') return
  const t = m.text()
  // Chromium logs every non-2xx response; these statuses are expected (sign-in, no LLM, missing feature, revoked link).
  if (/Failed to load resource.*\b(401|404|409|400)\b/.test(t)) return
  consoleErrors.push(`console.error in "${current}": ${t}`)
})
const wsFrames = { binary: [], text: [] }
page.on('websocket', (ws) => ws.on('framesent', (ev) => (typeof ev.payload === 'string' ? wsFrames.text.push(ev.payload) : wsFrames.binary.push(Buffer.from(ev.payload)))))

const go = async (hash) => {
  await page.goto(`${base}/${hash}`)
  await page.waitForSelector('.topbar, .share, .signin', { timeout: 8000 })
  await page.evaluate(() => document.activeElement && document.activeElement.blur())
}
const tab = (name) => page.locator('[role=tab]:visible', { hasText: name }).first()
const bodyText = () => page.evaluate(() => document.body.innerText)

try {
  // ================================================================ sign in and shell
  await step('unauthenticated visit lands on sign-in', async () => {
    await page.goto(`${base}/`)
    await page.waitForURL(/#\/signin/, { timeout: 8000 })
  })
  await step('wrong password shows an error', async () => {
    await page.fill('input[type=password]', 'definitely-wrong')
    await page.click('button[type=submit]')
    await page.waitForSelector('.notice.error', { timeout: 5000 })
  })
  await step('sign in succeeds and shows the app shell', async () => {
    await page.fill('input[type=password]', PASSWORD)
    await page.click('button[type=submit]')
    await page.waitForSelector('.topbar', { timeout: 8000 })
    for (const n of ['Home', 'Meetings', 'Ask', 'Actions', 'People', 'Settings']) expect(await page.locator('.side a', { hasText: n }).count() > 0, `sidebar link ${n}`)
  })

  // ================================================================ home
  await step('home: live banner, calendar, recent meetings and open actions', async () => {
    await go('#/')
    if (REAL) { await page.waitForSelector('main h1', { timeout: 8000 }); return } // a real server has its own data
    await page.waitForSelector('.live-banner', { timeout: 8000 })
    expect((await page.textContent('.live-banner')).includes('Design critique'), 'live banner names the live meeting')
    await page.waitForSelector('.ev', { timeout: 5000 })
    expect(await page.locator('.ev').count() === 3, 'three calendar events')
    await page.waitForSelector('.mrow', { timeout: 5000 })
    expect(await page.locator('.act-text, .acts li').count() >= 2, 'open action items listed')
  })
  await mockOnly('home: auto-join toggle saves per event', async () => {
    const ev = page.locator('.ev', { hasText: 'Sprint planning' })
    await ev.locator('label.switch, .switch').first().click()
    await page.waitForFunction(async () => { const r = await (await fetch('/api/v1/calendar/events')).json(); return r.events.find((e) => e.title === 'Sprint planning').auto_join === true }, null, { timeout: 4000 })
  })

  // ================================================================ meetings list and search
  await step('meetings list renders with filters', async () => {
    await go('#/meetings')
    await page.waitForSelector('.mrow', { timeout: 8000 })
    if (!REAL) expect(await page.locator('.mrow').count() >= 6, 'at least six rows')
  })
  await mockOnly('meetings: title search and transcript hits', async () => {
    await page.fill('#q', 'roadmap')
    await page.waitForSelector('.hit', { timeout: 5000 })
    expect(await page.locator('.hit mark').count() > 0, 'matches are marked')
    await page.fill('#q', '')
    await page.waitForFunction(() => document.querySelectorAll('.mrow').length >= 6)
  })

  // ================================================================ meeting page
  await mockOnly('meeting: notes render and citations are buttons', async () => {
    await go(`#/meeting/${READY}`)
    await page.waitForSelector('.seg', { timeout: 8000 })
    expect(await page.locator('.md button.cite').count() >= 4, 'citation buttons in the notes')
    expect(await page.locator('.md a[href^="https://example.com"]').count() === 1, 'https link kept')
    expect(await page.locator('.md a[href^="mailto:"]').count() === 1, 'mailto link kept')
    expect((await page.locator('.md').first().textContent()).includes('Q4 roadmap'), 'notes text')
  })
  await mockOnly('meeting: citation click seeks the transcript and the audio', async () => {
    await page.locator('.md button.cite', { hasText: '0:12' }).first().click()
    await page.waitForFunction(() => [...document.querySelectorAll('audio')].some((a) => a.readyState >= 1 && Math.abs(a.currentTime - 12) < 2), null, { timeout: 8000 })
    await page.waitForFunction(() => document.querySelector('.seg.on, .seg.active, .seg[aria-current]'), null, { timeout: 3000 })
  })
  await mockOnly('meeting: one player controls every track (play, pause, mute lane)', async () => {
    const n = await page.locator('.player audio').count()
    expect(n === 2, `one audio element per track, got ${n}`)
    if (await page.locator('.player button[aria-label=Play]').count()) await page.click('.player button[aria-label=Play]')
    await page.waitForFunction(() => [...document.querySelectorAll('audio')].every((a) => !a.paused), null, { timeout: 5000 })
    await page.waitForTimeout(700)
    const t = await page.evaluate(() => [...document.querySelectorAll('audio')].map((a) => a.currentTime))
    expect(Math.abs(t[0] - t[1]) < 0.8, `lanes stay in sync: ${t.join(' / ')}`)
    await page.click('.player button[aria-label=Pause]')
    await page.locator('.player .plane-toggles input').first().uncheck()
    expect(await page.evaluate(() => document.querySelector('audio').muted), 'lane muted')
    await page.locator('.player .plane-toggles input').first().check()
  })
  await mockOnly('meeting: transcript search and speaker filter', async () => {
    await page.fill('#tr-search', 'jitsi')
    await page.waitForFunction(() => document.querySelectorAll('.seg').length < 14 && document.querySelectorAll('.seg mark').length > 0)
    await page.fill('#tr-search', '')
    await page.selectOption('select[aria-label="Filter by speaker"]', { label: 'Them' })
    await page.waitForFunction(() => /^7 of 14/.test(document.querySelector('.tr-count').textContent))
    await page.selectOption('select[aria-label="Filter by speaker"]', { label: 'Everyone' })
  })
  await mockOnly('meeting: marked moments show in the transcript and the list', async () => {
    expect((await page.textContent('.moments-box')).includes('Ship date agreed'), 'moment listed')
    await page.evaluate(() => { document.querySelector('.tr').scrollTop = 0 })
    await page.waitForSelector('.seg .moment-tag, .seg .moment', { timeout: 3000 })
  })
  await mockOnly('meeting: user notes autosave', async () => {
    await tab('My notes').click()
    await page.fill('textarea.notes-area', 'smoke test note')
    await page.waitForFunction(() => /Saved/.test(document.querySelector('.savestate')?.textContent || ''), null, { timeout: 5000 })
    const st = await (await fetch(`${base}/__mock/state`)).json()
    expect(st.meetings.find((m) => m.id === READY).user_notes_md === 'smoke test note', 'saved on the server')
  })
  await mockOnly('meeting: speakers panel shows talk time, renames and remembers a voice', async () => {
    await tab('Speakers').click()
    await page.waitForSelector('.spk-row', { timeout: 5000 })
    expect(await page.locator('.spk-row').count() === 2, 'two speakers')
    expect((await page.textContent('.spk-panel')).includes('talking'), 'talk time shown')
    const input = page.locator('.spk-row input').nth(1)
    await input.fill('Sam')
    await input.press('Enter')
    await page.waitForFunction(() => [...document.querySelectorAll('.spk-row input')].some((i) => i.value === 'Sam'))
    await page.waitForFunction(() => [...document.querySelectorAll('.seg')].some((s) => /Sam/.test(s.textContent)), null, { timeout: 5000 })
    await page.locator('.spk-row button:not([disabled])', { hasText: 'Remember this voice' }).first().click()
    await page.waitForSelector('.spk-row .chip.accent', { timeout: 5000 })
  })
  await mockOnly('meeting: Ask Quill streams an answer with citations and recipes', async () => {
    await tab('Ask Quill').click()
    await page.locator('.recipe', { hasText: 'Decisions' }).first().click()
    await page.waitForSelector('.chat-answer', { timeout: 5000 })
    await page.waitForSelector('.sources .chip', { timeout: 8000 })
    expect(await page.locator('.chat-answer button.cite').count() >= 1, 'inline citation is a button')
    await page.fill('textarea.chat-input', 'What did we decide?')
    await page.press('textarea.chat-input', 'Enter')
    await page.waitForFunction(() => document.querySelectorAll('.msg.assistant .chat-answer').length >= 2 && document.querySelectorAll('.sources').length >= 2, null, { timeout: 8000 })
    await page.locator('.sources .chip').first().click()
    await page.waitForFunction(() => [...document.querySelectorAll('audio')].some((a) => a.currentTime > 3), null, { timeout: 6000 })
  })
  await mockOnly('meeting: action items check off and can be added', async () => {
    await tab('Actions').click()
    await page.waitForSelector('.act-check, .acts input[type=checkbox]', { timeout: 5000 })
    await page.locator('.acts input[type=checkbox]').first().check()
    await page.waitForFunction(async (id) => { const r = await (await fetch(`/api/v1/actions?meeting_id=${id}`)).json(); return r.actions.filter((a) => a.done).length === 2 }, READY, { timeout: 4000 })
    await page.fill('input[aria-label="New action item"]', 'Book the room')
    await page.press('input[aria-label="New action item"]', 'Enter')
    await page.waitForFunction(() => /Book the room/.test(document.body.innerText), null, { timeout: 4000 })
  })
  await mockOnly('meeting: share dialog creates, lists and revokes a link', async () => {
    await page.click('button:has-text("Share")')
    await page.waitForSelector('dialog[open]')
    await page.check('#share-tr')
    await page.click('dialog button:has-text("Create link")')
    await page.waitForSelector('dialog .secret code', { timeout: 5000 })
    const url = await page.textContent('dialog .secret code')
    expect(/#\/s\/[\w-]{32}$/.test(url), `share url ${url}`)
    await page.click('dialog button:has-text("Copy link")')
    expect((await page.evaluate(() => navigator.clipboard.readText())) === url, 'link copied to the clipboard')
    expect(await page.locator('dialog .badge', { hasText: 'Active' }).count() === 1, 'listed as active')
    globalThis.__shareUrl = url
    await page.keyboard.press('Escape')
  })
  await mockOnly('public share page: no chrome, only the public endpoint, notes and transcript', async () => {
    const anon = await browser.newContext({ viewport: { width: 1280, height: 800 } })
    const ap = await anon.newPage()
    const calls = []
    ap.on('request', (r) => { if (r.url().includes('/api/') || r.url().includes('/health')) calls.push(new URL(r.url()).pathname) })
    await ap.goto(globalThis.__shareUrl.replace(/^https?:\/\/[^/]+/, base))
    await ap.waitForSelector('.share .md', { timeout: 8000 })
    expect((await ap.textContent('.share')).includes('Product roadmap review'), 'title')
    expect(await ap.locator('.side, .topbar, .bottomnav, .gsearch').count() === 0, 'no app chrome')
    expect(await ap.locator('.share .md button.cite').count() >= 1, 'citations present')
    expect((await ap.textContent('.share')).includes('Thanks everyone for joining'), 'transcript included')
    expect(calls.length > 0 && calls.every((p) => p.startsWith('/api/v1/public/shares/')), `only public calls: ${calls.join(', ')}`)
    expect(await ap.locator('audio, .player').count() === 0, 'no audio on the public page')
    await ap.goto(`${base}/#/s/${'x'.repeat(32)}`)
    await ap.waitForSelector('text=This link is not available', { timeout: 5000 })
    await anon.close()
  })
  await mockOnly('meeting: revoked share link stops working', async () => {
    await go(`#/meeting/${READY}`)
    await page.waitForSelector('.seg')
    await page.click('button:has-text("Share")')
    await page.waitForSelector('dialog .badge', { timeout: 5000 })
    await page.click('dialog button:has-text("Revoke")')
    await page.waitForSelector('dialog .badge:has-text("Revoked")', { timeout: 4000 })
    await page.keyboard.press('Escape')
    const anon = await browser.newContext()
    const ap = await anon.newPage()
    await ap.goto(globalThis.__shareUrl.replace(/^https?:\/\/[^/]+/, base))
    await ap.waitForSelector('text=This link is not available', { timeout: 5000 })
    await anon.close()
  })
  await mockOnly('meeting: follow-up email draft and send to a destination', async () => {
    await page.click('button:has-text("Follow-up")')
    await page.waitForSelector('dialog textarea', { timeout: 5000 })
    expect((await page.inputValue('dialog textarea')).includes('Thanks for your time'), 'draft text')
    await page.keyboard.press('Escape')
    await page.click('button:has-text("Send")')
    await page.waitForSelector('dialog', { timeout: 4000 })
    await page.click('dialog button:has-text("Send"):not([disabled])')
    await page.waitForFunction(() => /Sent|sent/.test(document.body.innerText), null, { timeout: 4000 })
    await page.keyboard.press('Escape').catch(() => {})
  })
  await mockOnly('meeting: export menu offers transcript formats and notes', async () => {
    await page.locator('summary', { hasText: 'Export' }).first().click()
    for (const t of ['(.srt)', '(.vtt)', 'Notes (Markdown)']) expect(await page.locator('.menu-list button', { hasText: t }).first().isVisible(), `export item ${t}`)
    const [dl] = await Promise.all([page.waitForEvent('download', { timeout: 5000 }), page.locator('.menu-list button', { hasText: '(.srt)' }).first().click()])
    expect(/\.srt$/.test(dl.suggestedFilename()), dl.suggestedFilename())
  })

  // ================================================================ live meeting: partials
  await mockOnly('live meeting: a partial line appears and is replaced by the final segment', async () => {
    await go(`#/meeting/${LIVE}`)
    await page.waitForSelector('.badge.live', { timeout: 5000 })
    await page.waitForSelector('.seg.partial', { timeout: 9000 })
    const before = await page.locator('.seg:not(.partial)').count()
    expect(await page.locator('.seg.partial').count() === 1, 'one partial per track')
    await page.waitForFunction((n) => !document.querySelector('.seg.partial') && document.querySelectorAll('.seg:not(.partial)').length > n, before, { timeout: 6000 })
  })
  await mockOnly('live meeting: Mark moment adds a highlight', async () => {
    await page.click('button:has-text("Mark moment")')
    await page.waitForSelector('.moments-box', { timeout: 4000 })
    const st = await (await fetch(`${base}/__mock/state`)).json()
    expect(st.meetings.find((m) => m.id === LIVE).highlights >= 1, 'stored on the server')
  })

  // ================================================================ long transcript (virtualized)
  await mockOnly('5,000-line transcript: few rows in the DOM, fast scrolling, search', async () => {
    await go(`#/meeting/${BIG}`)
    await page.waitForSelector('.seg', { timeout: 15000 })
    await page.waitForFunction(() => /5,?000/.test(document.querySelector('.tr-count')?.textContent || ''), null, { timeout: 15000 })
    const rendered = await page.locator('.seg').count()
    expect(rendered > 5 && rendered < 150, `rendered rows: ${rendered}`)
    const t0 = Date.now()
    const info = await page.evaluate(async () => {
      const sc = document.querySelector('.tr')
      const max = sc.scrollHeight - sc.clientHeight
      let worst = 0
      for (let i = 1; i <= 30; i++) { const t = performance.now(); sc.scrollTop = (max * i) / 30; await new Promise((r) => requestAnimationFrame(() => r())); worst = Math.max(worst, performance.now() - t) }
      return { max, rows: document.querySelectorAll('.seg').length, worst, text: document.querySelector('.seg')?.textContent || '' }
    })
    expect(info.rows < 150, `rows after scrolling: ${info.rows}`)
    expect(info.worst < 250, `slowest scroll frame ${info.worst.toFixed(0)} ms`)
    expect(info.max > 100000, `list is tall: ${info.max}`)
    expect(Date.now() - t0 < 6000, 'scroll pass took too long')
    await page.fill('#tr-search', 'zebra')
    await page.waitForFunction(() => document.querySelectorAll('.seg mark').length === 1 && /zebra/.test(document.querySelector('.seg mark').textContent), null, { timeout: 5000 })
    await page.fill('#tr-search', '')
  })

  // ================================================================ room (Jitsi is faked)
  await mockOnly('room: the Jitsi script loads only on the room view, only for an allowed domain', async () => {
    expect(jitsiRequests.length === 0, `no Jitsi request before the room: ${jitsiRequests.join(',')}`)
    await go('#/room/evil.example.net/some-room')
    await page.waitForSelector('text=This Jitsi server is not allowed', { timeout: 5000 })
    expect(jitsiRequests.length === 0, 'a domain outside the list is never loaded')
    await go('#/room/jitsi.example.com/smoke-room')
    await page.waitForSelector('.fake-jitsi', { timeout: 8000 })
    expect(jitsiRequests.length === 1 && jitsiRequests[0] === `${JITSI_ORIGIN}/external_api.js`, jitsiRequests.join(','))
    const calls = await page.evaluate(() => window.__jitsiCalls)
    expect(calls.length === 1 && calls[0].room === 'smoke-room', JSON.stringify(calls))
  })
  await mockOnly('room: send the notetaker, invite link, transcript, notes, pause, mark, stop', async () => {
    await page.click('button:has-text("Send the notetaker")')
    await page.waitForFunction(() => /#\/room\/.*\?m=/.test(location.hash), null, { timeout: 5000 })
    await page.waitForFunction(() => /listening|lobby|starting/i.test(document.querySelector('.room-bot, .room-status, .notice')?.textContent || document.body.innerText), null, { timeout: 6000 })
    expect((await bodyText()).includes('https://jitsi.example.com/smoke-room'), 'invite link shown')
    await page.fill('.room-notes textarea, textarea.notes-area', 'room note').catch(() => {})
    await page.waitForFunction(() => /Notetaker is listening/.test(document.body.innerText), null, { timeout: 8000 })
    await page.click('button:has-text("Pause")')
    await page.waitForFunction(() => /Resume/.test(document.body.innerText) && /Paused/.test(document.body.innerText), null, { timeout: 6000 })
    await page.click('button:has-text("Resume")')
    await page.waitForFunction(() => /Pause/.test(document.body.innerText) && !/Paused/.test(document.body.innerText), null, { timeout: 6000 })
    await page.click('button:has-text("Mark moment")')
    await page.waitForFunction(() => /marked/i.test(document.body.innerText), null, { timeout: 4000 })
    await page.click('button:has-text("Ask Quill")')
    await page.waitForSelector('dialog[open] textarea.chat-input', { timeout: 4000 })
    await page.keyboard.press('Escape')
    await page.click('button:has-text("Stop")')
    const ok = page.locator('dialog button:has-text("Stop")')
    if (await ok.count()) await ok.last().click()
    await page.waitForFunction(() => /ended|processing|Meeting ended/i.test(document.body.innerText), null, { timeout: 8000 })
  })
  await mockOnly('New meeting room: one click creates a room, sends the bot and opens it', async () => {
    await go('#/')
    await page.locator('.topbar .new-room').click()
    await page.waitForFunction(() => /#\/room\/jitsi\.example\.com\/[\w-]+\?m=/.test(location.hash), null, { timeout: 8000 })
    await page.waitForSelector('.fake-jitsi', { timeout: 8000 })
  })
  await mockOnly('home: Join now sends the bot to a calendar event', async () => {
    await go('#/')
    await page.locator('.ev', { hasText: 'Sprint planning' }).locator('button:has-text("Join now")').click()
    await page.waitForFunction(() => /#\/room\/jitsi\.example\.com\/sprint-planning/.test(location.hash), null, { timeout: 6000 })
  })

  // ================================================================ ask, actions, people
  await mockOnly('ask: chat across meetings, citations link to the meeting, history kept', async () => {
    await go('#/ask')
    await page.fill('textarea.chat-input', 'Where do we stand on the recorder?')
    await page.press('textarea.chat-input', 'Enter')
    await page.waitForSelector('.sources .chip', { timeout: 8000 })
    await page.locator('.sources .chip').first().click()
    await page.waitForFunction(() => /#\/meeting\/MOCKREADY/.test(location.hash) && /t=/.test(location.hash), null, { timeout: 4000 })
    await go('#/ask')
    await page.waitForSelector('.thread-list li button, .thread-list li a', { timeout: 5000 })
    expect(await page.locator('.thread-list li').count() >= 1, 'thread history lists the chat')
  })
  await mockOnly('actions: filter by owner and state, add, check, edit', async () => {
    await go('#/actions')
    await page.waitForSelector('.acts li', { timeout: 5000 })
    const open = await page.locator('.acts li').count()
    await page.selectOption('select[aria-label="Filter by owner"]', { label: 'Bob' })
    await page.waitForFunction(() => document.querySelectorAll('.acts li').length === 1)
    await page.selectOption('select[aria-label="Filter by owner"]', { index: 0 })
    await page.waitForFunction((n) => document.querySelectorAll('.acts li').length === n, open)
    await page.locator('.seg-btn', { hasText: 'Done' }).click()
    await page.waitForFunction(() => document.querySelectorAll('.acts li').length >= 1)
    await page.locator('.seg-btn', { hasText: 'Open' }).click()
    await page.fill('input[aria-label="New action item"]', 'Order stickers')
    await page.press('input[aria-label="New action item"]', 'Enter')
    await page.waitForFunction(() => /Order stickers/.test(document.body.innerText), null, { timeout: 4000 })
    await page.locator('button[aria-label^="Edit: Order stickers"]').click()
    await page.fill('input[aria-label="Task"]', 'Order more stickers')
    await page.press('input[aria-label="Task"]', 'Enter')
    await page.waitForFunction(() => /Order more stickers/.test(document.body.innerText), null, { timeout: 4000 })
  })
  await mockOnly('people: list, search and person page', async () => {
    await go('#/people')
    await page.waitForSelector('.prow', { timeout: 5000 })
    expect(await page.locator('.prow').count() === 4, 'four people')
    await page.fill('input[aria-label="Search people"]', 'priya')
    await page.waitForFunction(() => document.querySelectorAll('.prow').length === 1)
    await page.click('.prow')
    await page.waitForSelector('.person-head', { timeout: 5000 })
    expect((await bodyText()).includes('Product roadmap review'), 'their meetings listed')
    await page.fill('#p-company', 'Acme Inc')
    await page.click('button:has-text("Save")')
    await page.waitForFunction(() => /Saved/.test(document.body.innerText), null, { timeout: 4000 })
  })

  // ================================================================ settings
  await step('settings: general, agents, keys, status, templates, webhooks render', async () => {
    await go('#/settings/general')
    await page.waitForSelector('[role=tabpanel] .card', { timeout: 5000 })
    await go('#/settings/keys')
    await page.fill('#key-name', 'smoke key')
    await page.click('button:has-text("Create key")')
    await page.waitForSelector('.secret code', { timeout: 5000 })
    expect(REAL || /^qk_/.test(await page.textContent('.secret code')), 'secret shown once')
    await go('#/settings/agents')
    const snip = await page.textContent('.snippet pre')
    expect(snip.includes(`${new URL(base).origin}/mcp`) && snip.includes('Authorization: Bearer'), 'snippet uses the page origin')
    await go('#/settings/status')
    await page.waitForSelector('.kv')
    await go('#/settings/templates')
    await page.waitForSelector('.list li')
    await go('#/settings/webhooks')
    await page.waitForSelector('form')
  })
  await mockOnly('settings: calendar feeds add, sync and remove', async () => {
    await go('#/settings/calendar')
    await page.waitForSelector('text=Work calendar', { timeout: 5000 })
    await page.fill('input[type=url]', 'https://calendar.example.com/team.ics')
    await page.getByLabel('Name').fill('Team')
    await page.click('button:has-text("Add feed")')
    await page.waitForFunction(() => document.querySelectorAll('[role=tabpanel] .list li').length >= 2, null, { timeout: 4000 })
    await page.locator('button:has-text("Sync now")').first().click()
    await page.waitForFunction(() => /Synced|synced/.test(document.body.innerText), null, { timeout: 4000 })
  })
  await mockOnly('settings: destinations add and Test button reports the result', async () => {
    await go('#/settings/destinations')
    await page.waitForSelector('text=Team channel', { timeout: 5000 })
    await page.locator('button:has-text("Test")').first().click()
    await page.waitForFunction(() => /works|sent|Test message/i.test(document.body.innerText), null, { timeout: 4000 })
  })
  await mockOnly('settings: voices list and delete, vocabulary add and remove', async () => {
    await go('#/settings/voices')
    await page.waitForFunction(() => [...document.querySelectorAll('input')].some((i) => i.value === 'Priya Raman'), null, { timeout: 5000 })
    await go('#/settings/vocabulary')
    await page.getByLabel('When the transcript says').fill('quill app')
    await page.getByLabel('Write it as').fill('Quill')
    await page.click('button:has-text("Add word")')
    await page.waitForSelector('text=quill app', { timeout: 4000 })
  })
  await mockOnly('settings: recipes (built-ins read-only, custom added) and agent brief saved', async () => {
    await go('#/settings/recipes')
    await page.waitForSelector('text=Catch me up', { timeout: 5000 })
    expect(await page.locator('text=Customer pains').count() === 1, 'custom recipe listed')
    await go('#/settings/ai')
    await page.waitForSelector('textarea', { timeout: 5000 })
    await page.fill('textarea', 'I run Acme, a 12 person hardware company.')
    await page.click('button:has-text("Save")')
    await page.waitForFunction(async () => (await (await fetch('/api/v1/settings')).json()).settings['ai.agent_brief'].includes('Acme'), null, { timeout: 4000 })
  })

  // ================================================================ markdown safety
  await mockOnly('markdown: raw HTML and javascript: links stay inert', async () => {
    const evil = ['# Title <script>window.__pwned=1</script>', '<img src=x onerror="window.__pwned=1">', '[click](javascript:window.__pwned=1)', '[data](data:text/html,<b>x</b>)', '<a href="javascript:window.__pwned=1">raw</a>', '**bold** and [ok](https://example.com/ok)', '[0:07]'].join('\n\n')
    const r = await context.request.put(`${base}/api/v1/meetings/MOCKOLD1000000000000000000/notes`, { data: { markdown: evil, source: 'agent' } })
    expect(r.ok(), 'notes saved')
    await context.request.post(`${base}/api/v1/meetings/MOCKOLD1000000000000000000/highlights`, { data: { at_ms: 1000, text: '<img src=x onerror="window.__pwned=1">' } })
    await go('#/meeting/MOCKOLD1000000000000000000')
    await page.waitForSelector('.md', { timeout: 5000 })
    await page.waitForTimeout(400)
    const info = await page.evaluate(() => {
      const md = document.querySelector('.md')
      return { img: document.querySelectorAll('.md img, .moments-box img').length, script: md.querySelectorAll('script').length, js: [...document.querySelectorAll('a')].filter((a) => /^(javascript|data):/i.test(a.getAttribute('href') || '')).length, handlers: [...document.querySelectorAll('*')].filter((e) => e.hasAttribute('onerror') || e.hasAttribute('onclick')).length, pwned: window.__pwned, text: md.textContent, https: md.querySelectorAll('a[href^="https://example.com/ok"]').length, bold: md.querySelectorAll('strong').length, cite: md.querySelectorAll('button.cite').length }
    })
    expect(info.img === 0 && info.script === 0 && info.js === 0 && info.handlers === 0 && !info.pwned, JSON.stringify(info))
    expect(info.text.includes('<img src=x onerror=') || info.text.includes('click'), 'unsafe text is shown as text, not run')
    expect(info.https === 1 && info.bold >= 1 && info.cite === 1, 'safe markdown still renders')
    expect((await page.textContent('.moments-box')).includes('<img src=x'), 'highlight text is plain text')
  })

  // ================================================================ no LLM and missing features
  await mockOnly('no LLM: notes, ask and follow-up explain the fix instead of failing', async () => {
    await mockApi('/__mock/config', { noLlm: true })
    await go(`#/meeting/${READY}`)
    await page.waitForSelector('.seg')
    await tab('Notes').click()
    await page.locator('button:has-text("Regenerate")').click()
    await page.waitForFunction(() => /Configure Notes LLM/.test(document.body.innerText), null, { timeout: 5000 })
    await tab('Ask Quill').click()
    await page.fill('textarea.chat-input', 'Anything?')
    await page.press('textarea.chat-input', 'Enter')
    await page.waitForFunction(() => document.querySelectorAll('.msg.system').length === 1 && /Configure Notes LLM/.test(document.querySelector('.msg.system').textContent), null, { timeout: 5000 })
    await page.click('button:has-text("Follow-up")')
    await page.waitForFunction(() => /Configure Notes LLM/.test(document.querySelector('dialog')?.textContent || ''), null, { timeout: 5000 })
    await page.keyboard.press('Escape')
    await go('#/ask')
    await page.fill('textarea.chat-input', 'Anything?')
    await page.press('textarea.chat-input', 'Enter')
    await page.waitForFunction(() => /Configure Notes LLM/.test(document.body.innerText), null, { timeout: 5000 })
    await mockApi('/__mock/config', { noLlm: false })
  })
  await mockOnly('older server: a 404 feature shows an explanation, never a broken page', async () => {
    await mockApi('/__mock/config', { missing: ['/calendar', '/people', '/actions', '/voices', '/vocabulary', '/recipes', '/destinations', '/jitsi'] })
    for (const [hash, text] of [['#/', 'Calendar is not available'], ['#/people', 'not available'], ['#/actions', 'not available'], ['#/settings/voices', 'not available'], ['#/settings/destinations', 'not available'], ['#/room/jitsi.example.com/x', 'not available']]) {
      await go(hash)
      await page.waitForFunction((t) => document.body.innerText.includes(t), text, { timeout: 6000 })
      expect(await page.locator('.topbar').count() === 1, `${hash} keeps the app shell`)
    }
    await go(`#/meeting/${READY}`)
    await page.waitForSelector('.seg', { timeout: 6000 })
    expect(await page.locator('.md').count() > 0, 'meeting page still works without the new endpoints')
    await mockApi('/__mock/reset', {})
  })

  // ================================================================ command palette, shortcuts, theme, phone, PWA
  await step('command palette: Ctrl+K searches meetings and runs commands', async () => {
    await go('#/')
    await page.keyboard.press('Control+k')
    await page.waitForSelector('.pal-input', { timeout: 3000 })
    expect(await page.evaluate(() => document.activeElement.classList.contains('pal-input')), 'input focused')
    if (!REAL) {
      await page.fill('.pal-input', 'roadmap')
      await page.waitForSelector('.pal-group:has-text("In transcripts")', { timeout: 4000 })
      await page.keyboard.press('Enter')
      await page.waitForFunction(() => /#\/meeting\/MOCKREADY/.test(location.hash), null, { timeout: 4000 })
      await page.keyboard.press('Control+k') // the search closed the palette; a real server still has it open
    }
    await page.fill('.pal-input', 'actions')
    await page.waitForSelector('.opt', { timeout: 3000 })
    await page.keyboard.press('Enter')
    await page.waitForFunction(() => /#\/actions/.test(location.hash), null, { timeout: 4000 })
    await page.keyboard.press('Control+k')
    await page.keyboard.press('Escape')
    await page.waitForFunction(() => !document.querySelector('.pal-input'))
  })
  await step('shortcuts: ? opens help, g then m navigates, / focuses search', async () => {
    await go('#/')
    await page.keyboard.press('?')
    await page.waitForSelector('dialog[open]', { timeout: 3000 })
    expect((await page.textContent('dialog[open]')).includes('Open the command palette'), 'help lists the palette')
    await page.keyboard.press('Escape')
    await page.keyboard.press('g'); await page.keyboard.press('m')
    await page.waitForFunction(() => /#\/meetings/.test(location.hash), null, { timeout: 3000 })
    await page.keyboard.press('/')
    // The meetings view is still drawing when the key lands, so wait for the focus instead of reading it at once.
    const focused = await page.waitForFunction(() => document.activeElement && document.activeElement.type === 'search', null, { timeout: 3000 }).then(() => true, () => false)
    expect(focused, 'search focused')
    await page.keyboard.press('Escape')
  })
  await step('global search dropdown finds meetings as you type', async () => {
    await go('#/')
    await page.fill('.gsearch input', 'retro')
    if (!REAL) await page.waitForSelector('.gsearch .opt, .gsearch [role=option]', { timeout: 5000 })
    await page.fill('.gsearch input', '')
  })
  await step('dialogs trap focus and return it', async () => {
    await go('#/')
    await page.keyboard.press('?')
    await page.waitForSelector('dialog[open]')
    for (let i = 0; i < 12; i++) await page.keyboard.press('Tab')
    expect(await page.evaluate(() => !!document.activeElement.closest('dialog')), 'focus stays inside the dialog')
    await page.keyboard.press('Escape')
    await page.waitForFunction(() => !document.querySelector('dialog[open]'))
  })
  await step('theme: toggle switches light and dark and survives a reload', async () => {
    await go('#/')
    const before = await page.evaluate(() => document.documentElement.dataset.theme || 'system')
    for (let i = 0; i < 3; i++) {
      await page.click('.side button:has-text("Theme")')
      const t = await page.evaluate(() => document.documentElement.dataset.theme || 'system')
      if (t === 'dark') break
    }
    expect(await page.evaluate(() => document.documentElement.dataset.theme) === 'dark', 'dark theme set')
    const bg = await page.evaluate(() => getComputedStyle(document.body).backgroundColor)
    expect(bg !== 'rgb(238, 242, 240)', `dark background applied (${bg})`)
    await page.reload(); await page.waitForSelector('.topbar')
    expect(await page.evaluate(() => document.documentElement.dataset.theme) === 'dark', 'persisted')
    for (let i = 0; i < 3; i++) { if ((await page.evaluate(() => document.documentElement.dataset.theme || 'system')) === before) break; await page.click('.side button:has-text("Theme")') }
  })
  await step('phone layout: bottom navigation, no horizontal scroll on every view', async () => {
    const pc = await browser.newContext({ viewport: { width: 390, height: 844 }, deviceScaleFactor: 2, hasTouch: true, isMobile: true })
    await pc.route(`${JITSI_ORIGIN}/**`, (route) => route.fulfill({ status: 200, contentType: 'text/javascript', body: FAKE_JITSI }))
    const pp = await pc.newPage()
    await pp.goto(`${base}/`); await pp.waitForSelector('input[type=password]')
    await pp.fill('input[type=password]', PASSWORD); await pp.click('button[type=submit]')
    await pp.waitForSelector('.bottomnav', { timeout: 8000 })
    expect(await pp.locator('.side').isVisible() === false, 'sidebar hidden on phones')
    const hashes = ['#/', '#/meetings', '#/ask', '#/actions', '#/people', '#/settings/general', '#/new/recorder', '#/new/bot', '#/new/upload']
    if (!REAL) hashes.push(`#/meeting/${READY}`, `#/meeting/${LIVE}`, '#/room/jitsi.example.com/phone-room', '#/settings/calendar', '#/settings/destinations')
    for (const h of hashes) {
      await pp.goto(`${base}/${h}`); await pp.waitForTimeout(700)
      const over = await pp.evaluate(() => document.documentElement.scrollWidth - document.documentElement.clientWidth)
      expect(over <= 0, `${h} scrolls sideways by ${over}px`)
    }
    await pc.close()
  })
  await step('PWA: manifest, icons and a shell-only service worker', async () => {
    await go('#/')
    const man = await (await fetch(`${base}/manifest.webmanifest`)).json()
    expect(man.name && man.display === 'standalone' && man.icons.length >= 2 && man.start_url, 'manifest fields')
    for (const i of man.icons) { const r = await fetch(new URL(i.src, `${base}/`)); expect(r.ok && /image\//.test(r.headers.get('content-type')), `icon ${i.src}`) }
    expect(await page.locator('link[rel=manifest]').count() === 1, 'manifest linked')
    const reg = await page.evaluate(async () => { const r = await navigator.serviceWorker.getRegistration(); if (!r) return null; await navigator.serviceWorker.ready; return { scope: r.scope } })
    expect(reg, 'service worker registered')
    await page.reload(); await page.waitForSelector('.topbar')
    await page.waitForTimeout(800)
    const cached = await page.evaluate(async () => { const out = []; for (const k of await caches.keys()) for (const r of await (await caches.open(k)).keys()) out.push(new URL(r.url).pathname); return out })
    expect(cached.length > 0 && cached.every((p) => !/^\/(api|health|bot|mcp|__mock)/.test(p) && !/audio/.test(p)), `cache holds only the shell: ${cached.join(', ')}`)
  })

  // ================================================================ recorder (kept from 0.1): fake mic
  await step('recorder: PCM frames, registration and level meter', async () => {
    await go('#/new/recorder')
    await page.waitForSelector('text=Start recording')
    expect(await page.evaluate(() => window.isSecureContext), 'secure context')
    await page.fill('.card input.input', 'Smoke recording')
    await page.click('button:has-text("Start recording")')
    await page.waitForSelector('.rec-bar', { timeout: 10000 })
    await page.waitForTimeout(3200)
    const bin = wsFrames.binary
    const ok = bin.filter((b) => { const n = b[0]; return n === 3 && b.subarray(1, 1 + n).toString() === 'mic' && (b.length - 1 - n) % 2 === 0 && b.length - 1 - n >= 640 })
    expect(ok.length >= 20 && ok.length === bin.length, `${ok.length}/${bin.length} frames`)
    const samples = ok.reduce((a, b) => a + (b.length - 4) / 2, 0)
    expect(samples > 16000 * 2.4 && samples < 16000 * 4.5, `${(samples / 16000).toFixed(2)} s of audio`)
    const reg = wsFrames.text.map((t) => JSON.parse(t)).find((m) => m.type === 'track')
    expect(reg && reg.track_id === 'mic' && reg.kind === 'mic' && reg.speaker === 'me' && reg.sample_rate === 16000, JSON.stringify(reg))
    expect(await page.evaluate(() => Math.max(...Object.values(window.__quillRecorder.levels))) > 0, 'level meter')
  })
  await mockOnly('recorder: live partial and final lines appear, reconnect, pause, mark, notes saved', async () => {
    await page.waitForFunction(() => document.querySelectorAll('.tr .seg').length > 0, null, { timeout: 8000 })
    const before = wsFrames.binary.length
    await page.evaluate(() => fetch('/__mock/drop', { method: 'POST' }))
    await page.waitForFunction(() => window.__quillRecorder.conn !== 'open', null, { timeout: 3000 })
    await page.waitForFunction(() => window.__quillRecorder.conn === 'open', null, { timeout: 10000 })
    await page.waitForTimeout(800)
    const regs = wsFrames.text.map((t) => JSON.parse(t)).filter((m) => m.type === 'track').length
    expect(regs >= 2 && wsFrames.binary.length > before + 3, `registrations=${regs}`)
    await page.click('button:has-text("Pause")')
    const paused = wsFrames.binary.length
    await page.waitForTimeout(700)
    expect(wsFrames.binary.length - paused <= 2, 'no audio frames while paused')
    await page.click('button:has-text("Resume")')
    await page.click('button:has-text("Mark moment")')
    await page.fill('.rec-grid textarea', 'notes typed during the recording')
    await page.waitForTimeout(1300)
    const st = await (await fetch(`${base}/__mock/state`)).json()
    const stats = Object.values(st.ws)[0]
    expect(stats.mic.frames > 20 && stats.mic.badFrames === 0 && stats.mic.sampleRate === 16000, JSON.stringify(stats.mic))
    expect(st.meetings.some((m) => /notes typed/.test(m.user_notes_md) && m.highlights >= 1), 'notes and the marked moment were saved')
  })
  await step('recorder: stop opens the meeting page', async () => {
    await page.click('button:has-text("Stop recording")')
    await page.waitForURL(/#\/meeting\//, { timeout: 10000 })
    if (!REAL) await page.waitForSelector('.badge.ready', { timeout: 8000 })
  })
  await step('upload tab accepts a file and creates a meeting', async () => {
    await go('#/new/upload')
    await page.waitForSelector('.dropzone')
    await page.setInputFiles('#file-input', { name: 'a.wav', mimeType: 'audio/wav', buffer: Buffer.alloc(4096) })
    await page.waitForSelector('.filerow')
    if (REAL) return
    await page.click('button:has-text("Upload and transcribe")')
    await page.waitForURL(/#\/meeting\//, { timeout: 8000 })
  })
  await mockOnly('bot tab: the allowed domain is listed and join shows the bot state', async () => {
    await go('#/new/bot')
    await page.waitForSelector('input[type=url]')
    expect((await bodyText()).includes('jitsi.example.com'), 'allowed domains listed')
    await page.fill('input[type=url]', 'https://jitsi.example.com/Room')
    await page.click('button:has-text("Send the bot")')
    await page.waitForSelector('.badge.joined, .badge.lobby, .badge.starting', { timeout: 6000 })
  })

  await step('no external requests besides the allowed Jitsi script', async () => {
    const bad = external.filter((u) => !u.startsWith(`${JITSI_ORIGIN}/external_api.js`))
    expect(bad.length === 0, bad.join(', '))
  })
  await step('no console errors or uncaught exceptions', async () => {
    await page.waitForTimeout(300)
    expect(consoleErrors.length === 0, consoleErrors.join(' | '))
  })
} catch (e) {
  results.push({ name: `unexpected failure: ${e.message.split('\n')[0]}`, ok: false })
  console.error(e)
} finally {
  await browser.close()
  if (mock) await mock.close()
}
const failed = results.filter((r) => !r.ok).length
console.log(`\n${results.length - failed}/${results.length} checks passed${REAL ? ' (real server)' : ' (mock server)'}${failed ? `; screenshots of failures in ${FAIL_DIR}` : ''}`)
process.exit(failed ? 1 : 0)
