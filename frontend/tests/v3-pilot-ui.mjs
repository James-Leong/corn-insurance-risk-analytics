import assert from 'node:assert/strict'
import { mkdir } from 'node:fs/promises'
import { chromium } from 'playwright'
import { mode, origin } from './v3-environment.mjs'

const button = (page, name) => page.getByRole('button', { name, exact: true })
const field = (page, name) => page.getByLabel(name, { exact: true })
const demo = process.env.V7_SCREENSHOTS
const usage = '使用情况 / 撤回影响'
const suffix = value => value.slice(-6)

async function shot(page, name, focus) {
  if (!demo) return
  await mkdir(demo, { recursive: true })
  await page.evaluate(() => document.fonts.ready)
  if (focus) await focus.evaluate(el => el.scrollIntoView({ block: 'center', behavior: 'instant' }))
  else await page.evaluate(() => window.scrollTo({ top: 0, behavior: 'instant' }))
  const text = await page.locator('body').innerText()
  assert.doesNotMatch(text, /Bearer\s|\/home\/|身份证号|联系电话|@[a-z]+\.|CRM-/i)
  await page.screenshot({ path: demo + '/' + name + '.png', animations: 'disabled' })
}

async function perform(page, name, ending, method = 'POST') {
  const [response] = await Promise.all([
    page.waitForResponse(r => new URL(r.url()).pathname.endsWith(ending) && r.request().method() === method),
    button(page, name).click(),
  ])
  assert.equal(response.status(), 200, name + ' HTTP ' + response.status())
  return response.json()
}

async function enter(browser, persona, requests = []) {
  const page = await browser.newPage({ serviceWorkers: 'block', viewport: { width: 1440, height: 900 } })
  page.setDefaultTimeout(10000)
  page.on('request', req => requests.push(new URL(req.url()).pathname))
  await page.route('**/*', route => new URL(route.request().url()).origin === origin
    ? route.continue() : route.abort())
  await page.goto(origin)
  await field(page, '模拟授权岗位').selectOption(persona)
  const login = await perform(page, '进入员工工作台', '/session')
  assert.equal(login.execution_mode, 'simulation')
  assert.equal(login.user.actions.includes('product_review'), persona === 'product')
  assert.equal(login.user.actions.includes('sales'), persona !== 'product')
  await page.locator('.monitor[aria-busy=false] .focus-price strong').waitFor()
  return page
}

async function prepare(staff) {
  await button(staff, '产品定价').click()
  const comparison = await perform(staff, '测算全部档位', '/evaluations/compare')
  const table = staff.getByTestId('tier-comparison')
  const item = comparison.items.find(r => r.guarantee_price === 2250)
  await button(table, '选择 2250 档').waitFor()
  for (const r of comparison.items) {
    const row = table.locator('[data-tier="' + r.guarantee_price + '"]')
    assert.deepEqual((await row.locator('td').allInnerTexts()).slice(1, 4).map(Number),
      [r.pure_per_ton, r.reference_per_ton, r.difference_per_ton].map(v => Number(v.toFixed(4))))
    assert.match(await row.innerText(), r.eligible ? /建议采用/ : /单价不足/)
  }
  await shot(staff, '01-tiers')
  await button(table, '选择 2250 档').click()
  await staff.getByTestId('evaluation-id').getByText(item.evaluation_id).waitFor()
  await field(staff, '采用理由').fill('五日结算均价、每吨封顶 600 元。模拟保司单价高于封顶模型参考，申请独立复核。')
  const pending = await perform(staff, '提交产品评估', '/submit')
  assert.equal(pending.status, 'pending_review')
  assert.equal(pending.evaluation_id, item.evaluation_id)
  assert.ok(!pending.basis_id)
  assert.equal(await button(staff, '同意采用').count(), 0)
  assert.equal(await button(staff, '用于方案设计').count(), 0)
  return pending
}

async function review(product, pending) {
  await button(product, '产品定价').click()
  await field(product, '查询评估编号').fill(pending.evaluation_id)
  await button(product, '查看评估').click()
  await product.getByTestId('evaluation-id').getByText(pending.evaluation_id).waitFor()
  await field(product, '复核意见').fill('已复核两次模型报告与五日均价责任，仅适用于本次历史试点。')
  await shot(product, '02-review', product.getByTestId('evaluation-detail'))
  const adopted = await perform(product, '同意采用', '/review')
  assert.equal(adopted.status, 'adopted')
  assert.equal(adopted.evaluation_id, pending.evaluation_id)
  await product.getByTestId('basis-id').getByText(adopted.basis_id).waitFor()
  assert.equal(await button(product, '用于方案设计').count(), 0)
  assert.equal(await button(product, '方案设计').count(), 0)
  await shot(product, '03-adopted', product.getByTestId('evaluation-detail'))
  return adopted
}

async function checkCustomer(page, adopted) {
  await page.locator('.v-paper').waitFor()
  const text = await page.locator('body').innerText()
  assert.match(text, /3,000/)
  assert.match(text, /2,250/)
  assert.doesNotMatch(text, /CRM-|定价依据|封顶参考|模拟保司产品回执|复核意见|模型参考|采用理由|内部成本|投保交接|退出登录/)
  for (const key of ['basis_id', 'receipt_id', 'report_id', 'evaluation_id', 'reason', 'review_reason']) {
    assert.ok(!text.includes(adopted[key]), key)
  }
}

async function verifyPrinting(page, adopted, plan) {
  const print = button(page, '打印建议书')
  // Hold the version-specific check so that the native preview is tested
  // before the server responds. A failed check must require an explicit retry.
  const gate = Promise.withResolvers()
  await page.route(url => url.pathname === '/api/v3/compare', async route => {
    await gate.promise
    await route.abort('internetdisconnected')
  }, { times: 1 })
  try {
    await page.reload()
    await page.getByText(/正在核对本版例算/).waitFor()
    assert.ok(await print.isDisabled())
    await page.emulateMedia({ media: 'print' })
    await checkCustomer(page, adopted)
    const text = await page.locator('body').innerText()
    assert.ok(text.includes(plan.quote.quote_id))
    assert.match(text, /150 × 50 = 7,500 元/)
    assert.doesNotMatch(text, /暂未返回|正在核对|重试/)
    if (demo) await page.pdf({ path: demo + '/preview.pdf', format: 'A4' })
  } finally {
    await page.emulateMedia({ media: null })
    gate.resolve()
  }
  await button(page, '重新核对例算').waitFor()
  assert.ok(await print.isDisabled())
  const result = await perform(page, '重新核对例算', '/compare')
  assert.equal(result.rows.find(row => row.insured_tons === 50).payout, 7500)
  await page.evaluate(() => { window.print = () => { document.body.dataset.printed = 'yes' } })
  await print.click()
  assert.equal(await page.locator('body').getAttribute('data-printed'), 'yes')
  if (demo) await page.pdf({ path: demo + '/verified.pdf', format: 'A4' })
}

async function sell(sales, adopted) {
  assert.equal(await button(sales, '产品定价').count(), 0)
  await button(sales, '方案设计').click()
  await field(sales, '可售产品').selectOption('pilot')
  await field(sales, '保障档位').selectOption('2250')
  await field(sales, '定价依据版本').selectOption(adopted.basis_id)
  assert.equal(await field(sales, '引用测算报告').count(), 0)
  assert.equal(await button(sales, '查看定价依据').count(), 0)
  await field(sales, '保障量（吨）').selectOption('100')
  const a = await perform(sales, '获取报价', '/quotes')
  assert.equal(a.basis_id, adopted.basis_id)
  assert.equal(a.premium, 6000)
  const first = await perform(sales, '生成建议书', '/proposals')
  assert.equal(first.quote.quote_id, a.quote_id)
  await button(sales, '调整方案 · 重新询价').click()
  await field(sales, '保障量（吨）').selectOption('50')
  assert.equal(await button(sales, '保存新版本').count(), 0)
  const b = await perform(sales, '获取报价', '/quotes')
  assert.equal(b.premium, 3000)
  assert.equal(b.basis_id, a.basis_id)
  assert.notEqual(a.quote_id, b.quote_id)
  await button(sales, '保存新版本').waitFor()
  await sales.reload()
  await button(sales, '保存新版本').waitFor()
  assert.equal(await field(sales, '定价依据版本').inputValue(), adopted.basis_id)
  assert.match(await sales.getByTestId('basis-summary').innerText(), /60 元\/吨 × 50 吨 =\s*3,000 元/)
  await sales.locator('.v-result').waitFor()
  await shot(sales, '04-sales')
  const second = await perform(sales, '保存新版本', '/proposals')
  assert.equal(second.proposal_id, first.proposal_id)
  assert.equal(second.version, 2)
  assert.equal(second.quote.quote_id, b.quote_id)
  await button(sales, '打印建议书').waitFor()
  await verifyPrinting(sales, adopted, second)
  await button(sales, '全屏讲解').click()
  await sales.locator('.v-result').waitFor()
  await sales.reload()
  await sales.locator('.v-result').waitFor()
  await checkCustomer(sales, adopted)
  await button(sales, '历史回放').click()
  await sales.locator('.v-result').getByText('2,670', { exact: true }).waitFor()
  await shot(sales, '05-explain')
  await button(sales, '退出讲解').click()
  await sales.locator('.v-paper').getByText(b.quote_id, { exact: false }).waitFor()
  await sales.getByLabel('保司客户引用').selectOption({ index: 1 })
  await perform(sales, '记录意向', '/intent')
  const h = await perform(sales, '转保司投保', '/handoff')
  assert.equal(h.basis_id, adopted.basis_id)
  assert.equal(h.quote_id, b.quote_id)
  let record
  for (const status of ['accepted', 'issued', 'settled']) {
    record = await perform(sales, '按原流水查单', '/query')
    assert.equal(record.status, status)
    assert.equal(record.handoff_id, h.handoff_id)
    assert.equal(record.basis_id, adopted.basis_id)
    assert.equal(record.version, 2)
  }
  await button(sales, '核验采价与资金').click()
  await sales.locator('.v-receipt').getByText(record.evidence.fund_no, { exact: false }).first().waitFor()
  assert.deepEqual(await sales.locator('.v-stats b').allInnerTexts(), Array(4).fill('2,670'))
  await shot(sales, '06-receipt')
  return record
}

async function reuse(staff, adopted) {
  await button(staff, '刷新状态').click()
  await staff.getByTestId('basis-id').getByText(adopted.basis_id).waitFor()
  await button(staff, '用于方案设计').click()
  await field(staff, '定价依据版本').waitFor()
  assert.equal(await field(staff, '定价依据版本').inputValue(), adopted.basis_id)
  const quote = await perform(staff, '获取报价', '/quotes')
  assert.equal(quote.basis_id, adopted.basis_id)
  const plan = await perform(staff, '生成建议书', '/proposals')
  await button(staff, '查看定价依据').click()
  await staff.getByTestId('basis-id').getByText(adopted.basis_id).waitFor()
  const data = await perform(staff, usage, '/usage', 'GET')
  assert.equal(data.proposal_count, 2)
  assert.equal(data.version_count, 3)
  assert.equal(data.handoff_count, 1)
  const list = staff.getByTestId('basis-usage')
  await list.getByText(plan.proposal_id, { exact: false }).waitFor()
  await shot(staff, '07-usage', list)
  await button(list.locator('.pe-row').filter({ hasText: plan.proposal_id }), '查看建议书').click()
  await staff.locator('.v-paper').getByText(plan.quote.quote_id, { exact: false }).waitFor()
  return plan
}

async function checkWithdrawal(product, staff, sales, plan, record) {
  // Keep an already-open sales window on the unhanded plan, with intent
  // recorded before the product desk withdraws the release.
  await sales.reload()
  await button(sales, '方案与跟进').click()
  await field(sales, '建议书版本').selectOption(plan.proposal_id + ' · V1')
  await sales.getByLabel('保司客户引用').selectOption({ index: 1 })
  await perform(sales, '记录意向', '/intent')
  await button(sales, '转保司投保').waitFor()
  const totals = await perform(product, usage, '/usage', 'GET')
  assert.equal(totals.proposal_count, 2)
  assert.deepEqual(totals.items, [])
  await product.getByTestId('basis-usage').waitFor()
  assert.doesNotMatch(await product.getByTestId('basis-usage').innerText(), /PLAN-|CRM-|查看建议书/)
  await button(product, '申请撤回').click()
  await field(product, '撤回原因').fill('隔离联调结束，核对原单与未交接方案的不同处理。')
  const response = await perform(product, '确认撤回', '/withdraw')
  assert.equal(response.status, 'withdrawn')
  assert.equal(response.basis_id, plan.basis_id)
  const [blocked] = await Promise.all([
    sales.waitForResponse(r => new URL(r.url()).pathname.endsWith('/' + plan.proposal_id + '/1/handoff')),
    button(sales, '转保司投保').click(),
  ])
  assert.equal(blocked.status(), 409)
  await sales.getByRole('alert').filter({ hasText: /选择有效版本并重新询价/ }).waitFor()
  assert.equal(await button(sales, '转保司投保').count(), 0)
  await staff.reload()
  await staff.getByRole('alert').filter({ hasText: /选择有效版本并重新询价/ }).waitFor()
  assert.equal(await button(staff, '记录意向').count(), 0)
  assert.equal(await button(staff, '转保司投保').count(), 0)
  await field(sales, '建议书版本').selectOption(record.proposal_id + ' · V2')
  await button(sales, '核验采价与资金').click()
  await sales.reload()
  await sales.locator('.v-receipt').getByText(record.evidence.fund_no, { exact: false }).first().waitFor()
}

export async function verifyPilotUI(t) {
  assert.equal(mode, 'isolated')
  const browser = await chromium.launch({ executablePath: process.env.BROWSER_EXECUTABLE })
  t.after(() => browser.close())
  const salesRequests = []
  const staff = await enter(browser, 'staff')
  const pending = await prepare(staff)
  const product = await enter(browser, 'product')
  const adopted = await review(product, pending)
  const sales = await enter(browser, 'sales', salesRequests)
  const record = await sell(sales, adopted)
  const plan = await reuse(staff, adopted)
  assert.notEqual(plan.proposal_id, record.proposal_id)
  await checkWithdrawal(product, staff, sales, plan, record)
  const salesPricing = salesRequests.filter(p => p.startsWith('/api/v3/pricing/')).length
  assert.equal(salesPricing, 0)
  assert.equal(salesRequests.filter(p => p === '/api/v3/quotes').length, 2)
  t.diagnostic(JSON.stringify({ evaluation: suffix(adopted.evaluation_id), basis: suffix(adopted.basis_id),
    receipt: suffix(adopted.receipt_id), proposal: suffix(record.proposal_id), quote: suffix(record.quote_id),
    other: suffix(plan.proposal_id), handoff: suffix(record.handoff_id), policy: suffix(record.policy_no),
    settlement: suffix(record.evidence.receipt_id), fund: suffix(record.evidence.fund_no), salesPricing }))
  for (const page of [staff, product, sales]) {
    await button(page, '退出登录').click()
    await button(page, '进入员工工作台').waitFor()
  }
}
