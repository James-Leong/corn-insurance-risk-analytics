import assert from 'node:assert/strict'
import test from 'node:test'
import { chromium } from 'playwright'
import { api, mode, origin } from './v3-environment.mjs'

// Only creates simulated sessions. Reuses available records, including on an empty workspace.
const isolated = { skip: mode !== 'isolated' }
async function get(path, token, expected = [200], method = 'GET') {
  const res = await fetch(api + path, { method, headers: { Authorization: 'Bearer ' + token },
    redirect: 'error', signal: AbortSignal.timeout(15000) })
  assert.ok(expected.includes(res.status), `${method} ${path.split('/')[1]} HTTP ${res.status}`)
  if (res.status === 200) return res.json()
  await res.body?.cancel()
}

async function login(t, persona) {
  const res = await fetch(api + '/session', { method: 'POST', body: JSON.stringify({ persona }),
    headers: { 'Content-Type': 'application/json' }, redirect: 'error', signal: AbortSignal.timeout(15000) })
  assert.equal(res.status, 200)
  const session = await res.json()
  assert.ok(session.token && session.execution_mode === 'simulation')
  t.after(() => get('/session', session.token, [204, 401], 'DELETE'))
  return session
}

test('跨项目读取、岗位范围与退出后服务端撤销', isolated, async t => {
  const staff = await login(t, 'staff')
  const other = await login(t, 'other')
  const research = await login(t, 'research')
  const sales = await login(t, 'sales')
  const project = id => '?project_id=' + encodeURIComponent(id)
  const home = project(staff.user.project_ids[0])
  const away = project(other.user.project_ids[0])
  assert.notEqual(home, away)
  const workspace = await get('/workspace' + home, staff.token)
  const reports = await get('/research/reports' + home, staff.token)
  for (const path of ['/workspace', '/research/reports', '/research/catalog', '/data/catalog',
    '/decision/dashboard', '/decision/futures', '/decision/capabilities', '/decision/policy-events', '/replay']) {
    await get(path + home, other.token, [403])
  }
  await get('/workspace' + home, research.token, [403])
  await get('/research/catalog' + home, sales.token, [403])
  await get('/research/reports' + home, sales.token)
  const handoff = workspace.handoffs[0]
  const report = reports.items[0]
  const paths = []
  if (handoff) paths.push('/handoffs/' + encodeURIComponent(handoff.handoff_id))
  if (report) {
    paths.push('/research/reports/' + encodeURIComponent(report.id))
    if (report.run_id) paths.push('/research/runs/' + encodeURIComponent(report.run_id))
  }
  t.diagnostic(`可复用的记录级只读接口数 ${paths.length}`)
  for (const path of paths) {
    await get(path + home, staff.token)
    await get(path + home, other.token, [403])
    await get(path + away, other.token, [403, 404])
  }
  await get('/session', staff.token, [204], 'DELETE')
  for (const path of ['/session', '/workspace', ...paths]) await get(path, staff.token, [401])
})

const refreshPaths = ['/workspace', '/research/reports', '/decision/dashboard', '/decision/futures']
function isRefreshResponse(response, paths = refreshPaths) {
  const url = new URL(response.url())
  return url.origin === origin && response.request().method() === 'GET' &&
    paths.some(path => url.pathname === '/api/v3' + path)
}

test('浏览器工作台断网重试、退出后前进后退和授权失效', isolated, async t => {
  const browser = await chromium.launch({ executablePath: process.env.BROWSER_EXECUTABLE })
  try {
    const page = await browser.newPage({ serviceWorkers: 'block' })
    page.setDefaultTimeout(10000)
    const button = name => page.getByRole('button', { name, exact: true })
    const gate = button('进入员工工作台')
    let disconnected = true
    await page.route('**/*', route => {
      const url = new URL(route.request().url())
      if (url.origin !== origin) return route.abort()
      if (url.pathname === '/initial') return route.fulfill({ contentType: 'text/html', body: '<main>入口</main>' })
      if (url.pathname === '/api/v3/workspace' && disconnected) return route.abort('internetdisconnected')
      return route.continue()
    })
    await page.goto(origin + '/initial')
    await page.goto(origin)
    await gate.click()
    await page.getByRole('alert').getByRole('button', { name: '重试' }).waitFor()
    assert.equal(await page.locator('.v-paper:visible').count(), 0)
    disconnected = false
    await button('重试').click()
    await page.getByRole('button', { name: '新建方案', disabled: false }).waitFor()
    await button('退出登录').click()
    await gate.waitFor()
    await page.goBack()
    await page.waitForURL(origin + '/initial')
    await page.goForward()
    await gate.waitFor()
    assert.equal(await page.locator('nav:visible').count(), 0)
    const [loggedIn, responses] = await Promise.all([
      page.waitForResponse(r => r.request().method() === 'POST' && new URL(r.url()).pathname === '/api/v3/session'),
      Promise.all(refreshPaths.map(path => page.waitForResponse(r => isRefreshResponse(r, [path])))),
      gate.click(),
    ])
    const session = await loggedIn.json()
    assert.ok(session.token && session.execution_mode === 'simulation')
    t.after(() => get('/session', session.token, [204, 401], 'DELETE'))
    for (const response of responses) {
      assert.equal(response.status(), 200)
      assert.equal(await response.finished(), null)
    }
    await button('新建方案').first().waitFor()
    await get('/session', session.token, [204], 'DELETE')
    // The first 401 ends the browser session and can cancel the sibling request.
    // Verify all four endpoints independently with the same revoked session.
    await Promise.all(refreshPaths.map(path => get(path, session.token, [401])))
    const [unauthorized] = await Promise.all([
      page.waitForResponse(r => isRefreshResponse(r)),
      button('刷新工作台').click(),
    ])
    assert.equal(unauthorized.status(), 401)
    t.diagnostic('First revoked response: ' + new URL(unauthorized.url()).pathname)
    await gate.waitFor()
    await page.getByRole('alert').filter({ hasText: '员工授权已失效' }).waitFor()
    assert.equal(await page.locator('nav:visible,.v-paper:visible').count(), 0)
    await page.reload()
    await gate.waitFor()
    assert.equal(await page.locator('nav:visible,.v-paper:visible').count(), 0)
  } finally {
    await browser.close()
  }
})

test('断网退出不恢复，旧会话响应不能覆盖新会话，讲解到期锁屏', { ...isolated, timeout: 60000 }, async t => {
  const browser = await chromium.launch({ executablePath: process.env.BROWSER_EXECUTABLE })
  const page = await browser.newPage({ serviceWorkers: 'block' })
  page.setDefaultTimeout(10000)
  const button = name => page.getByRole('button', { name, exact: true })
  const gate = button('进入员工工作台')
  const enter = async () => {
    const [loginResponse] = await Promise.all([
      page.waitForResponse(r => r.request().method() === 'POST' && new URL(r.url()).pathname === '/api/v3/session'),
      gate.click(),
    ])
    const session = await loginResponse.json()
    assert.ok(session.token && session.execution_mode === 'simulation')
    t.after(() => get('/session', session.token, [204, 401], 'DELETE'))
    await page.getByRole('button', { name: '新建方案', disabled: false }).waitFor()
    return session.expires_at
  }
  const release = Promise.withResolvers()
  const sent = Promise.withResolvers()
  let delay = false
  try {
    await page.clock.install()
    await page.route('**/*', async route => {
      const req = route.request()
      const url = new URL(req.url())
      if (url.origin !== origin) return route.abort()
      if (delay && url.pathname === '/api/v3/workspace') {
        delay = false
        await release.promise
        try {
          await route.fulfill({ status: 401, json: { detail: '原会话已失效' } })
        } finally {
          sent.resolve()
        }
        return
      }
      await route.continue()
    })
    await page.goto(origin)
    await enter()
    await page.context().setOffline(true)
    await button('退出登录').click()
    await gate.waitFor()
    await page.getByRole('alert').filter({ hasText: '无法确认远程注销' }).waitFor()
    assert.equal(await page.locator('nav:visible,.v-paper:visible').count(), 0)
    await page.context().setOffline(false)
    await page.reload()
    await gate.waitFor()
    await enter()
    delay = true
    await Promise.all([
      page.waitForRequest(req => new URL(req.url()).pathname === '/api/v3/workspace'),
      button('刷新工作台').click(),
    ])
    await button('退出登录').click()
    await gate.waitFor()
    const expires = await enter()
    release.resolve()
    await sent.promise
    await page.getByTestId('module-nav').getByRole('button', { name: '方案与跟进' }).click()
    await page.waitForURL('**/#follow')
    const chooser = page.getByLabel('建议书版本', { exact: true })
    if (await chooser.count()) {
      await chooser.selectOption({ index: 1 })
      const version = await chooser.inputValue()
      await button('全屏讲解').click()
      await page.locator('.v-present .v-paper').waitFor()
      await page.reload()
      await page.locator('.v-present .v-paper').waitFor()
      assert.ok((await page.locator('.v-paper').innerText()).includes(version))
      assert.equal(await page.locator('nav:visible').count(), 0)
      const remaining = Date.parse(expires) - await page.evaluate(() => Date.now())
      await page.clock.fastForward(remaining + 1000)
      await page.getByText(/本次建议书不可用/).waitFor()
      assert.equal(await page.locator('nav:visible,.v-paper:visible').count(), 0)
      await button('退出讲解').click()
      await gate.waitFor()
    } else {
      t.diagnostic('空工作台，无已保存版本可复核演示恢复')
      await button('退出登录').click()
    }
    await page.reload()
    await gate.waitFor()
  } finally {
    release.resolve()
    await browser.close()
  }
})

test('监控首页复用门户授权，研究与展业岗位只加载获准入口', isolated, async t => {
  const browser = await chromium.launch({ executablePath: process.env.BROWSER_EXECUTABLE })
  t.after(() => browser.close())
  for (const persona of ['research', 'sales']) {
    const page = await browser.newPage({ serviceWorkers: 'block' })
    page.setDefaultTimeout(10000)
    const button = name => page.getByRole('button', { name, exact: true })
    const requests = []
    await page.route('**/*', route => {
      const request = route.request()
      const url = new URL(request.url())
      if (url.origin !== origin) return route.abort()
      if (url.pathname === '/api/v3/session' && request.method() === 'POST') {
        // Select a simulated identity at the portal. All grants and responses come from the server.
        return route.continue({ postData: JSON.stringify({ persona }) })
      }
      if (url.pathname.startsWith('/api/')) requests.push(url.pathname)
      return route.continue()
    })
    await page.goto(origin)
    const [loginResponse] = await Promise.all([
      page.waitForResponse(r => new URL(r.url()).pathname === '/api/v3/session'),
      button('进入员工工作台').click(),
    ])
    const { user, execution_mode } = await loginResponse.json()
    assert.equal(execution_mode, 'simulation')
    assert.ok(user.actions.includes(persona))
    await page.locator('.monitor[aria-busy=false] .focus-price strong').waitFor()
    const research = persona === 'research'
    assert.equal(await button('产品定价').isVisible(), research)
    assert.equal(await button('新建方案').isVisible(), !research)
    assert.equal(await button('方案与跟进').isVisible(), !research)
    await button('数据与测算').click()
    await page.waitForURL('**/#decision')
    assert.equal(await button('产品定价').isVisible(), research)
    assert.equal(await button('模型测算').isVisible(), research)
    if (research) assert.ok(!requests.includes('/api/v3/workspace'))
    else assert.ok(!requests.some(path => path.startsWith('/api/v3/pricing/')))
    await button('退出登录').click()
    await button('进入员工工作台').waitFor()
    await page.close()
  }
})
