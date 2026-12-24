import { computed, onBeforeUnmount, ref, watch } from 'vue'
import {
  expired,
  quoteDeadline,
  price,
  type Product,
  type Comparison,
  type Workspace,
  type Proposal,
  type Basis,
  type ComparisonRow,
} from './v3'

export function supportedContract(p?: Product | null): p is Product {
  if (
    !p ||
    p.price_field !== 'settlePrice' ||
    !p.ticker ||
    !Array.isArray(p.fixing_dates) ||
    p.fixing_dates.length !== 5
  )
    return false
  return p.fixing_dates.every((day, i, days) => {
    if (typeof day !== 'string' || !/^\d{4}-\d\d-\d\d$/.test(day) || !Number.isFinite(Date.parse(day)))
      return false
    return new Date(day).toISOString().slice(0, 10) === day && (!i || day > days[i - 1])
  })
}
function sameWindow(a: Product, b?: Product | null) {
  return (
    supportedContract(b) &&
    a.ticker === b.ticker &&
    a.fixing_dates.every((day, i) => b.fixing_dates[i] === day)
  )
}
export function compatibleRows(data: Comparison, p?: Product) {
  const contract = p ?? data.rows.find((r) => r.basis_id)?.product
  if (!supportedContract(contract) || !data.rows.length) return false
  return data.rows.every((r) =>
    !r.basis_id
      ? r.insured_tons === 0
      : sameWindow(contract, r.product) &&
        r.product?.guarantee_price === r.guarantee_price &&
        r.product.product_version === r.product_version &&
        r.product.terms_version === r.terms_version,
  )
}
export function snapshotIssue(proposal: Proposal) {
  const { product: p, quote: q, comparison: data, basis } = proposal
  if (!data?.rows?.length) return '本版比较资料不完整，请核对原版记录。'
  if (!supportedContract(p) || !sameWindow(p, basis?.product) || !compatibleRows(data, p))
    return '本版采价字段或观察日期不支持五日结算均价，或各档口径不一致。请核对原条款，暂不能讲解或打印。'
  const row = data.rows.find((r) => r.basis_id === proposal.basis_id && r.insured_tons === q.insured_tons)
  if (
    !row?.quote_id ||
    row.quote_id !== q.quote_id ||
    q.basis_id !== row.basis_id ||
    q.product_version !== p.product_version ||
    q.terms_version !== p.terms_version ||
    q.guarantee_price !== p.guarantee_price ||
    q.status !== row.status ||
    q.planned_tons < q.insured_tons ||
    q.insured_tons <= 0 ||
    row.guarantee_price !== p.guarantee_price ||
    row.product?.deductible_per_ton !== p.deductible_per_ton ||
    row.product?.payout_cap_per_ton !== p.payout_cap_per_ton ||
    row.terms_version !== p.terms_version ||
    row.product_version !== p.product_version ||
    row.premium !== q.premium ||
    !Number.isFinite(row.premium) ||
    !Number.isFinite(row.payout) ||
    data.planned_tons !== q.planned_tons ||
    data.selected_basis_id !== row.basis_id
  )
    return '本版比较资料不完整，暂不能用于讲解或打印。'
  return ''
}
// 目录由保司按业务时点核验。逐笔报价则按报价载明的到期时间更新。
export function activeBases(w: Workspace) {
  return (w.bases ?? []).filter(
    (b) =>
      b.basis_id &&
      supportedContract(b.product) &&
      b.product.product_version === b.product_version &&
      b.product.terms_version === b.terms_version &&
      b.product.guarantee_price === b.guarantee_price,
  )
}
export function useExpiry(deadlines: () => Array<string | null | undefined>) {
  const now = ref(Date.now())
  let timer = 0
  function update() {
    clearTimeout(timer)
    now.value = Date.now()
    let next = Infinity
    for (const value of deadlines()) {
      const expires = Date.parse(value || '')
      if (expires > now.value) next = Math.min(next, expires)
    }
    if (Number.isFinite(next) && typeof window !== 'undefined')
      timer = window.setTimeout(update, Math.min(2147483647, Math.max(1, next - Date.now())))
  }
  watch(deadlines, update, { immediate: true })
  onBeforeUnmount(() => clearTimeout(timer))
  return now
}
export function useAvailability(workspace: () => Workspace | undefined) {
  const now = useExpiry(() => workspace()?.proposals.map((p) => quoteDeadline(p.quote)) ?? [])
  const bases = computed(() => {
    const w = workspace()
    return w ? activeBases(w) : []
  })
  // 可售状态由保司返回。不能将快照不完整误报为撤销，讲解、打印和交接另核原版。
  const ids = computed(() => new Set(workspace()?.bases?.map((b) => b.basis_id)))
  const inactive = (p: Proposal) =>
    !!p.archived || p.catalog_match === false || !p.available || !ids.value.has(p.basis_id)
  const needsQuote = (p: Proposal) =>
    inactive(p) ||
    !!snapshotIssue(p) ||
    p.quote.status !== 'quoted' ||
    !p.quote.official_quote_id ||
    expired(p.quote, now.value)
  return { bases, inactive, needsQuote, now, ids }
}
export const planGroup = (b: Basis) =>
  JSON.stringify([
    b.product_version,
    b.terms_version,
    b.product.ticker,
    b.product.price_field,
    b.product.fixing_dates,
  ])
export const rowKey = (row: { basis_id: string | null; insured_tons: number }) =>
  JSON.stringify([row.basis_id, row.insured_tons])
export function limitText(product?: Product | null) {
  if (!product) return '条款待核对'
  return '免赔 ' + price(product.deductible_per_ton) + ' · 封顶 ' + price(product.payout_cap_per_ton) + ' 元/吨'
}
export const validPrice = (value: number) =>
  Number.isFinite(value) &&
  value >= 0 &&
  value <= 100000 &&
  Math.abs(value * 100 - Math.round(value * 100)) < 0.000001
export function feeLabel(row: ComparisonRow, now: number, changed = false) {
  if (row.status === 'uninsured') return '不投保'
  if (row.status === 'pending') return '待询价'
  if (row.status === 'trial') return '仅试算'
  const ended = expired(row, now)
  if (changed) return ended ? '保费有变 · 原报价已到期' : '保费有变'
  if (row.status === 'expired') return '已过期'
  return ended ? '原报价 · 已到期' : '有效报价'
}
