"""UC-145: authenticated export reauthorizes and recomputes recorded delivery."""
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
CAPABILITIES = ["workspace_discover", "live_subscribe", "project_read", "team_read", "report_read", "report_export",
                "sprint_read", "sprint_history_read", "workspace_account_read", "delivery_work_read", "product_read"]
SELECTION: dict[str, object] = {"projectId": "project", "teamId": "team", "fieldFilters": {}, "dateRange": None,
             "sprintIds": ["sprint"], "comparisonSprintIds": None, "cutoff": None}


def seed(path):
    with sqlite3.connect(path) as db:
        db.executescript((ROOT / "backend/persistence/sqlite_schema.sql").read_text())
        db.executescript((ROOT / "backend/persistence/sqlite_project_workflow_rules_schema.sql").read_text())
        db.executemany("INSERT INTO schema_migrations VALUES (?, ?)", SQLITE_MIGRATION_CHECKSUMS.items())
        db.execute("INSERT INTO accounts VALUES (?, ?, ?, ?, 1, 0)",
                   ("actor", "Alice", "alice@example.test", PasswordHasher().hash("correct horse battery staple")))
        db.execute("INSERT INTO workspaces VALUES ('workspace', 'Workspace', 40, 0)")
        db.execute("INSERT INTO workspace_memberships VALUES ('workspace', 'actor', 1, 40)")
        db.execute("INSERT INTO products VALUES ('product', 'workspace', 'Product', '', '', 0, 0)")
        db.execute("INSERT INTO teams VALUES ('team', 'workspace', 'Team', 2)")
        db.execute("INSERT INTO team_memberships VALUES ('workspace', 'team', 'actor')")
        db.execute("INSERT INTO projects VALUES ('project', 'workspace', 'product', 'PROJ', 'Project', 4)")
        db.execute("INSERT INTO project_team_associations VALUES ('project', 'workspace', 'team')")
        db.execute("INSERT INTO roles VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
                   ("role", "workspace", "Manager", "delivery_manager", "workspace", "workspace", json.dumps(CAPABILITIES), 0))
        db.execute("INSERT INTO role_bindings VALUES ('workspace', 'role', 'account', 'actor', 'workspace', 'workspace')")
        db.execute("INSERT INTO initiatives VALUES ('initiative', 'product', 'Initiative', '', '', NULL, 0)")
        db.execute("INSERT INTO epics VALUES ('epic', 'product', 'initiative', 'project', 'EPIC', 'Epic', '', '', 'now', NULL, 0)")
        db.execute("INSERT INTO stories VALUES ('story', 'product', 'epic', 'project', NULL, 'STORY', 'Story', '', '', '', 'now', NULL, 0, NULL, 0)")
        db.execute("INSERT INTO tasks VALUES ('task', 'story', 'TASK', 'Task', '', '', 8, 'in_progress', 20, 0, 'actor', 0, 0, NULL, 0)")
        db.execute("INSERT INTO sprints VALUES ('sprint', 'workspace', 'project', 'Sprint', '', '2020-01-01', '2020-01-14', 30, 'active', 3)")
        db.execute("INSERT INTO sprint_teams VALUES ('sprint', 'team')")
        db.execute("INSERT INTO sprint_stories VALUES ('sprint', 'story', '2020-01-01T00:00:00+00:00', NULL, 0)")
        db.execute("INSERT INTO sprint_tasks VALUES ('sprint', 'task', 'story', '2020-01-01T00:00:00+00:00', NULL, 0)")
        db.execute("INSERT INTO sprint_baselines VALUES ('baseline', 'sprint', '2020-01-01T00:00:00+00:00')")
        db.execute("INSERT INTO sprint_baseline_tasks VALUES ('baseline', 'task', 5, 'actor')")
        db.execute("INSERT INTO sprint_lifecycle_events VALUES ('start', 'sprint', 'planned', 'active', 'actor', '2020-01-01T00:00:00+00:00')")
        db.execute("INSERT INTO task_execution_events VALUES ('progress', 'sprint', 'task', 'backlog', 'in_progress', 0, 20, 0, 0, 'actor', '2020-01-02T00:00:00+00:00')")


class DeliveryReportExportTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.path = str(Path(self.tmp.name) / "test.sqlite3")
        seed(self.path)
        secret = base64.urlsafe_b64encode(b"a" * 32).rstrip(b"=").decode()
        environment = {"JEXT_DATABASE_PATH": self.path, "JEXT_TRUSTED_ORIGINS": "https://testserver",
                       "JEXT_SESSION_COOKIE_NAME": "session", "JEXT_SESSION_CSRF_SECRET": secret,
                       "JEXT_SESSION_LIFETIME_SECONDS": "3600", "JEXT_RECOVERY_LIFETIME_SECONDS": "3600",
                       "JEXT_ALLOCATION_CHOICES_PATH": "/api/workspaces/{workspace_id}/allocation-choices"}
        self.env = patch.dict(os.environ, environment)
        self.env.start()
        self.addCleanup(self.env.stop)
        self.client = TestClient(create_app(), base_url="https://testserver")
        self.client.__enter__()
        self.addCleanup(self.client.__exit__, None, None, None)
        login = self.client.post("/api/session/sign-in", headers={"Origin": "https://testserver"},
                                 json={"email": "alice@example.test", "password": "correct horse battery staple", "attemptId": "attempt"})
        self.assertEqual(login.status_code, 200, login.text)
        self.headers = {"X-CSRF-Token": login.headers["X-CSRF-Token"]}

    def report(self, operation, selection=SELECTION):
        return self.client.post(f"/api/workspaces/workspace/reports/delivery/{operation}",
                                headers=self.headers, json=selection)

    def test_export_rechecks_identity_and_report_decisions_at_registered_controller(self):
        route = next(route for route in self.client.app.routes
                     if getattr(route, "path", "") == "/api/workspaces/{workspace_id}/reports/delivery/export")
        controller = route.endpoint.__self__
        identity = controller._protected_request._identity
        with patch.object(identity, "resolveSession", wraps=identity.resolveSession) as resolve, \
             patch.object(controller._authorization, "evaluate", wraps=controller._authorization.evaluate) as decide:
            artifact = self.report("export")
            self.assertEqual(artifact.status_code, 200, artifact.text)
            self.assertTrue(resolve.called)
            for action in ("report_read", "report_export", "sprint_history_read"):
                self.assertTrue(any(len(call.args) > 1 and call.args[1] == action and
                                    call.kwargs.get("principal_id") == "actor" for call in decide.call_args_list), action)
            self.assertEqual(artifact.json()["selection"]["projectId"], "project")

    def test_export_recomputes_and_independently_rechecks_authority(self):
        response = self.report("query")
        self.assertEqual(response.status_code, 200, response.text)
        report = response.json()
        self.assertEqual(report["exportDecision"]["access"]["decision"], "allowed")
        self.assertEqual(report["exportDecision"]["selection"], report["selection"])
        self.assertEqual(report["currentRevisionBasis"]["revisions"], {"project:project": 4})
        self.assertEqual(report["exportDecision"]["revisionBasis"], report["currentRevisionBasis"]["revisions"])
        self.assertEqual(report["metrics"]["commitment"]["value"], 5)
        self.assertEqual(report["metrics"]["taskCompletion"]["value"], 20)
        with sqlite3.connect(self.path) as db:
            db.execute("UPDATE tasks SET completion_percentage=60, revision=revision+1 WHERE id='task'")
        artifact = self.report("export")
        self.assertEqual(artifact.status_code, 200, artifact.text)
        self.assertEqual(artifact.headers["content-type"], "application/json")
        self.assertEqual(artifact.headers["content-disposition"], 'attachment; filename="delivery-report.json"')
        exported = artifact.json()
        self.assertEqual(exported["selection"], report["selection"])
        self.assertEqual(exported["metrics"]["commitment"]["value"], 5)
        self.assertEqual(exported["metrics"]["taskCompletion"]["value"], 60)
        with sqlite3.connect(self.path) as db:
            db.execute("UPDATE roles SET capability_ids=?, revision=revision+1 WHERE id='role'",
                       (json.dumps([c for c in CAPABILITIES if c != "report_export"]),))
        readable = self.report("query")
        self.assertEqual(readable.status_code, 200, readable.text)
        self.assertEqual(readable.json()["exportDecision"]["access"]["decision"], "denied")
        denied = self.report("export")
        self.assertEqual(denied.status_code, 403, denied.text)
        self.assertNotIn("attachment", denied.headers.get("content-disposition", ""))
        self.assertEqual(self.client.post("/api/workspaces/workspace/reports/delivery/export", json=SELECTION).status_code, 403)

    def test_export_preserves_cutoff_and_missing_disclosure(self):
        historical = {**SELECTION, "cutoff": {"kind": "utcTime", "utcTime": "2020-01-01T12:00:00Z"}}
        artifact = self.report("export", historical)
        self.assertEqual(artifact.status_code, 200, artifact.text)
        self.assertEqual(artifact.json()["selection"]["cutoff"], historical["cutoff"])
        self.assertEqual(artifact.json()["metrics"]["commitment"]["value"], 5)
        self.assertFalse(artifact.json()["metrics"]["taskCompletion"]["available"])
        with sqlite3.connect(self.path) as db:
            db.execute("UPDATE roles SET capability_ids=?, revision=revision+1 WHERE id='role'",
                       (json.dumps([c for c in CAPABILITIES if c != "sprint_history_read"]),))
        artifact = self.report("export")
        self.assertEqual(artifact.status_code, 200, artifact.text)
        commitment = artifact.json()["metrics"]["commitment"]
        self.assertFalse(commitment["available"])
        self.assertIsNone(commitment["value"])
        with sqlite3.connect(self.path) as db:
            db.execute("UPDATE roles SET capability_ids=?, revision=revision+1 WHERE id='role'",
                       (json.dumps([c for c in CAPABILITIES if c != "report_read"]),))
        self.assertEqual(self.report("export").status_code, 403)

    def test_workspace_selection_requires_export_for_each_readable_project(self):
        with sqlite3.connect(self.path) as db:
            db.execute("INSERT INTO projects VALUES ('project2', 'workspace', 'product', 'P2', 'Project 2', 9)")
            db.execute("INSERT INTO project_team_associations VALUES ('project2', 'workspace', 'team')")
            db.execute("INSERT INTO sprints VALUES ('sprint2', 'workspace', 'project2', 'Sprint 2', '', '2020-01-03', '2020-01-14', 30, 'active', 0)")
            db.execute("INSERT INTO sprint_teams VALUES ('sprint2', 'team')")
            db.execute("INSERT INTO security_policies VALUES (?, ?, ?, ?, ?, ?)",
                       ("policy", "workspace", "project", "project2", json.dumps({"deniedCapabilities": ["report_export"]}), 0))
        selection = {**SELECTION, "projectId": None, "teamId": None, "sprintIds": []}
        report = self.report("query", selection)
        self.assertEqual(report.status_code, 200, report.text)
        self.assertEqual(report.json()["exportDecision"]["access"]["decision"], "denied")
        self.assertEqual(report.json()["currentRevisionBasis"]["revisions"], {"project:project": 4, "project:project2": 9})
        self.assertEqual(self.report("export", selection).status_code, 403)
        historical = {**selection, "cutoff": {"kind": "recordedEvent", "eventId": "progress"}}
        report = self.report("query", historical)
        self.assertEqual(report.status_code, 200, report.text)
        self.assertEqual(report.json()["exportDecision"]["access"]["decision"], "denied")
        self.assertEqual(self.report("export", historical).status_code, 403)


if __name__ == "__main__":
    unittest.main()
