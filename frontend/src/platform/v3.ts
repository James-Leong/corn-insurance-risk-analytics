let projectId = ''
let bearer = ''
let requests = new AbortController()

export function bindSession(token: string, project = '') {
  requests.abort()
  requests = new AbortController()
  projectId = project
  bearer = token
}

// 退出请求独立于业务请求，允许本地立即清理，远端注销结果稍后返回。
export async function revokeSession() {
  const response = await fetch('/api/v3/session', {
    method: 'DELETE',
    headers: { Authorization: 'Bearer ' + bearer },
    cache: 'no-store',
    keepalive: true,
    signal: AbortSignal.timeout(5000),
  })
  if (!response.ok && response.status !== 401) throw new Error('远程注销未确认')
}

export async function v3<T>(path: string, options: RequestInit = {}): Promise<T> {
  const url = new URL('/api/v3' + path, location.origin)
  const isSession = url.pathname === '/api/v3/session' || url.pathname === '/api/v3/session/portal'
  if (!isSession && !url.searchParams.has('project_id')) {
    if (!projectId) throw new Error('当前员工没有可用项目。')
    url.searchParams.set('project_id', projectId)
  }
  const session = requests.signal
  const signal = AbortSignal.any([
    session,
    AbortSignal.timeout(60000),
    ...(options.signal ? [options.signal] : []),
  ])
  const headers = new Headers(options.headers)
  if (options.body) headers.set('Content-Type', 'application/json')
  if (bearer) headers.set('Authorization', 'Bearer ' + bearer)
  const response = await fetch(url, { ...options, signal, headers, cache: 'no-store' }).catch(() => {
    if (isSession) throw new SessionError(0)
    throw new Error('服务连接失败或超时。若已提交，请刷新核实原记录，避免重复操作。')
  })
  session.throwIfAborted()
  if (response.status === 204) return undefined as T
  if (response.status === 401 && bearer) {
    window.dispatchEvent(new Event('session-ended'))
    throw new Error('登录已失效，请重新登录。')
  }
  // 凭证校验失败时只显示本地消息，避免响应正文回显输入。
  if (isSession && !response.ok) throw new SessionError(response.status)
  const body = await response.json().catch(() => null)
  session.throwIfAborted()
  if (!response.ok || !body)
    throw new Error(
      body?.detail?.message ||
        (typeof body?.detail === 'string'
          ? body.detail
          : response.status === 422
            ? '输入不符合要求，请检查必填项、范围和格式。'
            : '服务暂不可用，请重试（' + response.status + '）'),
    )
  return body as T
}
export function post<T>(path: string, body: unknown = {}) {
  return v3<T>(path, { method: 'POST', body: JSON.stringify(body) })
}
export function request<T>(path: string, body?: unknown) {
  return body === undefined ? v3<T>(path) : post<T>(path, body)
}
export type Employee = {
  id: string
  display_name?: string
  organization: string
  project_ids: string[]
  actions: string[]
}
type Session = { user: Employee; expires_at: string }
const sessionErrors: Record<number, string> = {
  0: '无法连接登录服务，请检查网络后重试。',
  401: '员工账号或密码错误，请重新输入。',
  403: '当前账号没有项目访问权限，请联系管理员。',
  422: '请检查员工账号和密码是否填写正确。',
  429: '登录尝试过于频繁，请稍后再试。',
}
export class SessionError extends Error {
  constructor(status: number) {
    super(sessionErrors[status] || '登录服务暂不可用，请稍后重试。')
  }
}
export function signIn(username: string, password: string) {
  username = username.trim()
  if (!username || !password) throw new SessionError(422)
  return createSession('/session', { username, password })
}
export function portalSignIn() {
  return createSession('/session/portal', {})
}
async function createSession(path: string, credentials: Record<string, string>) {
  const session = await v3<Session & { token: string }>(path, {
    method: 'POST',
    redirect: 'error',
    body: JSON.stringify(credentials),
  })
  if (typeof session?.token !== 'string' || !session.token.trim()) throw new SessionError(500)
  return session
}
export async function restoreSession(token: string) {
  bindSession(token)
  const session = await v3<Session>('/session')
  return { ...session, token }
}
export type Product = {
  name: string
  instrument_id: string
  as_of: string
  sales_cutoff: string
  product_version: string
  terms_version: string
  ticker: string
  price_field: string
  fixing_dates: string[]
  guarantee_price: number
  premium_per_ton: number | null
  deductible_per_ton: number
  payout_cap_per_ton: number
  tons_options: number[]
  regions: string[]
  sale_periods: string[]
  formula: string
}
export type Basis = {
  business_at: string
  basis_id: string
  receipt_id: string
  product_version: string
  terms_version: string
  guarantee_price: number
  premium_per_ton: number | null
  adopted_at: string
  expires_at: string
  product: Product
}
export type Selection = {
  has_forecast?: boolean
  selection_id: string
  evaluation_id: string
  version: number
  basis_ids: string[]
  highlight: string
  scope: string
  expires_at: string
}
export type Selected = {
  basis_id: string
  product_version: string
  terms_version: string
  guarantee_price: number
  region: string
  sale_period: string
  planned_tons: number
  insured_tons: number
}
export type FeeStatus = 'quoted' | 'trial' | 'pending' | 'expired'
export type Quote = Selected & {
  quote_id: string | null
  official_quote_id: string | null
  premium_per_ton: number | null
  premium: number | null
  trial_premium: number | null
  status: FeeStatus
  source_id: string | null
  issued_at: string | null
  expires_at: string | null
  valid_until?: string | null
  expired: boolean
}
export type Report = {
  ticker?: string
  price_field?: string
  unit?: string
  run_id?: string
  id: string
  name: string
  status?: string
  version?: number
  model_name: string
  as_of: string
  eligible: boolean
  scope: string
  prediction?: number
  actual?: number
  baseline?: number
  target_dates: string[]
}
export type Proposal = {
  actor_id: string
  basis_id: string
  basis: Basis
  archived?: boolean
  catalog_match?: boolean
  available: boolean
  selection_id: string | null
  selection: Selection | null
  selected: Selected
  matched_basis_ids: string[]
  comparison: Comparison
  advice?: Advice | LegacyAdvice | null
  reason?: string
  proposal_id: string
  version: number
  latest_version?: number
  quote: Quote
  product: Product
  report_id?: string | null
  report?: Report | null
  created_at: string
  recorded_at?: string | null
  customer_ref: string | null
  intent: boolean
  handoff_id: string | null
}
type Fixing = { date: string; price: number }
export type ComparisonRow = {
  product: Product | null
  basis_id: string | null
  product_version: string | null
  terms_version: string | null
  guarantee_price: number | null
  insured_tons: number
  trial_premium: number | null
  premium: number | null
  payout: number
  net: number | null
  total: number | null
  premium_difference: number | null
  payout_difference: number | null
  status: FeeStatus | 'uninsured'
  quote_id: string | null
  official_quote_id?: string | null
  source_id: string | null
  issued_at: string | null
  expires_at: string | null
  valid_until?: string | null
  expired?: boolean
}
export type Preference = 'compare' | 'economy' | 'protection'
export type AdviceRequest = {
  insured_tons: number
  preference: Preference
  budget: number | null
  area_mu: number | null
  expected_yield_tons: number | null
  locked_tons: number | null
  cost_per_ton: number | null
}
export type AdviceRow = {
  basis_id: string
  quote_id: string
  guarantee_price: number
  premium: number
  payout: number
  net: number
  forecast_payout: number | null
  baseline_payout: number | null
  below_reference: boolean | null
  budget_over: number | null
  meets_targets: boolean
  tied: boolean
}
type AdviceRecord = {
  selection_id: string | null
  selection_version: number | null
  forecast: number | null
  baseline: number | null
  model_tons: number | null
  recommended_basis_id: string | null
  alternative_basis_id: string | null
  message: string
  rule: string
}
export type Advice = AdviceRecord & {
  request: AdviceRequest
  status: 'compared' | 'ready' | 'unmet' | 'incomplete' | 'tied'
  unlocked_tons: number | null
  excess_tons: number | null
  cost_gap: number | null
  rows: AdviceRow[]
  upgrades: {
    from_basis_id: string
    to_basis_id: string
    premium_difference: number
    payout_difference: number
    net_difference: number
    lower_price: number | null
    upper_price: number | null
  }[]
}
// 旧版只在跟进页回看，不用旧规则重新计算。
export type LegacyAdvice = AdviceRecord & {
  request: Pick<AdviceRequest, 'insured_tons' | 'budget'> & { min_payout: number | null; stress_drop: number }
  status: 'ready' | 'incomplete' | 'unmet'
  forecast_stress: number | null
  baseline_stress: number | null
  rows: (Omit<AdviceRow, 'payout' | 'tied'> & { min_payout: number; payout_shortfall: number | null })[]
}
export type CompareInput = {
  advice_request?: AdviceRequest
  region: string
  sale_period: string
  planned_tons: number
  settlement_price: number
  local_price: number
  selection_id?: string | null
  selected_basis_id: string | null
  rows: { basis_id: string; insured_tons: number; quote_id?: string | null }[]
}
export type Comparison = {
  advice?: Advice | null
  region: string
  sale_period: string
  planned_tons: number
  selected_basis_id: string | null
  settlement_price: number
  local_price: number
  source: string
  fixings?: Fixing[]
  mean_price?: number
  rows: ComparisonRow[]
}
export type Handoff = {
  basis_id?: string | null
  handoff_id: string
  proposal_id: string
  version: number
  customer_ref: string
  quote_id: string
  actor_id: string
  channel_id?: string
  original_premium?: number
  external_premium?: number
  status: string
  draft_no: string | null
  acceptance_no: string | null
  policy_no: string | null
  reason: string | null
  updated_at: string
  receipts: {
    event_id?: string
    receipt_id: string
    status: string
    created_at: string
    reason: string | null
  }[]
  evidence: null | {
    ticker: string
    price_field: string
    fixings: Fixing[]
    mean_price: number | null
    settlement_price: number | null
    insured_tons: number
    rule_amount: number | null
    assessed_amount: number | null
    assessment_reason: string | null
    approved_amount: number | null
    assessment_decision: 'confirm_rule' | 'adjust' | null
    adjustment_amount: number | null
    checks: Record<'fixings' | 'rule' | 'assessment' | 'approval' | 'funds', boolean>
    verification_messages: string[]
    verification_summary: string
    verification_scope?: string
    data_version?: string
    paid_amount: number | null
    fund_no: string | null
    verified: boolean
    receipt_id: string
    funds: { fund_no: string; amount: number }[]
  }
}
export type Workspace = {
  scope?: 'mine' | 'team'
  bases: Basis[]
  project_id: string
  warnings?: string[]
  product: Product | null
  customers: { customer_ref: string; label: string }[]
  proposals: Proposal[]
  handoffs: Handoff[]
}
export const keyOf = (p: Proposal | Handoff) => p.proposal_id + ' · V' + p.version
export const requestId = () =>
  Array.from(crypto.getRandomValues(new Uint8Array(16)), (b) => b.toString(16).padStart(2, '0')).join('')
export const plannedTons = (quote: Quote) => quote.planned_tons
export const price = (n?: number | null) =>
  n == null || !Number.isFinite(n) ? '—' : n.toLocaleString('zh-CN', { maximumFractionDigits: 2 })
export const time = (t?: string | null) =>
  t ? new Date(t).toLocaleString('zh-CN', { timeZone: 'Asia/Shanghai', hour12: false }) : '—'
// 业务时间用于展示，实际倒计时优先采用保司返回的有效期限。
export const quoteDeadline = (q: Pick<Quote, 'valid_until' | 'expires_at'>) => q.valid_until ?? q.expires_at
export const expired = (q: Quote | ComparisonRow, now = Date.now()) =>
  q.expired ||
  q.status === 'expired' ||
  (q.status === 'quoted' && !(Date.parse(quoteDeadline(q) ?? '') > now))
export const quoteLabel = (q: Quote) =>
  expired(q) ? '报价已过期' : q.status === 'trial' ? '仅试算' : q.status === 'quoted' ? '有效报价' : '待询价'
const names: Record<string, string> = {
  unverified: '原单待核实',
  draft: '草稿已创建',
  accepted: '已受理',
  issued: '已出单',
  settled: '已结案',
  pending: '结果待查',
  supplement: '待补件',
  transferred: '已转交，待核实',
  quote_changed: '报价有变，待确认',
}
export const status = (s: string) => names[s] || '待核实'
