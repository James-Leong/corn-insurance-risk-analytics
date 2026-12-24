import assert from 'node:assert/strict'
import { mkdir } from 'node:fs/promises'
import test from 'node:test'
import { chromium } from 'playwright'
import {
  cleanPayload, credentials, employee, failureCode, id, origin, planPath, product, proposal,
  quote, request, round, submitLogin,
} from './v8-support.mjs'
import { fixture, isolatedScenario } from './v8-fixtures.mjs'

let dir = process.env.V8_SCREENSHOTS
const withFixtures = Boolean(process.env.V8_FIXTURES)
const button = (page, name) => page.getByRole('button', { name, exact: typeof name === 'string' })
const click = (page, name) => button(page, name).click()
const field = (page, name) => page.getByLabel(name, { exact: true })
const route = req => new URL(req.url()).pathname
const nav = (page, name) => click(page.getByTestId('module-nav'), name)
const tab = (page, name) => click(page.getByTestId('page-nav'), name)
const required = (page, path, method = 'POST') => page.waitForResponse(r =>
  route(r).endsWith(path) && r.request().method() === method)

async function body(response) {
  if (![200, 201].includes(response.status())) {
    assert.fail(route(response) + ' HTTP ' + response.status() + ' ' + await failureCode(response))
  }
  const data = await response.json()
  cleanPayload(data)
  return data
}

async function perform(page, name, path, method) {
  const [response] = await Promise.all([required(page, path, method), click(page, name)])
  return body(response)
}

async function capture(page, name, anchor) {
  if (!dir) return
  await mkdir(dir, { recursive: true })
  await page.evaluate(() => document.fonts.ready)
  if (anchor) await anchor.evaluate(el => el.scrollIntoView({ block: 'center', behavior: 'instant' }))
  else await page.evaluate(() => window.scrollTo({ top: 0, behavior: 'instant' }))
  const text = await page.locator('body').innerText()
  assert.ok(!/Bearer\s|\/home\/|身份证号|联系电话|@[a-z]+\.|客户姓名|登录口令/i.test(text), 'Redact before capture')
  await page.screenshot({ path: dir + '/' + name + '.png', animations: 'disabled',
    style: '.shell-top > div > span { visibility: hidden !important; }' })
}

async function panel(locator, name) {
  if (!dir) return
  await locator.screenshot({ path: dir + '/' + name + '.png', animations: 'disabled' })
}

test('员工凭账密登录，拒绝错密和客户账号，刷新恢复会话，退出后拒绝旧凭据', async t => {
  const browser = await chromium.launch({ executablePath: process.env.BROWSER_EXECUTABLE })
  t.after(() => browser.close())
  const page = await browser.newPage({ viewport: { width: 1440, height: 900 }, serviceWorkers: 'block' })
  page.setDefaultTimeout(15000)
  await page.route('**/*', route => new URL(route.request().url()).origin === origin
    ? route.continue() : route.abort())
  const sessionKey = 'grainguard.employee.v3'
  const login = button(page, '登录')
  const password = field(page, '密码')
  const sessionRequests = []
  page.on('request', req => {
    if (route(req) === '/api/v3/session') sessionRequests.push(req.method())
  })
  await page.goto(origin)
  await login.waitFor()
  assert.deepEqual(sessionRequests, [])
  assert.equal(await page.getByTestId('module-nav').count(), 0)
  assert.equal(await button(page, '通过员工门户登录').count(), 0)
  assert.equal(await password.getAttribute('type'), 'password')
  assert.ok(!await password.inputValue() && !await field(page, '员工账号').inputValue())
  await capture(page, '00-login')
  for (const [account, status] of [[{ ...credentials(), password: id() }, 401], [credentials('customer'), 403]]) {
    await submitLogin(page, account, status)
    await page.getByRole('alert').filter({ hasText: status === 401 ? /账号或密码/ : /权限/ }).waitFor()
    assert.ok(!await password.inputValue())
    assert.ok(!await page.evaluate(key => sessionStorage.getItem(key), sessionKey))
    assert.equal(await page.getByTestId('module-nav').count(), 0)
  }
  const { user, token } = await body(await submitLogin(page))
  assert.equal(user.id, 'EMP-001')
  assert.ok(user.display_name)
  await page.getByTestId('module-nav').waitFor()
  assert.ok(await page.evaluate(value => ![...Object.values(sessionStorage), ...Object.values(localStorage)]
    .some(item => item.includes(value)), credentials().password))
  const [restored] = await Promise.all([required(page, '/session', 'GET'), page.reload()])
  assert.deepEqual((await body(restored)).user, user)
  await page.getByTestId('module-nav').waitFor()
  const [revoked] = await Promise.all([required(page, '/session', 'DELETE'), click(page, '退出登录')])
  assert.equal(revoked.status(), 204)
  await login.waitFor()
  assert.ok(!await password.inputValue())
  assert.ok(!await page.evaluate(key => sessionStorage.getItem(key), sessionKey))
  await request('/workspace', { token, status: 401 })
  await page.reload()
  await login.waitFor()
  assert.deepEqual(sessionRequests, ['POST', 'POST', 'POST', 'GET', 'DELETE'])
  await page.evaluate(([key, value]) => sessionStorage.setItem(key, value), [sessionKey, token])
  const [denied] = await Promise.all([required(page, '/session', 'GET'), page.reload()])
  assert.equal(denied.status(), 401)
  await login.waitFor()
  assert.ok(!await page.evaluate(key => sessionStorage.getItem(key), sessionKey))
  assert.equal(await page.getByTestId('module-nav').count(), 0)
})

async function open(browser, t, scope, hash = '') {
  const page = await browser.newPage({ viewport: { width: 1440, height: 900 }, serviceWorkers: 'block' })
  page.setDefaultTimeout(15000)
  const errors = []
  const pending = []
  page.on('pageerror', error => errors.push('browser error: ' + error.name + ' (' + scope + ')'))
  page.on('response', r => {
    if (!route(r).startsWith('/api/v3/') || !r.ok() || r.status() === 204) return
    pending.push(r.json().then(cleanPayload, () => {
      if (!r.request().failure()) errors.push('Missing JSON: ' + route(r))
    }).catch(e => errors.push(e.message)))
  })
  await page.route('**/*', async handler => {
    const req = handler.request()
    const path = route(req)
    if (new URL(req.url()).origin !== origin) return handler.abort()
    if (path.startsWith('/api/v3/')) {
      if (scope === 'sales' && (/\/research\//.test(path) ||
        (path.startsWith('/api/v3/pricing/') && !path.endsWith('/selections')))) errors.push('Sales requested: ' + path)
      if (req.postData()) {
        try {
          const input = req.postDataJSON()
          cleanPayload(input)
          if (path.endsWith('/session')) assert.deepEqual(Object.keys(input).sort(), ['password', 'username'])
        } catch { errors.push('Unexpected request: ' + path) }
      }
    }
    return handler.continue()
  })
  t.after(async () => {
    await Promise.all(pending)
    assert.deepEqual(errors, [])
  })
  await page.goto(origin + hash)
  const response = await submitLogin(page, credentials(scope === 'sales' ? 'sales' : 'operator'))
  const { user } = await body(response)
  assert.ok(user.actions.includes(scope))
  if (scope === 'sales') assert.ok(!user.actions.includes('research'))
  if (hash === '#show') await page.getByRole('heading', { name: '建议书台账' }).waitFor()
  else await page.locator('.monitor[aria-busy=false] .focus-price strong').waitFor()
  const text = await page.locator('body').innerText()
  assert.ok(!/模拟授权岗位|演示账号|联调选项|客户登录|农户登录|旧产品/.test(text))
  return page
}

async function judgment(page) {
  const [dashboard, prices] = await Promise.all([
    required(page, '/decision/dashboard', 'GET').then(body),
    required(page, '/decision/futures', 'GET').then(body),
    click(page, '刷新工作台'),
  ])
  await page.locator('.monitor[aria-busy=false]').waitFor()
  const selected = dashboard.market.cards.find(c => c.is_product_contract)
  assert.equal(selected.settle_price, prices.latest.settle_price)
  assert.equal(selected.as_of, prices.as_of)
  const kpis = (await page.locator('.mon-kpis strong').allInnerTexts()).map(v => Number(v.replaceAll(',', '')))
  assert.equal(kpis[0], prices.latest.settle_price)
  assert.equal(kpis[2], prices.latest.volume)
  await capture(page, '01-home')
  await click(page, '期货行情详情')
  await page.locator('.gg-futures-summary').waitFor()
  assert.equal((await page.getByLabel('选择期货合约').inputValue()).toLowerCase(), selected.ticker.toLowerCase())
  await page.locator('select[aria-label="选择期货合约"]:enabled').waitFor()
  await capture(page, '02-contract', page.locator('.gg-futures-summary'))
  await tab(page, '供需态势')
  await click(page, '记录业务判断')
  const dialog = page.getByRole('dialog')
  const [context] = await Promise.all([
    required(page, '/decision/judgment-context', 'GET').then(body),
    field(dialog, '资料时点').selectOption('valuation'),
  ])
  assert.equal(context.as_of, '2026-10-16')
  assert.equal(context.ticker, 'C2701')
  await dialog.getByRole('checkbox').first().check()
  await field(dialog, '判断意见').fill('比较本期两个保障档位。')
  await field(dialog, '判断理由').fill('核对观察期及具体合约结算价。')
  await capture(page, '02-judgment', dialog)
  await panel(dialog, '02-judgment-form')
  const saved = await perform(page, '保存并带入测算', '/decision/judgments')
  assert.equal(saved.as_of, context.as_of)
  assert.ok(saved.id && saved.materials.length)
  assert.ok(saved.materials.every(m => m.id && m.version))
  return saved
}

async function forecast(page, source) {
  await page.getByText('已带入判断 ' + source.id, { exact: false }).waitFor()
  assert.equal(await field(page, '截至日').inputValue(), source.as_of)
  const snapshot = await perform(page, '冻结样本', '/research/datasets')
  assert.equal(snapshot.judgment_id, source.id)
  const model = field(page, '算法')
  const settings = page.locator('section').filter({ has: model }).last()
  await model.selectOption('knn')
  await page.getByLabel(/近邻数/).waitFor()
  await panel(settings, '03-neighbors')
  await model.selectOption('ridge')
  await page.getByLabel(/正则强度/).waitFor()
  const runs = []
  let saved
  for (const risk of [false, true]) {
    const check = page.locator('input[value=risk]')
    await check.setChecked(risk)
    if (risk) {
      await panel(settings, '03-factors')
      await capture(page, '03-research', page.locator('.rv-sample'))
    }
    const run = await perform(page, '运行测算', '/research/runs')
    assert.equal(run.dataset_id, snapshot.id)
    assert.equal(run.settings.model_id, 'ridge')
    assert.equal(run.settings.factors.includes('risk'), risk)
    assert.ok(!run.fixings && run.actual == null)
    await page.getByLabel(/结论与限制/).fill('同合约五日均价预测，仅作情景研究。')
    const report = await perform(page, '保存报告', '/research/reports')
    saved = report
    assert.equal(report.run_id, run.id)
    assert.equal(report.prediction, run.prediction)
    assert.equal(report.share_scope, 'private')
    assert.ok(!report.fixings && report.actual == null)
    runs.push(run)
  }
  assert.deepEqual(runs[0].metrics.baseline, runs[1].metrics.baseline)
  assert.notEqual(runs[0].prediction, runs[1].prediction)
  await capture(page, '03-forecast', page.getByText(/报告已保存/).first())
  return saved
}

async function price(page, report, judgmentId, authorize) {
  await tab(page, '档位对比')
  const group = await perform(page, '对比测算', '/evaluations/compare')
  const increments = page.getByTestId('pricing-increments')
  await increments.getByText(/176\.40/).first().waitFor()
  const delta = group.increments.find(d => round(d.excess) === 176.40)
  assert.equal(delta.catalog_premium, 3500)
  assert.equal(round(delta.reference_premium), 3676.40)
  await panel(page.getByTestId('pricing-costs'), '04-costs')
  await panel(increments, '04-increments-table')
  await capture(page, '04-increments', increments)
  await page.getByLabel('对照档位').selectOption(delta.to_basis_id)
  await page.getByLabel('对照费用占比').fill('30')
  const contrast = await perform(page, '计算费用对照', '/evaluations/compare')
  assert.equal(round(contrast.items[0].reference_per_ton), 66.12)
  const sensitivity = page.getByTestId('pricing-sensitivity')
  await sensitivity.waitFor()
  assert.match(await sensitivity.innerText(), /51\.42/)
  await panel(sensitivity, '05-sensitivity-table')
  await capture(page, '05-sensitivity', sensitivity)
  for (const row of group.items) {
    await field(page, '候选档位 ' + row.guarantee_price).setChecked(row.guarantee_price !== 2300)
  }
  await field(page, '研究来源（可选）').selectOption(report.id)
  const permission = page.getByRole('checkbox', { name: /授权本项目业务人员/ })
  assert.equal(await permission.isChecked(), false)
  if (authorize) await permission.check()
  await page.getByLabel('选档理由').fill('同一合同观察期比较保障增量，另核对费用假设。')
  await page.getByLabel('讲解重点').fill('同一均价下比较保费与下跌保障的变化。')
  await page.getByLabel('适用条件').fill('绥化玉米五日均价保障')
  await page.getByLabel('有效期至').fill(new Date(Date.now() + 86400000).toISOString().slice(0,16))
  await capture(page, '05-link', field(page, '研究来源（可选）'))
  await panel(page.locator('form').filter({ has: button(page, '发布报告') }), '05-publish-form')
  const version = await perform(page, '发布报告', '/publish')
  assert.equal(version.research_report_id, report.id)
  assert.equal(version.research_report_version, report.version)
  assert.equal(version.judgment_id, judgmentId)
  assert.equal(version.sensitivity_id, contrast.evaluation_id)
  assert.deepEqual(version.basis_ids, [delta.from_basis_id, delta.to_basis_id])
  assert.equal(version.version, 1)
  await button(page, '带入方案设计').waitFor()
  return version
}

function checkSnapshot(plan, selected, tons) {
  assert.equal(plan.selection_id, selected.selection_id)
  assert.equal(plan.quote.basis_id, selected.basis_ids[1])
  assert.equal(plan.quote.insured_tons, tons)
  assert.equal(plan.quote.premium, 60 * tons)
  assert.ok(plan.quote.official_quote_id)
  for (const [i, rate] of [25,60].entries()) {
    const row = plan.comparison.rows.find(r => r.basis_id === selected.basis_ids[i] && r.insured_tons === tons)
    assert.equal(row.premium, rate * tons)
    assert.equal(row.status, 'quoted')
    assert.ok(row.source_id && row.quote_id && row.expires_at)
  }
}

const row = (page, basis, tons) => page.getByTestId('plan-comparison')
  .locator('tr[data-basis="' + basis + '"][data-tons="' + tons + '"]')

async function design(page, version) {
  const mid = version.basis_ids[1]
  await page.locator('.selection-card').waitFor()
  for (const k of [2200,2250]) assert.ok(await field(page, '比较 ' + k + ' 档').isChecked())
  assert.equal(await page.getByRole('group', { name: '参与比较的保障档位' }).getByRole('checkbox').count(), 2)
  assert.ok((await page.locator('.selection-card').innerText()).includes(version.highlight))
  await field(page, '保障档位').selectOption(mid)
  const quantity = field(page, '保障量（吨）')
  await quantity.selectOption('100')
  const average = field(page, '假设合同五日均价（元/吨）')
  await average.fill('2100')
  await average.press('Tab')
  await click(page, '逐档询价')
  await button(page, '生成建议书').waitFor()
  await row(page, mid, 100).getByText('15,000', { exact: true }).waitFor()
  await capture(page, '06-quote')
  const first = await perform(page, '生成建议书', '/proposals')
  checkSnapshot(first, version, 100)
  assert.equal(first.advice.status, 'compared')
  assert.equal(first.advice.recommended_basis_id, null)
  assert.equal(first.advice.rows.length, 2)
  assert.ok(first.advice.forecast == null && first.advice.baseline == null)
  assert.ok(first.advice.rows.every(r => r.below_reference == null && r.forecast_payout == null && r.baseline_payout == null))
  await click(page, /调整方案/)
  await quantity.selectOption('50')
  await page.getByRole('radio', { name: '保费优先' }).check()
  assert.equal(await button(page, '保存新版本').count(), 0)
  await click(page, '逐档询价')
  await button(page, '保存新版本').waitFor()
  await page.reload()
  await button(page, '保存新版本').waitFor()
  assert.equal(await quantity.inputValue(), '50')
  assert.equal(await field(page, '保障档位').inputValue(), mid)
  const second = await perform(page, '保存新版本', '/proposals')
  checkSnapshot(second, version, 50)
  assert.equal(second.advice.recommended_basis_id, version.basis_ids[0])
  assert.equal(second.advice.alternative_basis_id, mid)
  assert.equal(second.advice.model_tons, null)
  assert.equal(second.version, 2)
  assert.equal(second.proposal_id, first.proposal_id)
  assert.notEqual(first.quote.quote_id, second.quote.quote_id)
  assert.ok(!JSON.stringify(second.selection).includes(version.research_report_id))
  return second
}

async function partialRates(browser, t, version) {
  await fixture('partial-rate')
  const page = await open(browser, t, 'sales')
  try {
    await nav(page, '方案设计')
    await field(page, '候选档位报告').selectOption(version.selection_id)
    await click(page, '带入报告')
    await field(page, '保障量（吨）').selectOption('100')
    await field(page, '保障档位').selectOption(version.basis_ids[0])
    const inquiries = []
    page.on('request', req => {
      if (route(req).includes('/quotes')) inquiries.push(route(req))
    })
    await click(page, '逐档询价')
    const advice = page.locator('[data-testid="plan-advice"][data-status=incomplete]')
    await advice.locator('[data-role=other]').getByText('6,100', { exact: true }).waitFor()
    assert.equal(await advice.getByTestId('advice-row').count(), 1)
    assert.equal(await button(page, '生成建议书').count(), 0)
    assert.ok(await button(page, '保存试算').isEnabled())
    await panel(advice, '06-partial')
    const trial = await perform(page, '保存试算', '/proposals')
    assert.equal(trial.quote.status, 'trial')
    assert.equal(trial.quote.premium, 2500)
    assert.equal(trial.advice.status, 'incomplete')
    assert.equal(trial.advice.recommended_basis_id, null)
    assert.deepEqual(inquiries, ['/api/v3/quotes', '/api/v3/quotes'])
    await click(page, '退出登录')
  } finally {
    await fixture('restore-rates')
  }
}

async function advisedDesign(page, version, t) {
  const [low, mid] = version.basis_ids
  const advice = page.getByTestId('plan-advice')
  const waitFor = state => page.locator('[data-testid="plan-advice"][data-status="' + state + '"]').waitFor()
  const tier = field(page, '保障档位')
  const tons = field(page, '保障量（吨）')
  const budget = field(page, '保费预算（元）')
  const preference = name => page.getByRole('radio', { name, exact: true })
  const locked = field(page, '已锁价量（吨）')
  const details = advice.locator('details.business-needs')
  const showNeeds = async () => {
    if (!await details.evaluate(el => el.open)) await details.locator('summary').click()
  }
  const reason = '总保费在预算内，比较两档费用和保障后选用较高保障价。'
  const requests = []
  page.on('request', req => {
    if (route(req).endsWith('/quotes') && req.method() === 'POST') requests.push(req.postDataJSON().basis_id)
  })
  await page.locator('.selection-card').waitFor()
  assert.ok(await preference('仅比较').isChecked())
  assert.equal(await page.getByLabel(/压力跌幅|最低情景赔款/).count(), 0)
  await field(page, '预计售粮量（吨）').fill('100')
  await tons.selectOption('100')
  await budget.fill('6000')
  await showNeeds()
  await field(page, '种植面积（亩）').fill('180')
  await field(page, '预计产量（吨）').fill('108')
  await field(page, '生产成本（元/吨）').fill('2150')
  await locked.fill('101')
  await advice.getByRole('alert').filter({ hasText: '已锁价量' }).waitFor()
  await locked.fill('0')
  await field(page, '假设合同五日均价（元/吨）').fill('2100')
  await field(page, '当地收购价（元/吨）').fill('2100')
  await waitFor('incomplete')
  assert.equal(await tier.inputValue(), '')
  await click(page, '逐档询价')
  await waitFor('compared')
  assert.equal(await tier.inputValue(), '')
  assert.equal(await button(page, '选用推荐').count(), 0)
  assert.equal(await button(page, '选用此档').count(), 2)
  await panel(advice, '06-compared')
  await preference('保障优先').check()
  await waitFor('ready')
  assert.equal(await advice.locator('[data-role=recommended]').getAttribute('data-basis'), mid)
  assert.equal(await tier.inputValue(), '')
  await locked.fill('50')
  await waitFor('compared')
  assert.match(await advice.getByTestId('needs-summary').innerText(), /超出 50/)
  assert.equal(await button(page, '选用推荐').count(), 0)
  await panel(advice, '06-excess')
  await locked.fill('0')
  await waitFor('ready')
  await preference('仅比较').check()
  await waitFor('compared')
  await click(advice.locator('[data-basis="' + mid + '"]'), '选用此档')
  await waitFor('compared')
  assert.equal(await tier.inputValue(), mid)
  assert.deepEqual(requests.slice().sort(), [low,mid].sort())
  const first = await perform(page, '生成建议书', '/proposals')
  checkSnapshot(first, version, 100)
  assert.equal(first.advice.status, 'compared')
  assert.equal(first.advice.recommended_basis_id, null)
  assert.deepEqual([first.advice.unlocked_tons, first.advice.cost_gap], [100,5000])
  await click(page, /调整方案/)
  await showNeeds()
  assert.equal(await field(page, '预计产量（吨）').inputValue(), '108')
  assert.equal(await locked.inputValue(), '0')
  await tons.selectOption('50')
  await tier.selectOption('')
  await locked.fill('50')
  await budget.fill('3000')
  await preference('保费优先').check()
  await waitFor('incomplete')
  await click(page, '逐档询价')
  await waitFor('ready')
  assert.equal(await tier.inputValue(), '')
  assert.equal(await advice.locator('[data-role=recommended]').getAttribute('data-basis'), low)
  assert.equal(await advice.locator('[data-role=alternative]').getAttribute('data-basis'), mid)
  assert.match(await advice.getByTestId('needs-summary').innerText(), /未锁价 50.*2,500/)
  await panel(advice, '06-before-choice')
  await click(page, '选用备选')
  await waitFor('ready')
  await budget.fill('1000')
  await waitFor('unmet')
  assert.match(await advice.innerText(), /超预算/)
  assert.equal(await button(page, '选用推荐').count(), 0)
  assert.equal(await tier.inputValue(), mid)
  await panel(advice, '06-unmet')
  await budget.fill('1250')
  await waitFor('ready')
  assert.equal(await button(page, '选用备选').count(), 0)
  assert.equal(await tier.inputValue(), mid)
  await panel(advice, '06-one-eligible')
  await budget.fill('3000')
  await button(page, '选用备选').waitFor()
  await page.locator('summary').filter({ hasText: '选档理由' }).click()
  await field(page, '选档理由').fill(reason)
  await page.reload()
  await waitFor('ready')
  assert.equal(await budget.inputValue(), '3000')
  assert.ok(await preference('保费优先').isChecked())
  assert.equal(await locked.inputValue(), '50')
  assert.equal(await tier.inputValue(), mid)
  assert.equal(await field(page, '选档理由').inputValue(), reason)
  assert.deepEqual(requests.slice().sort(), [low,mid,low,mid].sort())
  await showNeeds()
  await capture(page, '06-design', advice)
  await panel(advice, '06-choice')
  await advice.locator('details.advice-detail summary').click()
  assert.match(await advice.innerText(), /1,635.*2,215/)
  await panel(advice, '06-selected')
  await panel(advice.locator('details.advice-detail'), '06-scenarios')
  if (dir) {
    await page.setViewportSize({ width: 390, height: 844 })
    await panel(advice, '06-mobile')
    await page.setViewportSize({ width: 1440, height: 900 })
  }
  const plan = await perform(page, '保存新版本', '/proposals')
  checkSnapshot(plan, version, 50)
  assert.equal(plan.proposal_id, first.proposal_id)
  assert.equal(plan.version, 2)
  assert.equal(plan.reason, reason)
  assert.deepEqual(plan.advice.request, { insured_tons: 50, budget: 3000, preference: 'economy',
    area_mu: 180, expected_yield_tons: 108, locked_tons: 50, cost_per_ton: 2150 })
  assert.deepEqual([plan.advice.unlocked_tons, plan.advice.excess_tons, plan.advice.cost_gap], [50,0,2500])
  assert.equal(plan.advice.recommended_basis_id, low)
  assert.equal(plan.advice.alternative_basis_id, mid)
  assert.deepEqual(plan.advice.rows.map(r => r.premium), [1250,3000])
  assert.equal(plan.advice.rows[1].quote_id, plan.quote.quote_id)
  assert.deepEqual([plan.advice.forecast, plan.advice.baseline], [2221.31,2208.8])
  assert.deepEqual(plan.advice.rows.map(r => [r.payout,r.net,r.forecast_payout,r.baseline_payout]),
    [[5000,3750,0,0],[7500,4500,1434.5,2060]])
  assert.ok(!JSON.stringify(plan).includes(version.research_report_id))
  assert.doesNotMatch(JSON.stringify(plan), /同合约五日均价预测，仅作情景研究|reference_per_ton|reference_premium|expense_rate|judgment_id/)
  const history = page.getByTestId('advice-history')
  await history.waitFor()
  const [workspace] = await Promise.all([required(page, '/workspace', 'GET').then(body), page.reload()])
  for (const p of [first,plan]) {
    const saved = workspace.proposals.find(v => v.proposal_id === p.proposal_id && v.version === p.version)
    assert.deepEqual(saved.advice, p.advice)
    assert.equal(saved.reason, p.reason)
  }
  await history.locator('summary').first().click()
  await history.locator('[data-role=alternative]').getByText(/最终选择/).waitFor()
  assert.ok((await history.innerText()).includes(reason))
  assert.match(await history.innerText(), /保费优先.*种植面积 180.*预计产量 108.*已锁价 50.*生产成本 2,150/)
  await panel(history, '06-history')
  t.diagnostic(JSON.stringify({ targets: plan.advice.request, chosen: plan.quote.guarantee_price,
    comparison: plan.advice.rows.map(r => [r.guarantee_price, r.premium, r.forecast_payout, r.baseline_payout, r.net]) }))
  return plan
}

const money = n => n.toLocaleString('zh-CN')
const planKey = plan => plan.proposal_id + ' · V' + plan.version

async function assertCurrent(page, plan) {
  const finder = page.locator('.finder')
  assert.equal(await finder.getAttribute('data-current'), planKey(plan))
  assert.ok(await page.getByTestId('follow-identity').isVisible())
}

async function openPlan(page, plan) {
  const finder = page.locator('.finder')
  await finder.getByRole('searchbox').fill(planKey(plan))
  await click(finder, '打开 ' + planKey(plan))
  await assertCurrent(page, plan)
}

async function customerView(page, plan, print = false) {
  const paper = page.locator('.v-paper')
  const trial = page.getByTestId('farmer-trial')
  await (print ? paper : trial.getByTestId('farmer-payout')).waitFor()
  assert.ok(await (print ? trial : paper).isHidden())
  const body = page.locator('body')
  const text = await body.innerText()
  assert.ok(text.includes(money(plan.quote.premium)))
  assert.ok(text.includes(money(plan.quote.guarantee_price)))
  if (print) {
    assert.ok(text.includes(planKey(plan)))
    const row = plan.comparison.rows.find(r => r.quote_id === plan.quote.quote_id)
    assert.ok(text.includes('合同均价 ' + money(plan.comparison.settlement_price) + ' 元/吨'))
    assert.ok(text.includes('× ' + row.insured_tons + ' = ' + money(row.payout) + ' 元'))
    assert.equal(await page.locator('dialog:visible').count(), 0)
    assert.ok(!/退出讲解|查看合同采价记录|查看每日价格|合同采价明细|假设粮站收购价|打印原建议书/.test(text))
  } else {
    assert.ok(!text.includes(plan.proposal_id))
    assert.equal(await page.locator('.shell, .finder, .follow, .transfer, .gg-login, dialog').count(), 0)
    assert.ok(!/建议书台账|建议书版本|原方案比较|员工账号/.test(text))
    assert.equal(await page.locator('.v-present').count(), 1)
  }
  assert.ok(!/模型参考|CRM-|选档理由|待核实费用|内部成本|参考差额|交接流水|保司客户引用|记录意向|转保司投保|退出登录|刷新办理进度|保司回传/.test(text))
  const accessible = print ? text : await body.ariaSnapshot()
  if (!print) assert.ok(!accessible.includes(plan.proposal_id))
  for (const value of [plan.selection_id, plan.actor_id, plan.reason, plan.customer_ref, plan.handoff_id,
    plan.quote.quote_id, plan.quote.official_quote_id, plan.customerLabel, plan.eventId]) {
    if (value) assert.ok(!text.includes(value) && !accessible.includes(value), 'Internal information in customer view')
  }
  assert.ok(!/推荐方案|备选方案|选档回顾|最低情景赔款|含费参考|保费预算|排序规则/.test(text))
  const content = print ? text.replace('未计锁价合同及生产成本。', '') : text
  assert.ok(!/已锁价|未锁价|保费优先|保障优先|预计产量|种植面积|成本缺口|五日预测|生产成本/.test(content))
  // 2,150 也是 2,250 档的预设均价，只排除该按钮的文本。
  if (plan.quote.guarantee_price === 2250) {
    const [preset] = await trial.locator('[data-testid=farmer-preset][data-price="2150"]').allInnerTexts()
    const values = print ? text.replace(plan.proposal_id, '') : text.replace(preset ?? '', '')
    assert.ok(!/\b(?:180|108|2,?150|2,?221\.31|2,?208\.8)\b/.test(values))
  }
}

async function checkPrint(page, plan, name, quoteChanged = false) {
  // 原生模态框打开时工具栏不可操作，但仍可通过浏览器菜单打印。
  if (!await page.locator('dialog:modal').count()) assert.ok(await button(page, '打印原建议书').isEnabled())
  await page.emulateMedia({ media: 'print' })
  try {
    await customerView(page, plan, true)
    const paper = page.locator('.v-paper')
    const text = await paper.innerText()
    if (quoteChanged) {
      const selected = row(paper, plan.basis_id, plan.quote.insured_tons)
      assert.ok((await paper.locator('.v-tag').innerText()).includes('保费有变'))
      assert.ok(!text.includes('有效报价'))
      assert.equal(await selected.locator('td').nth(2).innerText(), money(plan.quote.premium))
      assert.ok((await selected.innerText()).includes('保费有变'))
    }
    if (dir) await page.pdf({ path: dir + '/' + name + '.pdf', format: 'A4' })
    return text
  } finally {
    await page.emulateMedia({ media: null })
  }
}

async function checkResult(page, payout, net) {
  const amount = page.getByTestId('farmer-payout')
  await amount.waitFor()
  assert.equal(await amount.innerText(), money(payout))
  assert.equal(await page.getByTestId('farmer-net').innerText(),
    net === 0 ? '一样' : (net > 0 ? '多 ' : '少 ') + money(Math.abs(net)) + ' 元')
}

async function checkTotals(trial, uninsured, insured) {
  await trial.getByTestId('farmer-insured').waitFor()
  assert.equal(await trial.getByTestId('farmer-uninsured').innerText(), money(uninsured))
  assert.equal(await trial.getByTestId('farmer-insured').innerText(), money(insured))
}

async function explain(page, plan) {
  await button(page, '打印原建议书').waitFor()
  const paper = await checkPrint(page, plan, 'proposal')
  await click(page, '客户讲解')
  await customerView(page, plan)
  await page.reload()
  await customerView(page, plan)
  await checkResult(page, 7500, 4500)
  const trial = page.getByTestId('farmer-trial')
  const details = button(trial, '查看每日价格')
  assert.ok(await details.isHidden())
  const income = plan.comparison.local_price * plan.quote.planned_tons
  await checkTotals(trial, income, income + 4500)
  const history = await perform(page, '查看合同采价记录', '/replay', 'GET')
  assert.equal(history.mean_price, 2196.6)
  assert.equal(history.fixings.length, 5)
  assert.deepEqual(history.fixings.map(f => f.date), plan.product.fixing_dates)
  assert.equal(history.rows.find(r => r.basis_id === plan.basis_id && r.insured_tons === 50).payout, 2670)
  await checkResult(page, 2670, -330)
  await checkTotals(trial, income, income - 330)
  const summary = (await trial.getByTestId('farmer-records').innerText()).replace(/\s+/g, '')
  const mean = '合同均价' + money(history.mean_price) + '元/吨'
  assert.ok(summary.includes('10月19日至23日·5笔'))
  assert.ok(summary.includes(mean))
  const text = await trial.innerText()
  for (const fixing of history.fixings) {
    assert.ok(!text.includes(fixing.date) && !text.includes(money(fixing.price)))
  }
  await customerView(page, plan)
  await capture(page, '07-replay')
  assert.ok(await checkPrint(page, plan, 'replay-print') === paper, 'Replay changed the printout')

  await details.click()
  const dialog = page.getByRole('dialog', { name: '合同采价明细' })
  await dialog.waitFor()
  assert.ok(await dialog.evaluate(el => el.matches(':modal')))
  assert.ok((await dialog.innerText()).replace(/\s+/g, '').includes(mean))
  const rows = await dialog.getByRole('table', { name: '每日价格' }).locator('tbody tr:visible').allInnerTexts()
  assert.equal(rows.length, history.fixings.length)
  for (const [i, fixing] of history.fixings.entries()) {
    assert.ok(rows[i].includes(fixing.date) && rows[i].includes(money(fixing.price)), fixing.date)
  }
  await capture(page, '07-replay-details')
  assert.ok(await checkPrint(page, plan, 'replay-details-print') === paper, 'Daily prices changed the printout')
  await page.keyboard.press('Escape')
  await dialog.waitFor({ state: 'hidden' })
  assert.ok(await details.evaluate(el => el === document.activeElement))
  await details.click()
  await click(dialog, '关闭')
  await dialog.waitFor({ state: 'hidden' })
  await checkResult(page, 2670, -330)
  await checkTotals(trial, income, income - 330)
  await click(page, '返回假设情景')
  await checkResult(page, 7500, 4500)
  await checkTotals(trial, income, income + 4500)
  assert.ok(await details.isHidden())
  assert.ok(await button(page, '还原建议书试算').isDisabled())
  await click(page, '退出讲解')
  await button(page, '客户讲解').waitFor()
}

async function checkCopy(page, handoffId) {
  // 在页面内模拟浏览器的允许和拒绝，避免覆盖操作系统剪贴板。
  await page.evaluate(() => {
    Object.defineProperty(navigator, 'clipboard', {
      configurable: true,
      value: {
        async writeText(text) {
          if (this.copied) throw new DOMException('Denied', 'NotAllowedError')
          this.copied = text
        },
      },
    })
  })
  try {
    await click(page, '复制交接流水')
    await page.getByText('交接流水已复制', { exact: true }).waitFor()
    assert.equal(await page.evaluate(() => navigator.clipboard.copied), handoffId)
    await click(page, '复制交接流水')
    await page.getByText('复制失败，请手动复制交接流水', { exact: true }).waitFor()
    const manual = page.getByRole('textbox', { name: '交接流水', exact: true })
    assert.equal(await manual.inputValue(), handoffId)
    assert.ok(await manual.evaluate(input => input.readOnly && document.activeElement === input &&
      input.selectionStart === 0 && input.selectionEnd === input.value.length))
  } finally {
    await page.evaluate(() => { delete navigator.clipboard })
  }
}

async function follow(page, plan, team, t) {
  const finder = page.locator('.finder')
  const selector = field(page.locator('.finder'), '切换版本')
  const old = { ...plan, version: 1 }
  await finder.getByRole('searchbox').fill(plan.proposal_id)
  await field(finder, '筛选跟进状态').selectOption({ label: '历史版本' })
  await button(finder, '打开 ' + planKey(old)).waitFor()
  assert.equal(await button(finder, '打开 ' + planKey(plan)).count(), 0)
  await click(finder, '清空筛选')
  await assertCurrent(page, plan)
  await selector.selectOption(planKey(old))
  await assertCurrent(page, old)
  assert.equal(await button(page, /记录意向|转保司投保|调整方案/).count(), 0)
  await selector.selectOption(planKey(plan))
  await assertCurrent(page, plan)
  await page.getByLabel('保司客户引用').selectOption({ index: 1 })
  await perform(page, '记录意向', '/intent')
  const h = await perform(page, '转保司投保', '/handoff')
  assert.equal(h.quote_id, plan.quote.quote_id)
  assert.equal(h.version, 2)
  await checkCopy(page, h.handoff_id)
  const query = () => perform(page, '刷新办理进度', '/handoffs/' + h.handoff_id, 'GET')
  const untouched = await query()
  assert.equal(untouched.status, h.status)
  assert.deepEqual(untouched.receipts, h.receipts)
  await page.getByText(/暂无新回执/).first().waitFor()
  if (withFixtures) {
    assert.equal(h.status, 'transferred')
    await page.locator('.follow').getByText(/待核实/).filter({ visible: true }).first().waitFor()
    for (const event of ['accepted','issued','progress','four','five','assessment','approval','partial','paid']) {
      await fixture('send', h.handoff_id, event)
      const current = await query()
      assert.equal(current.handoff_id, h.handoff_id)
      assert.equal(current.status, ['accepted','issued'].includes(event) ? event : 'settled')
      assert.ok(current.evidence == null, 'Sales without details permission received payment details')
    }
    assert.equal(await button(page, '核验采价与资金').count(), 0)
    await tab(page, '回执核验')
    await page.getByTestId('receipt-empty').waitFor()
    assert.equal(await page.locator('.v-receipt .v-stats').count(), 0)
    await click(page, '返回跟进')
    await assertCurrent(page, plan)
    await nav(team, '展业与跟进')
    const workspace = await perform(team, '团队', '/workspace', 'GET')
    const record = workspace.handoffs.find(item => item.handoff_id === h.handoff_id)
    assert.deepEqual(record.evidence.fixings.map(f => f.price), [2189,2189,2190,2203,2212])
    assert.equal(record.evidence.mean_price, 2196.6)
    assert.equal(record.evidence.paid_amount, 2670)
    assert.equal(record.evidence.verified, true)
    await openPlan(team, plan)
    assert.equal(await button(team, /记录意向|转保司投保|调整方案/).count(), 0)
    await click(team, '核验采价与资金')
    await team.locator('.v-receipt').waitFor()
    assert.deepEqual(await team.locator('.v-stats b').allInnerTexts(), Array(4).fill('2,670'))
    const funds = await team.locator('.v-receipt .v-table tbody td:last-child').allInnerTexts()
    assert.deepEqual(funds.map(v => Number(v.replaceAll(',', ''))).sort((a,b) => a-b), [1000,1670])
    await capture(team, '08-verified', team.locator('.v-receipt'))
    await panel(team.locator('.v-receipt'), '08-verified-panel')
    t.diagnostic(JSON.stringify({ handoff: h.handoff_id, receipt: record.evidence.receipt_id,
      amounts: [1000,1670], verified: record.evidence.verified }))
    await click(team, '退出登录')
  }
}

async function journey(t, buildPlan) {
  dir = process.env.V8_SCREENSHOTS
  if (dir && buildPlan === advisedDesign) dir += '/advice'
  if (withFixtures) await isolatedScenario(t)
  const browser = await chromium.launch({ executablePath: process.env.BROWSER_EXECUTABLE })
  t.after(() => browser.close())
  const researcher = await open(browser, t, 'research')
  const source = await judgment(researcher)
  const report = await forecast(researcher, source)
  const version = await price(researcher, report, source.id, buildPlan === advisedDesign)
  let sales = researcher
  if (withFixtures) {
    if (buildPlan === advisedDesign) await partialRates(browser, t, version)
    sales = await open(browser, t, 'sales')
    await nav(sales, '方案设计')
    await field(sales, '候选档位报告').selectOption(version.selection_id)
    await click(sales, '带入报告')
    await fixture('redirect')
  } else {
    await click(researcher, '带入方案设计')
  }
  const plan = await buildPlan(sales, version, t)
  await explain(sales, plan)
  await follow(sales, plan, researcher, t)
  t.diagnostic(JSON.stringify({ judgment: source.id, forecast: report.id, version: report.version,
    selection: version.selection_id, proposal: plan.proposal_id, revision: plan.version,
    quote: plan.quote.quote_id, tons: plan.quote.insured_tons, premium: plan.quote.premium }))
  await click(sales, '退出登录')
}

test('员工操作：监控、研判、预测、档位对比、报价改量、讲解和交接', t => journey(t, design))
test('员工先询价再选备选，改偏好、调锁价量、回读、讲解和交接均保留人工决定', t => journey(t, advisedDesign))

test('客户讲解隔离工作台，切换全屏和两类价格不改原版，变价、到期与会话失效安全处理', async t => {
  dir = process.env.V8_SCREENSHOTS
  if (withFixtures) {
    await isolatedScenario(t)
    await fixture('redirect')
  }
  const { call } = await employee(t, 'sales')
  const { bases, customers } = await call('/workspace')
  const selected = await quote(call, product(bases, 2200), 50)
  assert.equal(selected.premium, 1250)
  const plan = await call('/proposals', proposal(selected))
  const end = Date.parse(selected.expires_at)
  assert.ok(Date.parse(selected.issued_at) <= Date.parse(plan.created_at) && Date.parse(plan.created_at) < end)
  assert.ok(end <= Date.parse(plan.basis.expires_at) && end <= Date.parse(plan.product.sales_cutoff))
  if (selected.valid_until) {
    assert.ok(Date.parse(selected.valid_until) > Date.now())
    const row = plan.comparison.rows.find(r => r.quote_id === selected.quote_id)
    assert.equal(row.valid_until, selected.valid_until)
  }
  const browser = await chromium.launch({ executablePath: process.env.BROWSER_EXECUTABLE })
  t.after(() => browser.close())
  const page = await open(browser, t, 'sales', '#show')
  assert.equal(new URL(page.url()).hash, '#follow')
  assert.deepEqual(await page.getByTestId('page-nav').getByRole('button').allInnerTexts(),
    ['建议书与交接', '回执核验'])
  await openPlan(page, plan)
  await page.evaluate(() => history.replaceState(null, '', '#show'))
  await page.reload()
  await button(page, '客户讲解').waitFor()
  assert.equal(new URL(page.url()).hash, '#follow')
  await assertCurrent(page, plan)
  const customer = page.getByLabel('保司客户引用')
  const ref = customers[0].customer_ref
  await customer.selectOption(ref)
  await button(page, '客户讲解').focus()
  const scroll = await page.evaluate(() => {
    window.scrollTo(0, 80)
    return window.scrollY
  })
  await page.keyboard.press('Enter')
  await customerView(page, plan)
  assert.equal(await page.evaluate(() => !!document.fullscreenElement), false)
  assert.ok(await page.evaluate(ref => !document.body.textContent.includes(ref) &&
    ![...Object.values(sessionStorage), ...Object.values(localStorage)].some(v => v.includes(ref)), ref))
  await click(page, '全屏')
  await button(page, '退出全屏').waitFor()
  await customerView(page, plan)
  await click(page, '退出全屏')
  await button(page, '全屏').waitFor()
  await click(page, '全屏')
  await button(page, '退出全屏').waitFor()
  // 浏览器自身终止全屏与按钮退出走同一 fullscreenchange 通知。
  await page.evaluate(() => document.exitFullscreen())
  await button(page, '全屏').waitFor()
  await page.keyboard.press('Escape')
  await customerView(page, plan)
  await click(page, '全屏')
  await button(page, '退出全屏').waitFor()
  await click(page, '退出讲解')
  assert.equal(await customer.inputValue(), ref)
  await assertCurrent(page, plan)
  assert.equal(await page.evaluate(() => !!document.fullscreenElement), false)
  assert.equal(await page.evaluate(() => window.scrollY), scroll)
  assert.ok(await button(page, '客户讲解').evaluate(b => b === document.activeElement))
  await click(page, '客户讲解')
  const trial = page.getByTestId('farmer-trial')
  const preset = average => trial.locator('[data-testid=farmer-preset][data-price="' + average + '"]')
  await checkResult(page, 5000, 3750)
  assert.equal(await trial.getByTestId('farmer-preset').count(), 3)
  assert.ok(await page.locator('.v-paper').isHidden())
  await capture(page, '07-show', trial)
  const paper = await checkPrint(page, plan, 'show-print')
  await customerView(page, plan)
  assert.match(await trial.getByRole('status').innerText(), /报价有效至/)
  const average = field(trial, '假设合同五日均价（元/吨）')
  const local = field(trial, '假设粮站收购价（元/斤）')
  assert.ok(await average.isVisible())
  assert.equal(Number(await local.inputValue()), 1.05)
  const totals = (uninsured, insured) => checkTotals(trial, uninsured, insured)
  await totals(210000, 213750)
  const [localResult] = await Promise.all([required(page, '/compare').then(body), local.fill('1.12')])
  assert.equal(localResult.local_price, 2240)
  assert.equal(localResult.settlement_price, 2100)
  await checkResult(page, 5000, 3750)
  await totals(224000, 227750)
  for (const [price, payout, net] of [[2190,500,-750],[2200,0,-1250],[2100,5000,3750]]) {
    await preset(price).click()
    await checkResult(page, payout, net)
    await totals(224000, 224000 + net)
    assert.equal(await preset(price).getAttribute('aria-pressed'), 'true')
    if (!payout) assert.ok((await trial.innerText()).includes('不赔'))
    await capture(page, '07-price-' + price)
    if (price === 2190) {
      await page.reload()
      await customerView(page, plan)
      await checkResult(page, payout, net)
      assert.equal(Number(await local.inputValue()), 1.12)
      await totals(224000, 224000 + net)
      assert.ok(await checkPrint(page, plan, 'temporary-print') === paper, 'Temporary price changed the printout')
    }
  }
  for (const [width,height] of [[1366,768],[1024,768],[768,1024],[390,844],[1440,900]]) {
    await page.setViewportSize({ width,height })
    await customerView(page, plan)
    assert.ok(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth + 1), width + 'px')
    await capture(page, '07-explain-' + width)
  }
  await average.fill('-1')
  await trial.getByRole('alert').waitFor()
  assert.ok(await trial.getByTestId('farmer-payout').isHidden())
  await average.fill('2175')
  await checkResult(page, 1250, 0)
  await click(page, '还原建议书试算')
  await checkResult(page, 5000, 3750)
  await totals(210000, 213750)
  assert.equal(Number(await local.inputValue()), 1.05)
  assert.equal(await average.inputValue(), '2100')
  await click(page, '退出讲解')
  assert.equal(await customer.inputValue(), '')
  await assertCurrent(page, plan)
  assert.deepEqual((await call(planPath(plan))).comparison, plan.comparison)

  if (withFixtures) {
    await call(planPath(plan) + '/intent', { request_id: id(), customer_ref: customers[0].customer_ref })
    const handoff = await call(planPath(plan) + '/handoff', { request_id: id() })
    await fixture('send', handoff.handoff_id, 'changed')
    const changed = await call('/handoffs/' + handoff.handoff_id + '/query', {})
    assert.equal(changed.status, 'quote_changed')
    assert.equal(changed.external_premium - plan.quote.premium, 50)
    const linked = { ...plan, handoff_id: handoff.handoff_id, customer_ref: handoff.customer_ref,
      customerLabel: customers[0].label, eventId: changed.receipts.at(-1).event_id }
    await page.reload()
    await button(page, '客户讲解').waitFor()
    const finder = page.locator('.finder')
    await finder.getByRole('searchbox').fill(linked.customerLabel)
    await finder.getByRole('table').getByText(linked.customerLabel, { exact: true }).first().waitFor()
    assert.ok(await page.getByTestId('follow-identity').isHidden())
    await click(finder, '清空筛选')
    await assertCurrent(page, linked)
    assert.ok((await page.getByTestId('follow-identity').innerText()).includes(linked.customerLabel))
    const change = await page.getByTestId('premium-change').innerText()
    assert.match(change, /1,250[^]*1,300[^]*增加\s*50\s*元[^]*4%/)
    assert.equal(await button(page, /记录意向|转保司投保|调整方案|确认报价|确认保费|重新提交/).count(), 0)
    assert.equal(await button(page, '核验采价与资金').count(), 0)
    assert.ok(!(await page.locator('.follow').innerText()).includes('已不可售'))
    const changedPaper = await checkPrint(page, linked, 'changed-follow', true)
    await click(page, '客户讲解')
    for (const state of ['changed', 'expired']) {
      if (state === 'expired') {
        await fixture('expired-quote', selected.quote_id)
        await page.reload()
      }
      await customerView(page, linked)
      const status = await trial.getByRole('status').innerText()
      assert.ok(status.includes('保费有变') && !status.includes('报价有效至'))
      assert.equal(status.includes('原报价已过期'), state === 'expired')
      await checkResult(page, 5000, 3750)
      await capture(page, '07-' + state)
      const printed = await checkPrint(page, linked, state + '-print', true)
      assert.equal(printed.includes('原报价已到期'), state === 'expired')
      if (state === 'changed') assert.ok(printed === changedPaper, 'Different printouts after premium change')
    }
    await page.setViewportSize({ width: 390, height: 844 })
    await capture(page, '07-expired-390')
    for (const [price, payout, net] of [[2190,500,-750],[2200,0,-1250]]) {
      await preset(price).click()
      await checkResult(page, payout, net)
      assert.match(await trial.getByRole('status').innerText(), /原报价已过期.*保费有变/)
      await capture(page, '07-expired-390-' + price)
    }
  } else {
    await click(page, '客户讲解')
  }
  const token = await page.evaluate(() => sessionStorage.getItem('grainguard.employee.v3'))
  await request('/session', { token, method: 'DELETE', status: 204 })
  await page.reload()
  await button(page, '退出讲解').waitFor()
  assert.ok(await button(page, '打印原建议书').isDisabled())
  assert.ok(await trial.isHidden() && await page.getByTestId('module-nav').isHidden())
  assert.ok(await field(page, '员工账号').isHidden())
  await click(page, '退出讲解')
  await button(page, '登录').waitFor()
})
