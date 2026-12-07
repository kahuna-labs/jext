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
const dir = mkdtempSync(join(tmpdir(), 'uc145-browser-'));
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
  throw new Error('Export did not become available for the confirmed selection');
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
  execFileSync(python, ['-c', 'import sys; sys.path.insert(0,"tests"); from test_uc145_delivery_report_export import seed; seed(sys.argv[1])', database], { cwd: root, env });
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
  page.setDefaultTimeout(15000);
  const browserErrors = [];
  page.on('pageerror', error => browserErrors.push(error.message));
  page.on('console', message => { if (message.text().includes('No queryFn was passed')) browserErrors.push(message.text()); });
  let downloadCount = 0;
  page.on('download', () => { downloadCount += 1; });
  await page.goto(origin, { waitUntil: 'domcontentloaded' });
  await page.getByLabel('Email').first().fill('alice@example.test');
  await page.getByLabel('Password').first().fill('correct horse battery staple');
  await page.getByRole('button', { name: 'Sign in', exact: true }).click();
  await page.getByRole('combobox', { name: 'Workspace' }).click();
  await page.getByRole('option', { name: 'Workspace', exact: true }).click();
  await page.getByRole('combobox', { name: 'Project' }).click();
  await page.getByRole('option', { name: 'Project', exact: true }).click();
  await page.getByRole('button', { name: 'Pulse', exact: true }).click();
  await page.getByRole('button', { name: 'All time' }).click();
  const exportButton = page.getByRole('button', { name: 'Export', exact: true });
  await enabled(exportButton);
  const downloadWait = page.waitForEvent('download');
  const exported = page.waitForResponse(response => response.url().endsWith('/api/workspaces/workspace/reports/delivery/export'));
  await exportButton.click();
  const response = await exported;
  assert.equal(response.status(), 200);
  const request = response.request();
  assert.equal(request.method(), 'POST');
  const headers = await request.allHeaders();
  assert.match(headers.cookie ?? '', /(?:^|;\s*)session=/);
  assert.ok(headers['x-csrf-token']);
  assert.equal(request.postDataJSON().projectId, 'project');
  const download = await downloadWait;
  assert.equal(download.suggestedFilename(), 'delivery-report.json');
  const report = JSON.parse(readFileSync(await download.path(), 'utf8'));
  assert.equal(report.metrics.commitment.value, 5);
  assert.equal(report.metrics.taskCompletion.value, 20);
  assert.equal(report.selection.projectId, 'project');

  // Delay the real server's response while the user accepts a different selection.
  /** @type {() => void} */
  let release = () => { throw new Error('Export hold was not initialized'); };
  let received, completed;
  const held = new Promise(resolve => { release = () => resolve(undefined); });
  const arrived = new Promise(resolve => { received = resolve; });
  const delivered = new Promise((resolve, reject) => { completed = { resolve, reject }; });
  const holdExport = async route => {
    try {
      const actual = await route.fetch();
      received();
      await held;
      await route.fulfill({ response: actual });
      completed.resolve();
    } catch (error) {
      completed.reject(error);
    }
  };
  await page.route('**/reports/delivery/export', holdExport);
  await enabled(exportButton);
  await exportButton.click();
  await bounded(arrived, 'Export request');
  await page.getByLabel('As of UTC time').fill('2020-01-03T00:00');
  await page.getByRole('button', { name: 'Return to live report' }).waitFor({ state: 'visible' });
  release();
  await bounded(delivered, 'Export response');
  await page.unroute('**/reports/delivery/export', holdExport);
  await page.waitForTimeout(500);
  assert.equal(downloadCount, 1, 'an obsolete export must not download');
  await page.getByRole('button', { name: 'Return to live report' }).click();
  await enabled(exportButton);

  // Change authority after the confirmed report; the endpoint must recheck it.
  execFileSync(python, ['-c', `import json, sqlite3, sys
with sqlite3.connect(sys.argv[1]) as db:
    row = db.execute("SELECT capability_ids FROM roles WHERE id='role'").fetchone()
    caps = [x for x in json.loads(row[0]) if x != 'report_export']
    db.execute("UPDATE roles SET capability_ids=?, revision=revision+1 WHERE id='role'", (json.dumps(caps),))`, database], { cwd: root, env });
  const denied = page.waitForResponse(response => response.url().endsWith('/reports/delivery/export') && response.status() === 403);
  await exportButton.click();
  await denied;
  await page.getByText('Export denied.', { exact: true }).waitFor();
  assert.equal(downloadCount, 1);
  const refreshed = page.waitForResponse(response => response.url().endsWith('/reports/delivery/query') &&
    response.status() === 200 && response.request().postDataJSON().cutoff?.kind === 'utcTime');
  await page.getByLabel('As of UTC time').fill('2020-01-03T00:00');
  await refreshed;
  assert.equal(await exportButton.isDisabled(), true);
  assert.deepEqual(browserErrors, []);
  console.log('UC-145 browser export, obsolete selection, and revoked authority: passed');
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
