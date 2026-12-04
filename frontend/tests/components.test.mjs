import assert from 'node:assert/strict';
import { readFile, mkdir } from 'node:fs/promises';
import { after, before, test } from 'node:test';
import { chromium } from 'playwright-core';
import { createServer } from 'vite';

let server;
let browser;
let origin;

before(async () => {
  server = await createServer({ server: { host: '127.0.0.1', port: 0, hmr: false } });
  await server.listen();
  origin = `http://127.0.0.1:${server.httpServer.address().port}`;
  browser = await chromium.launch({ channel: process.env.C09_BROWSER_CHANNEL ?? 'chrome' });
  console.log(`Isolated component fixtures in Chromium ${browser.version()}. No live integrations.`);
});

after(async () => {
  await browser?.close();
  await server?.close();
});

async function open(t, scenario, viewport = { width: 1440, height: 900 }) {
  const context = await browser.newContext({ viewport, reducedMotion: 'reduce' });
  t.after(() => context.close());
  const page = await context.newPage();
  page.setDefaultTimeout(5000);
  const errors = [];
  const externalRequests = [];
  page.on('pageerror', (error) => errors.push(error.message));
  page.on('request', (request) => {
    if (!request.url().startsWith(`${origin}/`) || new URL(request.url()).pathname.startsWith('/api/')) {
      externalRequests.push(request.url());
    }
  });
  t.after(() => {
    assert.deepEqual(errors, []);
    assert.deepEqual(externalRequests, []);
  });
  await page.goto(`${origin}/fixtures/?scenario=${scenario}`);
  await page.getByRole('heading', { name: 'Component checks' }).waitFor();
  return page;
}

async function expectHeading(page, name) {
  await page.getByRole('heading', { name }).waitFor();
}

async function expectFocused(page, text) {
  await page.locator(':focus').getByText(text, { exact: true }).waitFor();
}

async function replaceName(page, name) {
  await page.getByRole('textbox', { name: 'Dataset name' }).fill(name);
  await page.getByRole('button', { name: 'Save name' }).click();
}

async function verifyAxe(page) {
  await page.addScriptTag({ content: await readFile(new URL('../node_modules/axe-core/axe.min.js', import.meta.url), 'utf8') });
  const { violations } = await page.evaluate(() => window.axe.run({
    runOnly: ['wcag2a', 'wcag2aa', 'wcag21a', 'wcag21aa'],
  }));
  assert.deepEqual(violations.map(({ id, nodes }) => ({ id, targets: nodes.map((node) => node.target) })), []);
}

test('isolated loading and empty result do not show stale settings or invented sales', async (t) => {
  const page = await open(t, 'loading');
  await page.getByRole('status').getByText('Loading dataset settings…').waitFor();
  assert.equal(await page.getByRole('textbox').count(), 0);
  await page.getByRole('combobox').selectOption('empty');
  await expectHeading(page, 'No dataset selected');
  assert.equal(await page.getByRole('textbox').count(), 0);
  await page.getByRole('combobox').selectOption('empty-chart');
  await page.getByRole('status').getByText('No qualifying rows for these filters.').waitFor();
  await page.getByText('Product SYNTHETIC-SKU', { exact: false }).waitFor();
  assert.equal(await page.getByRole('button', { name: 'Show data table' }).count(), 0);
});

test('keyboard-only invalid submission focuses summary, links to field, then saves corrected name', async (t) => {
  const page = await open(t, 'ready');
  const field = page.getByRole('textbox', { name: 'Dataset name' });
  await field.waitFor();
  await page.keyboard.press('Tab');
  assert.equal(await page.locator(':focus').innerText(), 'Skip to content');
  await page.keyboard.press('Tab');
  assert.equal(await page.locator(':focus').getAttribute('aria-label'), null);
  assert.equal(await page.locator(':focus').evaluate((node) => node.tagName), 'SELECT');
  await page.keyboard.press('Tab');
  assert.equal(await field.evaluate((node) => node === document.activeElement), true);
  assert.equal(await field.evaluate((node) => getComputedStyle(node).outlineWidth), '3px');
  await page.keyboard.press('ControlOrMeta+A');
  await page.keyboard.press('Backspace');
  await page.keyboard.press('Enter');
  await expectFocused(page, 'Check your changes');
  assert.equal(await field.getAttribute('aria-invalid'), 'true');
  await verifyAxe(page);
  await page.keyboard.press('Tab');
  assert.match(await page.locator(':focus').innerText(), /Dataset name: Enter a dataset name/);
  await page.keyboard.press('Enter');
  assert.equal(await field.evaluate((node) => node === document.activeElement), true);
  await page.keyboard.type('North Market October sales');
  await page.keyboard.press('Enter');
  await page.getByRole('status').getByText('Dataset name saved.').waitFor();
  await page.getByText('Saved name: North Market October sales').waitFor();
  await page.getByText('Revision 4', { exact: true }).waitFor();
});

test('typed 422 preserves the draft and links the server field error', async (t) => {
  const page = await open(t, 'validation');
  await replaceName(page, 'Monthly retail sales');
  await expectFocused(page, 'Check your changes');
  const field = page.getByRole('textbox', { name: 'Dataset name' });
  assert.equal(await field.inputValue(), 'Monthly retail sales');
  assert.equal(await field.getAttribute('aria-invalid'), 'true');
  const description = await field.getAttribute('aria-describedby');
  const fieldError = page.getByText('The dataset name could not be accepted.', { exact: true });
  assert.ok(description.split(' ').includes(await fieldError.getAttribute('id')));
});

test('typed 409 refreshes the saved record, preserves the draft, and requires explicit resubmission', async (t) => {
  const page = await open(t, 'conflict');
  await replaceName(page, 'Monthly retail sales');
  await expectFocused(page, 'Dataset revision changed');
  assert.equal(await page.getByRole('button', { name: 'Save name' }).isDisabled(), true);
  await page.keyboard.press('Tab');
  assert.equal(await page.locator(':focus').innerText(), 'Refresh current revision');
  await page.keyboard.press('Enter');
  await page.getByText('Saved name: North Market November sales').waitFor();
  await page.getByText('Revision 4', { exact: true }).waitFor();
  const field = page.getByRole('textbox', { name: 'Dataset name' });
  assert.equal(await field.inputValue(), 'Monthly retail sales');
  assert.equal(await field.evaluate((node) => node === document.activeElement), true);
  await page.keyboard.press('Enter');
  await page.getByText('Saved name: Monthly retail sales').waitFor();
  await page.getByText('Revision 5', { exact: true }).waitFor();
});

test('disconnected save displays last-known revision and reconnect only reads', async (t) => {
  const page = await open(t, 'offline');
  await replaceName(page, 'Monthly retail sales');
  await expectFocused(page, 'Connection unavailable');
  await page.getByText('Last known revision 3.', { exact: false }).waitFor();
  assert.ok(await page.locator('[role=alert] time').getAttribute('datetime'));
  assert.equal(await page.getByRole('button', { name: 'Save name' }).count(), 0);
  await page.getByRole('button', { name: 'Reconnect and refresh' }).click();
  await page.getByText('Saved name: North Market inventory sales').waitFor();
  assert.equal(await page.getByRole('textbox', { name: 'Dataset name' }).inputValue(), 'Monthly retail sales');
  await page.getByRole('button', { name: 'Save name' }).click();
  await page.getByText('Saved name: Monthly retail sales').waitFor();
});

test('403, 404 and revoked access share generic recovery and clear record details', async (t) => {
  const page = await open(t, 'forbidden');
  for (const scenario of ['forbidden', 'missing', 'revoked']) {
    await page.getByRole('combobox').selectOption(scenario);
    if (scenario === 'revoked') await replaceName(page, 'Private draft');
    await expectFocused(page, 'Dataset unavailable');
    assert.equal(await page.getByRole('textbox').count(), 0);
    assert.doesNotMatch(await page.getByRole('main').innerText(), /North Market|Private draft|Synthetic response detail|GBP/);
  }
  await page.keyboard.press('Tab');
  assert.equal(await page.locator(':focus').innerText(), 'Back to datasets');
  await page.keyboard.press('Enter');
  await expectHeading(page, 'No dataset selected');
  assert.equal(await page.getByRole('combobox').evaluate((node) => node === document.activeElement), true);
  await page.getByRole('combobox').selectOption('viewer');
  await page.getByText('You have read-only access.', { exact: false }).waitFor();
  assert.equal(await page.getByRole('button', { name: 'Save name' }).count(), 0);
});

test('keyboard reveals and sorts the exact signed chart data in a named table', async (t) => {
  const page = await open(t, 'ready');
  const toggle = page.getByRole('button', { name: 'Show data table' });
  await toggle.waitFor();
  await page.getByText('4 daily buckets · 1 below zero').waitFor();
  assert.equal(await page.getByRole('table').count(), 0);
  for (let index = 0; index < 5; index += 1) await page.keyboard.press('Tab');
  assert.equal(await toggle.evaluate((node) => node === document.activeElement), true);
  await page.keyboard.press('Space');
  const table = page.getByRole('table', { name: 'Daily net observed sales (GBP)' });
  await table.waitFor();
  const cells = table.getByRole('cell');
  assert.deepEqual(await cells.allTextContents(), [
    '1240.5000000000', '510.2500000000', '-162.7500000000', '0.0000000000',
  ]);
  await page.keyboard.press('Tab');
  await page.keyboard.press('Tab');
  await page.keyboard.press('Enter');
  const heading = table.getByRole('columnheader', { name: 'Net observed sales (GBP)' });
  assert.equal(await heading.getAttribute('aria-sort'), 'ascending');
  assert.deepEqual(await cells.allTextContents(), [
    '-162.7500000000', '0.0000000000', '510.2500000000', '1240.5000000000',
  ]);
  await page.keyboard.press('Enter');
  assert.equal(await heading.getAttribute('aria-sort'), 'descending');
  assert.equal(await cells.first().innerText(), '1240.5000000000');
  await verifyAxe(page);
});

test('isolated fixture disclosure and layout hold at desktop, tablet, and phone sizes', async (t) => {
  const page = await open(t, 'ready');
  await page.getByText('Isolated synthetic fixtures. No live integrations or persisted changes.').waitFor();
  await page.getByRole('button', { name: 'Show data table' }).click();
  for (const [width, height] of [[1440, 900], [1920, 1080], [768, 1024], [390, 844], [320, 800]]) {
    await page.setViewportSize({ width, height });
    assert.equal(await page.evaluate(() => document.documentElement.scrollWidth), width);
    assert.equal(await page.getByRole('table').isVisible(), true);
    const axes = await page.locator('.cq-track > span:first-child').evaluateAll(
      (tracks) => tracks.map((track) => track.getBoundingClientRect().right),
    );
    assert.equal(new Set(axes).size, 1);
    if (process.env.C09_CAPTURE === '1' && width !== 320) {
      await mkdir('test-results/c09', { recursive: true });
      await page.screenshot({ path: `test-results/c09/ready-${width}.png`, fullPage: true });
    }
  }
  if (process.env.C09_CAPTURE === '1') {
    await page.setViewportSize({ width: 390, height: 844 });
    await page.getByRole('combobox').selectOption('conflict');
    await replaceName(page, 'Monthly retail sales');
    await expectFocused(page, 'Dataset revision changed');
    await page.screenshot({ path: 'test-results/c09/conflict-390.png', fullPage: true });
  }
});
