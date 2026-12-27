import assert from 'node:assert/strict'
import test from 'node:test'

globalThis.document = { baseURI: 'http://quill.test/', addEventListener() {} }
globalThis.window = { addEventListener() {} }
const { recorder } = await import('../web/js/recorder.js')

test('offer whole-computer capture only on likely desktop browsers, with a Mac fallback', async () => {
  const { captureChoices } = await import('../web/js/capture.js')
  const choices = (userAgent, platform, display = true) => captureChoices({
    userAgent, userAgentData: { platform }, mediaDevices: { getDisplayMedia: display },
  })
  const chrome = 'Chrome/149.0 Safari/537.36'
  for (const choice of [choices(chrome, 'Windows'), choices(chrome, 'Chrome OS'),
    choices(`(Windows NT 10.0) ${chrome} Edg/149`), choices(`(X11; CrOS x86_64) ${chrome}`)]) {
    assert.equal(choice.defaultMode, 'system')
    assert.ok(choice.system && choice.tab)
  }
  for (const mac of [choices(chrome, 'macOS'), choices(`(Macintosh; Intel Mac OS X) ${chrome}`)]) {
    assert.ok(mac.system && mac.tab)
    assert.equal(mac.defaultMode, 'mic')
    assert.match(mac.system, /recent.*macOS.*Chrome/i)
    assert.match(mac.system, /tab audio/i)
  }
  const linux = choices(`(X11; Linux x86_64) ${chrome}`)
  assert.ok(linux.tab && !linux.system)
  for (const choice of [choices('Firefox/145', 'Windows'), choices('Version/19 Safari/605', 'macOS'),
    choices(chrome, 'Windows', false), choices(`(Linux; Android) ${chrome} Mobile`)]) {
    assert.ok(!choice.system && !choice.tab)
    assert.equal(choice.defaultMode, 'mic')
  }
})

for (const [surface, hint] of [['browser', /share tab audio/i], ['window', /window.*entire screen/i],
  ['monitor', /share system audio/i], [undefined, /screen.*tab/i]]) {
  test(`no sound from ${surface}: stop video, explain the pick and never open the mic`, async () => {
    let options, mic = false, stopped = false
    const video = {
      getSettings() { assert.ok(!stopped); return { displaySurface: surface } },
      stop() { stopped = true },
    }
    Object.defineProperty(globalThis, 'navigator', { configurable: true, value: { mediaDevices: {
      async getDisplayMedia(request) {
        options = request
        return { getVideoTracks: () => [video], getAudioTracks: () => [], getTracks: () => [video] }
      },
      async getUserMedia() { mic = true; throw new Error('unexpected mic') },
    } } })
    await assert.rejects(recorder.start({ mode: 'system', title: 'No audio' }), hint)
    assert.ok(stopped && !mic && !recorder.active && !recorder.meetingId)
    assert.equal(options.video.displaySurface, 'monitor')
    assert.equal(options.systemAudio, 'include')
    assert.equal(options.selfBrowserSurface, 'exclude')
    assert.equal(options.audio.restrictOwnAudio, true)
    for (const key of ['echoCancellation', 'noiseSuppression', 'autoGainControl', 'suppressLocalAudioPlayback']) {
      assert.equal(options.audio[key], false, key)
    }
  })
}

test('tab mode asks for a tab, not computer sound', async () => {
  const { displayOptions } = await import('../web/js/capture.js')
  const opts = displayOptions('tab')
  assert.equal(opts.video.displaySurface, 'browser')
  assert.equal(opts.systemAudio, 'exclude')
  assert.equal(opts.selfBrowserSurface, 'exclude')
  assert.equal(opts.audio.restrictOwnAudio, true)
  assert.equal(opts.audio.suppressLocalAudioPlayback, false)
})

test('a share lost during mic permission aborts before creating a meeting and releases the mic', async (t) => {
  const audio = { readyState: 'live', stop() { this.readyState = 'ended' } }
  const display = {
    get active() { return audio.readyState === 'live' },
    getVideoTracks: () => [], getAudioTracks: () => [audio], getTracks: () => [audio],
  }
  const mic = { stop: t.mock.fn() }
  Object.defineProperty(globalThis, 'navigator', { configurable: true, value: { mediaDevices: {
    async getDisplayMedia() { return display },
    async getUserMedia() {
      assert.ok(display.active)
      audio.stop()
      return { getTracks: () => [mic] }
    },
  } } })
  const { api } = await import('../web/js/api.js')
  // Let a missing guard reach the request spy even in Node without WebRTC.
  globalThis.MediaStream = class {}
  t.after(() => { delete globalThis.MediaStream })
  const post = t.mock.method(api, 'post', () => assert.fail('unexpected meeting'))
  await assert.rejects(recorder.start({ mode: 'system', title: 'Lost share' }), /sharing stopped/i)
  assert.equal(mic.stop.mock.callCount(), 1)
  assert.equal(post.mock.callCount(), 0)
  assert.ok(!recorder.active && !recorder.meetingId)
})
