import assert from 'node:assert/strict'
import test from 'node:test'
import { chromium } from 'playwright'
import { mode, origin } from './v3-environment.mjs'
import { verifyPilotUI } from './v3-pilot-ui.mjs'

// V3_ACCEPTANCE=isolated APP_URL=<local UI origin> node --test tests/v3-first-use.mjs
// Run v3-journey.e2e.mjs first on an empty database. The volume test saves two new proposal versions but never submits a handoff.
const isolated = { skip: mode !== 'isolated' && 'Requires V3_ACCEPTANCE=isolated and a local APP_URL' }
const button = (page, name) => page.getByRole('button', { name, exact: true })

async function enter(t) {
  const browser = await chromium.launch({ executablePath: process.env.BROWSER_EXECUTABLE })
  t.after(() => browser.close())
  const page = await browser.newPage({ serviceWorkers: 'block' })
  page.setDefaultTimeout(10000)
  await page.route('**/*', route => new URL(route.request().url()).origin === origin
    ? route.continue() : route.abort())
  await page.goto(origin)
  const [response] = await Promise.all([
    page.waitForResponse(r => new URL(r.url()).pathname === '/api/v3/workspace'),
    button(page, '进入员工工作台').click(),
  ])
  assert.equal(response.status(), 200)
  const workspace = await response.json()
  assert.equal(workspace.execution_mode, 'simulation')
  await button(page, '新建方案').first().waitFor()
  return { page, workspace }
}

async function logout(page) {
  await button(page, '退出登录').click()
  await button(page, '进入员工工作台').waitFor()
}

async function exportDates(page, control) {
  const [download] = await Promise.all([page.waitForEvent('download'), control.click()])
  const stream = await download.createReadStream()
  let csv = ''
  stream.setEncoding('utf8')
  for await (const chunk of stream) csv += chunk
  await download.delete()
  return csv.trim().split(/\r?\n/).slice(1).map(row => row.split(',')[0].replaceAll('"', ''))
}

test('期货看板按可见交易日搜索，逐日行情与 CSV 只保留同一天', isolated, async t => {
  const { page } = await enter(t)
  try {
    await button(page, '数据与测算').click()
    const [response] = await Promise.all([
      page.waitForResponse(r => new URL(r.url()).pathname === '/api/v3/decision/futures'),
      button(page, '期货看板').click(),
    ])
    assert.equal(response.status(), 200)
    const { ticker, history } = await response.json()
    assert.equal(ticker.toUpperCase(), 'C2701')
    const dates = history.slice(-60).reverse().map(row => row.date)
    const target = '2026-10-23'
    assert.equal(dates.length, 60)
    assert.equal(dates.filter(date => date === target).length, 1)

    const ledger = page.locator('.gg-ledger').filter({ hasText: '逐日行情' })
    const search = ledger.locator('input')
    const count = ledger.locator('.gg-table-title span')
    const download = button(ledger, '导出')
    assert.equal(await count.innerText(), '60 条记录')
    await search.fill(target)
    // Compare the downloaded file with the visible table, not the hidden first_seen_at field.
    const exported = await exportDates(page, download)
    const visible = await ledger.locator('tbody tr td:first-child').allInnerTexts()
    t.diagnostic(`搜索后 ${await count.innerText()}，当前页 ${visible.length} 行，CSV ${exported.length} 行`)
    assert.equal(await count.innerText(), '1 条记录')
    assert.deepEqual(visible, [target])
    assert.deepEqual(exported, [target])
    await search.clear()
    assert.equal(await count.innerText(), '60 条记录')
    assert.deepEqual(await exportDates(page, download), dates)
  } finally {
    await logout(page)
  }
})

test('数据中心修改止日立即隔离旧结果，重新查询后只导出所选日期', isolated, async t => {
  const { page } = await enter(t)
  try {
    await button(page, '数据与测算').click()
    const query = () => page.waitForResponse(r => new URL(r.url()).pathname === '/api/v3/data/query')
    await Promise.all([query(), button(page, '数据中心').click()])
    const series = page.getByLabel('选择数据指标')
    const start = page.getByLabel('样本起日')
    const end = page.getByLabel('样本止日')
    const ledger = page.locator('.gg-ledger').filter({ hasText: '观测与发布版本' })
    const download = button(ledger, '导出')
    const dates = [19, 20, 21, 22, 23].map(day => '2026-10-' + day)
    await series.selectOption('market.c2701.settlePrice')
    await start.fill(dates[0])
    async function search(expected) {
      const [result] = await Promise.all([query(), button(page, '查询').click()])
      assert.equal(result.status(), 200)
      assert.deepEqual((await result.json()).observations.map(item => item.date), expected)
      await page.locator('.gg-series-value').getByText(expected.at(-1)).waitFor()
      assert.deepEqual(await exportDates(page, download), expected)
    }
    await end.fill(dates.at(-1))
    await search(dates)
    await end.fill(dates[1])
    await end.press('Tab')
    if (await download.isVisible() && await download.isEnabled()) {
      assert.ok(!(await exportDates(page, download)).includes(dates.at(-1)), '修改止日后仍可导出旧的 10-23 行情')
    }
    assert.ok(await download.isDisabled())
    assert.ok((await page.locator('.gg-series-value').innerText()).includes('待查询'))
    assert.match(await page.locator('.gg-data-query').innerText(), /条件已变更.*重新查询/)
    assert.equal(await ledger.locator('tbody tr .gg-primary-cell').count(), 0)
    await search(dates.slice(0, 2))

    // A validation error and its retry must not reset the contract to a different series.
    await end.fill('2026-10-11')
    await button(page, '查询').click()
    const error = page.getByRole('alert').filter({ hasText: '查询起点不能晚于终点' })
    await error.waitFor()
    await button(error, '重新加载').click()
    assert.equal(await series.inputValue(), 'market.c2701.settlePrice')
    assert.ok(await end.evaluate(el => el === document.activeElement))
    assert.ok(await download.isDisabled())
    await end.fill(dates[1])
    await search(dates.slice(0, 2))
  } finally {
    await logout(page)
  }
})

for (const receipt of [false, true]) {
  const title = receipt ? '采价与资金回执' : '建议书与交接'
  test(title + '搜索无匹配时隐藏原单，清空筛选后恢复同一版本', isolated, async t => {
    const { page, workspace } = await enter(t)
    try {
      const record = workspace.handoffs.find(h => h.status === 'settled' && h.evidence?.verified && h.policy_no)
      assert.ok(record, '需要一笔已核验的模拟结案记录，请先运行 tests/v3-journey.e2e.mjs')
      const version = record.proposal_id + ' · V' + record.version
      const chooser = page.getByLabel('建议书版本', { exact: true })
      const search = page.getByLabel('按编号查找')
      const panel = page.locator(receipt ? '.v-receipt' : '.follow')
      await button(page, '方案与跟进').click()
      await chooser.selectOption(version)
      if (receipt) await button(page, '核验采价与资金').click()
      async function verifySelection() {
        await panel.waitFor()
        assert.equal(await chooser.inputValue(), version)
        const details = await panel.innerText()
        assert.ok(details.includes(record.handoff_id) && details.includes(record.policy_no))
        if (receipt) assert.ok(details.includes(record.evidence.receipt_id))
        else assert.ok(await button(page, '按原流水查单').isEnabled())
      }
      await verifySelection()
      await search.fill('NO-MATCH-DEMO')
      await search.press('Tab')
      assert.equal(await page.locator('.finder .v-line').count(), 0)
      assert.equal(await panel.isVisible(), false, '无匹配时仍显示上次所选' + title)
      assert.equal(await button(page, '按原流水查单').isVisible(), false)
      assert.equal(await chooser.inputValue(), '')
      assert.ok(await chooser.isDisabled())
      assert.match(await page.locator('.finder').getByRole('status').innerText(), /未找到匹配版本.*编号或状态/)
      assert.ok(!(await page.locator('body').innerText()).includes(record.handoff_id))
      await button(page, '清空筛选').click()
      assert.equal(await search.inputValue(), '')
      assert.ok(await chooser.isEnabled())
      await verifySelection()
      await search.fill(record.policy_no)
      const match = page.locator('.finder .v-line')
      assert.equal(await match.count(), 1)
      await match.click()
      await verifySelection()
    } finally {
      await logout(page)
    }
  })
}

test('预计售粮量按版本保存，保障量独立计费，改量后重新询价', isolated, async t => {
  const { page } = await enter(t)
  try {
    await button(page, '方案设计').click()
    await page.getByLabel('可售产品').selectOption('legacy')
    const planned = page.getByLabel('预计售粮量（吨）')
    const tons = page.getByLabel('保障量（吨）')
    const quote = button(page, '获取报价')
    const save = async (caption, path) => {
      const [response] = await Promise.all([
        page.waitForResponse(r => new URL(r.url()).pathname === '/api/v3/' + path && r.request().method() === 'POST'),
        button(page, caption).click(),
      ])
      assert.ok(response.ok(), caption + ' HTTP ' + response.status())
      return response.json()
    }
    const checkRevenue = async (revenue, total) => {
      await page.locator('.v-sale b').waitFor()
      const amount = async selector => Number((await page.locator(selector).innerText()).replace(/[,元\s]/g, ''))
      assert.equal(await amount('.v-sale b'), revenue)
      assert.equal(await amount('.scenario tr.chosen td:last-child'), total)
    }
    await planned.fill('49')
    assert.ok(await quote.isDisabled())
    assert.equal(await page.locator('.scenario').count(), 0)
    await planned.fill('125')
    await tons.selectOption('100')
    await checkRevenue(262500, 271500)
    const firstQuote = await save('获取报价', 'quotes')
    assert.equal(firstQuote.planned_tons, 125)
    assert.equal(firstQuote.premium, 6000)
    const first = await save('生成建议书', 'proposals')
    assert.equal(first.quote.planned_tons, 125)
    await page.getByRole('button', { name: /调整方案/ }).click()
    assert.equal(await planned.inputValue(), '125')
    await quote.click()
    await button(page, '保存新版本').waitFor()
    await planned.fill('75')
    assert.equal(await button(page, '保存新版本').count(), 0)
    assert.equal(await tons.inputValue(), '50')
    assert.equal(await tons.locator('option').count(), 1)
    await checkRevenue(157500, 162000)
    const secondQuote = await save('获取报价', 'quotes')
    assert.equal(secondQuote.planned_tons, 75)
    assert.equal(secondQuote.premium, 3000)
    await button(page, '保存新版本').waitFor()
    await page.reload()
    assert.equal(await planned.inputValue(), '75')
    assert.equal(await tons.inputValue(), '50')
    const second = await save('保存新版本', 'proposals')
    assert.equal(second.proposal_id, first.proposal_id)
    assert.equal(second.version, first.version + 1)
    assert.equal(second.quote.quote_id, secondQuote.quote_id)
    await page.reload()
    const paper = page.locator('.v-paper')
    await paper.getByText(/预计售粮量\s*75 吨/).waitFor()
    await button(page, '全屏讲解').click()
    await checkRevenue(157500, 162000)
    await button(page, '退出讲解').click()
    await page.getByLabel('建议书版本', { exact: true }).selectOption(first.proposal_id + ' · V' + first.version)
    await paper.getByText(/预计售粮量\s*125 吨/).waitFor()
    assert.ok((await paper.innerText()).includes(firstQuote.quote_id))
  } finally {
    await logout(page)
  }
})

test('产品定价仅提交六个参数，保存结果可只读回查，失败不复用旧保费', isolated, async t => {
  const { page } = await enter(t)
  const submitted = []
  const root = page.getByTestId('pricing-v6')
  const result = root.getByTestId('pricing-result')
  const input = name => root.getByLabel(name, { exact: true })
  const run = button(root, '开始试算')
  const path = suffix => r => new URL(r.url()).pathname === '/api/v3/pricing/' + suffix
  page.on('request', req => {
    if (req.method() === 'POST' && path('quotes')(req)) submitted.push(req.postDataJSON())
  })
  try {
    await button(page, '产品定价').click()
    await button(page, '自由试算').click()
    await root.locator('.pv-market').getByText(/C2501/).waitFor()
    assert.equal(await root.locator('form input, form select').count(), 6)
    assert.equal(await root.locator('[name=seed],[name=volatility],[name=paths],[name=trading_days]').count(), 0)
    assert.match(await root.innerText(), /50,000/)
    await input('标的').selectOption('soybean')
    await root.locator('.pv-market').getByText(/SOY-DEMO/).waitFor()
    assert.equal(Number(await input('保障价格').inputValue()), 4200)
    await input('标的').selectOption('corn')
    await root.locator('.pv-market').getByText(/C2501/).waitFor()
    assert.equal(Number(await input('保障价格').inputValue()), 2198)
    await input('采价天数').fill('0')
    assert.ok(await run.isDisabled())
    assert.ok(await root.getByRole('alert').isVisible())
    await input('采价天数').fill('5')
    assert.equal(submitted.length, 0)
    const [response] = await Promise.all([page.waitForResponse(path('quotes')), run.click()])
    assert.equal(response.status(), 200)
    const report = await response.json()
    assert.deepEqual(submitted, [{ instrument_id: 'corn', strike_price: 2198, quantity: 100,
      observation_days: 5, expense_rate: 0.1, risk_free_rate: 0.02 }])
    assert.deepEqual(report.input, submitted[0])
    await result.waitFor()
    const values = async key => result.locator('[data-plan=' + key + '] td').allInnerTexts()
    assert.deepEqual(await values('a'), ['1,824.29', '0.8300%', '50.392%', '1,641.86', '1,642.52'])
    assert.deepEqual(await values('b'), ['2,062.95', '0.9386%', '75.726%', '1,856.65', '1,857.39'])
    assert.match(await result.innerText(), /238\.66/)
    await button(root, '模拟路径').click()
    await button(root, '下一条路径').click()
    await button(root, '上一条路径').click()
    await input('费用占比').fill('2.5')
    assert.equal(await result.count(), 0)
    await page.route('**/api/v3/pricing/quotes*', route => route.fulfill({
      status: 504, json: { detail: { code: 'TIMEOUT', message: '定价服务响应超时' } },
    }), { times: 1 })
    await run.click()
    await root.getByRole('alert').filter({ hasText: '超时' }).waitFor()
    assert.equal(submitted[1].expense_rate, 0.025)
    assert.equal(await result.count(), 0)
    const [history] = await Promise.all([
      page.waitForResponse(path('reports')), button(root, '历史记录').click(),
    ])
    const index = (await history.json()).items.findIndex(r => r.report_id === report.report_id)
    assert.ok(index >= 0)
    const [detail] = await Promise.all([
      page.waitForResponse(path('reports/' + report.report_id)),
      button(root, '查看详情').nth(index).click(),
    ])
    assert.equal((await detail.json()).report_id, report.report_id)
    await result.waitFor()
    assert.match(await root.innerText(), /历史快照.*只读/)
    assert.equal(await root.locator('form').count(), 0)
    await button(root, '载入参数').click()
    await run.waitFor()
    assert.equal(await input('费用占比').inputValue(), '10')
    assert.equal(submitted.length, 2)
  } finally {
    await logout(page)
  }
})

test('监控工作台：行情、均线和供需来自各自快照，断档可恢复并下钻', isolated, async t => {
  const { page, workspace } = await enter(t)
  const monitor = page.getByRole('region', { name: '玉米价格险监控' })
  const refresh = button(page, '刷新工作台')
  const ready = () => page.locator('.monitor[aria-busy=false]').waitFor()
  const number = text => Number(text.replaceAll(',', ''))
  try {
    await ready()
    const [dashboardResponse, seriesResponse] = await Promise.all([
      page.waitForResponse(r => new URL(r.url()).pathname === '/api/v3/decision/dashboard'),
      page.waitForResponse(r => new URL(r.url()).pathname === '/api/v3/decision/futures'),
      refresh.click(),
    ])
    const dashboard = await dashboardResponse.json()
    const series = await seriesResponse.json()
    await ready()
    const { latest, history, ticker, as_of } = series
    assert.equal(ticker.toUpperCase(), workspace.product.ticker)
    const selected = dashboard.market.cards.find(c => c.is_product_contract)
    assert.equal(selected.ticker, ticker)
    assert.equal(selected.as_of, as_of)
    assert.equal(selected.settle_price, latest.settle_price)
    assert.equal(latest.settle_price, history.at(-1).settle_price)
    assert.ok((await monitor.locator('.mon-title').innerText()).includes(as_of))
    const kpis = await monitor.locator('.mon-kpis strong').allInnerTexts()
    assert.equal(number(kpis[0]), latest.settle_price)
    const peer = dashboard.market.cards.find(c => !c.is_product_contract && c.as_of === as_of)
    assert.equal(number(kpis[1]), latest.settle_price - peer.settle_price)
    assert.equal(number(kpis[2]), latest.volume)
    const supply = dashboard.supply_demand
    const ids = ['production', 'domestic_consumption', 'imports_my', 'stock_change']
    assert.deepEqual((await monitor.locator('.mon-supply strong').allInnerTexts()).map(number),
      ids.map(id => supply.metrics.find(m => m.id === id).value / 10000))
    assert.ok((await monitor.innerText()).includes(supply.published_at.slice(0, 10)))
    assert.ok((await monitor.innerText()).includes(dashboard.agri_risk.regional_observations[0].observation_date))
    const slider = monitor.getByRole('slider')
    const legend = monitor.locator('.trend .legend')
    await page.mouse.move(0, 0)
    await slider.focus()
    await page.keyboard.press('End')
    const prices = history.slice(-5).map(row => row.settle_price)
    assert.equal(number(await legend.locator('b').nth(1).innerText()), prices.reduce((a, b) => a + b, 0) / 5)
    await page.keyboard.press('ArrowLeft')
    assert.equal(await legend.locator('time').innerText(), history.at(-2).date)
    for (const [width, height] of [[1366, 768], [1440, 900], [1920, 1080]]) {
      await page.setViewportSize({ width, height })
      await button(monitor, '全屏监控').click()
      await button(monitor, '退出全屏监控').waitFor()
      // Checking only the row or the text is insufficient when an ancestor clips the numbers.
      const clipped = await monitor.locator('.mon-kpis').evaluate(async row => {
        await document.fonts.ready
        await new Promise(done => requestAnimationFrame(() => requestAnimationFrame(done)))
        const cards = [...row.querySelectorAll('button')]
        const rect = row.getBoundingClientRect()
        return cards.map(card => {
          const fields = [...card.querySelectorAll(':scope > span, :scope > strong, :scope > small')]
          return fields.length !== 3 || fields.some(field => {
            const { left, top, right, bottom, height } = field.getBoundingClientRect()
            return !height || top < Math.max(0, rect.top) || bottom > Math.min(innerHeight, rect.bottom) ||
              left < 0 || right > innerWidth || !card.contains(document.elementFromPoint((left + right) / 2, bottom - 1))
          })
        })
      })
      assert.deepEqual(clipped, [false, false, false, false], `全屏监控指标裁切 ${width}×${height}`)
      await page.keyboard.press('Escape')
      await button(monitor, '全屏监控').waitFor()
      await page.waitForFunction(() => !document.fullscreenElement)
    }
    await page.setViewportSize({ width: 1024, height: 768 })
    assert.ok(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth + 1))
    await page.route('**/api/v3/decision/futures*', route => route.fulfill({
      json: { ...series, history: [], latest: null },
    }), { times: 1 })
    await refresh.click()
    const alert = monitor.getByRole('alert')
    await alert.waitFor()
    assert.equal(await slider.count(), 0)
    assert.equal(await monitor.locator('.focus-price strong').innerText(), '—')
    await button(alert, '重新加载监控').click()
    await slider.waitFor()
    assert.equal(number(await monitor.locator('.focus-price strong').innerText()), latest.settle_price)
    await button(monitor, '期货行情详情').click()
    await page.waitForURL('**/#futures')
    await page.locator('.gg-futures-summary').waitFor()
    assert.equal(await page.getByLabel('选择期货合约').inputValue(), ticker)
    await button(page, '工作台').click()
    await ready()
    await button(monitor, '态势详情').click()
    await page.waitForURL('**/#decision')
    await page.getByRole('heading', { name: /C2701.*指定合约结算价/ }).waitFor()
  } finally {
    await logout(page)
  }
})

test('试点三窗口实操，独立复核、销售改量、客户讲解、引用反馈和撤回', isolated, verifyPilotUI)
