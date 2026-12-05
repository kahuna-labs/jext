"""UC-163: authenticated Sprint creation and revisioned editing in SQLite."""
from __future__ import annotations

import base64
import hashlib
import json
import os
from pathlib import Path
import sqlite3
import tempfile
import unittest
from unittest.mock import patch

from argon2 import PasswordHasher
from fastapi.testclient import TestClient
import rfc8785

from backend.app import create_app
from backend.config.runtime_contracts import SQLITE_MIGRATION_CHECKSUMS

ROOT = Path(__file__).resolve().parents[1]
PASSWORD = 'correct horse battery staple'
CAPABILITIES = ['workspace_discover', 'project_read', 'team_read', 'sprint_read', 'sprint_plan',
                'sprint_create', 'sprint_recovery', 'delivery_work_read', 'product_read',
                'planning_work_read', 'live_subscribe']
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
        db.execute("INSERT INTO sprints VALUES ('sprint', 'w', 'p', 'Sprint', 'Goal', '2026-11-01', '2026-11-14', 30, 'draft', 0)")
        db.execute("INSERT INTO sprint_teams VALUES ('sprint', 'team')")


def environment(path: Path, origin: str = 'https://testserver') -> dict[str, str]:
    return {'JEXT_DATABASE_PATH': str(path), 'JEXT_TRUSTED_ORIGINS': origin,
            'JEXT_SESSION_COOKIE_NAME': 'jext_session', 'JEXT_SESSION_LIFETIME_SECONDS': '3600',
            'JEXT_RECOVERY_LIFETIME_SECONDS': '3600',
            'JEXT_SESSION_CSRF_SECRET': base64.urlsafe_b64encode(b'x' * 32).decode().rstrip('='),
            'JEXT_ALLOCATION_CHOICES_PATH': '/api/workspaces/{workspace_id}/allocation-choices'}


class SprintRecordTest(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(prefix='jext-uc163-')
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

    def envelope(self, kind, intent, revision=0, sprint_id='sprint'):
        scope = {'actorId': 'manager', 'workspaceId': 'w', 'projectId': 'p'}
        if kind == 'edit':
            scope['sprintId'] = sprint_id
        return {'version': 1, 'operationKind': 'sprint.' + kind, 'scope': scope, 'intent': intent,
                'expectedRevisions': [{'resourceType': 'project' if kind == 'create' else 'sprint',
                                       'resourceId': 'p' if kind == 'create' else sprint_id, 'revision': revision}]}

    def send(self, body, key, csrf=True):
        is_create = body['operationKind'] == 'sprint.create'
        path = BASE if is_create else BASE + '/' + body['scope']['sprintId']
        return self.client.request('POST' if is_create else 'PATCH', path, json=body,
                                   headers={**(self.headers if csrf else {}), 'Idempotency-Key': key})

    def test_create_and_edit_confirm_replay_recovery_and_cues(self):
        create = self.envelope('create', {'teamId': 'team', 'name': 'New Sprint', 'goal': 'Outcome',
                                           'startDate': '2026-11-03', 'endDate': '2026-11-16'})
        result = self.send(create, 'create')
        self.assertEqual(result.status_code, 200, result.text)
        receipt = result.json()
        sprint_id = receipt['sprintId']
        self.assertEqual((receipt['state'], receipt['teamId'], receipt['revision']), ('draft', 'team', 0))
        self.assertEqual(self.send(create, 'create').json(), receipt)
        edit = self.envelope('edit', {'name': 'Renamed', 'goal': 'Revised', 'startDate': '2026-11-04'}, sprint_id=sprint_id)
        response = self.send(edit, 'edit')
        self.assertEqual(response.status_code, 200, response.text)
        changed = response.json()
        self.assertEqual(changed['changedFields'], edit['intent'])
        self.assertEqual(changed['previousInterval'], {'startDate': '2026-11-03', 'endDate': '2026-11-16'})
        self.assertEqual(changed['currentInterval'], {'startDate': '2026-11-04', 'endDate': '2026-11-16'})
        self.assertEqual(self.send(edit, 'edit').json(), changed)
        digest = 'sha256=' + hashlib.sha256(rfc8785.dumps(edit)).hexdigest()
        recovery = self.client.get('/api/workspaces/w/operation-outcomes/sprint.edit/edit',
                                   headers={'X-Operation-Intent-Digest': digest})
        self.assertEqual(recovery.status_code, 200, recovery.text)
        self.assertEqual(recovery.json()['receipt'], changed)
        with sqlite3.connect(self.database) as db:
            self.assertEqual(db.execute('SELECT name, goal, start_date, end_date, state, revision, story_point_capacity FROM sprints WHERE id=?', (sprint_id,)).fetchone(),
                             ('Renamed', 'Revised', '2026-11-04', '2026-11-16', 'draft', 1, 30))
            self.assertEqual(db.execute('SELECT team_id FROM sprint_teams WHERE sprint_id=?', (sprint_id,)).fetchone(), ('team',))
            self.assertEqual(db.execute('SELECT count(*) FROM operation_outcomes').fetchone(), (2,))
            self.assertEqual(db.execute('SELECT count(*) FROM workspace_invalidation_outbox').fetchone(), (2,))

    def test_authority_validation_conflicts_and_atomicity(self):
        association_path = '/api/workspaces/w/planning/project-team?resourceType=project&resourceId=p'
        association = self.client.get(association_path)
        self.assertEqual(association.status_code, 200, association.text)
        self.assertEqual(association.json()['team']['name'], 'Team')
        with sqlite3.connect(self.database) as db:
            db.execute("INSERT INTO security_policies VALUES ('association', 'w', 'project', 'p', ?, 0)",
                       (json.dumps({'deniedRelationships': [{'action': 'project_read', 'relationship': 'team'}]}),))
        self.assertEqual(self.client.get(association_path).status_code, 403)
        with sqlite3.connect(self.database) as db:
            db.execute("DELETE FROM security_policies WHERE id='association'")
        create = self.envelope('create', {'teamId': 'team', 'name': 'New', 'goal': '',
                                           'startDate': '2026-11-01', 'endDate': '2026-11-14'})
        with sqlite3.connect(self.database) as db:
            db.execute("UPDATE roles SET capability_ids=? WHERE id='role'", (json.dumps([item for item in CAPABILITIES if item != 'sprint_create']),))
        self.assertEqual(self.send(create, 'denied-create').status_code, 403)
        with sqlite3.connect(self.database) as db:
            db.execute("UPDATE roles SET capability_ids=? WHERE id='role'", (json.dumps(CAPABILITIES),))
        self.assertEqual(self.send(create, 'no-csrf', csrf=False).status_code, 403)
        self.assertEqual(self.send(self.envelope('create', {**create['intent'], 'teamId': 'wrong'}), 'wrong-team').status_code, 409)
        self.assertEqual(self.send(self.envelope('create', {**create['intent'], 'name': '  '}), 'blank').status_code, 422)
        self.assertEqual(self.send(self.envelope('create', create['intent'], revision=1), 'stale-project').status_code, 409)
        edit = self.envelope('edit', {'startDate': '2026-11-15'})
        self.assertEqual(self.send(edit, 'invalid-interval').status_code, 422)
        self.assertEqual(self.send(self.envelope('edit', {'goal': 'changed'}, revision=1), 'stale').status_code, 409)
        with sqlite3.connect(self.database) as db:
            db.execute("INSERT INTO security_policies VALUES ('policy', 'w', 'project', 'p', ?, 0)",
                       (json.dumps({'deniedFields': [{'action': 'sprint_create', 'field': 'goal'}]}),))
        self.assertEqual(self.send(self.envelope('edit', {'goal': 'denied'}), 'denied-field').status_code, 403)
        allowed = self.send(self.envelope('edit', {'name': 'Allowed'}), 'allowed-field')
        self.assertEqual(allowed.status_code, 200, allowed.text)
        with sqlite3.connect(self.database) as db:
            db.execute("DELETE FROM security_policies WHERE id='policy'")
            db.execute("UPDATE sprints SET state='planned' WHERE id='sprint'")
            db.execute("CREATE TRIGGER reject_cue BEFORE INSERT ON workspace_invalidation_outbox BEGIN SELECT RAISE(ABORT, 'reject cue'); END")
        self.assertEqual(self.send(self.envelope('edit', {'endDate': '2026-11-15'}, revision=1), 'rollback').status_code, 500)
        self.assertEqual(self.send(create, 'rollback-create').status_code, 500)
        with sqlite3.connect(self.database) as db:
            self.assertEqual(db.execute("SELECT name, goal, end_date, state, revision FROM sprints WHERE id='sprint'").fetchone(), ('Allowed', 'Goal', '2026-11-14', 'planned', 1))
            self.assertEqual(db.execute('SELECT count(*) FROM operation_outcomes').fetchone(), (1,))
            self.assertEqual(db.execute('SELECT count(*) FROM sprints').fetchone(), (1,))
            db.execute('DROP TRIGGER reject_cue')
        self.assertEqual(self.send(self.envelope('edit', {'endDate': '2026-11-15'}, revision=1), 'planned').status_code, 200)
        with sqlite3.connect(self.database) as db:
            db.execute("UPDATE sprints SET state='active' WHERE id='sprint'")
        self.assertEqual(self.send(self.envelope('edit', {'name': 'No'}, revision=2), 'active').status_code, 409)


if __name__ == '__main__':
    unittest.main()
