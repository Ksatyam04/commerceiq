import assert from 'node:assert/strict';
import { spawn } from 'node:child_process';
import { createHash, randomUUID } from 'node:crypto';
import { mkdir } from 'node:fs/promises';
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

test('Native upload, quality review, worker recovery, publication and rollback', { timeout: 240000 }, async (t) => {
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
  await ok(await api.post(`${prefix}/memberships`, { headers: await headers(api, origin), data: { email, role: 'viewer' } }), 201);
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

  const nextFile = Buffer.from('Receipt,Product,Day,Count,Rate\nF01,S3,2026-02-12,3,2.100001\n');
  const next = await ok(await api.post(uploadPath, { headers: await headers(api, origin),
    multipart: { encoding: 'utf-8-sig', file: { name: 'fresh-snapshot.csv', mimeType: 'text/csv', buffer: nextFile } },
  }), 202);
  await waitFor(async () => (await ok(await api.get(`${prefix}/uploads/${next.resource_id}`))).status === 'profiled');
  const mapped = await ok(await api.post(`${prefix}/uploads/${next.resource_id}/mappings`, {
    headers: await headers(api, origin),
    data: { ...Object.fromEntries(['sheet_name', 'parse_options', 'semantic_rules'].map(k => [k, revisions[1][k]])),
      field_map: { invoice_id: 'Receipt', product_id: 'Product', event_local: 'Day', quantity: 'Count', unit_price: 'Rate' } },
  }), 201);
  const replacement = await ok(await api.post(`${datasetPath}/versions`, { headers: await headers(api, origin),
    data: { mapping_ids: [mapped.id], source_mode: 'replacement', base_version_id: null, coverage: candidate.coverage },
  }), 202);
  await page.goto(reviewUrl(replacement.resource_id));
  await page.getByText('6.3000030000', { exact: true }).first().waitFor();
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
  await page.getByLabel('Reason for acknowledging missing customer id').fill('The valid sale is anonymous and stays in sales.');
  await page.getByRole('button', { name: 'Acknowledge warning' }).click();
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
  assert.deepEqual(browserErrors, []);
  console.log(`Native PostgreSQL / Chrome ${browser.version()} reconciled ${count} rows with exact decimals. Reload recovered persisted build stage and the new worker finished attempt 2.`);
  console.log('Reviewed warnings, published two snapshots, explicitly resubmitted after a revision conflict, then rolled back at revision 4.');
});
