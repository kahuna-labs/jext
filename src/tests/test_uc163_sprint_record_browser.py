"""UC-163: exercise Plan Sprint creation, editing and handles through the real API."""
from __future__ import annotations

from datetime import date, timedelta
import json
import os
from pathlib import Path
import socket
import sqlite3
import ssl
import subprocess
import sys
import tempfile
import time
import unittest
from urllib.request import urlopen

from playwright.sync_api import expect, sync_playwright
from test_uc163_sprint_record import PASSWORD, ROOT, environment, seed_database


def free_port():
    with socket.socket() as sock:
        sock.bind(('127.0.0.1', 0))
        return sock.getsockname()[1]


def wait_ready(url, processes):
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


class SprintRecordBrowserTest(unittest.TestCase):
    def test_create_edit_handle_and_recovery(self):
        with tempfile.TemporaryDirectory(prefix='jext-uc163-browser-') as directory:
            temp = Path(directory)
            database = temp / 'workspace.sqlite'
            seed_database(database)
            today = date.today()
            quarter = date(today.year, ((today.month - 1) // 3) * 3 + 1, 1)
            start, end = quarter + timedelta(days=10), quarter + timedelta(days=16)
            with sqlite3.connect(database) as db:
                db.execute('UPDATE sprints SET start_date=?, end_date=? WHERE id=\'sprint\'',
                           (start.isoformat(), end.isoformat()))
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
                        errors, responses = [], []
                        try:
                            page = browser.new_page(ignore_https_errors=True, viewport={'width': 1400, 'height': 900}, reduced_motion='reduce')
                            # Observe the real live stream and its reads so consecutive gestures
                            # begin after the preceding committed change has been reconciled.
                            page.add_init_script('''(() => {
                              const state = window.__sprintRefresh = { cues: {}, reads: [] };
                              const NativeSource = window.EventSource;
                              window.EventSource = class extends NativeSource {
                                constructor(...args) {
                                  super(...args);
                                  this.addEventListener('message', event => {
                                    const cue = JSON.parse(event.data);
                                    if (cue.kind === 'sprint.changed' && cue.scope?.sprintId) {
                                      const id = cue.scope.sprintId;
                                      state.cues[id] = (state.cues[id] || 0) + 1;
                                    }
                                  });
                                }
                              };
                              const nativeFetch = window.fetch;
                              window.fetch = async (...args) => {
                                const url = args[0] instanceof Request ? args[0].url : String(args[0]);
                                const cues = { ...state.cues };
                                const result = await nativeFetch(...args);
                                if (result.ok && (url.includes('/planning-details') || url.includes('/planning/calendar'))) {
                                  state.reads.push({ url, cues });
                                }
                                return result;
                              };
                            })();''')
                            def wait_for_refresh(sprint_id, count):
                                page.wait_for_function('''([id, count]) => {
                                  const state = window.__sprintRefresh;
                                  return state.cues[id] >= count &&
                                    state.reads.some(read => (read.cues[id] || 0) >= count && read.url.includes(`/sprints/${id}/planning-details`)) &&
                                    state.reads.some(read => (read.cues[id] || 0) >= count && read.url.includes('/planning/calendar'));
                                }''', arg=[sprint_id, count], timeout=15000)
                            page.set_default_timeout(15000)
                            page.on('pageerror', lambda error: errors.append(str(error)))
                            page.on('response', lambda response: responses.append(f'{response.status} {response.url}') if '/api/' in response.url else None)
                            page.goto(origin, wait_until='domcontentloaded')
                            page.get_by_label('Email').first.fill('manager@example.test')
                            page.locator('input[autocomplete="current-password"]').fill(PASSWORD)
                            page.get_by_role('button', name='Sign in', exact=True).click()
                            page.get_by_label('Workspace', exact=True).click()
                            page.get_by_role('option', name='Workspace', exact=True).click()
                            expect(page.get_by_text('Live updates connected.')).to_be_visible()
                            page.get_by_role('button', name='Plan', exact=True).click()
                            create_button = page.get_by_role('button', name='Create Sprint', exact=True)
                            expect(create_button).to_be_enabled()
                            create_button.click()
                            dialog = page.get_by_role('dialog')
                            expect(dialog.get_by_text('Team: Select a Project')).to_be_visible()
                            expect(dialog.get_by_role('button', name='Create', exact=True)).to_be_disabled()
                            dialog.get_by_role('combobox', name='Project').click()
                            page.get_by_role('option', name='Project', exact=True).click()
                            expect(dialog.get_by_text('Team: Team')).to_be_visible()
                            dialog.get_by_label('Name').fill('Cancelled draft')
                            dialog.get_by_role('button', name='Close').click()
                            with sqlite3.connect(database) as db:
                                self.assertEqual(db.execute('SELECT count(*) FROM sprints').fetchone(), (1,))
                            create_button.click()
                            dialog.get_by_role('combobox', name='Project').click()
                            page.get_by_role('option', name='Project', exact=True).click()
                            expect(dialog.get_by_text('Team: Team')).to_be_visible()
                            dialog.get_by_label('Name').fill('New Sprint')
                            dialog.get_by_label('Goal').fill('First goal')
                            dialog.get_by_label('Start').fill(start.isoformat())
                            dialog.get_by_label('End').fill(end.isoformat())
                            def advance_project(route):
                                with sqlite3.connect(database) as db:
                                    db.execute("UPDATE projects SET revision=revision+1 WHERE id='p'")
                                route.continue_()
                            page.route('**/projects/p/sprints', advance_project, times=1)
                            with page.expect_response(lambda response: response.request.method == 'POST' and
                                                      response.url.endswith('/api/workspaces/w/projects/p/sprints')) as stale_create:
                                dialog.get_by_role('button', name='Create', exact=True).click()
                            self.assertEqual(stale_create.value.status, 409)
                            self.assertIn('jext_session=', stale_create.value.request.all_headers().get('cookie', ''))
                            self.assertTrue(stale_create.value.request.headers.get('x-csrf-token'))
                            self.assertEqual(stale_create.value.request.post_data_json['scope']['projectId'], 'p')
                            expect(dialog.get_by_text('The Project or Team changed. Refresh Plan before trying again.')).to_be_visible()
                            expect(dialog.get_by_label('Name')).to_have_value('New Sprint')
                            dialog.get_by_role('button', name='Refresh Project and Team').click()
                            expect(dialog.get_by_text('Project and Team refreshed. Review your draft before creating the Sprint.')).to_be_visible()
                            def lose_response(route):
                                self.assertEqual(route.fetch().status, 200)
                                route.abort()
                            page.route('**/projects/p/sprints', lose_response, times=1)
                            dialog.get_by_role('button', name='Create', exact=True).click()
                            expect(dialog.get_by_text('The Sprint outcome is uncertain; recover it before another creation.')).to_be_visible()
                            expect(dialog.get_by_label('Name')).to_have_value('New Sprint')
                            dialog.get_by_role('button', name='Retry outcome').click()
                            expect(dialog).to_have_count(0)
                            details = page.get_by_role('region', name='Selected Sprint details')
                            expect(details.get_by_text('New Sprint', exact=False)).to_be_visible()
                            with sqlite3.connect(database) as db:
                                row = db.execute("SELECT id, team_id FROM sprints JOIN sprint_teams ON sprints.id=sprint_teams.sprint_id WHERE name='New Sprint'").fetchone()
                                sprint_id = row[0]
                                self.assertEqual(row[1], 'team')
                            details.get_by_role('button', name='Edit Sprint').click()
                            dialog.get_by_label('Name').fill('Edited Sprint')
                            dialog.get_by_label('Goal').fill('Edited goal')
                            def advance_revision(route):
                                with sqlite3.connect(database) as db:
                                    db.execute('UPDATE sprints SET revision=revision+1 WHERE id=?', (sprint_id,))
                                route.continue_()
                            page.route(f'**/projects/p/sprints/{sprint_id}', advance_revision, times=1)
                            dialog.get_by_role('button', name='Save').click()
                            expect(dialog.get_by_text('The Sprint changed or is not ready. Refresh its details before trying again.')).to_be_visible()
                            expect(dialog.get_by_label('Name')).to_have_value('Edited Sprint')
                            dialog.get_by_role('button', name='Refresh Sprint details').click()
                            expect(dialog.get_by_text('Sprint details refreshed. Review your draft before saving.')).to_be_visible()
                            expect(dialog.get_by_label('Goal')).to_have_value('Edited goal')
                            page.route(f'**/projects/p/sprints/{sprint_id}', lose_response, times=1)
                            dialog.get_by_role('button', name='Save').click()
                            expect(dialog.get_by_text('The Sprint outcome is uncertain; recover it before another change.')).to_be_visible()
                            expect(dialog.get_by_role('button', name='Save')).to_be_disabled()
                            dialog.get_by_role('button', name='Retry outcome').click()
                            expect(dialog).to_have_count(0)
                            wait_for_refresh(sprint_id, 2)
                            expect(page.get_by_role('button', name='Edited Sprint', exact=True)).to_be_visible()
                            handle = page.get_by_role('button', name='End date for Edited Sprint')
                            expect(handle).to_be_enabled()
                            handle.focus()
                            handle.press('ArrowRight')
                            expected_end = (end + timedelta(days=1)).isoformat()
                            expect(page.get_by_role('button', name='Edited Sprint', exact=True)).to_have_attribute('title', f'Edited Sprint: {start.isoformat()} – {expected_end} (draft)')
                            wait_for_refresh(sprint_id, 3)
                            handle = page.get_by_role('button', name='Start date for Edited Sprint')
                            expect(handle).to_be_enabled()
                            handle.press('Shift+ArrowLeft')
                            expected_start = (start - timedelta(days=7)).isoformat()
                            expect(page.get_by_role('button', name='Edited Sprint', exact=True)).to_have_attribute('title', f'Edited Sprint: {expected_start} – {expected_end} (draft)')
                            wait_for_refresh(sprint_id, 4)
                            with sqlite3.connect(database) as db:
                                self.assertEqual(db.execute('SELECT name, goal, start_date, end_date, revision FROM sprints WHERE id=?', (sprint_id,)).fetchone(),
                                                 ('Edited Sprint', 'Edited goal', expected_start, expected_end, 4))
                            bar = page.get_by_role('button', name='Edited Sprint', exact=True)
                            handle = page.get_by_role('button', name='End date for Edited Sprint')
                            expect(handle).to_be_enabled()
                            handle.scroll_into_view_if_needed()
                            rect = handle.bounding_box()
                            self.assertIsNotNone(rect)
                            x, y = rect['x'] + rect['width'] / 2, rect['y'] + rect['height'] / 2
                            page.mouse.move(x, y)
                            page.mouse.down()
                            page.mouse.move(x + 56, y)
                            preview_end = (end + timedelta(days=3)).isoformat()
                            expect(bar).to_have_attribute('title', f'Edited Sprint: {expected_start} – {preview_end} (unsubmitted preview)')
                            handle.dispatch_event('pointercancel', {'pointerId': 1, 'clientX': x + 56, 'clientY': y})
                            page.mouse.up()
                            expect(bar).to_have_attribute('title', f'Edited Sprint: {expected_start} – {expected_end} (draft)')
                            with sqlite3.connect(database) as db:
                                self.assertEqual(db.execute('SELECT revision FROM sprints WHERE id=?', (sprint_id,)).fetchone(), (4,))
                            handle = page.get_by_role('button', name='End date for Edited Sprint')
                            handle.scroll_into_view_if_needed()
                            rect = handle.bounding_box()
                            x, y = rect['x'] + rect['width'] / 2, rect['y'] + rect['height'] / 2
                            page.mouse.move(x, y)
                            page.mouse.down()
                            page.mouse.move(x + 56, y)
                            page.mouse.up()
                            expect(bar).to_have_attribute('title', f'Edited Sprint: {expected_start} – {preview_end} (draft)')
                            wait_for_refresh(sprint_id, 5)
                            with sqlite3.connect(database) as db:
                                self.assertEqual(db.execute('SELECT end_date, revision FROM sprints WHERE id=?', (sprint_id,)).fetchone(), (preview_end, 5))
                            page.route(f'**/projects/p/sprints/{sprint_id}', advance_revision, times=1)
                            handle = page.get_by_role('button', name='End date for Edited Sprint')
                            expect(handle).to_be_enabled()
                            handle.press('ArrowRight')
                            expect(page.get_by_text('The Sprint changed or is not ready. Refresh its details before trying again.')).to_be_visible()
                            expect(bar).to_have_attribute('title', f'Edited Sprint: {expected_start} – {preview_end} (draft)')
                            expect(handle).to_be_disabled()
                            page.get_by_role('button', name='Refresh Sprint details').click()
                            expect(page.get_by_text('Sprint details refreshed. Review them before trying again.')).to_be_visible()
                            expect(handle).to_be_enabled()
                            handle.press('ArrowRight')
                            final_end = (end + timedelta(days=4)).isoformat()
                            expect(bar).to_have_attribute('title', f'Edited Sprint: {expected_start} – {final_end} (draft)')
                            with sqlite3.connect(database) as db:
                                self.assertEqual(db.execute('SELECT end_date, revision FROM sprints WHERE id=?', (sprint_id,)).fetchone(), (final_end, 7))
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
