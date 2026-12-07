"""UC-162 lifecycle commands against the authenticated FastAPI/SQLite application."""
from __future__ import annotations

import base64
import json
import os
import sqlite3
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from argon2 import PasswordHasher
from fastapi.testclient import TestClient

from backend.app import create_app
from backend.config.runtime_contracts import SQLITE_MIGRATION_CHECKSUMS

ROOT = Path(__file__).resolve().parents[1]
PASSWORD = 'correct horse battery staple'
CAPABILITIES = [
    'workspace_discover', 'project_read', 'team_read', 'sprint_read', 'sprint_plan',
    'delivery_work_read', 'task_receive_managed_owner', 'sprint_create', 'sprint_start',
    'sprint_complete', 'sprint_history_read', 'sprint_recovery',
]
BASE = '/api/workspaces/w/projects/p/sprints'


def seed_database(path: Path) -> None:
    with sqlite3.connect(path) as db:
        for name in ('sqlite_schema.sql', 'sqlite_project_workflow_rules_schema.sql'):
            db.executescript((ROOT / 'backend/persistence' / name).read_text())
        db.executemany('INSERT INTO schema_migrations VALUES (?, ?)', SQLITE_MIGRATION_CHECKSUMS.items())
        db.execute("INSERT INTO workspaces VALUES ('w', 'Workspace', 40, 0)")
        db.execute('INSERT INTO accounts VALUES (?, ?, ?, ?, 1, 0)',
                   ('manager', 'Manager', 'manager@example.test', PasswordHasher().hash(PASSWORD)))
        db.execute("INSERT INTO workspace_memberships VALUES ('w', 'manager', 1, 40)")
        db.execute("INSERT INTO roles VALUES ('role', 'w', 'Manager', 'delivery_manager', 'workspace', 'w', ?, 0)", (json.dumps(CAPABILITIES),))
        db.execute("INSERT INTO role_bindings VALUES ('w', 'role', 'account', 'manager', 'workspace', 'w')")
        db.execute("INSERT INTO products VALUES ('product', 'w', 'Product', '', '', 0, 0)")
        db.execute("INSERT INTO teams VALUES ('team', 'w', 'Team', 0)")
        db.execute("INSERT INTO team_memberships VALUES ('w', 'team', 'manager')")
        db.execute("INSERT INTO projects VALUES ('p', 'w', 'product', 'P', 'Project', 0)")
        db.execute("INSERT INTO project_team_associations VALUES ('p', 'w', 'team')")
        db.execute("INSERT INTO initiatives VALUES ('initiative', 'product', 'Initiative', '', '', NULL, 0)")
        db.execute("INSERT INTO epics VALUES ('epic', 'product', 'initiative', 'p', 'E', 'Epic', '', '', 'now', NULL, 0)")
        db.execute("INSERT INTO stories VALUES ('story', 'product', 'epic', 'p', NULL, 'S', 'Story', '', '', '', 'now', NULL, 0, NULL, 0)")
        db.execute("INSERT INTO tasks VALUES ('task', 'story', 'T', 'Task', '', '', 5, 'backlog', 0, 0, 'manager', 0, 0, NULL, 0)")
        db.execute("INSERT INTO tasks VALUES ('removed', 'story', 'R', 'Removed', '', '', 9, 'backlog', 0, 0, 'manager', 0, 0, NULL, 0)")
        db.execute("INSERT INTO sprints VALUES ('sprint', 'w', 'p', 'Sprint', 'Goal', '2026-11-01', '2026-11-14', 30, 'draft', 0)")
        db.execute("INSERT INTO sprint_teams VALUES ('sprint', 'team')")
        db.execute("INSERT INTO stories VALUES ('proposed', 'product', 'epic', 'p', NULL, 'P', 'Proposed', '', '', '', 'now', NULL, 0, NULL, 0)")
        db.execute("INSERT INTO tasks VALUES ('proposal-task', 'proposed', 'PT', 'Proposed Task', '', '', NULL, 'backlog', 0, 0, NULL, 0, 0, NULL, 0)")
        db.execute("INSERT INTO story_proposals VALUES ('proposed', 'proposal', 'sprint', 'manager', '2026-11-01T00:00:00+00:00', 0)")
        db.execute("INSERT INTO sprint_stories VALUES ('sprint', 'story', '2026-11-01T00:00:00+00:00', NULL, 0)")
        db.execute("INSERT INTO sprint_tasks VALUES ('sprint', 'task', 'story', '2026-11-01T00:00:00+00:00', NULL, 0)")
        db.execute("INSERT INTO sprint_tasks VALUES ('sprint', 'removed', 'story', '2026-11-01T00:00:00+00:00', '2026-11-02T00:00:00+00:00', 1)")


def environment(path: Path, origin: str = 'https://testserver') -> dict[str, str]:
    return {'JEXT_DATABASE_PATH': str(path), 'JEXT_TRUSTED_ORIGINS': origin,
            'JEXT_SESSION_COOKIE_NAME': 'jext_session', 'JEXT_SESSION_LIFETIME_SECONDS': '3600',
            'JEXT_RECOVERY_LIFETIME_SECONDS': '3600',
            'JEXT_SESSION_CSRF_SECRET': base64.urlsafe_b64encode(b'x' * 32).decode().rstrip('='),
            'JEXT_ALLOCATION_CHOICES_PATH': '/api/workspaces/{workspace_id}/allocation-choices'}


class SprintLifecycleTest(unittest.TestCase):
    def setUp(self) -> None:
        self.temp = tempfile.TemporaryDirectory(prefix='jext-uc162-')
        self.addCleanup(self.temp.cleanup)
        self.database = Path(self.temp.name) / 'workspace.sqlite'
        seed_database(self.database)
        env = patch.dict(os.environ, environment(self.database))
        env.start()
        self.addCleanup(env.stop)
        self.client = TestClient(create_app(), base_url='https://testserver', raise_server_exceptions=False)
        self.client.__enter__()
        self.addCleanup(self.client.__exit__, None, None, None)
        login = self.client.post('/api/session/sign-in', headers={'Origin': 'https://testserver'},
                                 json={'email': 'manager@example.test', 'password': PASSWORD, 'attemptId': 'attempt'})
        self.assertEqual(login.status_code, 200, login.text)
        self.headers = {'X-CSRF-Token': login.headers['X-CSRF-Token']}

    def command(self, target: str, revision: int, operation: str, *, headers=None):
        body = {'version': 1, 'operationKind': 'sprint.transition',
                'scope': {'actorId': 'manager', 'workspaceId': 'w', 'projectId': 'p', 'sprintId': 'sprint'},
                'intent': {'targetState': target},
                'expectedRevisions': [{'resourceType': 'sprint', 'resourceId': 'sprint', 'revision': revision}]}
        return self.client.post(f'{BASE}/sprint/transitions', json=body,
                                headers={**(self.headers if headers is None else headers), 'Idempotency-Key': operation})

    def details(self):
        return self.client.get(f'{BASE}/sprint/planning-details')

    def test_planning_calendar_and_sprint_read_use_authorized_content(self):
        controller = next(route.endpoint.__self__ for route in self.client.app.routes
                          if getattr(route, 'path', '') == '/api/workspaces/{workspace_id}/planning/calendar')
        content = controller._authorized_content
        with patch.object(content, 'readPlanningCalendarInSession', wraps=content.readPlanningCalendarInSession) as calendar, \
             patch.object(content, 'readSelectedPlanningContextInSession', wraps=content.readSelectedPlanningContextInSession) as selected, \
             patch.object(content, 'readPlanningAdmittedPointsInSession', wraps=content.readPlanningAdmittedPointsInSession) as admitted:
            response = self.client.get('/api/workspaces/w/planning/calendar',
                                       params={'startDate': '2026-11-01', 'endDate': '2026-11-30', 'projectId': 'p'})
            self.assertEqual(response.status_code, 200, response.text)
            self.assertEqual(calendar.call_args.kwargs['project_id'], 'p')
            response = self.details()
            self.assertEqual(response.status_code, 200, response.text)
            self.assertEqual((selected.call_args.kwargs['project_id'], selected.call_args.kwargs['sprint_id']), ('p', 'sprint'))
            self.assertEqual((admitted.call_args.kwargs['project_id'], admitted.call_args.kwargs['sprint_id']), ('p', 'sprint'))

    def capabilities(self, values):
        with sqlite3.connect(self.database) as db:
            db.execute("UPDATE roles SET capability_ids=? WHERE id='role'", (json.dumps(values),))

    def test_lifecycle_baseline_replay_and_completion(self):
        details = self.details()
        self.assertEqual(details.status_code, 200, details.text)
        self.assertTrue(details.json()['startReady'])
        planned = self.command('planned', 0, 'plan')
        self.assertEqual(planned.status_code, 200, planned.text)
        self.assertEqual((planned.json()['previousState'], planned.json()['state'], planned.json()['baseline']), ('draft', 'planned', None))
        started = self.command('active', 1, 'start')
        self.assertEqual(started.status_code, 200, started.text)
        receipt = started.json()
        self.assertEqual((receipt['previousState'], receipt['state'], receipt['revision']), ('planned', 'active', 2))
        self.assertTrue(receipt['baseline']['baselineId'])
        self.assertEqual(self.command('active', 1, 'start').json(), receipt)
        with sqlite3.connect(self.database) as db:
            self.assertEqual(db.execute('SELECT task_id, story_points, owner_id FROM sprint_baseline_tasks').fetchall(), [('task', 5, 'manager')])
            self.assertEqual(db.execute('SELECT previous_state, new_state FROM sprint_lifecycle_events ORDER BY rowid').fetchall(), [('draft', 'planned'), ('planned', 'active')])
            self.assertEqual(db.execute('SELECT count(*) FROM operation_outcomes').fetchone()[0], 2)
            db.execute("UPDATE tasks SET story_points=8 WHERE id='task'")
        history = self.client.get(f'{BASE}/sprint/planning-history')
        self.assertEqual(history.status_code, 200, history.text)
        self.assertEqual(history.json()['tasks'], [{'taskId': 'task', 'storyPoints': 5, 'ownerId': 'manager'}])
        self.assertEqual(history.json()['summary']['points'], 5)
        completed = self.command('completed', 2, 'complete')
        self.assertEqual(completed.status_code, 200, completed.text)
        with sqlite3.connect(self.database) as db:
            self.assertEqual(db.execute('SELECT state, revision FROM sprints').fetchone(), ('completed', 3))
            self.assertEqual(db.execute('SELECT story_points FROM sprint_baseline_tasks').fetchone(), (5,))
            self.assertEqual(db.execute('SELECT removed_at_utc FROM sprint_tasks WHERE task_id=\'task\'').fetchone(), (None,))
            self.assertEqual(db.execute('SELECT count(*) FROM sprint_lifecycle_events').fetchone()[0], 3)

    def test_independent_authority_revision_and_readiness(self):
        self.capabilities([x for x in CAPABILITIES if x not in ('sprint_create', 'sprint_start', 'sprint_complete')])
        controls = self.details().json()['controls']
        self.assertEqual(next(x['decision'] for x in controls if x['action'] == 'sprint_create' and x['field'] is None), 'denied')
        self.assertEqual(self.command('planned', 0, 'denied').status_code, 403)
        self.capabilities(CAPABILITIES)
        self.assertEqual(self.command('active', 0, 'illegal').status_code, 409)
        self.assertEqual(self.command('planned', 0, 'no-csrf', headers={}).status_code, 403)
        self.assertEqual(self.command('planned', 0, 'plan').status_code, 200)
        self.assertEqual(self.command('active', 0, 'stale').status_code, 409)
        for field, value in [('story_points', None), ('owner_id', None)]:
            with sqlite3.connect(self.database) as db:
                db.execute(f'UPDATE tasks SET {field}=? WHERE id=\'task\'', (value,))
            self.assertFalse(self.details().json()['startReady'])
            self.assertEqual(self.command('active', 1, f'not-ready-{field}').status_code, 409)
            with sqlite3.connect(self.database) as db:
                db.execute(f'UPDATE tasks SET {field}=? WHERE id=\'task\'', (5 if field == 'story_points' else 'manager',))
        with sqlite3.connect(self.database) as db:
            db.execute("DELETE FROM team_memberships WHERE account_id='manager'")
        self.assertNotEqual(self.command('active', 1, 'not-member').status_code, 200)
        with sqlite3.connect(self.database) as db:
            self.assertEqual(db.execute('SELECT state, revision FROM sprints').fetchone(), ('planned', 1))
            self.assertEqual(db.execute('SELECT count(*) FROM sprint_baselines').fetchone()[0], 0)

    def test_cancel_and_atomic_rollback(self):
        self.assertEqual(self.command('planned', 0, 'plan').status_code, 200)
        with sqlite3.connect(self.database) as db:
            db.execute("CREATE TRIGGER reject_cue BEFORE INSERT ON workspace_invalidation_outbox BEGIN SELECT RAISE(ABORT, 'reject cue'); END")
        self.assertEqual(self.command('active', 1, 'failing-start').status_code, 500)
        with sqlite3.connect(self.database) as db:
            self.assertEqual(db.execute('SELECT state, revision FROM sprints').fetchone(), ('planned', 1))
            self.assertEqual(db.execute('SELECT count(*) FROM sprint_lifecycle_events').fetchone()[0], 1)
            self.assertEqual(db.execute('SELECT count(*) FROM operation_outcomes').fetchone()[0], 1)
            self.assertEqual(db.execute('SELECT count(*) FROM sprint_baselines').fetchone()[0], 0)
            self.assertEqual(db.execute('SELECT count(*) FROM sprint_baseline_tasks').fetchone()[0], 0)
            db.execute('DROP TRIGGER reject_cue')
        cancelled = self.command('cancelled', 1, 'cancel')
        self.assertEqual(cancelled.status_code, 200, cancelled.text)
        with sqlite3.connect(self.database) as db:
            self.assertEqual(db.execute('SELECT state FROM sprints').fetchone(), ('cancelled',))
            self.assertEqual(db.execute('SELECT count(*) FROM sprint_tasks').fetchone()[0], 2)
            self.assertEqual(db.execute('SELECT count(*) FROM sprint_lifecycle_events').fetchone()[0], 2)

    def test_action_does_not_require_recovery_capability(self):
        self.capabilities([x for x in CAPABILITIES if x != 'sprint_recovery'])
        response = self.command('planned', 0, 'plan-no-recovery')
        self.assertEqual(response.status_code, 200, response.text)
        self.assertEqual(self.command('planned', 0, 'plan-no-recovery').status_code, 403)
        self.capabilities(CAPABILITIES)
        self.assertEqual(self.command('planned', 0, 'plan-no-recovery').json(), response.json())

    def test_owner_eligibility_and_action_specific_capabilities(self):
        self.assertEqual(self.command('planned', 0, 'plan').status_code, 200)
        with sqlite3.connect(self.database) as db:
            db.execute("INSERT INTO accounts VALUES ('owner', 'Owner', 'owner@example.test', 'unused', 1, 0)")
            db.execute("INSERT INTO workspace_memberships VALUES ('w', 'owner', 1, 40)")
            db.execute("INSERT INTO roles VALUES ('owner-role', 'w', 'Contributor', 'contributor', 'workspace', 'w', '[]', 0)")
            db.execute("INSERT INTO role_bindings VALUES ('w', 'owner-role', 'account', 'owner', 'workspace', 'w')")
            db.execute("UPDATE tasks SET owner_id='owner' WHERE id='task'")
        self.assertFalse(self.details().json()['startReady'])
        self.assertEqual(self.command('active', 1, 'owner-outside-team').status_code, 409)
        with sqlite3.connect(self.database) as db:
            db.execute("INSERT INTO team_memberships VALUES ('w', 'team', 'owner')")
        self.assertFalse(self.details().json()['startReady'])
        self.assertEqual(self.command('active', 1, 'owner-without-capability').status_code, 409)
        with sqlite3.connect(self.database) as db:
            db.execute("UPDATE roles SET capability_ids=? WHERE id='owner-role'", (json.dumps(['task_receive_managed_owner']),))
            db.execute("UPDATE workspace_memberships SET active=0 WHERE account_id='owner'")
        self.assertFalse(self.details().json()['startReady'])
        self.assertEqual(self.command('active', 1, 'owner-inactive').status_code, 409)
        with sqlite3.connect(self.database) as db:
            db.execute("UPDATE workspace_memberships SET active=1 WHERE account_id='owner'")
        self.assertTrue(self.details().json()['startReady'])
        self.capabilities([x for x in CAPABILITIES if x != 'sprint_start'])
        controls = self.details().json()['controls']
        self.assertEqual(next(x['decision'] for x in controls if x['action'] == 'sprint_start'), 'denied')
        self.assertEqual(self.command('active', 1, 'start-denied').status_code, 403)
        self.capabilities(CAPABILITIES)
        self.assertEqual(self.command('active', 1, 'start').status_code, 200)
        self.capabilities([x for x in CAPABILITIES if x != 'sprint_complete'])
        self.assertEqual(self.command('completed', 2, 'complete-denied').status_code, 403)
        self.assertEqual(self.command('cancelled', 2, 'cancel-denied').status_code, 403)
        self.capabilities(CAPABILITIES)
        self.assertEqual(self.command('cancelled', 2, 'cancel').status_code, 200)
        with sqlite3.connect(self.database) as db:
            self.assertEqual(db.execute('SELECT task_id, story_points, owner_id FROM sprint_baseline_tasks').fetchall(), [('task', 5, 'owner')])
            self.assertEqual(db.execute('SELECT removed_at_utc FROM sprint_tasks WHERE task_id=\'task\'').fetchone(), (None,))


if __name__ == '__main__':
    unittest.main()
