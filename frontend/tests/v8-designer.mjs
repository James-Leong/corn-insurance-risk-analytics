import assert from 'node:assert/strict'
import { after, test } from 'node:test'
import { createServer } from 'vite'
import vue from '@vitejs/plugin-vue'
import { h } from 'vue'
import { renderToString } from 'vue/server-renderer'

const server = await createServer({
  configFile: false,
  plugins: [vue()],
  server: { middlewareMode: true, hmr: false, watch: null },
  optimizeDeps: { noDiscovery: true },
})
after(() => server.close())
const load = (name) => server.ssrLoadModule('/src/platform/' + name)
const { default: Paper } = await load('ProposalV3.vue')
const { startDraft, matchesQuote } = await load('designDraft.ts')
const { feeLabel, activeBases } = await load('pilot.ts')
const { expired } = await load('v3.ts')
const product = {
  product_version: 'C-01',
  terms_version: 'T-02',
  ticker: 'C2701',
  price_field: 'settlePrice',
  regions: ['绥化市'],
  sale_periods: ['2026-10'],
  tons_options: [50, 100],
  guarantee_price: 2250,
  premium_per_ton: 60,
  fixing_dates: [19, 20, 21, 22, 23].map((d) => '2026-10-' + d),
  deductible_per_ton: 0,
  payout_cap_per_ton: 600,
}
const basis = { ...product, basis_id: 'mid', product, expires_at: '2026-10-18T16:00:00Z' }
const workspace = { project_id: 'P', bases: [basis], proposals: [] }
const quote = {
  ...product,
  basis_id: 'mid',
  quote_id: 'billing-only',
  official_quote_id: 'quote',
  region: '绥化市',
  sale_period: '2026-10',
  insured_tons: 50,
  planned_tons: 100,
  trial_premium: 3000,
  premium: 3050,
  premium_per_ton: 61,
  status: 'quoted',
  expires_at: '2026-10-17T10:00:00Z',
  expired: true,
}
const uninsured = {
  basis_id: null, insured_tons: 0, status: 'uninsured', quote_id: null,
  premium: 0, payout: 0, net: 0, total: 207000,
}
const row = { ...quote, product, payout: 7500, net: 4450, total: 211450 }
const pending = {
  ...row,
  basis_id: 'low',
  guarantee_price: 2200,
  product: { ...product, guarantee_price: 2200 },
  status: 'pending',
  quote_id: null,
  premium: null,
  trial_premium: null,
  payout: 5000,
  net: null,
  total: null,
  premium_difference: null,
  payout_difference: -2500,
}
const proposal = {
  proposal_id: 'plan',
  version: 2,
  basis_id: 'mid',
  basis,
  product,
  quote,
  available: true,
  created_at: '2026-10-16T10:20:00Z',
  selection_id: 'private-selection',
  customer_ref: 'private-customer',
  reason: 'private-reason',
  selection: { highlight: 'private-highlight' },
  comparison: {
    planned_tons: 100,
    selected_basis_id: 'mid',
    settlement_price: 2100,
    local_price: 2070,
    rows: [uninsured, pending, row],
  },
}

test('目录按保司返回的可售范围展示，新建方案不代选目标档或研究版本', () => {
  assert.equal(activeBases(workspace).length, 1)
  const draft = startDraft(workspace)
  assert.equal(draft.chosen, '')
  assert.equal(draft.selectionId, '')
  assert.deepEqual(draft.compareIds, ['mid'])
  assert.deepEqual(startDraft({ ...workspace, bases: [] }).compareIds, [])
})
test('调整方案保留原情景、版本与原选档，不继承原计费记录', () => {
  const draft = startDraft(workspace, '', proposal)
  assert.equal(draft.source, 'plan · V2')
  assert.equal(draft.chosen, 'mid')
  assert.deepEqual(draft.scenario, { average: 2100, local: 2070, historyMode: false })
  assert.deepEqual(draft.quotes, {})
  assert.ok(matchesQuote(draft, basis, quote))
  for (const change of [
    { basis_id: 'low' },
    { insured_tons: 100 },
    { planned_tons: 120 },
    { terms_version: 'T-03' },
    { guarantee_price: 2400 },
  ]) {
    assert.equal(matchesQuote(draft, basis, { ...quote, ...change }), false)
  }
})
test('逐笔报价按有效期与服务端返回的到期标志分别核对', () => {
  const q = { ...quote, expired: false }
  const at = Date.parse(q.expires_at)
  assert.ok(!expired(q, at - 1))
  assert.ok(expired(q, at))
  assert.ok(expired(quote, at - 1))
  assert.match(feeLabel(row, at), /已到期/)
})
test('报价和各档计费按实际期限失效，纸面显示原业务有效期', async t => {
  const q = { ...quote, expired: false, valid_until: '2099-10-18T10:00:00Z' }
  const current = { ...row, ...q }
  const at = Date.parse(q.valid_until)
  for (const item of [q, current]) {
    assert.equal(expired(item, at - 1), false)
    assert.equal(expired(item, at), true)
    assert.equal(expired({ ...item, expired: true }, at - 1), true)
    assert.equal(expired({ ...item, valid_until: '' }, at - 1), true)
  }
  assert.equal(feeLabel(current, at - 1), '有效报价')
  assert.equal(feeLabel(current, at, true), '保费有变 · 原报价已到期')
  globalThis.window = { setTimeout: () => 0 }
  t.after(() => { delete globalThis.window })
  const paper = await renderToString(h(Paper, {
    proposal: { ...proposal, quote: q, comparison: { ...proposal.comparison, rows: [uninsured, current] } },
  }))
  assert.match(paper, /原有效期至 2026/)
  assert.doesNotMatch(paper, /2099|已到期/)
})
test('纸面直接还原原情景、各档计费和到期提示，待询价不补零，无内部字段', async () => {
  const paper = await renderToString(h(Paper, { proposal }))
  for (const value of ['2,100', '2,070', '7,500', '3,050', '3,000', '已到期', '待询价', '保费差 —'])
    assert.ok(paper.includes(value), value)
  assert.doesNotMatch(paper, /private-|billing-only|加载中|正在计算/)
  assert.match(paper, /data-basis="low"[^>]*>[\s\S]*?<td[^>]*>—<\/td>/)
})
test('选中行计费号不符时不展示错版数据', async () => {
  const paper = await renderToString(
    h(Paper, { proposal: { ...proposal, quote: { ...quote, quote_id: 'other' } } }),
  )
  assert.match(paper, /资料不完整/)
  assert.doesNotMatch(paper, /7,500|3,050/)
})

test('目录与历史快照遇到非结算价、缺日、重复日或窗口错配均不能套用五日规则', async () => {
  const days = product.fixing_dates
  for (const change of [
    { price_field: 'closePrice' },
    { fixing_dates: days.slice(1) },
    { fixing_dates: [days[0], ...days.slice(0, 4)] },
    { fixing_dates: [days[1], days[0], ...days.slice(2)] },
  ]) {
    const p = { ...product, ...change }
    assert.equal(activeBases({ bases: [{ ...basis, product: p }] }).length, 0)
    const html = await renderToString(h(Paper, { proposal: { ...proposal, product: p } }))
    assert.match(html, /采价字段/)
    assert.doesNotMatch(html, /7,500|3,050/)
  }
  const other = {
    ...pending,
    product: { ...pending.product, fixing_dates: [...days.slice(0, -1), '2026-10-26'] },
  }
  const html = await renderToString(
    h(Paper, { proposal: { ...proposal, comparison: { ...proposal.comparison, rows: [row, other] } } }),
  )
  assert.match(html, /口径不一致/)
  assert.doesNotMatch(html, /7,500|3,050/)
})
