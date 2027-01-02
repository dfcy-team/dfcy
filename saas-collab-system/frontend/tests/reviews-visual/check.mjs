import assert from 'node:assert/strict'
import { resolve } from 'node:path'
import { build, preview } from 'vite'
import { mkdir, mkdtemp, writeFile } from 'node:fs/promises'
import { tmpdir } from 'node:os'
import { pathToFileURL } from 'node:url'

const { chromium } = await import(pathToFileURL(resolve(process.argv[2], 'playwright-core/index.mjs')))
const output = process.argv[3]
await mkdir(output, { recursive: true })
const dist = await mkdtemp(resolve(tmpdir(), 'review-visual-'))
await build({
  build: {
    outDir: dist, emptyOutDir: false, copyPublicDir: false, cssCodeSplit: false,
    rollupOptions: {
      input: resolve('tests/reviews-visual/entry.js'),
      output: { entryFileNames:'sample.js', assetFileNames:'[name][extname]' }
    }
  },
  plugins: [{
    name: 'isolated-reviews-test',
    enforce: 'pre',
    resolveId(id, importer) {
      if (id === '../../api/request' && importer?.includes('/sales-management/')) {
        return resolve('tests/reviews-visual/fixtures.js').replaceAll('\\', '/')
      }
    }
  }]
})
await writeFile(resolve(dist,'index.html'), '<meta charset="utf-8"><link rel="stylesheet" href="/style.css"><div id="app"></div><script type="module" src="/sample.js"></script>')
const server = await preview({configFile:false, build:{outDir:dist}, preview:{host:'127.0.0.1',port:0}})
const browser = await chromium.launch({ executablePath: process.env.CHROME_BIN })
try {
  const origin = server.resolvedUrls.local[0]
  const page = await browser.newPage({ viewport: { width: 1920, height: 1040 } })
  const errors = []
  page.on('pageerror', e => { errors.push(e.message); console.error(e.name, e.message) })
  await page.route('**/*', route => {
    const req = route.request()
    if (!req.url().startsWith(origin) || req.method() !== 'GET' || new URL(req.url()).pathname.startsWith('/api/')) return route.abort()
    return route.continue()
  })
  page.setDefaultTimeout(15000)
  const capture = async name => {
    await page.screenshot({ path: output + '/' + name + '.png', animations: 'disabled' })
    assert.deepEqual(errors, [])
  }
  await page.goto(origin + 'sales-management/reviews')
  await page.locator('.metrics strong').first().waitFor()
  await page.locator('#tab-list').click()
  const rows = page.locator('.el-table__row:visible')
  await rows.nth(1).waitFor()
  await capture('list')
  assert.equal(await rows.first().locator('td').count(), 6)
  const title = rows.first().locator('.review-title')
  assert.ok((await title.getAttribute('title')).length > 100)
  assert.ok((await title.boundingBox()).height <= 48)
  await page.getByPlaceholder('搜索店铺编码或名称').focus()
  await page.locator('.shop-options').waitFor()
  await page.keyboard.press('ArrowDown')
  await page.keyboard.press('Escape')
  await page.locator('.shop-options').waitFor({ state: 'hidden' })
  const box = await rows.nth(1).boundingBox()
  assert.ok(box.y + box.height <= 1040)
  await rows.first().getByRole('button', {name:'查看历史'}).click()
  await page.locator('.detail-tabs button[aria-pressed=true]').filter({hasText:'历史'}).waitFor()
  await page.locator('.el-drawer:has(.detail-tabs) .el-drawer__close-btn').click()
  await page.locator('.detail-tabs').waitFor({state:'hidden'})
  await rows.first().getByRole('button', {name:'回复预览'}).click()
  await page.locator('.draft-public textarea').waitFor()
  await capture('detail')
  assert.equal(await page.locator('.draft-internal textarea').count(), 1)
  assert.equal(await page.getByRole('button', { name: '预览', exact: true }).isDisabled(), true)
  assert.ok(Math.abs((await page.locator('.el-drawer:visible').boundingBox()).width - 680) <= 2)
  await page.keyboard.press('Escape')
  await page.locator('.el-drawer:visible').waitFor({ state: 'hidden' })
  await page.locator('#tab-products').click()
  await page.locator('.product-link').first().click()
  await page.getByRole('tab', { name: '评价分析', exact: true }).click()
  await page.locator('.comparison-grid').waitFor()
  await capture('analysis')
  assert.equal(await page.locator('.scores article').count(), 4)
  const grid = page.locator('.comparison-grid > section')
  const pos = await grid.evaluateAll(els => els.map(el => el.offsetTop))
  assert.equal(pos.length, 4)
  assert.ok(pos[0] === pos[1] && pos[1] < pos[2] && pos[2] === pos[3])
  for (const name of ['买家评价', '差评与售后']) {
    await page.getByRole('tab', { name, exact: true }).click()
    await page.locator('.buyer-row').first().waitFor()
    assert.equal(await page.locator('.persistent-summary:visible').count(), 1)
  }
  await page.getByRole('button', { name: '返回原页面' }).click()
  await page.locator('.product-link').first().waitFor()
  await page.locator('#tab-issues').click()
  await page.locator('.handover').waitFor()
  await capture('issues')
  assert.equal(await rows.first().locator('td').count(),6)
  assert.ok((await rows.nth(1).boundingBox()).y + (await rows.nth(1).boundingBox()).height <= 1040)
  await page.getByRole('button',{name:'预警记录',exact:true}).waitFor()
  await page.locator('#tab-templates').click()
  for (const [title, selector, expected] of [
    ['基础设置','.ratings select',5], ['回复管理','[data-area="reply"]',1],
    ['问题分类','.topic-line',1], ['预警设置','.event-line',8],
    ['处理时限','.time-limits .el-input-number',8], ['飞书通知','.route-line',12]
  ]) {
    const tab=page.locator('.rc nav').getByRole('button',{name:title,exact:true})
    await tab.click()
    await page.locator(selector).first().waitFor()
    assert.equal(await tab.getAttribute('aria-pressed'),'true')
    assert.equal(await page.locator(selector+':visible').count(),expected,title)
    await capture(title)
  }
  assert.deepEqual(errors, [])
} finally {
  await browser.close()
  await server.close()
}
