"""UC-82: Plan's capacity comparison and commands in the real browser and API."""
from __future__ import annotations

from datetime import date, timedelta
import json
import os
from pathlib import Path
import sqlite3
import subprocess
import sys
import tempfile
import unittest

from playwright.sync_api import expect, sync_playwright
from test_uc162_sprint_lifecycle import PASSWORD, ROOT, environment, seed_database
from test_uc162_sprint_lifecycle_browser import free_port, wait_ready
from test_uc82_sprint_point_capacity import CAPS


class SprintPointCapacityBrowserTest(unittest.TestCase):
    def test_plan_capacity_comparison_save_conflict_and_recovery(self):
        with tempfile.TemporaryDirectory(prefix='jext-uc82-browser-') as directory:
            temp = Path(directory)
            database = temp / 'workspace.sqlite'
            seed_database(database)
            today = date.today()
            quarter = date(today.year, ((today.month - 1) // 3) * 3 + 1, 1)
            with sqlite3.connect(database) as db:
                db.execute("UPDATE roles SET capability_ids=? WHERE id='role'", (json.dumps(CAPS + ['live_subscribe', 'product_read', 'planning_work_read']),))
                db.execute("UPDATE sprints SET start_date=?, end_date=? WHERE id='sprint'",
                           ((quarter + timedelta(days=10)).isoformat(), (quarter + timedelta(days=13)).isoformat()))
                db.execute("UPDATE tasks SET story_points=9 WHERE id='task'")
                db.execute("INSERT INTO tasks VALUES ('unestimated', 'story', 'U', 'Unestimated', '', '', NULL, 'backlog', 0, 0, 'manager', 0, 0, NULL, 0)")
                db.execute("INSERT INTO sprint_tasks VALUES ('sprint', 'unestimated', 'story', '2026-11-01T00:00:00+00:00', NULL, 0)")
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
            processes = []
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
                            page.set_default_timeout(10000)
                            page.on('pageerror', lambda error: errors.append(str(error)))
                            page.on('response', lambda response: responses.append(f'{response.status} {response.url}') if '/api/' in response.url else None)
                            page.goto(origin, wait_until='domcontentloaded')
                            page.get_by_label('Email').first.fill('manager@example.test')
                            page.locator('input[autocomplete="current-password"]').fill(PASSWORD)
                            with page.expect_response(lambda response: response.url.endswith('/api/session/sign-in')) as login:
                                page.get_by_role('button', name='Sign in', exact=True).click()
                            self.assertEqual(login.value.json()['accountId'], 'manager')
                            csrf = login.value.headers['x-csrf-token']
                            page.get_by_label('Workspace', exact=True).click()
                            page.get_by_role('option', name='Workspace', exact=True).click()
                            page.get_by_role('button', name='Plan', exact=True).click()
                            page.get_by_role('button', name='Sprint', exact=True).click()
                            details = page.get_by_role('region', name='Selected Sprint details')
                            expect(details.get_by_text('Admitted Task points: 9 · Unestimated Tasks: 1 · Incomplete')).to_be_visible()
                            expect(details.get_by_text('Advisory capacity: 30.0% (green) · Incomplete estimate coverage')).to_be_visible()

                            def save(value):
                                edit = details.get_by_role('button', name='Edit point capacity')
                                expect(edit).to_be_enabled()
                                edit.click()
                                dialog = page.get_by_role('dialog', name='Edit point capacity')
                                dialog.get_by_label('Point capacity').fill(str(value))
                                with page.expect_response(lambda response: response.request.method == 'PUT'
                                                          and response.url.endswith('/api/workspaces/w/projects/p/sprints/sprint/point-capacity')) as saved:
                                    dialog.get_by_role('button', name='Save', exact=True).click()
                                self.assertEqual(saved.value.status, 200)
                                payload = saved.value.request.post_data_json
                                self.assertEqual(payload['operationKind'], 'sprint.capacity')
                                self.assertEqual(payload['scope'], {'actorId': 'manager', 'workspaceId': 'w',
                                                                    'projectId': 'p', 'sprintId': 'sprint'})
                                self.assertEqual(payload['intent'], {'pointCapacity': value})
                                self.assertEqual(saved.value.request.headers['x-csrf-token'], csrf)
                                self.assertIn('jext_session=', saved.value.request.all_headers()['cookie'])
                                expect(dialog).to_be_hidden()
                                expect(details.get_by_text(f'Confirmed point capacity: {value}', exact=True)).to_be_visible()

                            save(10)
                            expect(details.get_by_text('Advisory capacity: 90.0% (green) · Incomplete estimate coverage')).to_be_visible()
                            save(9.5)
                            expect(details.get_by_text('Advisory capacity: 94.7% (yellow) · Incomplete estimate coverage')).to_be_visible()
                            save(9)
                            expect(details.get_by_text('Advisory capacity: 100.0% (yellow) · Incomplete estimate coverage')).to_be_visible()
                            save(8)
                            expect(details.get_by_text('Advisory capacity: 112.5% (red) · Incomplete estimate coverage')).to_be_visible()
                            save(0)
                            expect(details.get_by_text('Advisory capacity: Unavailable · Incomplete estimate coverage')).to_be_visible()

                            details.get_by_role('button', name='Edit point capacity').click()
                            dialog = page.get_by_role('dialog', name='Edit point capacity')
                            dialog.get_by_label('Point capacity').fill('20')
                            def change_revision(route):
                                with sqlite3.connect(database) as db:
                                    db.execute("UPDATE sprints SET story_point_capacity=15, revision=revision+1 WHERE id='sprint'")
                                route.continue_()
                            page.route('**/sprint/point-capacity', change_revision, times=1)
                            dialog.get_by_role('button', name='Save', exact=True).click()
                            expect(dialog.get_by_text('The Sprint changed; the draft is retained. Refresh before saving.')).to_be_visible()
                            expect(dialog.get_by_label('Point capacity')).to_have_value('20')
                            dialog.get_by_role('button', name='Refresh Sprint details', exact=True).click()
                            expect(dialog.get_by_role('button', name='Use the updated Sprint revision')).to_be_enabled()
                            dialog.get_by_role('button', name='Use the updated Sprint revision').click()
                            dialog.get_by_role('button', name='Save', exact=True).click()
                            expect(dialog).to_be_hidden()
                            expect(details.get_by_text('Confirmed point capacity: 20', exact=True)).to_be_visible()

                            details.get_by_role('button', name='Edit point capacity').click()
                            dialog = page.get_by_role('dialog', name='Edit point capacity')
                            dialog.get_by_label('Point capacity').fill('25')
                            def lose_response(route):
                                self.assertEqual(route.fetch().status, 200)
                                route.abort()
                            page.route('**/sprint/point-capacity', lose_response, times=1)
                            dialog.get_by_role('button', name='Save', exact=True).click()
                            expect(dialog.get_by_text('Point-capacity outcome is uncertain; the draft is retained.')).to_be_visible()
                            expect(dialog.get_by_role('button', name='Save', exact=True)).to_be_disabled()
                            dialog.get_by_role('button', name='Check original outcome').click()
                            expect(dialog).to_be_hidden()
                            expect(details.get_by_text('Confirmed point capacity: 25', exact=True)).to_be_visible()
                            with sqlite3.connect(database) as db:
                                self.assertEqual(db.execute("SELECT story_point_capacity, revision FROM sprints WHERE id='sprint'").fetchone(), (25, 8))
                                self.assertEqual(db.execute("SELECT count(*) FROM sprint_tasks WHERE removed_at_utc IS NULL").fetchone()[0], 2)
                            with sqlite3.connect(database) as db:
                                db.execute("UPDATE tasks SET story_points=NULL WHERE id='task'")
                            save(24)
                            expect(details.get_by_text('Admitted Task points: Unavailable · Unestimated Tasks: 2 · Incomplete')).to_be_visible()
                            expect(details.get_by_text('Advisory capacity: Unavailable · Incomplete estimate coverage')).to_be_visible()
                            with sqlite3.connect(database) as db:
                                db.execute("INSERT INTO security_policies VALUES ('uc82-hidden', 'w', 'project', 'p', ?, 0)",
                                    (json.dumps({'deniedFields': [{'action': 'sprint_read', 'field': 'storyPointCapacity'},
                                        {'action': 'delivery_work_read', 'field': 'taskPoints'}]}),))
                            page.reload(wait_until='domcontentloaded')
                            page.get_by_role('navigation', name='Workspace navigation').wait_for()
                            page.get_by_role('button', name='Plan', exact=True).click()
                            page.get_by_role('button', name='Sprint', exact=True).click()
                            details = page.get_by_role('region', name='Selected Sprint details')
                            expect(details.get_by_text('Confirmed point capacity: Unavailable')).to_be_visible()
                            expect(details.get_by_text('Admitted Task points: Unavailable · Unestimated Tasks: Unavailable · Incomplete')).to_be_visible()
                            expect(details.get_by_text('Advisory capacity: Unavailable', exact=True)).to_be_visible()
                            self.assertEqual(details.get_by_role('button', name='Edit point capacity').count(), 0)
                            self.assertEqual(errors, [])
                        except Exception:
                            if page is not None:
                                print('Page:', page.locator('body').inner_text()[:5000])
                            print('Browser errors:', errors)
                            print('Recent API responses:', responses[-25:])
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
