import assert from 'node:assert/strict'
import { createHash, randomBytes } from 'node:crypto'
import test from 'node:test'
import { compare, employee, id, planPath, pricing, product, proposal, publication, quote, request, terms } from './v8-support.mjs'
import { fixture, isolatedScenario } from './v8-fixtures.mjs'

test('旧门户签发且尚未过期的会话无法恢复或读取工作区', async () => {
  const token = randomBytes(32).toString('base64url')
  await fixture('legacy-session', createHash('sha256').update(token).digest('hex'))
  await request('/session', { token, status: 401 })
  await request('/workspace', { token, status: 401 })
})

test('05 来源已发布但平台尚未取得时的北京时间边界', async t => {
  await isolatedScenario(t)
  await fixture('late-sample')
  const { call } = await employee(t)
  const query = (availability_mode, as_of = '2026-10-16T18:00:00+08:00') =>
    call('/data/query', { series_id: 'market.c2701.settlePrice', start_date: '2026-10-16',
      end_date: '2026-10-16', as_of, availability_mode })
  const published = (await query('source_published')).observations
  assert.equal(published.length, 1)
  assert.equal(published[0].value, 2207)
  assert.deepEqual((await query('platform_available')).observations, [])
  assert.equal((await query('platform_available','2026-10-17T09:00:00+08:00')).observations[0].value, 2207)
})

test('08–09 发布、询价、跨项目授权及目录交集', async t => {
  await isolatedScenario(t)
  const { call, user } = await employee(t)
  const { bases } = await call('/workspace')
  const [low, mid, high] = [2200,2250,2300].map(k => product(bases, k))
  const ids = [low.basis_id, mid.basis_id]
  const input = compare(ids)
  const group = await call(pricing + '/compare', input)
  const pub = pricing + '/' + group.evaluation_id + '/publish'
  const draft = publication(ids)
  const saved = await call(pub, draft)
  const direct = await quote(call, mid)
  const plan = await call('/proposals', proposal(direct))
  const research = await employee(t, 'reviewer')
  assert.ok(research.user.actions.includes('research') && !research.user.actions.includes('sales'))
  const own = await research.call(pricing + '/compare', input)
  await research.call(pricing + '/' + own.evaluation_id + '/publish', draft, 403)
  await research.call('/quotes', { ...terms(mid), request_id: id() }, 403)
  await research.call('/workspace', undefined, 403)
  const sales = await employee(t, 'sales')
  assert.ok(!sales.user.actions.includes('research') && sales.user.actions.includes('sales'))
  await sales.call(pricing + '/' + own.evaluation_id, undefined, 403)
  await sales.call('/research/reports', undefined, 403)
  assert.equal((await quote(sales.call, mid)).premium, 6000)
  const selections = async () => (await sales.call('/pricing/selections')).items
  const found = async () => (await selections()).find(s => s.selection_id === saved.selection_id)
  assert.ok(!(await selections()).some(s => s.evaluation_id === own.evaluation_id))
  assert.deepEqual((await found()).basis_ids, ids)
  await fixture('hide-mid')
  assert.deepEqual((await found()).basis_ids, [low.basis_id])
  assert.ok((await sales.call('/bases')).items.some(b => b.basis_id === high.basis_id))
  await sales.call('/quotes', { ...terms(mid), request_id: id() }, 409)
  const other = await employee(t, 'other')
  assert.ok(!other.user.project_ids.includes(user.project_ids[0]))
  await other.call(planPath(plan) + '?project_id=' + encodeURIComponent(user.project_ids[0]), undefined, 403)
})

test('10 部分回价只使用本档价格，试算不交接', async t => {
  await isolatedScenario(t)
  await fixture('partial-rate')
  const { call } = await employee(t)
  const { bases, customers } = await call('/workspace')
  const a = await quote(call, product(bases, 2200))
  const b = await quote(call, product(bases, 2250))
  assert.equal(a.status, 'trial')
  assert.ok(!a.official_quote_id)
  assert.equal(b.status, 'quoted')
  assert.ok(b.official_quote_id)
  assert.equal(b.trial_premium, 6000)
  assert.equal(b.premium, 6100)
  const input = proposal(a, [a,b])
  const comparison = await call('/compare', input.comparison)
  const low = comparison.rows.find(row => row.basis_id === a.basis_id)
  const mid = comparison.rows.find(row => row.basis_id === b.basis_id)
  assert.equal(low.premium, 2500)
  assert.equal(mid.premium, 6100)
  assert.equal(mid.premium_difference, null)
  const saved = await call('/proposals', input)
  const p = planPath(saved)
  await call(p + '/intent', { request_id: id(), customer_ref: customers[0].customer_ref }, [200,409])
  await call(p + '/handoff', { request_id: id() }, 409)
  await fixture('restore-rates')
  assert.deepEqual((await call(p)).comparison, saved.comparison)
})

test('12 两笔有效报价同价异责，错传完整报价行仍被拒绝', async t => {
  await isolatedScenario(t)
  await fixture('add-high')
  const { call } = await employee(t)
  const { bases } = await call('/workspace')
  const a = await quote(call, product(bases, 2250), 50)
  const b = await quote(call, product(bases, 2400), 50)
  assert.equal(a.premium, 3000)
  assert.equal(a.premium, b.premium)
  assert.notEqual(a.quote_id, b.quote_id)
  const advice_request = { insured_tons: 50, preference: 'economy' }
  const rank = async quotes => (await call('/compare', { ...proposal(a, quotes).comparison, advice_request })).advice
  const tie = await rank([a,b])
  assert.equal(tie.status, 'tied')
  assert.deepEqual([tie.recommended_basis_id, tie.alternative_basis_id], [null,null])
  assert.deepEqual(tie.rows.map(r => r.tied), [true,true])
  const cheapest = await quote(call, product(bases, 2200), 50)
  const second = await rank([a,cheapest,b])
  assert.deepEqual([second.recommended_basis_id, second.alternative_basis_id], [cheapest.basis_id,null])
  const before = (await call('/workspace')).proposals.length
  const original = proposal(a)
  await call('/proposals', { ...original, quote_id: b.quote_id }, 409)
  await call('/proposals', { ...proposal(b), selected: original.selected }, 409)
  assert.equal((await call('/workspace')).proposals.length, before)
  const saved = await call('/proposals', original)
  assert.equal(saved.quote.quote_id, a.quote_id)
})

test('15–16 补件事件、重放、迟到、仅进度与分批送达的资金', async t => {
  await isolatedScenario(t)
  await fixture('timeout')
  const { call } = await employee(t)
  const { bases, customers } = await call('/workspace')
  const plan = await call('/proposals', proposal(await quote(call, product(bases, 2250), 50)))
  const p = planPath(plan)
  await call(p + '/intent', { request_id: id(), customer_ref: customers[0].customer_ref })
  const h = await call(p + '/handoff', { request_id: id() })
  const path = '/handoffs/' + h.handoff_id
  const query = () => call(path + '/query', {})
  const send = async event => {
    await fixture('send', h.handoff_id, event)
    return query()
  }
  assert.equal(h.status, 'pending')
  assert.equal((await query()).status, 'pending')
  assert.equal((await query()).status, 'pending')
  await send('supplement1')
  const both = await send('supplement2')
  const supplements = both.receipts.filter(r => r.status === 'supplement')
  assert.equal(supplements.length, 2)
  assert.notEqual(supplements[0].event_id, supplements[1].event_id)
  assert.deepEqual((await send('supplement2')).receipts, both.receipts)
  for (const status of ['accepted', 'issued']) assert.equal((await send(status)).status, status)
  const progress = await send('progress')
  assert.equal(progress.status, 'settled')
  assert.equal(progress.evidence, null)
  const four = await send('four')
  assert.ok(four.evidence?.rule_amount == null)
  const five = (await send('five')).evidence
  assert.equal(five.mean_price, 2196.6)
  assert.equal(five.rule_amount, 2670)
  assert.ok(five.assessed_amount == null && five.approved_amount == null && five.paid_amount == null)
  assert.equal((await send('assessment')).evidence.assessed_amount, 2670)
  assert.equal((await send('approval')).evidence.approved_amount, 2670)
  const partial = (await send('partial')).evidence
  assert.ok(partial.paid_amount > 0 && partial.paid_amount < 2670)
  const paid = await send('paid')
  assert.equal(paid.evidence.paid_amount, 2670)
  assert.equal(paid.evidence.funds.reduce((sum, fund) => sum + fund.amount, 0), 2670)
  assert.ok(paid.evidence.verified)
  for (const event of ['repeat','wrong','conflict','late']) {
    const current = await send(event)
    assert.equal(current.status, 'settled')
    assert.equal(current.evidence.paid_amount, 2670)
    assert.deepEqual(current.evidence.funds, paid.evidence.funds)
  }
})

test('06 实值缺失仍可预测，补齐后验证不覆盖报告', async t => {
  await isolatedScenario(t)
  await fixture('no-future')
  const { call } = await employee(t)
  const dataset = await call('/research/datasets', { ticker: 'C2701', cutoff: '2026-10-16' })
  const run = await call('/research/runs', { dataset_id: dataset.id, settings: { model_id: 'ridge' } })
  assert.ok(Number.isFinite(run.prediction) && run.actual == null && run.fixings == null)
  const report = await call('/research/reports', {
    name: '五日观察期前预测', conclusion: '观察期届满后独立验证。', run_id: run.id,
  })
  const history = '/research/reports/' + report.id
  const snapshot = await call(history)
  const replay = '/research/runs/' + run.id + '/replay'
  await call(replay, {}, 409)
  await fixture('restore-market')
  const verified = await call(replay, {})
  assert.equal(verified.actual, 2196.6)
  assert.equal((await call(replay, {})).id, verified.id)
  assert.deepEqual(await call(history), snapshot)
})

test('13 报价期满与目录撤回不改写已保存的情景', async t => {
  await isolatedScenario(t)
  const { call } = await employee(t)
  const { bases, customers } = await call('/workspace')
  const mid = product(bases, 2250)
  const low = product(bases, 2200)
  const create = async () => {
    const selected = await quote(call, mid)
    const other = await quote(call, low)
    const plan = await call('/proposals', proposal(selected, [other, selected]))
    await call(planPath(plan) + '/intent', { request_id: id(), customer_ref: customers[0].customer_ref })
    return plan
  }
  const expired = await create()
  const withdrawn = await create()
  const transfer = p => call(planPath(p) + '/handoff', { request_id: id() }, 409)
  await fixture('expired-quote', expired.quote.quote_id)
  await transfer(expired)
  const stored = await call(planPath(expired))
  assert.equal(stored.quote.expired, true)
  assert.equal(stored.quote.premium, 6000)
  await fixture('hide-mid')
  await transfer(withdrawn)
  const archived = await call(planPath(withdrawn))
  assert.equal(archived.available, false)
  assert.deepEqual(archived.comparison, withdrawn.comparison)
  assert.ok(!archived.handoff_id)
})
