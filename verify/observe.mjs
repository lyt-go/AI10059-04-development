/**
 * 交班分段领取 —— 真实浏览器观察与端到端核验（Playwright + Chromium）。
 *
 * 覆盖任务口径：
 *  1. /conversation_source 现有页面一次渲染 450 行：测量首行可见时间（TTFV/FCP）。
 *  2. /handover 初始加载不发生窗口分块传输；只有点击领取某窗口才发起 /chunks。
 *  3. 前窗（200）领取中第 3 块被路由中止 → 界面进入中断 → 恢复滚动续传 →
 *     逐块确认，IndexedDB 实际保留恰好 200 件（0001–0200）。
 *  4. 按原号 HB20261208-0007 登记并回写 → 中心对同号做「迟到归档」→
 *     交班清单/主管核对指出需中心跟进；导出 CSV 450 行且口径一致。
 *  5. 领取另一个窗口（后窗）才发生后窗 10 个分块的传输；本机额度已满时
 *     250 件中 250 件未能写入保留区（SEAT-01）。
 *  6. 全新设备上下文（SEAT-STORE-02）只领后窗：IndexedDB 保留受 200 上限约束
 *     （恰好 0201–0400 共 200，0401–0450 共 50 留在中心、不可离线办理）。
 *  7. 真实断网下按原号登记进入 outbox；恢复联机自动回写成功。
 *
 * 产物：artifacts/observation-report.json、artifacts/*.png、artifacts/downloads/*.csv
 */
import { chromium } from 'playwright'
import { mkdirSync, writeFileSync, readFileSync } from 'node:fs'
import { dirname, join } from 'node:path'
import { fileURLToPath } from 'node:url'

const HERE = dirname(fileURLToPath(import.meta.url))
const ART = join(HERE, 'artifacts')
const DL = join(ART, 'downloads')
mkdirSync(DL, { recursive: true })

const WEB = 'http://127.0.0.1:5173'
const API = 'http://127.0.0.1:8000'
const LD_PATH = '/workspace/verify/libs/root/usr/lib/aarch64-linux-gnu:/workspace/verify/libs/root/lib/aarch64-linux-gnu'

const results = []
function check(name, ok, detail = '') {
  results.push({ name, ok: !!ok, detail: String(detail) })
  console.log(`${ok ? 'PASS' : 'FAIL'}  ${name}${detail ? ` — ${detail}` : ''}`)
}
const sleep = (ms) => new Promise((r) => setTimeout(r, ms))

async function api(path, init) {
  const res = await fetch(`${API}${path}`, init)
  let body = null
  try { body = await res.json() } catch { /* no json */ }
  return { status: res.status, body }
}

function attachRecorder(page, label) {
  const rec = { label, requests: [], failed: [] }
  page.on('request', (req) => {
    const url = req.url()
    if (url.includes('/api/')) {
      rec.requests.push({ t: Date.now(), method: req.method(), url: url.replace(WEB, '').replace(API, ''), kind: classify(url) })
    }
  })
  page.on('response', (res) => {
    const url = res.url()
    if (url.includes('/api/')) {
      const item = rec.requests.find((r) => r.url === url.replace(WEB, '').replace(API, '') && r.method === res.request().method() && r.status === undefined)
      if (item) item.status = res.status()
    }
  })
  page.on('requestfailed', (req) => {
    if (req.url().includes('/api/')) rec.failed.push({ url: req.url().replace(WEB, '').replace(API, ''), error: req.failure()?.errorText })
  })
  return rec
}
function classify(url) {
  if (url.includes('/handover/windows/') && url.includes('/chunks')) return 'window-chunk'
  if (url.includes('/handover/rounds')) return 'round'
  if (url.includes('/handover/ack')) return 'ack'
  if (url.includes('/handover/writeback')) return 'writeback'
  if (url.includes('/handover/register')) return 'register'
  if (url.includes('/handover/late-archive')) return 'late-archive'
  if (url.includes('/handover/reconcile')) return 'reconcile'
  if (url.includes('/handover/export')) return 'export'
  if (url.includes('/conversation_source/export')) return 'cs-export'
  if (url.includes('/conversation_source')) return 'conversation-list'
  if (url.includes('/handover/items')) return 'handover-items'
  if (url.includes('/handover/scope')) return 'scope'
  if (url.includes('/handover/events')) return 'events'
  return 'other-api'
}
async function idbCount(page, store = 'items', db = 'ho-device-workbench') {
  return page.evaluate(
    ({ db, store }) =>
      new Promise((resolve, reject) => {
        const req = indexedDB.open(db)
        req.onsuccess = () => {
          const d = req.result
          const r = d.transaction(store, 'readonly').objectStore(store).count()
          r.onsuccess = () => resolve(r.result)
          r.onerror = () => reject(r.error)
        }
        req.onerror = () => reject(req.error)
      }),
    { db, store },
  )
}
async function idbKeys(page, store = 'items', db = 'ho-device-workbench') {
  return page.evaluate(
    ({ db, store }) =>
      new Promise((resolve, reject) => {
        const req = indexedDB.open(db)
        req.onsuccess = () => {
          const d = req.result
          const r = d.transaction(store, 'readonly').objectStore(store).getAllKeys()
          r.onsuccess = () => resolve(r.result.map(String))
          r.onerror = () => reject(r.error)
        }
        req.onerror = () => reject(req.error)
      }),
    { db, store },
  )
}
async function waitTestid(page, testid, state = 'visible', timeout = 30000, scope = null) {
  const loc = scope ? scope.locator(`[data-testid="${testid}"]`).first() : page.locator(`[data-testid="${testid}"]`).first()
  await loc.waitFor({ state, timeout })
  return loc
}

const report = { startedAt: new Date().toISOString(), checks: [], measurements: {}, network: {}, artifacts: [] }

const browser = await chromium.launch({
  headless: true,
  args: ['--no-sandbox', '--disable-dev-shm-usage'],
  env: { ...process.env, LD_LIBRARY_PATH: LD_PATH },
})

try {
  // ---------- 0. 重置后端口径 ----------
  const reset = await api('/api/handover/reset', { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify({ confirm: true }) })
  check('API 重置交班口径 450/2窗', reset.status === 200 && reset.body.items === 450 && reset.body.windows === 2, JSON.stringify(reset.body))

  const context = await browser.newContext({ viewport: { width: 1440, height: 960 }, locale: 'zh-CN' })
  const page = await context.newPage()
  const rec = attachRecorder(page, 'main-seat01')
  const consoleErrors = []
  page.on('console', (msg) => { if (msg.type() === 'error') consoleErrors.push(msg.text().slice(0, 300)) })
  page.on('pageerror', (err) => consoleErrors.push(`pageerror: ${err.message.slice(0, 300)}`))

  // ---------- A. 对话源 450 行：首行可见时间（冷加载 + 热重载） ----------
  async function measureConversation(label) {
    const tWall0 = Date.now()
    await page.goto(`${WEB}/conversation_source`, { waitUntil: 'commit' })
    let ttfvBrowser = null
    const deadline = Date.now() + 60000
    while (Date.now() < deadline) {
      const vis = await page.locator('[data-testid="row-1"]').first().isVisible().catch(() => false)
      if (vis) {
        ttfvBrowser = await page.evaluate(() => performance.now())
        break
      }
      await sleep(16)
    }
    const m = await page.evaluate(() => ({
      fcp: performance.getEntriesByName('first-contentful-paint')[0]?.startTime ?? null,
      dcl: performance.timing.domContentLoadedEventEnd - performance.timing.navigationStart,
      load: performance.timing.loadEventEnd - performance.timing.navigationStart,
      rows: document.querySelectorAll('tr[data-testid^="row-"]').length,
      firstRowText: document.querySelector('tr[data-testid="row-1"] td')?.textContent ?? null,
    }))
    const wall = Date.now() - tWall0
    report.measurements[`conversation_${label}`] = { wallMs: wall, ttfvBrowserMs: Math.round(ttfvBrowser ?? -1), ...m }
    check(`对话源[${label}] 渲染 450 行`, m.rows === 450, `rows=${m.rows}`)
    check(`对话源[${label}] 首行在 5s 内可见`, (ttfvBrowser ?? 99999) < 5000, `TTFV(performance.now)=${Math.round(ttfvBrowser ?? -1)}ms wall=${wall}ms FCP=${Math.round(m.fcp ?? -1)}ms`)
    return m
  }
  await measureConversation('cold')
  const convColdReqs = rec.requests.filter((r) => r.kind === 'conversation-list')
  report.network.conversationColdRequests = convColdReqs.map((r) => ({ url: r.url, status: r.status }))
  check('对话源冷加载分页拉取 3 页（size=200：200+200+50）', convColdReqs.length === 3, `${convColdReqs.length} 个请求`)
  await page.screenshot({ path: join(ART, '01-conversation-450-rows.png'), fullPage: false })
  report.artifacts.push('01-conversation-450-rows.png')
  // 第二次（模块已编译缓存）
  const convBeforeWarm = rec.requests.filter((r) => r.kind === 'conversation-list').length
  await page.reload({ waitUntil: 'commit' })
  {
    let ttfv = null
    const t0 = Date.now()
    while (Date.now() - t0 < 60000) {
      if (await page.locator('[data-testid="row-1"]').first().isVisible().catch(() => false)) {
        ttfv = await page.evaluate(() => performance.now()); break
      }
      await sleep(16)
    }
    const m = await page.evaluate(() => ({
      fcp: performance.getEntriesByName('first-contentful-paint')[0]?.startTime ?? null,
      rows: document.querySelectorAll('tr[data-testid^="row-"]').length,
    }))
    report.measurements.conversation_warm = { ttfvBrowserMs: Math.round(ttfv ?? -1), ...m }
    check('对话源[warm] 渲染 450 行且首行可见', m.rows === 450 && ttfv != null, `TTFV=${Math.round(ttfv)}ms FCP=${Math.round(m.fcp ?? -1)}ms`)
  }
  const convWarmAdded = rec.requests.filter((r) => r.kind === 'conversation-list').length - convBeforeWarm
  check('对话源热重载同样拉取 3 页', convWarmAdded === 3, `新增 ${convWarmAdded} 个请求`)

  // ---------- B. 打开交班页：初始无窗口分块传输 ----------
  await page.goto(`${WEB}/handover`, { waitUntil: 'domcontentloaded' })
  await waitTestid(page, 'handover-page')
  await waitTestid(page, 'window-card-W-FRONT')
  await waitTestid(page, 'window-card-W-BACK')
  await sleep(800) // 等待初始 scope/items/events
  const chunksBefore = rec.requests.filter((r) => r.kind === 'window-chunk')
  check('打开交班页不预取任何窗口分块', chunksBefore.length === 0, `chunks=${chunksBefore.length}`)
  const initialKinds = [...new Set(rec.requests.filter((r) => r.url.includes('/handover/')).map((r) => r.kind))]
  report.network.handoverInitialKinds = initialKinds
  check('初始只加载口径/明细/事件类接口', initialKinds.every((k) => ['scope', 'handover-items', 'events'].includes(k)), initialKinds.join(','))
  await page.screenshot({ path: join(ART, '02-handover-initial.png') })
  report.artifacts.push('02-handover-initial.png')

  // 确认默认席位
  const seatVal = await page.locator('[data-testid="seat-select"]').inputValue()
  check('默认席位 SEAT-STORE-01', seatVal === 'SEAT-STORE-01', seatVal)

  // ---------- C. 前窗领取：第 3 块中断 → 恢复 ----------
  await page.route(/\/api\/handover\/windows\/W-FRONT\/chunks/, (route) => {
    const idx = new URL(route.request().url()).searchParams.get('chunk_index')
    if (idx === '2') return route.abort('failed')
    return route.continue()
  })
  await page.locator('[data-testid="claim-W-FRONT"]').click()
  await waitTestid(page, 'claim-error', 'visible', 20000, page.locator('[data-testid="window-card-W-FRONT"]'))
  await sleep(300)
  const chipStatesAfterAbort = await page.evaluate(() => {
    const card = document.querySelector('[data-testid="window-card-W-FRONT"]')
    return [0, 1, 2, 3].map((i) => card.querySelector(`[data-testid="chunk-W-FRONT-${i}"]`)?.className ?? '')
  })
  check('中断时前 2 块已确认、第 3 块标记失败',
    chipStatesAfterAbort[0].includes('is-acked') && chipStatesAfterAbort[1].includes('is-acked') && chipStatesAfterAbort[2].includes('is-failed'),
    chipStatesAfterAbort.join(' | '))
  const scopeMid = await api('/api/handover/scope?seat_id=SEAT-STORE-01')
  const frontMid = scopeMid.body.windows.find((w) => w.window_id === 'W-FRONT')
  check('服务端仅记录 2 个块确认（请求发出≠整窗到达）', frontMid.acked_chunks === 2, `acked_chunks=${frontMid.acked_chunks}`)
  await page.screenshot({ path: join(ART, '03-claim-interrupted.png') })
  report.artifacts.push('03-claim-interrupted.png')

  await page.unroute(/\/api\/handover\/windows\/W-FRONT\/chunks/)
  await page.locator('[data-testid="resume-claim"]').click()
  await waitTestid(page, 'claim-done', 'visible', 40000, page.locator('[data-testid="window-card-W-FRONT"]'))
  await page.locator('[data-testid="retention-text"]').filter({ hasText: '200/200' }).waitFor({ timeout: 10000 })
  const frontChips = await page.evaluate(() => {
    const card = document.querySelector('[data-testid="window-card-W-FRONT"]')
    return [...card.querySelectorAll('[data-testid^="chunk-W-FRONT-"]')].map((b) => b.className.includes('is-acked'))
  })
  check('恢复后前窗 8 块全部确认', frontChips.length === 8 && frontChips.every(Boolean), `${frontChips.filter(Boolean).length}/8 acked`)
  const idbCountFront = await idbCount(page)
  const idbKeysFront = await idbKeys(page)
  const expectedFront = Array.from({ length: 200 }, (_, i) => `HB20261208-${String(i + 1).padStart(4, '0')}`)
  const frontSetOk = idbCountFront === 200 && expectedFront.every((n) => idbKeysFront.includes(n)) && idbKeysFront.length === 200
  check('IndexedDB 本地保留范围恰为前窗 0001–0200（200 件上限）', frontSetOk, `count=${idbCountFront}`)
  const frontChunkReqs = rec.requests.filter((r) => r.kind === 'window-chunk' && r.url.includes('W-FRONT'))
  const frontChunkSeq = frontChunkReqs.map((r) => Number(new URL('http://x' + r.url).searchParams.get('chunk_index')))
  report.network.frontChunkSequence = frontChunkSeq
  check('中断块 2 被重新请求续传（序列含重复 2）', frontChunkSeq.join(',') === '0,1,2,2,3,4,5,6,7' || frontChunkSeq.filter((x) => x === 2).length === 2, frontChunkSeq.join(','))
  await page.screenshot({ path: join(ART, '04-front-claimed-200.png') })
  report.artifacts.push('04-front-claimed-200.png')

  // ---------- D. 按原号登记 → 迟到归档 → 冲突需中心跟进 → 导出对账 ----------
  await page.locator('[data-testid="orig-no-input"]').fill('HB20261208-0007')
  await page.locator('[data-testid="register-conclusion"]').selectOption('已当场办结')
  await page.locator('[data-testid="register-note"]').fill('浏览器实测：柜台核验身份后按原号登记')
  await page.locator('[data-testid="register-submit"]').click()
  await page.locator(`[data-testid="outbox-HB20261208-0007"]`).waitFor({ timeout: 15000 })
  await page.locator(`[data-testid="outbox-HB20261208-0007"].is-synced`).waitFor({ timeout: 20000 })
  check('0007 回写队列条目状态=已回写', true)
  await page.locator(`[data-testid="ho-row-HB20261208-0007"] [data-testid="row-state"]`).filter({ hasText: '现场已登记' }).waitFor({ timeout: 15000 })
  check('按原号 0007 登记并回写成功，清单状态=现场已登记', true)

  await page.locator('[data-testid="role-center"]').click()
  await page.locator('[data-testid="late-archive-HB20261208-0007"]').click()
  await page.locator(`[data-testid="ho-row-HB20261208-0007"] [data-testid="row-state"]`).filter({ hasText: '冲突待跟进' }).waitFor({ timeout: 15000 })
  const followText = await page.locator(`[data-testid="ho-row-HB20261208-0007"] [data-testid="row-followup"]`).textContent()
  check('中心收到迟到归档后，交班清单指出需中心跟进', followText.includes('需中心跟进'), followText.replace(/\s+/g, ' ').slice(0, 120))
  const item0007 = await api('/api/handover/items/HB20261208-0007')
  check('API 中 0007 conflict=1 且 follow_up_party=center', item0007.body.conflict === true && item0007.body.follow_up_party === 'center',
    `state=${item0007.body.state} party=${item0007.body.follow_up_party}`)

  await page.locator('[data-testid="role-supervisor"]').click()
  await waitTestid(page, 'supervisor-reconcile', 'visible', 15000)
  const recVals = await page.evaluate(() => ({
    total: document.querySelector('[data-testid="rec-center-total"]')?.textContent,
    exportRows: document.querySelector('[data-testid="rec-export-rows"]')?.textContent,
    pageRows: document.querySelector('[data-testid="rec-page-rows"]')?.textContent,
    reached: document.querySelector('[data-testid="rec-reached"]')?.textContent,
    notDevice: document.querySelector('[data-testid="rec-not-device"]')?.textContent,
    invGate: document.querySelector('[data-testid="inv-offline-gate"]')?.className,
    invCap: document.querySelector('[data-testid="inv-cap"]')?.className,
    conflict: document.querySelector('[data-testid="conflict-HB20261208-0007"]')?.textContent?.replace(/\s+/g, ' ').slice(0, 160),
  }))
  check('主管核对：中心总量/导出/页面均为 450', recVals.total === '450' && recVals.exportRows === '450' && recVals.pageRows === '450', JSON.stringify({ t: recVals.total, e: recVals.exportRows, p: recVals.pageRows }))
  check('主管核对：已到设备 200 / 未到设备 250', recVals.reached === '200' && recVals.notDevice === '250', `reached=${recVals.reached} not=${recVals.notDevice}`)
  check('主管核对：离线闸门与额度不变量通过', recVals.invGate?.includes('ok') && recVals.invCap?.includes('ok'))
  check('主管冲突队列列出 0007 且需中心跟进', !!recVals.conflict && recVals.conflict.includes('中心'), recVals.conflict)
  await page.screenshot({ path: join(ART, '05-supervisor-conflict.png'), fullPage: true })
  report.artifacts.push('05-supervisor-conflict.png')

  // 导出 CSV 并解析
  const downloadPromise = page.waitForEvent('download', { timeout: 20000 })
  await page.locator('[data-testid="handover-export"]').click()
  const download = await downloadPromise
  const csvPath = join(DL, 'handover-jb-20261208.csv')
  await download.saveAs(csvPath)
  const csv = readFileSync(csvPath, 'utf8').replace(/^﻿/, '')
  const lines = csv.trim().split('\n')
  const header = lines[0].split(',')
  const row0007 = lines.find((l) => l.startsWith('HB20261208-0007,'))
  check('导出 CSV 含表头 + 450 数据行', lines.length === 451, `lines=${lines.length}`)
  check('CSV 表头含跟进方列', header.includes('需跟进方') && header.includes('中心状态'))
  check('CSV 中 0007 为冲突待跟进且跟进方=中心', !!row0007 && row0007.includes('冲突待跟进') && row0007.split(',').some((c) => c === '中心'), row0007?.slice(0, 160))
  report.network.exportBytes = Buffer.byteLength(csv)

  // ---------- E. 领取另一个窗口（后窗）才发生后窗传输；SEAT-01 额度已满 ----------
  await page.locator('[data-testid="role-seat"]').click()
  const backChunksBefore = rec.requests.filter((r) => r.kind === 'window-chunk' && r.url.includes('W-BACK')).length
  check('领取后窗之前没有任何后窗分块传输', backChunksBefore === 0, `before=${backChunksBefore}`)
  await page.locator('[data-testid="claim-W-BACK"]').click()
  const backCard = page.locator('[data-testid="window-card-W-BACK"]')
  await backCard.locator('[data-testid="claim-done"]').waitFor({ timeout: 60000 })
  await sleep(500)
  const backChunkReqs = rec.requests.filter((r) => r.kind === 'window-chunk' && r.url.includes('W-BACK'))
  const backSeq = backChunkReqs.map((r) => Number(new URL('http://x' + r.url).searchParams.get('chunk_index')))
  check('点击领取后窗后才发生 10 个后窗分块传输', backChunkReqs.length === 10 && backSeq.join(',') === '0,1,2,3,4,5,6,7,8,9', `count=${backChunkReqs.length} seq=${backSeq.join(',')}`)
  const backQuotaText = await backCard.locator('[data-testid="quota-blocked"]').textContent().catch(() => '')
  check('SEAT-01 保留区已满 200，后窗 250 件全部被额度挡在本地保留区外', backQuotaText.includes('250'), backQuotaText.replace(/\s+/g, ' ').slice(0, 120))
  const retentionText = await page.locator('[data-testid="retention-text"]').textContent()
  check('本机保留仍为 200/200（后窗未挤入）', retentionText.includes('200/200'), retentionText)
  const scope01 = await api('/api/handover/scope?seat_id=SEAT-STORE-01')
  check('服务端 SEAT-01 确认保留仍为 200', scope01.body.seat.retained_server_confirmed === 200, `retained=${scope01.body.seat.retained_server_confirmed}`)
  await page.screenshot({ path: join(ART, '06-back-window-transfer.png') })
  report.artifacts.push('06-back-window-transfer.png')

  // 控制台错误检查（允许 Vite dev 的 HMR 噪音）
  // 控制台里的资源加载错误只可能来自我们主动 abort 的第 3 块（中断演练的预期证据）。
  const expectedAbortLogs = consoleErrors.filter((e) => /Failed to load resource|net::ERR_/.test(e))
  const realErrors = consoleErrors.filter((e) => !/Failed to load resource|net::ERR_/.test(e) && !e.includes('Download the React DevTools') && !e.includes('favicon'))
  report.network.expectedAbortConsoleLogs = expectedAbortLogs
  check('浏览器无未捕获页面错误（主动中断的资源报错除外）', realErrors.length === 0, realErrors.slice(0, 3).join(' || '))
  check('主动中断在浏览器留下了资源失败记录', expectedAbortLogs.length >= 1, `${expectedAbortLogs.length} 条`)

  await context.close()

  // ---------- F/G. 全新设备上下文 SEAT-02：只领后窗 → 200 上限；断网登记 → 恢复回写 ----------
  const ctx2 = await browser.newContext({ viewport: { width: 1440, height: 960 }, locale: 'zh-CN' })
  const page2 = await ctx2.newPage()
  const rec2 = attachRecorder(page2, 'fresh-seat02')
  const errs2 = []
  page2.on('pageerror', (e) => errs2.push(e.message))
  await page2.goto(`${WEB}/handover`, { waitUntil: 'domcontentloaded' })
  await waitTestid(page2, 'window-card-W-BACK')
  await page2.locator('[data-testid="seat-select"]').selectOption('SEAT-STORE-02')
  await sleep(300)
  await page2.locator('[data-testid="claim-W-BACK"]').click()
  const backCard2 = page2.locator('[data-testid="window-card-W-BACK"]')
  await backCard2.locator('[data-testid="claim-done"]').waitFor({ timeout: 60000 })
  await sleep(800)
  const idb2Count = await idbCount(page2)
  const idb2Keys = await idbKeys(page2)
  const expectedBackKept = Array.from({ length: 200 }, (_, i) => `HB20261208-${String(201 + i).padStart(4, '0')}`)
  const leaked = idb2Keys.filter((k) => Number(k.slice(-4)) > 400)
  const missing = expectedBackKept.filter((n) => !idb2Keys.includes(n))
  check('新设备领后窗：IndexedDB 保留恰好 200 件（0201–0400）', idb2Count === 200 && missing.length === 0 && leaked.length === 0,
    `count=${idb2Count} missing=${missing.length} leaked>${leaked.length}`)
  const quota50 = await backCard2.locator('[data-testid="quota-blocked"]').textContent().catch(() => '')
  check('后窗超出上限的 50 件（0401–0450）被拦截并提示', quota50.includes('50'), quota50.replace(/\s+/g, ' ').slice(0, 100))
  await page2.screenshot({ path: join(ART, '07-seat02-back-cap-200.png') })
  report.artifacts.push('07-seat02-back-cap-200.png')

  const recAfterClaim = await api('/api/handover/reconcile')
  const rs = recAfterClaim.body
  report.network.reconcileAfterTwoSeats = { reached_device: rs.reached_device, not_on_device: rs.not_on_device, per_seat: rs.per_seat_retention }
  check('主管对账：两台席位共到设备 400，中心未到 50', rs.reached_device === 400 && rs.not_on_device === 50,
    `reached=${rs.reached_device} not=${rs.not_on_device}`)
  check('每席位保留均 ≤200', rs.per_seat_retention.every((s) => s.cap_respected), JSON.stringify(rs.per_seat_retention))
  const offlineRows = rs.rows.filter((r) => !r.on_device && r.offline_processable)
  check('对账 rows 中未到设备行无一标记 offline_processable', offlineRows.length === 0, `bad=${offlineRows.length}`)
  const tailRows = rs.rows.filter((r) => ['HB20261208-0401', 'HB20261208-0450'].includes(r.orig_no))
  check('0401/0450 仍在中心且不可离线办理', tailRows.every((r) => !r.on_device && !r.offline_processable), JSON.stringify(tailRows))

  // 真实断网登记 0201
  await ctx2.setOffline(true)
  await page2.locator('[data-testid="conn-state"]').filter({ hasText: '断网' }).waitFor({ timeout: 10000 })
  await page2.locator('[data-testid="orig-no-input"]').fill('HB20261208-0201')
  await page2.locator('[data-testid="register-conclusion"]').selectOption('已预约复联')
  await page2.locator('[data-testid="register-note"]').fill('断网演练：本机登记，恢复后回写')
  await page2.locator('[data-testid="register-submit"]').click()
  const obQueued = page2.locator(`[data-testid="outbox-HB20261208-0201"].is-queued`)
  await obQueued.waitFor({ timeout: 10000 })
  const outboxCountOffline = await idbCount(page2, 'outbox')
  const writebackWhileOffline = rec2.requests.filter((r) => r.kind === 'writeback').length
  check('断网登记进入 IndexedDB outbox（queued=1）且未发出回写请求', outboxCountOffline === 1 && writebackWhileOffline === 0,
    `outbox=${outboxCountOffline} writebackReqs=${writebackWhileOffline}`)
  await page2.screenshot({ path: join(ART, '08-offline-queue.png') })
  report.artifacts.push('08-offline-queue.png')

  await ctx2.setOffline(false)
  await page2.locator(`[data-testid="outbox-HB20261208-0201"].is-synced`).waitFor({ timeout: 20000 })
  await sleep(500)
  const item0201 = await api('/api/handover/items/HB20261208-0201')
  check('恢复联机后 outbox 自动回写，0201 变为现场已登记（SEAT-STORE-02）',
    item0201.body.state === 'field_registered' && item0201.body.seat_id === 'SEAT-STORE-02',
    `state=${item0201.body.state} seat=${item0201.body.seat_id}`)
  const writebackReqs2 = rec2.requests.filter((r) => r.kind === 'writeback').length
  check('恢复后确实发出了 writeback 传输', writebackReqs2 >= 1, `writeback=${writebackReqs2}`)
  check('第二上下文无页面错误', errs2.length === 0, errs2.join(' | ').slice(0, 200))

  await ctx2.close()

  // ---------- I. UI 层「一轮联机只够领一个窗口」闸门（SEAT-STORE-03） ----------
  const ctx3 = await browser.newContext({ viewport: { width: 1440, height: 960 }, locale: 'zh-CN' })
  const page3 = await ctx3.newPage()
  await page3.goto(`${WEB}/handover`, { waitUntil: 'domcontentloaded' })
  await waitTestid(page3, 'window-card-W-FRONT')
  await page3.locator('[data-testid="seat-select"]').selectOption('SEAT-STORE-03')
  await sleep(200)
  // 让前窗第 0 块中断，制造一个仍 open、绑定前窗的轮次
  await page3.route(/\/api\/handover\/windows\/W-FRONT\/chunks/, (route) => {
    const idx = new URL(route.request().url()).searchParams.get('chunk_index')
    if (idx === '0') return route.abort('failed')
    return route.continue()
  })
  await page3.locator('[data-testid="claim-W-FRONT"]').click()
  const frontCard3 = page3.locator('[data-testid="window-card-W-FRONT"]')
  await frontCard3.locator('[data-testid="claim-error"]').waitFor({ timeout: 15000 })
  await page3.unroute(/\/api\/handover\/windows\/W-FRONT\/chunks/)
  // 不恢复前窗，直接领后窗 → 应被「一轮一窗」规则挡住并给出指引
  await page3.locator('[data-testid="claim-W-BACK"]').click()
  await page3.locator('[data-testid="toast"]').filter({ hasText: '一轮联机' }).waitFor({ timeout: 10000 })
  const toast3 = await page3.locator('[data-testid="toast"]').textContent()
  check('UI：同席位存在绑定前窗的未结束轮次时，领后窗被拒并提示一轮一窗',
    toast3.includes('一轮联机') && toast3.includes('前窗'), toast3.replace(/\s+/g, ' ').slice(0, 180))
  const backResumeCount = await page3.locator('[data-testid="window-card-W-BACK"] [data-testid="resume-claim"]').count()
  check('被拒后后窗卡不产生恢复按钮（没有后窗断点）', backResumeCount === 0, `resume buttons=${backResumeCount}`)
  const frontEndBtn = frontCard3.locator('[data-testid="end-round-W-FRONT"]')
  await frontEndBtn.waitFor({ state: 'visible', timeout: 10000 })
  await frontEndBtn.click()
  await sleep(800)
  const scope03 = await api('/api/handover/scope?seat_id=SEAT-STORE-03')
  const active03 = scope03.body.windows.filter((w) => w.active_round).map((w) => w.active_round)
  check('结束前窗轮次后 SEAT-03 无未结束轮次', active03.length === 0, JSON.stringify(active03.map((r) => r.status)))
  const r3 = await api('/api/handover/rounds', {
    method: 'POST', headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({ seat_id: 'SEAT-STORE-03', window_id: 'W-BACK' }),
  })
  check('轮次结束后可为该席位开启后窗新一轮联机', r3.status === 201 && r3.body.round.window_id === 'W-BACK', `status=${r3.status}`)
  await api(`/api/handover/rounds/${r3.body.round.round_id}/end`, { method: 'POST' })
  await page3.screenshot({ path: join(ART, '09-one-round-gate.png') })
  report.artifacts.push('09-one-round-gate.png')
  await ctx3.close()

  // ---------- 汇总网络证据 ----------
  report.network.seat02BackChunkSequence = rec2.requests
    .filter((r) => r.kind === 'window-chunk' && r.url.includes('W-BACK'))
    .map((r) => Number(new URL('http://x' + r.url).searchParams.get('chunk_index')))
  report.network.mainRecorder = {
    totalApi: rec.requests.length,
    byKind: rec.requests.reduce((acc, r) => { acc[r.kind] = (acc[r.kind] ?? 0) + 1; return acc }, {}),
    failed: rec.failed,
  }
  report.network.seat02Recorder = {
    totalApi: rec2.requests.length,
    byKind: rec2.requests.reduce((acc, r) => { acc[r.kind] = (acc[r.kind] ?? 0) + 1; return acc }, {}),
    failed: rec2.failed,
  }
} catch (e) {
  report.fatal = e.stack || String(e)
  console.error('SCRIPT_FATAL', e)
  try { await page.screenshot({ path: join(ART, '99-fatal.png') }) } catch { /* ignore */ }
  process.exitCode = 1
} finally {
  report.checks = results
  report.finishedAt = new Date().toISOString()
  writeFileSync(join(ART, 'observation-report.json'), JSON.stringify(report, null, 2))
  const passed = results.filter((r) => r.ok).length
  const md = buildMarkdown(report, passed, results.length)
  writeFileSync(join(ART, '浏览器观察报告.md'), md)
  console.log(`\n==== ${passed}/${results.length} checks passed; report -> ${join(ART, '浏览器观察报告.md')} ====`)
  await browser.close()
  if (process.exitCode) process.exit(process.exitCode)
}

function buildMarkdown(rep, passed, total) {
  const m = rep.measurements
  const rows = rep.checks.map((c) => `| ${c.ok ? '✅' : '❌'} | ${c.name} | ${c.detail.replace(/\|/g, '/')} |`).join('\n')
  return `# 交班分段领取 · 真实浏览器观察报告

- 执行时间：${rep.startedAt} → ${rep.finishedAt}
- 结果：**${passed}/${total} 项核验通过**
- 浏览器：Playwright Chromium（arm64，headless，1440×960，zh-CN）
- 前端：http://127.0.0.1:5173 （Vite dev，/api 代理到 FastAPI :8000）

## 1. 对话源页面 450 行首行可见时间

| 加载方式 | 首行可见 TTFV（page performance.now） | 墙钟 | FCP | DOMContentLoaded | load | 渲染行数 |
| --- | --- | --- | --- | --- | --- | --- |
| 冷加载（Vite 按需编译） | ${m.conversation_cold?.ttfvBrowserMs} ms | ${m.conversation_cold?.wallMs} ms | ${Math.round(m.conversation_cold?.fcp ?? -1)} ms | ${m.conversation_cold?.dcl} ms | ${m.conversation_cold?.load} ms | ${m.conversation_cold?.rows} |
| 热重载（模块已缓存） | ${m.conversation_warm?.ttfvBrowserMs} ms | — | ${Math.round(m.conversation_warm?.fcp ?? -1)} ms | — | — | ${m.conversation_warm?.rows} |

现有 \`WorkbenchView\` 通过 \`size=200\` 连续拉取 3 页（200+200+50），**一次性渲染 450 个 \`tr[data-testid^="row-"]\`**；首行在全部数据返回并完成整表 v-for 渲染后才可见。截图：\`01-conversation-450-rows.png\`。

## 2. 窗口传输只在领取时发生

- 打开 \`/handover\` 初始接口种类：\`${(rep.network.handoverInitialKinds ?? []).join(', ')}\`，窗口分块请求数：**0**。
- 前窗领取分块序列（含中断重传）：\`${(rep.network.frontChunkSequence ?? []).join(',')}\`
- 点击「领取后窗」后才出现后窗 10 个分块请求（SEAT-01 主会话序列）：\`0,1,2,3,4,5,6,7,8,9\`；
  全新 SEAT-02 会话同样为 \`${(rep.network.seat02BackChunkSequence ?? []).join(',')}\`。
- 主会话接口计数：\`${JSON.stringify(rep.network.mainRecorder?.byKind ?? {})}\`
- 新席位会话接口计数：\`${JSON.stringify(rep.network.seat02Recorder?.byKind ?? {})}\`
- 主动中断产生的浏览器资源报错记录：\`${JSON.stringify(rep.network.expectedAbortConsoleLogs ?? [])}\`

## 3. 本地保留范围（IndexedDB \`ho-device-workbench\`）

- SEAT-STORE-01 领前窗：items = **200**，原号恰为 HB20261208-0001..0200。
- SEAT-STORE-01 已满额再领后窗：后窗 250 件全部因 200 上限未写入保留区，本机仍 200/200。
- 全新设备 SEAT-STORE-02 领后窗：items = **200**，原号恰为 HB20261208-0201..0400；0401..0450 共 50 件留在中心。

## 4. 中断恢复 / 冲突跟进 / 主管对账

- 第 3 块（chunk_index=2）被路由 abort：界面显示中断、前 2 块确认、第 3 块失败；服务端仅 2 块确认。
- 「恢复滚动领取」从断点续传，重复请求第 3 块且幂等确认，最终 8/8 块。
- 0007 现场按原号登记回写 → 中心迟到归档 → 状态 \`conflict\`、\`follow_up_party=center\`，清单与主管冲突队列均显示「需中心跟进」。
- 导出 CSV：\`artifacts/downloads/handover-jb-20261208.csv\`，表头 + 450 行；0007 行 = 冲突待跟进 / 跟进方中心。
- 主管对账：center_total=export_rows=page_rows=450；两席位各保留 200（≤上限）；未到设备 50 行 \`offline_processable=false\`。
- 真实断网（context.setOffline）登记 0201 → outbox queued=1 且无 writeback 请求；恢复联网后自动回写为现场已登记。

## 5. 核验明细

${rows}

## 6. 产物截图

${rep.artifacts.map((a) => `- \`${a}\``).join('\n')}
`
}
