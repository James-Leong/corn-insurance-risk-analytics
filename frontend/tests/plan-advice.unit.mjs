import assert from 'node:assert/strict'
import { after, test } from 'node:test'
import { createServer } from 'vite'
import vue from '@vitejs/plugin-vue'
import { h } from 'vue'
import { renderToString } from 'vue/server-renderer'

const server = await createServer({
  configFile: false,
  plugins: [vue()],
  server: { middlewareMode: true, hmr: false, watch: null, ws: false },
  optimizeDeps: { noDiscovery: true },
})
after(() => server.close())
const { adviceInput, matchesAdvice, readDraft, startDraft } = await server.ssrLoadModule('/src/platform/designDraft.ts')
const { default: PlanAdvice } = await server.ssrLoadModule('/src/platform/PlanAdvice.vue')
const { default: PlanComparison } = await server.ssrLoadModule('/src/platform/PlanComparison.vue')

const goals = {
  insured_tons: 100, budget: null, preference: 'compare', area_mu: null, expected_yield_tons: null,
  locked_tons: null, cost_per_ton: null,
}
const workspace = { bases: [], project_id: 'p' }
const draft = { ...startDraft(workspace), tons: 100, planned_tons: 100 }
const item = {
  basis_id: 'a', quote_id: 'quote', guarantee_price: 2200, premium: 2500,
  payout: 10000, net: 7500, forecast_payout: 0, baseline_payout: 0,
  meets_targets: true, below_reference: true, tied: false,
}
const higher = {
  ...item, basis_id: 'b', quote_id: 'second', guarantee_price: 2250, premium: 6000, net: 9000,
  payout: 15000, forecast_payout: 2200, baseline_payout: 2700, below_reference: false,
}
const advice = {
  status: 'compared', request: goals, selection_id: 'report', selection_version: 2,
  forecast: 2228, baseline: 2223, model_tons: 50,
  recommended_basis_id: null, alternative_basis_id: null, rows: [item, higher],
  rule: '按同保障量比较。', message: '请自主选档。',
  upgrades: [{ from_basis_id: 'a', to_basis_id: 'b', premium_difference: 3500, payout_difference: 5000,
    net_difference: 1500, lower_price: 2035, upper_price: 2215 }],
}
const render = (data, props = {}) => renderToString(h(PlanAdvice, {
  advice: data, comparisonRows: [], chosen: '', average: 2100, local: 2080, authorized: true, ...props,
}))

test('默认仅比较，经营信息、整单预算可留空，零元和未填不同', () => {
  assert.equal(draft.chosen, '')
  assert.deepEqual(adviceInput(draft), goals)
  assert.deepEqual(adviceInput({ ...draft, budget: 0, lockedTons: 0, costPerTon: 0 }),
    { ...goals, budget: 0, locked_tons: 0, cost_per_ton: 0 })
  for (const [field, max] of Object.entries({
    budget: 1e11, areaMu: 1e8, expectedYield: 1e8, lockedTons: 100, costPerTon: 1e5,
  })) {
    assert.ok(adviceInput({ ...draft, [field]: max }))
    for (const value of [-1, NaN, Infinity, 1.001, max + 0.01, null, '100', false, {}])
      assert.equal(adviceInput({ ...draft, [field]: value }), undefined)
  }
  for (const change of [{ areaMu: 0 }, { expectedYield: 99.99 }, { preference: 'other' }, { preference: ['compare'] }])
    assert.equal(adviceInput({ ...draft, ...change }), undefined)
})

test('旧草稿保留手动选择、理由和报价，移除旧压力参数', (t) => {
  const legacy = {
    ...draft, stressDrop: 100, minPayout: 700, chosen: 'a', reason: '按原需求', quotes: { a: item },
  }
  for (const key of ['preference', 'areaMu', 'expectedYield', 'lockedTons', 'costPerTon']) delete legacy[key]
  const previous = Object.getOwnPropertyDescriptor(globalThis, 'sessionStorage')
  Object.defineProperty(globalThis, 'sessionStorage', {
    configurable: true,
    value: { getItem: () => JSON.stringify(legacy) },
  })
  t.after(() => {
    if (previous) Object.defineProperty(globalThis, 'sessionStorage', previous)
    else delete globalThis.sessionStorage
  })
  const restored = readDraft(workspace)
  assert.equal(restored.chosen, 'a')
  assert.equal(restored.reason, legacy.reason)
  assert.deepEqual(restored.quotes, legacy.quotes)
  assert.ok(!('stressDrop' in restored || 'minPayout' in restored))
  assert.deepEqual(adviceInput(restored), goals)
  assert.equal(readDraft({ ...workspace, project_id: 'other' }), null)
})

test('调整方案复用客户偏好及经营资料，重新核对报价', () => {
  const request = { ...goals, preference: 'protection', area_mu: 180, expected_yield_tons: 108,
    locked_tons: 50, cost_per_ton: 2150, budget: 6000 }
  const restored = startDraft(workspace, '', {
    advice: { ...advice, request }, quote: { insured_tons: 100, planned_tons: 100 },
    basis_id: 'a', proposal_id: 'p', version: 1,
  })
  assert.deepEqual(adviceInput(restored), request)
  assert.deepEqual(restored.quotes, {})
  assert.equal(restored.chosen, 'a')
})

test('比较结果须对应报告、需求、回价、情景赔款及手工选档', () => {
  const rows = advice.rows.map(r => ({ ...r, insured_tons: 100, status: 'quoted' }))
  const input = { rows, advice_request: goals, selection_id: 'report', selected_basis_id: null }
  const result = { rows, advice, selected_basis_id: null }
  assert.equal(matchesAdvice(input, result), true)
  for (const change of [
    { selected_basis_id: 'a' }, { selection_id: 'old' }, { rows: [{ ...rows[0], quote_id: 'old' }, rows[1]] },
    ...Object.keys(goals).map((key) => ({ advice_request: { ...goals, [key]: 1 } })),
  ]) assert.equal(matchesAdvice({ ...input, ...change }, result), false)
  for (const change of [{ premium: 2400 }, { status: 'trial' }, { insured_tons: 50 }, { payout: 1 }, { net: 7 }])
    assert.equal(matchesAdvice(input, { ...result, rows: [{ ...rows[0], ...change }, rows[1]] }), false)
  assert.equal(matchesAdvice(input, { ...result, advice: null }), false)
  assert.equal(matchesAdvice(input, { ...result, advice: { ...advice, upgrades: [{}] } }), false)
})

test('无偏好并列展示，授权后分别展示两种研究情景与手填情景、严格升档区间', async () => {
  const html = await render(advice)
  assert.match(html, /2,035 &lt; 合同五日均价 &lt; 2,215/)
  assert.match(html, /假设合同均价.*2,100.*五日预测.*2,228.*前五日均价.*2,223/s)
  assert.match(html, /回价低于模型含费参考/)
  assert.match(html, /预测与前五日均价按分取整后计赔/)
  assert.match(html, /不保证实际赔款/)
  assert.doesNotMatch(html, /推荐方案|备选方案|较低赔款|压力跌幅/)
})

test('目录报价按偏好排序，无预测授权时不展示研究价格、衍生赔款和内部复核', async () => {
  const ready = {
    ...advice, status: 'ready', request: { ...goals, preference: 'economy' },
    recommended_basis_id: 'a', alternative_basis_id: 'b', selection_id: null,
  }
  const html = await render(ready, { authorized: false })
  assert.match(html, /选用推荐.*选用备选/s)
  assert.doesNotMatch(html, /模型|预测|前五日|2,228|2,223|2,700/)
  for (const status of ['incomplete', 'unmet', 'tied', 'compared'])
    assert.doesNotMatch(await render({ ...ready, status }), /推荐方案|备选方案/)
})

test('回顾仅显示保存的需求、未锁价敞口及业务选择，无选档操作', async () => {
  const html = await render({
    ...advice, request: { ...goals, area_mu: 180, preference: 'protection', locked_tons: 50, cost_per_ton: 2150 },
    unlocked_tons: 50, excess_tons: 50, cost_gap: 3500,
  }, { chosen: 'b', archived: true })
  assert.match(html, /保障优先.*180 亩.*未锁价 50 吨.*保障量超出 50 吨.*成本缺口 3,500 元.*最终选择/s)
  assert.doesNotMatch(html, /<button/)
})

test('推荐原因明确列出主备差额，未填预算、同价或高保障档更便宜时如实说明', async () => {
  const ready = {
    ...advice, status: 'ready', request: { ...goals, preference: 'economy', budget: 6000 },
    recommended_basis_id: 'a', alternative_basis_id: 'b',
  }
  assert.match(await render(ready), /两档均在预算内，2,200 档比 2,250 档少付 3,500 元/)
  const protection = { ...ready, request: { ...goals, preference: 'protection' },
    recommended_basis_id: 'b', alternative_basis_id: 'a' }
  for (const [premium, fee] of [[6000, '多付 3,500 元'], [2500, '总保费相同'], [2000, '少付 500 元']]) {
    const html = await render({ ...protection, rows: [item, { ...higher, premium }] })
    assert.ok(html.includes('2,250 档比 2,200 档保障价高 50 元/吨，' + fee))
    assert.doesNotMatch(html, /预算内/)
  }
})

const rowsWithLimits = (deductible, cap) => advice.rows.map((row, i) => ({
  ...row, insured_tons: 100, status: 'quoted',
  product: { deductible_per_ton: i ? deductible : 0, payout_cap_per_ton: i ? cap : 600 },
}))
const renderTable = (rows) => renderToString(h(PlanComparison, { data: { rows, planned_tons: 100 }, tons: 100 }))

test('不同免赔或封顶时，设计和回顾按同量报价展示责任差异，讲解与打印仅列条款', async () => {
  for (const [deductible, cap] of [[10, 600], [0, 400]]) {
    const rows = rowsWithLimits(deductible, cap)
    const comparisonRows = [
      { ...rows[1], insured_tons: 50, product: rows[0].product },
      { ...rows[1], quote_id: 'old', product: rows[0].product },
      ...rows,
    ]
    const second = '免赔 ' + deductible + ' · 封顶 ' + cap + ' 元/吨'
    for (const archived of [true, false]) {
      const html = await render({ ...advice, request: { ...goals, preference: 'economy' } }, { comparisonRows, archived })
      assert.match(html, /各档免赔或赔付上限有差异.*保费优先仅比较价格/s)
      assert.match(html, /免赔 0 · 封顶 600 元\/吨/)
      assert.ok(html.includes(second))
    }
    assert.doesNotMatch(await render(advice, { comparisonRows }), /保费优先仅比较价格/)
    const table = await renderTable(rows)
    assert.match(table, /免赔 0 · 封顶 600 元\/吨/)
    assert.ok(table.includes(second))
    assert.doesNotMatch(table, /保费优先/)
  }
})

test('相同免赔与上限不逐档重复，不投保行不参与条款判断', async () => {
  const comparisonRows = [...rowsWithLimits(0, 600), { basis_id: null, insured_tons: 0, product: null }]
  assert.doesNotMatch(await render(advice, { comparisonRows }), /免赔|封顶/)
  assert.doesNotMatch(await renderTable(comparisonRows), /免赔|封顶/)
})
