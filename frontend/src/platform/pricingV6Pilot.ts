import { v3, requestId, type Basis } from './v3'
import { checkMarket, type Market, type Model } from './pricingV6'

export type Contract = Basis
export type Conditions = {
  basis_ids: string[]
  quantity: number
  expense_rate: number
  risk_free_rate: number
}
export type Publication = {
  basis_ids: string[]
  highlight: string
  scope: string
  reason: string
  expires_at: string
  sensitivity_id: string | null
  research_report_id?: string | null
  use_for_advice?: boolean
}
export type Version = Publication & {
  research_reference_valid?: boolean
  research_report_version?: number | null
  judgment_id?: string | null
  selection_id: string
  evaluation_id: string
  version: number
}
export type Cost = Pick<
  Basis,
  'basis_id' | 'guarantee_price' | 'product_version' | 'terms_version'
> & {
  quantity: number
  premium_per_ton: number
  lower_strike: number
  report_id: string
  lower_report_id: string
  reference_premium: number
  reference_pure_premium: number
  reference_per_ton: number
  pure_per_ton: number
  difference_per_ton: number
  upper_premium: number
  lower_premium: number
  upper_pure_premium: number
  lower_pure_premium: number
}
type Delta = {
  from_basis_id: string
  to_basis_id: string
  guarantee_price: number
  reference_per_ton: number
  premium_per_ton: number
  reference_premium: number
  catalog_premium: number
  excess: number
}
export type Evaluation = Omit<Conditions, 'basis_ids'> & {
  evaluation_id: string
  created_at: string
  market: Market
  model: Model
  source_version: string
  available_at: string
  cutoff_at: string
  model_version: string
  fixing_dates: string[]
  items: Cost[]
  increments: Delta[]
  versions: Version[]
}

export function groupContracts(items: Contract[]) {
  const groups = new Map<string, { key: string; label: string; rows: Contract[] }>()
  for (const item of items) {
    const p = item.product
    for (const region of p.regions)
      for (const period of p.sale_periods) {
        const versions =
          p.product_version === p.terms_version
            ? '产品及条款 ' + p.terms_version
            : '产品 ' + p.product_version + ' · 条款 ' + p.terms_version
        const label = [region, period, p.name, p.ticker, versions].join(' · ')
        const key = JSON.stringify([
          label,
          p.instrument_id,
          p.as_of,
          p.fixing_dates,
          p.price_field,
          p.deductible_per_ton,
          p.payout_cap_per_ton,
          p.regions,
          p.sale_periods,
        ])
        if (!groups.has(key)) groups.set(key, { key, label, rows: [] })
        groups.get(key)!.rows.push(item)
      }
  }
  return Array.from(groups.values(), ({ key, label, rows }) => ({
    key,
    label,
    rows: rows.sort((a, b) => a.guarantee_price - b.guarantee_price),
  }))
}

export function checkComparison(e: Evaluation, input: Conditions, rows: Contract[]) {
  if (
    !e?.evaluation_id ||
    e.quantity !== input.quantity ||
    e.expense_rate !== input.expense_rate ||
    e.risk_free_rate !== input.risk_free_rate ||
    e.items.length !== input.basis_ids.length ||
    new Set(e.items.map((r) => r.basis_id)).size !== input.basis_ids.length ||
    e.items.some((r) => {
      const b = rows.find((item) => item.basis_id === r.basis_id)
      return (
        !b ||
        !input.basis_ids.includes(r.basis_id) ||
        r.quantity !== e.quantity ||
        r.product_version !== b.product_version ||
        r.terms_version !== b.terms_version ||
        r.guarantee_price !== b.guarantee_price ||
        r.premium_per_ton !== b.premium_per_ton ||
        !r.report_id ||
        !r.lower_report_id ||
        r.report_id === r.lower_report_id ||
        e.market.symbol.toUpperCase() !== b.product.ticker.toUpperCase() ||
        e.market.instrument_id !== b.product.instrument_id ||
        e.market.as_of !== b.product.as_of ||
        e.fixing_dates.join() !== b.product.fixing_dates.join()
      )
    })
  )
    throw new Error('返回的档位、行情或参数与目录不符，请刷新目录后重新测算。')
  checkMarket(e.market, e.market.instrument_id)
}

export function sensitivityRow(base: Evaluation, other: Evaluation) {
  const row = other.items[0]
  const original = base.items.find((r) => r.basis_id === row?.basis_id)
  const a = base.market,
    b = other.market
  if (
    !original ||
    other.items.length !== 1 ||
    base.expense_rate === other.expense_rate ||
    base.quantity !== other.quantity ||
    base.risk_free_rate !== other.risk_free_rate ||
    a.instrument_id !== b.instrument_id ||
    a.symbol !== b.symbol ||
    a.unit !== b.unit ||
    a.as_of !== b.as_of ||
    a.initial_price !== b.initial_price ||
    a.volatility !== b.volatility ||
    base.model_version !== other.model_version ||
    base.source_version !== other.source_version ||
    base.available_at !== other.available_at ||
    base.cutoff_at !== other.cutoff_at ||
    base.fixing_dates.join() !== other.fixing_dates.join() ||
    base.model.paths !== other.model.paths ||
    base.model.seed !== other.model.seed ||
    base.model.trading_days !== other.model.trading_days ||
    original.product_version !== row.product_version ||
    original.terms_version !== row.terms_version ||
    original.guarantee_price !== row.guarantee_price ||
    original.lower_strike !== row.lower_strike ||
    original.premium_per_ton !== row.premium_per_ton ||
    original.reference_pure_premium !== row.reference_pure_premium
  )
    throw new Error('两次测算除费用外的条件或纯保费不一致，请按同一行情重新测算。')
  return { original, row }
}

export function comparisonApi(project: string, signal: AbortSignal) {
  const request = <T>(route: string, body?: unknown, key?: string) =>
    v3<T>('/pricing/' + route + '?project_id=' + encodeURIComponent(project), {
      signal,
      headers: key ? { 'Idempotency-Key': key } : undefined,
      ...(body ? { method: 'POST', body: JSON.stringify(body) } : {}),
    })
  const path = (id: string) => 'evaluations/' + encodeURIComponent(id)
  let pending: { payload: string; key: string } | undefined
  return {
    catalog: () => request<{ items: Contract[] }>('product'),
    list: () => request<{ items: Evaluation[]; invalid_count: number }>('evaluations'),
    detail: (id: string) => request<Evaluation>(path(id)),
    async compare(input: Conditions) {
      const payload = JSON.stringify(input)
      if (pending?.payload !== payload) pending = { payload, key: requestId() }
      const data = await request<Evaluation>('evaluations/compare', input, pending.key)
      pending = undefined
      return data
    },
    publish: (id: string, data: Publication & { expected_version: number }) =>
      request<Version>(path(id) + '/publish', data),
    available: () =>
      request<{ items: Pick<Version, 'selection_id' | 'basis_ids'>[] }>('selections'),
  }
}
