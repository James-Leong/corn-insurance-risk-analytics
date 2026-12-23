import assert from 'node:assert/strict'

// Check both independent model reports. The sample paths use day 0 for display only.
const tiers = [
  { strike: 2200, unit: 25, reference: 14.6603275164 },
  { strike: 2250, unit: 60, reference: 51.4243076968 },
  { strike: 2300, unit: 80, reference: 103.5388161791 },
]
const dates = [19, 20, 21, 22, 23].map(day => '2026-10-' + day)
const input = { instrument_id: 'corn_c2701', strike_price: 2250, quantity: 100,
  observation_days: 5, expense_rate: 0.1, risk_free_rate: 0.02 }
const evaluations = '/pricing/evaluations'
const opinion = { reason: '核对合同五日结算均价及封顶责任，按同档保司单价评估。' }
const approve = { decision: 'approve', reason: '已复核责任、采价窗口与同档费差。' }
const path = item => evaluations + '/' + encodeURIComponent(item.evaluation_id)
const cents = value => Math.round(value * 100)
const close = (actual, expected) => {
  assert.ok(Number.isFinite(actual) && Math.abs(actual - expected) < 1e-7, `${actual} vs ${expected}`)
}

async function checkLegs(call, item, conditions) {
  const { strike_price: strike, quantity, expense_rate, risk_free_rate } = conditions
  const [upper, lower] = await Promise.all([item.report_id, item.lower_report_id].map(id =>
    call('/pricing/reports/' + encodeURIComponent(id))))
  assert.notEqual(upper.report_id, lower.report_id)
  assert.deepEqual(upper.input, conditions)
  assert.deepEqual(lower.input, { ...conditions, strike_price: strike - 600 })
  assert.deepEqual(upper.market, lower.market)
  assert.deepEqual(upper.market, item.market)
  assert.equal(upper.market.as_of, '2026-10-16')
  assert.equal(upper.market.symbol, 'C2701')
  assert.equal(upper.market.initial_price, 2207)
  assert.equal(upper.market.volatility, 0.2)
  assert.deepEqual(upper.model, { paths: 50000, seed: 42, trading_days: 252 })
  assert.deepEqual(upper.model, lower.model)
  assert.equal(upper.model_version, lower.model_version)
  assert.equal(upper.result.examples.length, 8)
  for (const [i, sample] of upper.result.examples.entries()) {
    const other = lower.result.examples[i]
    assert.deepEqual(sample.prices, other.prices)
    assert.equal(sample.prices.length, 6)
    const mean = sample.prices.slice(1).reduce((sum, x) => sum + x, 0) / 5
    close(sample.payout_a - other.payout_a, Math.min(600, Math.max(0, strike - mean)) * quantity)
  }
  const hi = upper.result.a
  const lo = lower.result.a
  const pure = (hi.mean_payout - lo.mean_payout) * Math.exp(-risk_free_rate * 5 / 252)
  const reference = pure / (1 - expense_rate)
  close(item.upper_premium, hi.premium)
  close(item.lower_premium, lo.premium)
  close(item.upper_pure_premium, hi.pure_premium)
  close(item.lower_pure_premium, lo.pure_premium)
  close(item.reference_premium, hi.premium - lo.premium)
  close(item.reference_premium, reference)
  close(item.reference_pure_premium, pure)
  close(item.pure_per_ton, pure / quantity)
  close(item.reference_per_ton, reference / quantity)
  close(item.difference_per_ton, item.premium_per_ton - reference / quantity)
  assert.equal(item.eligible, item.difference_per_ton >= 0)
}

export async function verifyPilotPricing(t, employee) {
  const research = await employee(t, 'research')
  const sales = await employee(t, 'sales')
  const product = await employee(t, 'product')
  const catalog = await research('/pricing/product')
  assert.equal(catalog.product_version, 'PILOT-2026.1')
  assert.equal(catalog.ticker, 'C2701')
  assert.equal(catalog.price_field, 'settlePrice')
  assert.equal(catalog.deductible_per_ton, 0)
  assert.equal(catalog.payout_cap_per_ton, 600)
  assert.deepEqual(catalog.fixing_dates, dates)
  assert.deepEqual(catalog.tons_options, [50, 100])
  await sales(evaluations + '/compare', {}, [403])
  await sales(evaluations, undefined, [403])
  const { items } = await research(evaluations + '/compare', {})
  assert.equal(items.length, 3)
  for (const { strike, unit, reference } of tiers) {
    const item = items.find(e => e.guarantee_price === strike)
    assert.equal(item.status, 'evaluated')
    assert.equal(item.premium_per_ton, unit)
    assert.equal(item.lower_strike, strike - 600)
    assert.ok(!item.basis_id)
    await checkLegs(research, item, { ...input, strike_price: strike })
    close(item.reference_per_ton, reference)
    await sales('/quotes', { insured_tons: 50, basis_id: item.evaluation_id }, [404, 409, 422])
  }
  const byStrike = strike => items.find(e => e.guarantee_price === strike)
  const expensive = byStrike(2300)
  const blocked = await research(path(expensive) + '/submit', opinion)
  assert.equal(blocked.status, 'review_required')
  assert.ok(blocked.decision_reason && !blocked.basis_id)
  await product(path(expensive) + '/review', approve, [409])
  const expensiveFees = { ...input, expense_rate: 0.30 }
  const high = await research('/pricing/quotes', expensiveFees)
  const reassessed = await research(evaluations, { report_id: high.report_id })
  await checkLegs(research, reassessed, expensiveFees)
  close(reassessed.pure_per_ton, byStrike(2250).pure_per_ton)
  close(reassessed.reference_per_ton, 66.1169670387)
  assert.equal(reassessed.eligible, false)
  const changed = await research(path(reassessed) + '/submit', opinion)
  assert.equal(changed.status, 'review_required')
  assert.ok(!changed.basis_id)
  const pending = await research(path(byStrike(2250)) + '/submit', opinion)
  assert.equal(pending.status, 'pending_review')
  assert.ok(!pending.basis_id)
  const returned = await product(path(pending) + '/review', {
    decision: 'return', reason: '需补充波动率假设和适用范围说明。',
  })
  assert.equal(returned.status, 'review_required')
  assert.ok(!returned.basis_id)
  await sales('/quotes', { insured_tons: 50, basis_id: returned.evaluation_id }, [404])
  assert.equal((await research(path(returned) + '/usage')).available, false)
  await product(path(pending) + '/review', approve, [409])
  for (const instrument_id of ['corn', 'soybean']) {
    const report = await research('/pricing/quotes', { ...input, instrument_id })
    await research(evaluations, { report_id: report.report_id }, [409, 422])
  }
}

const planPath = p => '/proposals/' + p.proposal_id + '/' + p.version
const update = p => ({ proposal_id: p.proposal_id, expected_version: p.version })
const withdrawal = { reason: '结束本次隔离联调版本，保留历史单据。' }

async function release(staff, product, sales, strike) {
  const upper = await staff('/pricing/quotes', { ...input, strike_price: strike })
  const item = await staff(evaluations, { report_id: upper.report_id })
  const url = path(item)
  const pending = await staff(url + '/submit', opinion)
  assert.equal(pending.status, 'pending_review')
  assert.ok(!pending.basis_id)
  await staff(url + '/review', approve, [403])
  await sales(url + '/review', approve, [403])
  await sales('/quotes', { insured_tons: 50, basis_id: item.evaluation_id }, [404])
  const review = () => product(url + '/review', approve)
  const [adopted, repeated] = await Promise.all([review(), review()])
  assert.deepEqual(repeated, adopted)
  assert.equal(adopted.status, 'adopted')
  assert.ok(adopted.basis_id && adopted.receipt_id && adopted.basis_id !== adopted.receipt_id)
  assert.equal(adopted.reviewed_by, (await product('/session')).user.id)
  assert.equal(adopted.submitted_by, (await staff('/session')).user.id)
  assert.notEqual(adopted.reviewed_by, adopted.submitted_by)
  assert.equal(Date.parse(adopted.expires_at) - Date.parse(adopted.adopted_at), 30 * 86400000)
  assert.deepEqual(await product(url + '/review', approve), adopted)
  await product(url + '/review', { ...approve, reason: '覆盖原意见' }, [409])
  return adopted
}

function checkSalesView(basis, adopted) {
  assert.equal(basis.basis_id, adopted.basis_id)
  assert.equal(basis.receipt_id, adopted.receipt_id)
  assert.equal(basis.guarantee_price, adopted.guarantee_price)
  assert.equal(basis.premium_per_ton, adopted.premium_per_ton)
  assert.deepEqual(basis.product.fixing_dates, dates)
  assert.equal(basis.product.product_version, 'PILOT-2026.1')
  assert.doesNotMatch(JSON.stringify(basis),
    /reference_|difference_per_ton|pure_per_ton|operator_id|submitted_by|reviewed_by|reason|evaluation_id|report_id|model|expense_rate/)
}

export async function verifyPilotLifecycle(t, employee, fixings) {
  const staff = await employee(t, 'staff')
  const product = await employee(t, 'product')
  const sales = await employee(t, 'sales')
  const other = await employee(t, 'other')
  const adopted = await release(staff, product, sales, 2250)
  const { basis_id } = adopted
  const body = { basis_id, insured_tons: 50 }
  const project = '?project_id=' + encodeURIComponent((await other('/session')).user.project_ids[0])
  await other(path(adopted), undefined, [403])
  await other(path(adopted) + project, undefined, [404])
  await other('/quotes' + project, body, [404])
  await other('/compare' + project, { basis_id, settlement_price: 2100 }, [404])
  await product('/quotes', body, [403])
  await sales(path(adopted), undefined, [403])
  await staff(path(adopted) + '/withdraw', withdrawal, [403])
  const workspace = await sales('/workspace')
  checkSalesView(workspace.bases.find(b => b.basis_id === basis_id), adopted)
  for (const invalid of [{ guarantee_price: 2300 }, { premium_per_ton: 1 }, { premium: 1 },
    { insured_tons: 75 }, { planned_tons: 49 }, { region: '其他地区' }, { sale_period: '2027-01' }]) {
    await sales('/quotes', { ...body, ...invalid }, [422])
  }
  for (const settlement_price of [2250, 2100, 1650, 1500]) {
    const { rows } = await sales('/compare', { basis_id, settlement_price })
    assert.equal(rows.length, 3)
    for (const tons of [0, 50, 100]) {
      const row = rows.find(r => r.insured_tons === tons)
      const payout = Math.min(Math.max(2250 - settlement_price, 0), 600) * tons
      assert.equal(row.payout, payout)
      assert.equal(row.premium, 60 * tons)
      assert.equal(row.net, payout - 60 * tons)
    }
  }
  const quote = async (tons, source = adopted) => {
    const result = await sales('/quotes', { basis_id: source.basis_id, insured_tons: tons })
    assert.equal(result.basis_id, source.basis_id)
    assert.equal(result.basis_receipt_id, source.receipt_id)
    assert.equal(result.guarantee_price, source.guarantee_price)
    assert.equal(result.premium, source.premium_per_ton * tons)
    assert.ok(Date.parse(result.expires_at) <= Date.parse(source.expires_at))
    return result.quote_id
  }
  const original = await quote(100)
  // The standard journey creates a forecast containing realized prices before this test.
  const forecast = (await staff('/research/reports')).items.find(r => r.actual === 2196.6)
  assert.ok(forecast, 'Run npm run test:v3:journey first to create the historical forecast')
  await sales('/proposals', { quote_id: original, report_id: forecast.id }, [409])
  const first = await sales('/proposals', { quote_id: original })
  assert.equal(first.quote.premium, 6000)
  checkSalesView(first.basis, adopted)
  const legacy = await sales('/quotes', { insured_tons: 50 })
  assert.equal(legacy.product_version, 'DEMO-2026.1')
  await sales('/proposals', { ...update(first), quote_id: legacy.quote_id }, [409])
  await sales('/proposals', { ...update(first), quote_id: original }, [409])
  const reduced = await quote(50)
  assert.notEqual(reduced, original)
  const second = await sales('/proposals', { ...update(first), quote_id: reduced })
  assert.equal(second.proposal_id, first.proposal_id)
  assert.equal(second.version, 2)
  assert.equal(second.quote.premium, 3000)
  checkSalesView(second.basis, adopted)
  const intent = { customer_ref: workspace.customers[0].customer_ref }
  await sales(planPath(second) + '/intent', intent)
  const sent = await sales(planPath(second) + '/handoff', { mode: 'draft' })
  const record = '/handoffs/' + sent.handoff_id
  let settled
  for (const status of ['accepted', 'issued', 'settled']) {
    settled = await sales(record + '/query', {})
    assert.equal(settled.status, status)
    assert.equal(settled.basis_id, basis_id)
    assert.equal(settled.quote_id, reduced)
    assert.equal(settled.version, 2)
    assert.equal(settled.proposal_id, first.proposal_id)
  }
  const e = settled.evidence
  assert.ok(e.verified && e.fund_no)
  assert.deepEqual(e.fixings.map(({ date, price }) => ({ date, price })), fixings)
  assert.equal(e.mean_price, 2196.6)
  for (const amount of [e.rule_amount, e.assessed_amount, e.approved_amount, e.paid_amount]) {
    assert.equal(amount, 2670)
  }
  assert.equal(e.funds.reduce((sum, f) => sum + cents(f.amount), 0), cents(2670))

  const reused = await sales('/proposals', { quote_id: await quote(50) })
  assert.notEqual(reused.proposal_id, first.proposal_id)
  checkSalesView(reused.basis, adopted)
  const lower = await release(staff, product, sales, 2200)
  const switched = await sales('/proposals', { ...update(reused), quote_id: await quote(50, lower) })
  checkSalesView(switched.basis, lower)
  assert.equal(switched.quote.premium, 1250)
  const replay = await sales('/replay?basis_id=' + encodeURIComponent(lower.basis_id))
  assert.equal(replay.rows.find(r => r.insured_tons === 50).payout, 170)
  // A handoff started at V1 must finish on the original terms even if the
  // insurer withdraws the release while the channel response is pending.
  const v1 = await sales('/proposals', { quote_id: await quote(50, lower) })
  await sales(planPath(v1) + '/intent', intent)
  const send = () => sales(planPath(v1) + '/handoff', { mode: 'timeout' })
  const [pending, duplicate] = await Promise.all([send(), send()])
  assert.equal(pending.status, 'pending')
  assert.equal(pending.handoff_id, duplicate.handoff_id)
  await sales('/proposals', { ...update(v1), quote_id: await quote(100, lower) }, [409])
  const recall = () => product(path(lower) + '/withdraw', withdrawal)
  const [removed, retry] = await Promise.all([recall(), recall()])
  assert.deepEqual(removed, retry)
  assert.equal(removed.withdrawal_reason, withdrawal.reason)
  for (const key of ['reason', 'submitted_by', 'reviewed_by', 'reviewed_at', 'review_reason',
    'review_decision', 'receipt_id', 'basis_id']) assert.equal(removed[key], lower[key])
  await product(path(lower) + '/withdraw', { reason: '覆盖原撤回意见' }, [409])
  assert.deepEqual(await product(path(lower) + '/review', approve), removed)
  assert.equal((await send()).handoff_id, pending.handoff_id)
  const lookupV1 = '/handoffs/' + pending.handoff_id
  for (const status of ['accepted', 'issued', 'settled']) {
    const h = await sales(lookupV1 + '/query', {})
    assert.equal(h.status, status)
    assert.equal(h.version, 1)
    assert.equal(h.proposal_id, v1.proposal_id)
    assert.equal(h.quote_id, v1.quote.quote_id)
    assert.equal(h.basis_id, lower.basis_id)
  }
  const paid = (await sales(lookupV1)).evidence
  assert.ok(paid.verified && paid.fund_no)
  assert.equal(paid.paid_amount, 170)
  assert.deepEqual((await sales(lookupV1 + '/query', {})).evidence, paid)
  const impact = await staff(path(lower) + '/usage')
  assert.equal(impact.proposal_count, 2)
  assert.equal(impact.handoff_count, 1)
  assert.equal(impact.requote_count, 1)
  assert.equal(impact.items.find(p => p.needs_requote).proposal_id, switched.proposal_id)
  const open = await sales('/proposals', { quote_id: await quote(50) })
  await sales(planPath(open) + '/intent', intent)
  const outstanding = await quote(50)
  const usage = path(adopted) + '/usage'
  await other(usage + project, undefined, [404])
  await sales(usage, undefined, [403])
  const research = await employee(t, 'research')
  const checkUsage = async available => {
    const aggregate = {
      evaluation_id: adopted.evaluation_id, basis_id, available, proposal_count: 3,
      version_count: 4, handoff_count: 1, requote_count: available ? 0 : 1, items: [],
    }
    for (const read of [research, product]) assert.deepEqual(await read(usage), aggregate)
    const { items, ...totals } = await staff(usage)
    assert.deepEqual({ ...totals, items: [] }, aggregate)
    assert.equal(items.length, 4)
    for (const p of [first, second, reused, open]) {
      const { proposal_id, version } = p
      assert.deepEqual(items.find(row => row.proposal_id === proposal_id && row.version === version), {
        proposal_id, version, latest: p === second || p === open, handed_off: p === second,
        needs_requote: !available && p === open,
      })
    }
  }
  await checkUsage(true)
  const withdrawn = await product(path(adopted) + '/withdraw', withdrawal)
  await checkUsage(false)
  assert.equal(withdrawn.status, 'withdrawn')
  assert.ok(withdrawn.withdrawal_receipt_id)
  assert.equal(withdrawn.receipt_id, adopted.receipt_id)
  assert.ok(!(await sales('/bases')).items.some(b => b.basis_id === basis_id))
  await sales('/quotes', body, [409])
  await sales('/compare', { basis_id, settlement_price: 2100 }, [409])
  await sales('/replay?basis_id=' + encodeURIComponent(basis_id), undefined, [409])
  await sales('/proposals', { quote_id: outstanding }, [409])
  await sales(planPath(open) + '/handoff', { mode: 'draft' }, [409])
  assert.deepEqual((await sales(record)).evidence, e)
  const history = await sales('/replay?proposal_id=' + encodeURIComponent(first.proposal_id) + '&version=2')
  assert.equal(history.rows.find(r => r.insured_tons === 50).payout, 2670)
  const lookup = await staff(evaluations + '?basis_id=' + encodeURIComponent(basis_id))
  assert.deepEqual(lookup.items, [withdrawn])
}
