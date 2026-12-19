#!/usr/bin/env node
// Dev helper: screenshots of every view, light and dark, desktop (1440x900) and phone (390x844), device scale factor 2.
//   node shots.mjs [outDir]        (default /tmp/claude-0/s/004213335756/scratchpad/shots-0.2)
// Runs against the in-process mock server. The Jitsi call is a stand-in block, no real server is contacted.
import { createRequire } from 'node:module'
import fs from 'node:fs'
import { startMock } from './mock_server.mjs'
const { chromium } = createRequire(import.meta.url)('playwright')

const out = process.argv[2] || '/tmp/claude-0/s/004213335756/scratchpad/shots-0.2'
fs.mkdirSync(out, { recursive: true })
for (const f of fs.readdirSync(out)) if (f.endsWith('.png')) fs.unlinkSync(`${out}/${f}`)
const mock = await startMock({ port: 0 })
const base = mock.url
const browser = await chromium.launch({ args: ['--use-fake-ui-for-media-stream', '--use-fake-device-for-media-stream'] })
const sizes = { desktop: { width: 1440, height: 900 }, phone: { width: 390, height: 844 } }
const READY = 'MOCKREADY0000000000000001'
const FAKE_JITSI = `window.JitsiMeetExternalAPI = class { constructor(d, o) { const f = document.createElement('div'); f.style.cssText = 'height:100%;min-height:280px;display:grid;place-items:center;background:#1c2321;color:#cfe3dc;font:600 15px system-ui'; f.textContent = 'Jitsi call stand-in: ' + d + '/' + o.roomName; o.parentNode.append(f) } addListener() {} dispose() {} }`

let n = 0
let overflowCount = 0
for (const [sname, viewport] of Object.entries(sizes)) {
  for (const scheme of ['light', 'dark']) {
    await fetch(`${base}/__mock/reset`, { method: 'POST' })
    const ctx = await browser.newContext({ viewport, colorScheme: scheme, permissions: ['microphone'], deviceScaleFactor: 2, hasTouch: sname === 'phone', isMobile: sname === 'phone' })
    await ctx.route('https://jitsi.example.com/**', (r) => r.fulfill({ status: 200, contentType: 'text/javascript', body: FAKE_JITSI }))
    const page = await ctx.newPage()
    const idx = { v: 0 }
    const shot = async (name, { full = false, wait = 350 } = {}) => {
      await page.waitForTimeout(wait)
      const o = await page.evaluate(() => document.documentElement.scrollWidth - document.documentElement.clientWidth)
      if (o > 0) { overflowCount++; console.log(`HORIZONTAL OVERFLOW ${o}px on ${name} (${sname}/${scheme})`) }
      idx.v++
      await page.screenshot({ path: `${out}/${String(idx.v).padStart(2, '0')}-${name}-${sname}-${scheme}.png`, fullPage: full })
      n++
    }
    const go = async (hash, sel) => {
      await page.goto(`${base}/${hash}`)
      if (sel) await page.waitForSelector(sel, { timeout: 10000, state: 'attached' })
      await page.evaluate(() => document.activeElement && document.activeElement.blur())
    }
    const phone = sname === 'phone'
    const tab = (name) => page.locator('[role=tab]:visible', { hasText: name }).first()

    await page.goto(`${base}/`)
    await page.waitForSelector('input[type=password]')
    await shot('signin')
    await page.fill('input[type=password]', 'quill'); await page.click('button[type=submit]')
    await page.waitForSelector('.topbar')

    await go('#/', '.live-banner'); await page.waitForSelector('.ev'); await page.waitForSelector('.mrow'); await shot('home', { full: true })
    await go('#/meetings', '.mrow'); await shot('meetings')
    await page.fill('#q', 'roadmap'); await page.waitForSelector('.hit'); await shot('meetings-search'); await page.fill('#q', '')

    await go(`#/meeting/${READY}`, '.seg'); await page.waitForTimeout(500)
    await shot('meeting-notes')
    await tab('Transcript').click(); await page.locator('.md button.cite').first().scrollIntoViewIfNeeded().catch(() => {})
    await page.locator('.seg .ts').nth(4).click(); await page.waitForTimeout(900)
    await shot('meeting-transcript-playing')
    await tab('Ask Quill').click(); await page.locator('.recipe', { hasText: 'Decisions' }).click(); await page.waitForSelector('.sources .chip', { timeout: 8000 }); await shot('meeting-ask')
    await tab('Speakers').click(); await page.waitForSelector('.spk-row'); await shot('meeting-speakers')
    await tab('Actions').click(); await page.waitForSelector('.acts li'); await shot('meeting-actions')
    await page.click('button:has-text("Share")'); await page.waitForSelector('dialog[open]'); await page.check('#share-tr'); await page.click('dialog button:has-text("Create link")'); await page.waitForSelector('dialog .secret code'); await shot('meeting-share-dialog')
    await page.keyboard.press('Escape')
    await page.click('button:has-text("Follow-up")'); await page.waitForSelector('dialog textarea'); await shot('meeting-followup-dialog'); await page.keyboard.press('Escape')

    await go('#/meeting/MOCKLIVE00000000000000003', '.badge.live')
    if (phone) await tab('Transcript').click()
    await page.waitForSelector('.seg.partial', { timeout: 9000 }); await shot('meeting-live-partial')
    await go('#/meeting/MOCKPROC00000000000000004', '.badge'); await shot('meeting-processing')
    await go('#/meeting/MOCKFAIL00000000000000005', '.badge.failed'); await shot('meeting-failed')
    await go('#/meeting/MOCKBIG0000000000000000006', '.seg'); await page.waitForFunction(() => /5,?000/.test(document.querySelector('.tr-count')?.textContent || '')); await tab('Transcript').click().catch(() => {}); await shot('meeting-long-transcript')

    await go('#/room/jitsi.example.com/calm-amber-otter-214', '.fake-jitsi, .empty'); await shot('room-no-notetaker')
    await page.click('button:has-text("Send the notetaker")'); await page.waitForFunction(() => /Notetaker is listening/.test(document.body.innerText), null, { timeout: 9000 })
    await page.waitForTimeout(3500); await shot('room-live')
    if (phone) { await page.click('button:has-text("Ask Quill")').catch(() => {}); await page.waitForTimeout(400); await shot('room-ask-drawer'); await page.keyboard.press('Escape') }

    await go('#/ask', 'textarea.chat-input'); await shot('ask-empty')
    await page.fill('textarea.chat-input', 'Where do we stand on the recorder?'); await page.press('textarea.chat-input', 'Enter'); await page.waitForSelector('.sources .chip', { timeout: 8000 }); await shot('ask-answer')
    await go('#/actions', '.acts li'); await shot('actions', { full: true })
    await go('#/people', '.prow'); await shot('people')
    await page.locator('.prow').first().click(); await page.waitForSelector('.person-head'); await shot('person', { full: true })

    for (const t of ['general', 'calendar', 'destinations', 'voices', 'vocabulary', 'recipes', 'templates', 'ai', 'agents', 'keys', 'webhooks', 'status']) {
      await go(`#/settings/${t}`, '[role=tabpanel] .card, [role=tabpanel] .empty')
      if (t === 'keys') { await page.fill('#key-name', 'Codex'); await page.click('button:has-text("Create key")'); await page.waitForSelector('.secret') }
      await shot(`settings-${t}`, { full: true })
    }
    await go('#/new/bot', 'input[type=url]'); await shot('new-bot')
    await go('#/new/recorder', 'text=Start recording'); await shot('new-recorder')
    await page.click('button:has-text("Start recording")'); await page.waitForSelector('.rec-bar'); await page.fill('.rec-grid textarea', 'Ask about the budget\n- follow up with Priya'); await page.waitForTimeout(5200); await shot('recording-live')
    await page.click('button:has-text("Stop recording")'); await page.waitForURL(/#\/meeting\//)
    await go('#/new/upload', '.dropzone'); await page.setInputFiles('#file-input', [{ name: 'mic-track.m4a', mimeType: 'audio/mp4', buffer: Buffer.alloc(2_400_000) }]); await shot('new-upload')

    await go('#/', '.live-banner'); await page.keyboard.press('Control+k'); await page.waitForSelector('.pal-input'); await page.fill('.pal-input', 'roadmap'); await page.waitForSelector('.pal-group:has-text("In transcripts")'); await shot('palette')
    await page.keyboard.press('Escape'); await page.keyboard.press('?'); await page.waitForSelector('dialog[open]').catch(() => {}); await shot('shortcuts-help'); await page.keyboard.press('Escape')

    await fetch(`${base}/__mock/config`, { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify({ noLlm: true }) })
    await go(`#/meeting/${READY}`, '.seg'); await page.locator('button:has-text("Regenerate")').click(); await page.waitForFunction(() => /Configure Notes LLM/.test(document.body.innerText)); await shot('state-no-llm')
    await fetch(`${base}/__mock/config`, { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify({ noLlm: false, missing: ['/calendar', '/people', '/actions'] }) })
    await go('#/people', 'text=not available'); await shot('state-feature-missing')
    await fetch(`${base}/__mock/config`, { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify({ missing: [] }) })

    // the public page, in a context with no session
    const share = await fetch(`${base}/api/v1/meetings/${READY}/shares`, { method: 'POST', headers: { 'Content-Type': 'application/json', Authorization: 'Bearer mock' }, body: JSON.stringify({ include_transcript: true }) }).then((r) => r.json())
    const anon = await browser.newContext({ viewport, colorScheme: scheme, deviceScaleFactor: 2, hasTouch: phone, isMobile: phone })
    const ap = await anon.newPage()
    await ap.goto(`${base}/#/s/${share.token}`); await ap.waitForSelector('.share .md'); await ap.waitForTimeout(300)
    await ap.screenshot({ path: `${out}/${String(++idx.v).padStart(2, '0')}-public-share-${sname}-${scheme}.png`, fullPage: true }); n++
    await ap.goto(`${base}/#/s/${'x'.repeat(32)}`); await ap.waitForSelector('text=This link is not available'); await ap.waitForTimeout(200)
    await ap.screenshot({ path: `${out}/${String(++idx.v).padStart(2, '0')}-public-share-gone-${sname}-${scheme}.png` }); n++
    await anon.close()
    await ctx.close()
  }
}
await browser.close(); await mock.close()
console.log(`${n} screenshots in ${out}${overflowCount ? `; ${overflowCount} horizontal overflows` : '; no horizontal overflow'}`)
