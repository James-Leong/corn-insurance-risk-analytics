import assert from 'node:assert/strict'
import test from 'node:test'
import { chromium } from 'playwright'
import { origin, submitLogin } from './v8-support.mjs'

const button = (page, name) => page.getByRole('button', { name, exact: true })

async function enter(t) {
  const browser = await chromium.launch({ executablePath: process.env.BROWSER_EXECUTABLE })
  t.after(() => browser.close())
  const page = await browser.newPage({ serviceWorkers: 'block' })
  page.setDefaultTimeout(15000)
  await page.route('**/*', route => new URL(route.request().url()).origin === origin
    ? route.continue() : route.abort())
  await page.goto(origin)
  await submitLogin(page)
  await page.locator('.monitor[aria-busy=false] .focus-price strong').waitFor()
  return { page }
}

async function logout(page) {
  await button(page, '退出登录').click()
  await button(page, '登录').waitFor()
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

test('期货看板按可见交易日搜索，逐日行情与 CSV 只保留同一天', async t => {
  const { page } = await enter(t)
  try {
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

test('数据中心修改止日立即隔离旧结果，重新查询后只导出所选日期', async t => {
  const { page } = await enter(t)
  try {
    const query = () => page.waitForResponse(r => new URL(r.url()).pathname === '/api/v3/data/query')
    await Promise.all([query(), button(page, "数据查询").click()])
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

test('02–04 三产区风险随选择变化，政策按国家与类别筛选，发布和生效分列', async t => {
  const { page } = await enter(t)
  try {
    await button(page, '农情与政策').click()
    const regions = page.getByLabel('选择农情区域')
    await regions.waitFor()
    const names = await regions.locator('option').allTextContents()
    assert.equal(names.length, 3)
    const locations = new Set()
    for (const [index, name] of names.entries()) {
      await regions.selectOption({ index })
      const panel = page.locator('.gg-card').filter({ has: page.locator('.gg-hazard-grid') })
      assert.ok((await panel.innerText()).includes(name.trim()))
      assert.equal(await panel.locator('.gg-hazard-grid article').count(), 4)
      const weather = await page.locator('.gg-weather-kpis').innerText()
      assert.match(weather, /观测土层/)
      locations.add(weather)
    }
    assert.ok(locations.size > 1)
    const first = page.locator('.gg-policy-event').first()
    const category = await first.locator('header .gg-badge').innerText()
    const country = await first.locator('header .gg-chip').innerText()
    await page.getByLabel('政策国家').selectOption({ label: country })
    await page.getByLabel('政策分类').selectOption({ label: category })
    await first.waitFor()
    for (const entry of await page.locator('.gg-policy-event').all()) {
      assert.equal(await entry.locator('header .gg-badge').innerText(), category)
      assert.equal(await entry.locator('header .gg-chip').innerText(), country)
      assert.ok((await entry.locator('time').innerText()).trim().length > 0)
      assert.match(await entry.locator('footer').innerText(), /生效/)
    }
    await button(first, '查看详情').click()
    await first.locator('.gg-policy-detail').waitFor()
  } finally {
    await logout(page)
  }
})

test('01 监控首页全屏指标完整显示，刷新后保持同一档位', async t => {
  const { page } = await enter(t)
  try {
    const monitor = page.locator('.monitor')
    const tier = monitor.getByLabel('保障档位')
    const options = await tier.locator('option').allTextContents()
    const index = options.findIndex(v => /2,?250/.test(v))
    assert.ok(index >= 0)
    await tier.selectOption({ index })
    const selected = await tier.inputValue()
    await page.locator('.monitor[aria-busy=false]').waitFor()
    await page.reload()
    await page.locator('.monitor[aria-busy=false] .focus-price strong').waitFor()
    assert.equal(await tier.inputValue(), selected)
    for (const [width,height] of [[1366,768],[1440,900]]) {
      await page.setViewportSize({ width,height })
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
  } finally {
    await logout(page)
  }
})
