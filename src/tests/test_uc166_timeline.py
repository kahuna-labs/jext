"""UC-166: authenticated Timeline reads and navigation through the real app."""
from __future__ import annotations

import base64
from datetime import date, datetime, timedelta, timezone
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
from typing import TextIO

from argon2 import PasswordHasher
import httpx
from playwright.sync_api import expect, sync_playwright

from backend.config.runtime_contracts import SQLITE_MIGRATION_CHECKSUMS

ROOT = Path(__file__).resolve().parents[1]
PASSWORD = "correct horse battery staple"
CAPABILITIES = ["workspace_discover", "live_subscribe", "personal_arrangement_read", "timeline_calendar_read", "project_read", "team_read", "sprint_read", "delivery_work_read"]


def seed(path: Path, today: date) -> None:
    start, end, future = (today - timedelta(days=2), today + timedelta(days=8), today + timedelta(days=1))
    with sqlite3.connect(path) as db:
        for schema in ("sqlite_schema.sql", "sqlite_project_workflow_rules_schema.sql"):
            db.executescript((ROOT / "backend/persistence" / schema).read_text())
        db.executemany("INSERT INTO schema_migrations VALUES (?, ?)", SQLITE_MIGRATION_CHECKSUMS.items())
        db.execute("INSERT INTO workspaces VALUES ('w', 'Workspace', 40, 0)")
        db.execute("INSERT INTO accounts VALUES ('actor', 'Actor', 'actor@example.test', ?, 1, 0)", (PasswordHasher().hash(PASSWORD),))
        db.execute("INSERT INTO workspace_memberships VALUES ('w', 'actor', 1, 40)")
        db.execute("INSERT INTO roles VALUES ('role', 'w', 'Contributor', 'contributor', 'workspace', 'w', ?, 0)", (json.dumps(CAPABILITIES),))
        db.execute("INSERT INTO role_bindings VALUES ('w', 'role', 'account', 'actor', 'workspace', 'w')")
        db.execute("INSERT INTO products VALUES ('p', 'w', 'Product', '', '', 0, 0)")
        db.executemany("INSERT INTO teams VALUES (?, 'w', ?, 0)", [('team', 'Team'), ('other', 'Other')])
        db.execute("INSERT INTO team_memberships VALUES ('w', 'team', 'actor')")
        db.executemany("INSERT INTO projects VALUES (?, 'w', 'p', ?, ?, 0)", [('a', 'A', 'Alpha'), ('b', 'B', 'Beta'), ('z', 'Z', 'Hidden')])
        db.executemany("INSERT INTO project_team_associations VALUES (?, 'w', ?)", [('a', 'team'), ('b', 'team'), ('z', 'other')])
        db.execute("INSERT INTO initiatives VALUES ('i', 'p', 'Initiative', '', '', NULL, 0)")
        db.execute("INSERT INTO epics VALUES ('e', 'p', 'i', 'b', 'E-1', 'Epic', '', '', 'now', NULL, 0)")
        for sid, title in [('s1', 'First story'), ('s2', 'Second story'), ('s3', 'Removed story'), ('s4', 'Proposed story')]:
            db.execute("INSERT INTO stories VALUES (?, 'p', 'e', 'b', NULL, ?, ?, '', '', '', 'now', NULL, 0, NULL, 0)", (sid, sid, title))
        for tid, sid, points, workflow, percentage, done in [('t1', 's1', 3, 'done', 100, 1), ('t2', 's2', None, 'in_progress', 40, 0), ('t3', 's3', 99, 'done', 100, 1)]:
            db.execute("INSERT INTO tasks VALUES (?, ?, ?, ?, '', '', ?, ?, ?, ?, 'actor', 0, 0, NULL, 0)", (tid, sid, tid, tid, points, workflow, percentage, done))
        sprints = [('alpha', 'a', 'Alpha Sprint', start, end, 'active'), ('beta', 'b', 'Beta Sprint', start, end, 'active'),
                   ('beta2', 'b', 'Overlap Sprint', today, end, 'planned'), ('future', 'b', 'Future Sprint', future, end, 'planned'),
                   ('secret', 'z', 'Secret Sprint', start, end, 'active')]
        for sid, pid, name, s, e, state in sprints:
            db.execute("INSERT INTO sprints VALUES (?, 'w', ?, ?, 'Sprint goal', ?, ?, 20, ?, 0)", (sid, pid, name, s.isoformat(), e.isoformat(), state))
            db.execute("INSERT INTO sprint_teams VALUES (?, ?)", (sid, 'other' if pid == 'z' else 'team'))
        for sid, removed in [('s1', None), ('s2', None), ('s3', '2020-01-02T00:00:00+00:00')]:
            db.execute("INSERT INTO sprint_stories VALUES ('beta', ?, '2020-01-01T00:00:00+00:00', ?, 0)", (sid, removed))
            db.execute("INSERT INTO sprint_tasks VALUES ('beta', ?, ?, '2020-01-01T00:00:00+00:00', ?, 0)", ('t' + sid[1:], sid, removed))
        db.execute("INSERT INTO story_proposals VALUES ('s4', 'proposal', 'beta', 'actor', '2020-01-01T00:00:00+00:00', 0)")


def port() -> int:
    with socket.socket() as sock:
        sock.bind(('127.0.0.1', 0))
        return sock.getsockname()[1]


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


class TimelineIntegrationTest(unittest.TestCase):
    tmp: tempfile.TemporaryDirectory[str]
    database: Path
    today: date
    origin: str
    log: TextIO
    processes: list[subprocess.Popen]

    @classmethod
    def setUpClass(cls) -> None:
        cls.tmp = tempfile.TemporaryDirectory(prefix='jext-uc166-')
        temp = Path(cls.tmp.name)
        cls.database = temp / 'db.sqlite'
        cls.today = datetime.now(timezone.utc).date()
        seed(cls.database, cls.today)
        api_port, web_port = port(), port()
        while api_port == web_port:
            web_port = port()
        cls.origin = f'https://127.0.0.1:{web_port}'
        key, cert = temp / 'key.pem', temp / 'cert.pem'
        subprocess.run(['openssl', 'req', '-x509', '-newkey', 'rsa:2048', '-nodes', '-days', '1', '-subj', '/CN=localhost', '-keyout', str(key), '-out', str(cert)], check=True, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=20)
        config = temp / 'vite.config.mjs'
        config.write_text(f'''import fs from 'node:fs';
export default {{ root: {json.dumps(str(ROOT))}, server: {{ host: '127.0.0.1', port: {web_port}, strictPort: true,
  https: {{ key: fs.readFileSync({json.dumps(str(key))}), cert: fs.readFileSync({json.dumps(str(cert))}) }},
  proxy: {{ '/api': {{ target: 'http://127.0.0.1:{api_port}', xfwd: true,
    configure: proxy => proxy.on('proxyReq', req => req.setHeader('x-forwarded-proto', 'https')) }} }} }} }};''')
        env = dict(os.environ, JEXT_DATABASE_PATH=str(cls.database), JEXT_TRUSTED_ORIGINS=cls.origin,
                   JEXT_SESSION_COOKIE_NAME='jext_session', JEXT_SESSION_LIFETIME_SECONDS='3600',
                   JEXT_RECOVERY_LIFETIME_SECONDS='3600', JEXT_SESSION_CSRF_SECRET=base64.urlsafe_b64encode(b's' * 32).decode().rstrip('='),
                   JEXT_ALLOCATION_CHOICES_PATH='/api/workspaces/{workspace_id}/allocation-choices', PYTHONDONTWRITEBYTECODE='1')
        cls.log = (temp / 'servers.log').open('w+')
        cls.processes = []
        try:
            cls.processes.append(subprocess.Popen([sys.executable, '-m', 'uvicorn', 'backend.app:create_app', '--factory', '--host', '127.0.0.1', '--port', str(api_port), '--proxy-headers', '--forwarded-allow-ips', '127.0.0.1'], cwd=ROOT, env=env, stdout=cls.log, stderr=subprocess.STDOUT))
            cls.processes.append(subprocess.Popen([str(ROOT / 'node_modules/.bin/vite'), '--config', str(config)], cwd=ROOT, env=env, stdout=cls.log, stderr=subprocess.STDOUT))
            ready(api_port, cls.processes)
            ready(web_port, cls.processes)
        except Exception:
            cls.tearDownClass()
            raise

    @classmethod
    def tearDownClass(cls) -> None:
        for process in cls.processes:
            if process.poll() is None:
                process.terminate()
        for process in cls.processes:
            try:
                process.wait(timeout=5)
            except subprocess.TimeoutExpired:
                process.kill()
                process.wait(timeout=5)
        cls.log.close()
        cls.tmp.cleanup()

    def test_authorized_calendar_and_admitted_details(self) -> None:
        with httpx.Client(base_url=self.origin, verify=False, headers={'Origin': self.origin}, timeout=20) as client:
            response = client.post('/api/session/sign-in', json={'email': 'actor@example.test', 'password': PASSWORD, 'attemptId': 'timeline'})
            self.assertEqual(response.status_code, 200, response.text)
            calendar = '/api/workspaces/w/timeline/calendar'
            query: dict[str, str | int] = {'startDate': self.today.isoformat(), 'endDate': self.today.isoformat(), 'pageSize': 1}
            first = client.get(calendar, params=query)
            self.assertEqual(first.status_code, 200, first.text)
            first = first.json()
            self.assertEqual([row['projectId'] for row in first['lanes']], ['a'])
            self.assertEqual([bar['sprintId'] for bar in first['lanes'][0]['sprints']], ['alpha'])
            second = client.get(calendar, params={**query, 'continuation': first['continuation']})
            self.assertEqual(second.status_code, 200, second.text)
            second = second.json()
            self.assertEqual([row['projectId'] for row in second['lanes']], ['b'])
            self.assertEqual([bar['sprintId'] for bar in second['lanes'][0]['sprints']], ['beta', 'beta2'])
            third = client.get(calendar, params={**query, 'continuation': second['continuation']})
            self.assertEqual(third.status_code, 200, third.text)
            self.assertEqual(third.json()['lanes'], [])
            self.assertEqual(client.get(calendar, params={**query, 'startDate': (self.today - timedelta(days=1)).isoformat(), 'continuation': first['continuation']}).status_code, 422)
            with httpx.Client(base_url=self.origin, verify=False, headers={'Origin': self.origin}, timeout=20) as other_session:
                self.assertNotEqual(other_session.get(calendar, params=query).status_code, 200)
                signed_in = other_session.post('/api/session/sign-in', json={'email': 'actor@example.test', 'password': PASSWORD, 'attemptId': 'other-session'})
                self.assertEqual(signed_in.status_code, 200, signed_in.text)
                self.assertEqual(other_session.get(calendar, params={**query, 'continuation': first['continuation']}).status_code, 422)
            detail = '/api/workspaces/w/timeline/projects/b/sprints/beta'
            one = client.get(detail, params={'pageSize': 1})
            self.assertEqual(one.status_code, 200, one.text)
            one = one.json()
            self.assertEqual([story['storyId'] for story in one['stories']], ['s1'])
            self.assertEqual((one['taskCount'], one['estimatedPoints'], one['unestimatedTaskCount'], one['completedPoints']), (2, 3, 1, 3))
            self.assertEqual((one['progress']['doneTaskCount'], one['progress']['percentage'], one['complete']), (1, 70, False))
            two = client.get(detail, params={'pageSize': 1, 'continuation': one['continuation']})
            self.assertEqual(two.status_code, 200, two.text)
            self.assertEqual([story['storyId'] for story in two.json()['stories']], ['s2'])
            self.assertEqual(two.json()['taskCount'], 2)
            self.assertIsNone(two.json()['continuation'])
            self.assertEqual(client.get('/api/workspaces/w/timeline/projects/z/sprints/secret').status_code, 403)
            self.assertEqual(client.get('/api/workspaces/w/timeline/projects/b/sprints/future').status_code, 200)
            self.assertEqual(client.get('/api/workspaces/w/projects/b/delivery-sprints/future/context').status_code, 403)
            with sqlite3.connect(self.database) as db:
                db.execute("INSERT INTO security_policies VALUES ('deny-link', 'w', 'project', 'b', ?, 0)", (json.dumps({'deniedRelationships': [{'action': 'sprint_read', 'relationship': 'project'}]}),))
            try:
                hidden = client.get(calendar, params={'startDate': self.today.isoformat(), 'endDate': self.today.isoformat()})
                self.assertEqual(hidden.status_code, 200, hidden.text)
                lane = next(row for row in hidden.json()['lanes'] if row['projectId'] == 'b')
                self.assertEqual(lane['sprints'], [])
                self.assertIsNone(lane['intersectingCount'])
                self.assertEqual(client.get(detail).status_code, 403)
            finally:
                with sqlite3.connect(self.database) as db:
                    db.execute("DELETE FROM security_policies WHERE id='deny-link'")
            with sqlite3.connect(self.database) as db:
                db.execute("INSERT INTO security_policies VALUES ('deny-team-link', 'w', 'project', 'b', ?, 0)", (json.dumps({'deniedRelationships': [{'action': 'project_read', 'relationship': 'team'}]}),))
            try:
                detail_without_team = client.get(detail)
                self.assertEqual(detail_without_team.status_code, 200, detail_without_team.text)
                self.assertNotIn('teamId', detail_without_team.json())
            finally:
                with sqlite3.connect(self.database) as db:
                    db.execute("DELETE FROM security_policies WHERE id='deny-team-link'")

    def test_browser_selection_context_and_navigation(self) -> None:
        with sqlite3.connect(self.database) as db:
            before = db.execute('SELECT id, start_date, end_date, state, revision FROM sprints ORDER BY id').fetchall()
        with sync_playwright() as playwright:
            browser = playwright.chromium.launch(headless=True, args=['--no-sandbox'])
            try:
                page = browser.new_page(ignore_https_errors=True, viewport={'width': 1400, 'height': 900}, timezone_id='UTC')
                page.set_default_timeout(12000)
                page.clock.set_fixed_time(datetime.combine(self.today, datetime.min.time(), tzinfo=timezone.utc) + timedelta(hours=12))
                errors, mutations = [], []
                page.on('pageerror', lambda error: errors.append(str(error)))
                page.on('request', lambda request: mutations.append(request.url) if '/timeline/' in request.url and request.method != 'GET' else None)
                page.goto(self.origin, wait_until='domcontentloaded')
                page.get_by_label('Email').first.fill('actor@example.test')
                page.get_by_label('Password').first.fill(PASSWORD)
                page.get_by_role('button', name='Sign in', exact=True).click()
                page.get_by_label('Workspace', exact=True).click()
                page.get_by_role('option', name='Workspace', exact=True).click()
                page.get_by_label('Project', exact=True).click()
                page.get_by_role('option', name='Alpha', exact=True).click()
                page.get_by_role('button', name='Timeline', exact=True).click()
                page.get_by_role('button', name='Beta Sprint,', exact=False).wait_for()
                self.assertEqual(page.get_by_text('Hidden', exact=True).count(), 0)
                beta = page.get_by_role('button', name='Beta Sprint,', exact=False)
                overlap = page.get_by_role('button', name='Overlap Sprint,', exact=False)
                beta_box, overlap_box = beta.bounding_box(), overlap.bounding_box()
                assert beta_box is not None and overlap_box is not None
                self.assertNotEqual(beta_box['y'], overlap_box['y'])
                beta.focus()
                beta.press('ArrowRight')
                expect(overlap).to_be_focused()
                beta.click()
                detail = page.get_by_role('region', name='Sprint details')
                detail.get_by_role('heading', name='Beta Sprint', exact=True).wait_for()
                detail.get_by_text('First story', exact=False).wait_for()
                expect(page.get_by_role('combobox', name='Project', exact=True)).to_contain_text('Beta')
                expect(detail.get_by_role('button', name='Open Board')).to_be_enabled()
                detail.get_by_role('button', name='Open Board').click()
                page.get_by_role('heading', name='Board', exact=True).wait_for()
                page.get_by_role('button', name='Actions for t1').wait_for()
                page.get_by_role('button', name='Timeline', exact=True).click()
                page.get_by_role('button', name='Beta Sprint,', exact=False).click()
                detail = page.get_by_role('region', name='Sprint details')
                expect(detail.get_by_role('button', name='Open Outline')).to_be_enabled()
                detail.get_by_role('button', name='Open Outline').click()
                page.get_by_role('heading', name='Outline', exact=True).wait_for()
                page.get_by_text('First story', exact=False).first.wait_for()
                page.get_by_role('button', name='Timeline', exact=True).click()
                page.get_by_label('Scale').click()
                page.get_by_role('option', name='Week', exact=True).click()
                monday = self.today - timedelta(days=self.today.weekday())
                def displayed_week(start):
                    return f'{start.isoformat()} – {(start + timedelta(days=6)).isoformat()}'
                page.get_by_text(displayed_week(monday), exact=True).wait_for()
                page.get_by_role('button', name='Previous period').click()
                page.get_by_text(displayed_week(monday - timedelta(days=7)), exact=True).wait_for()
                page.get_by_role('button', name='Next period').click()
                page.get_by_text(displayed_week(monday), exact=True).wait_for()
                page.get_by_role('button', name='Today').click()
                page.get_by_text(displayed_week(monday), exact=True).wait_for()
                page.get_by_label('Scale').click()
                page.get_by_role('option', name='Quarter', exact=True).click()
                if (self.today.month - 1) // 3 != ((self.today + timedelta(days=1)).month - 1) // 3:
                    page.get_by_role('button', name='Next period').click()
                page.get_by_role('button', name='Future Sprint,', exact=False).click()
                detail = page.get_by_role('region', name='Sprint details')
                detail.get_by_role('heading', name='Future Sprint', exact=True).wait_for()
                detail.get_by_text('Delivery entry is unavailable', exact=False).wait_for()
                expect(detail.get_by_role('button', name='Open Outline')).to_be_disabled()
                expect(page.get_by_role('combobox', name='Project', exact=True)).to_contain_text('Beta')
                with page.expect_response(lambda response: '/timeline/projects/b/sprints/future' in response.url and response.status == 200, timeout=12000):
                    with sqlite3.connect(self.database) as db:
                        db.execute("INSERT INTO workspace_invalidation_outbox (workspace_id, scope, kind) VALUES ('w', ?, 'sprint.changed')", (json.dumps({'projectId': 'b', 'sprintId': 'future'}),))
                detail.get_by_role('heading', name='Future Sprint', exact=True).wait_for()
                detail.get_by_role('button', name='Close', exact=True).click()
                page.get_by_role('button', name='Outline', exact=True).click()
                page.get_by_role('heading', name='Outline', exact=True).wait_for()
                page.get_by_text('First story', exact=False).first.wait_for()
                self.assertEqual(mutations, [])
                self.assertEqual(errors, [])
            finally:
                browser.close()
        with sqlite3.connect(self.database) as db:
            self.assertEqual(db.execute('SELECT id, start_date, end_date, state, revision FROM sprints ORDER BY id').fetchall(), before)


if __name__ == '__main__':
    unittest.main()
