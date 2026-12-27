// Run with node --test tests/auto-notes.cjs in the package build environment.
const { test } = require('node:test')
const assert = require('node:assert/strict')
const fs = require('node:fs')
const ts = require('typescript')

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
const { configureNotesLlm } = require('../startos/actions/configureNotesLlm.ts')

test('new and missing preferences default on but a saved opt-out wins', () => {
  assert.equal(storeJson.validate({}).notes.autoNotes, true)
  for (const source of ['none', 'custom', 'ollama']) {
    assert.equal(storeJson.validate({ notes: { source } }).notes.autoNotes, true)
    const notes = storeJson.validate({ notes: { source, autoNotes: false } }).notes
    assert.equal(notes.autoNotes, false)
  }
})

test('removing a model preserves both preferences', async (t) => {
  const merge = t.mock.method(storeJson, 'merge', async () => {})
  for (const autoNotes of [true, false]) {
    await configureNotesLlm.runFn({
      effects: {},
      input: { source: { selection: 'none', value: {} }, autoNotes },
    })
    assert.deepEqual(merge.mock.calls.at(-1).arguments[1].notes, { source: 'none', autoNotes })
  }
})
