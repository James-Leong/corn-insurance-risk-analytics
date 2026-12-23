import assert from 'node:assert/strict'
import { readFile } from 'node:fs/promises'
import test from 'node:test'
import { chromium } from 'playwright'
import { mode, origin, api } from './v3-environment.mjs'
import { verifyPilotPricing, verifyPilotLifecycle } from './v3-pilot.mjs'

// Run with node --test tests/v3-acceptance.mjs. Network tests require an explicit mode.
// Only use isolated mode after confirming both loopback services point to a disposable database.
const seed = JSON.parse(await readFile(new URL('../../backend/data/platform/research_seed.json', import.meta.url)))
const data = seed.records.filter(r => r.row.kind === 'dataset')
  .map(r => JSON.parse(r.row.payload)).find(d => d.series_id === 'market.c2701.settlePrice')
function windowFrom(day) {
  return Array.from({ length: 5 }, (_, offset) => {
    const date = `2026-10-${day + offset}`
    const matches = data.observations.filter(o => o.date === date && o.ticker === 'c2701')
    assert.equal(matches.length, 1, date)
    return { date, price: matches[0].value }
  })
}
const history = windowFrom(12)
const fixings = windowFrom(19)
const mean = rows => rows.reduce((sum, r) => sum + r.price, 0) / rows.length
const payout = (price, tons) => Math.min(60000, Math.max(240000 - Math.round(price * 100), 0)) * tons / 100

test('C2701 五日教学基线与历史回放分开复算', () => {
  assert.equal(mean(history), 2208.8)
  assert.equal(mean(fixings), 2196.6)
  assert.equal(payout(mean(history), 100), 19120)
  assert.equal(payout(mean(fixings), 100), 20340)
  assert.equal(payout(mean(fixings), 50), 10170)
  assert.equal((payout(2500, 100) + payout(1650, 100)) / 2, 30000)
  assert.equal(payout((2500 + 1650) / 2, 100), 32500)
})

async function request(path, { token, body, allowed = [200], method = body ? 'POST' : 'GET' } = {}) {
  assert.ok(method === 'GET' || mode === 'isolated')
  const response = await fetch(api + path, {
    method, redirect: 'error', signal: AbortSignal.timeout(15000),
    headers: { 'Content-Type': 'application/json', ...(token && { Authorization: `Bearer ${token}` }) },
    body: JSON.stringify(body),
  })
  assert.ok(allowed.includes(response.status), `${method} ${path.split('/')[1]} HTTP ${response.status}`)
  if (response.ok && response.status !== 204) return response.json()
  await response.body?.cancel()
}

test('匿名工作台和研究请求被拒绝', { skip: mode === 'offline' }, async () => {
  for (const path of ['/workspace', '/research/catalog', '/research/reports']) {
    await request(path, { allowed: [401] })
  }
})

test('仅员工入口，刷新及多尺寸检查，拦截写操作和外站', { skip: mode === 'offline' }, async () => {
  const browser = await chromium.launch({ executablePath: process.env.BROWSER_EXECUTABLE })
  try {
    const page = await browser.newPage({ serviceWorkers: 'block' })
    let errors = 0
    page.on('pageerror', () => errors++)
    await page.route('**/*', route => {
      const req = route.request()
      if (new URL(req.url()).origin !== origin || req.method() !== 'GET') return route.abort()
      return route.continue()
    })
    await page.goto(origin)
    for (const [width, height] of [[1920,1080], [1366,768], [1024,768], [768,1024], [390,844]]) {
      await page.setViewportSize({ width, height })
      await page.reload()
      await page.getByRole('button', { name: '进入员工工作台' }).waitFor({ timeout: 5000 })
      assert.ok(!/客户登录|农户登录|客户自助|注册账号/.test(await page.locator('body').innerText()))
      assert.equal(await page.locator('input[type=password]').count(), 0)
      assert.ok(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth + 1), `${width}×${height}`)
    }
    assert.equal(errors, 0)
  } finally {
    await browser.close()
  }
})

async function employee(t, persona) {
  const { token, execution_mode } = await request('/session', { body: { persona } })
  assert.ok(token && execution_mode === 'simulation')
  t.after(() => request('/session', { token, method: 'DELETE', allowed: [204] }))
  return (path, body, allowed) => request(path, { token, body, allowed })
}

const isolated = { skip: mode !== 'isolated' }
test('服务端限制跨项目读取和跨岗位写入', isolated, async t => {
  const other = await employee(t, 'other')
  const research = await employee(t, 'research')
  const { user } = await research('/session')
  await other('/workspace?project_id=' + encodeURIComponent(user.project_ids[0]), undefined, [403])
  await research('/quotes', { insured_tons: 100 }, [403])
})

test('合同均价驱动赔款，三档、不赔和封顶边界', isolated, async t => {
  const call = await employee(t, 'sales')
  for (const [price, local] of [[2250,2100], [2250,2500], [2500,2100], [2400,2100], [1800,2100], [1650,2100]]) {
    const result = await call('/compare', { settlement_price: price, local_price: local })
    assert.equal(result.source, 'assumption')
    assert.equal(result.rows.length, 3)
    for (const tons of [0, 50, 100]) {
      const row = result.rows.find(r => r.insured_tons === tons)
      const expected = payout(price, tons)
      assert.equal(row.premium, tons * 60)
      assert.equal(row.payout, expected)
      assert.equal(row.net, expected - tons * 60)
    }
  }
})

for (const tons of [100, 50]) {
  test(`${tons} 吨建议书、重复交接、原流水查单和核心回执`, isolated, async t => {
    const call = await employee(t, 'staff')
    const { product, customers } = await call('/workspace')
    assert.equal(product.product_version, 'DEMO-2026.1')
    assert.deepEqual(product.fixing_dates, fixings.map(f => f.date))
    const quote = await call('/quotes', { insured_tons: tons, mode: 'mock' })
    assert.equal(quote.premium, tons * 60)
    assert.equal(quote.planned_tons, 100)
    const save = () => call('/proposals', { quote_id: quote.quote_id })
    const proposal = await save()
    assert.ok(proposal.proposal_id && proposal.version === 1)
    assert.equal((await save()).proposal_id, proposal.proposal_id)
    const path = `/proposals/${proposal.proposal_id}/${proposal.version}`
    const body = { mode: tons === 100 ? 'draft' : 'timeout' }
    await call(path + '/handoff', body, [400, 409, 422])
    await call(path + '/intent', { customer_ref: customers[0].customer_ref })
    const send = () => call(path + '/handoff', body)
    const [first, duplicate] = await Promise.all([send(), send()])
    assert.ok(first.handoff_id)
    assert.equal(first.handoff_id, duplicate.handoff_id)
    assert.equal(first.status, tons === 100 ? 'draft' : 'pending')
    assert.ok(!first.acceptance_no && !first.policy_no)
    const record = '/handoffs/' + first.handoff_id
    let settled
    for (const status of ['accepted', 'issued', 'settled']) {
      settled = await call(record + '/query', {})
      assert.equal(settled.status, status)
      assert.equal(settled.proposal_id, proposal.proposal_id)
      assert.equal(settled.version, proposal.version)
      assert.equal(settled.quote_id, quote.quote_id)
      assert.equal((await call(record)).status, status)
    }
    const evidence = settled.evidence
    assert.equal(evidence.source, 'mock_core')
    assert.equal(evidence.ticker, 'C2701')
    assert.equal(evidence.price_field, 'settlePrice')
    assert.deepEqual(evidence.fixings.map(({ date, price }) => ({ date, price })), fixings)
    assert.equal(evidence.mean_price, mean(fixings))
    assert.equal(evidence.insured_tons, tons)
    assert.equal(evidence.rule_amount, payout(mean(fixings), tons))
    assert.ok(evidence.assessed_amount > 0 && evidence.approved_amount > 0)
    if (evidence.assessed_amount !== evidence.rule_amount) assert.ok(evidence.assessment_reason)
    assert.ok(evidence.fund_no && evidence.verified)
    assert.ok(evidence.receipt_id && evidence.funds.length)
    assert.equal(new Set(evidence.funds.map(f => f.fund_no)).size, evidence.funds.length)
    assert.equal(evidence.funds.reduce((sum, f) => sum + Math.round(f.amount * 100), 0),
      Math.round(evidence.paid_amount * 100))
    assert.equal(evidence.paid_amount, evidence.approved_amount)
    const repeated = await call(record + '/query', {})
    assert.deepEqual(repeated.receipts.map(r => r.receipt_id), settled.receipts.map(r => r.receipt_id))
    assert.equal(repeated.evidence.paid_amount, evidence.paid_amount)
    assert.equal(repeated.evidence.fund_no, evidence.fund_no)
  })
}

test('试算和过期报价不可转交，客户引用按授权核对', isolated, async t => {
  const call = await employee(t, 'sales')
  const { customers } = await call('/workspace')
  await call('/research/datasets', {}, [403])
  await call('/quotes', { insured_tons: 75 }, [422])
  for (const planned_tons of [99, 100.5, 1000001, '100']) {
    await call('/quotes', { insured_tons: 100, planned_tons }, [422])
  }
  for (const mode of ['trial', 'expired']) {
    const { quote_id } = await call('/quotes', { insured_tons: 50, mode })
    const plan = await call('/proposals', { quote_id })
    const path = `/proposals/${plan.proposal_id}/${plan.version}`
    await call(path + '/intent', { customer_ref: 'UNLISTED' }, [403])
    await call(path + '/intent', { customer_ref: customers[0].customer_ref })
    await call(path + '/handoff', { mode: 'draft' }, [409])
    const stored = (await call('/workspace')).proposals.find(p => p.proposal_id === plan.proposal_id)
    assert.ok(stored.intent && !stored.handoff_id)
  }
})

test('补件、仅跳转和最终报价变化按原流水查单', isolated, async t => {
  const call = await employee(t, 'sales')
  const { customers } = await call('/workspace')
  for (const [mode, initial, next] of [['supplement', 'supplement', 'accepted'],
    ['redirect', 'transferred', 'transferred'], ['difference', 'quote_changed', 'quote_changed']]) {
    const { quote_id } = await call('/quotes', { insured_tons: 50 })
    const plan = await call('/proposals', { quote_id })
    const path = `/proposals/${plan.proposal_id}/${plan.version}`
    await call(path + '/intent', { customer_ref: customers[0].customer_ref })
    const result = await call(path + '/handoff', { mode })
    assert.equal(result.status, initial)
    assert.ok(!result.acceptance_no && !result.policy_no)
    const checked = await call('/handoffs/' + result.handoff_id + '/query', {})
    assert.equal(checked.status, next)
    assert.equal(checked.handoff_id, result.handoff_id)
    if (next !== 'accepted') assert.ok(!checked.acceptance_no && !checked.policy_no)
    const revision = await call('/quotes', { insured_tons: 100 })
    await call('/proposals', { proposal_id: plan.proposal_id, expected_version: plan.version,
      quote_id: revision.quote_id }, [409])
  }
})

// v261220 reference case. Keep the model's C2501 closing price separate from contractual C2701 fixings.
const pricingInput = {
  instrument_id: 'corn', strike_price: 2198, quantity: 100,
  observation_days: 5, expense_rate: 0.10, risk_free_rate: 0.02,
}
function near(actual, expected) {
  assert.ok(Number.isFinite(actual) && Math.abs(actual - expected) < 1e-7, `${actual} vs ${expected}`)
}

// MySQL JSON can round-trip the least significant binary digits differently.
function checkStoredResult(actual, expected) {
  if (typeof expected === 'number') {
    assert.ok(Number.isFinite(actual))
    assert.ok(Math.abs(actual - expected) <= 4 * Number.EPSILON * Math.abs(expected))
  } else if (expected !== null && typeof expected === 'object') {
    assert.equal(Array.isArray(actual), Array.isArray(expected))
    assert.deepEqual(Object.keys(actual).sort(), Object.keys(expected).sort())
    for (const key of Object.keys(expected)) checkStoredResult(actual[key], expected[key])
  } else assert.equal(actual, expected)
}

test('定价服务：复算两种路径赔款、贴现和整单保费，核对只读历史', isolated, async t => {
  const call = await employee(t, 'research')
  const health = await call('/pricing/health')
  assert.equal(health.version, 'v1')
  const { instruments, model } = await call('/pricing/instruments')
  assert.equal(health.instruments, instruments.length)
  assert.deepEqual(model, { paths: 50000, seed: 42, trading_days: 252 })
  assert.ok(instruments.every(item => !('source' in item)))
  const market = await call('/pricing/markets/corn')
  assert.equal(market.symbol, 'C2501')
  assert.equal(market.unit, '吨')
  assert.equal(market.initial_price, 2198)
  assert.equal(market.as_of, '2024-10-18')
  assert.equal(market.volatility, 0.2)
  const report = await call('/pricing/quotes', pricingInput)
  assert.ok(report.report_id && report.calculated_at && report.elapsed_ms >= 0)
  assert.equal(report.model_version, 'v261220')
  assert.deepEqual(report.input, pricingInput)
  assert.deepEqual(report.model, model)
  assert.deepEqual(report.market, market)
  const { a, b, examples, band, term_years, discount_factor, sum_insured } = report.result
  assert.equal(sum_insured, 219800)
  near(term_years, 5 / 252)
  near(discount_factor, Math.exp(-0.02 * term_years))
  near(a.premium, 1824.2942888779965)
  near(b.premium, 2062.9486604675208)
  near(a.payout_probability, 0.50392)
  near(b.payout_probability, 0.75726)
  for (const plan of [a, b]) {
    near(plan.pure_premium, plan.mean_payout * discount_factor)
    near(plan.premium, plan.pure_premium / 0.9)
    near(plan.premium_rate, plan.premium / sum_insured)
  }
  assert.equal(band.length, 6)
  assert.deepEqual(band[0], { day: 0, low: 2198, median: 2198, high: 2198 })
  assert.ok(band.every((p, day) => p.day === day && p.low <= p.median && p.median <= p.high))
  assert.equal(examples.length, 8)
  for (const { prices, payout_a, payout_b } of examples) {
    assert.equal(prices.length, 6)
    assert.equal(prices[0], 2198)
    const gaps = prices.slice(1).map(price => 2198 - price)
    near(payout_a, Math.max(0, gaps.reduce((s, n) => s + n, 0) / 5) * 100)
    near(payout_b, gaps.reduce((s, n) => s + Math.max(0, n), 0) / 5 * 100)
  }
  const path = '/pricing/reports/' + encodeURIComponent(report.report_id)
  const stored = await call(path)
  checkStoredResult(stored.result, report.result)
  assert.deepEqual(stored.input, report.input)
  assert.equal(stored.calculated_at, report.calculated_at)
  assert.ok((await call('/pricing/reports')).items.some(r => r.report_id === report.report_id))
  assert.ok(!(await call('/research/reports')).items.some(r => r.id === report.report_id))
  const sales = await employee(t, 'sales')
  await sales(path, undefined, [403])
  const quote = await sales('/quotes', { insured_tons: 100 })
  assert.equal(quote.premium, 6000)
  await sales('/proposals', { quote_id: quote.quote_id, report_id: report.report_id }, [404, 409, 422])
  const replay = await sales('/replay')
  assert.equal(replay.mean_price, 2196.6)
  assert.equal(replay.rows.find(row => row.insured_tons === 100).payout, 20340)
})

test('定价服务：员工授权、标的、只读参数与边界值', isolated, async t => {
  const research = await employee(t, 'research')
  const sales = await employee(t, 'sales')
  const other = await employee(t, 'other')
  const project = (await research('/session')).user.project_ids[0]
  for (const path of ['/pricing/health', '/pricing/instruments', '/pricing/markets/corn', '/pricing/reports']) {
    await request(path, { allowed: [401] })
    await sales(path, undefined, [403])
    await other(path + '?project_id=' + encodeURIComponent(project), undefined, [403])
  }
  await sales('/pricing/quotes', pricingInput, [403])
  await research('/pricing/markets/unknown', undefined, [404])
  for (const extra of [{ seed: 1 }, { paths: 10 }, { volatility: 0.1 }, { initial_price: 2000 },
    { trading_days: 250 }, { planned_tons: 100 }, { quantity: '100' }, { expense_rate: 10 },
    { observation_days: 0 }, { strike_price: 2198.001 }, { risk_free_rate: -0.11 }]) {
    await research('/pricing/quotes', { ...pricingInput, ...extra }, [400, 422])
  }
  const one = await research('/pricing/quotes', { ...pricingInput, observation_days: 1,
    quantity: 50, expense_rate: 0, risk_free_rate: 0, strike_price: 3200 })
  const { result } = one
  near(result.a.premium, result.b.premium)
  near(result.a.premium, result.a.mean_payout)
  assert.ok(result.a.premium > 600 * 50, 'C2701 合同上限不能套用到 C2501 研究模型')
})

test('试点两腿独立复算，变费率、价差拦截和产品岗退回', isolated, t => verifyPilotPricing(t, employee))
test('试点产品两岗分离、销售复用、换档改量、查单与撤回', isolated,
  t => verifyPilotLifecycle(t, employee, fixings))
