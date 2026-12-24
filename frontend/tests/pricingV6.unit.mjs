import { test } from 'node:test'
import assert from 'node:assert/strict'
import { build } from 'vite'

async function pricingModule(entry) {
  const bundle = await build({
    configFile: false,
    logLevel: 'silent',
    build: {
      write: false,
      minify: false,
      lib: { entry, formats: ['es'] },
    },
  })
  return import(
    'data:text/javascript;base64,' + Buffer.from(bundle[0].output[0].code).toString('base64')
  )
}
const { checkComparison, groupContracts, sensitivityRow } = await pricingModule(
  'src/platform/pricingV6Pilot.ts',
)
const { mismatch } = await pricingModule('src/platform/pricingV6Research.ts')
const market = {
  instrument_id: 'corn_c2701',
  symbol: 'C2701',
  unit: '吨',
  source_label: '结算价',
  initial_price: 2207,
  volatility: 0.2,
  as_of: '2026-10-16',
}
const product = {
  product_version: 'p',
  terms_version: 'v',
  instrument_id: market.instrument_id,
  ticker: market.symbol,
  as_of: market.as_of,
  fixing_dates: ['2026-10-19', '2026-10-20'],
  regions: ['甲'],
  sale_periods: ['2026-10'],
}
const items = [2200, 2250, 2300].map((value, i) => ({
  basis_id: String(i),
  product_version: 'p',
  terms_version: 'v',
  guarantee_price: value,
  premium_per_ton: [25, 60, 80][i],
  report_id: 'upper' + i,
  lower_report_id: 'lower' + i,
  lower_strike: value - 600,
  quantity: 100,
  reference_pure_premium: 4600,
}))
const catalog = items.map((row) => ({ ...row, product }))
const input = { basis_ids: ['0', '1', '2'], quantity: 100, expense_rate: 0.1, risk_free_rate: 0.02 }
const report = {
  ...input,
  evaluation_id: 'e',
  items,
  market,
  model: { paths: 50000, seed: 42, trading_days: 252 },
  source_version: 's',
  model_version: 'm',
  fixing_dates: product.fixing_dates,
}

test('按地区、拟售期与条款分组，按保障价升序比较', () => {
  const groups = groupContracts([
    ...catalog.toReversed(),
    { ...catalog[0], product: { ...product, regions: ['乙'] } },
    { ...catalog[0], product: { ...product, terms_version: 'v2' } },
  ])
  assert.deepEqual(
    groups.map((g) => g.rows.length),
    [3, 1, 1],
  )
  assert.deepEqual(groups[0].rows, catalog)
})

test('不接受错合约、漏档、重复档、单腿、改价和观察日历变化', () => {
  checkComparison(report, input, catalog)
  for (const patch of [
    { market: { ...market, symbol: 'C2501' } },
    { items: items.slice(1) },
    { items: [items[0], items[0], items[1]] },
    { fixing_dates: ['2026-10-19'] },
    { items: [{ ...items[0], lower_report_id: items[0].report_id }, ...items.slice(1)] },
    { items: [{ ...items[0], premium_per_ton: 30 }, ...items.slice(1)] },
  ])
    assert.throws(() => checkComparison({ ...report, ...patch }, input, catalog))
})

test('仅允许同快照下单档调整费用，不混算模型或数量变化', () => {
  const other = { ...report, items: [items[1]], expense_rate: 0.3 }
  assert.equal(sensitivityRow(report, other).original, items[1])
  for (const patch of [
    { expense_rate: 0.1 },
    { quantity: 50 },
    { risk_free_rate: 0.03 },
    { market: { ...market, initial_price: 2208 } },
    { model: { ...report.model, seed: 43 } },
    { source_version: 's2' },
    { items },
    { items: [{ ...items[1], reference_pure_premium: 4601 }] },
  ])
    assert.throws(() => sensitivityRow(report, { ...other, ...patch }))
})

test('仅允许同一口径且不晚于估值时点的五日研究来源', () => {
  const dates = [19, 20, 21, 22, 23].map((d) => '2026-10-' + d)
  const base = { ...report, fixing_dates: dates, cutoff_at: '2026-10-16T18:00:00+08:00' }
  const forecast = {
    ticker: 'C2701',
    price_field: 'settlePrice',
    target_dates: dates,
    cutoff: market.as_of,
    unit: 'CNY/tonne',
    aggregation: 'arithmetic_mean',
    as_of: '2026-10-16T10:00:00Z',
    availability_mode: 'platform_available',
    data_version: 's',
    prediction: 2207,
  }
  assert.equal(mismatch(forecast, base), '')
  assert.equal(mismatch({ ...forecast, as_of: '2026-10-16T09:30:00Z' }, base), '')
  for (const patch of [
    { ticker: 'C2501' },
    { price_field: 'closePrice' },
    { cutoff: '2026-10-23' },
    { as_of: '2026-10-16T10:01:00Z' },
    { data_version: 's2' },
    { actual: 2200 },
    { target_dates: dates.toReversed() },
    { unit: 'kg' },
    { aggregation: 'sum' },
    { availability_mode: 'source_published' },
  ])
    assert.ok(mismatch({ ...forecast, ...patch }, base))
})
