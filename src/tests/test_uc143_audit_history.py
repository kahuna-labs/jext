"""UC-143: authenticated audit history and independently authorized export."""
from __future__ import annotations

import base64
import csv
import io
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
PASSWORD = "correct horse battery staple"
CAPABILITIES = ["workspace_discover", "audit_read", "audit_export", "live_subscribe"]
AUDIT = "/api/workspaces/workspace/administration/audit-events"


def seed(path: str | Path) -> None:
    with sqlite3.connect(path) as db:
        db.executescript((ROOT / "backend/persistence/sqlite_schema.sql").read_text())
        db.executescript((ROOT / "backend/persistence/sqlite_project_workflow_rules_schema.sql").read_text())
        db.executemany("INSERT INTO schema_migrations VALUES (?, ?)", SQLITE_MIGRATION_CHECKSUMS.items())
        db.execute("INSERT INTO accounts VALUES (?, ?, ?, ?, 1, 0)",
                   ("actor", "Alice", "alice@example.test", PasswordHasher().hash(PASSWORD)))
        db.execute("INSERT INTO accounts VALUES ('other', 'Other', 'other@example.test', 'unused', 1, 0)")
        db.execute("INSERT INTO accounts VALUES (?, ?, ?, ?, 1, 0)",
                   ("admin", "Admin", "admin@example.test", PasswordHasher().hash(PASSWORD)))
        db.execute("INSERT INTO workspaces VALUES ('workspace', 'Workspace', 40, 0)")
        db.execute("INSERT INTO workspaces VALUES ('other-workspace', 'Other workspace', 40, 0)")
        db.execute("INSERT INTO workspace_memberships VALUES ('workspace', 'actor', 1, 40)")
        db.execute("INSERT INTO workspace_memberships VALUES ('workspace', 'other', 1, 40)")
        db.execute("INSERT INTO workspace_memberships VALUES ('workspace', 'admin', 1, 40)")
        db.execute("INSERT INTO roles VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
                   ("role", "workspace", "Viewer", "viewer", "workspace", "workspace", json.dumps(CAPABILITIES), 0))
        db.execute("INSERT INTO role_bindings VALUES ('workspace', 'role', 'account', 'actor', 'workspace', 'workspace')")
        db.execute("INSERT INTO roles VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
                   ("admin-role", "workspace", "Administrator", "workspace_administrator", "workspace", "workspace",
                    json.dumps(["account_deactivate"]), 0))
        db.execute("INSERT INTO role_bindings VALUES ('workspace', 'admin-role', 'account', 'admin', 'workspace', 'workspace')")
        rows: list[tuple[str, str, str, str, str, str, str, str | None, str]] = []
        for i in range(61):
            rows.append((f"event-{i:03}", "other" if i < 4 else "actor", "team_edit" if i < 55 else "account_deactivate",
                         "team" if i < 55 else "account", json.dumps({"workspaceId": "workspace", "resourceId": "team"}),
                         "success", json.dumps({"name": 'A "quoted", value'}), "recorded reason",
                         "2026-01-01T00:00:00+00:00"))
        rows.append(("foreign-event", "actor", "team_edit", "team", json.dumps({"workspaceId": "other-workspace"}),
                     "success", "{}", None, "2027-01-01T00:00:00+00:00"))
        db.executemany("INSERT INTO security_audit_events VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)", rows)


def environment(path: str | Path, origin: str = "https://testserver") -> dict[str, str]:
    return {"JEXT_DATABASE_PATH": str(path), "JEXT_TRUSTED_ORIGINS": origin,
            "JEXT_SESSION_COOKIE_NAME": "session",
            "JEXT_SESSION_CSRF_SECRET": base64.urlsafe_b64encode(b"a" * 32).rstrip(b"=").decode(),
            "JEXT_SESSION_LIFETIME_SECONDS": "3600", "JEXT_RECOVERY_LIFETIME_SECONDS": "3600",
            "JEXT_ALLOCATION_CHOICES_PATH": "/api/workspaces/{workspace_id}/allocation-choices"}


class AuditHistoryTest(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory(prefix="jext-uc143-")
        self.addCleanup(self.tmp.cleanup)
        self.path = Path(self.tmp.name) / "test.sqlite3"
        seed(self.path)
        self.env = patch.dict(os.environ, environment(self.path))
        self.env.start()
        self.addCleanup(self.env.stop)
        self.client = TestClient(create_app(), base_url="https://testserver")
        self.client.__enter__()
        self.addCleanup(self.client.__exit__, None, None, None)
        login = self.client.post("/api/session/sign-in", headers={"Origin": "https://testserver"},
                                 json={"email": "alice@example.test", "password": PASSWORD, "attemptId": "attempt"})
        self.assertEqual(login.status_code, 200, login.text)

    def set_capabilities(self, capabilities: list[str]) -> None:
        with sqlite3.connect(self.path) as db:
            db.execute("UPDATE roles SET capability_ids=?, revision=revision+1 WHERE id='role'", (json.dumps(capabilities),))

    def set_policy(self, settings: dict) -> None:
        with sqlite3.connect(self.path) as db:
            db.execute("INSERT OR REPLACE INTO security_policies VALUES (?, ?, ?, ?, ?, ?)",
                       ("policy", "workspace", "workspace", "workspace", json.dumps(settings), 0))

    def test_audit_read_and_export_use_current_identity_and_distinct_decisions(self) -> None:
        route = next(route for route in self.client.app.routes
                     if getattr(route, "path", "") == "/api/workspaces/{workspace_id}/administration/audit-events")
        controller = route.endpoint.__self__
        identity = controller._protected_request._identity
        with patch.object(identity, "resolveSession", wraps=identity.resolveSession) as resolve, \
             patch.object(controller._authorization, "evaluate", wraps=controller._authorization.evaluate) as decide:
            response = self.client.get(AUDIT, params={"actorId": "other"})
            self.assertEqual(response.status_code, 200, response.text)
            self.assertTrue(resolve.called)
            self.assertTrue(any(len(call.args) > 1 and call.args[1] == "audit_read" and
                                call.kwargs.get("field") == "actorId" and call.kwargs.get("principal_id") == "actor"
                                for call in decide.call_args_list))
            resolve.reset_mock()
            decide.reset_mock()
            artifact = self.client.get(AUDIT + "/export")
            self.assertEqual(artifact.status_code, 200, artifact.text)
            self.assertTrue(resolve.called)
            self.assertTrue(any(len(call.args) > 1 and call.args[1] == "audit_export" and
                                call.kwargs.get("principal_id") == "actor" for call in decide.call_args_list))

    def test_navigation_pages_filters_details_and_full_csv(self) -> None:
        self.set_capabilities(["workspace_discover", "audit_read"])
        discovery = self.client.get("/api/workspaces/workspace/discovery")
        self.assertEqual(discovery.status_code, 200, discovery.text)
        administration = next(p for p in discovery.json()["perspectives"] if p["perspective"] == "Administration")
        self.assertEqual(administration["decision"], "allowed")
        self.set_capabilities(CAPABILITIES)
        first = self.client.get(AUDIT)
        self.assertEqual(first.status_code, 200, first.text)
        page = first.json()
        self.assertEqual(page["origin"], {"actorId": "actor", "workspaceId": "workspace"})
        self.assertEqual(len(page["events"]), 50)
        self.assertEqual([event["id"] for event in page["events"]], [f"event-{i:03}" for i in range(60, 10, -1)])
        self.assertEqual(page["events"][0]["reason"], "recorded reason")
        self.assertEqual(page["events"][0]["changedValues"], {"name": 'A "quoted", value'})
        continuation = page["continuation"]
        self.assertTrue(continuation)
        second = self.client.get(AUDIT, params={"continuation": continuation})
        self.assertEqual(second.status_code, 200, second.text)
        self.assertEqual(second.json()["requestedContinuation"], continuation)
        self.assertEqual([event["id"] for event in second.json()["events"]], [f"event-{i:03}" for i in range(10, -1, -1)])
        self.assertIsNone(second.json()["continuation"])
        self.assertEqual(self.client.get(AUDIT, params={"continuation": continuation, "action": "team_edit"}).status_code, 422)
        self.assertEqual(self.client.get(AUDIT, params=[("action", "a"), ("action", "b")]).status_code, 422)
        self.assertEqual(self.client.get(AUDIT, params={"unknown": "x"}).status_code, 422)
        filtered = self.client.get(AUDIT, params={"actorId": "other", "action": "team_edit", "resource": "team"})
        self.assertEqual(filtered.status_code, 200, filtered.text)
        self.assertEqual([e["id"] for e in filtered.json()["events"]], ["event-003", "event-002", "event-001", "event-000"])
        self.assertEqual(self.client.get(AUDIT, params={"action": "TEAM_EDIT"}).json()["events"], [])
        export = self.client.get(AUDIT + "/export", params={"action": "team_edit"})
        self.assertEqual(export.status_code, 200, export.text)
        self.assertEqual(export.headers["content-type"], "text/csv; charset=utf-8")
        self.assertEqual(export.headers["content-disposition"], 'attachment; filename="audit-events.csv"')
        exported = list(csv.DictReader(io.StringIO(export.text)))
        self.assertEqual([row["id"] for row in exported], [f"event-{i:03}" for i in range(54, -1, -1)])
        self.assertEqual(json.loads(exported[0]["changed_values"]), {"name": 'A "quoted", value'})
        with sqlite3.connect(self.path) as db:
            self.assertEqual(db.execute("SELECT count(*) FROM security_audit_events").fetchone()[0], 62)
        self.assertIn(self.client.get("/api/workspaces/other-workspace/administration/audit-events").status_code, (401, 403))

    def test_disclosure_and_independent_export_are_rechecked(self) -> None:
        self.set_policy({"deniedFields": [{"action": "audit_read", "field": "actorId"},
                                           {"action": "audit_export", "field": "changedValues"}]})
        page = self.client.get(AUDIT)
        self.assertEqual(page.status_code, 200, page.text)
        self.assertNotIn("actorId", page.json()["events"][0])
        self.assertEqual(self.client.get(AUDIT, params={"actorId": "actor"}).status_code, 403)
        artifact = self.client.get(AUDIT + "/export")
        self.assertEqual(artifact.status_code, 200, artifact.text)
        self.assertNotIn("changed_values", next(csv.reader(io.StringIO(artifact.text))))
        self.set_capabilities(["workspace_discover", "audit_read"])
        self.assertEqual(self.client.get(AUDIT).status_code, 200)
        self.assertEqual(self.client.get(AUDIT + "/export").status_code, 403)
        self.set_capabilities(["workspace_discover", "audit_export"])
        self.assertEqual(self.client.get(AUDIT).status_code, 403)
        self.assertEqual(self.client.get(AUDIT + "/export").status_code, 200)
        discovery = self.client.get("/api/workspaces/workspace/discovery").json()
        self.assertEqual(next(p for p in discovery["perspectives"] if p["perspective"] == "Administration")["decision"], "allowed")
        self.set_policy({"unknownRestriction": True})
        self.assertEqual(self.client.get(AUDIT + "/export").status_code, 503)
        self.set_capabilities(["workspace_discover", "audit_read"])
        self.assertEqual(self.client.get(AUDIT).status_code, 503)


if __name__ == "__main__":
    unittest.main()
