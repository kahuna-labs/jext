"""UC-158 against the registered FastAPI routes and a real SQLite database."""
from __future__ import annotations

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
from httpx import Response

from backend.app import create_app
from backend.config.runtime_contracts import SQLITE_MIGRATION_CHECKSUMS

ROOT = Path(__file__).resolve().parents[1]
ORIGIN = "https://testserver"
PASSWORD = "test password"
SECURITY_CAPS = ["workspace_discover", "workspace_account_read", "security_catalog_read",
                 "security_candidates", "security_inspect", "security_simulate"]


class SecurityInspectionTest(unittest.TestCase):
    def setUp(self) -> None:
        self.temp = tempfile.TemporaryDirectory(prefix="jext-uc158-")
        self.addCleanup(self.temp.cleanup)
        self.database = Path(self.temp.name) / "test.sqlite3"
        with sqlite3.connect(self.database) as db:
            for name in ("sqlite_schema.sql", "sqlite_project_workflow_rules_schema.sql"):
                db.executescript((ROOT / "backend/persistence" / name).read_text())
            db.executemany("INSERT INTO schema_migrations VALUES (?, ?)", SQLITE_MIGRATION_CHECKSUMS.items())
            db.execute("INSERT INTO workspaces VALUES ('w', 'Workspace', 40, 0)")
            password = PasswordHasher().hash(PASSWORD)
            for account in ("admin", "project_admin", "target", "outsider"):
                db.execute("INSERT INTO accounts VALUES (?, ?, ?, ?, 1, 0)",
                           (account, account, f"{account}@example.test", password))
                db.execute("INSERT INTO workspace_memberships VALUES ('w', ?, 1, NULL)", (account,))
            db.execute("INSERT INTO products VALUES ('product', 'w', 'Product', '', '', 0, 0)")
            db.executemany("INSERT INTO teams VALUES (?, 'w', ?, 0)", [("team", "Team"), ("other_team", "Other team")])
            db.executemany("INSERT INTO projects VALUES (?, 'w', 'product', ?, ?, 0)",
                           [("project", "PROJ", "Project"), ("other_project", "OTHER", "Other project")])
            db.executemany("INSERT INTO project_team_associations VALUES (?, 'w', ?)",
                           [("project", "team"), ("other_project", "other_team")])
            db.executemany("INSERT INTO team_memberships VALUES ('w', 'team', ?)",
                           [("project_admin",), ("target",)])
            roles = [
                ("admin_role", "workspace_administrator", SECURITY_CAPS + ["administration_project_read"]),
                ("project_role", "project_administrator", SECURITY_CAPS + ["project_read", "task_recipient_account_read"]),
                ("target_role", "contributor", ["workspace_discover", "project_read"]),
                ("outsider_role", "contributor", ["workspace_discover"]),
            ]
            for role, responsibility, capabilities in roles:
                db.execute("INSERT INTO roles VALUES (?, 'w', ?, ?, 'workspace', 'w', ?, 0)",
                           (role, role, responsibility, json.dumps(capabilities)))
            for role, account, kind, scope_id in [
                ("admin_role", "admin", "workspace", "w"),
                ("project_role", "project_admin", "project", "project"),
                ("target_role", "target", "workspace", "w"),
                ("outsider_role", "outsider", "workspace", "w"),
            ]:
                db.execute("INSERT INTO role_bindings VALUES ('w', ?, 'account', ?, ?, ?)",
                           (role, account, kind, scope_id))
        env = {
            "JEXT_DATABASE_PATH": str(self.database), "JEXT_TRUSTED_ORIGINS": ORIGIN,
            "JEXT_SESSION_COOKIE_NAME": "jext_session", "JEXT_SESSION_LIFETIME_SECONDS": "3600",
            "JEXT_RECOVERY_LIFETIME_SECONDS": "3600",
            "JEXT_SESSION_CSRF_SECRET": base64.urlsafe_b64encode(b"s" * 32).decode().rstrip("="),
            "JEXT_ALLOCATION_CHOICES_PATH": "/api/workspaces/{workspace_id}/allocation-choices",
        }
        environment = patch.dict(os.environ, env)
        environment.start()
        self.addCleanup(environment.stop)
        self.app = create_app()

    def login(self, account: str) -> tuple[TestClient, str]:
        client = TestClient(self.app, base_url=ORIGIN)
        client.__enter__()
        self.addCleanup(client.__exit__, None, None, None)
        response = client.post("/api/session/sign-in", headers={"Origin": ORIGIN},
                               json={"email": f"{account}@example.test", "password": PASSWORD,
                                     "attemptId": f"{account}-attempt"})
        self.assertEqual(response.status_code, 200, response.text)
        return client, response.headers["X-CSRF-Token"]

    def candidates(self, client: TestClient, mode: str, selection: dict) -> Response:
        query = {"mode": mode}
        for key, value in selection.items():
            query[key + "Null" if value is None else key] = "1" if value is None else value
        return client.get("/api/workspaces/w/security/inspection-candidates", params=query)

    def inspect(self, client: TestClient, csrf: str, mode: str, selection: dict) -> Response:
        return client.post("/api/workspaces/w/security/inspections", headers={"X-CSRF-Token": csrf},
                           json={"mode": mode, "selection": selection})

    def test_inspection_simulation_and_current_security_facts(self) -> None:
        client, csrf = self.login("admin")
        selection = {"scopeKind": "workspace", "scopeId": "w", "principalId": "target",
                     "resourceKind": "workspace", "resourceId": "w", "action": "workspace_discover",
                     "field": None, "relationship": None}
        with sqlite3.connect(self.database) as db:
            security_before = [db.execute(f"SELECT * FROM {table} ORDER BY 1").fetchall()
                               for table in ("roles", "role_bindings", "security_policies", "account_sessions")]
        for mode in ("inspect", "simulate"):
            choices = self.candidates(client, mode, selection)
            self.assertEqual(choices.status_code, 200, choices.text)
            body = choices.json()
            self.assertEqual((body["actorId"], body["workspaceId"], body["mode"], body["selection"]),
                             ("admin", "w", mode, selection))
            self.assertIn("target", [p["id"] for p in body["principals"]])
            self.assertIn(("workspace", "w"), [(r["resourceKind"], r["id"]) for r in body["resources"]])
            self.assertIn("workspace_discover", body["actions"])
            result = self.inspect(client, csrf, mode, selection)
            self.assertEqual(result.status_code, 200, result.text)
            self.assertEqual(result.json(), {"origin": {"actorId": "admin", "sessionId": body["sessionId"],
                             "workspaceId": "w", "mode": mode, "selection": selection},
                             "decision": "allowed", "origins": [], "restrictions": []})
        with sqlite3.connect(self.database) as db:
            self.assertEqual(security_before, [db.execute(f"SELECT * FROM {table} ORDER BY 1").fetchall()
                             for table in ("roles", "role_bindings", "security_policies", "account_sessions")])

        with sqlite3.connect(self.database) as db:
            db.execute("UPDATE roles SET capability_ids = '[]' WHERE id = 'target_role'")
        denied = self.inspect(client, csrf, "inspect", selection)
        self.assertEqual((denied.status_code, denied.json().get("decision")), (200, "denied"))
        policy_selection = {**selection, "action": "capacity_working_week_read"}
        with sqlite3.connect(self.database) as db:
            db.execute("UPDATE roles SET capability_ids = ? WHERE id = 'target_role'", (json.dumps(["capacity_working_week_read"]),))
        allowed = self.inspect(client, csrf, "simulate", policy_selection)
        self.assertEqual((allowed.status_code, allowed.json().get("decision")), (200, "allowed"), allowed.text)
        with sqlite3.connect(self.database) as db:
            db.execute("INSERT INTO security_policies VALUES ('policy', 'w', 'workspace', 'w', ?, 0)",
                       (json.dumps({"deniedCapabilities": ["capacity_working_week_read"]}),))
        denied = self.inspect(client, csrf, "simulate", policy_selection)
        self.assertEqual((denied.status_code, denied.json().get("decision")), (200, "denied"))
        with sqlite3.connect(self.database) as db:
            db.execute("UPDATE security_policies SET settings = '{\"unknownSetting\": true}' WHERE id = 'policy'")
        unavailable = self.inspect(client, csrf, "inspect", selection)
        self.assertEqual(unavailable.status_code, 503)
        choices = self.candidates(client, "inspect", selection)
        self.assertEqual(choices.status_code, 503)
        self.assertNotIn("principals", choices.json())
        with sqlite3.connect(self.database) as db:
            self.assertEqual(db.execute("SELECT COUNT(*) FROM security_audit_events").fetchone()[0], 0)
            self.assertEqual(db.execute("SELECT COUNT(*) FROM workspace_invalidation_outbox").fetchone()[0], 0)
            self.assertEqual(db.execute("SELECT revoked FROM account_sessions WHERE account_id = 'admin'").fetchone()[0], 0)

    def test_requester_scope_disclosure_and_csrf(self) -> None:
        admin, csrf = self.login("admin")
        outsider, outsider_csrf = self.login("outsider")
        selection = {"scopeKind": "workspace", "scopeId": "w", "principalId": "target",
                     "resourceKind": "workspace", "resourceId": "w", "action": "workspace_discover",
                     "field": None, "relationship": None}
        self.assertEqual(self.inspect(admin, "wrong", "inspect", selection).status_code, 403)
        self.assertEqual(self.inspect(admin, csrf, "inspect", {key: value for key, value in selection.items() if key != "field"}).status_code, 422)
        self.assertEqual(self.inspect(admin, csrf, "inspect", {**selection, "principalId": " target"}).status_code, 422)
        self.assertEqual(self.inspect(outsider, outsider_csrf, "inspect", selection).status_code, 403)
        denied = self.candidates(outsider, "inspect", selection)
        self.assertEqual(denied.status_code, 403)
        self.assertNotIn("principals", denied.json())
        with sqlite3.connect(self.database) as db:
            db.execute("UPDATE roles SET capability_ids = ? WHERE id = 'admin_role'",
                       (json.dumps([value for value in SECURITY_CAPS if value != "security_simulate"]),))
        self.assertEqual(self.inspect(admin, csrf, "simulate", selection).status_code, 403)
        self.assertEqual(self.inspect(admin, csrf, "inspect", selection).status_code, 200)
        self.assertEqual(self.candidates(admin, "simulate", selection).status_code, 403)

    def test_direct_request_rechecks_principal_and_resource_disclosure(self) -> None:
        admin, csrf = self.login("admin")
        selection = {"scopeKind": "workspace", "scopeId": "w", "principalId": "target",
                     "resourceKind": "workspace", "resourceId": "w", "action": "workspace_discover",
                     "field": None, "relationship": None}
        with sqlite3.connect(self.database) as db:
            db.execute("UPDATE roles SET capability_ids = ? WHERE id = 'admin_role'",
                       (json.dumps([cap for cap in SECURITY_CAPS if cap != "workspace_account_read"]),))
        candidates = self.candidates(admin, "inspect", selection)
        self.assertEqual(candidates.status_code, 200, candidates.text)
        self.assertNotIn("target", [item["id"] for item in candidates.json()["principals"]])
        self.assertEqual(self.inspect(admin, csrf, "inspect", selection).status_code, 403)
        with sqlite3.connect(self.database) as db:
            db.execute("UPDATE roles SET capability_ids = ? WHERE id = 'admin_role'",
                       (json.dumps([cap for cap in SECURITY_CAPS if cap != "workspace_discover"]),))
        candidates = self.candidates(admin, "inspect", selection)
        self.assertEqual(candidates.status_code, 200, candidates.text)
        self.assertEqual(candidates.json()["resources"], [])
        self.assertEqual(self.inspect(admin, csrf, "inspect", selection).status_code, 403)

    def test_project_scoped_inspector_can_inspect_only_permitted_choices(self) -> None:
        client, csrf = self.login("project_admin")
        selection = {"scopeKind": "project", "scopeId": "project", "field": None, "relationship": None}
        choices = self.candidates(client, "inspect", selection)
        self.assertEqual(choices.status_code, 200, choices.text)
        body = choices.json()
        self.assertIn("target", [p["id"] for p in body["principals"]])
        self.assertNotIn("outsider", [p["id"] for p in body["principals"]])
        self.assertIn(("project", "project"), [(r["resourceKind"], r["id"]) for r in body["resources"]])
        self.assertNotIn(("project", "other_project"), [(r["resourceKind"], r["id"]) for r in body["resources"]])
        full = {**selection, "principalId": "target", "resourceKind": "project", "resourceId": "project", "action": "project_read"}
        choices = self.candidates(client, "inspect", full)
        self.assertEqual(choices.status_code, 200, choices.text)
        result = self.inspect(client, csrf, "inspect", full)
        self.assertEqual((result.status_code, result.json().get("decision")), (200, "allowed"), result.text)
        hidden_principal = {**full, "principalId": "outsider"}
        self.assertEqual(self.inspect(client, csrf, "inspect", hidden_principal).status_code, 403)
        forbidden = {**full, "scopeId": "other_project", "resourceId": "other_project"}
        self.assertIn(self.inspect(client, csrf, "inspect", forbidden).status_code, (403, 503))


if __name__ == "__main__":
    unittest.main()
