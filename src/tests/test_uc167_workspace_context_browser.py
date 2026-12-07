"""UC-167: workspace navigation through Chromium, FastAPI and SQLite."""
from __future__ import annotations

import json
import os
from pathlib import Path
import signal
import socket
import sqlite3
import subprocess
import sys
import tempfile
import time
import unittest

from playwright.sync_api import expect, sync_playwright
from test_uc167_workspace_context import CAPABILITIES, PASSWORD, ROOT, environment, seed


def port() -> int:
    with socket.socket() as listener:
        listener.bind(('127.0.0.1', 0))
        return listener.getsockname()[1]


def ready(number: int, processes: list[subprocess.Popen]) -> None:
    deadline = time.monotonic() + 30
    while time.monotonic() < deadline:
        if any(process.poll() is not None for process in processes):
            raise RuntimeError('Server exited before readiness')
        try:
            with socket.create_connection(('127.0.0.1', number), timeout=.2):
                return
        except OSError:
            time.sleep(.1)
    raise RuntimeError('Server did not become ready')


class WorkspaceContextBrowserTest(unittest.TestCase):
    def test_navigation_confirmation_context_and_personal_presentation(self) -> None:
        with tempfile.TemporaryDirectory(prefix='jext-uc167-browser-') as directory:
            temp = Path(directory)
            database = temp / 'db.sqlite'
            seed(database)
            api_port, web_port = port(), port()
            while web_port == api_port:
                web_port = port()
            origin = f'https://127.0.0.1:{web_port}'
            key, cert = temp / 'key.pem', temp / 'cert.pem'
            subprocess.run(['openssl', 'req', '-x509', '-newkey', 'rsa:2048', '-nodes', '-days', '1',
                            '-subj', '/CN=localhost', '-keyout', str(key), '-out', str(cert)],
                           check=True, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=20)
            delay = temp / 'delay-beta'
            config = temp / 'vite.config.mjs'
            config.write_text(f'''import fs from 'node:fs';
export default {{ root: {json.dumps(str(ROOT))}, cacheDir: {json.dumps(str(temp / 'vite-cache'))}, server: {{ host: '127.0.0.1', port: {web_port}, strictPort: true,
  https: {{ key: fs.readFileSync({json.dumps(str(key))}), cert: fs.readFileSync({json.dumps(str(cert))}) }},
  proxy: {{ '/api/workspaces/w/discovery': {{ target: 'http://127.0.0.1:{api_port}', xfwd: true,
    selfHandleResponse: true, configure: proxy => {{
      proxy.on('proxyReq', req => req.setHeader('x-forwarded-proto', 'https'));
      proxy.on('proxyRes', (upstream, req, res) => {{
        const deliver = () => {{ res.writeHead(upstream.statusCode, upstream.headers); upstream.pipe(res); }};
        if (req.url.includes('projectId=b') && fs.existsSync({json.dumps(str(delay))})) setTimeout(deliver, 1500);
        else deliver();
      }});
    }} }}, '/api': {{ target: 'http://127.0.0.1:{api_port}', xfwd: true,
    configure: proxy => proxy.on('proxyReq', req => req.setHeader('x-forwarded-proto', 'https')) }} }} }} }};''')
            env = dict(os.environ, **environment(database, origin), PYTHONDONTWRITEBYTECODE='1', PYTHONWARNINGS='ignore')
            processes: list[subprocess.Popen] = []
            with (temp / 'servers.log').open('w+') as log:
                try:
                    dist = os.environ.get('JEXT_UC167_DIST')
                    if dist:
                        # A prebuilt browser bundle avoids running Vite and esbuild alongside
                        # Chromium on memory-constrained shared hosts.
                        app_module = temp / 'integration_app.py'
                        app_module.write_text(f'''import asyncio
from fastapi.staticfiles import StaticFiles
from backend.app import create_app
app = create_app()
@app.middleware("http")
async def delay_discovery(request, call_next):
    if request.url.path == "/api/workspaces/w/discovery" and request.query_params.get("projectId") == "b" and __import__("os").path.exists({str(delay)!r}):
        await asyncio.sleep(1.5)
    return await call_next(request)
app.mount("/", StaticFiles(directory={dist!r}, html=True), name="frontend")
''')
                        processes.append(subprocess.Popen([sys.executable, '-m', 'uvicorn', 'integration_app:app',
                            '--app-dir', str(temp), '--host', '127.0.0.1', '--port', str(web_port),
                            '--ssl-keyfile', str(key), '--ssl-certfile', str(cert)], cwd=ROOT, env=env,
                            stdout=log, stderr=subprocess.STDOUT, start_new_session=True))
                    else:
                        processes.append(subprocess.Popen([sys.executable, '-m', 'uvicorn', 'backend.app:create_app', '--factory',
                            '--host', '127.0.0.1', '--port', str(api_port), '--proxy-headers', '--forwarded-allow-ips', '127.0.0.1'],
                            cwd=ROOT, env=env, stdout=log, stderr=subprocess.STDOUT, start_new_session=True))
                        processes.append(subprocess.Popen([str(ROOT / 'node_modules/.bin/vite'), '--config', str(config)],
                            cwd=ROOT, env=env, stdout=log, stderr=subprocess.STDOUT, start_new_session=True))
                        ready(api_port, processes)
                    ready(web_port, processes)
                    with sync_playwright() as playwright:
                        browser = playwright.chromium.launch(headless=True, args=['--no-sandbox', '--disable-dev-shm-usage', '--disable-gpu', '--no-zygote', '--single-process'])
                        try:
                            page = browser.new_page(ignore_https_errors=True, viewport={'width': 1400, 'height': 900}, reduced_motion='reduce')
                            page.set_default_timeout(12000)
                            errors: list[str] = []
                            requests: list[tuple[str, str]] = []
                            page.on('pageerror', lambda error: errors.append(str(error)))
                            page.on('request', lambda request: requests.append((request.method, request.url)))
                            page.goto(origin, wait_until='domcontentloaded')
                            page.get_by_label('Email').first.fill('actor@example.test')
                            page.get_by_label('Password').first.fill(PASSWORD)
                            page.get_by_role('button', name='Sign in', exact=True).click()
                            page.get_by_label('Workspace', exact=True).click()
                            expect(page.get_by_role('option', name='Hidden Workspace')).to_have_count(0)
                            page.get_by_role('option', name='Workspace', exact=True).click()
                            expect(page.get_by_role('combobox', name='Workspace', exact=True)).to_have_text('Workspace')
                            page.get_by_role('combobox', name='Project', exact=True).click()
                            expect(page.get_by_role('option', name='Secret Project')).to_have_count(0)
                            page.get_by_role('option', name='Alpha', exact=True).click()
                            expect(page.get_by_role('combobox', name='Project', exact=True)).to_have_text('Alpha')
                            sign_in_index = next(i for i, (method, url) in enumerate(requests)
                                                 if method == 'POST' and url.endswith('/api/session/sign-in'))
                            session_index = next(i for i, (method, url) in enumerate(requests)
                                                 if i > sign_in_index and method == 'GET' and url.endswith('/api/session'))
                            discovery_index = next(i for i, (method, url) in enumerate(requests)
                                                   if i > session_index and method == 'GET' and url.endswith('/api/workspaces/discovery'))
                            self.assertLess(session_index, discovery_index)
                            with sqlite3.connect(database) as db:
                                db.execute("INSERT INTO teams VALUES ('unlinked', 'w', 'Unlinked', 0)")
                                db.execute("UPDATE roles SET capability_ids=? WHERE id='w-role'", (json.dumps(CAPABILITIES + ['capacity_read']),))
                                db.execute("INSERT INTO security_policies VALUES ('deny-capacity', 'w', 'team', 'team', ?, 0)",
                                           (json.dumps({'deniedCapabilities': ['capacity_read']}),))
                                db.execute("INSERT INTO security_policies VALUES ('unavailable-team', 'w', 'team', 'unlinked', '{\"unknown\":true}', 0)")
                            page.get_by_role('combobox', name='Project', exact=True).click()
                            with page.expect_response(lambda response: '/discovery?projectId=b' in response.url) as postures:
                                page.get_by_role('option', name='Beta', exact=True).click()
                            decisions = {item['perspective']: item for item in postures.value.json()['perspectives']}
                            self.assertEqual((decisions['Board']['decision'], decisions['Board']['posture']), ('allowed', 'READ_ONLY'))
                            self.assertEqual(decisions['People']['decision'], 'unavailable')
                            expect(page.get_by_role('button', name='People (unavailable)', exact=True)).to_be_disabled()
                            expect(page.get_by_role('button', name='Board', exact=True)).to_be_enabled()
                            with sqlite3.connect(database) as db:
                                db.execute("DELETE FROM security_policies WHERE id IN ('deny-capacity', 'unavailable-team')")
                                db.execute("UPDATE roles SET capability_ids=? WHERE id='w-role'", (json.dumps(CAPABILITIES),))
                            page.get_by_role('combobox', name='Project', exact=True).click()
                            page.get_by_role('option', name='Alpha', exact=True).click()
                            expect(page.get_by_role('combobox', name='Project', exact=True)).to_have_text('Alpha')
                            with sqlite3.connect(database) as db:
                                sessions_before_reload = db.execute("SELECT id, originating_attempt_id FROM account_sessions WHERE account_id='actor'").fetchall()
                            page.reload(wait_until='domcontentloaded')
                            page.get_by_role('navigation', name='Workspace navigation').wait_for()
                            expect(page.get_by_role('heading', name='Sign in', exact=True)).to_have_count(0)
                            with sqlite3.connect(database) as db:
                                self.assertEqual(db.execute("SELECT id, originating_attempt_id FROM account_sessions WHERE account_id='actor'").fetchall(), sessions_before_reload)
                            page.get_by_label('Workspace', exact=True).click()
                            page.get_by_role('option', name='Workspace', exact=True).click()
                            page.get_by_role('combobox', name='Project', exact=True).click()
                            page.get_by_role('option', name='Alpha', exact=True).click()
                            expect(page.get_by_role('combobox', name='Project', exact=True)).to_have_text('Alpha')
                            page.get_by_role('button', name='Board', exact=True).click()
                            page.get_by_role('combobox', name='Sprint', exact=True).click()
                            page.get_by_role('option').filter(has=page.get_by_text('Alpha Sprint', exact=True)).click()
                            page.get_by_text('Personal arrangement: confirmed', exact=False).wait_for()
                            expect(page.get_by_role('combobox', name='Sprint', exact=True)).to_contain_text('Alpha Sprint')
                            with sqlite3.connect(database) as db:
                                shared = (db.execute('SELECT * FROM projects ORDER BY id').fetchall(),
                                          db.execute('SELECT * FROM sprints ORDER BY id').fetchall(),
                                          db.execute('SELECT * FROM team_memberships ORDER BY team_id').fetchall())
                            collapse = page.get_by_role('button', name='Backlog · 0 displayed · Collapse')
                            collapse.focus()
                            page.keyboard.press('Enter')
                            expect(page.get_by_role('button', name='Backlog · 0 displayed · Expand')).to_have_attribute('aria-expanded', 'false')
                            page.get_by_text('Personal arrangement: confirmed', exact=False).wait_for()
                            page.get_by_role('button', name='For You', exact=True).click()
                            page.get_by_role('button', name='Board', exact=True).click()
                            expect(page.get_by_role('combobox', name='Sprint', exact=True)).to_contain_text('Alpha Sprint')
                            expect(page.get_by_role('button', name='Backlog · 0 displayed · Expand')).to_be_visible()
                            with sqlite3.connect(database) as db:
                                self.assertEqual(db.execute("SELECT collapsed_columns, revision FROM personal_workspace_arrangements WHERE account_id='actor' AND workspace_id='w'").fetchone(), ('["backlog"]', 0))
                                self.assertEqual((db.execute('SELECT * FROM projects ORDER BY id').fetchall(),
                                                  db.execute('SELECT * FROM sprints ORDER BY id').fetchall(),
                                                  db.execute('SELECT * FROM team_memberships ORDER BY team_id').fetchall()), shared)

                            # A real, delayed authorized discovery must not replace a newer perspective.
                            delay.touch()
                            page.get_by_role('combobox', name='Project', exact=True).click()
                            page.get_by_role('option', name='Beta', exact=True).click()
                            page.get_by_text('Requesting discovery…', exact=True).wait_for()
                            page.get_by_role('button', name='Account', exact=True).click()
                            page.get_by_role('region', name='Account', exact=True).wait_for()
                            page.wait_for_timeout(1800)
                            expect(page.get_by_role('combobox', name='Project', exact=True)).to_have_text('Alpha')
                            delay.unlink()

                            # Revoking the capability after choices were displayed must leave the prior selection intact.
                            with sqlite3.connect(database) as db:
                                db.execute("UPDATE roles SET capability_ids=?, revision=revision+1 WHERE id='w-role'",
                                           (json.dumps([cap for cap in CAPABILITIES if cap != 'project_read']),))
                            page.get_by_role('combobox', name='Project', exact=True).click()
                            with page.expect_response(lambda response: '/discovery?projectId=b' in response.url) as denied_request:
                                page.get_by_role('option', name='Beta', exact=True).click()
                            self.assertEqual(denied_request.value.json()['outcome'], 'denied')
                            page.get_by_text('The requested selection was denied.', exact=True).wait_for()
                            expect(page.get_by_role('combobox', name='Project', exact=True)).to_have_text('Alpha')
                            with sqlite3.connect(database) as db:
                                db.execute("UPDATE roles SET capability_ids=?, revision=revision+1 WHERE id='w-role'", (json.dumps(CAPABILITIES),))
                                db.execute("INSERT INTO security_policies VALUES ('unavailable', 'w', 'project', 'b', '{\"unknown\":true}', 0)")
                            page.get_by_role('combobox', name='Project', exact=True).click()
                            with page.expect_response(lambda response: '/discovery?projectId=b' in response.url) as unavailable_request:
                                page.get_by_role('option', name='Beta', exact=True).click()
                            self.assertEqual(unavailable_request.value.json()['outcome'], 'unavailable')
                            page.get_by_text('The requested selection is unavailable or could not be confirmed.', exact=True).wait_for()
                            expect(page.get_by_role('combobox', name='Project', exact=True)).to_have_text('Alpha')
                            with sqlite3.connect(database) as db:
                                db.execute("DELETE FROM security_policies WHERE id='unavailable'")
                                db.execute("UPDATE roles SET capability_ids=?, revision=revision+1 WHERE id='w2-role'",
                                           (json.dumps([cap for cap in CAPABILITIES if cap not in ('timeline_calendar_read', 'report_read')]),))

                            page.get_by_label('Workspace', exact=True).click()
                            page.get_by_role('option', name='Second Workspace', exact=True).click()
                            expect(page.get_by_role('combobox', name='Workspace', exact=True)).to_have_text('Second Workspace')
                            expect(page.get_by_role('combobox', name='Project', exact=True)).not_to_have_text('Alpha')
                            expect(page.get_by_role('button', name='Timeline', exact=True)).to_have_count(0)
                            expect(page.get_by_role('button', name='Pulse', exact=True)).to_have_count(0)
                            expect(page.get_by_role('button', name='Board', exact=True)).to_be_visible()
                            page.get_by_role('combobox', name='Project', exact=True).click()
                            page.get_by_role('option', name='Gamma', exact=True).click()
                            expect(page.get_by_role('combobox', name='Project', exact=True)).to_have_text('Gamma')
                            page.get_by_role('button', name='Board', exact=True).click()
                            expect(page.get_by_role('combobox', name='Sprint', exact=True)).not_to_contain_text('Alpha Sprint')

                            # Navigation remains keyboard accessible in the temporary narrow-screen drawer.
                            page.set_viewport_size({'width': 480, 'height': 800})
                            menu = page.get_by_role('button', name='Open navigation')
                            menu.focus()
                            page.keyboard.press('Enter')
                            nav = page.get_by_role('navigation', name='Workspace navigation')
                            expect(nav).to_be_visible()
                            nav.get_by_role('button', name='Account', exact=True).focus()
                            page.keyboard.press('Enter')
                            expect(page.get_by_role('button', name='Open navigation')).to_be_visible()
                            self.assertEqual(errors, [])
                        finally:
                            browser.close()
                finally:
                    for process in processes:
                        if process.poll() is None:
                            os.killpg(process.pid, signal.SIGTERM)
                    for process in processes:
                        try:
                            process.wait(timeout=10)
                        except subprocess.TimeoutExpired:
                            os.killpg(process.pid, signal.SIGKILL)
                            process.wait(timeout=10)
                    log.flush()
                    if sys.exc_info()[0] is not None:
                        log.seek(0)
                        print(log.read()[-5000:], file=sys.stderr)


if __name__ == '__main__':
    unittest.main()
