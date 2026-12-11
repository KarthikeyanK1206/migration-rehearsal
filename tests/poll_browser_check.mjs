/* Browser check for app/static/poll.js. `make test` does not run it: it needs Node, Playwright and Chrome.
 *
 * 1. Start tests/review_server.py with --reset (see its docstring).
 * 2. MR_APPROVER_TOKEN=<the same throwaway value> node tests/poll_browser_check.mjs
 *    Set PLAYWRIGHT_FROM to a package.json beside a node_modules that holds playwright, if needed.
 */
import assert from 'node:assert/strict';
import { createRequire } from 'node:module';

const { chromium } = createRequire(process.env.PLAYWRIGHT_FROM ?? import.meta.url)('playwright');
const base = process.env.MR_CHECK_URL ?? 'http://localhost:8001';
const approver = process.env.MR_APPROVER_TOKEN;
assert.ok(approver, 'Set MR_APPROVER_TOKEN to the review server value.');

const browser = await chromium.launch({ channel: 'chrome' });
const page = await browser.newPage({ viewport: { width: 1280, height: 420 } });
const said = () => page.locator('#status-announce').textContent();
const focused = () => page.evaluate(() => document.activeElement.id);
const passed = name => console.log('ok', name);

await page.goto(base + '/runs/new');
await page.getByRole('button', { name: 'Rehearse with the fixed reference plan' }).click();
await page.waitForURL(/\/runs\/run_/);

// A fixed-plan rehearsal ends in seconds, so hold both the page and its poll in the running state.
const address = page.url();
const heldPage = await page.content();
await page.route(address, route => route.fulfill({ contentType: 'text/html; charset=utf-8', body: heldPage }));
const original = await page.locator('#run-status').evaluate(band => band.outerHTML);
let clock = 900;
let sentence = null;
let down = false;
await page.route('**/status', route => {
  if (down) return route.abort();
  let body = original.replace(/Elapsed \d+ s/, `Elapsed ${clock++} s`);
  if (sentence) body = body.replace(/(<p class="status-sentence">)[^<]*/, `$1${sentence}`);
  return route.fulfill({ contentType: 'text/html', body });
});

await page.getByText(/Elapsed 90\d s/).waitFor();
assert.equal(await said(), '');
passed('elapsed time alone is not announced');

sentence = 'A different activity.';
await page.waitForFunction(() => document.getElementById('status-announce').textContent !== '');
assert.match(await said(), /: A different activity\.$/);
passed('a new sentence is announced');

down = true;
await page.getByText('Lost connection. Retrying in 4 s. The rehearsal keeps running on the server.').waitFor();
passed('lost connection says when it retries');

down = false;
sentence = null;
await page.waitForLoadState('load');
await page.waitForFunction(() => !document.querySelector('.poll-message:not([hidden])'), null, { timeout: 20000 });
assert.notEqual(await focused(), 'run-status');
passed('reconnecting without a state change does not move focus');

// The same held page, re-labelled as an apply in progress.
const applying = rows => original.replace(/data-state="[a-z_]+"/, 'data-state="executing"')
  .replace(/(<p class="status-sentence")>[^<]*/,
    `$1 data-announce="Step 2 of 3: Fill existing orders.">Step 2 of 3: Fill existing orders. ${rows} rows changed so far.`);
await page.unroute('**/status');
await page.reload();
let rows = 2500;
await page.route('**/status', route => down ? route.abort()
  : route.fulfill({ contentType: 'text/html', body: applying(rows += 2500) }));
await page.locator('#run-status').evaluate(band => { band.dataset.state = 'executing'; });
await page.waitForFunction(() => document.getElementById('status-announce').textContent.includes('Step 2 of 3'));
const spoken = await said();
assert.ok(!spoken.includes('rows'), spoken);
await page.getByText(/12500 rows changed/).waitFor();
assert.equal(await said(), spoken);
passed('row counts are shown but not announced');

down = true;
await page.getByText('Lost connection. Retrying in 4 s. The changes keep being applied on the server.').waitFor();
passed('lost connection during apply says the changes continue');
down = false;
await page.unroute('**/status');
await page.reload();

await page.locator('#details-untrusted > summary').click();
await page.evaluate(() => window.scrollTo(0, 120));
const before = await page.evaluate(() => window.scrollY);
assert.ok(before > 0, 'the page must be able to scroll');
await page.unroute(address);
await page.unroute('**/status');
await page.getByRole('link', { name: 'Review Stage 1 for approval' }).waitFor({ timeout: 90000 });
await page.waitForFunction(() => document.getElementById('status-announce').textContent !== '');
assert.equal(await page.locator('#details-untrusted').evaluate(box => box.open), true);
assert.equal(await page.evaluate(() => window.scrollY), before);
assert.equal(await focused(), 'run-status');
assert.match(await said(), /^Ready for review: /);
passed('a state change keeps disclosures and scroll, focuses the band and announces it');

await page.getByRole('link', { name: 'Review Stage 1 for approval' }).click();
assert.match(await page.locator('main').innerText(), /Runs on target_test/, 'approve only on the disposable target');
await page.locator('#reviewer').fill('Browser check');
await page.locator('#approver').fill(approver);
await page.getByRole('button', { name: /^Approve and run Stage 1/ }).click();
await page.waitForURL(/\/approvals\/apr_[0-9a-f]+(#.*)?$/);
await page.waitForFunction(() => document.activeElement.classList.contains('status-band'));
passed('approving focuses the status band of the next page');

await page.goto(base + '/');
await page.getByText('Stage 1 applied', { exact: true }).first().waitFor({ timeout: 90000 });
await page.getByRole('link', { name: 'Old writer retirement' }).first().click();
await page.locator('#writer').selectOption('v1');
await page.locator('#since').fill('2026-01-01T00:00:00+00:00');
await page.locator('input[name="confirm"]').check();
await page.locator('#reviewer').fill('Browser check');
await page.locator('#token').fill(approver);
await page.getByRole('button', { name: 'Record retirement' }).click();
await page.waitForURL(base + '/');
await page.waitForFunction(() => document.activeElement.classList.contains('status-band'));
passed('recording retirement focuses the Change page band');

await page.getByRole('link', { name: 'Old writer retirement' }).first().click();
await page.locator('#revoker').fill('Browser check');
await page.locator('#revoke-token').fill(approver);
await page.getByRole('button', { name: /^Revoke retirement/ }).click();
await page.waitForURL(base + '/');
await page.waitForFunction(() => document.activeElement.classList.contains('status-band'));
assert.match(await page.locator('#run-status').innerText(), /Retirement revoked/);
passed('revoking returns to the Change page and focuses its band');

await browser.close();
