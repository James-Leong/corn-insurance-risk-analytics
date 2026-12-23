import assert from 'node:assert/strict'
import { after, test } from 'node:test'
import { createServer } from 'vite'
import vue from '@vitejs/plugin-vue'
import { h } from 'vue'
import { renderToString } from 'vue/server-renderer'

const vite = await createServer({
  configFile: false,
  plugins: [vue()],
  server: { middlewareMode: true, hmr: false, watch: null },
  optimizeDeps: { noDiscovery: true },
})
after(() => vite.close())
const { default: Follow } = await vite.ssrLoadModule('/src/platform/FollowV3.vue')
const { default: Finder } = await vite.ssrLoadModule('/src/platform/PlanFinder.vue')

const dates = ['01', '02', '03', '04', '05'].map((day) => '2026-12-' + day)
const product = {
  fixing_dates: dates,
  ticker: 'C2701',
  guarantee_price: 2250,
  deductible_per_ton: 0,
  payout_cap_per_ton: 200,
}
const proposal = {
  proposal_id: 'P-001',
  version: 1,
  actor_id: 'A',
  product,
  quote: { insured_tons: 50, quote_id: 'Q-001' },
  handoff_id: 'H-001',
}
const handoff = { ...proposal, quote_id: proposal.quote.quote_id, status: 'supplement', receipts: [] }
const fixings = [2189, 2189, 2190, 2203, 2212].map((price, i) => ({ date: dates[i], price }))
const evidence = {
  receipt_id: 'RE-001',
  ticker: 'C2701',
  insured_tons: 50,
  fixings,
  checks: { fixings: true, rule: true },
  rule_amount: 2670,
  settlement_price: 2196.6,
  approved_amount: 2670,
  paid_amount: 1000,
  funds: [{ fund_no: 'PAY-01', amount: 1000 }],
}

function receipt(detail, actions = ['sales', 'details']) {
  const workspace = { proposals: [proposal], handoffs: [{ ...handoff, evidence: detail }] }
  return renderToString(h(Follow, { proposal, workspace, employeeId: 'A', receipts: true, actions }))
}

test('仅回传进度或没有明细授权时不展示核验和金额', async () => {
  for (const html of [await receipt(null), await receipt(evidence, ['sales'])]) {
    assert.match(html, /<button[^>]*>返回跟进<\/button>/)
    assert.doesNotMatch(html, /PAY-01|RE-001|采价未齐|资金实付|2,670/)
  }
})

test('按本版采价日定位缺价，缺日不展示均价或规则额', async () => {
  const html = await receipt({
    ...evidence,
    fixings: fixings.slice(1),
    checks: { fixings: false, rule: false },
    approved_amount: null,
    paid_amount: null,
    funds: [],
  })
  assert.match(html, /2026-12-01[^]*?待补送/)
  assert.match(html, /采价未齐/)
  assert.doesNotMatch(html, /2,196.6|2,670|实付合计 −/)
})

test('完整采价给出算式，分次付款金额差异按原单补查', async () => {
  const html = await receipt(evidence)
  assert.match(html, /2,196\.6/)
  assert.match(html, /2,670/)
  assert.match(html, /PAY-01/)
  assert.match(html, /-1,670/)
  assert.match(html, /按原流水查单/)
})

test('仅收到完整采价时不从规则额推断核定、批准或到账', async () => {
  const html = await receipt({ ...evidence, approved_amount: null, paid_amount: null, funds: [] })
  assert.match(html, /规则参考额[^]*2,670/)
  assert.match(html, /人工核定（元）\s*<b[^>]*>—/)
  assert.match(html, /批准金额（元）\s*<b[^>]*>—/)
  assert.match(html, /资金实付（元）\s*<b[^>]*>—/)
  assert.doesNotMatch(html, /两项金额一致|实付合计 −/)
})

test('团队范围只由授权开启，待补件的历史版本排在已办版本前', async () => {
  const latest = { ...proposal, version: 2, handoff_id: 'H-002' }
  const workspace = {
    proposals: [latest, proposal],
    handoffs: [{ ...latest, status: 'issued' }, handoff],
  }
  const render = (actions) => renderToString(h(Finder, { workspace, actions, home: true }))
  assert.doesNotMatch(await render(['sales']), /跟进范围/)
  const html = await render(['sales', 'team'])
  assert.match(html, /跟进范围/)
  assert.match(html, /H-001[^]*待补件[^]*H-002[^]*已出单/)
})

function follow(overrides, actions = ['sales', 'handoff'], employeeId = 'A', receipts = []) {
  const quote = { ...proposal.quote, status: 'trial', premium: 3000, planned_tons: 100 }
  const current = {
    ...proposal,
    quote,
    available: true,
    basis_id: 'B',
    handoff_id: null,
    customer_ref: 'C-001',
    comparison: {
      rows: [{ ...quote, guarantee_price: 2250, basis_id: 'B', payout: 15000 }],
      planned_tons: 100,
      selected_basis_id: 'B',
    },
    ...overrides,
  }
  const workspace = {
    bases: [{ basis_id: 'B', product, guarantee_price: 2250 }],
    proposals: [current],
    handoffs: current.handoff_id ? [{ ...handoff, receipts, customer_ref: current.customer_ref }] : [],
    customers: [{ customer_ref: 'C-001', label: '客户' }],
  }
  return renderToString(h(Follow, { proposal: current, workspace, employeeId, receipts: false, actions }))
}

test('跨经办人只读，交接动作单独授权，试算禁止交接', async () => {
  const team = await follow({}, ['sales', 'team', 'handoff'], 'B')
  assert.match(team, /团队记录只读/)
  assert.doesNotMatch(team, /记录意向|转保司投保|调整方案/)
  assert.match(await follow({}), /保司客户引用/)
  assert.doesNotMatch(await follow({ intent: true }, ['sales']), /转保司投保/)
  assert.match(await follow({ intent: true }), /<button[^>]*disabled[^>]*>\s*转保司投保/)
  assert.doesNotMatch(await follow({ intent: true, available: false }), /转保司投保/)
})

test('补件逐次显示外部回执号及原因，原报价撤回后仍可查询', async () => {
  const events = ['缺少申请表', '补齐证明'].map((reason, i) => ({
    receipt_id: 'RC-' + i,
    event_id: 'EV-' + i,
    reason,
    status: 'supplement',
  }))
  const html = await follow({ handoff_id: 'H-001', available: false }, ['sales'], 'A', events)
  assert.match(html, /EV-0[^]*缺少申请表[^]*EV-1[^]*补齐证明/)
  assert.doesNotMatch(html, /RC-0|RC-1/)
  assert.match(html, /按原流水查单/)
  assert.doesNotMatch(html, /转保司投保|核验采价与资金/)
})
