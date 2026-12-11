/* Browser check for the narrow layouts at 375×812. `make test` does not run it: it needs Node, Playwright and Chrome.
 *
 * 1. Start tests/review_server.py with --reset (see its docstring).
 * 2. node tests/narrow_browser_check.mjs
 *    Set PLAYWRIGHT_FROM to a package.json beside a node_modules that holds playwright, if needed.
 */
import assert from 'node:assert/strict';
import { createRequire } from 'node:module';

const { chromium } = createRequire(process.env.PLAYWRIGHT_FROM ?? import.meta.url)('playwright');
const base = process.env.MR_CHECK_URL ?? 'http://localhost:8001';
const browser = await chromium.launch({ channel: 'chrome' });
const page = await browser.newPage({ viewport: { width: 375, height: 812 } });

async function check(name) {
  // Open every disclosure: nothing but the coverage grid may scroll sideways, open or closed.
  for (const opened of [false, true]) {
    if (opened) await page.evaluate(() => document.querySelectorAll('details').forEach(box => { box.open = true; }));
    const found = await page.evaluate(() => ({
      overflow: document.documentElement.scrollWidth - document.documentElement.clientWidth,
      wide: [...document.querySelectorAll('main *')]
        .filter(el => !el.closest('.matrix-scroll') && el.getBoundingClientRect().right > innerWidth + 0.5)
        .slice(0, 3).map(el => `${el.tagName}.${el.className}`),
    }));
    assert.deepEqual(found, { overflow: 0, wide: [] }, `${name}, disclosures ${opened ? 'open' : 'closed'}`);
  }
  const strip = page.locator('.journey p');
  if (await strip.count()) {
    const lines = await strip.evaluate(p => p.getBoundingClientRect().height / parseFloat(getComputedStyle(p).lineHeight));
    assert.ok(lines < 1.5, `${name}: the journey strip takes ${lines} lines`);
    assert.match(await strip.innerText(), /^Stage \d of 2 · Step \d of 5: \w+$/);
    assert.ok(await page.locator('.journey ol').evaluate(list => list.getBoundingClientRect().width <= 1));
  }
  const short = await page.locator('.primary:visible').evaluateAll(buttons => buttons
    .filter(button => button.getBoundingClientRect().width < button.parentElement.getBoundingClientRect().width - 1)
    .map(button => button.textContent.trim()));
  assert.deepEqual(short, [], `${name}: primary buttons span their container`);
  console.log('ok', name);
}

await page.goto(base + '/runs/new');
await check('Describe');
await page.getByRole('button', { name: 'Rehearse with the fixed reference plan' }).click();
await page.waitForURL(/\/runs\/run_/);
const rehearsal = page.url();
await page.getByRole('link', { name: 'Review Stage 1 for approval' }).waitFor({ timeout: 90000 });
await check('Rehearsal');
await page.goto(rehearsal);
const row = await page.locator('.example tbody tr').first().evaluate(tr =>
  [...tr.cells].map(cell => cell.getBoundingClientRect().top));
assert.ok(row[2] > row[0], 'each example row puts "How it gets there" on its own line');
await page.getByRole('link', { name: 'Review Stage 1 for approval' }).click();
await check('Approve');
for (const [name, path] of [['Change', '/'], ['Old writer retirement', '/attestations/new'],
  ['Errors and recovery', '/help/errors']]) {
  await page.goto(base + path);
  await check(name);
}
await browser.close();
