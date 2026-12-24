// Run from deploy/startos with node --test tests/jitsi.cjs after npm ci.
const { test } = require('node:test')
const assert = require('node:assert/strict')
const fs = require('node:fs')
const ts = require('typescript')

// Load the package code with its pinned compiler and SDK, without a StartOS host.
require.extensions['.ts'] = (mod, file) => {
  const { outputText } = ts.transpileModule(fs.readFileSync(file, 'utf8'), {
    compilerOptions: {
      target: ts.ScriptTarget.ES2022,
      module: ts.ModuleKind.CommonJS,
      esModuleInterop: true,
    },
  })
  mod._compile(outputText, file)
}
const { storeJson } = require('../startos/fileModels/store.json.ts')
const { configureJitsi } = require('../startos/actions/configureJitsi.ts')
const saved = ['203.0.113.10=10.0.3.1']

test('an old store keeps its ICE list and gets the default host wait', () => {
  const { jitsi } = storeJson.validate({ jitsi: { iceAddressMap: saved } })
  assert.deepEqual(jitsi.iceAddressMap, saved)
  assert.equal(jitsi.hostWaitMinutes, 30)
  assert.deepEqual(storeJson.validate({}).jitsi.iceAddressMap, [])
})

test('Configure Jitsi rejects bad pairs before saving and keeps valid settings', async (t) => {
  const merge = t.mock.method(storeJson, 'merge', async () => {})
  const configure = (iceAddressMap) => configureJitsi.runFn({
    effects: {},
    input: { ...storeJson.validate({}).jitsi, hostWaitMinutes: 25, iceAddressMap },
  })
  for (const invalid of [
    [...saved, ...saved],
    ['203.0.113.10=203.0.113.10'],
    ['999.0.0.1=10.0.3.1'],
    ['203.0.113.10=010.0.3.1'],
  ]) {
    await assert.rejects(configure(invalid), /IPv4/)
  }
  assert.equal(merge.mock.callCount(), 0)
  await configure(saved)
  assert.equal(merge.mock.callCount(), 1)
  const { jitsi } = storeJson.validate(merge.mock.calls[0].arguments[1])
  assert.equal(jitsi.hostWaitMinutes, 25)
  assert.deepEqual(jitsi.iceAddressMap, saved)
})
