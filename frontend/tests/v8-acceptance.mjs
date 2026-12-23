import assert from 'node:assert/strict'
import test from 'node:test'
import { compare, credentials, employee, id, planPath, pricing, product, proposal, publication, quote, request, round, terms } from './v8-support.mjs'

test('09 匿名访问、跨项目操作和退出后的会话被拒绝', async t => {
  for (const path of ['/session', '/workspace', '/pricing/selections', '/research/reports']) {
    await request(path, { status: 401 })
  }
  await request('/session', { body: {}, status: 422 })
  assert.equal((await request('/session/portal')).available, false)
  await request('/session/portal', { body: {}, status: 401 })
  const account = credentials()
  const invalid = await request('/session', { body: { ...account, employee_id: 'EMP-002' }, status: 422 })
  assert.ok(!Object.values(account).some(value => JSON.stringify(invalid).includes(value)))
  await request('/session?unexpected=true', { body: account, status: 422 })
  const { call, user, logout } = await employee(t)
  assert.ok(user.actions.includes('research') && user.actions.includes('sales'))
  for (const path of ['/workspace', '/bases', '/pricing/selections', '/decision/dashboard', '/research/reports']) {
    await call(path + '?project_id=outside-project', undefined, 403)
  }
  await logout()
  await call('/workspace', undefined, 401)
})

test('06 冻结样本上的预测与事后验证分开保存', async t => {
  const { call } = await employee(t)
  const dataset = await call('/research/datasets', { ticker: 'C2701', cutoff: '2026-10-16' })
  const runs = []
  for (const factors of [['level','change','gap'], ['level','change','gap','risk']]) {
    const settings = { model_id: 'ridge', factors, window: 5, folds: 8, alpha: 1 }
    const run = await call('/research/runs', { dataset_id: dataset.id, settings })
    assert.deepEqual(run.settings, settings)
    assert.ok(Number.isFinite(run.prediction))
    assert.equal(run.validation.length, 8)
    assert.ok(run.validation.every(fold => fold.end <= '2026-10-16'))
    const report = await call('/research/reports', {
      name: '五日均价预测', conclusion: '供同一历史窗口内比较。', run_id: run.id,
    })
    assert.equal(report.share_scope, 'private')
    assert.equal(report.prediction, run.prediction)
    assert.equal(report.run_id, run.id)
    for (const record of [report, run]) {
      assert.ok(record.actual == null && record.fixings == null)
    }
    const saved = '/research/reports/' + report.id
    const before = await call(saved)
    const validation = await call('/research/runs/' + run.id + '/replay', {})
    assert.equal(validation.actual, 2196.6)
    assert.ok(validation.id)
    assert.deepEqual(await call(saved), before)
    runs.push(run)
  }
  assert.notEqual(runs[0].id, runs[1].id)
  assert.notEqual(runs[0].prediction, runs[1].prediction)
  assert.deepEqual(runs[0].metrics.baseline, runs[1].metrics.baseline)
  assert.notEqual(runs[0].metrics.model.mae, runs[1].metrics.model.mae)
})

const near = (actual, expected) => assert.ok(Number.isFinite(actual) && Math.abs(actual - expected) < 1e-7,
  String(actual) + ' vs ' + expected)

async function verifyReference(call, group, row) {
  const [high, low] = await Promise.all([row.report_id, row.lower_report_id].map(key =>
    call('/pricing/reports/' + encodeURIComponent(key))))
  assert.notEqual(high.report_id, low.report_id)
  const strike = row.guarantee_price
  assert.deepEqual(high.input, { instrument_id: 'corn_c2701', strike_price: strike, quantity: 100,
    observation_days: 5, risk_free_rate: 0.02, expense_rate: group.expense_rate })
  assert.deepEqual(low.input, { ...high.input, strike_price: strike - 600 })
  assert.deepEqual(low.market, high.market)
  assert.equal(high.market.initial_price, 2207)
  assert.equal(high.market.volatility, 0.2)
  assert.equal(high.market.as_of, '2026-10-16')
  assert.equal(high.market.symbol, 'C2701')
  assert.deepEqual(high.model, { paths: 50000, seed: 42, trading_days: 252 })
  assert.deepEqual(low.model, high.model)
  assert.equal(low.model_version, high.model_version)
  assert.equal(high.result.examples.length, 8)
  for (const [i, sample] of high.result.examples.entries()) {
    const other = low.result.examples[i]
    assert.deepEqual(sample.prices, other.prices)
    assert.equal(sample.prices.length, 6)
    const average = sample.prices.slice(1).reduce((a,b) => a+b, 0) / 5
    near(sample.payout_a - other.payout_a, Math.min(Math.max(strike - average, 0), 600) * 100)
  }
  const pure = (high.result.a.mean_payout - low.result.a.mean_payout) * Math.exp(-0.02 * 5 / 252)
  near(row.reference_pure_premium, pure)
  near(row.reference_premium, high.result.a.premium - low.result.a.premium)
  near(row.reference_premium, pure / (1 - group.expense_rate))
  near(row.pure_per_ton, pure / 100)
  near(row.reference_per_ton, row.reference_premium / 100)
  near(row.difference_per_ton, row.premium_per_ton - row.reference_per_ton)
}

test('07–08 两腿同路径复算、增量、敏感性及发布最小字段', async t => {
  const { call } = await employee(t)
  const { bases } = await call('/workspace')
  const [low, mid, high] = [2200,2250,2300].map(k => product(bases, k))
  const original = await quote(call, mid)
  const ids = [low.basis_id, mid.basis_id]
  const body = compare([...ids, high.basis_id])
  const headers = { 'Idempotency-Key': id() }
  const path = pricing + '/compare'
  const group = await call(path, body, 200, headers)
  assert.equal(group.items.length, 3)
  assert.equal((await call(path, body, 200, headers)).evaluation_id, group.evaluation_id)
  await call(path, compare(ids), 409, headers)
  for (const row of group.items) await verifyReference(call, group, row)
  const delta = group.increments.find(d => d.from_basis_id === ids[0] && d.to_basis_id === ids[1])
  assert.deepEqual([round(delta.reference_premium), delta.catalog_premium, round(delta.excess)], [3676.40, 3500, 176.40])
  const normal = group.items.find(row => row.basis_id === ids[1])
  const variant = await call(path, compare([ids[1]], 0.30))
  const changed = variant.items[0]
  await verifyReference(call, variant, changed)
  near(normal.pure_per_ton, changed.pure_per_ton)
  assert.deepEqual([normal, changed].map(row => round(row.reference_per_ton)), [51.42,66.12])
  assert.deepEqual([original.premium, (await quote(call, mid)).premium], [6000,6000])
  const list = async () => (await call('/pricing/selections')).items.filter(row => row.evaluation_id === group.evaluation_id)
  assert.deepEqual(await list(), [])
  const pub = pricing + '/' + group.evaluation_id + '/publish'
  const selection = await call(pub, { ...publication(ids), sensitivity_id: variant.evaluation_id })
  const [brief] = await list()
  assert.ok(brief.selection_id && brief.selection_id === selection.selection_id)
  assert.deepEqual(brief.basis_ids, ids)
  assert.equal(brief.version, 1)
  assert.equal(brief.highlight, selection.highlight)
  assert.doesNotMatch(JSON.stringify(brief), /reference|difference|reason|expense|premium|model|operator|sensitivity|report_id/)
  await call(pub, { ...publication(ids), highlight: '不覆盖旧版本。' }, 409)
})

test('11–13 价格边界、改量重询、只读回放与交接幂等', async t => {
  const { call } = await employee(t)
  const { bases, customers } = await call('/workspace')
  const mid = product(bases, 2250)
  const term = terms(mid)
  for (const invalid of [{ premium: 1 }, { insured_tons: 75 }, { planned_tons: 49 }, { basis_id: null }]) {
    await call('/quotes', { ...term, request_id: id(), ...invalid }, invalid.insured_tons || invalid.planned_tons ? 409 : 422)
  }
  const a = await quote(call, mid)
  const b = await quote(call, mid, 50)
  const request = proposal(a, [a, b])
  for (const settlement_price of [2100, 2250, 2350, 1650, 1500]) {
    for (const local_price of [1950, 2100]) {
      const result = await call('/compare', { ...request.comparison, settlement_price, local_price })
      assert.equal(result.rows.length, 3)
      for (const tons of [0, 50, 100]) {
        const row = result.rows.find(r => r.insured_tons === tons)
        const payout = Math.min(600, Math.max(2250 - settlement_price, 0)) * tons
        assert.equal(row.payout, payout)
        assert.equal(row.premium, 60 * tons)
        assert.equal(row.net, payout - row.premium)
        assert.equal(row.total, 100 * local_price + row.net)
      }
    }
  }
  const first = await call('/proposals', request)
  assert.equal(first.quote.premium, 6000)
  assert.equal((await call('/proposals', request)).proposal_id, first.proposal_id)
  await call('/proposals', { ...proposal(b), request_id: request.request_id }, 409)
  const fresh = await quote(call, mid, 50)
  const second = await call('/proposals', proposal(fresh, [fresh], first))
  assert.equal(second.version, 2)
  assert.equal(second.proposal_id, first.proposal_id)
  assert.equal(second.quote.premium, 3000)
  assert.notEqual(second.quote.quote_id, first.quote.quote_id)
  assert.deepEqual((await call(planPath(first))).comparison, first.comparison)
  const replay = await call('/replay?proposal_id=' + encodeURIComponent(second.proposal_id) + '&version=2&local_price=2100')
  assert.equal(replay.mean_price, 2196.6)
  assert.equal(replay.rows.find(r => r.insured_tons === 50).payout, 2670)
  const path = planPath(second)
  const send = { request_id: id() }
  await call(path + '/handoff', { request_id: id() }, 409)
  const customer_ref = customers[0].customer_ref
  await call(path + '/intent', { customer_ref, request_id: id() })
  const replies = await Promise.all([call(path + '/handoff', send), call(path + '/handoff', send)])
  // A concurrent retry can read the reserved ID before the channel has acknowledged dispatch.
  const handoff = replies.find(r => r.status === 'transferred')
  assert.ok(handoff)
  for (const reply of replies) {
    assert.equal(reply.handoff_id, handoff.handoff_id)
    assert.equal(reply.quote_id, fresh.quote_id)
    assert.equal(reply.version, 2)
    assert.ok(['pending', 'transferred'].includes(reply.status))
  }
  const records = (await call('/workspace')).handoffs.filter(r => r.proposal_id === second.proposal_id)
  assert.deepEqual(records.map(r => r.handoff_id), [handoff.handoff_id])
  for (let i = 0; i < 2; i++) {
    const status = await call('/handoffs/' + handoff.handoff_id + '/query', {})
    assert.equal(status.status, handoff.status)
    assert.deepEqual(status.receipts, handoff.receipts)
  }
})

test('升档净差额按同量回价计算，两端临界均价持平，区间外反向', async t => {
  const { call } = await employee(t)
  const { bases } = await call('/workspace')
  const low = await quote(call, product(bases, 2200), 50)
  const mid = await quote(call, product(bases, 2250), 50)
  const { comparison } = proposal(mid, [mid,low])
  const advice_request = { insured_tons: 50, preference: 'economy', budget: 3000 }
  for (const [settlement_price, expected] of [
    [1500,-1750], [1634.99,-0.5], [1635,0], [1635.01,0.5], [2100,750],
    [2214.99,0.5], [2215,0], [2215.01,-0.5], [2300,-1750],
  ]) {
    const data = await call('/compare', { ...comparison, settlement_price, advice_request })
    assert.equal(data.selected_basis_id, mid.basis_id)
    assert.equal(data.advice.recommended_basis_id, low.basis_id)
    assert.deepEqual(data.advice.upgrades, [{
      from_basis_id: low.basis_id, to_basis_id: mid.basis_id, premium_difference: 1750,
      payout_difference: expected + 1750, net_difference: expected, lower_price: 1635, upper_price: 2215,
    }])
  }
})

test('偏好与预算决定同量报价排序，研究授权和模型费用仅影响内部复核', async t => {
  const { call } = await employee(t)
  const { bases } = await call('/workspace')
  const [low, mid] = [2200,2250].map(k => product(bases, k))
  const ids = [low.basis_id, mid.basis_id]
  const sample = await call('/research/datasets', { ticker: 'C2701', cutoff: '2026-10-16' })
  const run = await call('/research/runs', { dataset_id: sample.id, settings: { model_id: 'ridge' } })
  const report = await call('/research/reports', {
    run_id: run.id, name: '五日均价压力情景', conclusion: '只用于同观察期内比较。',
  })
  const group = await call(pricing + '/compare', compare(ids))
  const publish = pricing + '/' + group.evaluation_id + '/publish'
  await call(publish, { ...publication(ids), use_for_advice: true }, 422)
  const unlinked = await call(publish, publication(ids))
  const privateLink = await call(publish, { ...publication(ids), expected_version: 1, research_report_id: report.id })
  const authorized = { ...publication(ids), research_report_id: report.id, use_for_advice: true }
  const linked = await call(publish, { ...authorized, expected_version: 2 })
  const releases = (await call('/pricing/selections')).items
  assert.ok(!releases.find(r => r.selection_id === unlinked.selection_id).has_forecast)
  assert.ok(!releases.find(r => r.selection_id === privateLink.selection_id).has_forecast)
  assert.equal(releases.find(r => r.selection_id === linked.selection_id).has_forecast, true)
  const a = await quote(call, low)
  const b = await quote(call, mid)
  const other = await quote(call, mid, 50)
  const form = proposal(b, [b, a, other])
  const targets = { insured_tons: 100, budget: 6000, preference: 'economy',
    area_mu: 180, expected_yield_tons: 108, locked_tons: 0, cost_per_ton: 2150 }
  const input = { ...form.comparison, selected_basis_id: null, selection_id: linked.selection_id, advice_request: targets }
  const evaluate = async (partial, options = {}) =>
    (await call('/compare', { ...input, ...partial, advice_request: { ...targets, ...options } })).advice
  const choices = r => [r.recommended_basis_id, r.alternative_basis_id]
  const noChoice = [null, null]
  const preview = await call('/compare', input)
  assert.equal(preview.selected_basis_id, null)
  const { advice } = preview
  assert.equal(advice.selection_version, 3)
  assert.equal(advice.status, 'ready')
  assert.deepEqual(choices(advice), ids)
  assert.deepEqual(advice.request, targets)
  assert.deepEqual([advice.unlocked_tons, advice.excess_tons, advice.cost_gap], [100,0,5000])
  assert.equal(advice.forecast, round(run.prediction))
  assert.equal(advice.baseline, 2208.8)
  assert.doesNotMatch(JSON.stringify(advice), /stress_drop|min_payout|forecast_stress|baseline_stress/)
  assert.equal(advice.rows.length, 2)
  for (const q of [a,b]) {
    const row = advice.rows.find(r => r.basis_id === q.basis_id)
    assert.equal(row.quote_id, q.quote_id)
    const payout = value => round(Math.min(600, Math.max(0, q.guarantee_price - value)) * 100)
    assert.equal(row.forecast_payout, payout(advice.forecast))
    assert.equal(row.baseline_payout, payout(2208.8))
    assert.equal(row.payout, payout(input.settlement_price))
    assert.equal(row.net, row.payout - q.premium)
    assert.equal(row.below_reference, q.premium < group.items.find(item => item.basis_id === q.basis_id).reference_premium)
  }
  const plain = (await call('/compare', { ...input, advice_request: { insured_tons: 100 } })).advice
  assert.equal(plain.request.preference, 'compare')
  assert.equal(plain.status, 'compared')
  assert.deepEqual(choices(plain), noChoice)
  assert.deepEqual([plain.unlocked_tons, plain.excess_tons, plain.cost_gap], [null,null,null])
  assert.ok(plain.rows.every(r => r.budget_over === null))

  // Publication controls model evidence only. Even a newer authorized release cannot expose an earlier one.
  for (const selection_id of [null, unlinked.selection_id, privateLink.selection_id]) {
    const result = await evaluate({ selection_id })
    assert.equal(result.status, 'ready')
    assert.deepEqual(choices(result), ids)
    assert.deepEqual([result.model_tons, result.forecast, result.baseline], [null,null,null])
    for (const row of result.rows) {
      assert.deepEqual([row.forecast_payout, row.baseline_payout, row.below_reference], [null,null,null])
    }
  }
  for (const rows of [input.rows.slice(1), input.rows.map(r => r.quote_id === a.quote_id ? { ...r, quote_id: null } : r)]) {
    const result = await evaluate({ rows })
    assert.equal(result.status, 'incomplete')
    assert.deepEqual(choices(result), noChoice)
  }
  const unmet = await evaluate({ selected_basis_id: b.basis_id }, { budget: 2499.99 })
  assert.equal(unmet.status, 'unmet')
  assert.deepEqual(choices(unmet), noChoice)
  for (const row of unmet.rows) assert.equal(row.budget_over, round(row.premium - 2499.99))
  assert.deepEqual(choices(await evaluate({}, { budget: 2500, preference: 'protection' })), [a.basis_id, null])
  const locked = await evaluate({ local_price: 2101 }, { locked_tons: 20 })
  assert.deepEqual([locked.unlocked_tons, locked.excess_tons, locked.cost_gap], [80,20,3920])
  assert.equal(locked.status, 'compared')
  assert.deepEqual(choices(locked), noChoice)
  assert.deepEqual(locked.rows, advice.rows)
  assert.equal((await evaluate({ local_price: 2200 })).cost_gap, 0)
  const protection = { preference: 'protection', budget: null }
  const revised = await evaluate({}, protection)
  assert.deepEqual(choices(revised), [b.basis_id, a.basis_id])
  const expensive = await call(pricing + '/compare', compare(ids, 0.30))
  const variant = await call(pricing + '/' + expensive.evaluation_id + '/publish', authorized)
  const review = await evaluate({ selection_id: variant.selection_id }, protection)
  const offers = result => ids.map(id => result.rows.find(r => r.basis_id === id))
  assert.deepEqual(offers(revised).map(r => r.below_reference), [false,false])
  assert.deepEqual(offers(review).map(r => [r.quote_id, r.premium, r.below_reference]),
    [[a.quote_id,2500,false],[b.quote_id,6000,true]])
  assert.deepEqual(choices(review), choices(revised))
  t.diagnostic(JSON.stringify({ fixedQuotes: [a.quote_id, b.quote_id], preferred: review.recommended_basis_id,
    fees: [group,expensive].map(g => [g.expense_rate, round(g.items.find(r => r.basis_id === b.basis_id).reference_per_ton)]) }))
  for (const invalid of [{ budget: -1 }, { min_payout: 0 }, { stress_drop: 100 }, { preference: 'auto' },
    { area_mu: 0 }, { locked_tons: 100.01 }, { expected_yield_tons: 99.99 }, { cost_per_ton: 1.001 },
    { recommended_basis_id: a.basis_id }]) {
    await call('/compare', { ...input, advice_request: { ...targets, ...invalid } }, 422)
  }
  const save = { ...form, comparison: { ...input, selected_basis_id: b.basis_id }, reason: '保费可接受，优先增加保障。' }
  await call('/proposals', { ...save, advice }, 422)
  await call('/proposals', { ...save, comparison: { ...save.comparison, advice_request: { ...targets, insured_tons: 50 } } }, 409)
  const plan = await call('/proposals', save)
  assert.deepEqual(plan.advice, advice)
  assert.equal(plan.quote.quote_id, b.quote_id)
  assert.equal(plan.reason, save.reason)
  assert.ok(!plan.comparison.advice)
  const replay = await call('/replay?proposal_id=' + plan.proposal_id + '&version=1&local_price=2100')
  assert.doesNotMatch(JSON.stringify(replay), /advice|below_reference|保费可接受/)
  assert.deepEqual((await call(planPath(plan))).advice, advice)
})

test('04–08 预测来源仅内部可追溯，10 月 23 日的预测不得关联 16 日估值', async t => {
  const { call } = await employee(t)
  async function predict(day) {
    const date = '2026-10-' + day
    const sample = await call('/research/datasets', { ticker: 'C2701', cutoff: date })
    assert.equal(sample.cutoff, date)
    assert.deepEqual(sample.target_dates, [3,4,5,6,7].map(offset => '2026-10-' + (day + offset)))
    const run = await call('/research/runs', { dataset_id: sample.id, settings: { model_id: 'ridge' } })
    assert.equal(run.kind, 'forecast')
    assert.ok(run.actual == null && run.fixings == null)
    if (day === 23) await call('/research/runs/' + run.id + '/replay', {}, 409)
    return call('/research/reports', { run_id: run.id, name: date + ' 五日均价', conclusion: '仅供条款窗口核对。' })
  }
  const earlier = await predict(16)
  const later = await predict(23)
  const { bases } = await call('/workspace')
  const ids = [2200,2250].map(k => product(bases,k).basis_id)
  const group = await call(pricing + '/compare', compare(ids))
  const path = pricing + '/' + group.evaluation_id
  const publish = (report, status) => call(path + '/publish', { ...publication(ids), research_report_id: report.id }, status)
  await publish(later, 409)
  assert.deepEqual((await call(path)).versions, [])
  const issued = await publish(earlier, 200)
  const original = (await call(path)).versions.find(v => v.selection_id === issued.selection_id)
  assert.equal(original.research_report_id, earlier.id)
  assert.equal(original.research_report_version, earlier.version)
  const brief = (await call('/pricing/selections')).items.find(v => v.selection_id === issued.selection_id)
  const q = await quote(call, product(bases, 2250))
  const plan = await call('/proposals', { ...proposal(q), selection_id: brief.selection_id })
  assert.equal(plan.selection_id, brief.selection_id)
  for (const view of [brief, plan.selection, (await call(planPath(plan))).selection]) {
    assert.equal(view.selection_id, issued.selection_id)
    const text = JSON.stringify(view)
    assert.doesNotMatch(text, /research_report|judgment_id|reference_|difference_|sensitivity|reason|prediction|raw|operator_id/)
    assert.ok(!text.includes(earlier.id) && !text.includes(earlier.run_id))
  }
})

test('03 同期用途结构不混入月度进口，缺期末库存不推算库存比', async t => {
  const { call } = await employee(t)
  const dashboard = await call('/decision/dashboard')
  const values = Object.fromEntries(dashboard.supply_demand.metrics.map(r => [r.id, r.value]))
  const total = values.domestic_consumption + values.exports_my
  near(values.domestic_share, values.domestic_consumption / total)
  near(values.export_share, values.exports_my / total)
  assert.equal(values.ending_stocks, null)
  assert.equal(values.stocks_to_use, null)
  const query = async series_id => (await call('/data/query', { series_id })).observations
  const annual = await query('casde.CHN.imports_my')
  const monthly = await query('trade.CHN.imports')
  const partner = await query('trade.CHN.ARG.imports')
  assert.ok(annual.length && monthly.length && partner.length)
  assert.notEqual(annual[0].period_type, monthly[0].period_type)
  assert.ok(annual.every(row => row.marketing_year))
  assert.ok(partner.every(row => row.partner_code === 'ARG'))
  assert.ok(monthly.every(row => row.partner_code !== 'ARG'))
  assert.equal(new Set(monthly.map(row => row.date)).size, monthly.length)
})
