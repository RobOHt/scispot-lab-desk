// Uses the live site like a person would, on a computer and a phone screen.
//   npm i playwright-core && node scripts/browser_check.mjs <url> [folder for screenshots]
import { chromium } from 'playwright-core'

const [, , url, folder = '.'] = process.argv
let failed = 0
const browser = await chromium.launch({ channel: 'chrome' })

async function run(name, width, height) {
  const context = await browser.newContext({ viewport: { width, height } })
  const p = await context.newPage()
  const errors = []
  p.on('pageerror', (e) => errors.push(String(e)))
  p.on('response', (r) => r.status() >= 400 && !(r.status() === 401 && r.url().endsWith('/state')) && errors.push(`${r.status()} ${r.url().slice(0, 80)}`))
  const ok = (what, good, detail = '') => { if (!good) failed++; console.log(good ? 'PASS' : 'FAIL', name, what, detail) }
  const button = (label, exact = false) => p.getByRole('button', { name: label, exact })
  const see = (text, timeout = 30_000) => p.getByText(text).first().waitFor({ timeout })
  const go = (label) => p.locator('.side').getByRole('link', { name: label }).first().click()
  const side = () => p.locator('.side').innerText()
  const shot = (what) => p.screenshot({ path: `${folder}/${name}-${what}.png` })
  const fits = () => p.evaluate(() => document.documentElement.scrollWidth <= innerWidth)
  const use = async (i) => {
    await go('Add a file')
    const file = p.locator('.file').nth(i)
    await file.waitFor()
    if (width < 800) return file.getByRole('button', { name: /^Use/ }).click()
    const from = await file.boundingBox()
    const to = await p.locator('.drop').boundingBox()
    await p.mouse.move(from.x + 60, from.y + 20)
    await p.mouse.down()
    await p.mouse.move(from.x + 80, from.y, { steps: 4 })
    await p.mouse.move(to.x + 200, to.y + 50, { steps: 12 })
    await p.mouse.up()
  }
  const answer = async () => {
    await button('Looks right, read the file').waitFor({ timeout: 45_000 })
    for (const s of await p.locator('.quiz select').all()) if ((await s.inputValue()) === '?') await s.selectOption({ index: 1 })
    await button('Looks right, read the file').click()
  }
  const settle = async () => {
    await p.locator('.changes, .choice, .calm h2').first().waitFor({ timeout: 45_000 })
    while (await p.locator('.choice').count()) { const n = await p.locator('.choice').count(); await p.locator('.choice button').first().click(); await p.waitForFunction((n) => document.querySelectorAll('.choice').length < n, n, { timeout: 15_000 }) }
    if (await button('Approve all').count()) await button('Approve all').click()
    await see('All done with this file')
  }
  try {
    await p.goto(url)
    await p.getByLabel(/Your name/).fill('Mia')
    await button('Open a practice lab').click()
    await p.locator('.file').first().waitFor()
    await shot('1-add')
    ok('add screen fits', await fits())
    await button(/^Preview/).first().click()
    ok('preview', (await p.locator('.raw li').count()) > 10)
    await p.keyboard.press('Escape')

    await use(0)
    await see('Reading the file')
    ok('goes to the file by itself', /#file-/.test(p.url()))
    await button('Looks right, read the file').waitFor({ timeout: 45_000 })
    ok('sidebar says it needs you', /Needs your answers/.test(await side()))
    await shot('2-explain')
    ok('questions fit', await fits())
    await answer()
    await p.locator('.changes').waitFor({ timeout: 45_000 })
    ok('sidebar counts what is left', /\d+ to check/.test(await side()))
    await shot('3-check')
    ok('changes fit', await fits())
    await settle()
    ok('sidebar says finished', /Finished/.test(await side()))
    await shot('4-finished')

    await use(1)
    await see('No questions this time.')
    ok('same machine again: no questions', true)
    await settle()

    // One sample twice, one unreadable value, one line printed twice.
    const text = 'Instrument: Test 5\nSample ID,Name,Type,Status,Volume (mL)\nD-1,Frog skin,Blood,Accepted,2\nD-2,Bee gut,Blood,Accepted,2\nD-1,Frog skin,Blood,Rejected,2\nD-3,Eel fin,Blood,Accepted,<LOD\nD-2,Bee gut,Blood,Accepted,2.0\n'
    await go('Add a file')
    await p.locator('input[type=file]').setInputFiles({ name: 'test.csv', mimeType: 'text/csv', buffer: Buffer.from(text) })
    await p.locator('.choice').first().waitFor({ timeout: 45_000 })
    ok('two choices, identical lines merged', (await p.locator('.choice').count()) === 2 && (await p.locator('.change').count()) === 1)
    await shot('5-choose')
    const second = await context.newPage()
    await second.goto(p.url())
    await second.locator('.choice').first().waitFor()
    await button(/^Line 5/).click()
    await p.waitForFunction(() => document.querySelectorAll('.choice').length === 1)
    await second.getByRole('button', { name: /^Line 3/ }).click()
    await second.locator('.message').waitFor({ timeout: 9000 })
    ok('a second window cannot choose differently', /already chose/.test(await second.locator('.message').innerText()))
    errors.length = 0 // the refusal above is a 409 on purpose
    await button(/^Keep the rest/).click()
    await p.waitForFunction(() => document.querySelectorAll('.change').length === 3)
    await button('Approve all').click()
    await see('All done with this file')
    ok('says how many were approved', /3 approved/.test(await p.locator('.calm').innerText()))

    await p.getByRole('link', { name: 'See the samples' }).click()
    ok('the chosen line was saved', /Rejected/.test(await p.locator('tr', { hasText: 'D-1' }).innerText()))
    await shot('6-samples')
    ok('samples fit', await fits())
    await p.goBack()
    await see('All done with this file', 5000)
    ok('Back works', true)
    await p.reload()
    await see('All done with this file', 9000)
    ok('refresh keeps your place', true)
    await go('Samples')
    await p.waitForTimeout(6000)
    await p.getByLabel('Search samples').fill('rejected')
    await p.waitForTimeout(400)
    await p.waitForFunction(() => !document.body.innerText.includes('Searching…'), null, { timeout: 15_000 })
    const rows = await p.locator('tbody tr').allInnerTexts()
    ok('search', rows.length > 0 && rows.every((r) => /Rejected/.test(r)), `${rows.length} rows`)
    await go('Machines')
    await p.locator('summary').first().click()
    await shot('7-machines')
    ok('no page errors', errors.length === 0, errors.join(' '))
  } catch (error) {
    ok('stopped', false, String(error).slice(0, 300))
    await shot('stopped')
  }
}
await Promise.all([run('computer', 1280, 800), run('phone', 390, 844)])
await browser.close()
process.exit(failed ? 1 : 0)
