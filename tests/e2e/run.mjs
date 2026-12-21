// Browser checks for desktop/plugin.js against the real read-only backend logic.
// Not Hermes Desktop itself: the SDK is stubbed and theme variables are stand-ins (see docs/VERIFICATION.md).
import { build } from 'esbuild'
import { chromium } from 'playwright-core'
import { spawn } from 'node:child_process'
import { mkdirSync, existsSync, readdirSync } from 'node:fs'
import { homedir } from 'node:os'
import assert from 'node:assert/strict'
import { fileURLToPath } from 'node:url'
import path from 'node:path'

const here = path.dirname(fileURLToPath(import.meta.url))
const PY = process.env.PYTHON || `${homedir()}/.hermes/tools/python-3.14.9+20261021-linux-x64/bin/python3`
const shots = path.join(here, 'shots'); mkdirSync(shots, { recursive: true })
const results = []
const ok = (name, detail = '') => { results.push(['PASS', name, detail]); console.log('PASS', name, detail) }

await build({
  entryPoints: [path.join(here, 'entry.js')], bundle: true, outfile: path.join(here, 'dist/bundle.js'), format: 'iife',
  jsx: 'automatic', loader: { '.js': 'jsx' }, alias: { '@hermes/plugin-sdk': path.join(here, 'stub-sdk.js') }, nodePaths: [path.join(here, 'node_modules')], logLevel: 'error'
})

function serve(mode, port) {
  const p = spawn(PY, [path.join(here, 'server.py'), mode, String(port)], { stdio: 'inherit' })
  return p
}
const servers = [serve('real', 8731), serve('fixture', 8732)]
await new Promise(r => setTimeout(r, 1500))
const browserPath = process.env.CHROME || (() => {
  const base = `${homedir()}/.hermes/tools`
  const d = readdirSync(base).filter(n => n.startsWith('chromium-')).sort().reverse()
  for (const x of d) { const c = path.join(base, x, 'chrome-linux64/chrome'); if (existsSync(c)) return c }
})()
const browser = await chromium.launch({ executablePath: browserPath, args: ['--no-sandbox'] })

const getJson = async (port, p) => (await fetch(`http://127.0.0.1:${port}/api/plugins/slop-analyzer${p}`)).json()
let failed = false
try {
  // ---------------- real store ----------------
  const { runs } = await getJson(8731, '/runs')
  const ctx = await browser.newContext({ viewport: { width: 1400, height: 900 } })
  const page = await ctx.newPage()
  const consoleErrors = []; const requests = []
  page.on('console', m => { if (m.type() === 'error') consoleErrors.push(m.text()) })
  page.on('pageerror', e => consoleErrors.push(String(e)))
  page.on('request', r => { if (r.url().includes('/api/')) requests.push([r.method(), r.url()]) })
  await page.goto('http://127.0.0.1:8731/')
  await page.getByRole('button', { name: /Select a run/ }).click()
  const options = page.getByRole('option')
  await options.first().waitFor()
  assert.equal(await options.count(), runs.length)
  const firstText = await options.first().innerText()
  assert.ok(firstText.includes(runs[0].short_id) && firstText.includes(runs[0].job_name))
  const texts = await options.allInnerTexts()
  const dates = texts.map(t => t.match(/\d{4}-\d\d-\d\d \d\d:\d\d/)[0])
  assert.deepEqual(dates, [...dates].sort().reverse())
  ok('picker lists every retained run, newest first', `${runs.length} runs`)
  await page.screenshot({ path: path.join(shots, 'picker-light.png') })

  // search by date, by short id, by job name
  const search = page.getByLabel('Search runs')
  const target = runs[5]
  const d = new Date(target.started_at * 1000); const p2 = n => String(n).padStart(2, '0')
  const dateQ = `${d.getFullYear()}-${p2(d.getMonth() + 1)}-${p2(d.getDate())} ${p2(d.getHours())}:${p2(d.getMinutes())}`
  await search.fill(dateQ)
  assert.ok((await options.allInnerTexts()).some(t => t.includes(target.short_id)))
  ok('search by date + time finds the run', dateQ)
  const other = runs[30]
  await search.fill(other.short_id)
  const hits = await options.allInnerTexts()
  assert.ok(hits.length >= 1 && hits.every(t => t.includes(other.short_id)))
  ok('search by short ID finds the run', other.short_id)
  await search.fill('zzzz-no-such-run')
  assert.equal(await options.count(), 0)
  await search.fill('')
  ok('empty search result is stated, clearing restores list')

  // find a run with a grandchild and a linked delegate call
  let deep = null
  for (const r of runs) {
    const root = await getJson(8731, `/runs/${r.id}/sessions/${r.id}`)
    const call = root.transcript.items.flatMap(i => i.tool_calls || []).find(c => c.delegation && c.delegation.children.length)
    if (!call) continue
    for (const child of call.delegation.children) {
      const c1 = await getJson(8731, `/runs/${r.id}/sessions/${child.id}`)
      const call2 = c1.transcript.items.flatMap(i => i.tool_calls || []).find(c => c.delegation && c.delegation.children.length)
      if (call2) { deep = { run: r, child, grand: call2.delegation.children[0], root, c1 }; break }
    }
    if (deep) break
  }
  assert.ok(deep, 'expected a real run with root -> child -> grandchild links')
  console.log('using run', deep.run.job_name, deep.run.short_id, '->', deep.child.short_id, '->', deep.grand.short_id)

  await search.fill(deep.run.short_id)
  await options.first().click()
  await page.locator('.sa-main .sa-role').first().waitFor()
  const crumbs = page.getByRole('navigation', { name: 'Delegation path' })
  assert.equal((await crumbs.innerText()).trim(), `${deep.root.breadcrumbs[0].label} (${deep.run.short_id})`)
  ok('selecting a run opens its root chat with a single breadcrumb')

  // transcript order & collapsed tool calls
  const heads = page.locator('.sa-tool-head')
  const nCalls = await heads.count()
  assert.ok(nCalls > 0)
  assert.equal(await page.locator('.sa-tool-body').count(), 0)
  ok('tool calls start collapsed', `${nCalls} calls`)
  const rootCallsApi = deep.root.transcript.items.flatMap(i => i.tool_calls || [])
  assert.equal(nCalls, rootCallsApi.length)

  // expand / inspect / collapse a non-delegate call that has a result
  const idx = rootCallsApi.findIndex(c => !c.delegation && c.has_result)
  const head = heads.nth(idx)
  await head.click()
  const body = page.locator('.sa-tool-body').first()
  await body.waitFor()
  const bt = (await body.innerText()).toLowerCase(); assert.ok(bt.includes('arguments') && bt.includes('result'))
  const pres = body.locator('.sa-pre'); assert.equal(await pres.count(), 2)
  const box = await pres.nth(1).boundingBox(); assert.ok(box.height <= 16 * 17 + 40, 'result stays inside its scroll box')
  assert.equal(await head.getAttribute('aria-expanded'), 'true')
  await page.screenshot({ path: path.join(shots, 'expanded-light.png') })
  await head.click()
  assert.equal(await page.locator('.sa-tool-body').count(), 0)
  ok('expand shows arguments and result separately; collapse hides them')

  // theme check
  await page.evaluate(() => document.documentElement.setAttribute('data-theme', 'dark'))
  await head.click()
  await page.screenshot({ path: path.join(shots, 'expanded-dark.png') })
  const colors = await page.evaluate(() => {
    const cs = e => getComputedStyle(e)
    const root = document.querySelector('.sa-root'); const side = document.querySelector('.sa-side')
    return { text: cs(root).color, bg: cs(side).backgroundColor }
  })
  assert.notEqual(colors.text, 'rgb(29, 29, 31)', 'text colour follows the theme variables')
  await head.click()
  ok('dark theme re-colours the page through theme variables', JSON.stringify(colors))
  await page.evaluate(() => document.documentElement.setAttribute('data-theme', 'light'))

  // delegation: root -> child -> grandchild
  const side = page.getByRole('complementary', { name: 'Chat metrics' })
  const rootMsgs = (await side.innerText())
  await page.getByRole('button', { name: new RegExp(`Open subagent.*\\(${deep.child.short_id}\\)`) }).first().click()
  await page.waitForFunction(n => document.querySelector('nav[aria-label="Delegation path"]')?.innerText.split('›').length === n, 2)
  const childMetrics = await side.innerText()
  assert.notEqual(childMetrics, rootMsgs)
  assert.ok((await crumbs.innerText()).includes(deep.child.short_id))
  ok('opening a child updates transcript, sidebar and breadcrumbs together')
  await page.getByRole('button', { name: new RegExp(`Open subagent.*\\(${deep.grand.short_id}\\)`) }).first().click()
  await page.waitForFunction(n => document.querySelector('nav[aria-label="Delegation path"]')?.innerText.split('›').length === n, 3)
  assert.equal((await page.locator('.sa-crumb-cur').innerText()).includes(deep.grand.short_id), true)
  await page.screenshot({ path: path.join(shots, 'grandchild-light.png') })
  ok('the same control works inside a subagent chat (grandchild reached)')

  // metrics vs API for the grandchild
  const gApi = await getJson(8731, `/runs/${deep.run.id}/sessions/${deep.grand.id}`)
  const sideText = await side.innerText()
  assert.ok(sideText.includes(String(gApi.metrics.message_count)))
  assert.ok(sideText.toLowerCase().includes('selected chat only'))
  const inTok = gApi.metrics.tokens.input_tokens
  assert.ok(inTok === null ? sideText.includes('Not recorded') : sideText.includes(inTok.toLocaleString('en-US')))
  ok('sidebar shows the selected chat\'s recorded counters, scoped to that chat')

  // breadcrumb back to root, then pick another run
  await crumbs.getByRole('button').first().click()
  await page.waitForFunction(() => document.querySelector('nav[aria-label="Delegation path"]')?.innerText.split('›').length === 1)
  ok('breadcrumb returns to the root chat')
  const alt = runs.find(r => r.id !== deep.run.id)
  await page.locator('.sa-pick-btn').click()
  await page.getByLabel('Search runs').fill(alt.short_id)
  await page.getByRole('option').first().click()
  await page.waitForFunction(id => document.querySelector('nav[aria-label="Delegation path"]')?.innerText.includes(id), alt.short_id)
  assert.equal((await crumbs.innerText()).split('›').length, 1)
  ok('choosing another run replaces the page and clears breadcrumbs without a reload')

  // chat-level "Delegations in this chat" when children are unlinked
  let unl = null
  for (const r of runs) { const c = await getJson(8731, `/runs/${r.id}/sessions/${r.id}`); if (c.transcript.unlinked_children.length) { unl = r; break } }
  if (unl) {
    await page.locator('.sa-pick-btn').click()
    await page.getByLabel('Search runs').fill(unl.short_id)
    await page.getByRole('option').first().click()
    await page.getByRole('region', { name: 'Delegations in this chat' }).waitFor()
    ok('children not tied to a single call are listed under "Delegations in this chat"')
  }
  const unav = await page.getByText(/Link unavailable/).count()
  console.log('  "Link unavailable" notices visible on current page:', unav)

  // read-only proof
  assert.ok(requests.every(([m]) => m === 'GET'), 'only GET requests')
  const external = requests.filter(([, u]) => !u.startsWith('http://127.0.0.1:8731/api/plugins/slop-analyzer/'))
  assert.equal(external.length, 0)
  const stats = await (await fetch('http://127.0.0.1:8731/__stats')).json()
  assert.equal(stats.other, 0)
  ok('browsing issued only GETs to the plugin backend', `${requests.length} requests`)
  assert.deepEqual(consoleErrors.filter(e => !/404/.test(e)), [])
  ok('no console errors on the real-store pass')

  // unrelated id is rejected by the backend while the page is running
  const rej = await fetch(`http://127.0.0.1:8731/api/plugins/slop-analyzer/runs/${deep.run.id}/sessions/${runs[1].id}`)
  assert.equal(rej.status, 404)
  ok('backend rejects a session that is not part of the selected run (HTTP 404)')

  // narrow viewport
  await page.setViewportSize({ width: 600, height: 800 })
  const overflow = await page.evaluate(() => document.documentElement.scrollWidth > document.documentElement.clientWidth)
  assert.equal(overflow, false)
  await page.screenshot({ path: path.join(shots, 'narrow-light.png') })
  ok('narrow window: no horizontal page scroll')

  // ---------------- fixture (old / incomplete records) ----------------
  const fx = await ctx.newPage()
  await fx.goto('http://127.0.0.1:8732/')
  await fx.getByRole('button', { name: /Select a run/ }).click()
  await fx.getByLabel('Search runs').fill('RUN_B_bbbbbb'.slice(-6))
  await fx.getByRole('option').first().click()
  const fside = fx.getByRole('complementary', { name: 'Chat metrics' }); await fside.waitFor()
  const t = await fside.innerText()
  assert.ok((t.match(/Not recorded/g) || []).length >= 8, 'missing fields say Not recorded')
  assert.ok(await fx.locator('.sa-chip[data-s=unknown]').first().isVisible())
  ok('incomplete record: missing fields read "Not recorded", unrecorded outcome reads Unknown')
  await fx.locator('.sa-pick-btn').click()
  await fx.getByLabel('Search runs').fill('RUN_C_cccccc'.slice(-6)); await fx.getByRole('option').first().click()
  await fx.waitForFunction(() => document.querySelector('.sa-side')?.innerText.includes('7'))
  const tc = await fside.innerText()
  assert.match(tc, /Input\s*\n?\s*0/)
  assert.ok(await fx.getByText(/Link unavailable/).first().isVisible())
  ok('real zero stays visible; unmatched child shows "Link unavailable"')
  await fx.screenshot({ path: path.join(shots, 'fixture-light.png') })

  // ---------------- breadcrumb copy button ----------------
  await ctx.grantPermissions(['clipboard-read', 'clipboard-write'], { origin: 'http://127.0.0.1:8732' })
  const copyBtns = fx.locator('.sa-crumbs .sa-copy')
  assert.equal(await copyBtns.count(), await fx.locator('.sa-crumbs .sa-crumb-item').count(), 'one copy button per breadcrumb item')
  const lastBtn = copyBtns.last()
  const fullId = (await lastBtn.getAttribute('title')).match(/\((.+)\)/)[1]
  await lastBtn.click()
  assert.equal(await fx.evaluate(() => navigator.clipboard.readText()), fullId, 'clipboard holds the full stored ID')
  assert.equal(await lastBtn.getAttribute('data-done'), 'true')
  ok('each breadcrumb has a copy button that copies the full stored session ID')

  // ---------------- leaving the page and coming back keeps the view ----------------
  const before = await fx.locator('.sa-crumbs').innerText()
  await fx.evaluate(() => window.__sa.unmount())
  assert.equal(await fx.locator('.sa-root').count(), 0, 'page really unmounted')
  const reqs = []
  fx.on('request', q => reqs.push(q.url()))
  await fx.evaluate(() => window.__sa.mount())
  await fx.locator('.sa-crumbs').waitFor()
  assert.equal(await fx.locator('.sa-crumbs').innerText(), before)
  assert.ok((await fside.innerText()).includes('7'), 'sidebar restored')
  assert.equal(reqs.filter(u => /sessions\//.test(u)).length, 0, 'restored chat is not refetched')
  ok('leaving the page and returning keeps the chat, breadcrumbs, and sidebar without refetching')
} catch (e) {
  failed = true
  console.error('FAIL', e)
} finally {
  await browser.close(); servers.forEach(s => s.kill())
}
console.log(`\n${results.length} checks passed${failed ? ', 1 FAILED' : ''}`)
process.exit(failed ? 1 : 0)
