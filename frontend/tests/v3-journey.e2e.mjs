import assert from 'node:assert/strict'
import { mkdir } from 'node:fs/promises'
import { chromium } from 'playwright'
import { mode, origin } from './v3-environment.mjs'

// Use only against the confirmed local demo services. Screenshots are opt-in.
assert.equal(mode, 'isolated', 'Confirm an isolated demo database, then set V3_ACCEPTANCE=isolated and APP_URL')

// Only the phone check ignores complete demo IDs. The backend uses the first
// 16 lowercase hex digits of uuid4(), including its version nibble at index 12.
const demoId = /(?<![\w-])(?:DATASET|RUN|REPORT|Q|PLAN|HO|MOCK-(?:R|D|A|P|FUND))-[a-f0-9]{12}4[a-f0-9]{3}(?![\w-])/g
const mobile = /(?:^|\D)1[3-9]\d{9}(?!\d)/
const sensitive = /\d{17}[\dX]|@[a-z]+\.|Bearer\s|\/home\/|身份证号|联系电话/i
function hasSensitiveContent(text) {
  return sensitive.test(text) || mobile.test(text.replace(demoId, ' '))
}

function checkRedactionRules() {
  const digits = ['1', '3', '0'.repeat(9)].join('')
  const suffix = digits + 'a4bcd'
  for (const prefix of ['DATASET', 'RUN', 'REPORT', 'Q', 'PLAN', 'HO', 'MOCK-R', 'MOCK-D', 'MOCK-A', 'MOCK-P', 'MOCK-FUND']) {
    const id = prefix + '-' + suffix
    assert.equal(hasSensitiveContent('（' + id + '）'), false, prefix)
    assert.ok(hasSensitiveContent(id + ' ' + digits), 'Phone beside a demo ID')
    assert.ok(hasSensitiveContent('Bearer ' + id), 'Credential containing a demo ID')
  }
  for (const value of [digits, '0'.repeat(17) + 'X', 'OTHER-' + suffix, 'EXTRA-PLAN-' + suffix,
    'PLAN-' + suffix + 'e', 'PLAN-' + suffix.slice(0, -1), 'PLAN-' + digits + 'a5bcd']) {
    assert.ok(hasSensitiveContent(value), 'Unprotected sensitive data or malformed ID')
  }
}
checkRedactionRules()

const dir = process.env.V3_SCREENSHOTS
if (dir) await mkdir(dir, { recursive: true })
const browser = await chromium.launch({ executablePath: process.env.BROWSER_EXECUTABLE })
const page = await browser.newPage({ viewport: { width: 1920, height: 1080 }, serviceWorkers: 'block' })
page.setDefaultTimeout(15000)
const button = name => page.getByRole('button', { name, exact: typeof name === 'string' })
const click = name => button(name).click()
const field = name => page.getByLabel(name)
const failures = []
page.on('pageerror', () => failures.push('pageerror'))
page.on('response', r => {
  if (r.status() >= 400) failures.push(r.status())
})
await page.route('**/*', route => new URL(route.request().url()).origin === origin
  ? route.continue() : route.abort())
async function perform(name, suffix) {
  const [response] = await Promise.all([
    page.waitForResponse(r => new URL(r.url()).pathname.endsWith(suffix) && r.request().method() === 'POST'),
    click(name),
  ])
  assert.ok(response.ok(), `${name} HTTP ${response.status()}`)
  return response.json()
}
async function shot(name, anchor) {
  assert.ok(!hasSensitiveContent(await page.locator('body').innerText()), 'sensitive content')
  if (!dir) return
  const top = anchor ? await anchor.evaluate(el => el.getBoundingClientRect().top + scrollY - 32) : 0
  await page.evaluate(y => window.scrollTo({ top: y, behavior: 'instant' }), top)
  await page.mouse.move(1, 1)
  await page.evaluate(() => document.fonts.ready.then(() => undefined))
  await page.screenshot({ path: dir + '/' + name + '.png', animations: 'disabled',
    mask: [page.locator('.v-head .v-actions span')], maskColor: '#123e36' })
}
async function detail(name, locator) {
  if (!dir) return
  assert.ok(!hasSensitiveContent(await locator.innerText()), 'sensitive content')
  await locator.screenshot({ path: dir + '/' + name + '.png', animations: 'disabled' })
}
async function experiment(label) {
  const run = await perform('运行测算', '/research/runs')
  assert.equal(run.baseline, 2208.8)
  assert.ok(run.validation.every(row => row.training_end < row.start && row.end <= '2026-10-16'))
  const [replay] = await Promise.all([
    page.waitForResponse(r => new URL(r.url()).pathname.endsWith('/runs/' + run.id + '/replay')),
    click('揭示历史回放'),
  ])
  assert.equal(replay.status(), 200)
  assert.equal((await replay.json()).actual, 2196.6)
  await field('报告名称').fill('C2701 · 五日均价 · ' + label)
  await shot('10-' + label, page.locator('section').filter({ has: button('运行测算') }).last())
  if (run.settings.factors.includes('risk')) {
    const comparison = page.locator('.rv-compare')
    assert.equal(await comparison.locator('tbody tr').count(), 3)
    assert.equal(await comparison.locator('.rv-stick').count(), run.validation.length * 3)
    await detail('10-comparison', comparison)
    await detail('10-chart', comparison.locator('.rv-bars'))
    await detail('10-model', page.locator('section').filter({ has: comparison }).last())
    await detail('10-table', comparison.getByRole('table'))
  }
  const report = await perform('保存报告', '/research/reports')
  assert.equal(report.actual, 2196.6)
  assert.equal(report.run_id, run.id)
  assert.equal(report.prediction, run.prediction)
  await button(/引用到方案设计/).waitFor()
  await shot('10-report-' + label, page.getByText(/报告已保存/))
  const { dataset_id, model_name, model_version, settings, prediction, metrics, validation } = run
  console.log(JSON.stringify({ label, dataset_id, model_name, model_version, settings, prediction, metrics,
    start: validation[0].start, end: validation.at(-1).end, report: report.id, run: run.id }))
  return report
}
async function checkScreen() {
  assert.equal(await page.locator('nav:visible').count(), 0)
  assert.ok(!/CRM-|内部成本|模型测算|配置因子|客户引用|记录意向|转保司投保|退出登录|查看报告|交接流水/.test(await page.locator('body').innerText()))
}
async function checkVersions(id) {
  const chooser = field('建议书版本')
  const selected = await chooser.inputValue()
  assert.ok(selected.includes(id))
  assert.equal((await chooser.locator('option:checked').textContent()).includes('50 吨'), true)
}

// Delay the real snapshot until after the mutation so the UI receives an older response last.
async function saveWithPendingRefresh() {
  const ready = Promise.withResolvers()
  const release = Promise.withResolvers()
  const path = url => url.pathname === '/api/v3/workspace'
  await page.route(path, async route => {
    try {
      const response = await route.fetch({ timeout: 10000 })
      assert.ok(response.ok(), 'Could not read the initial workspace')
      ready.resolve()
      await release.promise
      await route.fulfill({ response })
    } catch (error) {
      ready.reject(error)
      await route.abort()
    }
  }, { times: 1 })
  await Promise.all([page.waitForRequest(req => path(new URL(req.url()))), click('刷新工作台')])
  await ready.promise
  try {
    const saved = await perform('生成建议书', '/proposals')
    await page.locator('.v-paper').waitFor()
    return saved
  } finally {
    const delivered = page.waitForResponse(r => path(new URL(r.url())))
    release.resolve()
    await (await delivered).finished()
    await page.evaluate(() => new Promise(done => requestAnimationFrame(() => requestAnimationFrame(done))))
  }
}

async function checkSavedComparison(other, current) {
  const panel = page.getByRole('region', { name: '已保存报告对比' })
  const requests = []
  const observe = request => {
    const url = new URL(request.url())
    if (url.pathname.startsWith('/api/')) {
      requests.push([request.method(), url.pathname, url.searchParams.get('project_id')])
    }
  }
  page.on('request', observe)
  try {
    await click('对比另一份报告')
    const choice = panel.getByLabel('对照报告', { exact: true })
    // The snapshot was created by this journey. Only its other report can be selected.
    assert.deepEqual(await choice.locator('option:enabled').evaluateAll(options => options.map(o => o.value)),
      [other.id])
    assert.equal(await choice.inputValue(), other.id)
    const rows = panel.getByRole('table', { name: '同窗模型与基线对照' }).locator('tbody tr')
    await rows.nth(2).waitFor()
    assert.equal(await rows.count(), 3)
    assert.ok((await panel.innerText()).includes(current.dataset_id))
    const factors = ['当日价格', '窗口涨跌额', '价格减均线']
    const metrics = (prediction, errors) => [prediction, errors.mae, errors.rmse].map(v => v.toFixed(4))
    for (const [index, report, label, expected] of [
      [0, other, '对照', factors], [1, current, '当前', [...factors, '日变动标准差']],
    ]) {
      const row = rows.nth(index)
      assert.ok((await panel.locator('.rv-references').innerText()).includes(report.id))
      assert.equal((await row.locator('th').innerText()).replace(/\s/g, ''), label + report.id.slice(-4))
      assert.deepEqual(await row.locator('.rv-factor').allInnerTexts(), expected)
      assert.deepEqual(await row.locator('td:nth-last-child(-n+3)').allInnerTexts(),
        metrics(report.prediction, report.metrics.model))
    }
    assert.deepEqual(await panel.locator('.rv-changed').allInnerTexts(), ['日变动标准差'])
    assert.deepEqual(await panel.locator('.rv-delta b').allInnerTexts(), ['+0.3000', '+0.6614', '+0.4373'])
    assert.equal(await rows.nth(2).locator('th').innerText(), '基线')
    assert.equal(current.baseline, other.baseline)
    assert.deepEqual(current.metrics.baseline, other.metrics.baseline)
    assert.deepEqual(await rows.nth(2).locator('td:nth-last-child(-n+3)').allInnerTexts(),
      metrics(current.baseline, current.metrics.baseline))
    await click('退出对比')
    await panel.waitFor({ state: 'detached' })
    await page.locator('.rv-saved').getByText(current.id, { exact: false }).waitFor()
    assert.equal(await field('项目测算报告').inputValue(), current.id)
  } finally {
    page.off('request', observe)
  }
  // Compare full request IDs, independent of concurrent request ordering.
  assert.deepEqual(requests.sort(), [other, current].map(r =>
    ['GET', '/api/v3/research/reports/' + r.id, current.project_id]).sort())
  const [list] = await Promise.all([
    page.waitForResponse(r => new URL(r.url()).pathname === '/api/v3/research/reports'),
    page.reload(),
  ])
  const reports = (await list.json()).items.filter(r => r.dataset_id === current.dataset_id)
  assert.deepEqual(reports.map(r => r.id).sort(), [other.id, current.id].sort())
  await page.locator('.rv-saved').getByText(current.id, { exact: false }).waitFor()
}

async function checkReceiptIdentity(record) {
  const panel = page.locator('.v-receipt')
  await panel.waitFor()
  const version = record.proposal_id + ' · V' + record.version
  assert.equal(await field('建议书版本').inputValue(), version)
  const refs = await panel.locator('.receipt-refs').innerText()
  for (const ref of [version, record.handoff_id, record.policy_no, record.evidence.receipt_id]) {
    assert.ok(ref && refs.includes(ref), 'Receipt must belong to the selected proposal and handoff')
  }
  const [fund] = record.evidence.funds
  assert.equal(record.evidence.funds.length, 1)
  assert.deepEqual(await panel.locator('tbody td').allInnerTexts(),
    [fund.fund_no, record.policy_no, '10,170'])
}

async function checkReceiptViewports(record) {
  const original = page.viewportSize()
  const verify = button('核验采价与资金')
  const panel = page.locator('.v-receipt')
  const focused = locator => locator.evaluate(el => el === document.activeElement)
  try {
    for (const [width, height] of [[1366, 768], [1440, 900]]) {
      await page.setViewportSize({ width, height })
      if (width === 1366) await verify.click()
      else {
        assert.ok(await focused(verify), 'Returning to the handoff must restore focus')
        await page.keyboard.press('Enter')
      }
      await checkReceiptIdentity(record)
      assert.ok(await focused(panel.getByRole('heading', { level: 2 })))
      assert.deepEqual(await panel.locator('.v-fix b').allInnerTexts(), ['2,189', '2,189', '2,190', '2,203', '2,212'])
      const rule = (await panel.locator('.v-rule-equation').innerText()).replace(/[\s,]/g, '')
      assert.ok(rule.includes('保障价2400−均价2196.6−免赔0=203.4元/吨'))
      assert.ok(rule.includes('规则参考额=203.4元/吨×50吨=10170元'))
      assert.deepEqual(await panel.locator('.v-stats b').allInnerTexts(), Array(4).fill('10,170'))

      // Inspect the application's landing position before any screenshot, focus or scrolling helper.
      const parts = panel.locator('.v-fix > span, .v-rule-equation, .v-stats > span, tbody tr')
      const bounds = await parts.evaluateAll(async elements => {
        await document.fonts.ready
        await new Promise(done => requestAnimationFrame(() => requestAnimationFrame(done)))
        return elements.map(el => {
          const { left, right, top, bottom } = el.getBoundingClientRect()
          return el.checkVisibility({ visibilityProperty: true, opacityProperty: true }) &&
            left >= 0 && right <= innerWidth && top >= 0 && bottom <= innerHeight &&
            el.contains(document.elementFromPoint((left + right) / 2, (top + bottom) / 2))
        })
      })
      assert.deepEqual(bounds, Array(11).fill(true), `Receipt clipped at ${width}×${height}`)
      await page.keyboard.press('Tab')
      assert.ok(await focused(button('返回交接')))
      await page.keyboard.press('Enter')
      await verify.waitFor()
      assert.ok(await focused(verify))
      assert.equal(await field('建议书版本').inputValue(), record.proposal_id + ' · V' + record.version)
      const handoff = await page.locator('.follow').innerText()
      assert.ok([record.handoff_id, record.policy_no, record.quote_id].every(ref => handoff.includes(ref)))
    }
  } finally {
    await page.setViewportSize(original)
  }
}

async function checkPresentation(source, amount) {
  await click(source)
  await page.locator('.v-result').waitFor()
  const preview = await page.locator('.v-result').innerText()
  assert.equal(await page.locator('.v-result b').last().innerText(), amount)
  await click('全屏讲解')
  await checkScreen()
  assert.equal(await page.locator('.v-result').innerText(), preview)
  await page.reload()
  assert.equal(await page.locator('.v-result').innerText(), preview)
  await checkScreen()
  await click('退出讲解')
}
try {
  await page.goto(origin)
  const session = await perform(/进入员工工作台/, '/session')
  assert.ok(session.execution_mode === 'simulation', 'Use the simulated employee portal only')
  await click(/运行测算 →/)
  await click('冻结样本')
  await button('样本已冻结').waitFor()
  const a = await experiment('三因子')
  await page.locator('input[value=risk]').check()
  assert.equal(await button(/引用到方案设计/).count(), 0)
  const b = await experiment('四因子')
  assert.ok(a.dataset_id && a.dataset_id === b.dataset_id)
  assert.deepEqual({ ...a.settings, factors: [...a.settings.factors, 'risk'] }, b.settings)
  assert.notEqual(a.prediction, b.prediction)
  await click(/引用到方案设计/)
  await page.locator('.v-result').waitFor()
  assert.equal(await field('引用测算报告').inputValue(), b.id)
  const quote = await perform('获取报价', '/quotes')
  assert.equal(quote.premium, 6000)
  await button('生成建议书').waitFor()
  await shot('05-compare')
  await detail('05-table', page.locator('.scenario'))
  const original = await saveWithPendingRefresh()
  assert.ok(await page.locator('.v-paper').isVisible(), 'Late workspace response hid the saved proposal')
  assert.ok((await page.locator('.v-paper').innerText()).includes(quote.quote_id))
  assert.equal(original.report_id, b.id)
  assert.equal(original.version, 1)
  await click('全屏讲解')
  await page.locator('.v-result').waitFor()
  await checkScreen()
  const average = field('假设合同五日均价')
  await average.fill('2250.001')
  await page.getByRole('alert').waitFor()
  assert.equal(await page.locator('.v-result').count(), 0)
  await page.context().setOffline(true)
  try {
    await average.fill('2250')
    await page.getByRole('alert').getByRole('button', { name: '重试' }).waitFor()
    assert.equal(await page.locator('.v-result').count(), 0)
    await checkScreen()
  } finally {
    await page.context().setOffline(false)
  }
  await click('重试')
  await page.locator('.v-result').waitFor()
  for (const [scenario, expected, name] of [[/不赔 ·/, 0, '07-zero'], [/部分赔 ·/, 15000, '07-partial'],
    [/封顶 ·/, 60000, '07-cap'], ['历史回放', 20340, '07-history']]) {
    await click(scenario)
    await page.waitForFunction(n => Number(document.querySelectorAll('.v-result b')[1]?.innerText.replaceAll(',', '')) === n, expected)
    await checkScreen()
    await shot(name)
  }
  await page.keyboard.press('Escape')
  await checkScreen()
  await click('退出讲解')
  await click(/调整方案/)
  await field('保障量（吨）').selectOption('50')
  const newQuote = await perform('获取报价', '/quotes')
  assert.equal(newQuote.premium, 3000)
  assert.notEqual(newQuote.quote_id, quote.quote_id)
  await button('保存新版本').waitFor()
  await page.reload()
  await button('保存新版本').waitFor()
  assert.equal(await field('引用测算报告').inputValue(), b.id)
  assert.equal(await field('保障量（吨）').inputValue(), '50')
  assert.ok((await page.locator('form.v-card').innerText()).includes(newQuote.quote_id))
  const updated = await perform('保存新版本', '/proposals')
  assert.equal(updated.version, 2)
  assert.equal(updated.proposal_id, original.proposal_id)
  assert.equal(updated.report_id, b.id)
  assert.equal(updated.quote.quote_id, newQuote.quote_id)
  await click('全屏讲解')
  await page.locator('.v-result').waitFor()
  await checkScreen()
  await page.reload()
  await page.locator('.v-result').waitFor()
  await checkScreen()
  assert.ok((await page.locator('.v-paper').innerText()).includes(updated.proposal_id))
  assert.equal(await page.locator('.v-result b').nth(1).innerText(), '7,500')
  await click('退出讲解')
  await checkVersions(updated.proposal_id)
  await page.getByTestId('module-nav').getByText('保障讲解').click()
  await checkPresentation(/封顶 ·/, '30,000')
  await checkPresentation('历史回放', '10,170')
  await page.getByTestId('module-nav').getByText('方案与跟进').click()
  await click('查看报告')
  const reportChoice = field('项目测算报告')
  await page.locator('.rv-saved').waitFor()
  assert.equal(await reportChoice.inputValue(), b.id)
  await checkSavedComparison(a, b)
  // A is deliberately not the most recent report. A default-first fallback must fail.
  await reportChoice.selectOption(a.id)
  await page.locator('.rv-saved').getByText(a.id, { exact: false }).waitFor()
  await page.reload()
  await page.locator('.rv-saved').waitFor()
  assert.equal(await reportChoice.inputValue(), a.id)
  await page.getByTestId('module-nav').getByText('方案与跟进').click()
  await click('查看报告')
  await page.reload()
  await page.locator('.rv-saved').waitFor()
  assert.equal(await reportChoice.inputValue(), b.id)
  await page.getByTestId('module-nav').getByText('方案与跟进').click()
  await checkVersions(updated.proposal_id)
  await field('保司客户引用').selectOption({ index: 1 })
  await perform('记录意向', '/intent')
  await page.getByText('联调选项', { exact: true }).click()
  await field('模拟渠道情形').selectOption('timeout')
  const pending = await perform('转保司投保', '/handoff')
  assert.equal(pending.status, 'pending')
  assert.ok(!pending.acceptance_no && !pending.policy_no)
  await button('按原流水查单').waitFor()
  await shot('12-pending')
  await page.reload()
  await checkVersions(updated.proposal_id)
  let record
  for (const status of ['accepted', 'issued', 'settled']) {
    record = await perform('按原流水查单', '/query')
    assert.equal(record.status, status)
    assert.equal(record.handoff_id, pending.handoff_id)
    assert.equal(record.proposal_id, original.proposal_id)
    assert.equal(record.version, 2)
    assert.equal(record.quote_id, newQuote.quote_id)
    assert.ok(record.acceptance_no)
    if (status !== 'accepted') assert.ok(record.policy_no)
    if (status === 'accepted') {
      await page.getByText(record.acceptance_no, { exact: false }).waitFor()
      await shot('12-accepted')
    }
  }
  await button('核验采价与资金').waitFor()
  await shot('12-settled')
  await detail('12-chain', page.locator('.follow > section'))
  await checkReceiptViewports(record)
  await click('核验采价与资金')
  await checkReceiptIdentity(record)
  const evidence = record.evidence
  assert.ok(evidence.verified && evidence.verification_summary)
  assert.deepEqual(evidence.checks, { fixings: true, rule: true, assessment: true, approval: true, funds: true })
  const summary = page.getByText(evidence.verification_summary, { exact: true })
  await summary.waitFor()
  assert.equal(await page.locator('.v-receipt .v-actions .v-tag').count(), 5)
  assert.equal(evidence.insured_tons, 50)
  assert.equal(evidence.rule_amount, 10170)
  assert.equal(evidence.funds.reduce((sum, f) => sum + f.amount, 0), evidence.paid_amount)
  const numbers = async selector => (await page.locator(selector).allInnerTexts())
    .map(value => Number(value.replaceAll(',', '')))
  assert.deepEqual(await numbers('.v-fix b'), evidence.fixings.map(f => f.price))
  assert.deepEqual(await numbers('.v-stats b'), [evidence.rule_amount, evidence.assessed_amount,
    evidence.approved_amount, evidence.paid_amount])
  assert.deepEqual(await numbers('.v-table tbody td:last-child'), evidence.funds.map(f => f.amount))
  assert.equal(await page.locator('.v-table tbody tr').count(), evidence.funds.length)
  await shot('14-receipt')
  await detail('14-detail', page.locator('.v-receipt'))
  const receiptText = await page.locator('.v-receipt').innerText()
  for (const ref of [record.policy_no, record.handoff_id, evidence.receipt_id, ...evidence.funds.map(f => f.fund_no)]) {
    assert.ok(receiptText.includes(ref), 'The displayed receipt must match the original handoff and funds')
  }
  const suffix = value => value.slice(-4)
  console.log(JSON.stringify({ quote: suffix(newQuote.quote_id), acceptance: suffix(record.acceptance_no),
    policy: suffix(record.policy_no), receipt: suffix(evidence.receipt_id),
    funds: evidence.funds.map(f => suffix(f.fund_no)) }))
  console.log(JSON.stringify({ proposal: updated.proposal_id, version: updated.version, handoff: pending.handoff_id,
    rule: evidence.rule_amount, assessed: evidence.assessed_amount, approved: evidence.approved_amount,
    paid: evidence.paid_amount, amounts: evidence.funds.map(f => f.amount) }))
  await page.reload()
  await checkVersions(updated.proposal_id)
  await summary.waitFor()
  await checkReceiptIdentity(record)
  await click('退出登录')
  await button(/进入员工工作台/).waitFor()
  assert.deepEqual(failures, [])
} finally {
  await browser.close()
}
