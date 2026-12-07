// Run with JEXT_TEST_PYTHON and JEXT_TEST_CHROMIUM set to the installed runtimes.
// The Python fixture provisions a temporary real SQLite database; no API is mocked.
import { chromium } from 'playwright-core';
import { spawn, execFileSync } from 'node:child_process';
import { mkdtempSync, rmSync, readFileSync } from 'node:fs';
import { tmpdir } from 'node:os';
import { join } from 'node:path';
import https from 'node:https';
import http from 'node:http';
import net from 'node:net';
import assert from 'node:assert/strict';

const root = process.cwd();
const dir = mkdtempSync(join(tmpdir(), 'uc146-browser-'));
const children = [];
const python = process.env.JEXT_TEST_PYTHON ?? 'python';
const env = { ...process.env, PYTHONDONTWRITEBYTECODE: '1', PYTHONWARNINGS: 'ignore' };
let browser, proxy;
let serverLog = '';

async function freePort() {
  const socket = net.createServer();
  await new Promise((resolve, reject) => socket.listen(0, '127.0.0.1', () => resolve(undefined)).on('error', reject));
  const address = socket.address();
  assert(address && typeof address !== 'string');
  const port = address.port;
  await new Promise(resolve => socket.close(resolve));
  return port;
}
async function ready(url) {
  for (let i = 0; i < 200; i++) {
    try { if ((await fetch(url)).status < 500) return; } catch { /* still starting */ }
    await new Promise(resolve => setTimeout(resolve, 100));
  }
  throw new Error(`Server failed to start: ${url}`);
}
function start(command, args, options) {
  const child = spawn(command, args, options);
  child.stdout.on('data', data => { serverLog = (serverLog + data).slice(-6000); });
  child.stderr.on('data', data => { serverLog = (serverLog + data).slice(-6000); });
  children.push(child);
}
async function stop(child) {
  if (child.exitCode !== null || child.signalCode !== null) return;
  child.kill('SIGTERM');
  const timer = setTimeout(() => child.kill('SIGKILL'), 3000);
  await new Promise(resolve => child.once('exit', resolve));
  clearTimeout(timer);
}
async function enabled(locator) {
  await locator.waitFor({ state: 'visible' });
  for (let i = 0; i < 150; i++) {
    if (await locator.isEnabled()) return;
    await new Promise(resolve => setTimeout(resolve, 100));
  }
  throw new Error('Control did not become available for the confirmed report');
}
async function bounded(promise, label) {
  let timer;
  try {
    return await Promise.race([promise, new Promise((_, reject) => {
      timer = setTimeout(() => reject(new Error(`${label} timed out`)), 15000);
    })]);
  } finally {
    clearTimeout(timer);
  }
}

try {
  const database = join(dir, 'db.sqlite3');
  execFileSync(python, ['-c', 'import sys; sys.path.insert(0,"tests"); from test_uc146_delivery_reporting import seed; seed(sys.argv[1])', database], { cwd: root, env });
  execFileSync('openssl', ['req', '-x509', '-newkey', 'rsa:2048', '-nodes', '-keyout', join(dir, 'key.pem'), '-out', join(dir, 'cert.pem'), '-days', '1', '-subj', '/CN=localhost'], { stdio: 'ignore' });
  const apiPort = await freePort();
  let vitePort = await freePort();
  while (vitePort === apiPort) vitePort = await freePort();
  proxy = https.createServer({ key: readFileSync(join(dir, 'key.pem')), cert: readFileSync(join(dir, 'cert.pem')) }, (request, response) => {
    const api = request.url.startsWith('/api/');
    const upstream = http.request({ host: '127.0.0.1', port: api ? apiPort : vitePort, path: request.url,
      method: request.method, headers: { ...request.headers, 'x-forwarded-proto': 'https', 'x-forwarded-host': request.headers.host } }, reply => {
      response.writeHead(reply.statusCode, reply.headers);
      reply.pipe(response);
    });
    response.on('close', () => upstream.destroy());
    upstream.on('error', () => { if (!response.headersSent) response.writeHead(502); response.end(); });
    request.pipe(upstream);
  });
  await new Promise(resolve => proxy.listen(0, '127.0.0.1', resolve));
  const proxyAddress = proxy.address();
  assert(proxyAddress && typeof proxyAddress !== 'string');
  const origin = `https://localhost:${proxyAddress.port}`;
  const apiEnv = { ...env, JEXT_DATABASE_PATH: database, JEXT_TRUSTED_ORIGINS: origin,
    JEXT_SESSION_COOKIE_NAME: 'session', JEXT_SESSION_CSRF_SECRET: Buffer.alloc(32, 97).toString('base64url'),
    JEXT_SESSION_LIFETIME_SECONDS: '3600', JEXT_RECOVERY_LIFETIME_SECONDS: '3600',
    JEXT_ALLOCATION_CHOICES_PATH: '/api/workspaces/{workspace_id}/allocation-choices' };
  start(python, ['-m', 'uvicorn', 'backend.app:create_app', '--factory', '--host', '127.0.0.1', '--port', String(apiPort), '--proxy-headers', '--forwarded-allow-ips', '127.0.0.1'], { cwd: root, env: apiEnv });
  start('node', ['node_modules/vite/bin/vite.js', '--host', '127.0.0.1', '--port', String(vitePort), '--strictPort'], { cwd: root, env });
  await Promise.all([ready(`http://127.0.0.1:${apiPort}/docs`), ready(`http://127.0.0.1:${vitePort}/`)]);
  browser = await chromium.launch({ executablePath: process.env.JEXT_TEST_CHROMIUM, headless: true, args: ['--no-sandbox'] });
  const context = await browser.newContext({ ignoreHTTPSErrors: true, acceptDownloads: true });
  const page = await context.newPage();
  page.setDefaultTimeout(30000);
  const browserErrors = [];
  page.on('pageerror', error => browserErrors.push(error.message));
  page.on('console', message => { if (message.text().includes('No queryFn was passed')) browserErrors.push(message.text()); });
  const requests = [];
  page.on('request', request => {
    if (request.url().endsWith('/reports/delivery/query')) requests.push(request.postDataJSON());
  });
  await page.goto(origin, { waitUntil: 'domcontentloaded' });
  await page.getByLabel('Email').first().fill('alice@example.test');
  await page.getByLabel('Password').first().fill('correct horse battery staple');
  await page.getByRole('button', { name: 'Sign in', exact: true }).click();
  await page.getByRole('combobox', { name: 'Workspace' }).click({ timeout: 30000, noWaitAfter: true });
  await page.getByRole('option', { name: 'Workspace', exact: true }).click();
  await page.getByRole('combobox', { name: 'Project' }).click();
  await page.getByRole('option', { name: 'Project', exact: true }).click();
  await page.getByRole('button', { name: 'Pulse', exact: true }).click();
  const allTime = page.waitForResponse(response => response.url().endsWith('/reports/delivery/query') && response.status() === 200 && response.request().postDataJSON().dateRange === null);
  await page.getByRole('button', { name: 'All time' }).click();
  const allTimeResponse = await allTime;
  assert.equal(allTimeResponse.request().postDataJSON().projectId, 'project');
  assert.match((await allTimeResponse.request().allHeaders()).cookie ?? '', /(?:^|;\s*)session=/);
  await page.getByRole('heading', { name: 'Sprint sprint1' }).waitFor();
  const sprint1 = page.getByRole('heading', { name: 'Sprint sprint1' }).locator('..');
  await sprint1.getByRole('button', { name: 'Expand details' }).first().click();
  const details = page.getByRole('region', { name: 'Report details' });
  await details.getByRole('table', { name: 'Recorded values' }).waitFor();
  assert.match(await details.textContent(), /5/);
  const inspect = page.waitForResponse(response => response.url().endsWith('/reports/delivery/query') && response.request().postDataJSON().contributor?.kind === 'commitment');
  await details.getByRole('button', { name: 'Inspect value' }).click();
  const inspectResponse = await inspect;
  assert.equal(inspectResponse.status(), 200);
  assert.equal(inspectResponse.request().postDataJSON().cutoff, null, 'inspecting a value does not change historical scope');
  await details.getByRole('button', { name: 'Task 1' }).waitFor();
  await details.getByRole('button', { name: 'Task 1' }).click();
  const dialog = page.getByRole('dialog');
  await dialog.waitFor();
  await dialog.getByText('Task 1', { exact: true }).first().waitFor();
  await dialog.getByRole('button', { name: 'Close', exact: true }).click();
  const beforeBrush = requests.length;
  const slider = page.getByRole('slider', { name: 'Start of completed range for Sprint sprint1' });
  const previousRange = await slider.getAttribute('aria-valuenow');
  await slider.focus();
  await slider.press('ArrowRight');
  assert.notEqual(await slider.getAttribute('aria-valuenow'), previousRange, 'keyboard range selection changes the chart');
  await page.waitForTimeout(300);
  assert.equal(requests.length, beforeBrush, 'chart range must not request a wider report');
  const pointTime = page.waitForResponse(response => response.url().endsWith('/reports/delivery/query') && response.status() === 200 && response.request().postDataJSON().cutoff?.utcTime?.startsWith('2020-01-01T00:00:00'));
  await details.getByRole('button', { name: 'View selected historical time' }).click();
  await pointTime;
  const pointReturn = page.waitForResponse(response => response.url().endsWith('/reports/delivery/query') && response.status() === 200 && response.request().postDataJSON().cutoff === null);
  await page.getByRole('button', { name: 'Return to live report' }).click();
  await pointReturn;
  await enabled(page.getByRole('combobox', { name: 'First comparison Sprint' }));
  await page.getByRole('combobox', { name: 'First comparison Sprint' }).click();
  await page.getByRole('option', { name: 'sprint1', exact: true }).click();
  await page.getByRole('combobox', { name: 'Second comparison Sprint' }).click();
  const compare = page.waitForResponse(response => response.url().endsWith('/reports/delivery/query') && response.status() === 200 && response.request().postDataJSON().comparisonSprintIds?.join(',') === 'sprint1,sprint2');
  await page.getByRole('option', { name: 'sprint2', exact: true }).click();
  await compare;
  const comparison = page.getByRole('table', { name: 'Sprint comparison' });
  await comparison.waitFor();
  assert.match(await comparison.getByRole('row').filter({ hasText: 'commitment' }).textContent(), /5.*3.*-2/);
  const historical = page.waitForResponse(response => response.url().endsWith('/reports/delivery/query') && response.status() === 200 && response.request().postDataJSON().cutoff?.kind === 'utcTime');
  await page.getByLabel('As of UTC time').fill('2020-01-03T00:00');
  await historical;
  await page.getByText('As of: 2020-01-03T00:00:00.000Z').waitFor();
  const historicalRow = page.getByRole('table', { name: 'Sprint comparison' }).getByRole('row').filter({ hasText: 'commitment' });
  await historicalRow.waitFor();
  const cells = historicalRow.getByRole('cell');
  assert.equal(await cells.nth(1).textContent(), '5');
  assert.match(await cells.nth(2).textContent(), /Unavailable/);
  assert.match(await page.getByRole('combobox', { name: 'Second comparison Sprint' }).textContent(), /sprint2.*unavailable/i);
  await page.getByRole('combobox', { name: 'Metric', exact: true }).click();
  await page.getByRole('option', { name: 'Task completion', exact: true }).click();
  await page.getByText('Current Task completion is unavailable for an As of report.').waitFor();
  const live = page.waitForResponse(response => response.url().endsWith('/reports/delivery/query') && response.status() === 200 && response.request().postDataJSON().cutoff === null);
  await page.getByRole('button', { name: 'Return to live report' }).click();
  await live;
  await page.getByText('Current Task completion; older Sprints are not historical snapshots.').first().waitFor();
  const narrowed = page.waitForResponse(response => {
    if (!response.url().endsWith('/reports/delivery/query') || response.status() !== 200) return false;
    const range = response.request().postDataJSON().dateRange;
    return range?.startUtcDate === '2020-01-01' && range?.endUtcDate === '2020-01-14';
  });
  await page.getByLabel('Start date (UTC)').fill('2020-01-01');
  await page.getByLabel('End date (UTC)').fill('2020-01-14');
  await narrowed;
  const eventPicker = page.getByRole('combobox', { name: 'Recorded event' });
  await enabled(eventPicker);
  await eventPicker.click();
  const eventReport = page.waitForResponse(response => response.url().endsWith('/reports/delivery/query') && response.status() === 200 && response.request().postDataJSON().cutoff?.eventId === 'estimate1');
  await page.getByRole('option', { name: /estimate1/ }).click();
  await eventReport;
  await page.getByText('Current Task completion is unavailable for an As of report.').waitFor();
  const allTimeHistorical = page.waitForResponse(response => response.url().endsWith('/reports/delivery/query') && response.status() === 200 && response.request().postDataJSON().dateRange === null && response.request().postDataJSON().cutoff?.eventId === 'estimate1');
  await page.getByRole('button', { name: 'All time' }).click();
  await allTimeHistorical;

  // Hold a real live response while a newer historical selection is accepted.
  let release = () => { throw new Error('Report hold was not initialized'); };
  let received, completed;
  const held = new Promise(resolve => { release = () => resolve(undefined); });
  const arrived = new Promise(resolve => { received = resolve; });
  const delivered = new Promise((resolve, reject) => { completed = { resolve, reject }; });
  const holdLive = async route => {
    if (route.request().postDataJSON().cutoff !== null) { await route.continue(); return; }
    try {
      const actual = await route.fetch();
      received();
      await held;
      await route.fulfill({ response: actual });
      completed.resolve();
    } catch (error) { completed.reject(error); }
  };
  await page.route('**/reports/delivery/query', holdLive);
  await page.getByRole('button', { name: 'Return to live report' }).click();
  await bounded(arrived, 'Older report request');
  const newest = page.waitForResponse(response => response.url().endsWith('/reports/delivery/query') && response.status() === 200 && response.request().postDataJSON().cutoff?.utcTime?.startsWith('2020-01-04'));
  await page.getByLabel('As of UTC time').fill('2020-01-04T00:00');
  await newest;
  release();
  await bounded(delivered, 'Older report response');
  await page.unroute('**/reports/delivery/query', holdLive);
  await page.waitForTimeout(300);
  await page.getByText('As of: 2020-01-04T00:00:00.000Z').waitFor();
  await page.getByText('Current Task completion is unavailable for an As of report.').waitFor();
  assert.deepEqual(browserErrors, []);
  console.log('UC-146 browser inspection, popup, comparison, local range and historical cutoff: passed');
} catch (error) {
  console.error(error);
  console.error(serverLog);
  process.exitCode = 1;
} finally {
  if (browser) await browser.close();
  if (proxy) { proxy.closeAllConnections(); await new Promise(resolve => proxy.close(resolve)); }
  await Promise.all(children.map(stop));
  rmSync(dir, { recursive: true, force: true });
}
