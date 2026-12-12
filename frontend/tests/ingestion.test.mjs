import assert from 'node:assert/strict';
import { spawn } from 'node:child_process';
import { createHash, randomUUID } from 'node:crypto';
import { mkdir, readFile } from 'node:fs/promises';
import { once } from 'node:events';
import { resolve } from 'node:path';
import { createInterface } from 'node:readline';
import { setTimeout as pause } from 'node:timers/promises';
import { test } from 'node:test';
import { chromium } from 'playwright-core';

const root = resolve('..');
const python = resolve(root, process.platform === 'win32' ? '.venv/Scripts/python.exe' : '.venv/bin/python');
const tenants = '/api/v1/tenants';
const auth = '/api/v1/auth';
const token = randomUUID().replaceAll('-', '');

function start(command, ...args) {
  const child = spawn(python, ['-m', 'backend.integration.c03_runtime', command, token, ...args], {
    cwd: root, stdio: ['ignore', 'pipe', 'pipe'], windowsHide: true,
  });
  child.stderr.resume(); // Native diagnostics can contain private filesystem or database text.
  const done = new Promise((resolve, reject) => {
    child.once('error', reject);
    child.once('exit', resolve);
  });
  return { child, done };
}

async function run(command, ...args) {
  const { child, done } = start(command, ...args);
  let output = '';
  child.stdout.on('data', chunk => { output += chunk; });
  assert.equal(await done, 0, `Disposable native C03 ${command} failed.`);
  return output;
}

async function stop({ child, done } = {}) {
  if (!child) return;
  child.kill();
  await done;
}

async function waitFor(check, timeout = 40000) {
  const end = Date.now() + timeout;
  while (Date.now() < end) {
    const result = await check();
    if (result) return result;
    await pause(100);
  }
  assert.fail('Timed out waiting for the persisted C03 state.');
}

async function ok(response, status = 200) {
  const data = await response.json();
  assert.equal(response.status(), status, data?.code || '');
  return data;
}

async function headers(request, origin, key = randomUUID()) {
  const token = await ok(await request.get(`${auth}/csrf`));
  return { Origin: origin, 'X-CSRF-Token': token.csrf_token, 'Idempotency-Key': key };
}

function ownedSyntheticCsv(count) {
  const records = [
    'Ticket,SKU,When,Units,Price,Buyer',
    '0001,SKU-1,2026-02-12T09:12:00+05:30,2,1.250000,B01',
    'C0002,SKU-1,2026-02-12T09:13:00,-1,1.250000,B01',
    '0003,SKU-2,2026-02-12T09:22:00,invalid,0.500000,',
  ];
  for (let index = 4; index <= count; index++) {
    records.push(`${index.toString().padStart(5, '0')},SKU-2,2026-02-12T09:23:00,1,0.500000,B02`);
  }
  return Buffer.from(records.join('\n') + '\n');
}

async function forecastViewports(page, name, section) {
  for (const [width, height] of [[1440, 900], [1920, 1080], [768, 1024], [390, 844]]) {
    await page.setViewportSize({ width, height });
    assert.equal(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth), true);
    for (const table of await page.getByRole('region', { name: /Baseline error summary|Scenario projection/ }).all()) {
      assert.equal(await table.evaluate(node => node.scrollWidth <= node.clientWidth), true);
    }
    if (process.env.C08_CAPTURE === '1') {
      const folder = resolve('test-results/c08');
      await mkdir(folder, { recursive: true });
      await section.evaluate(node => node.scrollIntoView({ block: 'start' }));
      await page.screenshot({ path: resolve(folder, `${name}-${width}.png`) });
    }
  }
}

test('Native upload, recovery, publication, analytics, forecasts and decisions', { timeout: 300000 }, async (t) => {
  let apiProc, worker, browser;
  t.after(async () => {
    await browser?.close();
    await stop(worker);
    await stop(apiProc);
    await run('cleanup');
  });
  await run('prepare');
  apiProc = start('serve');
  const lines = createInterface({ input: apiProc.child.stdout });
  const origin = await Promise.race([
    once(lines, 'line').then(([line]) => line),
    apiProc.done.then(() => assert.fail('The native C03 API exited during startup.')),
  ]);
  assert.match(origin, /^http:\/\/127\.0\.0\.1:\d+$/);
  await waitFor(async () => (await fetch(origin + '/health/ready').catch(() => null))?.ok);
  browser = await chromium.launch({ channel: process.env.C09_BROWSER_CHANNEL ?? 'chrome' });
  const context = await browser.newContext({ baseURL: origin, viewport: { width: 1440, height: 900 } });
  const page = await context.newPage();
  page.setDefaultTimeout(30000);
  const browserErrors = [];
  page.on('pageerror', error => browserErrors.push(error.name));
  const api = context.request;

  await page.goto('/');
  await page.getByRole('button', { name: 'Create an account', exact: true }).click();
  await page.getByLabel('Email').fill(`c03-${token}@example.com`);
  await page.getByLabel('Password').fill(randomUUID());
  await page.getByRole('button', { name: 'Create account', exact: true }).click();
  await page.getByLabel('Workspace name').fill('Synthetic retail lab');
  await page.getByRole('button', { name: 'Create workspace' }).click();
  await page.getByLabel('Dataset name').fill('February synthetic stock');
  await page.getByRole('button', { name: 'Create dataset' }).click();
  await page.getByRole('heading', { name: 'February synthetic stock' }).waitFor();
  const [, tenant, , dataset] = new URL(page.url()).pathname.split('/').filter(Boolean);
  const prefix = `${tenants}/${tenant}`;
  const uploadPath = `${prefix}/datasets/${dataset}/uploads`;
  const count = 180000;
  const file = ownedSyntheticCsv(count);
  const sha = createHash('sha256').update(file).digest('hex');
  const filename = 'synthetic-february.csv';

  await page.getByLabel('Retail file').setInputFiles({ name: filename, mimeType: 'text/csv', buffer: file });
  const submission = page.waitForResponse(response =>
    response.url().endsWith(uploadPath) && response.request().method() === 'POST');
  await page.getByRole('button', { name: 'Upload and profile' }).click();
  assert.equal((await submission).status(), 202);
  await page.getByText('Waiting for worker', { exact: true }).waitFor();
  const upload = new URL(page.url()).pathname.split('/').at(-2);
  const persist = await ok(await api.get(`${prefix}/uploads/${upload}`));
  assert.equal(persist.sha256, sha);
  assert.equal(persist.size_bytes, file.length);
  assert.equal(persist.status, 'profiling');
  assert.equal((await ok(await api.get(`${prefix}/jobs/${persist.job_id}`))).progress, null);
  await page.reload();
  await page.getByText('Waiting for worker', { exact: true }).waitFor();
  worker = start('worker');
  await page.getByRole('heading', { name: 'Map source columns' }).waitFor();
  const profiled = await ok(await api.get(`${prefix}/uploads/${upload}`));
  assert.equal(profiled.status, 'profiled');
  assert.equal(profiled.sheets[0].sampled_rows, 40);
  assert.deepEqual(profiled.sheets[0].columns.map(column => column.name), ['Ticket','SKU','When','Units','Price','Buyer']);
  assert.equal(profiled.sha256, sha);

  await page.getByText('Detected columns and examples', { exact: false }).click();
  await page.getByRole('rowheader', { name: 'Ticket' }).waitFor();
  for (const [label, value] of [['Invoice ID', 'Ticket'], ['Product ID', 'SKU'], ['Local event time', 'When'],
    ['Quantity', 'Units'], ['Unit price', 'Price'], ['Customer ID', 'Buyer']]) {
    await page.getByLabel(label, { exact: !label.includes('Customer') }).fill(value);
  }
  const revision1 = page.waitForResponse(response =>
    response.url().endsWith('/mappings') && response.request().method() === 'POST');
  await page.getByRole('button', { name: 'Save mapping revision' }).click();
  assert.equal((await revision1).status(), 201);
  await page.getByText('Saved revision 1.', { exact: true }).waitFor();
  await page.getByText('Retail classification rules').click();
  await page.getByLabel('Cancellation invoice prefixes').fill('C');
  const revision2 = page.waitForResponse(response =>
    response.url().endsWith('/mappings') && response.request().method() === 'POST');
  await page.getByRole('button', { name: 'Save mapping revision' }).click();
  assert.equal((await revision2).status(), 201);
  await page.getByText('Saved revision 2.', { exact: true }).waitFor();
  await page.getByRole('button', { name: 'Preview revision 2' }).click();
  const table = page.getByRole('table', { name: 'Sample preview · up to 20 rows' });
  await table.waitFor();
  assert.equal(await table.locator('tbody tr').count(), 20);
  await table.getByText('2.5000000000', { exact: true }).waitFor();
  await table.getByText('Unparseable', { exact: false }).first().waitFor();

  if (process.env.C03_CAPTURE === '1') {
    const screenshots = resolve('test-results/c03');
    await mkdir(screenshots, { recursive: true });
    for (const [width, height] of [[1440, 900], [1920, 1080], [768, 1024], [390, 844]]) {
      await page.setViewportSize({ width, height });
      assert.equal(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth), true);
      await page.screenshot({ path: resolve(screenshots, `mapping-${width}.png`), fullPage: true });
    }
  }
  const revisions = (await ok(await api.get(`${prefix}/uploads/${upload}/mappings`))).items
    .sort((a, b) => a.revision - b.revision);
  assert.deepEqual(revisions.map(row => row.revision), [1, 2]);
  assert.deepEqual(revisions[0].semantic_rules.cancellation_prefixes, []);
  assert.deepEqual(revisions[1].semantic_rules.cancellation_prefixes, ['C']);
  assert.notEqual(revisions[0].mapping_sha256, revisions[1].mapping_sha256);
  await page.getByLabel('Coverage start').fill('2026-02-12');
  await page.getByLabel('Coverage end').fill('2026-02-12');
  await page.getByLabel('Coverage assertion').fill('Synthetic single-day input with declared scope.');
  const build = page.waitForResponse(response =>
    response.url().endsWith('/versions') && response.request().method() === 'POST');
  await page.getByRole('button', { name: 'Build canonical Parquet' }).click();
  assert.equal((await build).status(), 202);
  await page.waitForURL(new RegExp('/datasets/[a-f0-9-]+/versions/[a-f0-9-]+/review$'));
  await page.getByRole('heading', { name: 'Version review', exact: true }).waitFor();
  const version = new URL(page.url()).pathname.split('/').at(-2);
  const candidate = await ok(await api.get(`${prefix}/versions/${version}`));
  const jobPath = `${prefix}/jobs/${candidate.job_id}`;
  const running = await waitFor(async () => {
    const result = await ok(await api.get(jobPath));
    if (result.status === 'succeeded') assert.fail('The worker finished before the restart check.');
    return result.status === 'running' && result.stage === 'writing_parquet' && result;
  });
  assert.equal(running.attempt_count, 1);
  assert.equal(running.total_rows, count);
  await stop(worker);
  worker = undefined;
  await page.reload();
  await page.getByText('Writing canonical Parquet', { exact: true }).waitFor();
  await page.getByRole('link', { name: 'Open build job' }).click();
  await page.getByRole('heading', { name: 'Job progress' }).waitFor();
  await page.getByText('Writing canonical Parquet', { exact: true }).waitFor();
  worker = start('worker');
  await waitFor(async () => {
    const current = await ok(await api.get(jobPath));
    if (['failed', 'cancelled', 'dead_letter'].includes(current.status)) {
      assert.fail('The retried worker reached a terminal error: ' + (current.error_code ?? current.status));
    }
    return current.status === 'succeeded';
  }, 85000);
  await page.getByText('Complete', { exact: true }).waitFor();
  await page.reload();
  await page.getByText('Complete', { exact: true }).waitFor();
  const complete = await ok(await api.get(jobPath));
  assert.equal(complete.status, 'succeeded');
  assert.equal(complete.attempt_count, 2);
  assert.equal(complete.processed_rows, count);
  await page.getByRole('link', { name: 'Back to candidate' }).click();
  await page.getByRole('heading', { name: 'Exact reconciliation' }).waitFor();

  const report = JSON.parse(await run('inspect', '--tenant', tenant, '--upload', upload, '--version', version));
  assert.equal(report.source_sha256, sha);
  assert.equal(report.original_integrity, true);
  assert.equal(report.manifest_integrity, true);
  assert.equal(report.row_count, count);
  assert.equal(report.distinct_sources, count);
  assert.equal(report.amount, '89999.7500000000');
  assert.deepEqual(report.types, ['DECIMAL(18,4)', 'DECIMAL(18,6)', 'DECIMAL(38,10)', 'TIMESTAMP']);
  assert.deepEqual(report.first, [2, '0001', '2026-02-12 09:12:00', 330, '2.5000000000']);
  assert.deepEqual(report.attempts, ['lease_expired', 'succeeded']);
  assert.equal(report.state, 'review');
  assert.equal(report.current_version_id, null);
  assert.equal(report.missing_day_policy, 'unknown');

  const foreign = await browser.newContext({ baseURL: origin });
  const foreignApi = foreign.request;
  const email = `other-${token}@example.com`;
  await ok(await foreignApi.post(`${auth}/register`, { headers: await headers(foreignApi, origin),
    data: { email, password: randomUUID() } }), 201);
  const secondTenant = await ok(await foreignApi.post(tenants, { headers: await headers(foreignApi, origin),
    data: { name: 'Separate test workspace' } }), 201);
  for (const path of [`uploads/${upload}`, `mappings/${revisions[1].id}`, `versions/${version}`, `jobs/${candidate.job_id}`]) {
    await ok(await foreignApi.get(`${prefix}/${path}`), 404);
    await ok(await foreignApi.get(`${tenants}/${secondTenant.id}/${path}`), 404);
  }
  const viewerMember = await ok(await api.post(`${prefix}/memberships`, {
    headers: await headers(api, origin), data: { email, role: 'viewer' },
  }), 201);
  await ok(await foreignApi.get(jobPath));
  await ok(await foreignApi.post(`${prefix}/mappings/${revisions[1].id}/preview`, {
    headers: await headers(foreignApi, origin),
  }), 403);
  const missingCsrf = await api.post(uploadPath, {
    headers: { Origin: origin, 'Idempotency-Key': randomUUID() },
    multipart: { encoding: 'utf-8-sig',
      file: { name: 'small.csv', mimeType: 'text/csv', buffer: Buffer.from('a,b\n1,2\n') } },
  });
  assert.equal((await ok(missingCsrf, 403)).code, 'CSRF_INVALID');
  const invalidEncoding = await api.post(uploadPath, {
    headers: await headers(api, origin), multipart: {
      encoding: 'not-allowed', file: { name: 'invalid.csv', mimeType: 'text/csv',
        buffer: Buffer.from('a,b\n1,2\n') },
    },
  });
  assert.equal((await ok(invalidEncoding, 422)).code, 'INVALID_UPLOAD_ENCODING');
  const key = randomUUID();
  const small = Buffer.from('new name;other\n1;2\n');
  const fresh = { encoding: 'utf-8-sig', file: { name: 'another.csv', mimeType: 'text/csv', buffer: small } };
  const postUpload = async (file) => api.post(uploadPath, {
    headers: await headers(api, origin, key), multipart: { ...fresh, file: { ...fresh.file, buffer: file } },
  });
  const added = await ok(await postUpload(small), 202);
  assert.equal((await ok(await postUpload(small), 202)).job_id, added.job_id);
  assert.equal((await ok(await postUpload(Buffer.from('a;b\n3;4\n')), 409)).code, 'IDEMPOTENCY_CONFLICT');

  const datasetPath = `${prefix}/datasets/${dataset}`;
  const importUrl = `/t/${tenant}/datasets/${dataset}/import`;
  const reviewUrl = v => `${importUrl.replace(/\/import$/, '')}/versions/${v}/review`;
  assert.equal(await page.getByRole('button', { name: 'Publish version' }).count(), 0);
  const warnings = (await ok(await api.get(`${prefix}/versions/${version}/findings?severity=warning`))).items;
  assert.ok(warnings.length);
  for (const warning of warnings) {
    const rule = warning.rule_code.replaceAll('_', ' ');
    const reason = page.getByLabel(`Reason for acknowledging ${rule}`, { exact: true });
    await reason.fill('Reviewed the affected rows in the synthetic file.');
    await reason.press('Tab');
    await page.keyboard.press('Enter');
    await page.getByLabel(`Reason for acknowledging ${rule}`, { exact: true }).waitFor({ state: 'detached' });
  }
  await page.getByLabel('Publication reason').fill('Publish the reviewed synthetic snapshot.');
  await page.getByLabel('Publication reason').press('Tab');
  await page.keyboard.press('Enter');
  await page.getByText('Version published at revision 1.').waitFor();

  const retailRows = JSON.parse(await readFile(resolve(root, 'backend/integration/c05_retail.json'), 'utf8'));
  for (const row of retailRows) {
    assert.ok(row.length === retailRows[0].length);
    assert.ok(row.every(cell => typeof cell === 'string' && !/[,"\r\n]/.test(cell)));
  }
  // Preserve the source hash shared with the native SQL tests.
  const nextFile = Buffer.from(retailRows.map(row => row.join(',')).join('\n') + '\r\n');
  assert.equal(createHash('sha256').update(nextFile).digest('hex'),
    'acef4a11222f9c1cbe9eeef9414822ce095ea655be6ba1ce41a0ee57a0e31861');
  const next = await ok(await api.post(uploadPath, { headers: await headers(api, origin),
    multipart: { encoding: 'utf-8-sig', file: { name: 'fresh-snapshot.csv', mimeType: 'text/csv', buffer: nextFile } },
  }), 202);
  await waitFor(async () => (await ok(await api.get(`${prefix}/uploads/${next.resource_id}`))).status === 'profiled');
  const retailMapping = {
    ...Object.fromEntries(['sheet_name', 'parse_options', 'semantic_rules'].map(key => [key, revisions[1][key]])),
    field_map: { invoice_id: 'Ticket', product_id: 'Item', event_local: 'Date', quantity: 'Units', unit_price: 'Price',
      customer_id: 'Buyer', country: 'Country' },
  };
  const mapped = await ok(await api.post(`${prefix}/uploads/${next.resource_id}/mappings`, {
    headers: await headers(api, origin), data: retailMapping,
  }), 201);
  const replacement = await ok(await api.post(`${datasetPath}/versions`, { headers: await headers(api, origin),
    data: { mapping_ids: [mapped.id], source_mode: 'replacement', base_version_id: null, coverage: {
      complete_from: '2026-01-01', complete_to: '2026-03-31', missing_day_policy: 'observed_zero',
      unknown_dates: ['2026-03-11'], assertion: 'Synthetic complete days except March 11.',
    } },
  }), 202);
  await page.goto(reviewUrl(replacement.resource_id));
  await page.getByText('87.0000000000', { exact: true }).first().waitFor();
  await page.getByRole('columnheader', { name: 'Current publication' }).waitFor();
  for (const [width, height] of [[1440, 900], [390, 844]]) {
    await page.setViewportSize({ width, height });
    assert.equal(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth), true);
    const amount = page.getByRole('row', { name: /raw signed amount/i }).getByRole('cell').first();
    assert.equal(await amount.evaluate(cell => getComputedStyle(cell).whiteSpace), 'nowrap');
    if (process.env.C04_CAPTURE === '1') {
      const screenshots = resolve('test-results/c04');
      await mkdir(screenshots, { recursive: true });
      await page.screenshot({ path: resolve(screenshots, `review-${width}.png`), fullPage: true });
    }
  }
  const freshWarnings = (await ok(await api.get(`${prefix}/versions/${replacement.resource_id}/findings?severity=warning`))).items;
  for (const warning of freshWarnings) {
    const field = page.getByLabel(`Reason for acknowledging ${warning.rule_code.replaceAll('_', ' ')}`, { exact: true });
    await field.fill('Reviewed the affected rows and coverage in the synthetic replacement.');
    await field.locator('..').locator('..').getByRole('button', { name: 'Acknowledge warning' }).click();
    await field.waitFor({ state: 'detached' });
  }
  const publicationReason = page.getByLabel('Publication reason');
  const publishButton = page.getByRole('button', { name: 'Publish version' });
  const reason = 'Publish the fresh retail snapshot.';
  await publicationReason.fill(reason);
  await ok(await api.patch(datasetPath, { headers: await headers(api, origin),
    data: { expected_revision: 1, name: 'February synthetic stock updated' },
  }));
  await publishButton.click();
  const refresh = page.getByRole('button', { name: 'Refresh publication state' });
  await refresh.waitFor();
  assert.equal(await publishButton.isDisabled(), true);
  assert.equal((await ok(await api.get(datasetPath))).current_version_id, version);
  await refresh.click();
  await refresh.waitFor({ state: 'detached' });
  assert.equal(await publicationReason.inputValue(), reason);
  assert.equal((await ok(await api.get(datasetPath))).current_version_id, version);
  await publishButton.click();
  await page.getByText('Version published at revision 3.').waitFor();
  await page.reload();
  await page.getByText('Dataset revision 3 · Current publication').waitFor();
  assert.equal((await ok(await api.get(datasetPath))).current_version_id, replacement.resource_id);

  const viewer = await foreign.newPage();
  await viewer.goto(reviewUrl(version));
  await viewer.getByRole('heading', { name: 'Quality findings' }).waitFor();
  assert.equal(await viewer.getByRole('button', { name: 'Roll back to this version' }).count(), 0);
  await page.goto(reviewUrl(version));
  await page.getByLabel('Rollback reason').fill('Restore the prior verified version for review.');
  await page.getByRole('button', { name: 'Roll back to this version' }).click();
  await page.getByText('Rollback recorded at revision 4.').waitFor();
  await page.goto(importUrl);
  await page.getByRole('link', { name: 'Publication revision 4' }).waitFor();
  const history = await ok(await api.get(`${datasetPath}/publications`));
  assert.deepEqual(history.items.map(row => row.version_id), [version, replacement.resource_id, version]);
  assert.deepEqual(history.items.map(row => row.revision), [4, 3, 1]);
  assert.equal((await ok(await api.get(datasetPath))).current_version_id, version);

  await page.getByRole('link', { name: 'Explore current publication' }).click();
  await page.getByRole('heading', { name: 'Sales KPIs' }).waitFor();
  assert.equal(new URL(page.url()).searchParams.get('version'), version);
  assert.equal(await page.getByText('89,999.75 USD', { exact: true }).count(), 1);
  await page.getByRole('option', { name: /Publication 3/ }).waitFor({ state: 'attached' });
  await page.getByLabel('Published version').selectOption(replacement.resource_id);
  await page.getByText('83 USD', { exact: true }).waitFor();
  const cards = page.getByRole('region', { name: 'Sales KPIs' }).getByRole('article');
  assert.equal(await cards.count(), 8);
  for (const expected of ['93 USD', '-10 USD', '83 USD', '11', '6', '15.5 USD', '66.67%', '68.82%']) {
    await cards.getByText(expected, { exact: true }).first().waitFor();
  }
  await page.getByText('Missing identity on 1 of 8 paid lines (12.5%).').waitFor();
  await page.getByRole('button', { name: 'Show data table' }).click();
  await page.getByRole('row', { name: /2026-02-13.*-10\.0000000000/ }).waitFor();
  await page.getByRole('button', { name: 'By country' }).click();
  await page.getByRole('row', { name: /Unknown.*9\.0000000000/ }).waitFor();
  await page.getByRole('button', { name: 'By product' }).click();
  await page.getByRole('button', { name: 'Filter by product P' }).click();
  assert.equal(await page.getByLabel('Product ID').inputValue(), 'P');
  await page.getByLabel('Country', { exact: true }).fill('US');
  await page.getByLabel('From date', { exact: true }).fill('2026-02-01');
  await page.getByLabel('Through date', { exact: true }).fill('2026-02-28');
  await page.getByRole('button', { name: 'Apply filters' }).press('Enter');
  await page.getByText('10 USD', { exact: true }).waitFor();
  await page.getByRole('button', { name: 'Cohorts', exact: true }).click();
  await page.getByRole('row', { name: '2026-01 1 2 1 28 / 28 50%' }).waitFor();
  await page.getByRole('row', { name: '2026-02 0 1 0 28 / 28 0%' }).waitFor();
  await page.reload();
  await page.getByRole('row', { name: '2026-01 1 2 1 28 / 28 50%' }).waitFor();
  assert.equal(new URL(page.url()).searchParams.get('version'), replacement.resource_id);
  assert.equal(await page.getByLabel('Country', { exact: true }).inputValue(), 'US');
  const sourceRequest = page.waitForResponse(response => new URL(response.url()).pathname.endsWith('/rows'));
  await page.getByRole('button', { name: 'Inspect rows for Net observed sales' }).press('Enter');
  const sourceResult = await ok(await sourceRequest);
  assert.deepEqual(sourceResult.items.map(row => row.source_row_number), [6, 9]);
  const sourceRows = page.getByRole('region', { name: 'Normalized source rows' }).getByRole('row');
  for (const [line, invoice, amount] of [[6, 'T3', '20.0000000000'], [9, 'R1', '-10.0000000000']]) {
    const row = sourceRows.filter({ has: page.getByText(`CSV row ${line}`, { exact: true }) });
    await row.getByRole('cell', { name: invoice, exact: true }).waitFor();
    await row.getByRole('cell', { name: amount, exact: true }).waitFor();
  }
  assert.equal(await sourceRows.count(), 3);
  await page.getByRole('button', { name: 'Excluded parseable' }).click();
  const excluded = sourceRows.filter({ has: page.getByText('CSV row 11', { exact: true }) });
  await excluded.getByRole('cell', { name: 'C1', exact: true }).waitFor();
  await excluded.getByRole('cell', { name: '4.0000000000', exact: true }).waitFor();
  await page.getByLabel('Product ID').fill('unknown-product');
  await page.getByRole('button', { name: 'Apply filters' }).click();
  await page.getByText('No qualifying rows for these filters.', { exact: true }).waitFor();
  await page.getByText('No source rows for these filters and bucket.').waitFor();
  await page.getByRole('button', { name: 'Clear filters' }).click();
  await page.getByText('83 USD', { exact: true }).waitFor();
  await page.getByRole('button', { name: 'Cohorts', exact: true }).click();
  await page.getByRole('row', { name: '2026-01 2 2 1 30 / 31 Not defined' }).waitFor();
  for (const [width, height] of [[1440, 900], [1920, 1080], [768, 1024], [390, 844]]) {
    await page.setViewportSize({ width, height });
    assert.equal(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth), true);
    if (process.env.C05_CAPTURE === '1') {
      const screenshots = resolve('test-results/c05');
      await mkdir(screenshots, { recursive: true });
      await page.evaluate(() => window.scrollTo(0, 0));
      await page.screenshot({ path: resolve(screenshots, `overview-${width}.png`) });
      if (width === 1440 || width === 390) {
        await page.getByRole('heading', { name: 'Customer cohorts' }).scrollIntoViewIfNeeded();
        await page.screenshot({ path: resolve(screenshots, `cohorts-${width}.png`) });
      }
    }
  }
  await viewer.goto(page.url());
  await viewer.getByText('83 USD', { exact: true }).waitFor();
  assert.equal((await ok(await api.get(datasetPath))).current_version_id, version);
  await viewer.getByRole('link', { name: 'Decision scenarios' }).click();
  await viewer.getByRole('link', { name: 'Dataset overview' }).click();
  assert.equal(new URL(viewer.url()).searchParams.get('version'), replacement.resource_id);
  await viewer.getByText('83 USD', { exact: true }).waitFor();

  await page.setViewportSize({ width: 1440, height: 900 });
  await page.getByRole('link', { name: 'Decision scenarios' }).click();
  assert.equal(new URL(page.url()).searchParams.get('version'), replacement.resource_id);
  await page.getByLabel('Scenario title').fill('Review February assortment');
  await page.getByLabel('Assumptions').fill('The declared calendar covers the sales file.');
  await page.getByLabel('Observations').fill('The published replacement has 83 USD in net observed sales.');
  await page.getByLabel('Limitations and open questions').fill('Inventory and product exposure are unknown.');
  await page.getByRole('button', { name: 'Create scenario' }).press('Enter');
  await page.getByRole('heading', { name: 'Review February assortment' }).waitFor();
  const scenarioApi = `${prefix}/scenarios/${new URL(page.url()).pathname.split('/').at(-1)}`;
  const first = await ok(await api.get(scenarioApi));
  assert.equal(first.version_id, replacement.resource_id);
  assert.equal(first.revision, 0);
  await page.getByLabel('Assumptions').fill('This stale edit must never be written.');
  await ok(await api.patch(scenarioApi, { headers: await headers(api, origin), data: {
    expected_revision: 0, assumptions: 'The snapshot covers February. Inventory records are unavailable.',
  } }));
  const scenarioSave = page.getByRole('button', { name: 'Save scenario' });
  await scenarioSave.click();
  await page.getByText('The record was changed.', { exact: false }).waitFor();
  assert.equal(await scenarioSave.isDisabled(), true);
  await page.getByRole('button', { name: 'Discard edits and load latest' }).click();
  await page.getByText('Draft · Revision 1').waitFor();
  assert.equal(await page.getByLabel('Assumptions').inputValue(), 'The snapshot covers February. Inventory records are unavailable.');
  await page.getByLabel('Assumptions').fill('Only source-local sales dates are represented.');
  await page.getByLabel('Status', { exact: true }).selectOption('reviewed');
  await scenarioSave.click();
  await page.getByText('Reviewed · Revision 2').waitFor();

  const me = await ok(await api.get('/api/v1/me'));
  const newTask = page.locator('section').filter({ has: page.getByRole('heading', { name: 'New decision task' }) });
  await newTask.getByLabel('Task title').fill('Check the assortment source rows');
  await newTask.getByRole('option', { name: 'You · owner' }).waitFor({ state: 'attached' });
  const assignee = newTask.getByLabel('Assignee');
  const createTask = newTask.getByRole('button', { name: 'Create task' });
  await assignee.selectOption(viewerMember.user_id);
  await newTask.getByLabel('Due date').fill('2026-03-01');
  const viewerMembershipPath = `${prefix}/memberships/${viewerMember.user_id}`;
  await ok(await api.patch(viewerMembershipPath, { headers: await headers(api, origin), data: { role: 'viewer', active: false } }));
  await createTask.click();
  await newTask.getByRole('alert').getByText('Select an active member of this workspace.').waitFor();
  const inactiveOption = assignee.locator('option:checked:disabled').filter({ hasText: 'Inactive member' });
  await inactiveOption.waitFor({ state: 'attached' });
  assert.equal(await createTask.isDisabled(), true);
  assert.equal(await newTask.getByLabel('Task title').inputValue(), 'Check the assortment source rows');
  assert.equal(await newTask.getByLabel('Due date').inputValue(), '2026-03-01');
  await assignee.selectOption(me.user.id);
  await createTask.click();
  const task = page.getByRole('listitem').filter({ has: page.getByRole('heading', { name: 'Check the assortment source rows' }) });
  await task.getByText('Assignee You').waitFor();
  await task.getByText('Edit task', { exact: true }).click();
  await task.getByLabel('Status', { exact: true }).selectOption('done');
  await task.getByRole('button', { name: 'Save task' }).click();
  await task.getByRole('alert').getByText('Record an outcome with at least five nonblank characters.').waitFor();
  await task.getByLabel('Outcome').fill('Reviewed both lines and recorded a coverage follow-up.');
  await task.getByRole('button', { name: 'Save task' }).click();
  await task.getByText('Done · Revision 1').waitFor();
  await page.reload();
  await task.getByRole('paragraph').filter({ hasText: 'Reviewed both lines and recorded a coverage follow-up.' }).waitFor();
  assert.equal(await page.getByLabel('Assumptions').inputValue(), 'Only source-local sales dates are represented.');
  assert.equal((await ok(await api.get(scenarioApi))).version_id, replacement.resource_id);
  await ok(await api.patch(viewerMembershipPath, { headers: await headers(api, origin), data: { role: 'viewer', active: true } }));
  await viewer.goto(page.url());
  await viewer.getByText('Only source-local sales dates are represented.').waitFor();
  await viewer.getByText('Done · Revision 1').waitFor();
  assert.equal(await viewer.getByRole('button', { name: 'Save scenario' }).count(), 0);
  assert.equal(await viewer.getByRole('heading', { name: 'New decision task' }).count(), 0);
  await viewer.getByRole('link', { name: 'Decision scenarios' }).click();
  assert.equal(new URL(viewer.url()).searchParams.get('version'), replacement.resource_id);
  await viewer.getByRole('link', { name: 'Dataset overview' }).click();
  await viewer.getByText('83 USD', { exact: true }).waitFor();
  for (const [width, height] of [[1440, 900], [1920, 1080], [768, 1024], [390, 844]]) {
    await page.setViewportSize({ width, height });
    assert.equal(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth), true);
    if (process.env.C06_CAPTURE === '1') {
      const folder = resolve('test-results/c06');
      await mkdir(folder, { recursive: true });
      await page.screenshot({ path: resolve(folder, `decisions-${width}.png`), fullPage: true });
    }
  }

  const forecastUrl = versionId => `${origin}/t/${tenant}/datasets/${dataset}/forecasts?version=${versionId}`;
  await page.goto(forecastUrl(version));
  await page.getByLabel('Product IDs').fill('SKU-1');
  await page.getByRole('button', { name: 'Queue forecast' }).press('Enter');
  await page.getByRole('heading', { name: 'Eligibility reasons' }).waitFor();
  await page.getByText(/At least 56 complete days/).waitFor();
  assert.equal(await page.getByRole('region', { name: 'Versioned predictions' }).count(), 0);
  await forecastViewports(page, 'ineligible', page.getByRole('heading', { name: 'Development backtest' }));

  const forecastRecords = ['Ticket,Item,Date,Units,Price,Buyer,Country'];
  for (let index = 0; index < 56; index++) {
    const day = new Date(Date.UTC(2026, 6, 1 + index)).toISOString().slice(0, 10);
    forecastRecords.push(`F${index},WEEKLY,${day}T12:00:00,${index % 7 + 1},2.5,B1,US`);
  }
  const forecastFile = Buffer.from(forecastRecords.join('\n') + '\n');
  const forecastUpload = await ok(await api.post(uploadPath, { headers: await headers(api, origin),
    multipart: { encoding: 'utf-8-sig', file: { name: 'synthetic-weekly.csv', mimeType: 'text/csv', buffer: forecastFile } },
  }), 202);
  await waitFor(async () => (await ok(await api.get(`${prefix}/uploads/${forecastUpload.resource_id}`))).status === 'profiled');
  const forecastMapping = await ok(await api.post(`${prefix}/uploads/${forecastUpload.resource_id}/mappings`, {
    headers: await headers(api, origin), data: retailMapping,
  }), 201);
  const prepared = await ok(await api.post(`${datasetPath}/versions`, { headers: await headers(api, origin), data: {
    mapping_ids: [forecastMapping.id], source_mode: 'replacement', base_version_id: null,
    coverage: { complete_from: '2026-07-01', complete_to: '2026-08-25', missing_day_policy: 'unknown', unknown_dates: [],
      assertion: 'All 56 synthetic source-local dates are observed.' },
  } }), 202);
  const forecastVersion = prepared.resource_id;
  await waitFor(async () => (await ok(await api.get(`${prefix}/jobs/${prepared.job_id}`))).status === 'succeeded');
  await page.goto(reviewUrl(forecastVersion));
  const forecastWarnings = (await ok(await api.get(`${prefix}/versions/${forecastVersion}/findings?severity=warning`))).items;
  for (const warning of forecastWarnings) {
    const field = page.getByLabel(`Reason for acknowledging ${warning.rule_code.replaceAll('_', ' ')}`, { exact: true });
    await field.fill('Reviewed this warning in the synthetic forecasting fixture.');
    await field.locator('..').locator('..').getByRole('button', { name: 'Acknowledge warning' }).click();
    await field.waitFor({ state: 'detached' });
  }
  await page.getByLabel('Publication reason').fill('Publish the complete synthetic forecasting calendar.');
  await page.getByRole('button', { name: 'Publish version' }).click();
  await page.getByText('Version published at revision 5.').waitFor();
  await page.goto(`${origin}/t/${tenant}/datasets/${dataset}/overview?version=${forecastVersion}`);
  await page.getByRole('link', { name: 'Forecasts', exact: true }).click();
  assert.equal(page.url(), forecastUrl(forecastVersion));
  await page.goto(`${origin}/t/${tenant}/datasets/${dataset}/forecasts`);
  await page.waitForURL(forecastUrl(forecastVersion));

  await stop(worker);
  worker = undefined;
  const eventsUrl = `${origin}${prefix}/events`;
  await page.route(eventsUrl, route => route.fulfill({ status: 503 }), { times: 1 });
  await page.getByLabel('Product IDs').fill('WEEKLY\nUNKNOWN-SKU');
  await page.getByLabel('Country (optional)').fill('US');
  await page.getByRole('button', { name: 'Queue forecast' }).press('Enter');
  await page.getByText('Waiting for worker', { exact: true }).waitFor();
  await page.getByText('Polling every 5 seconds', { exact: true }).waitFor();
  await page.getByText('Live updates', { exact: true }).waitFor();
  const backtestUrl = page.url();
  assert.match(new URL(backtestUrl).searchParams.get('run'), /^[a-f0-9-]{36}$/);
  await page.reload();
  assert.equal(page.url(), backtestUrl);
  await page.getByText('Waiting for worker', { exact: true }).waitFor();
  await page.getByText('Live updates', { exact: true }).waitFor();
  const reportPath = `${prefix}/experiments/${new URL(backtestUrl).searchParams.get('run')}`;
  const backtest = await ok(await api.get(reportPath));
  const jobUrl = `${origin}${prefix}/jobs/${backtest.job_id}`;
  const reportUrl = `${origin}${reportPath}`;
  let allowCompletedRead = false;
  await page.route(jobUrl, async route => {
    const response = await route.fetch();
    if ((await response.json()).status === 'succeeded' && !allowCompletedRead) {
      await route.fulfill({ status: 503, json: { detail: 'Synthetic job status interruption.' } });
    } else {
      await route.fulfill({ response });
    }
  });
  let interruptedReport = false;
  await page.route(reportUrl, async route => {
    const response = await route.fetch();
    if ((await response.json()).state === 'ready' && !interruptedReport) {
      interruptedReport = true;
      await route.fulfill({ status: 503, json: { detail: 'Synthetic forecast report interruption.' } });
    } else {
      await route.fulfill({ response });
    }
  });
  worker = start('worker');
  await page.getByText('Synthetic job status interruption.').waitFor();
  await page.getByText('Polling every 5 seconds', { exact: true }).waitFor();
  allowCompletedRead = true;
  await page.getByText('Synthetic forecast report interruption.').waitFor();
  await page.getByText('Retrying the forecast report in 5 seconds.').waitFor();
  await page.locator('#forecast-report').getByText('Complete', { exact: true }).waitFor();
  const historyPoints = page.getByRole('region', { name: 'Versioned predictions' });
  await historyPoints.getByRole('row', { name: 'WEEKLY 2026-07-29 2026-07-28 1 7-day seasonal naive 1 1' }).waitFor();
  await page.unroute(jobUrl);
  await page.unroute(reportUrl);
  const metrics = page.getByRole('region', { name: 'Baseline error summary' });
  await metrics.getByRole('row', { name: '7-day seasonal naive WAPE 0% 21' }).waitFor();
  await metrics.getByRole('row', { name: 'Trailing 7-day mean WAPE 42.8571% 21' }).waitFor();
  await page.getByText('Excluded for insufficient early activity · UNKNOWN-SKU').waitFor();
  await page.getByRole('button', { name: 'Next page' }).click();
  await page.getByRole('button', { name: 'First page' }).waitFor();
  assert.equal(await historyPoints.getByRole('row').count(), 18);
  await forecastViewports(page, 'backtest', page.getByRole('heading', { name: 'Development errors' }));

  await page.getByLabel('Run type').selectOption('forecast');
  await page.getByText(/Queueing records exposure through 2026-08-25/).waitFor();
  await page.getByLabel('Product IDs').fill('WEEKLY');
  await page.getByRole('button', { name: 'Queue forecast' }).click();
  await page.getByRole('heading', { name: 'Future predictions' }).waitFor();
  await historyPoints.getByRole('row', { name: 'WEEKLY 2026-08-26 2026-08-25 1 7-day seasonal naive 1' }).waitFor();
  assert.equal(await historyPoints.getByRole('columnheader', { name: 'Actual units' }).count(), 0);
  const runId = new URL(page.url()).searchParams.get('run');
  await page.getByText('Run provenance', { exact: true }).click();
  await page.getByText(forecastVersion, { exact: true }).waitFor();
  await page.getByLabel('Scenario title').fill('Compare summer planning quantities');
  await page.getByLabel('Assumptions').fill('Apply a uniform adjustment for planning review.');
  await page.getByLabel('Adjustment (%)').fill('12.5');
  await page.getByRole('button', { name: 'Save comparison' }).press('Enter');
  const comparison = page.getByRole('region', { name: 'Scenario projection' });
  await comparison.getByRole('row', { name: 'WEEKLY 2026-08-26 1 1.125 0.125' }).waitFor();
  await page.getByText(/Saved adjustment 12\.5%.*does not estimate a causal effect/).waitFor();
  const forecastTask = page.getByRole('listitem').filter({ hasText: 'Check summer planning assumptions' });
  await page.getByLabel('Task title').fill('Check summer planning assumptions');
  await page.getByLabel('Assignee').selectOption(me.user.id);
  await page.getByRole('button', { name: 'Create task' }).press('Enter');
  await forecastTask.getByText('Assignee You').waitFor();
  await page.reload();
  await forecastTask.getByText('Assignee You').waitFor();
  const savedPath = `${prefix}/scenarios/${new URL(page.url()).pathname.split('/').at(-1)}`;
  const saved = await ok(await api.get(savedPath));
  assert.equal(saved.version_id, forecastVersion);
  assert.equal(saved.experiment_id, runId);
  assert.equal(Number(saved.adjustment_pct), 12.5);
  const storedTasks = await ok(await api.get(`${savedPath}/tasks`));
  assert.equal(storedTasks.items.length, 1);
  assert.equal(storedTasks.items[0].scenario_id, saved.id);
  assert.equal(storedTasks.items[0].assignee_id, me.user.id);
  await comparison.getByRole('row', { name: 'WEEKLY 2026-08-26 1 1.125 0.125' }).waitFor();
  await forecastViewports(page, 'comparison', page.getByRole('heading', { name: 'Assumption-based comparison' }));
  await viewer.route(`${origin}${savedPath}/projection`, async route => {
    await ok(await api.patch(savedPath, { headers: await headers(api, origin),
      data: { expected_revision: saved.revision, adjustment_pct: 25 } }));
    await route.continue();
  }, { times: 1 });
  await viewer.goto(page.url());
  const staleComparison = viewer.getByRole('alert').filter({ hasText: 'Load the latest scenario to view its comparison.' });
  await staleComparison.getByRole('button', { name: 'Try again' }).click();
  await viewer.getByRole('region', { name: 'Scenario projection' })
    .getByRole('row', { name: 'WEEKLY 2026-08-26 1 1.25 0.25' }).waitFor();
  assert.equal(await viewer.getByRole('button', { name: 'Save scenario' }).count(), 0);
  await viewer.getByRole('link', { name: 'Linked forecast experiment' }).click();
  await viewer.getByRole('heading', { name: 'Future predictions' }).waitFor();
  assert.equal(new URL(viewer.url()).searchParams.get('run'), runId);
  assert.equal(await viewer.getByRole('button', { name: 'Queue forecast' }).count(), 0);
  assert.equal(await viewer.getByRole('button', { name: 'Save comparison' }).count(), 0);
  console.log(`Verified a persisted C08 job across reload, eligibility reasons, versioned errors and predictions, and an assigned comparison task. Synthetic fixture SHA-256 ${createHash('sha256').update(forecastFile).digest('hex')}.`);
  assert.deepEqual(browserErrors, []);
  console.log(`Native PostgreSQL / Chrome ${browser.version()} reconciled ${count} rows with exact decimals. Reload recovered persisted build stage and the new worker finished attempt 2.`);
  console.log('Reviewed warnings, published two snapshots, explicitly resubmitted after a revision conflict, then rolled back at revision 4.');
  console.log('Rendered eight KPI cards from an earlier publication with shared filters. Verified fixed cohorts, coverage gaps, exact row lineage, empty results and viewer access at desktop and mobile widths.');
  console.log('Saved a scenario on the selected snapshot, recovered an edit conflict and a deactivated assignee, persisted a task outcome across reload, and verified viewer navigation on the pinned snapshot.');
});
