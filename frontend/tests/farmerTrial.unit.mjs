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
const { trialIssue, trialPresets, hasQuoteChange, pricePerJin, pricePerTon, fixingPeriod, rememberExpiry } =
  await server.ssrLoadModule('/src/platform/farmerTrial.ts')
const { default: Paper } = await server.ssrLoadModule('/src/platform/ProposalV3.vue')
const { default: Follow } = await server.ssrLoadModule('/src/platform/FollowV3.vue')

const product = {
  product_version: 'corn', terms_version: 'terms', ticker: 'C2701', price_field: 'settlePrice',
  fixing_dates: [19, 20, 21, 22, 23].map(d => '2026-10-' + d),
  guarantee_price: 2200, deductible_per_ton: 0, payout_cap_per_ton: 600, premium_per_ton: 24,
}
const selected = {
  basis_id: 'A', product_version: 'corn', terms_version: 'terms', guarantee_price: 2200,
  region: '绥化市', sale_period: '2026-10', planned_tons: 100, insured_tons: 50,
}
const quote = {
  ...selected, quote_id: 'quote', official_quote_id: 'offer', premium_per_ton: 25, premium: 1250,
  status: 'quoted', expires_at: '2026-10-17T10:00:00Z', expired: true,
}
const row = { ...quote, product, payout: 5000, net: 3750, total: 208750 }
const uninsured = {
  basis_id: null, quote_id: null, insured_tons: 0, status: 'uninsured',
  premium: 0, payout: 0, net: 0, total: 205000,
}
const comparison = {
  region: '绥化市', sale_period: '2026-10', planned_tons: 100, selected_basis_id: 'A',
  source: 'assumption', settlement_price: 2100, local_price: 2050, rows: [uninsured, row],
}
const handoff = {
  proposal_id: 'plan', version: 2, actor_id: 'employee', customer_ref: 'client', handoff_id: 'handoff',
  basis_id: 'A', quote_id: quote.quote_id, status: 'quote_changed',
}
const proposal = {
  ...handoff, selected, basis: { basis_id: 'A', product }, product, quote, comparison, available: false,
}

test('采价区间按首尾日期和实际笔数生成，跨月、跨年和休市日也适用', () => {
  assert.equal(fixingPeriod([]), '暂无采价记录')
  assert.equal(fixingPeriod(['2026-10-19']), '10月19日 · 1 笔')
  assert.equal(fixingPeriod(product.fixing_dates), '10月19日至23日 · 5 笔')
  assert.equal(fixingPeriod(['2026-10-28','2026-10-29','2026-10-30','2026-11-02','2026-11-03']),
    '10月28日至11月3日 · 5 笔')
  assert.equal(fixingPeriod(['2026-12-29','2026-12-30','2026-12-31','2027-01-04','2027-01-05']),
    '2026年12月29日至2027年1月5日 · 5 笔')
  const days = Array.from({ length: 90 }, (_, i) =>
    new Date(Date.UTC(2026, 0, i + 1)).toISOString().slice(0, 10))
  assert.equal(fixingPeriod(days), '1月1日至3月31日 · 90 笔')
})

test('每斤收购价与每吨价格精确往返，不能用四舍五入代替不合法的输入', () => {
  for (const [ton, jin] of [[0, '0'], [0.01, '0.000005'], [2050, '1.025'], [2050.01, '1.025005'],
    [2100, '1.05'], [2134.56, '1.06728'], [100000, '50']]) {
    assert.equal(pricePerJin(ton), jin)
    assert.equal(pricePerTon(jin), ton)
  }
  assert.equal(pricePerTon('.95'), 1900)
  assert.equal(pricePerTon('1.10'), 2200)
  for (const raw of ['', ' ', '.', '1元', '-1', '50.01', '1e1', '1.025001', '1.1111111'])
    assert.ok(Number.isNaN(pricePerTon(raw)), raw)
})

test('按全部拟售量核对卖粮收入，按保险量核对保费和赔款，拒绝缺失或错位的两行合计', () => {
  const details = (rows) => trialIssue(proposal, { ...comparison, rows })
  assert.equal(details([row, uninsured]), '')
  assert.ok(trialIssue(proposal, { ...comparison, settlement_price: 2200 }))
  assert.equal(trialIssue(proposal, { ...comparison, settlement_price: 1500, rows: [
    uninsured, { ...row, payout: 30000, net: 28750, total: 233750 },
  ] }), '')
  for (const rows of [[row], [row, uninsured, uninsured], [row, { ...uninsured, total: 102500 }],
    [row, { ...uninsured, net: 1 }], [{ ...row, total: null }, uninsured],
    [{ ...row, total: 208750.01 }, uninsured], [{ ...row, total: 102500 + 3750 }, uninsured]])
    assert.ok(details(rows))
  assert.equal(trialIssue(proposal, { ...comparison, local_price: 0, settlement_price: 2200, rows: [
    { ...uninsured, total: 0 }, { ...row, payout: 0, net: -1250, total: -1250 },
  ] }), '')
  assert.equal(trialIssue(proposal, { ...comparison, local_price: 2050.01, rows: [
    { ...uninsured, total: 205001 }, { ...row, total: 208751 },
  ] }), '')
})

test('原报价与比较结果实际失效时间必须一致，允许旧建议书未提供该字段', () => {
  const valid_until = '2026-12-24T10:00:00Z'
  const p = { ...proposal, quote: { ...quote, valid_until } }
  const data = { ...comparison, rows: [uninsured, { ...row, valid_until }] }
  assert.equal(trialIssue(p, data), '')
  assert.ok(trialIssue(p, comparison))
  assert.ok(trialIssue(proposal, data))
})

test('均价选项按免赔后的触发价和上限取值，保留分位并在输入范围内互异', () => {
  assert.deepEqual(trialPresets(product), [2100, 2190, 2200])
  assert.deepEqual(trialPresets({ ...product, deductible_per_ton: 9.95, payout_cap_per_ton: 80 }),
    [2110.05, 2180.05, 2190.05])
  for (const guarantee_price of [0.01, 0.02, 2, 20, 100000, 100200]) {
    for (const payout_cap_per_ton of [0.01, 0.23, 2, 10, 100, 900]) {
      const prices = trialPresets({ ...product, guarantee_price, payout_cap_per_ton })
      assert.equal(new Set(prices).size, 3)
      assert.ok(prices.every(n => n >= 0 && n <= 100000 && n === Number(n.toFixed(2))))
    }
  }
})

test('仅当原版、员工、客户、报价、档位及流水都对应时提示保费变动', () => {
  assert.ok(hasQuoteChange(proposal, [handoff]))
  assert.ok(!hasQuoteChange(proposal, []))
  for (const key of Object.keys(handoff))
    assert.equal(hasQuoteChange(proposal, [{ ...handoff, [key]: 'other' }]), false, key)
  assert.ok(!hasQuoteChange({ ...proposal, handoff_id: null }, [{ ...handoff, handoff_id: null }]))
})

test('后续进度不能掩盖原变价回执或仍有差异的保司保费', () => {
  for (const status of ['accepted', 'issued', 'settled']) {
    const later = { ...handoff, status, receipts: [{ status }] }
    const changed = { ...later, receipts: [{ status: 'quote_changed' }, ...later.receipts] }
    assert.ok(hasQuoteChange(proposal, [changed]))
    assert.ok(hasQuoteChange(proposal, [{ ...later, external_premium: 1300 }]))
    assert.ok(!hasQuoteChange(proposal, [{ ...later, external_premium: 1250 }]))
    assert.ok(!hasQuoteChange(proposal, [{ ...later, external_premium: null }]))
    assert.ok(!hasQuoteChange(proposal, [{ ...changed, quote_id: 'other', external_premium: 1300 }]))
    assert.ok(!hasQuoteChange(proposal, [{ ...changed, version: 3 }]))
  }
})

// 将屏幕摘要、印刷版标题与两者共用的情景表分开核对，避免把另一行的文本当作本行提示。
async function renderPaper(props) {
  const html = await renderToString(h(Paper, props))
  const entries = [...html.matchAll(/<tr [^>]*data-tons="(\d+)"[^>]*>(.*?)<\/tr>/gs)]
  return {
    html,
    screen: html.match(/<span class="quote-label"[^>]*>([^<]*)<\/span>/)?.[1],
    print: html.match(/<span class="v-tag"[^>]*>([^<]*)<\/span>/)?.[1],
    rows: new Map(entries.map(([, tons, body]) => [Number(tons), body])),
  }
}

test('变价打印保留原金额、期限和到期提示，仅标记同一档位和吨数的选中报价', async t => {
  globalThis.window = { setTimeout: () => 0 }
  t.after(() => { delete globalThis.window })
  const current = { ...quote, expires_at: '2099-10-17T10:00:00Z', expired: false }
  const other = { ...row, ...current, insured_tons: 100, quote_id: 'other',
    premium: 2500, payout: 10000, net: 7500, total: 212500 }
  for (const expired of [false, true]) {
    const q = { ...current, expired }
    const p = { ...proposal, quote: q, available: true, comparison: {
      ...comparison, rows: [uninsured, { ...row, ...q }, other],
    } }
    for (const show of [false, true]) {
      const quoteLabel = expired ? '保费有变 · 原报价已过期' : '保费有变'
      const { html, print, screen, rows } = await renderPaper({ proposal: p, show, quoteChanged: true, quoteLabel })
      assert.equal(screen, show ? undefined : quoteLabel)
      assert.equal(print, expired ? '保费有变 · 原报价已到期 · 仅供回看' : '保费有变 · 仅供回看')
      assert.match(rows.get(50), /1,250[^]*?保费有变[^]*?2099/)
      assert.equal(rows.get(50).includes('原报价已到期'), expired)
      assert.match(rows.get(100), /2,500[^]*?原报价 · 仅供回看/)
      assert.doesNotMatch(rows.get(100), /保费有变|已到期/)
      assert.doesNotMatch(html, /有效报价/)
      assert.match(html, /原有效期至 2099/)
    }
  }
})

test('同一份未过期报价仅在可办理版本标为有效，历史版的摘要、打印和情景表只供回看', async t => {
  globalThis.window = { setTimeout: () => 0 }
  t.after(() => { delete globalThis.window })
  const q = { ...quote, expires_at: '2099-10-17T10:00:00Z', expired: false }
  const p = { ...proposal, quote: q, available: true,
    comparison: { ...comparison, rows: [uninsured, { ...row, ...q }] } }
  for (const archived of [false, true]) {
    const { html, print, screen, rows } = await renderPaper({ proposal: p, archived })
    const expected = archived ? '原报价 · 仅供回看' : '有效报价'
    assert.equal(print, expected)
    assert.equal(screen, expected)
    assert.ok(rows.get(50).includes(expected))
    assert.match(rows.get(50), /1,250/)
    if (archived) assert.doesNotMatch(html, /有效报价/)
  }
})

test('临时试算核实其他吨数的报价提前失效时，打印只更新对应状态且不更改原情景', async () => {
  const q = { ...quote, expires_at: '2099-10-17T10:00:00Z', expired: false }
  const current = { ...row, ...q }
  const other = { ...current, insured_tons: 100, quote_id: 'other',
    premium: 2500, payout: 10000, net: 7500, total: 212500 }
  const p = { ...proposal, quote: q, available: true,
    comparison: { ...comparison, rows: [uninsured, current, other] } }
  const saved = structuredClone(p.comparison)
  rememberExpiry(p, { rows: [{ ...other, expired: true, payout: 0 }, { ...current, expired: true, insured_tons: 100 }] })
  rememberExpiry(p, saved)
  const { print, rows } = await renderPaper({ proposal: p })
  assert.equal(print, '有效报价')
  assert.match(rows.get(50), /有效报价/)
  assert.match(rows.get(100), /原报价 · 已到期[^]*10,000/)
  assert.equal(q.expired, false)
  rememberExpiry(p, { rows: [{ ...current, expired: true }] })
  assert.ok(q.expired && current.expired)
})

test('原单选中行总额错误时阻止讲解和打印，仍可按交接流水查询', async () => {
  const p = { ...proposal, comparison: { ...comparison, rows: [uninsured, { ...row, total: row.total + 1 }] } }
  for (const show of [false, true]) {
    const { html, rows } = await renderPaper({ proposal: p, show })
    assert.match(html, /本版试算资料不一致/)
    assert.equal(rows.size, 0)
  }
  const workspace = { proposals: [p], handoffs: [{ ...handoff, receipts: [] }], customers: [] }
  const html = await renderToString(h(Follow, {
    proposal: p, workspace, employeeId: p.actor_id, receipts: false, actions: ['sales'],
  }))
  assert.match(html, /<button[^>]*disabled[^>]*>[^]*?客户讲解\s*<\/button>/)
  assert.match(html, /<button[^>]*disabled[^>]*>打印原建议书<\/button>/)
  assert.match(html, /刷新办理进度/)
})

test('历史和试算方案使用原报价的费率，允许同档其他吨数，拒绝错版或重复的选中行', () => {
  assert.equal(trialIssue(proposal), '')
  const trial = { ...quote, status: 'trial', official_quote_id: null, expires_at: null, expired: false }
  assert.equal(trialIssue({ ...proposal, quote: trial },
    { ...comparison, rows: [uninsured, { ...row, ...trial }] }), '')
  const extra = { ...row, insured_tons: 100, quote_id: 'other' }
  assert.equal(trialIssue(proposal, { ...comparison, rows: [uninsured, extra, row] }), '')
  for (const rows of [[], [null], [row, row], [extra], [row, { ...row, insured_tons: 100 }]])
    assert.ok(trialIssue(proposal, { ...comparison, rows: [uninsured, ...rows] }))
  for (const change of [
    { quote_id: 'other' }, { official_quote_id: 'other' }, { basis_id: 'B' },
    { product: { ...product, deductible_per_ton: 1 } }, { premium_per_ton: 24 }, { premium: null },
    { payout: -1, net: -1251 }, { payout: 30001, net: 28751 }, { net: NaN }, { net: null }, { net: 0 },
  ]) assert.ok(trialIssue(proposal, { ...comparison, rows: [uninsured, { ...row, ...change }] }))
  assert.ok(trialIssue({ ...proposal, quote: { ...quote, premium_per_ton: 26 } }))
  assert.ok(trialIssue({ ...proposal, selected: { ...selected, insured_tons: 100 } }))
})

test('历史回放必须有合同五日的有效采价和相符的均价，假设响应不能混入历史', () => {
  const fixings = product.fixing_dates.map((date, i) => ({ date, price: 2098 + i }))
  const replay = { ...comparison, source: 'historical', mean_price: 2100, fixings }
  assert.equal(trialIssue(proposal, replay, true), '')
  const extraDay = '2026-10-26'
  const longer = { ...product, fixing_dates: [...product.fixing_dates, extraDay] }
  assert.ok(trialIssue(
    { ...proposal, product: longer, basis: { ...proposal.basis, product: longer } },
    { ...replay, rows: [uninsured, { ...row, product: longer }], fixings: [...fixings, { date: extraDay, price: 2100 }] },
    true,
  ))
  assert.ok(trialIssue(proposal, replay))
  assert.ok(trialIssue(proposal, comparison, true))
  for (const change of [
    { mean_price: 2101 }, { fixings: fixings.slice(1) }, { fixings: fixings.toReversed() },
    { fixings: [{ ...fixings[0], price: 0 }, ...fixings.slice(1)] },
    { settlement_price: 2101, mean_price: 2101 },
  ]) assert.ok(trialIssue(proposal, { ...replay, ...change }, true))
})

test('回放均价先四舍五入到分再计赔，金额能相互加总也须符合条款', () => {
  for (const [mean, payout] of [[2100.004, 5000], [2100.005, 4999.5], [2199.996, 0]]) {
    const replay = amount => ({
      ...comparison, source: 'historical', mean_price: mean, settlement_price: mean,
      fixings: product.fixing_dates.map(date => ({ date, price: mean })),
      rows: [uninsured, {
        ...row, payout: amount, net: amount - quote.premium, total: uninsured.total + amount - quote.premium,
      }],
    })
    assert.equal(trialIssue(proposal, replay(payout), true), '')
    assert.ok(trialIssue(proposal, replay(payout + 1), true))
  }
})
