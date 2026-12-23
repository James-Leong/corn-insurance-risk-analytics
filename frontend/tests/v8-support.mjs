import assert from 'node:assert/strict'
import { randomUUID } from 'node:crypto'
import { readFileSync } from 'node:fs'

// No implicit host or write permission. Use an isolated database behind the UI proxy.
assert.equal(process.env.V8_ACCEPTANCE, 'isolated', 'Set V8_ACCEPTANCE=isolated only for a disposable QA instance')
assert.ok(URL.canParse(process.env.APP_URL), 'Set APP_URL to the isolated local UI origin')
const url = new URL(process.env.APP_URL)
assert.ok(['localhost', '127.0.0.1', '[::1]'].includes(url.hostname) &&
  ['http:', 'https:'].includes(url.protocol) && url.port &&
  !url.username && !url.password && !url.search && !url.hash && url.pathname === '/',
'APP_URL must be a loopback origin with an explicit port and no credentials or path')
export const origin = url.origin
export const id = randomUUID
export const round = v => Math.round(v * 100) / 100
export const product = (bases, strike) => {
  const basis = bases.find(b => b.guarantee_price === strike && b.product.ticker === 'C2701')
  assert.ok(basis, 'Missing C2701 basis ' + strike)
  return basis
}

export function cleanPayload(data) {
  if (!data || typeof data !== 'object') return
  for (const [key, value] of Object.entries(data)) {
    assert.ok(!/^(persona|mock|mock_mode|test_mode|fault_mode|execution_mode|is_fixture|simulation_as_of|preset_result)$/i.test(key),
      'Unexpected integration field: ' + key)
    if (key === 'mode') assert.ok(!['timeout','mock','expired','redirect','supplement','difference'].includes(value))
    cleanPayload(value)
  }
}

export async function failureCode(response) {
  const data = await response.json().catch(() => null)
  const code = data?.detail?.code
  return new Date().toISOString() + ' ' + (/^[A-Z_]{1,64}$/.test(code) ? code : 'NO_CODE')
}

export async function request(path, { token, body, status, method = body ? 'POST' : 'GET', headers } = {}) {
  const response = await fetch(origin + '/api/v3' + path, {
    method, redirect: 'error', signal: AbortSignal.timeout(30000),
    headers: { 'Content-Type': 'application/json', ...(token && { Authorization: 'Bearer ' + token }), ...headers },
    body: JSON.stringify(body),
  })
  const expected = status ?? (body && /^\/research\/(datasets|runs|reports)$/.test(path) ? 201 : 200)
  if (![expected].flat().includes(response.status)) {
    assert.fail(method + ' ' + path.split('?')[0] + ' HTTP ' + response.status + ' ' + await failureCode(response))
  }
  if (response.status === 204) return
  const data = await response.json()
  if (response.ok) cleanPayload(data)
  return data
}

// Only the isolated runner provisions these accounts. Never log the file or form values.
export function credentials(role = 'operator') {
  let account
  try {
    account = JSON.parse(readFileSync(process.env.V8_QA_ACCOUNTS, 'utf8'))[role]
  } catch {
    assert.fail('Set V8_QA_ACCOUNTS to the private account file for this QA instance')
  }
  assert.ok(account?.username && account.password, 'Missing QA account for ' + role)
  return { username: account.username, password: account.password }
}

export async function submitLogin(page, account = credentials(), status = 200) {
  try {
    await page.getByLabel('员工账号', { exact: true }).fill(account.username)
    await page.getByLabel('密码', { exact: true }).fill(account.password)
  } catch {
    assert.fail('Unable to fill employee login form')
  }
  const [response] = await Promise.all([
    page.waitForResponse(r => r.url() === origin + '/api/v3/session' && r.request().method() === 'POST'),
    page.getByRole('button', { name: '登录', exact: true }).click(),
  ])
  assert.equal(response.status(), status)
  return response
}

export async function employee(t, role) {
  const { token, user } = await request('/session', { body: credentials(role) })
  assert.ok(token && user.project_ids?.length)
  const call = (path, body, status, headers) => request(path, { token, body, status, headers })
  const logout = () => request('/session', { token, method: 'DELETE', status: [204,401] })
  t.after(logout)
  return { call, user, logout }
}

export function terms(basis, tons = 100) {
  return { basis_id: basis.basis_id, region: basis.product.regions[0],
    sale_period: basis.product.sale_periods[0], planned_tons: 100, insured_tons: tons }
}

export async function quote(call, basis, tons = 100, route = '/quotes') {
  const body = { ...terms(basis, tons), request_id: id() }
  const response = await call(route, body)
  assert.equal(response.basis_id, basis.basis_id)
  assert.equal(response.insured_tons, tons)
  assert.equal(response.guarantee_price, basis.guarantee_price)
  return response
}

export function proposal(selectedQuote, quotes = [selectedQuote], previous) {
  const { quote_id, basis_id, region, sale_period, planned_tons, insured_tons, product_version,
    terms_version, guarantee_price } = selectedQuote
  return {
    request_id: id(), quote_id,
    selected: { basis_id, region, sale_period, planned_tons, insured_tons, product_version, terms_version, guarantee_price },
    comparison: { region, sale_period, planned_tons, settlement_price: 2100, local_price: 2100,
      selected_basis_id: basis_id, rows: quotes.map(({ basis_id, insured_tons, quote_id }) => ({ basis_id, insured_tons, quote_id })) },
    ...(previous && { proposal_id: previous.proposal_id, expected_version: previous.version }),
  }
}

export const planPath = plan => '/proposals/' + plan.proposal_id + '/' + plan.version
export const pricing = '/pricing/evaluations'
export const compare = (basis_ids, expense_rate = 0.10) =>
  ({ basis_ids, expense_rate, quantity: 100, risk_free_rate: 0.02 })
export const publication = basis_ids => ({
  basis_ids, reason: '在相同观察期和保障量下对比两档的费用与保障变化。',
  highlight: '比较相同合同均价下的保费和赔款差额。', scope: '绥化玉米五日均价保障',
  expires_at: new Date(Date.now() + 86400000).toISOString(), expected_version: 0,
})
