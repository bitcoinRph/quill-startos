import assert from 'node:assert/strict'
import test from 'node:test'
import { SilenceWatch } from '../web/js/silence.js'
import { alertsEnabled, setAlertsEnabled, watchRecorderAlerts } from '../web/js/recorderAlerts.js'

function setup() {
  const sent = [], prefs = new Map()
  const recorder = Object.assign(new EventTarget(), {
    phase: 'recording', warning: '', title: 'PrivateTitle', segments: [{ speaker: 'PrivateName', text: 'PrivateWords' }],
  })
  const change = () => recorder.dispatchEvent(new Event('change'))
  const stop = () => recorder.dispatchEvent(new CustomEvent('autostop', {
    detail: { id: 'test/meeting', message: 'PrivateWords' },
  }))
  Object.defineProperty(globalThis, 'localStorage', { configurable: true, value: {
    getItem: key => prefs.get(key), setItem: (key, value) => prefs.set(key, value),
  } })
  globalThis.document = { title: 'Quill' }
  globalThis.window = { location: { hash: '#/people' }, focus() { this.focused = true } }
  window.Notification = class {
    static permission = 'default'
    static requests = 0
    static async requestPermission() { this.requests++; return (this.permission = 'granted') }
    constructor(title, opts) { this.title = title; this.opts = opts; sent.push(this) }
    close() { this.closed = true }
  }
  const setTitle = watchRecorderAlerts(recorder)
  const watch = new SilenceWatch(true)
  const frames = (count, mic, shared) => {
    for (let i = 0; i < count; i++) { watch.frame('mic', mic); watch.frame('system', shared) }
    recorder.warning = watch.warning
    change()
  }
  return { recorder, frames, change, stop, sent, setTitle }
}

test('permission alone is not opt-in; no automatic request or notification', async () => {
  const { frames, sent, stop } = setup()
  frames(450, 0.03, 0)
  assert.match(document.title, /other side/i)
  window.Notification.permission = 'granted'
  frames(6000, 0, 0)
  stop()
  assert.equal(sent.length, 0)
  assert.equal(window.Notification.requests, 0)
  assert.ok(!alertsEnabled())
})

test('one alert per warning, across pauses and routes; a fresh alert after recovery', async () => {
  const { recorder, frames, change, stop, sent, setTitle } = setup()
  await setAlertsEnabled(true)
  assert.equal(window.Notification.requests, 1)
  assert.ok(alertsEnabled())
  setTitle('New meeting')
  frames(450, 0.03, 0)
  change()
  setTitle('People')
  assert.match(document.title, /other side/i)
  recorder.paused = true
  change()
  assert.equal(document.title, 'People · Quill')
  recorder.paused = false
  change()
  assert.match(document.title, /other side/i)
  assert.equal(sent.length, 1)
  frames(1, 0, 0.03)
  assert.equal(document.title, 'People · Quill')
  assert.ok(sent[0].closed)
  frames(1200, 0.03, 0)
  assert.equal(sent.length, 2)
  sent[1].onclick()
  assert.ok(window.focused)
  window.focused = false
  frames(9000, 0, 0)
  assert.match(document.title, /No sound for 15 minutes/i)
  change()
  assert.equal(sent.length, 3)
  recorder.phase = 'idle'
  change()
  stop()
  assert.equal(sent.length, 4)
  assert.match(document.title, /stopped/i)
  assert.match(JSON.stringify(sent[3]), /stopped/i)
  assert.doesNotMatch(JSON.stringify(sent), /Private|test\/meeting/)
  assert.ok(sent.every(n => n.opts.silent), 'the alert itself must not restart the silence clock')
  sent[3].onclick()
  assert.ok(window.focused)
  assert.equal(window.location.hash, '#/meeting/test%2Fmeeting')
  await setAlertsEnabled(false)
  stop()
  assert.equal(sent.length, 4)
})

test('denied or unavailable means no requests; a failed constructor cannot interrupt warnings', async () => {
  const { frames, change, stop, sent } = setup()
  window.Notification.permission = 'denied'
  await setAlertsEnabled(true)
  assert.equal(window.Notification.requests, 0)
  assert.ok(!alertsEnabled())
  window.Notification.permission = 'granted'
  await setAlertsEnabled(true)
  let attempts = 0
  window.Notification = class extends window.Notification {
    constructor() { attempts++; throw new Error('alerts unavailable') }
  }
  frames(450, 0.03, 0)
  change()
  assert.match(document.title, /other side/i)
  stop()
  assert.equal(attempts, 2)
  delete window.Notification
  await setAlertsEnabled(true)
  assert.ok(!alertsEnabled())
  assert.equal(sent.length, 0)
})
