import assert from 'node:assert/strict'
import { randomUUID } from 'node:crypto'
import test from 'node:test'
import { build } from 'vite'

const [bundle] = await build({
  configFile: false,
  logLevel: 'silent',
  build: { write: false, lib: { entry: 'src/platform/v3.ts', formats: ['es'] } },
})
const { signIn, portalSignIn, restoreSession, bindSession, SessionError } = await import(
  'data:text/javascript;base64,' + Buffer.from(bundle.output[0].code).toString('base64')
)

globalThis.location = { origin: 'https://localhost' }
test.afterEach(() => bindSession(''))

test('账号去除首尾空格，密码原样提交，不允许空凭证', async t => {
  const token = randomUUID()
  const request = t.mock.method(globalThis, 'fetch', async (url, options) => {
    assert.equal(url.pathname + url.search, '/api/v3/session')
    assert.equal(options.method, 'POST')
    assert.equal(options.redirect, 'error')
    assert.equal(options.cache, 'no-store')
    assert.deepEqual(JSON.parse(options.body), { username: 'employee', password: ' secret ' })
    return Response.json({ token })
  })
  assert.throws(() => signIn('  ', 'secret'), SessionError)
  assert.throws(() => signIn('employee', ''), SessionError)
  assert.equal((await signIn(' employee ', ' secret ')).token, token)
  assert.equal(request.mock.callCount(), 1)
})

test('拒绝缺失令牌的响应，失败时不回显响应正文或自动切换身份', async t => {
  const statuses = [200, 401, 403, 422, 429, 500, 0]
  let status
  const request = t.mock.method(globalThis, 'fetch', async () => {
    if (!status) throw new Error('secret')
    return Response.json({ detail: { message: 'secret' } }, { status })
  })
  for (status of statuses) {
    await assert.rejects(signIn('employee', 'secret'), error =>
      error instanceof SessionError && !/secret|提交|记录/.test(error.message))
  }
  assert.equal(request.mock.callCount(), statuses.length)
})

test('独立门户端点签发会话，恢复仅使用原令牌 GET 检查', async t => {
  const calls = []
  const token = randomUUID()
  const saved = randomUUID()
  t.mock.method(globalThis, 'fetch', async (url, options) => {
    calls.push([url.pathname + url.search, options.method || 'GET', options.headers.get('Authorization')])
    return Response.json({ token })
  })
  assert.equal((await portalSignIn()).token, token)
  assert.equal((await restoreSession(saved)).token, saved)
  assert.deepEqual(calls, [
    ['/api/v3/session/portal', 'POST', null],
    ['/api/v3/session', 'GET', 'Bearer ' + saved],
  ])
})
