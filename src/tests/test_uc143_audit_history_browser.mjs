// Run with JEXT_TEST_PYTHON, JEXT_TEST_CHROMIUM and the required SQLite library.
// Uses a real browser, FastAPI server and temporary SQLite database.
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
const dir = mkdtempSync(join(tmpdir(), 'jext-uc143-browser-'));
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
  for (let i = 0; i < 150; i++) {
    if (children.some(child => child.exitCode !== null)) throw new Error('A test server exited');
    try { if ((await fetch(url)).status < 500) return; } catch { /* starting */ }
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
  const timer = setTimeout(() => child.kill('SIGKILL'), 5000);
  await new Promise(resolve => child.once('exit', resolve));
  clearTimeout(timer);
}
async function bounded(promise, label) {
  let timer;
  try {
    return await Promise.race([promise, new Promise((_, reject) => {
      timer = setTimeout(() => reject(new Error(`${label} timed out`)), 15000);
    })]);
  } finally { clearTimeout(timer); }
}
function updateCapabilities(database, capabilities) {
  execFileSync(python, ['-c', `import json, sqlite3, sys
with sqlite3.connect(sys.argv[1]) as db:
    db.execute("UPDATE roles SET capability_ids=?, revision=revision+1 WHERE id='role'", (json.dumps(json.loads(sys.argv[2])),))`, database, JSON.stringify(capabilities)], { cwd: root, env });
}
function setUnavailablePolicy(database, enabled) {
  execFileSync(python, ['-c', `import sqlite3, sys
with sqlite3.connect(sys.argv[1]) as db:
    db.execute("DELETE FROM security_policies WHERE id='test-policy'")
    if sys.argv[2] == 'yes':
        db.execute("INSERT INTO security_policies VALUES ('test-policy', 'workspace', 'workspace', 'workspace', '{\\"unknownRestriction\\":true}', 0)")`, database, enabled ? 'yes' : 'no'], { cwd: root, env });
}

try {
  const database = join(dir, 'db.sqlite3');
  execFileSync(python, ['-c', 'import sys; sys.path.insert(0,"tests"); from test_uc143_audit_history import seed; seed(sys.argv[1])', database], { cwd: root, env });
  execFileSync('openssl', ['req', '-x509', '-newkey', 'rsa:2048', '-nodes', '-keyout', join(dir, 'key.pem'), '-out', join(dir, 'cert.pem'), '-days', '1', '-subj', '/CN=localhost'], { stdio: 'ignore', timeout: 20000 });
  const apiPort = await freePort();
  let vitePort = await freePort();
  while (vitePort === apiPort) vitePort = await freePort();
  proxy = https.createServer({ key: readFileSync(join(dir, 'key.pem')), cert: readFileSync(join(dir, 'cert.pem')) }, (request, response) => {
    const upstream = http.request({ host: '127.0.0.1', port: request.url.startsWith('/api/') ? apiPort : vitePort,
      path: request.url, method: request.method,
      headers: { ...request.headers, 'x-forwarded-proto': 'https', 'x-forwarded-host': request.headers.host } }, reply => {
      response.writeHead(reply.statusCode, reply.headers);
      response.flushHeaders();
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
  const errors = [];
  page.on('pageerror', error => errors.push(error.message));
  let downloadCount = 0;
  page.on('download', () => { downloadCount += 1; });
  await page.goto(origin, { waitUntil: 'domcontentloaded' });
  await page.getByLabel('Email').first().fill('alice@example.test');
  await page.getByLabel('Password').first().fill('correct horse battery staple');
  await page.getByRole('button', { name: 'Sign in', exact: true }).click();
  await page.getByRole('combobox', { name: 'Workspace' }).click();
  const liveStream = page.waitForResponse(response => response.url().includes('/live/invalidations') && response.status() === 200);
  await page.getByRole('option', { name: 'Workspace', exact: true }).click();
  await liveStream;
  await page.getByRole('button', { name: 'Administration', exact: true }).click();
  const auditRead = page.waitForResponse(response => new URL(response.url()).pathname === '/api/workspaces/workspace/administration/audit-events'
    && response.request().method() === 'GET');
  await page.getByRole('tab', { name: 'Audit', exact: true }).click();
  const initialAudit = await auditRead;
  assert.equal(initialAudit.status(), 200);
  assert.match((await initialAudit.request().allHeaders()).cookie ?? '', /(?:^|;\s*)session=/);
  assert.deepEqual((await initialAudit.json()).origin, { actorId: 'actor', workspaceId: 'workspace' });
  const list = page.getByRole('list', { name: 'Audit events' });
  const rows = list.locator('.MuiListItemButton-root');
  await rows.first().waitFor();
  assert.equal(await rows.count(), 50);
  assert.match(await rows.first().innerText(), /^event-060/);
  assert.equal(await rows.first().locator('p').evaluate(node => getComputedStyle(node).whiteSpace), 'nowrap');
  await rows.first().click();
  const detail = page.getByRole('region', { name: 'Audit event detail' });
  await detail.getByText('Reason: recorded reason').waitFor();
  assert.match(await detail.innerText(), /quoted/);
  const exportButton = page.getByRole('button', { name: 'Export audit CSV' });
  let downloadWait = page.waitForEvent('download');
  let exportResponse = page.waitForResponse(response => new URL(response.url()).pathname === '/api/workspaces/workspace/administration/audit-events/export');
  await exportButton.click();
  let exportedResponse = await exportResponse;
  assert.equal(exportedResponse.status(), 200);
  assert.match((await exportedResponse.request().allHeaders()).cookie ?? '', /(?:^|;\s*)session=/);
  let download = await downloadWait;
  assert.equal(download.suggestedFilename(), 'audit-events.csv');
  let csv = readFileSync(await download.path(), 'utf8');
  assert.equal(csv.trim().split('\n').length, 62, 'export includes all 61 events, not just the first page');
  assert.match(csv, /event-000/);
  await page.getByRole('button', { name: 'Load more' }).click();
  await rows.nth(60).waitFor();
  assert.equal(await rows.count(), 61);
  await detail.getByText('Reason: recorded reason').waitFor();
  await page.getByLabel('Action', { exact: true }).fill('team_edit');
  await rows.first().getByText(/^event-054/).waitFor();
  assert.equal(await detail.count(), 0, 'changing filters clears event detail');
  downloadWait = page.waitForEvent('download');
  exportResponse = page.waitForResponse(response => new URL(response.url()).pathname === '/api/workspaces/workspace/administration/audit-events/export');
  await exportButton.click();
  exportedResponse = await exportResponse;
  assert.equal(new URL(exportedResponse.url()).searchParams.get('action'), 'team_edit');
  download = await downloadWait;
  csv = readFileSync(await download.path(), 'utf8');
  assert.equal(csv.trim().split('\n').length, 56, 'filtered export includes every matching page');
  assert.doesNotMatch(csv, /event-060/);

  /** @type {() => void} */
  let release = () => { throw new Error('Export hold was not initialized'); };
  let received, delivered;
  const held = new Promise(resolve => { release = () => resolve(undefined); });
  const arrived = new Promise(resolve => { received = resolve; });
  const finished = new Promise((resolve, reject) => { delivered = { resolve, reject }; });
  const holdExport = async route => {
    try {
      const actual = await route.fetch();
      received();
      await held;
      await route.fulfill({ response: actual });
      delivered.resolve();
    } catch (error) { delivered.reject(error); }
  };
  await page.route('**/administration/audit-events/export*', holdExport);
  await exportButton.click();
  await bounded(arrived, 'Export request');
  await page.getByLabel('Action', { exact: true }).fill('account_deactivate');
  await rows.first().getByText(/^event-060/).waitFor();
  release();
  await bounded(finished, 'Export response');
  await page.unroute('**/administration/audit-events/export*', holdExport);
  await page.waitForTimeout(300);
  assert.equal(downloadCount, 2, 'obsolete exports are not downloaded');

  // Another authorized session commits an audited change; the cue causes a
  // fresh protected read of the current filter rather than supplying event data.
  const admin = await browser.newContext({ ignoreHTTPSErrors: true });
  const login = await admin.request.post(`${origin}/api/session/sign-in`, {
    headers: { Origin: origin }, data: { email: 'admin@example.test', password: 'correct horse battery staple', attemptId: 'admin-attempt' },
  });
  assert.equal(login.status(), 200, await login.text());
  const changed = await admin.request.post(`${origin}/api/workspaces/workspace/administration/accounts/other/deactivation`, {
    headers: { Origin: origin, 'X-CSRF-Token': login.headers()['x-csrf-token'] }, data: { revision: 0 },
  });
  assert.equal(changed.status(), 200, await changed.text());
  await rows.first().getByText(/admin · account_deactivate · account/).waitFor();
  await rows.first().click();
  await detail.getByText('Actor: admin').waitFor();
  assert.match(await detail.innerText(), /"active": false/);
  assert.doesNotMatch(await detail.innerText(), /correct horse battery staple/);
  await admin.close();

  await page.getByRole('button', { name: 'Clear filters' }).click();
  await rows.first().getByText(/admin · account_deactivate · account/).waitFor();
  await rows.first().click();
  setUnavailablePolicy(database, true);
  await page.evaluate(async () => {
    const moduleUrl = new URL('/frontend/queries/QueryClient.ts', location.origin).href;
    const { queryClient } = await import(moduleUrl);
    await queryClient.invalidateQueries({ queryKey: ['administration-audit'] });
  });
  const stale = page.getByText('Audit history could not be refreshed. Displayed events are stale.', { exact: true });
  await stale.waitFor();
  await detail.getByText('Actor: admin').waitFor();
  setUnavailablePolicy(database, false);
  await page.getByRole('main').getByRole('button', { name: 'Retry', exact: true }).click();
  await stale.waitFor({ state: 'hidden' });
  await detail.getByText('Actor: admin').waitFor();
  await page.getByLabel('Action', { exact: true }).fill('account_deactivate');
  await rows.first().getByText(/admin · account_deactivate · account/).waitFor();

  updateCapabilities(database, ['workspace_discover', 'audit_read']);
  const deniedExport = page.waitForResponse(response => response.url().includes('/audit-events/export') && response.status() === 403);
  await exportButton.click();
  await deniedExport;
  await page.getByText('Audit export was denied.', { exact: true }).waitFor();
  assert.equal(downloadCount, 2);
  await rows.nth(1).click();
  await detail.getByText('Reason: recorded reason').waitFor();
  updateCapabilities(database, ['workspace_discover', 'audit_export']);
  await page.getByLabel('Resource', { exact: true }).fill('account');
  await page.getByText('Access to audit history was lost.', { exact: true }).waitFor();
  assert.equal(await detail.count(), 0);
  downloadWait = page.waitForEvent('download');
  await exportButton.click();
  download = await downloadWait;
  csv = readFileSync(await download.path(), 'utf8');
  assert.equal(csv.trim().split('\n').length, 8, 'export authority remains independent when read is denied');
  assert.doesNotMatch(csv, /correct horse battery staple/);
  assert.equal(csv.includes(login.headers()['x-csrf-token']), false);
  assert.deepEqual(errors, []);
  console.log('UC-143 browser audit navigation, detail, pagination, export, selection and authorization: passed');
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
