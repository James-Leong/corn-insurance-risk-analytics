// The runner is an external, QA-only adapter. Its commands never reach the business API.
import assert from 'node:assert/strict'
import { execFile } from 'node:child_process'
import { isAbsolute } from 'node:path'
import { pathToFileURL } from 'node:url'
import { promisify } from 'node:util'
import { origin } from './v8-support.mjs'

const runner = process.env.V8_FIXTURES
export async function fixture(action, ...args) {
  assert.ok(runner && isAbsolute(runner), 'Set V8_FIXTURES to the private QA fixture runner')
  assert.equal(origin, process.env.V8_FIXTURE_ORIGIN, 'The fixture runner and UI must use the same isolated instance')
  try {
    const { stdout } = await promisify(execFile)(runner, [action, ...args], { timeout: 30000 })
    return stdout.trim() ? JSON.parse(stdout.trim()) : null
  } catch {
    throw new Error('QA fixture action failed: ' + action)
  }
}

export async function isolatedScenario(t) {
  const reset = () => fixture('reset-scenario')
  await reset()
  t.after(reset)
}

// Fail before any scenario creates a session or quote on an unverified fixture target.
if (process.argv[1] && import.meta.url === pathToFileURL(process.argv[1]).href) {
  await fixture('reset-scenario')
}
