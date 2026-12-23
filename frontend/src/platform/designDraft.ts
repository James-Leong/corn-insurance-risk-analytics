import { activeBases, planGroup } from './pilot'
import {
  keyOf,
  type AdviceRequest,
  type Preference,
  type Basis,
  type CompareInput,
  type Comparison,
  type Proposal,
  type Quote,
  type Workspace,
} from './v3'

export type ScenarioInput = { average: number; local: number; historyMode: boolean }
export type Draft = {
  projectId: string
  source: string | null
  linked: boolean
  selectionId: string
  group: string
  region: string
  period: string
  tons: number
  planned_tons: number
  compareIds: string[]
  chosen: string
  scenario: ScenarioInput
  quotes: Record<string, Quote>
  requests: Record<string, string>
  reason: string
  budget: number | ''
  preference: Preference
  areaMu: number | ''
  expectedYield: number | ''
  lockedTons: number | ''
  costPerTon: number | ''
}

const draftKey = 'grainguard.design.v8'
export function clearDraft() {
  sessionStorage.removeItem(draftKey)
  sessionStorage.removeItem('grainguard.design.v3')
}
export function storeDraft(draft: Draft) {
  sessionStorage.setItem(draftKey, JSON.stringify(draft))
}
export function startDraft(w: Workspace, _report = '', base?: Proposal, selectionId = ''): Draft {
  const bases = activeBases(w)
  const first = base?.basis ?? bases[0]
  const region = base?.quote.region ?? first?.product.regions[0] ?? ''
  const period = base?.quote.sale_period ?? first?.product.sale_periods[0] ?? ''
  const group = first ? planGroup(first) : ''
  const catalog = bases.filter(
    (b) =>
      planGroup(b) === group && b.product.regions.includes(region) && b.product.sale_periods.includes(period),
  )
  const max = Math.max(0, ...catalog.flatMap((b) => b.product.tons_options))
  const comparison = base?.comparison
  const targets = base?.advice && 'upgrades' in base.advice ? base.advice.request : undefined
  const target = first?.product.guarantee_price ?? 0
  return {
    projectId: w.project_id,
    source: base ? keyOf(base) : null,
    linked: !!base,
    selectionId: base?.selection_id || selectionId,
    group,
    region,
    period,
    tons: base?.quote.insured_tons ?? max,
    planned_tons: base?.quote.planned_tons ?? max,
    compareIds: comparison
      ? [...new Set(comparison.rows.flatMap((r) => (r.basis_id ? [r.basis_id] : [])))]
      : catalog.map((b) => b.basis_id),
    chosen: base?.basis_id ?? '',
    reason: '',
    budget: base?.advice?.request.budget ?? '',
    preference: targets?.preference ?? 'compare',
    areaMu: targets?.area_mu ?? '',
    expectedYield: targets?.expected_yield_tons ?? '',
    lockedTons: targets?.locked_tons ?? '',
    costPerTon: targets?.cost_per_ton ?? '',
    scenario: {
      average: comparison?.settlement_price ?? target,
      local: comparison?.local_price ?? target,
      historyMode: false,
    },
    quotes: {},
    requests: {},
  }
}

export function readDraft(w: Workspace): Draft | null {
  const raw = sessionStorage.getItem(draftKey)
  if (!raw) return startDraft(w)
  try {
    const d: Draft = JSON.parse(raw)
    if (
      d.projectId !== w.project_id ||
      (d.source !== null && (typeof d.source !== 'string' || !d.source)) ||
      !Array.isArray(d.compareIds) ||
      !d.scenario ||
      !d.quotes ||
      !d.requests ||
      typeof d.chosen !== 'string' ||
      typeof d.selectionId !== 'string'
    )
      return null
    const defaults = startDraft(w)
    return Object.fromEntries(Object.entries(defaults).map(([key, value]) =>
      [key, Object.hasOwn(d, key) ? d[key as keyof Draft] : value],
    )) as Draft
  } catch {
    return null
  }
}

export const priorities = {
  compare: '仅比较',
  economy: '保费优先',
  protection: '保障优先',
}

export function adviceIssue(d: Draft) {
  const valid = (n: number | '', max: number) => n === '' ||
    (typeof n === 'number' && n >= 0 && n <= max && Number(n.toFixed(2)) === n)
  if (typeof d.preference !== 'string' || !Object.hasOwn(priorities, d.preference)) return '请核对客户偏好。'
  if (!valid(d.budget, 1e11)) return '保费预算须为 0 至 1,000 亿元，最多两位小数。'
  if (!valid(d.areaMu, 1e8) || d.areaMu === 0) return '种植面积须大于 0 且不超过 1 亿亩，最多两位小数。'
  if (!valid(d.expectedYield, 1e8) || (d.expectedYield !== '' && d.expectedYield < d.planned_tons))
    return '预计产量须不低于预计售粮量且不超过 1 亿吨，最多两位小数。'
  if (!valid(d.lockedTons, d.planned_tons)) return '已锁价量须在 0 与预计售粮量之间，最多两位小数。'
  if (!valid(d.costPerTon, 1e5)) return '生产成本须为 0 至 100,000 元/吨，最多两位小数。'
  return ''
}

export function adviceInput(d: Draft): AdviceRequest | undefined {
  if (adviceIssue(d)) return
  return {
    insured_tons: d.tons,
    preference: d.preference,
    budget: d.budget === '' ? null : d.budget,
    area_mu: d.areaMu === '' ? null : d.areaMu,
    expected_yield_tons: d.expectedYield === '' ? null : d.expectedYield,
    locked_tons: d.lockedTons === '' ? null : d.lockedTons,
    cost_per_ton: d.costPerTon === '' ? null : d.costPerTon,
  }
}

// 推荐与下方比较共用一次请求，两处展示的保障量、业务选择和保司回价必须一致。
export function matchesAdvice(input: CompareInput, result: Comparison) {
  const a = result.advice
  if (!a) return !input.advice_request
  const goals = input.advice_request
  if (
    !goals ||
    !Array.isArray(a.upgrades) ||
    !a.upgrades.every((u) => [u.from_basis_id, u.to_basis_id].every((id) => a.rows.some((r) => r.basis_id === id))) ||
    result.selected_basis_id !== input.selected_basis_id ||
    a.selection_id !== input.selection_id ||
    (Object.keys(goals) as (keyof AdviceRequest)[]).some((key) => a.request[key] !== goals[key])
  ) return false
  return a.rows.every((r) => {
    const row = result.rows.find((x) => x.basis_id === r.basis_id && x.insured_tons === goals.insured_tons)
    return row?.status === 'quoted' && row.quote_id === r.quote_id && row.premium === r.premium &&
      row.payout === r.payout && row.net === r.net &&
      row.guarantee_price === r.guarantee_price && input.rows.some(
        (x) => x.basis_id === r.basis_id && x.insured_tons === goals.insured_tons && x.quote_id === r.quote_id,
      )
  })
}

export function matchesQuote(d: Draft, b: Basis, q: Quote) {
  return (
    q.basis_id === b.basis_id &&
    q.guarantee_price === b.guarantee_price &&
    q.product_version === b.product_version &&
    q.terms_version === b.terms_version &&
    q.region === d.region &&
    q.sale_period === d.period &&
    q.planned_tons === d.planned_tons &&
    q.insured_tons === d.tons
  )
}
