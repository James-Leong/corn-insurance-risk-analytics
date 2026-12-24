import assert from 'node:assert/strict'
import { after, test } from 'node:test'
import { createServer } from 'vite'
import vue from '@vitejs/plugin-vue'
import { h } from 'vue'
import { renderToString } from 'vue/server-renderer'

const vite = await createServer({
  configFile: false,
  plugins: [vue()],
  server: { middlewareMode: true, hmr: false, watch: null, ws: false },
  optimizeDeps: { noDiscovery: true },
})
after(() => vite.close())
const { default: Follow } = await vite.ssrLoadModule('/src/platform/FollowV3.vue')
const { default: Finder } = await vite.ssrLoadModule('/src/platform/PlanFinder.vue')
const { default: Monitor } = await vite.ssrLoadModule('/src/platform/MonitorV6.vue')
const { useFollowState } = await vite.ssrLoadModule('/src/platform/followState.ts')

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
  customer_ref: 'C-001',
  basis_id: 'B',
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

function receipt(detail, actions = ['sales', 'details'], receipts = []) {
  const workspace = { proposals: [proposal], handoffs: [{ ...handoff, receipts, evidence: detail }] }
  return renderToString(h(Follow, { proposal, workspace, employeeId: 'A', receipts: true, actions }))
}

test('仅回传进度或没有明细授权时不展示核验和金额', async () => {
  const progress = await receipt(null, ['sales', 'details'], [{ status: 'accepted' }])
  const restricted = await receipt(evidence, ['sales'])
  const waiting = await receipt(null)
  assert.match(progress, /仅收到办理进度/)
  assert.match(restricted, /无回执明细查看权限/)
  assert.match(waiting, /尚未收到保司回执/)
  for (const html of [progress, restricted, waiting]) {
    assert.match(html, /刷新办理进度/)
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
  assert.match(html, /刷新办理进度/)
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
    handoffs: [{ ...handoff, ...latest, status: 'issued' }, handoff],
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
  assert.match(html, /刷新办理进度/)
  assert.doesNotMatch(html, /转保司投保|核验采价与资金/)
})

async function readState(plan, overrides = {}) {
  let result
  const workspace = {
    proposals: [plan], bases: [{ basis_id: 'B' }], handoffs: [],
    customers: [{ customer_ref: 'C-001', label: '示例合作社' }], ...overrides,
  }
  await renderToString(h({
    setup() {
      result = useFollowState(() => workspace)(plan)
      return () => null
    },
  }))
  return result
}

test('归档、当前目录、报价时效和办理进度分开判断，后续受理仍保留历史变价事实', async () => {
  const p = {
    ...proposal, archived: true, catalog_match: true, available: false,
    quote: { ...proposal.quote, status: 'quoted', premium: 1250, expired: true },
  }
  const h = {
    ...handoff, status: 'accepted', external_premium: 1300,
    receipts: [{ status: 'quote_changed' }, { status: 'accepted' }],
  }
  const info = await readState(p, { handoffs: [h] })
  assert.equal(info.customerName, '示例合作社')
  assert.ok(info.archived && info.latest && info.inactive && info.needsQuote && info.changed)
  assert.equal(info.catalogLabel, '档位与当前目录一致')
  assert.equal(info.quoteLabel, '保费有变 · 原报价已过期')
  assert.equal(info.state, '已受理')
  assert.equal(info.priority, 2)
  assert.equal(info.difference, 50)
  const previous = await readState(p, {
    handoffs: [{ ...h, external_premium: 1249.99, status: 'quote_changed' }],
    proposals: [p, { ...p, version: 2 }],
  })
  assert.ok(!previous.latest && previous.latestVersion === 2)
  assert.equal(previous.state, '报价有变，待确认')
  assert.equal(previous.priority, 0)
  assert.equal(previous.difference, -0.01)
  const missing = await readState(p, { handoffs: [{ ...h, external_premium: undefined }] })
  assert.ok(missing.changed)
  assert.equal(missing.difference, null)
})

test('旧接口、未列档、条件变更和目录缺失均不推断停售，授权外客户仅显示引用', async () => {
  const p = { ...proposal, available: false, handoff_id: null }
  const info = await readState(p, { customers: [{ customer_ref: 'C-002', label: '其他客户' }] })
  assert.equal(info.customerName, p.customer_ref)
  assert.equal((await readState(p, { customers: [{ customer_ref: p.customer_ref }] })).customerName, p.customer_ref)
  assert.equal(info.catalogLabel, '当前目录有同编号档位')
  assert.ok(info.inactive && info.needsQuote)
  assert.equal((await readState(p, { bases: [] })).catalogLabel, '当前目录未列出原档位')
  assert.equal((await readState(p, { bases: undefined })).catalogLabel, '目录待核实')
  assert.equal((await readState({ ...p, catalog_match: false })).catalogLabel, '当前目录条件已变更')
  assert.equal((await readState({ ...p, customer_ref: null })).customerName, '未关联')
})

test('错配回执不得用于列表、办理状态或变价计算', async () => {
  for (const field of ['customer_ref', 'version', 'actor_id', 'proposal_id', 'basis_id', 'quote_id', 'handoff_id']) {
    const info = await readState(proposal, {
      handoffs: [{ ...handoff, [field]: 'other', status: 'quote_changed', external_premium: 1300 }],
    })
    assert.equal(info.handoff, undefined, field)
    assert.equal(info.state, '原单待核实')
    assert.ok(!info.changed && info.needsQuote)
    assert.equal(info.externalPremium, null)
  }
})

test('监控首页与台账一致，不能按错配回执结案或催办已隔离新版的旧意向', async () => {
  const p = { ...proposal, quote: { ...proposal.quote, region: '示例地区' }, created_at: '2026-10-17' }
  const old = { ...p, proposal_id: 'old', handoff_id: null, intent: true, latest_version: 2 }
  const workspace = {
    proposals: [p, old], bases: [], customers: [],
    handoffs: [{ ...handoff, actor_id: 'other', status: 'settled', updated_at: p.created_at }],
  }
  const html = await renderToString(h(Monitor, {
    workspace, scope: 'team', canTeam: true, canSell: true, canResearch: false,
    busy: false, businessError: false, basis: '', regionCode: '',
  }))
  assert.match(html, /P-001[^]*原单待核实/)
  assert.doesNotMatch(html, /尾号 old|待重新询价|意向待转交/)
})

test('同一目录下有效正式报价可交接，业务时点或实际期限到期均失效，历史版不能办理', async () => {
  const product = {
    ...proposal.product, price_field: 'settlePrice', product_version: 'P', terms_version: 'T',
  }
  const quote = {
    ...proposal.quote, basis_id: 'B', status: 'quoted', official_quote_id: 'O-1',
    product_version: 'P', terms_version: 'T', guarantee_price: 2250, planned_tons: 100,
    premium: 3000, expired: false, expires_at: '2026-10-17T10:00:00Z', valid_until: '2099-10-17T10:00:00Z',
  }
  const plan = {
    ...proposal, product, basis: { basis_id: 'B', product }, available: true, catalog_match: true,
    archived: false, handoff_id: null, quote, intent: true,
    comparison: {
      selected_basis_id: 'B', planned_tons: 100, rows: [{ ...quote, product, payout: 7500 }],
    },
  }
  const valid = await readState(plan)
  assert.ok(!valid.inactive && !valid.needsQuote)
  assert.equal(valid.state, '已记录意向')
  assert.equal(valid.quoteLabel, '有效报价')
  for (const change of [{ expired: true }, { valid_until: '2000-01-01T00:00:00Z' }]) {
    const result = await readState({ ...plan, quote: { ...quote, ...change } })
    assert.ok(result.needsQuote)
    assert.equal(result.state, '待重新询价')
    assert.equal(result.quoteLabel, '原报价已过期')
  }
  const old = await readState(plan, { proposals: [plan, { ...plan, version: 2 }] })
  assert.ok(old.inactive && old.needsQuote)
  assert.equal(old.state, '历史版本')
  assert.equal(old.quoteLabel, '原报价仅供回看')
  const isolated = await readState({ ...plan, latest_version: 2 })
  assert.ok(!isolated.latest && isolated.latestVersion === 2 && isolated.inactive && isolated.needsQuote)
  assert.doesNotMatch(await follow({ latest_version: 2 }), /记录意向|转保司投保|调整方案/)
})

test('结案但有核验异常时优先跟进，未收到明细时保留原结案状态', async () => {
  for (const detail of [{ verified: false }, { verified: true }, null]) {
    const settled = { ...handoff, status: 'settled', evidence: detail }
    const info = await readState(proposal, { handoffs: [settled] })
    const anomaly = detail?.verified === false
    assert.equal(info.handoff.status, 'settled')
    assert.equal(info.state, anomaly ? '回执待核实' : '已结案')
    assert.equal(info.priority, anomaly ? 0 : 2)
    assert.equal(info.tone, anomaly ? 'urgent' : '')
  }
})
