// Run from deploy/startos with node --test tests/internal-token.cjs (reads the source: no npm ci needed).
const { test } = require('node:test')
const assert = require('node:assert/strict')
const fs = require('node:fs')
const path = require('node:path')

// The bot's internal token opens the live socket of any running meeting (listen, inject audio,
// replace the owner's notes, stop the recording). The package used to pass the value seeded at
// install on every start, so a token that reached a log line stayed valid for the life of the
// install. Without the variable the server makes a new token at every start.
test('main.ts does not pin QUILL_INTERNAL_TOKEN to the value seeded at install', () => {
  const main = fs.readFileSync(path.join(__dirname, '../startos/main.ts'), 'utf8')
  const code = main.replace(/\/\/.*$/gm, '')
  assert.doesNotMatch(code, /QUILL_INTERNAL_TOKEN/)
  assert.doesNotMatch(code, /store\.internalToken/)
})
