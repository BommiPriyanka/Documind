import assert from 'node:assert/strict'
import { readFile } from 'node:fs/promises'
import { test } from 'node:test'
import { fileURLToPath } from 'node:url'
import { chromium } from 'playwright-core'

const base = process.env.DOCUMIND_BROWSER_URL
const accountsFile = process.env.DOCUMIND_BROWSER_ACCOUNTS
const executablePath = process.env.DOCUMIND_CHROMIUM
const mailpit = process.env.DOCUMIND_BROWSER_MAILPIT_URL ?? 'http://127.0.0.1:8025'

function fixture(name) {
  return fileURLToPath(new URL('../../fixtures/' + name, import.meta.url))
}

async function signIn(page, account, path) {
  await page.goto(base + path)
  await page.getByLabel('Email').fill(account.email)
  await page.getByLabel('Password', { exact: true }).fill(account.password)
  const requestedAt = Date.now()
  await page.getByRole('button', { name: 'Sign in' }).click()
  await completeEmailCode(page, requestedAt)
}

async function completeEmailCode(page, requestedAt) {
  await page.getByRole('heading', { name: /Check your email|Verify your email/ }).waitFor()
  const deadline = Date.now() + 20_000
  let code
  while (Date.now() < deadline && !code) {
    const inbox = await fetch(mailpit + '/api/v1/messages?limit=20').then(response => response.json())
    for (const message of inbox.messages ?? []) {
      if (Date.parse(message.Created) < requestedAt) continue
      const full = await fetch(mailpit + '/api/v1/message/' + encodeURIComponent(message.ID))
        .then(response => response.json())
      const content = [full.Text, full.HTML].filter(Boolean).join(' ').replace(/<[^>]*>/g, ' ')
      code = content.match(/sign-in code is\s+([0-9]{6})/i)?.[1]
      if (code) break
    }
    if (!code) await new Promise(resolve => setTimeout(resolve, 400))
  }
  assert.ok(code, 'No sign-in code arrived in Mailpit.')
  await page.getByLabel('Verification code').fill(code)
  await page.getByRole('button', { name: 'Verify and sign in' }).click()
}

async function upload(page, filename, kind) {
  await page.goto(base + '/upload')
  await page.getByLabel('Document type').selectOption(kind)
  await page.locator('input[type=file]').setInputFiles(fixture(filename))
  await page.getByRole('button', { name: 'Upload and read PDF' }).click()
  await page.getByRole('heading', { name: filename, exact: true }).waitFor()
  await page.getByRole('status').and(page.getByText('Ready', { exact: true })).waitFor()
}

test('invoice upload, cited Q&A, workflow, and authorized finance decision', { timeout: 90_000 }, async () => {
  assert.ok(base && accountsFile && executablePath,
    'Set DOCUMIND_BROWSER_URL, DOCUMIND_BROWSER_ACCOUNTS, and DOCUMIND_CHROMIUM for an isolated test instance.')
  const accounts = JSON.parse(await readFile(accountsFile, 'utf8'))
  const browser = await chromium.launch({ executablePath })
  try {
    const analyst = await browser.newPage()
    analyst.setDefaultTimeout(15_000)
    await signIn(analyst, accounts.analyst, '/')
    await analyst.getByRole('heading', { name: 'Overview' }).waitFor()
    assert.match(await analyst.getByRole('link', { name: /^Documents/ }).innerText(), /0$/)
    await upload(analyst, 'PO-9001-scanned.pdf', 'purchase_order')
    await upload(analyst, 'INV-1001-digital.pdf', 'invoice')
    const invoiceUrl = analyst.url()

    await analyst.getByRole('link', { name: 'Ask about document' }).click()
    await analyst.getByLabel('Question', { exact: true }).fill('What is the total on this invoice?')
    await analyst.getByRole('button', { name: 'Ask question' }).click()
    await analyst.getByText('₹12,000', { exact: true }).waitFor()
    await analyst.getByRole('link', { name: 'INV-1001-digital.pdf · Page 2' }).click()
    assert.equal(await analyst.locator('mark').innerText(), 'Total: INR 12000')
    await analyst.goto(base + '/assistant?scope=pair')
    await analyst.getByLabel('Invoice', { exact: true }).selectOption({ label: 'INV-1001-digital.pdf' })
    await analyst.getByLabel('Purchase order', { exact: true }).selectOption({ label: 'PO-9001-scanned.pdf' })
    await analyst.getByRole('button', { name: 'Check invoice against PO' }).click()
    await analyst.getByText(/bills 2 more units/).waitFor()
    await analyst.locator('.assistant-evidence').getByRole('link', { name: /PO-9001-scanned.pdf/ }).first().waitFor()
    await analyst.goto(invoiceUrl)
    await analyst.getByRole('link', { name: 'Start workflow' }).click()
    await analyst.getByRole('button', { name: 'Start workflow' }).click()
    await analyst.getByRole('status').and(analyst.getByText('Awaiting finance review', { exact: true })).waitFor()
    await analyst.getByText(/invoice total is ₹2,000 higher/).waitFor()
    assert.match(await analyst.locator('.workflow-timeline').innerText(), /Queued.*Extracting.*Matching.*Investigating/s)
    const workflowUrl = analyst.url()

    const reviewer = await browser.newPage()
    reviewer.setDefaultTimeout(15_000)
    await signIn(reviewer, accounts.reviewer, '/reviews')
    await reviewer.getByRole('link', { name: 'INV-1001-digital.pdf', exact: true }).click()
    const caseUrl = reviewer.url()
    await reviewer.goto(base + '/reviews')
    await reviewer.getByLabel('Assignment').selectOption('unassigned')
    const filteredQueue = reviewer.url()
    await reviewer.getByRole('link', { name: 'INV-1001-digital.pdf', exact: true }).click()
    await reviewer.reload()
    await reviewer.getByRole('button', { name: 'Back', exact: true }).click()
    await reviewer.getByRole('heading', { name: 'Review queue' }).waitFor()
    assert.equal(reviewer.url(), filteredQueue)
    assert.equal(await reviewer.getByLabel('Assignment').inputValue(), 'unassigned')

    await reviewer.goto(caseUrl)
    await reviewer.getByRole('button', { name: 'Back', exact: true }).click()
    await reviewer.getByRole('heading', { name: 'Review queue' }).waitFor()
    assert.equal(reviewer.url(), base + '/reviews')

    await analyst.goto(caseUrl)
    await analyst.getByRole('heading', { name: 'Cumulative PO billing' }).waitFor()
    await analyst.getByLabel('Finance reviewer').selectOption({ label: accounts.reviewer.email })
    await analyst.getByLabel('Due date').fill('2025-01-02')
    await analyst.getByRole('button', { name: 'Save assignment' }).click()
    await analyst.getByText(accounts.reviewer.email + ' · Due 2025-01-02', { exact: true }).waitFor()
    await reviewer.goto(base + '/reviews')
    await reviewer.getByLabel('Assignment').selectOption('mine')
    await reviewer.getByRole('link', { name: 'INV-1001-digital.pdf', exact: true }).click()
    await reviewer.getByLabel('Ask an analyst').selectOption({ label: accounts.analyst.email })
    const sources = reviewer.getByLabel('Finding citation')
    const quantity = await sources.locator('option').filter({ hasText: /quantity.*Invoice page/i }).first().getAttribute('value')
    await sources.selectOption(quantity)
    await reviewer.getByLabel('Question', { exact: true }).fill('Can you confirm the additional keyboards?')
    await reviewer.getByRole('button', { name: 'Send question' }).click()
    await reviewer.getByText('Can you confirm the additional keyboards?', { exact: true }).waitFor()
    await analyst.goto(base + '/reviews')
    await analyst.getByLabel('Assignment').selectOption('questions')
    await analyst.getByRole('link', { name: 'INV-1001-digital.pdf', exact: true }).click()
    await analyst.getByLabel('Response', { exact: true }).fill('The invoice lists twelve keyboards.')
    await analyst.getByRole('button', { name: 'Save response' }).click()
    await analyst.getByText('The invoice lists twelve keyboards.', { exact: true }).waitFor()
    await analyst.locator('.assistant-evidence').getByRole('link', { name: /INV-1001-digital.pdf · Page/ }).click()
    await analyst.locator('mark').waitFor()
    await analyst.goto(workflowUrl)
    await reviewer.reload()
    await reviewer.getByText('The invoice lists twelve keyboards.', { exact: true }).waitFor()
    await reviewer.getByLabel('Decision', { exact: true }).selectOption('correction_requested')
    await reviewer.getByLabel('Reason', { exact: true }).fill('Synthetic test: verify the two extra keyboards.')
    await reviewer.getByRole('button', { name: 'Record decision' }).click()
    await reviewer.getByText('Synthetic test: verify the two extra keyboards.', { exact: true }).waitFor()
    await analyst.getByRole('status').and(analyst.getByText('Completed', { exact: true })).waitFor()
    await analyst.reload()
    await analyst.getByRole('heading', { name: 'Finance decision' }).waitFor()
    assert.equal(analyst.url(), workflowUrl)
    assert.match(await analyst.locator('.workflow-timeline').innerText(), /authorized finance reviewer/)

    const downloaded = reviewer.waitForEvent('download')
    await reviewer.getByRole('link', { name: 'Export CSV' }).click()
    const file = await downloaded
    assert.match(file.suggestedFilename(), /^documind-comparison-\d+\.csv$/)
    assert.match(await readFile(await file.path(), 'utf8'), /correction_requested.*reviewer@browser.example.test/)

    await analyst.goto(base + '/documents?q=INV-1001&kind=invoice')
    await analyst.getByRole('link', { name: 'INV-1001-digital.pdf', exact: true }).click()
    await analyst.getByRole('button', { name: 'Page text', exact: true }).click()
    await analyst.getByRole('button', { name: 'Back', exact: true }).click()
    await analyst.getByRole('link', { name: 'INV-1001-digital.pdf', exact: true }).waitFor()
    assert.equal(analyst.url(), base + '/documents?q=INV-1001&kind=invoice')

    await analyst.goto(invoiceUrl)
    await analyst.getByText('Correct extracted data or view history', { exact: true }).click()
    await analyst.getByLabel('Correction target').selectOption('1')
    await analyst.getByLabel('Field', { exact: true }).selectOption('quantity')
    await analyst.getByLabel('Corrected value').fill('11')
    await analyst.getByLabel('Reason', { exact: true }).fill('Synthetic test: verified eleven billed keyboards.')
    await analyst.getByRole('button', { name: 'Save correction' }).click()
    await analyst.getByText('Correction saved.', { exact: true }).waitFor()
    await analyst.getByRole('link', { name: 'Compare with PO' }).click()
    await analyst.getByRole('radio', { name: /PO-9001/ }).check()
    await analyst.getByLabel('Include a goods receipt').check()
    await analyst.getByLabel('Receipt reference').fill('GRN-9001')
    await analyst.getByLabel('Receipt date').fill('2026-12-01')
    await analyst.getByLabel(/Received for line 1/).fill('9')
    await analyst.getByRole('button', { name: 'Compare and save' }).click()
    await analyst.getByRole('heading', { name: 'Three-way comparison' }).waitFor()
    await analyst.getByText(/11 units billed against 9 received/).waitFor()
    await analyst.reload()
    await analyst.getByText('GRN-9001 · 2026-12-01', { exact: true }).waitFor()
    await analyst.getByRole('button', { name: 'Back', exact: true }).click()
    await analyst.getByRole('heading', { name: 'INV-1001-digital.pdf', exact: true }).waitFor()
    assert.equal(analyst.url(), invoiceUrl)
  } finally {
    await browser.close()
  }
})

test('personal signup and document comparison stay usable on mobile', {
  skip: process.env.DOCUMIND_PUBLIC_SIGNUP !== '1', timeout: 90_000,
}, async () => {
  const browser = await chromium.launch({ executablePath })
  try {
    const page = await browser.newPage({ viewport: { width: 375, height: 812 } })
    page.setDefaultTimeout(15_000)
    await page.goto(base)
    await page.getByRole('button', { name: 'Create a personal account' }).click()
    await page.getByLabel('Username', { exact: true }).fill('mobile-personal')
    await page.getByLabel('Email for sign-in codes').fill('mobile-personal@example.test')
    await page.getByLabel('Password', { exact: true }).fill('synthetic-mobile-only')
    const password = page.getByLabel('Password', { exact: true })
    assert.equal(await password.getAttribute('type'), 'password')
    await page.getByRole('button', { name: 'Show password' }).click()
    assert.equal(await password.getAttribute('type'), 'text')
    await page.getByRole('button', { name: 'Hide password' }).click()
    assert.equal(await password.getAttribute('type'), 'password')
    const requestedAt = Date.now()
    await page.getByRole('button', { name: 'Create account', exact: true }).click()
    await completeEmailCode(page, requestedAt)
    await page.getByRole('heading', { name: 'Document library' }).waitFor()
    await page.getByRole('button', { name: 'Open navigation' }).click()
    assert.equal(await page.getByRole('link', { name: 'Review queue' }).count(), 0)
    assert.equal(await page.getByRole('link', { name: 'Workflows' }).count(), 0)
    await page.getByRole('button', { name: 'Close navigation' }).click()
    await upload(page, 'PO-9001-scanned.pdf', 'purchase_order')
    await upload(page, 'INV-1001-digital.pdf', 'invoice')
    await page.getByRole('button', { name: 'Refresh extraction' }).click()
    await page.getByText('Extraction refreshed.', { exact: true }).waitFor()
    const item = page.locator('.extracted-items > li').first()
    await item.getByRole('button', { name: /Page/ }).waitFor()
    const preview = page.getByRole('dialog', { name: 'Original PDF' })
    const pdfFrame = page.locator('iframe[title^="Original PDF"]')
    assert.equal(await pdfFrame.count(), 0)
    await page.getByRole('button', { name: 'View PDF', exact: true }).click()
    await preview.waitFor()
    await preview.getByRole('button', { name: 'Close', exact: true }).click()
    await pdfFrame.waitFor({ state: 'detached' })
    const citation = item.getByRole('button', { name: /Page/ })
    const citedPage = (await citation.innerText()).replace('Page ', '')
    await citation.click()
    await preview.getByTitle('Original PDF, page ' + citedPage).waitFor()
    await page.keyboard.press('Escape')
    await pdfFrame.waitFor({ state: 'detached' })
    assert.equal(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth), true)
    await page.setViewportSize({ width: 1280, height: 800 })
    assert.ok((await item.locator('.extracted-item-header > div').boundingBox()).width >= 120)
    assert.equal(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth), true)
    await page.setViewportSize({ width: 375, height: 812 })
    await page.getByRole('link', { name: 'Compare with PO' }).click()
    await page.getByRole('radio', { name: /PO-9001/ }).check()
    await page.getByRole('button', { name: 'Compare and save' }).click()
    await page.getByRole('heading', { name: 'Invoice–PO comparison' }).waitFor()
    assert.equal(await page.getByRole('heading', { name: 'Finance review' }).count(), 0)
    assert.equal(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth), true)
    await page.setViewportSize({ width: 1280, height: 800 })
    assert.equal(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth), true)
  } finally {
    await browser.close()
  }
})
