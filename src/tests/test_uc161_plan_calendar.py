"""UC-161: authenticated planning scope, calendar and read-only selection."""
from __future__ import annotations

import base64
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

from argon2 import PasswordHasher
from playwright.sync_api import expect, sync_playwright
from backend.config.runtime_contracts import SQLITE_MIGRATION_CHECKSUMS

ROOT = Path(__file__).resolve().parents[1]
PASSWORD = 'correct horse battery staple'
CAPABILITIES = ['workspace_discover', 'live_subscribe', 'project_read', 'team_read', 'sprint_read',
                'sprint_plan', 'planning_work_read', 'product_read', 'delivery_work_read', 'sprint_history_read',
                'proposal_work_read', 'proposed_work_read', 'proposal_inspection_read',
                'proposal_eligibility_read', 'proposal_plan_source']


def seed(path: Path) -> None:
    today = date.today()
    with sqlite3.connect(path) as db:
        for name in ('sqlite_schema.sql', 'sqlite_project_workflow_rules_schema.sql'):
            db.executescript((ROOT / 'backend/persistence' / name).read_text())
        db.executemany('INSERT INTO schema_migrations VALUES (?, ?)', SQLITE_MIGRATION_CHECKSUMS.items())
        db.execute("INSERT INTO workspaces VALUES ('w', 'Workspace', 40, 0)")
        db.execute("INSERT INTO accounts VALUES ('manager', 'Manager', 'manager@example.test', ?, 1, 0)", (PasswordHasher().hash(PASSWORD),))
        db.execute("INSERT INTO workspace_memberships VALUES ('w', 'manager', 1, 40)")
        db.execute("INSERT INTO roles VALUES ('role', 'w', 'Manager', 'delivery_manager', 'workspace', 'w', ?, 0)", (json.dumps(CAPABILITIES),))
        db.execute("INSERT INTO role_bindings VALUES ('w', 'role', 'account', 'manager', 'workspace', 'w')")
        for index, name in [('a', 'Alpha'), ('b', 'Beta'), ('z', 'Secret')]:
            db.execute('INSERT INTO products VALUES (?, \'w\', ?, \'\', \'\', 0, 0)', ('product-'+index, name+' Product'))
            db.execute('INSERT INTO teams VALUES (?, \'w\', ?, 0)', ('team-'+index, name+' Team'))
            if index != 'z':
                db.execute('INSERT INTO team_memberships VALUES (\'w\', ?, \'manager\')', ('team-'+index,))
            db.execute('INSERT INTO projects VALUES (?, \'w\', ?, ?, ?, 0)', (index, 'product-'+index, index.upper(), name+' Project'))
            db.execute('INSERT INTO project_team_associations VALUES (?, \'w\', ?)', (index, 'team-'+index))
            db.execute('INSERT INTO initiatives VALUES (?, ?, ?, \'\', \'\', NULL, 0)', ('i-'+index, 'product-'+index, name+' Initiative'))
            db.execute('INSERT INTO epics VALUES (?, ?, ?, ?, ?, ?, \'\', \'\', \'now\', NULL, 0)',
                       ('e-'+index, 'product-'+index, 'i-'+index, index, 'E-'+index, name+' Epic'))
            db.execute('INSERT INTO stories VALUES (?, ?, ?, ?, NULL, ?, ?, \'\', \'\', \'\', \'now\', NULL, 0, NULL, 0)',
                       ('s-'+index, 'product-'+index, 'e-'+index, index, 'S-'+index, name+' checkout'))
            start = today + timedelta(days=1 if index != 'a' else -1)
            end = start + timedelta(days=3)
            db.execute('INSERT INTO sprints VALUES (?, \'w\', ?, ?, \'Goal\', ?, ?, 30, ?, 0)',
                       ('sprint-'+index, index, name+' Sprint', start.isoformat(), end.isoformat(), 'planned' if index != 'a' else 'active'))
            db.execute('INSERT INTO sprint_teams VALUES (?, ?)', ('sprint-'+index, 'team-'+index))
        start = today - timedelta(days=1)
        db.execute("INSERT INTO sprints VALUES ('sprint-a-overlap', 'w', 'a', 'Overlapping Sprint', 'Goal', ?, ?, 30, 'draft', 0)",
                   (start.isoformat(), (start + timedelta(days=3)).isoformat()))
        db.execute("INSERT INTO sprint_teams VALUES ('sprint-a-overlap', 'team-a')")
        db.execute("INSERT INTO story_proposals VALUES ('s-a', 'proposal-a', 'sprint-a', 'manager', '2026-01-01T00:00:00+00:00', 0)")


def free_port() -> int:
    with socket.socket() as sock:
        sock.bind(('127.0.0.1', 0))
        return sock.getsockname()[1]


def ready(port: int, processes: list[subprocess.Popen]) -> None:
    deadline = time.monotonic() + 30
    while time.monotonic() < deadline:
        if any(p.poll() is not None for p in processes):
            raise RuntimeError('Server exited before readiness')
        try:
            with socket.create_connection(('127.0.0.1', port), timeout=.2):
                return
        except OSError:
            time.sleep(.1)
    raise RuntimeError('Server readiness timed out')


class PlanCalendarIntegrationTest(unittest.TestCase):
    def test_authorized_plan_scope_calendar_selection(self) -> None:
        with tempfile.TemporaryDirectory(prefix='jext-uc161-') as directory:
            temp = Path(directory)
            database = temp / 'workspace.sqlite'
            seed(database)
            api_port, ui_port = free_port(), free_port()
            while api_port == ui_port:
                ui_port = free_port()
            origin = f'https://127.0.0.1:{ui_port}'
            key, cert = temp / 'key.pem', temp / 'cert.pem'
            subprocess.run(['openssl', 'req', '-x509', '-newkey', 'rsa:2048', '-nodes', '-days', '1',
                            '-subj', '/CN=localhost', '-keyout', str(key), '-out', str(cert)],
                           check=True, timeout=20, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
            config = temp / 'vite.config.mjs'
            config.write_text(f'''import fs from 'node:fs';
export default {{ root: {json.dumps(str(ROOT))}, server: {{ host: '127.0.0.1', port: {ui_port}, strictPort: true,
  https: {{ key: fs.readFileSync({json.dumps(str(key))}), cert: fs.readFileSync({json.dumps(str(cert))}) }},
  proxy: {{ '/api': {{ target: 'http://127.0.0.1:{api_port}', xfwd: true,
    configure: proxy => proxy.on('proxyReq', req => req.setHeader('x-forwarded-proto', 'https')) }} }} }} }};''')
            env = dict(os.environ, JEXT_DATABASE_PATH=str(database), JEXT_TRUSTED_ORIGINS=origin,
                       JEXT_SESSION_COOKIE_NAME='jext_session', JEXT_SESSION_LIFETIME_SECONDS='3600',
                       JEXT_RECOVERY_LIFETIME_SECONDS='3600', JEXT_SESSION_CSRF_SECRET=base64.urlsafe_b64encode(b'x'*32).decode().rstrip('='),
                       JEXT_ALLOCATION_CHOICES_PATH='/api/workspaces/{workspace_id}/allocation-choices',
                       PYTHONDONTWRITEBYTECODE='1', PYTHONWARNINGS='ignore')
            processes: list[subprocess.Popen] = []
            with (temp / 'server.log').open('w+') as log:
                try:
                    processes.append(subprocess.Popen([sys.executable, '-m', 'uvicorn', 'backend.app:create_app', '--factory',
                        '--host', '127.0.0.1', '--port', str(api_port), '--proxy-headers', '--forwarded-allow-ips', '127.0.0.1'],
                        cwd=ROOT, env=env, stdout=log, stderr=subprocess.STDOUT))
                    processes.append(subprocess.Popen([str(ROOT / 'node_modules/.bin/vite'), '--config', str(config)],
                        cwd=ROOT, env=env, stdout=log, stderr=subprocess.STDOUT))
                    ready(api_port, processes)
                    ready(ui_port, processes)
                    with sync_playwright() as driver:
                        browser = driver.chromium.launch(headless=True, args=['--no-sandbox'])
                        page = None
                        errors: list[str] = []
                        responses: list[str] = []
                        planning_requests: list[str] = []
                        try:
                            page = browser.new_page(ignore_https_errors=True, viewport={'width': 1440, 'height': 1000})
                            page.emulate_media(reduced_motion='reduce')
                            page.set_default_timeout(12000)
                            page.on('pageerror', lambda error: errors.append(str(error)))
                            page.on('response', lambda response: responses.append(f'{response.status} {response.url}') if '/api/' in response.url else None)
                            page.on('request', lambda request: planning_requests.append(request.url) if '/planning/available-work' in request.url else None)
                            page.goto(origin, wait_until='domcontentloaded')
                            page.get_by_label('Email').first.fill('manager@example.test')
                            page.locator('input[autocomplete="current-password"]').fill(PASSWORD)
                            page.get_by_role('button', name='Sign in', exact=True).click()
                            page.get_by_label('Workspace', exact=True).click()
                            page.get_by_role('option', name='Workspace', exact=True).click()
                            page.get_by_role('button', name='Plan', exact=True).click()
                            plan = page.get_by_role('region', name='Plan', exact=True)
                            rail = page.get_by_role('complementary', name='Available Stories')
                            project = plan.get_by_role('combobox', name='Project', exact=True)
                            expect(project).to_contain_text('All Projects')
                            expect(page.get_by_role('button', name='Alpha Sprint', exact=True)).to_be_visible()
                            expect(page.get_by_role('button', name='Beta Sprint', exact=True)).to_be_visible()
                            expect(page.get_by_role('button', name='Secret Sprint', exact=True)).to_have_count(0)
                            # Overlapping Sprints in one Project must both remain
                            # individually selectable with a pointer.
                            page.get_by_role('button', name='Alpha Sprint', exact=True).click(timeout=4000)
                            expect(page.get_by_role('region', name='Selected Sprint details')).to_contain_text('Alpha Sprint')
                            page.get_by_role('button', name='Overlapping Sprint', exact=True).click(timeout=4000)
                            expect(page.get_by_role('region', name='Selected Sprint details')).to_contain_text('Overlapping Sprint')
                            expect(rail.get_by_role('button', name='Alpha Epic')).to_be_visible()
                            expect(rail.get_by_role('button', name='Beta Epic')).to_be_visible()
                            expect(rail.get_by_role('button', name='Secret Epic')).to_have_count(0)
                            # Both protected endpoints recheck project participation and independent planning disclosure.
                            today = date.today()
                            params = f'?startDate={today.isoformat()}&endDate={(today + timedelta(days=5)).isoformat()}'
                            calendar = page.request.get(origin + '/api/workspaces/w/planning/calendar' + params)
                            self.assertEqual(calendar.status, 200, calendar.text())
                            self.assertEqual({p['id'] for p in calendar.json()['projects']}, {'a', 'b'})
                            hidden = page.request.get(origin + '/api/workspaces/w/planning/calendar' + params + '&projectId=z')
                            self.assertEqual(hidden.status, 403)
                            work_url = origin + '/api/workspaces/w/planning/available-work'
                            hidden = page.request.get(work_url + '?projectId=z')
                            self.assertEqual(hidden.status, 403)
                            all_work = page.request.get(work_url)
                            self.assertEqual(all_work.status, 200, all_work.text())
                            self.assertEqual({entry['item']['productId'] for entry in all_work.json()['entries']}, {'product-a', 'product-b'})
                            with sqlite3.connect(database) as db:
                                db.execute("INSERT INTO security_policies VALUES ('story-field', 'w', 'item', 's-a', ?, 0)",
                                           (json.dumps({'deniedFields': [{'action': 'planning_work_read', 'field': 'title'}]}),))
                            restricted = page.request.get(work_url + '?projectId=a&epicId=e-a')
                            self.assertEqual(restricted.status, 200, restricted.text())
                            self.assertNotIn('title', restricted.json()['entries'][0]['item'])
                            with sqlite3.connect(database) as db:
                                db.execute("DELETE FROM security_policies WHERE id='story-field'")
                                db.execute("INSERT INTO security_policies VALUES ('deny-disclosure', 'w', 'project', 'a', ?, 0)",
                                           (json.dumps({'deniedCapabilities': ['planning_work_read']}),))
                            restricted = page.request.get(work_url + '?projectId=a')
                            self.assertEqual(restricted.status, 200, restricted.text())
                            self.assertEqual(restricted.json()['entries'], [])
                            self.assertEqual(page.request.get(origin + '/api/workspaces/w/planning/calendar' + params + '&projectId=a').status, 200)
                            with sqlite3.connect(database) as db:
                                db.execute("DELETE FROM security_policies WHERE id='deny-disclosure'")
                            # A planning card does not grant a full read of an unproposed Story.
                            self.assertNotEqual(page.request.get(origin + '/api/workspaces/w/projects/b/sprints/sprint-b/objects/story/s-b').status, 200)
                            with sqlite3.connect(database) as db:
                                before = {table: db.execute(f'SELECT * FROM {table} ORDER BY rowid').fetchall()
                                          for table in ('sprints', 'sprint_stories', 'sprint_tasks', 'story_proposals')}
                            # A future Sprint is valid local planning context and does not change global delivery context.
                            context_before = page.evaluate("async () => (await import('/frontend/state/useWorkspaceUiStore.ts')).UseWorkspaceUiStore.getState().acceptedContext")
                            page.get_by_role('button', name='Beta Sprint', exact=True).click()
                            details = page.get_by_role('region', name='Selected Sprint details')
                            expect(details.get_by_text('Project: Beta Project', exact=False)).to_be_visible()
                            expect(project).to_contain_text('All Projects')
                            context_after = page.evaluate("async () => (await import('/frontend/state/useWorkspaceUiStore.ts')).UseWorkspaceUiStore.getState().acceptedContext")
                            self.assertEqual(context_after, context_before)
                            # Select a local Project and Initiative, expand a real Epic and filter by Story title.
                            project.click()
                            page.get_by_role('option', name='Alpha Project', exact=True).click()
                            expect(page.get_by_role('button', name='Beta Sprint', exact=True)).to_have_count(0)
                            expect(details).to_have_count(0)
                            expect(rail.get_by_role('button', name='Alpha Epic')).to_be_visible()
                            expect(rail.get_by_role('button', name='Beta Epic')).to_have_count(0)
                            initiative = rail.get_by_role('combobox', name='Initiative')
                            initiative.click()
                            page.get_by_role('option', name='Alpha Initiative').click()
                            rail.get_by_role('button', name='Alpha Epic').click()
                            expect(rail.get_by_role('button', name='S-a · Alpha checkout')).to_be_visible()
                            requests_before_search = len(planning_requests)
                            rail.get_by_label('Search Story titles').fill('checkout')
                            expect(rail.get_by_role('button', name='Alpha Epic')).to_be_visible()
                            expect(rail.get_by_role('button', name='S-a · Alpha checkout')).to_be_visible()
                            rail.get_by_label('Search Story titles').fill('does not match')
                            expect(rail.get_by_role('button', name='Alpha Epic')).to_have_count(0)
                            rail.get_by_label('Search Story titles').fill('checkout')
                            expect(rail.get_by_role('button', name='S-a · Alpha checkout')).to_be_visible()
                            self.assertEqual(len(planning_requests), requests_before_search)
                            # A readable Project is not permission to plan there. Denial retains the previous scope.
                            with sqlite3.connect(database) as db:
                                db.execute("INSERT INTO security_policies VALUES ('deny-plan', 'w', 'project', 'b', ?, 0)",
                                           (json.dumps({'deniedCapabilities': ['sprint_plan']}),))
                            self.assertEqual(page.request.get(origin + '/api/workspaces/w/planning/calendar' + params + '&projectId=b').status, 403)
                            project.click()
                            page.get_by_role('option', name='Beta Project', exact=True).click()
                            expect(plan.get_by_text('The selected Project is unavailable for planning.', exact=True)).to_be_visible()
                            expect(project).to_contain_text('Alpha Project')
                            expect(initiative).to_contain_text('Alpha Initiative')
                            with sqlite3.connect(database) as db:
                                db.execute("DELETE FROM security_policies WHERE id='deny-plan'")
                            # Local project change clears the invalid Initiative/Epic but retains the search.
                            project.click()
                            page.get_by_role('option', name='Beta Project', exact=True).click()
                            expect(initiative).to_contain_text('All initiatives')
                            expect(rail.get_by_label('Search Story titles')).to_have_value('checkout')
                            expect(rail.get_by_role('button', name='Alpha Epic')).to_have_count(0)
                            expect(page.get_by_role('button', name='Beta Sprint', exact=True)).to_be_visible()
                            page.get_by_role('button', name='Beta Sprint', exact=True).click()
                            expect(details).to_be_visible()
                            plan.get_by_role('button', name='Next', exact=True).click()
                            expect(page.get_by_role('button', name='Beta Sprint', exact=True)).to_have_count(0)
                            expect(details).to_have_count(0)
                            plan.get_by_role('button', name='Today', exact=True).click()
                            expect(page.get_by_role('button', name='Beta Sprint', exact=True)).to_be_visible()
                            expect(details).to_be_visible()
                            scale = plan.get_by_role('combobox', name='Scale')
                            scale.click()
                            page.get_by_role('option', name='Year', exact=True).click()
                            expect(plan.get_by_text(f'{today.year}-01-01 – {today.year}-12-31', exact=True)).to_be_visible()
                            expect(page.get_by_role('button', name='Beta Sprint', exact=True)).to_be_visible()
                            scale.click()
                            page.get_by_role('option', name='Quarter', exact=True).click()
                            expect(page.get_by_role('button', name='Beta Sprint', exact=True)).to_be_visible()
                            context_after_project = page.evaluate("async () => (await import('/frontend/state/useWorkspaceUiStore.ts')).UseWorkspaceUiStore.getState().acceptedContext")
                            self.assertEqual(context_after_project, context_before)
                            project.click()
                            page.get_by_role('option', name='All Projects', exact=True).click()
                            expect(project).to_contain_text('All Projects')
                            page.get_by_role('button', name='Alpha Sprint', exact=True).click()
                            page.wait_for_function("""async () => {
                              const c = (await import('/frontend/state/useWorkspaceUiStore.ts')).UseWorkspaceUiStore.getState().acceptedContext;
                              return c?.projectId === 'a' && c.sprint?.id === 'sprint-a';
                            }""")
                            expect(project).to_contain_text('All Projects')
                            rail.get_by_label('Search Story titles').clear()
                            rail.get_by_role('button', name='Alpha Epic').click()
                            story = rail.get_by_role('button', name='S-a · Alpha checkout')
                            expect(story).to_be_enabled()
                            story.click()
                            popup = page.get_by_role('dialog', name='Alpha checkout')
                            expect(popup).to_be_visible()
                            popup.get_by_role('button', name='Close', exact=True).click()
                            expect(popup).to_have_count(0)
                            project.click()
                            page.get_by_role('option', name='Beta Project', exact=True).click()
                            expect(project).to_contain_text('Beta Project')
                            expect(rail.get_by_role('button', name='Alpha Epic')).to_have_count(0)
                            expect(details).to_have_count(0)
                            final_context = page.evaluate("async () => (await import('/frontend/state/useWorkspaceUiStore.ts')).UseWorkspaceUiStore.getState().acceptedContext")
                            self.assertEqual((final_context['projectId'], final_context['sprint']['id']), ('a', 'sprint-a'))
                            with sqlite3.connect(database) as db:
                                after = {table: db.execute(f'SELECT * FROM {table} ORDER BY rowid').fetchall() for table in before}
                            self.assertEqual(after, before)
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
