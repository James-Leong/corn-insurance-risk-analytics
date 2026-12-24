import { snapshotIssue, validPrice } from './pilot'
import type { Comparison, Handoff, Product, Proposal } from './v3'

const cents = (value: number) => Math.round(value * 100)
// 与保司计赔口径一致。先按十进制四舍五入到分，避免直接乘 100 时半分落到下界。
const settlementFormat = new Intl.NumberFormat('en-US', { useGrouping: false, maximumFractionDigits: 2 })
export const settlementPrice = (mean: number) => Number(settlementFormat.format(mean))

// 每吨 1 分对应每斤 0.000005 元。按整数换算，避免四舍五入改变输入价格。
export function pricePerJin(ton: number) {
  return validPrice(ton) ? String(cents(ton) * 5 / 1_000_000) : ''
}

export function pricePerTon(jin: string) {
  if (!/^(?:\d+(?:\.\d{0,6})?|\.\d{1,6})$/.test(jin)) return NaN
  const [whole, fraction = ''] = jin.split('.')
  const units = Number(whole + fraction.padEnd(6, '0'))
  return units <= 50_000_000 && units % 5 === 0 ? units / 5 / 100 : NaN
}

// 展示已按时间排序的采价日。区间内可能有休市日，笔数以实际记录为准。
export function fixingPeriod(days: string[]) {
  if (!days.length) return '暂无采价记录'
  const [year, month, day] = days[0].split('-').map(Number)
  const [endYear, endMonth, endDay] = days[days.length - 1].split('-').map(Number)
  const start = (year === endYear ? '' : year + '年') + month + '月' + day + '日'
  const end = (year === endYear ? '' : endYear + '年') +
    (month === endMonth && year === endYear ? '' : endMonth + '月') + endDay + '日'
  return start + (days.length === 1 ? '' : '至' + end) + ' · ' + days.length + ' 笔'
}

// 只生成假设均价，赔款和扣费差额使用服务端返回的选中行。
export function trialPresets(product: Product) {
  const trigger = cents(product.guarantee_price) - cents(product.deductible_per_ton)
  const top = Math.min(trigger, cents(100000))
  if (top < 2) return [0, 0.01, 0.02]
  const drop = Math.min(top, Math.max(2, cents(product.payout_cap_per_ton)), cents(100))
  const near = Math.min(Math.floor(drop / 2), cents(10))
  return [(top - drop) / 100, (top - near) / 100, top / 100]
}

export function matchesHandoff(p: Proposal, h: Handoff) {
  return (
    !!p.handoff_id && !!p.actor_id && !!p.customer_ref && !!p.quote.quote_id &&
    h.handoff_id === p.handoff_id &&
    h.proposal_id === p.proposal_id &&
    h.version === p.version &&
    h.actor_id === p.actor_id &&
    h.customer_ref === p.customer_ref &&
    h.quote_id === p.quote.quote_id &&
    (h.basis_id == null || h.basis_id === p.basis_id)
  )
}

export function hasQuoteChange(p: Proposal, handoffs: Handoff[]) {
  return handoffs.some(
    (h) =>
      matchesHandoff(p, h) &&
      // 受理、出单等后续进度会覆盖当前状态，原价仍不能当作有效报价。
      (h.status === 'quote_changed' ||
        h.receipts?.some((receipt) => receipt.status === 'quote_changed') ||
        (Number.isFinite(h.external_premium) && h.external_premium !== p.quote.premium)),
  )
}

// 重新试算可能发现任一档报价提前失效。只同步原计费记录的失效标记，不替换原情景金额。
export function rememberExpiry(p: Proposal, result: Comparison) {
  for (const row of p.comparison.rows) {
    if (!row.quote_id || row.status !== 'quoted') continue
    const ended = result.rows.some((r) =>
      r.expired === true && r.status === 'quoted' && r.quote_id === row.quote_id &&
      r.basis_id === row.basis_id && r.insured_tons === row.insured_tons,
    )
    if (!ended) continue
    row.expired = true
    if (row.quote_id === p.quote.quote_id) p.quote.expired = true
  }
}

const money = (v: number | null): v is number =>
  v != null && Number.isFinite(v) && Number.isSafeInteger(cents(v)) && cents(v) / 100 === v

function validReplay(data: Comparison, product: Product) {
  const { fixings, settlement_price } = data
  return (
    data.source === 'historical' &&
    Number.isFinite(settlement_price) &&
    data.mean_price === settlement_price &&
    Array.isArray(fixings) &&
    fixings.length > 0 &&
    fixings.length === product.fixing_dates.length &&
    fixings.every((f, i) =>
      f?.date === product.fixing_dates[i] && Number.isFinite(f.price) && f.price > 0,
    ) &&
    Math.abs(fixings.reduce((sum, f) => sum + f.price, 0) / fixings.length - settlement_price) < 1e-7
  )
}

function validTotals(data: Comparison, selected: Comparison['rows'][number]) {
  const baseline = data.rows.filter((r) => !r.basis_id || r.status === 'uninsured')
  const row = baseline[0]
  const income = cents(data.local_price) * data.planned_tons
  return (
    baseline.length === 1 &&
    row.status === 'uninsured' && row.basis_id === null && row.quote_id === null &&
    row.insured_tons === 0 && row.premium === 0 && row.payout === 0 && row.net === 0 &&
    money(row.total) && cents(row.total) === income &&
    money(selected.net) && money(selected.total) &&
    cents(selected.total) === income + cents(selected.net)
  )
}

export function trialIssue(p: Proposal, data: Comparison = p.comparison, history = false) {
  const invalid = '本版试算资料不一致，暂不能用于讲解或打印。'
  if (!p.quote || !Array.isArray(data?.rows) || data.rows.some((r) => !r)) return invalid
  const issue = snapshotIssue({ ...p, comparison: data })
  if (issue) return issue
  const { quote: q, product, selected } = p
  const rows = data.rows.filter((r) => r.basis_id === p.basis_id && r.insured_tons === q.insured_tons)
  const row = rows[0]
  if (
    rows.length !== 1 ||
    data.rows.some((r) => r !== row && r.quote_id === q.quote_id) ||
    p.basis.basis_id !== q.basis_id ||
    (selected && (Object.keys(selected) as Array<keyof typeof selected>).some((k) => selected[k] !== q[k])) ||
    !Number.isSafeInteger(q.insured_tons) ||
    !Number.isSafeInteger(q.planned_tons) ||
    q.planned_tons > 1_000_000 ||
    (data.region != null && data.region !== q.region) ||
    (data.sale_period != null && data.sale_period !== q.sale_period) ||
    !money(product.guarantee_price) ||
    !money(product.deductible_per_ton) ||
    product.deductible_per_ton < 0 ||
    product.deductible_per_ton >= product.guarantee_price ||
    !money(product.payout_cap_per_ton) ||
    product.payout_cap_per_ton <= 0 ||
    !['quoted', 'trial', 'expired'].includes(q.status) ||
    (row.official_quote_id !== undefined && row.official_quote_id !== q.official_quote_id) ||
    row.expires_at !== q.expires_at ||
    (row.valid_until ?? null) !== (q.valid_until ?? null) ||
    (q.valid_until != null && (typeof q.valid_until !== 'string' || !Number.isFinite(Date.parse(q.valid_until)))) ||
    !money(q.premium_per_ton) ||
    q.premium_per_ton < 0 ||
    ('premium_per_ton' in row && row.premium_per_ton !== q.premium_per_ton) ||
    !money(q.premium) ||
    cents(q.premium) !== cents(q.premium_per_ton) * q.insured_tons ||
    !money(row.payout) ||
    row.payout < 0 ||
    cents(row.payout) > cents(product.payout_cap_per_ton) * q.insured_tons ||
    !money(row.net) ||
    cents(row.net) !== cents(row.payout) - cents(q.premium) ||
    !validPrice(data.local_price) ||
    !money(data.local_price) ||
    !validTotals(data, row)
  )
    return invalid
  if (history) {
    if (!validReplay(data, product)) return invalid
  } else if (
    !validPrice(data.settlement_price) ||
    !money(data.settlement_price) ||
    (data.source != null && data.source !== 'assumption') ||
    data.fixings?.length
  )
    return invalid
  const settlement = history ? settlementPrice(data.settlement_price) : data.settlement_price
  const gap = cents(product.guarantee_price) - cents(product.deductible_per_ton) - cents(settlement)
  const rate = Math.min(cents(product.payout_cap_per_ton), Math.max(0, gap))
  if (cents(row.payout) !== rate * q.insured_tons) return invalid
  return ''
}
