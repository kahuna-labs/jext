"""UC-146 reporting through the real authenticated API and SQLite evidence."""
import base64
import json
import os
from pathlib import Path
import sqlite3
import tempfile
import unittest
from unittest.mock import patch

from argon2 import PasswordHasher
from fastapi.testclient import TestClient

from backend.app import create_app
from backend.config.runtime_contracts import SQLITE_MIGRATION_CHECKSUMS

ROOT = Path(__file__).resolve().parents[1]
CAPABILITIES = ["workspace_discover", "live_subscribe", "project_read", "team_read", "report_read", "report_export", "sprint_read", "sprint_history_read", "workspace_account_read", "delivery_work_read", "product_read"]
SELECTION: dict[str, object] = {"projectId": "project", "teamId": "team", "fieldFilters": {}, "dateRange": None, "sprintIds": [], "comparisonSprintIds": None, "cutoff": None}


def seed(path):
    with sqlite3.connect(path) as db:
        db.executescript((ROOT / "backend/persistence/sqlite_schema.sql").read_text())
        db.executescript((ROOT / "backend/persistence/sqlite_project_workflow_rules_schema.sql").read_text())
        db.executemany("INSERT INTO schema_migrations VALUES (?, ?)", SQLITE_MIGRATION_CHECKSUMS.items())
        db.execute("INSERT INTO accounts VALUES (?, ?, ?, ?, 1, 0)", ("actor", "Alice", "alice@example.test", PasswordHasher().hash("correct horse battery staple")))
        db.execute("INSERT INTO workspaces VALUES ('workspace', 'Workspace', 40, 0)")
        db.execute("INSERT INTO workspace_memberships VALUES ('workspace', 'actor', 1, 40)")
        db.execute("INSERT INTO products VALUES ('product', 'workspace', 'Product', '', '', 0, 0)")
        db.execute("INSERT INTO teams VALUES ('team', 'workspace', 'Team', 0)")
        db.execute("INSERT INTO team_memberships VALUES ('workspace', 'team', 'actor')")
        db.execute("INSERT INTO projects VALUES ('project', 'workspace', 'product', 'PROJ', 'Project', 0)")
        db.execute("INSERT INTO project_team_associations VALUES ('project', 'workspace', 'team')")
        db.execute("INSERT INTO roles VALUES (?, ?, ?, ?, ?, ?, ?, ?)", ("role", "workspace", "Manager", "delivery_manager", "workspace", "workspace", json.dumps(CAPABILITIES), 0))
        db.execute("INSERT INTO role_bindings VALUES ('workspace', 'role', 'account', 'actor', 'workspace', 'workspace')")
        db.execute("INSERT INTO initiatives VALUES ('initiative', 'product', 'Initiative', '', '', NULL, 0)")
        db.execute("INSERT INTO epics VALUES ('epic', 'product', 'initiative', 'project', 'EPIC', 'Epic', '', '', 'now', NULL, 0)")
        for suffix, start, end, points, current, status, percentage, done in (
            ('1', '2020-01-01', '2020-01-14', 5, 8, 'done', 100, 1),
            ('2', '2020-02-01', '2020-02-14', 3, 3, 'in_progress', 50, 0),
            ('3', '2020-03-01', '2020-03-14', 2, 2, 'backlog', 0, 0),
        ):
            story, task, sprint = 'story' + suffix, 'task' + suffix, 'sprint' + suffix
            db.execute("INSERT INTO stories VALUES (?, 'product', 'epic', 'project', NULL, ?, ?, '', '', '', 'now', NULL, 0, NULL, 0)", (story, story.upper(), 'Story ' + suffix))
            db.execute("INSERT INTO tasks VALUES (?, ?, ?, ?, '', '', ?, ?, ?, ?, 'actor', 0, 0, NULL, 0)", (task, story, task.upper(), 'Task ' + suffix, current, status, percentage, done))
            db.execute("INSERT INTO sprints VALUES (?, 'workspace', 'project', ?, '', ?, ?, 30, 'active', 0)", (sprint, 'Sprint ' + suffix, start, end))
            db.execute("INSERT INTO sprint_teams VALUES (?, 'team')", (sprint,))
            db.execute("INSERT INTO sprint_stories VALUES (?, ?, ?, NULL, 0)", (sprint, story, start + 'T00:00:00+00:00'))
            db.execute("INSERT INTO sprint_tasks VALUES (?, ?, ?, ?, NULL, 0)", (sprint, task, story, start + 'T00:00:00+00:00'))
            if suffix != '3':
                baseline = 'baseline' + suffix
                db.execute("INSERT INTO sprint_baselines VALUES (?, ?, ?)", (baseline, sprint, start + 'T00:00:00+00:00'))
                db.execute("INSERT INTO sprint_baseline_tasks VALUES (?, ?, ?, 'actor')", (baseline, task, points))
                db.execute("INSERT INTO sprint_lifecycle_events VALUES (?, ?, 'planned', 'active', 'actor', ?)", ('start' + suffix, sprint, start + 'T00:00:00+00:00'))
        db.execute("INSERT INTO task_execution_events VALUES ('progress1', 'sprint1', 'task1', 'backlog', 'in_progress', 0, 20, 0, 0, 'actor', '2020-01-02T00:00:00+00:00')")
        db.execute("INSERT INTO sprint_scope_events VALUES ('estimate1', 'sprint1', 'task_estimate_changed', 'story1', 'task1', 5, 8, 'actor', '2020-01-03T00:00:00+00:00')")
        db.execute("INSERT INTO task_execution_events VALUES ('done1', 'sprint1', 'task1', 'in_progress', 'done', 20, 100, 0, 1, 'actor', '2020-01-04T00:00:00+00:00')")
        db.execute("INSERT INTO task_execution_events VALUES ('progress2', 'sprint2', 'task2', 'backlog', 'in_progress', 0, 50, 0, 0, 'actor', '2020-02-02T00:00:00+00:00')")


class DeliveryReportingTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.path = str(Path(self.tmp.name) / 'test.sqlite3')
        seed(self.path)
        environment = {'JEXT_DATABASE_PATH': self.path, 'JEXT_TRUSTED_ORIGINS': 'https://testserver',
                       'JEXT_SESSION_COOKIE_NAME': 'session', 'JEXT_SESSION_CSRF_SECRET': base64.urlsafe_b64encode(b'a' * 32).rstrip(b'=').decode(),
                       'JEXT_SESSION_LIFETIME_SECONDS': '3600', 'JEXT_RECOVERY_LIFETIME_SECONDS': '3600',
                       'JEXT_ALLOCATION_CHOICES_PATH': '/api/workspaces/{workspace_id}/allocation-choices'}
        self.env = patch.dict(os.environ, environment)
        self.env.start()
        self.addCleanup(self.env.stop)
        self.client = TestClient(create_app(), base_url='https://testserver')
        self.client.__enter__()
        self.addCleanup(self.client.__exit__, None, None, None)
        login = self.client.post('/api/session/sign-in', headers={'Origin': 'https://testserver'}, json={'email': 'alice@example.test', 'password': 'correct horse battery staple', 'attemptId': 'attempt'})
        self.assertEqual(login.status_code, 200, login.text)
        self.headers = {'X-CSRF-Token': login.headers['X-CSRF-Token']}

    def query(self, selection=SELECTION, status=200):
        response = self.client.post('/api/workspaces/workspace/reports/delivery/query', headers=self.headers, json=selection)
        self.assertEqual(response.status_code, status, response.text)
        return response.json()

    def test_comparison_historical_cutoffs_and_missing_evidence(self):
        comparison = {**SELECTION, 'sprintIds': ['sprint1', 'sprint2'], 'comparisonSprintIds': ['sprint1', 'sprint2']}
        report = self.query(comparison)
        self.assertEqual(report['sprintIds'], ['sprint1', 'sprint2'])
        self.assertEqual([s['value'] for s in report['metrics']['commitment']['samples']], [5, 3])
        self.assertEqual(report['comparisonValues']['commitment']['difference'], -2)
        self.assertEqual(report['comparisonValues']['completed']['firstValue'], 8)
        self.assertEqual(report['comparisonValues']['completed']['secondValue'], 0)
        self.assertEqual([s['value'] for s in report['metrics']['taskCompletion']['samples']], [100, 50])
        narrowed = self.query({**SELECTION, 'dateRange': {'startUtcDate': '2020-02-01', 'endUtcDate': '2020-02-14'}})
        self.assertEqual(narrowed['sprintIds'], ['sprint2'])
        historical = self.query({**SELECTION, 'sprintIds': ['sprint1'], 'cutoff': {'kind': 'recordedEvent', 'eventId': 'estimate1'}})
        self.assertEqual(historical['metrics']['commitment']['value'], 5)
        self.assertEqual(historical['metrics']['completed']['samples'][-1]['value'], 0)
        self.assertFalse(historical['metrics']['taskCompletion']['available'])
        partial = self.query({**comparison, 'cutoff': {'kind': 'utcTime', 'utcTime': '2020-01-03T00:00:00Z'}})['comparisonValues']['commitment']
        self.assertEqual(partial['firstValue'], 5)
        self.assertIsNone(partial['secondValue'])
        self.assertIsNone(partial['difference'])
        self.assertNotIn('done1', [e['eventId'] for e in historical['recordedEvents']])
        by_time = self.query({**SELECTION, 'sprintIds': ['sprint1'], 'cutoff': {'kind': 'utcTime', 'utcTime': '2020-01-03T00:00:00Z'}})
        self.assertEqual(by_time['metrics']['completed']['samples'], historical['metrics']['completed']['samples'])
        missing = self.query({**SELECTION, 'sprintIds': ['sprint3']})
        self.assertFalse(missing['metrics']['commitment']['available'])
        self.assertIsNone(missing['metrics']['commitment']['value'])
        self.query({**SELECTION, 'sprintIds': ['sprint1'], 'cutoff': {'kind': 'recordedEvent', 'eventId': 'progress2'}}, 422)
        # Current completion weights Tasks equally, independently of their estimates.
        with sqlite3.connect(self.path) as db:
            db.execute("INSERT INTO tasks VALUES ('task4', 'story1', 'TASK4', 'Task 4', '', '', 1, 'in_progress', 0, 0, 'actor', 0, 0, NULL, 0)")
            db.execute("INSERT INTO sprint_tasks VALUES ('sprint1', 'task4', 'story1', '2020-01-05T00:00:00+00:00', NULL, 0)")
            db.execute("INSERT INTO sprint_scope_events VALUES ('admit4', 'sprint1', 'task_admitted', 'story1', 'task4', NULL, 1, 'actor', '2020-01-05T00:00:00+00:00')")
            db.execute("INSERT INTO task_execution_events VALUES ('progress4', 'sprint1', 'task4', 'backlog', 'in_progress', 0, 0, 0, 0, 'actor', '2020-01-06T00:00:00+00:00')")
        live = self.query({**SELECTION, 'sprintIds': ['sprint1']})['metrics']['taskCompletion']['samples'][0]
        self.assertEqual((live['value'], live['doneCount'], live['totalCount']), (50, 1, 2))
        completion = self.query({**SELECTION, 'sprintIds': ['sprint1'], 'contributor': {'kind': 'taskCompletion', 'metric': 'taskCompletion', 'sprintId': 'sprint1'}})
        self.assertEqual({item['id'] for item in completion['contributors']}, {'task1', 'task4'})

    def test_contributor_constraints_and_disclosure(self):
        selection = {**SELECTION, 'sprintIds': ['sprint1']}
        report = self.query(selection)
        commitment = {'kind': 'commitment', 'metric': 'commitment', 'sprintId': 'sprint1', 'value': 5}
        contributors = self.query({**selection, 'contributor': commitment})
        self.assertEqual(contributors['contributorSelection'], commitment)
        self.assertEqual([(x['id'], x['label'], x['points']) for x in contributors['contributors']], [('task1', 'Task 1', 5)])
        self.assertTrue(contributors['contributorComplete'])
        self.assertEqual(contributors['contributors'][0]['context'], {'kind': 'delivery', 'projectId': 'project', 'sprintId': 'sprint1'})
        point = next(s for s in report['metrics']['burnup']['samples'] if s['value'] == 8)
        result = self.query({**selection, 'contributor': {'kind': 'point', 'metric': 'burnup', 'sprintId': 'sprint1', 'utcTime': point['utcTime'], 'value': point['value']}})
        self.assertEqual([x['id'] for x in result['contributors']], ['task1'])
        bucket = next(s for s in report['metrics']['throughput']['samples'] if s['grouping'] == 'daily' and s['value'] == 1)
        result = self.query({**selection, 'contributor': {'kind': 'throughputBucket', 'metric': 'throughput', 'sprintId': 'sprint1', 'startUtcTime': bucket['startUtcTime'], 'endUtcTime': bucket['endUtcTime'], 'value': 1}})
        self.assertEqual([x['id'] for x in result['contributors']], ['task1'])
        self.query({**selection, 'contributor': {**commitment, 'value': 999}}, 409)
        with sqlite3.connect(self.path) as db:
            db.execute("INSERT INTO security_policies VALUES (?, ?, ?, ?, ?, ?)", ('policy', 'workspace', 'project', 'project', json.dumps({'deniedFields': [{'action': 'delivery_work_read', 'field': 'title'}, {'action': 'product_read', 'field': 'title'}]}), 0))
        disclosed = self.query({**selection, 'contributor': commitment})
        self.assertNotIn('label', disclosed['contributors'][0])
        with sqlite3.connect(self.path) as db:
            db.execute("UPDATE roles SET capability_ids=?, revision=revision+1 WHERE id='role'", (json.dumps([c for c in CAPABILITIES if c != 'sprint_history_read']),))
        denied_history = self.query(selection)
        self.assertFalse(denied_history['metrics']['commitment']['available'])
        self.assertEqual(denied_history['recordedEvents'], [])
        self.query({**selection, 'cutoff': {'kind': 'recordedEvent', 'eventId': 'estimate1'}}, 422)
        with sqlite3.connect(self.path) as db:
            db.execute("UPDATE roles SET capability_ids=?, revision=revision+1 WHERE id='role'", (json.dumps([c for c in CAPABILITIES if c != 'report_read']),))
        self.query(selection, 403)


if __name__ == '__main__':
    unittest.main()
