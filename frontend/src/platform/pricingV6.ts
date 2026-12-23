import { v3 } from './v3'

export type Instrument = {
  instrument_id: string
  name: string
  symbol: string
  unit: string
  source_label: string
}
export type Market = Instrument & { initial_price: number; volatility: number; as_of: string }
export type Model = { paths: number; seed: number; trading_days: number }
export type Catalog = { instruments: Instrument[]; model: Model }
export type Input = {
  instrument_id: string
  strike_price: number
  quantity: number
  observation_days: number
  expense_rate: number
  risk_free_rate: number
}
export type Fields = Record<keyof Input, string>
export type Plan = {
  mean_payout: number
  pure_premium: number
  premium: number
  premium_rate: number
  payout_probability: number
}
export type Summary = {
  report_id: string
  project_id: string
  created_at: string
  model_version: string
  api_version: string
  scope: string
  input: Input
  market: Market
  model: Model
  calculated_at: string
  elapsed_ms: number
  result: { a: Plan; b: Plan; sum_insured: number; term_years: number; discount_factor: number }
}
export type BandPoint = { day: number; low: number; median: number; high: number }
export type Report = Summary & {
  result: {
    band: BandPoint[]
    examples: { prices: number[]; payout_a: number; payout_b: number }[]
  }
}

export const inputs = [
  { key: 'strike_price', label: '保障价格', min: 0.01, max: 100000000 },
  { key: 'quantity', label: '投保数量', min: 0.01, max: 1000000 },
  { key: 'observation_days', label: '采价天数', min: 1, max: 252 },
  { key: 'expense_rate', label: '费用占比', min: 0, max: 30 },
  { key: 'risk_free_rate', label: '无风险年利率', min: -10, max: 100 },
] as const
export function serialize(input?: Input): Fields {
  return {
    instrument_id: input?.instrument_id ?? '',
    strike_price: input ? String(input.strike_price) : '',
    quantity: String(input?.quantity ?? 100),
    observation_days: String(input?.observation_days ?? 5),
    expense_rate: String(input ? Number((input.expense_rate * 100).toFixed(2)) : 10),
    risk_free_rate: String(input ? Number((input.risk_free_rate * 100).toFixed(2)) : 2),
  }
}

export function validate(fields: Fields) {
  const errors: Partial<Fields> = {}
  for (const { key, label, min, max } of inputs) {
    const raw = fields[key]
    const integer = key === 'observation_days'
    if (
      !raw ||
      !(integer ? /^\d+$/ : /^-?(?:\d+(?:\.\d{0,2})?|\.\d{1,2})$/).test(raw) ||
      Number(raw) < min ||
      Number(raw) > max
    ) {
      errors[key] = label + '须为 ' + min + ' 至 ' + max + (integer ? ' 的整数' : '，最多两位小数')
    }
  }
  return errors
}

export function payload(fields: Fields): Input {
  return {
    instrument_id: fields.instrument_id,
    strike_price: Number(fields.strike_price),
    quantity: Number(fields.quantity),
    observation_days: Number(fields.observation_days),
    expense_rate: Math.round(Number(fields.expense_rate) * 100) / 10000,
    risk_free_rate: Math.round(Number(fields.risk_free_rate) * 100) / 10000,
  }
}

export const amount = (value: number) =>
  value.toLocaleString('zh-CN', { minimumFractionDigits: 2, maximumFractionDigits: 2 })
export const percent = (value: number, precision = 2) => (value * 100).toFixed(precision) + '%'
export const timestamp = (value: string) =>
  new Date(value).toLocaleString('zh-CN', { timeZone: 'Asia/Shanghai', hour12: false })
export function premiumGap(report: Summary) {
  // Subtract the two displayed premiums after rounding each to cents.
  const cents = (value: number) => BigInt(amount(value).replace(/[,.]/g, ''))
  const diff = cents(report.result.b.premium) - cents(report.result.a.premium)
  return (diff / 100n).toLocaleString('zh-CN') + '.' + String(diff % 100n).padStart(2, '0')
}
export function checkMarket(m: Market, id: string) {
  if (
    !m ||
    m.instrument_id !== id ||
    !m.unit ||
    !m.symbol ||
    !m.source_label ||
    !/^\d{4}-\d{2}-\d{2}$/.test(m.as_of) ||
    !Number.isFinite(m.initial_price) ||
    m.initial_price <= 0 ||
    !Number.isFinite(m.volatility) ||
    m.volatility < 0 ||
    m.volatility > 2
  )
    throw new Error('行情快照无效，请重新读取行情。')
}
export function checkSummary(r: Summary, project: string) {
  if (!r?.report_id || r.project_id !== project || !r.input || !r.model || !r.result)
    throw new Error('定价报告不属于当前项目或内容不完整。')
  checkMarket(r.market, r.input.instrument_id)
  const { a, b, sum_insured, term_years, discount_factor } = r.result
  if (
    ![sum_insured, term_years, discount_factor, r.model.paths, r.model.trading_days].every(
      (n) => Number.isFinite(n) && n > 0,
    ) ||
    ![a, b].every(
      (p) =>
        p &&
        [p.mean_payout, p.pure_premium, p.premium, p.premium_rate, p.payout_probability].every(
          (n) => Number.isFinite(n) && n >= 0,
        ) &&
        p.payout_probability <= 1,
    ) ||
    b.premium < a.premium ||
    !Number.isFinite(Date.parse(r.calculated_at))
  )
    throw new Error('返回的模型指标不完整，无法显示定价结果。')
}
export function checkReport(r: Report, project: string, expected: Input) {
  checkSummary(r, project)
  const n = expected.observation_days + 1
  const { band, examples } = r.result
  if (
    (Object.keys(expected) as (keyof Input)[]).some((k) => r.input[k] !== expected[k]) ||
    !Array.isArray(band) ||
    band.length !== n ||
    band.some(
      (v, i) =>
        v.day !== i ||
        ![v.low, v.median, v.high].every(Number.isFinite) ||
        v.low > v.median ||
        v.median > v.high,
    ) ||
    !examples?.length ||
    examples.some(
      (p) =>
        p.prices?.length !== n ||
        !p.prices.every(Number.isFinite) ||
        !Number.isFinite(p.payout_a) ||
        !Number.isFinite(p.payout_b),
    )
  )
    throw new Error('报告输入或路径数据与请求不符，请重新核对。')
}

export function pricingApi(project: string, signal: AbortSignal) {
  const request = <T>(route: string, body?: Input) => {
    const url =
      '/pricing/' +
      route +
      (route.includes('?') ? '&' : '?') +
      'project_id=' +
      encodeURIComponent(project)
    return v3<T>(url, { signal, ...(body ? { method: 'POST', body: JSON.stringify(body) } : {}) })
  }
  return {
    catalog: () => request<Catalog>('instruments'),
    market: (id: string) => request<Market>('markets/' + encodeURIComponent(id)),
    quote: (input: Input) => request<Report>('quotes', input),
    reports: () => request<{ items: Summary[]; invalid_count?: number }>('reports?limit=100'),
    detail: (key: string) => request<Report>('reports/' + encodeURIComponent(key)),
  }
}
