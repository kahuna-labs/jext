"""UC-82: real authenticated planning reads and point-capacity commands.

Actor/start: a DeliveryManager, a managed Sprint and admitted/proposed Tasks.
1-2. The browser changes capacity through Plan and captures scope, intent,
     session and CSRF evidence.
3. Planning reads and denied/field decisions cover disclosed data and controls.
4. The server rechecks current authority and revision; browser assertions
   cover capacity bands, incomplete estimates and unavailable denominators.
   Database assertions cover capacity, unchanged work, replay and rollback.
"""
from __future__ import annotations

import json
import os
from pathlib import Path
import sqlite3
import tempfile
import unittest
from unittest.mock import patch

from fastapi.testclient import TestClient
from backend.app import create_app
from test_uc162_sprint_lifecycle import BASE, CAPABILITIES, PASSWORD, environment, seed_database

CAPS = CAPABILITIES + ['sprint_capacity']


class SprintPointCapacityTest(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(prefix='jext-uc82-')
        self.addCleanup(self.temp.cleanup)
        self.database = Path(self.temp.name) / 'workspace.sqlite'
        seed_database(self.database)
        with sqlite3.connect(self.database) as db:
            db.execute("UPDATE roles SET capability_ids=? WHERE id='role'", (json.dumps(CAPS),))
        env = patch.dict(os.environ, environment(self.database))
        env.start()
        self.addCleanup(env.stop)
        self.client = TestClient(create_app(), base_url='https://testserver', raise_server_exceptions=False)
        self.client.__enter__()
        self.addCleanup(self.client.__exit__, None, None, None)
        login = self.client.post('/api/session/sign-in', headers={'Origin': 'https://testserver'},
            json={'email': 'manager@example.test', 'password': PASSWORD, 'attemptId': 'uc82'})
        self.assertEqual(login.status_code, 200, login.text)
        self.headers = {'X-CSRF-Token': login.headers['X-CSRF-Token']}

    def capacity(self, value, revision=0, operation='capacity', headers=None):
        envelope = {'version': 1, 'operationKind': 'sprint.capacity',
            'scope': {'actorId': 'manager', 'workspaceId': 'w', 'projectId': 'p', 'sprintId': 'sprint'},
            'intent': {'pointCapacity': value},
            'expectedRevisions': [{'resourceType': 'sprint', 'resourceId': 'sprint', 'revision': revision}]}
        return self.client.put(f'{BASE}/sprint/point-capacity', json=envelope,
            headers={**(self.headers if headers is None else headers), 'Idempotency-Key': operation})

    def details(self):
        response = self.client.get(f'{BASE}/sprint/planning-details')
        self.assertEqual(response.status_code, 200, response.text)
        return response.json()

    def test_admitted_totals_cover_all_pages_excluding_proposed_and_removed(self):
        with sqlite3.connect(self.database) as db:
            for index in range(52):
                task = f'extra-{index:02}'
                points = None if index == 0 else 1
                db.execute("INSERT INTO tasks VALUES (?, 'story', ?, ?, '', '', ?, 'backlog', 0, 0, 'manager', 0, 0, NULL, 0)",
                           (task, task, task, points))
                db.execute("INSERT INTO sprint_tasks VALUES ('sprint', ?, 'story', '2026-11-01T00:00:00+00:00', NULL, 0)", (task,))
            db.execute("UPDATE tasks SET story_points=100 WHERE id='proposal-task'")
        details = self.details()
        self.assertEqual(details['summary']['admittedTaskPoints'],
            {'points': 56, 'unestimatedTaskCount': 1, 'complete': False})
        self.assertEqual(details['summary']['pointCapacity'], 30)
        controls = [x for x in details['controls'] if x['action'] == 'sprint_capacity']
        self.assertEqual({(x['field'], x['decision'], x['resourceRevision']) for x in controls},
                         {(None, 'allowed', 0), ('storyPointCapacity', 'allowed', 0)})

    def test_capacity_commit_replay_and_atomic_rollback_preserve_work(self):
        with sqlite3.connect(self.database) as db:
            db.execute("UPDATE sprints SET state='planned' WHERE id='sprint'")
            db.execute("UPDATE sprints SET state='active' WHERE id='sprint'")
            db.execute("INSERT INTO sprint_baselines VALUES ('baseline', 'sprint', '2026-11-01T00:00:00+00:00')")
            db.execute("INSERT INTO sprint_baseline_tasks VALUES ('baseline', 'task', 5, 'manager')")
            before_members = db.execute('SELECT * FROM sprint_tasks ORDER BY task_id').fetchall()
            before_baseline = db.execute('SELECT * FROM sprint_baseline_tasks').fetchall()
        controller = next(route.endpoint.__self__ for route in self.client.app.routes
                          if getattr(route, 'path', '').endswith('/point-capacity') and 'PUT' in route.methods)
        with patch.object(controller._authorization, 'evaluate', wraps=controller._authorization.evaluate) as authorize:
            response = self.capacity(0)
        self.assertTrue(any(call.args[1] == 'sprint_capacity' and call.kwargs['principal_id'] == 'manager'
                            and call.kwargs['resource_id'] == 'sprint' for call in authorize.call_args_list))
        self.assertEqual(response.status_code, 200, response.text)
        self.assertEqual(response.json(), {'kind': 'capacity', 'operationId': 'capacity', 'projectId': 'p',
            'sprintId': 'sprint', 'revision': 1, 'state': 'active', 'pointCapacity': 0})
        self.assertEqual(self.capacity(0).json(), response.json())
        with sqlite3.connect(self.database) as db:
            self.assertEqual(db.execute("SELECT story_point_capacity, revision FROM sprints WHERE id='sprint'").fetchone(), (0, 1))
            self.assertEqual(db.execute('SELECT * FROM sprint_tasks ORDER BY task_id').fetchall(), before_members)
            self.assertEqual(db.execute('SELECT * FROM sprint_baseline_tasks').fetchall(), before_baseline)
            self.assertEqual(db.execute('SELECT count(*) FROM operation_outcomes').fetchone()[0], 1)
            db.execute("CREATE TRIGGER fail_uc82_cue BEFORE INSERT ON workspace_invalidation_outbox BEGIN SELECT RAISE(ABORT, 'fail cue'); END")
        self.assertEqual(self.capacity(12, 1, 'rollback').status_code, 500)
        with sqlite3.connect(self.database) as db:
            self.assertEqual(db.execute("SELECT story_point_capacity, revision FROM sprints WHERE id='sprint'").fetchone(), (0, 1))
            self.assertEqual(db.execute('SELECT count(*) FROM operation_outcomes').fetchone()[0], 1)
            db.execute('DROP TRIGGER fail_uc82_cue')
        self.assertEqual(self.capacity(12, 1, 'after-rollback').status_code, 200)
        with sqlite3.connect(self.database) as db:
            db.execute("UPDATE sprints SET state='completed' WHERE id='sprint'")
        completed = self.capacity(13, 2, 'completed-capacity')
        self.assertEqual(completed.status_code, 200, completed.text)
        self.assertEqual((completed.json()['state'], completed.json()['pointCapacity']), ('completed', 13))

    def test_zero_capacity_does_not_block_admission_or_execution(self):
        with sqlite3.connect(self.database) as db:
            db.execute("UPDATE roles SET capability_ids=? WHERE id='role'", (json.dumps(CAPS + [
                'story_admit', 'proposal_plan_source', 'membership_recovery', 'task_execution',
                'proposed_work_read', 'proposal_work_read', 'proposal_eligibility_read', 'planning_work_read']),))
            db.execute("UPDATE sprints SET start_date='2020-01-01', end_date='2020-01-14' WHERE id='sprint'")
            db.execute("UPDATE tasks SET story_points=13 WHERE id='proposal-task'")
            db.execute("INSERT INTO project_workflow_rules VALUES ('p', ?, ?, 0)",
                (json.dumps(['backlog', 'in_progress']), json.dumps([{'from': 'backlog', 'to': 'in_progress'}])))
        self.assertEqual(self.capacity(0).status_code, 200)
        scope = {'actorId': 'manager', 'workspaceId': 'w', 'projectId': 'p', 'sprintId': 'sprint'}
        candidates = self.client.get(f'{BASE}/sprint/proposed-work')
        self.assertEqual(candidates.status_code, 200, candidates.text)
        proposed = next(item for item in candidates.json()['items'] if item['storyId'] == 'proposed')
        admission = {'version': 1, 'operationKind': 'story.membership.admit', 'scope': scope,
            'intent': {'storyId': 'proposed'}, 'expectedRevisions': proposed['story']['membershipRevisions']}
        admitted = self.client.post(f'{BASE}/sprint/story-admissions', json=admission,
            headers={**self.headers, 'Idempotency-Key': 'admit-over-capacity'})
        self.assertEqual(admitted.status_code, 200, admitted.text)
        self.assertIn('proposal-task', admitted.json()['taskIds'])
        self.assertEqual(self.details()['summary']['admittedTaskPoints'],
                         {'points': 18, 'unestimatedTaskCount': 0, 'complete': True})
        execution = {'version': 1, 'operationKind': 'task.execution', 'scope': {**scope, 'taskId': 'task'},
            'intent': {'workflowStatus': 'in_progress'}, 'expectedRevisions': [
                {'resourceType': 'task', 'resourceId': 'task', 'revision': 0},
                {'resourceType': 'project_workflow', 'resourceId': 'p', 'revision': 0}]}
        worked = self.client.post(f'{BASE}/sprint/tasks/task/execution', json=execution,
            headers={**self.headers, 'Idempotency-Key': 'execute-over-capacity'})
        self.assertEqual(worked.status_code, 200, worked.text)
        self.assertEqual(worked.json()['workflowStatus'], 'in_progress')
        with sqlite3.connect(self.database) as db:
            self.assertEqual(db.execute("SELECT story_point_capacity FROM sprints WHERE id='sprint'").fetchone(), (0,))
            self.assertEqual(db.execute("SELECT workflow_status FROM tasks WHERE id='task'").fetchone(), ('in_progress',))

    def test_cancelled_sprint_capacity_is_still_editable(self):
        with sqlite3.connect(self.database) as db:
            db.execute("UPDATE sprints SET state='cancelled' WHERE id='sprint'")
        result = self.capacity(17, operation='cancelled-capacity')
        self.assertEqual(result.status_code, 200, result.text)
        self.assertEqual((result.json()['state'], result.json()['pointCapacity']), ('cancelled', 17))

    def test_authority_csrf_revision_and_value_rechecked(self):
        self.assertEqual(self.capacity(5, headers={}, operation='no-csrf').status_code, 403)
        self.assertEqual(self.capacity(-1, operation='negative').status_code, 422)
        self.assertEqual(self.capacity(True, operation='boolean').status_code, 422)
        self.assertEqual(self.capacity(5, revision=1, operation='stale').status_code, 409)
        with sqlite3.connect(self.database) as db:
            db.execute("UPDATE roles SET capability_ids=? WHERE id='role'", (json.dumps([c for c in CAPS if c != 'sprint_capacity']),))
        controls = [c for c in self.details()['controls'] if c['action'] == 'sprint_capacity']
        self.assertTrue(all(c['decision'] == 'denied' for c in controls))
        self.assertEqual(self.capacity(5, operation='revoked').status_code, 403)
        with sqlite3.connect(self.database) as db:
            db.execute("UPDATE roles SET capability_ids=?, business_role='contributor' WHERE id='role'", (json.dumps(CAPS),))
        self.assertEqual(self.capacity(5, operation='not-manager').status_code, 403)
        with sqlite3.connect(self.database) as db:
            db.execute("UPDATE roles SET business_role='delivery_manager' WHERE id='role'")
            db.execute("INSERT INTO security_policies VALUES ('uc82-field', 'w', 'project', 'p', ?, 0)",
                       (json.dumps({'deniedFields': [{'action': 'sprint_capacity', 'field': 'storyPointCapacity'}]}),))
        controls = [c for c in self.details()['controls'] if c['action'] == 'sprint_capacity']
        self.assertEqual({c['field']: c['decision'] for c in controls}, {None: 'allowed', 'storyPointCapacity': 'denied'})
        self.assertEqual(self.capacity(5, operation='field-policy').status_code, 403)
        with sqlite3.connect(self.database) as db:
            db.execute("DELETE FROM security_policies WHERE id='uc82-field'")
            db.execute("DELETE FROM team_memberships WHERE account_id='manager'")
        self.assertNotEqual(self.capacity(5, operation='not-member').status_code, 200)
        with sqlite3.connect(self.database) as db:
            self.assertEqual(db.execute("SELECT story_point_capacity, revision FROM sprints WHERE id='sprint'").fetchone(), (30, 0))
            self.assertEqual(db.execute('SELECT count(*) FROM operation_outcomes').fetchone()[0], 0)


if __name__ == '__main__':
    unittest.main()
