"""The account deactivation journey against the actual ASGI application and SQLite.

Install backend/requirements.txt and tests/requirements.txt, use the supported
SQLite version, then run: python -m unittest discover -s tests -p test_account_deactivation.py
"""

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
ORIGIN = "https://jext.test"
PASSWORD = "sample-password"


class AccountDeactivationIntegration(unittest.TestCase):
    def setUp(self):
        self.directory = tempfile.TemporaryDirectory(prefix="jext-uc3-")
        self.addCleanup(self.directory.cleanup)
        self.database = Path(self.directory.name) / "workspace.sqlite3"
        with sqlite3.connect(self.database) as db:
            for name in ("sqlite_schema.sql", "sqlite_project_workflow_rules_schema.sql"):
                db.executescript((ROOT / "backend" / "persistence" / name).read_text())
            db.executemany("INSERT INTO schema_migrations VALUES (?, ?)", SQLITE_MIGRATION_CHECKSUMS.items())
            db.executemany("INSERT INTO workspaces VALUES (?, ?, 40, 0)", [("w1", "First"), ("w2", "Second")])
            password_hash = PasswordHasher().hash(PASSWORD)
            db.executemany(
                "INSERT INTO accounts VALUES (?, ?, ?, ?, 1, ?)",
                [("admin", "Admin", "admin@example.test", password_hash, 0),
                 ("target", "Target", "target@example.test", password_hash, 4),
                 ("outsider", "Outsider", "outsider@example.test", password_hash, 0)],
            )
            db.executemany("INSERT INTO workspace_memberships VALUES (?, ?, 1, NULL)",
                           [("w1", "admin"), ("w1", "target"), ("w2", "target"), ("w2", "outsider")])
            capabilities = json.dumps(["workspace_discover", "administration_choices_read", "workspace_account_read", "account_deactivate"])
            db.execute("INSERT INTO roles VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
                       ("role", "w1", "Admin", "workspace_administrator", "workspace", "w1", capabilities, 0))
            db.execute("INSERT INTO role_bindings VALUES (?, ?, ?, ?, ?, ?)",
                       ("w1", "role", "account", "admin", "workspace", "w1"))
        env = {
            "JEXT_DATABASE_PATH": str(self.database),
            "JEXT_TRUSTED_ORIGINS": ORIGIN,
            "JEXT_SESSION_COOKIE_NAME": "jext_session",
            "JEXT_SESSION_CSRF_SECRET": base64.urlsafe_b64encode(b"x" * 32).rstrip(b"=").decode(),
            "JEXT_SESSION_LIFETIME_SECONDS": "3600",
            "JEXT_RECOVERY_LIFETIME_SECONDS": "3600",
            "JEXT_ALLOCATION_CHOICES_PATH": "/api/workspaces/{workspace_id}/allocation-choices",
        }
        with patch.dict(os.environ, env):
            app = create_app()
        self.admin = TestClient(app, base_url=ORIGIN, raise_server_exceptions=False)
        self.target = TestClient(app, base_url=ORIGIN, raise_server_exceptions=False)
        self.admin.__enter__()
        self.addCleanup(self.admin.__exit__, None, None, None)
        self.target.__enter__()
        self.addCleanup(self.target.__exit__, None, None, None)
        self.admin_csrf = self.sign_in(self.admin, "admin")
        self.target_csrf = self.sign_in(self.target, "target")

    def sign_in(self, client, account):
        response = client.post("/api/session/sign-in", headers={"Origin": ORIGIN},
                               json={"email": f"{account}@example.test", "password": PASSWORD, "attemptId": f"{account}-attempt"})
        self.assertEqual(response.status_code, 200, response.text)
        return response.headers["X-CSRF-Token"]

    def choices(self):
        return self.admin.get("/api/workspaces/w1/administration/choices")

    def deactivate(self, account="target", revision=4, csrf=None):
        return self.admin.post(f"/api/workspaces/w1/administration/accounts/{account}/deactivation",
                               headers={"X-CSRF-Token": self.admin_csrf if csrf is None else csrf},
                               json={"revision": revision})

    def rows(self, query, parameters=()):
        with sqlite3.connect(self.database) as db:
            return db.execute(query, parameters).fetchall()

    def test_choices_commit_audit_cues_and_session_denial(self):
        discovery = self.admin.get("/api/workspaces/w1/discovery")
        self.assertEqual(discovery.status_code, 200, discovery.text)
        administration = next(row for row in discovery.json()["perspectives"] if row["perspective"] == "Administration")
        self.assertEqual((administration["decision"], administration["posture"]), ("allowed", "FULL_ACCESS"))
        choices = self.choices()
        self.assertEqual(choices.status_code, 200, choices.text)
        accounts = {row["accountId"]: row for row in choices.json()["accounts"]}
        self.assertEqual(set(accounts), {"admin", "target"})
        self.assertEqual(accounts["target"]["revision"], 4)
        decision = accounts["target"]["deactivationDecision"]
        self.assertEqual((decision["actorId"], decision["workspaceId"], decision["resourceId"],
                          decision["action"], decision["resourceRevision"], decision["decision"]),
                         ("admin", "w1", "target", "account_deactivate", 4, "allowed"))
        self.assertEqual(self.target.get("/api/session", headers={"Origin": ORIGIN}).status_code, 200)
        result = self.deactivate()
        self.assertEqual(result.status_code, 200, result.text)
        self.assertEqual(result.json(), {"accountId": "target", "active": False, "revision": 5})
        self.assertEqual(self.rows("SELECT id, username, active, revision FROM accounts WHERE id='target'"),
                         [("target", "Target", 0, 5)])
        self.assertEqual(len(self.rows("SELECT * FROM workspace_memberships WHERE account_id='target'")), 2)
        audit = self.rows("SELECT actor_id, action, resource, scope, result, changed_values FROM security_audit_events")
        self.assertEqual(len(audit), 1)
        self.assertEqual(audit[0][:3], ("admin", "account_deactivate", "account"))
        self.assertEqual(json.loads(audit[0][3]), {"workspaceId": "w1", "accountId": "target"})
        self.assertEqual(audit[0][4], "success")
        self.assertEqual(json.loads(audit[0][5]), {"active": False, "revision": 5})
        cues = self.rows("SELECT workspace_id, kind FROM workspace_invalidation_outbox ORDER BY workspace_id, kind")
        self.assertEqual(cues, [("w1", "administration.account.changed"), ("w1", "administration.audit.changed"),
                                ("w1", "administration.workspace.changed"), ("w2", "administration.account.changed"),
                                ("w2", "administration.workspace.changed")])
        refreshed = self.choices()
        self.assertEqual(refreshed.status_code, 200, refreshed.text)
        target = next(row for row in refreshed.json()["accounts"] if row["accountId"] == "target")
        self.assertEqual((target["revision"], target["deactivationDecision"]["decision"]), (5, "denied"))
        self.assertEqual(self.target.get("/api/session", headers={"Origin": ORIGIN}).status_code, 401)
        self.assertEqual(self.target.get("/api/workspaces/w1/administration/choices").status_code, 401)
        sign_in = self.target.post("/api/session/sign-in", headers={"Origin": ORIGIN},
                                   json={"email": "target@example.test", "password": PASSWORD, "attemptId": "retry"})
        self.assertEqual(sign_in.status_code, 401)

    def test_current_authority_revision_and_csrf_are_enforced(self):
        self.assertEqual(self.choices().status_code, 200)
        self.assertEqual(self.deactivate(csrf="wrong").status_code, 403)
        self.assertEqual(self.deactivate(revision=3).status_code, 409)
        with sqlite3.connect(self.database) as db:
            db.execute("UPDATE roles SET capability_ids=? WHERE id='role'",
                       (json.dumps(["administration_choices_read", "workspace_account_read"]),))
        choices = self.choices()
        self.assertEqual(choices.status_code, 200, choices.text)
        target = next(row for row in choices.json()["accounts"] if row["accountId"] == "target")
        self.assertEqual(target["deactivationDecision"]["decision"], "denied")
        self.assertEqual(self.deactivate().status_code, 403)
        self.assertEqual(self.rows("SELECT active, revision FROM accounts WHERE id='target'"), [(1, 4)])
        self.assertEqual(self.rows("SELECT * FROM security_audit_events"), [])
        self.assertEqual(self.rows("SELECT * FROM workspace_invalidation_outbox"), [])

    def test_discovery_requires_account_disclosure(self):
        with sqlite3.connect(self.database) as db:
            db.execute("UPDATE roles SET capability_ids=? WHERE id='role'",
                       (json.dumps(["administration_choices_read", "account_deactivate"]),))
        choices = self.choices()
        self.assertEqual(choices.status_code, 200, choices.text)
        self.assertEqual(choices.json()["accounts"], [])
        response = self.deactivate(account="outsider", revision=0)
        self.assertIn(response.status_code, (403, 404, 503), response.text)
        self.assertEqual(self.rows("SELECT active, revision FROM accounts WHERE id='outsider'"), [(1, 0)])

    def test_failed_required_cue_rolls_back_account_and_audit(self):
        with sqlite3.connect(self.database) as db:
            db.execute("CREATE TRIGGER reject_uc3_cue BEFORE INSERT ON workspace_invalidation_outbox "
                       "BEGIN SELECT RAISE(ABORT, 'cue unavailable'); END")
        response = self.deactivate()
        self.assertEqual(response.status_code, 500, response.text)
        self.assertEqual(self.rows("SELECT active, revision FROM accounts WHERE id='target'"), [(1, 4)])
        self.assertEqual(self.rows("SELECT * FROM security_audit_events"), [])
        self.assertEqual(self.rows("SELECT * FROM workspace_invalidation_outbox"), [])
        self.assertEqual(self.target.get("/api/session", headers={"Origin": ORIGIN}).status_code, 200)


if __name__ == "__main__":
    unittest.main()
