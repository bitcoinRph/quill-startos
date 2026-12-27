import test from 'node:test'
import assert from 'node:assert/strict'
import { SilenceWatch } from '../web/js/silence.js'

test('a long quiet spell is a warning, not consent to stop', () => {
  const watch = new SilenceWatch(false)
  for (let i = 0; i < 30000; i++) watch.frame('mic', 0)
  assert.ok(!watch.stopped)
  assert.match(watch.warning, /No sound/)
  watch.frame('mic', 0.1)
  assert.equal(watch.warning, '')
})
