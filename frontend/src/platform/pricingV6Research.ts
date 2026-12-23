import type { Evaluation } from './pricingV6Pilot'
import type { ReportSummary } from './researchV3Types'
import { v3 } from './v3'

export type Forecast = ReportSummary & {
  owner_id: string
  cutoff: string
  availability_mode: string
  judgment_id?: string
  version: number
}
export type Judgment = {
  owner_id: string
  project_id: string
  id: string
  ticker: string
  as_of: string
  region: string
  opinion: string
  reason: string
  materials: { id: string; title: string; version: string }[]
}

export function mismatch(r: Forecast, base: Evaluation) {
  if (r.ticker !== base.market.symbol) return '合约不一致'
  if (r.price_field !== 'settlePrice') return '价格字段不一致'
  if (r.cutoff !== base.market.as_of || !(Date.parse(r.as_of) <= Date.parse(base.cutoff_at)))
    return '估值日期或截止时间不符'
  if (r.target_dates?.length !== 5 || r.target_dates.join() !== base.fixing_dates.join())
    return '采价日期不一致'
  if (r.unit !== 'CNY/tonne' || r.aggregation !== 'arithmetic_mean')
    return '价格单位或均价口径不一致'
  if (r.availability_mode !== 'platform_available' || r.data_version !== base.source_version)
    return '行情版本或可得口径不一致'
  if ('actual' in r || 'fixings' in r || 'holdout' in r || !Number.isFinite(r.prediction))
    return '仅可关联未含实值的预测'
  return ''
}

export function fieldName(value: string) {
  return value === 'settlePrice' ? '结算价' : value === 'closePrice' ? '收盘价' : '其他价格'
}

export async function ownForecasts(project: string, employee: string, signal: AbortSignal) {
  const data = await v3<{ items: Forecast[] }>(
    '/research/reports?project_id=' + encodeURIComponent(project),
    { signal },
  )
  return data.items.filter(
    (r) =>
      r.kind === 'forecast' &&
      r.status === 'succeeded' &&
      r.owner_id === employee &&
      r.project_id === project &&
      r.share_scope === 'private',
  )
}

export async function linkedJudgments(project: string, employee: string, signal: AbortSignal) {
  const data = await v3<{ items: Judgment[] }>(
    '/decision/judgments?project_id=' + encodeURIComponent(project),
    { signal },
  )
  return data.items.filter((j) => j.owner_id === employee && j.project_id === project)
}
