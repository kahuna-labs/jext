"""UC-162: drive the real Plan lifecycle controls through the real API."""
from __future__ import annotations

from datetime import date, timedelta
import json
import os
from pathlib import Path
import socket
import sqlite3
import subprocess
import sys
import tempfile
import time
import unittest
from urllib.request import urlopen
import ssl

from playwright.sync_api import expect, sync_playwright
from test_uc162_sprint_lifecycle import CAPABILITIES, PASSWORD, ROOT, environment, seed_database


def free_port() -> int:
    with socket.socket() as sock:
        sock.bind(('127.0.0.1', 0))
        return sock.getsockname()[1]


def wait_ready(url: str, processes: list[subprocess.Popen]) -> None:
    deadline = time.monotonic() + 30
    while time.monotonic() < deadline:
        if any(process.poll() is not None for process in processes):
            raise RuntimeError('Test server exited before readiness')
        try:
            with urlopen(url, timeout=0.5, context=ssl._create_unverified_context()) as response:
                if response.status < 500:
                    return
        except OSError:
            time.sleep(0.2)
    raise RuntimeError('Test server did not become ready')


class SprintLifecycleBrowserTest(unittest.TestCase):
    def test_plan_lifecycle(self):
        with tempfile.TemporaryDirectory(prefix='jext-uc162-browser-') as directory:
            temp = Path(directory)
            database = temp / 'workspace.sqlite'
            seed_database(database)
            today = date.today()
            quarter = date(today.year, ((today.month - 1) // 3) * 3 + 1, 1)
            with sqlite3.connect(database) as db:
                db.execute('UPDATE sprints SET start_date=?, end_date=? WHERE id=\'sprint\'',
                           ((quarter + timedelta(days=10)).isoformat(), (quarter + timedelta(days=13)).isoformat()))
                db.execute('UPDATE roles SET capability_ids=? WHERE id=\'role\'',
                           (json.dumps(CAPABILITIES + ['live_subscribe', 'product_read', 'planning_work_read']),))
                db.execute("INSERT INTO sprints VALUES ('cancel', 'w', 'p', 'Cancellation Sprint', '', ?, ?, 30, 'draft', 0)",
                           ((quarter + timedelta(days=20)).isoformat(), (quarter + timedelta(days=23)).isoformat()))
                db.execute("INSERT INTO sprint_teams VALUES ('cancel', 'team')")
            api_port, ui_port = free_port(), free_port()
            while api_port == ui_port:
                ui_port = free_port()
            origin = f'https://127.0.0.1:{ui_port}'
            key, certificate = temp / 'key.pem', temp / 'cert.pem'
            subprocess.run(['openssl', 'req', '-x509', '-newkey', 'rsa:2048', '-nodes', '-days', '1',
                            '-subj', '/CN=localhost', '-keyout', str(key), '-out', str(certificate)],
                           check=True, timeout=20, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
            config = temp / 'vite.config.mjs'
            config.write_text(f'''import fs from 'node:fs';
export default {{ root: {json.dumps(str(ROOT))}, server: {{ host: '127.0.0.1', port: {ui_port}, strictPort: true,
  https: {{ key: fs.readFileSync({json.dumps(str(key))}), cert: fs.readFileSync({json.dumps(str(certificate))}) }},
  proxy: {{ '/api': {{ target: 'http://127.0.0.1:{api_port}', xfwd: true,
    configure: proxy => proxy.on('proxyReq', req => req.setHeader('x-forwarded-proto', 'https')) }} }} }} }};''')
            env = {**os.environ, **environment(database, origin), 'PYTHONDONTWRITEBYTECODE': '1', 'PYTHONWARNINGS': 'ignore'}
            processes: list[subprocess.Popen] = []
            with (temp / 'api.log').open('w+') as api_log, (temp / 'vite.log').open('w+') as web_log:
                try:
                    processes.append(subprocess.Popen([sys.executable, '-m', 'uvicorn', 'backend.app:create_app', '--factory',
                        '--host', '127.0.0.1', '--port', str(api_port), '--proxy-headers', '--forwarded-allow-ips', '127.0.0.1'],
                        cwd=ROOT, env=env, stdout=api_log, stderr=subprocess.STDOUT))
                    processes.append(subprocess.Popen([str(ROOT / 'node_modules/.bin/vite'), '--config', str(config)],
                        cwd=ROOT, env=env, stdout=web_log, stderr=subprocess.STDOUT))
                    wait_ready(f'http://127.0.0.1:{api_port}/docs', processes)
                    wait_ready(origin, processes)
                    with sync_playwright() as driver:
                        browser = driver.chromium.launch(headless=True, args=['--no-sandbox'])
                        page = None
                        errors: list[str] = []
                        responses: list[str] = []
                        try:
                            page = browser.new_page(ignore_https_errors=True, viewport={'width': 1400, 'height': 900})
                            page.set_default_timeout(15000)
                            page.on('response', lambda response: responses.append(f'{response.status} {response.url}') if '/api/' in response.url else None)
                            page.on('pageerror', lambda error: errors.append(str(error)))
                            page.goto(origin, wait_until='domcontentloaded')
                            page.get_by_label('Email').first.fill('manager@example.test')
                            page.locator('input[autocomplete="current-password"]').fill(PASSWORD)
                            page.get_by_role('button', name='Sign in', exact=True).click()
                            page.get_by_label('Workspace', exact=True).click()
                            page.get_by_role('option', name='Workspace', exact=True).click()
                            page.get_by_role('button', name='Plan', exact=True).click()
                            page.get_by_role('button', name='Sprint', exact=True).click()
                            details = page.get_by_role('region', name='Selected Sprint details')
                            details.get_by_text('Start readiness: Ready').wait_for()
                            details.get_by_role('button', name='Mark Planned', exact=True).click()
                            dialog = page.get_by_role('dialog')
                            dialog.get_by_text('Mark Planned: Sprint?').wait_for()
                            with sqlite3.connect(database) as db:
                                self.assertEqual(db.execute("SELECT state FROM sprints WHERE id='sprint'").fetchone(), ('draft',))
                            with page.expect_response(lambda response: response.request.method == 'POST' and
                                                      response.url.endswith('/api/workspaces/w/projects/p/sprints/sprint/transitions')) as transition:
                                dialog.get_by_role('button', name='Confirm', exact=True).click()
                            self.assertEqual(transition.value.status, 200)
                            self.assertIn('jext_session=', transition.value.request.all_headers().get('cookie', ''))
                            self.assertTrue(transition.value.request.headers.get('x-csrf-token'))
                            self.assertEqual(transition.value.request.post_data_json['scope'],
                                             {'actorId': 'manager', 'workspaceId': 'w', 'projectId': 'p', 'sprintId': 'sprint'})
                            details.get_by_text('Sprint transition confirmed: planned.').wait_for()
                            start = details.get_by_role('button', name='Start Sprint', exact=True)
                            expect(start).to_be_enabled()
                            start.click()
                            def revoke_before_send(route):
                                with sqlite3.connect(database) as db:
                                    db.execute('UPDATE roles SET capability_ids=? WHERE id=\'role\'',
                                        (json.dumps([x for x in CAPABILITIES if x != 'sprint_start'] + ['live_subscribe', 'product_read', 'planning_work_read']),))
                                route.continue_()
                            page.route('**/sprint/transitions', revoke_before_send, times=1)
                            dialog.get_by_role('button', name='Confirm', exact=True).click()
                            dialog.get_by_text('You no longer have permission to change this Sprint.').wait_for()
                            with sqlite3.connect(database) as db:
                                self.assertEqual(db.execute("SELECT state FROM sprints WHERE id='sprint'").fetchone(), ('planned',))
                                db.execute('UPDATE roles SET capability_ids=? WHERE id=\'role\'',
                                    (json.dumps(CAPABILITIES + ['live_subscribe', 'product_read', 'planning_work_read']),))
                            dialog.get_by_role('button', name='Confirm', exact=True).click()
                            details.get_by_text('Sprint transition confirmed: active.').wait_for()
                            complete = details.get_by_role('button', name='Complete Sprint', exact=True)
                            expect(complete).to_be_enabled()
                            complete.click()
                            def lose_response(route):
                                self.assertEqual(route.fetch().status, 200)
                                route.abort()
                            page.route('**/sprint/transitions', lose_response, times=1)
                            dialog.get_by_role('button', name='Confirm', exact=True).click()
                            dialog.get_by_text('The Sprint outcome is uncertain; recover it before another change.').wait_for()
                            dialog.get_by_role('button', name='Retry outcome', exact=True).click()
                            details.get_by_text('Sprint transition confirmed: completed.').wait_for()
                            with sqlite3.connect(database) as db:
                                self.assertEqual(db.execute("SELECT state, revision FROM sprints WHERE id='sprint'").fetchone(), ('completed', 3))
                                self.assertEqual(db.execute('SELECT task_id, story_points FROM sprint_baseline_tasks').fetchall(), [('task', 5)])
                                self.assertEqual(db.execute("SELECT count(*) FROM sprint_lifecycle_events WHERE sprint_id='sprint'").fetchone(), (3,))
                            page.get_by_role('button', name='Cancellation Sprint', exact=True).click()
                            cancel = details.get_by_role('button', name='Cancel Sprint', exact=True)
                            expect(cancel).to_be_enabled()
                            cancel.click()
                            def advance_revision(route):
                                with sqlite3.connect(database) as db:
                                    db.execute("UPDATE sprints SET revision=revision+1 WHERE id='cancel'")
                                route.continue_()
                            page.route('**/cancel/transitions', advance_revision, times=1)
                            dialog.get_by_role('button', name='Confirm', exact=True).click()
                            dialog.get_by_text('The Sprint changed or is not ready. Refresh its details before trying again.').wait_for()
                            dialog.get_by_role('button', name='Refresh Sprint details', exact=True).click()
                            expect(cancel).to_be_enabled()
                            cancel.click()
                            dialog.get_by_role('button', name='Confirm', exact=True).click()
                            details.get_by_text('Sprint transition confirmed: cancelled.').wait_for()
                            with sqlite3.connect(database) as db:
                                self.assertEqual(db.execute("SELECT state FROM sprints WHERE id='cancel'").fetchone(), ('cancelled',))
                            self.assertEqual(errors, [])
                        except Exception:
                            if page is not None:
                                print('Page:', page.locator('body').inner_text()[:5000])
                            print('Browser errors:', errors)
                            print('Recent API responses:', responses[-30:])
                            raise
                        finally:
                            browser.close()
                finally:
                    for process in processes:
                        if process.poll() is None:
                            process.terminate()
                    for process in processes:
                        try:
                            process.wait(timeout=5)
                        except subprocess.TimeoutExpired:
                            process.kill()
                            process.wait(timeout=5)


if __name__ == '__main__':
    unittest.main()
