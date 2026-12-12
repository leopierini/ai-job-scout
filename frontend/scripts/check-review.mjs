// Exercise the built UI against the isolated server started by test_e2e_smoke.py.
import assert from "node:assert/strict"
import { chromium } from "playwright"

const base = process.argv[2]
assert.equal(new URL(base).hostname, "127.0.0.1")
const browser = await chromium.launch()
const errors = []
try {
  const page = await browser.newPage({ viewport: { width: 390, height: 844 } })
  page.setDefaultTimeout(5000)
  page.on("pageerror", (e) => errors.push(e.message))
  page.on("console", (msg) => {
    if (["error", "warning"].includes(msg.type())) errors.push(msg.text())
  })
  await page.route("**/*", (route) => {
    const req = route.request()
    if (new URL(req.url()).origin !== base) {
      errors.push("Unexpected external request")
      return route.abort()
    }
    if (req.method() !== "GET") {
      assert.equal(req.headers()["x-requested-by"], "ai-job-scout")
      if (!req.url().endsWith("/api/mode")) assert.equal(req.headers()["x-jobscout-mode"], "sample")
    }
    return route.continue()
  })
  const button = (name) => page.getByRole("button", { name })
  await page.goto(base)
  await button("Try it with sample data instead").click()
  const rows = page.locator("tbody tr")
  await rows.first().waitFor()
  assert.equal(await rows.count(), 50)
  await button("Show more jobs").click()
  assert.equal(await rows.count(), 60)
  await page.getByRole("combobox", { name: "Sort jobs" }).click()
  await page.getByRole("option", { name: "Lowest fit" }).click()
  assert.equal(await rows.count(), 50)
  assert.match(await rows.first().innerText(), /Analyst 0\b/)

  const search = page.getByRole("searchbox")
  await search.fill("fjord 59")
  await rows.getByText("Analyst 59", { exact: true }).waitFor()
  assert.equal(await rows.count(), 1)
  await page.getByLabel("Minimum score").fill("101")
  await page.getByText(/whole number from 0 to 100/).waitFor()
  await button("Clear filters").click()
  assert.equal(await search.inputValue(), "")
  await search.fill("fjord 59")
  await button("Move to…").click()
  await page.getByRole("menuitem", { name: "Applied", exact: true }).click()
  await button("Undo").click()
  await rows.getByText("Analyst 59", { exact: true }).waitFor()
  await page.reload()
  await rows.first().waitFor()
  await search.fill("fjord 59")
  await rows.getByText("Analyst 59", { exact: true }).waitFor()

  for (const width of [320, 390, 768, 1024, 1440]) {
    await page.setViewportSize({ width, height: 900 })
    assert(await page.evaluate(() => {
      const table = document.querySelector('[data-slot="table-container"]')
      return document.documentElement.scrollWidth <= innerWidth && table.scrollWidth <= table.clientWidth
    }), `Overflow at ${width}px`)
  }
  await page.getByRole("link", { name: "Set up your own search" }).click()
  await button("Try it with sample data instead").waitFor()
  assert.deepEqual(errors, [])
} finally {
  await browser.close()
}
