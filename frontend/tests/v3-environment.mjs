import assert from 'node:assert/strict'

// Set APP_URL to the local UI origin. API_URL defaults to the UI's proxy.
// V3_ACCEPTANCE=isolated explicitly enables writes to the isolated simulation.
export const mode = process.env.V3_ACCEPTANCE ?? 'offline'
assert.ok(['offline', 'readonly', 'isolated'].includes(mode), 'V3_ACCEPTANCE must be offline, readonly or isolated')

function loopback(value, name) {
  if (mode === 'offline') return ''
  assert.ok(value && URL.canParse(value), `Set ${name} to the local HTTP origin`)
  const url = new URL(value)
  assert.ok(['127.0.0.1', '[::1]', 'localhost'].includes(url.hostname), `${name} must use a loopback host`)
  assert.ok(['http:', 'https:'].includes(url.protocol), `${name} must use HTTP or HTTPS`)
  assert.ok(!url.username && !url.password && !url.search && !url.hash && url.pathname === '/',
    `${name} must not contain credentials, a path, query or fragment`)
  return url.origin
}

export const origin = loopback(process.env.APP_URL, 'APP_URL')
export const api = loopback(process.env.API_URL || origin, 'API_URL') + '/api/v3'
