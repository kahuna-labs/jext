"""UC-20 Team administration through the real ASGI app and SQLite.

Actor/start: a WorkspaceAdministrator, an existing Project and eligible,
inactive and former members. Evidence by flow step:
1-2. The browser creates a Team and adds/removes a member using scoped
     commands, session identity and CSRF evidence.
3. Scoped choices and policy checks verify eligible accounts and decisions.
4. Server checks trace current Team authority and revisions, rollback and the
   effects on membership, account identity, role bindings and Project access.
"""
from __future__ import annotations

import base64
import hashlib
import json
import os
import sqlite3
import tempfile
import unittest
import warnings
from pathlib import Path
from unittest.mock import patch

warnings.filterwarnings("ignore", message="Items .* are using the `ReadOnly` qualifier")
from fastapi.testclient import TestClient
from backend.app import create_app
from backend.config.backend_runtime_config import derive_session_csrf_evidence
from backend.config.runtime_contracts import SQLITE_MIGRATION_CHECKSUMS
from backend.domain.security import AUTHORIZATION_ACTION_RULES

ROOT = Path(__file__).resolve().parents[1]
SECRET = b"uc20-team-administration-secret!!"
BASE = "/api/workspaces/ws"


def seed_database(path: Path) -> None:
    with sqlite3.connect(path) as db:
        for schema in ("sqlite_schema.sql", "sqlite_project_workflow_rules_schema.sql"):
            db.executescript((ROOT / "backend/persistence" / schema).read_text())
        db.executemany("INSERT INTO schema_migrations VALUES (?, ?)", SQLITE_MIGRATION_CHECKSUMS.items())
        db.execute("INSERT INTO workspaces VALUES ('ws', 'Workspace', 40, 0)")
        for actor, active, member_active in (("admin", 1, 1), ("member", 1, 1), ("inactive", 0, 1), ("former", 1, 0)):
            db.execute("INSERT INTO accounts VALUES (?, ?, ?, 'unused', ?, 0)",
                       (actor, actor.title(), f"{actor}@example.test", active))
            db.execute("INSERT INTO workspace_memberships VALUES ('ws', ?, ?, 40)", (actor, member_active))
            db.execute("INSERT INTO account_sessions VALUES (?, ?, 'attempt', ?, '2099-01-01T00:00:00+00:00', 0)",
                       (f"session-{actor}", actor, hashlib.sha256(f"token-{actor}".encode()).hexdigest()))
            db.execute("INSERT INTO roles VALUES (?, 'ws', ?, ?, 'workspace', 'ws', ?, 0)",
                       (f"role-{actor}", actor, "workspace_administrator" if actor == "admin" else "contributor",
                        json.dumps(list(AUTHORIZATION_ACTION_RULES))))
            db.execute("INSERT INTO role_bindings VALUES ('ws', ?, 'account', ?, 'workspace', 'ws')", (f"role-{actor}", actor))
        db.execute("INSERT INTO products VALUES ('product', 'ws', 'Product', '', '', 0, 0)")
        db.execute("INSERT INTO teams VALUES ('team', 'ws', 'Existing Team', 0)")
        db.execute("INSERT INTO projects VALUES ('project', 'ws', 'product', 'P', 'Project', 0)")
        db.execute("INSERT INTO project_team_associations VALUES ('project', 'ws', 'team')")


class TeamAdministrationTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(prefix="jext-uc20-")
        self.addCleanup(self.tmp.cleanup)
        self.database = Path(self.tmp.name) / "workspace.sqlite"
        seed_database(self.database)
        config = {"JEXT_DATABASE_PATH": str(self.database), "JEXT_TRUSTED_ORIGINS": "https://testserver",
                  "JEXT_SESSION_COOKIE_NAME": "jext_session",
                  "JEXT_SESSION_CSRF_SECRET": base64.urlsafe_b64encode(SECRET).rstrip(b"=").decode(),
                  "JEXT_SESSION_LIFETIME_SECONDS": "3600", "JEXT_RECOVERY_LIFETIME_SECONDS": "3600",
                  "JEXT_ALLOCATION_CHOICES_PATH": "/api/workspaces/{workspace_id}/allocation-choices"}
        old_env = {key: os.environ.get(key) for key in config}
        os.environ.update(config)
        def restore_environment():
            for key, value in old_env.items():
                if value is None:
                    os.environ.pop(key, None)
                else:
                    os.environ[key] = value
        self.addCleanup(restore_environment)
        self.client = TestClient(create_app(), base_url="https://testserver", raise_server_exceptions=False)
        self.client.__enter__()
        self.addCleanup(self.client.__exit__, None, None, None)
        self.actor("admin")

    def actor(self, actor):
        self.client.cookies.set("jext_session", f"token-{actor}")
        self.client.headers["X-CSRF-Token"] = derive_session_csrf_evidence(SECRET, f"session-{actor}")

    def change(self, intent):
        return self.client.post(BASE + "/administration/changes", json=intent)

    def rows(self, sql):
        with sqlite3.connect(self.database) as db:
            return db.execute(sql).fetchall()

    def test_creation_membership_project_authorization_and_evidence(self):
        choices = self.client.get(BASE + "/administration/choices")
        self.assertEqual(choices.status_code, 200, choices.text)
        data = choices.json()
        self.assertEqual({a["accountId"] for a in data["workspaceMemberships"]}, {"admin", "member"})
        self.assertTrue(all(data["teamControls"][name]["decision"] == "allowed" for name in ("create", "createName")))
        bindings = self.rows("SELECT * FROM role_bindings ORDER BY role_id")
        controller = next(route.endpoint.__self__ for route in self.client.app.routes
                          if getattr(route, "path", None) == "/api/workspaces/{workspace_id}/administration/changes")
        with patch.object(controller._authorization, "evaluate", wraps=controller._authorization.evaluate) as authorize:
            created = self.change({"operation": "team_create", "name": "New Team"})
        self.assertTrue(any(call.args[1] == "team_create" and call.kwargs["principal_id"] == "admin"
                            and call.args[0].workspace_id == "ws" for call in authorize.call_args_list))
        self.assertEqual(created.status_code, 200, created.text)
        team = created.json()["teamId"]
        self.assertEqual(created.json()["teamRevision"], 0)
        refreshed = self.client.get(BASE + "/administration/choices").json()
        self.assertTrue(any(t["id"] == team and t["name"] == "New Team" for t in refreshed["teams"]))
        association = self.change({"operation": "project_team_replace", "projectId": "project", "teamId": team,
                                   "revision": 0, "teamRevision": 0})
        self.assertEqual(association.status_code, 200, association.text)
        self.actor("member")
        before = self.client.get(BASE + "/discovery").json()
        self.assertFalse(any(p["id"] == "project" for p in before["projects"]))
        self.actor("admin")
        added = self.change({"operation": "team_member_add", "teamId": team, "accountId": "member", "revision": 0, "candidateRevision": 0})
        self.assertEqual(added.status_code, 200, added.text)
        self.assertEqual((added.json()["teamRevision"], added.json()["changedFields"]), (1, {"memberAdded": True}))
        self.assertIn({"teamId": team, "accountId": "member"}, self.client.get(BASE + "/administration/choices").json()["teamMemberships"])
        self.actor("member")
        after = self.client.get(BASE + "/discovery").json()
        self.assertTrue(any(p["id"] == "project" for p in after["projects"]))
        self.actor("admin")
        removed = self.change({"operation": "team_member_remove", "teamId": team, "accountId": "member", "revision": 1})
        self.assertEqual(removed.status_code, 200, removed.text)
        self.assertEqual((removed.json()["teamRevision"], removed.json()["changedFields"]), (2, {"memberAdded": False}))
        self.actor("member")
        self.assertFalse(any(p["id"] == "project" for p in self.client.get(BASE + "/discovery").json()["projects"]))
        self.assertEqual(self.rows("SELECT active FROM accounts WHERE id='member'"), [(1,)])
        self.assertEqual(self.rows("SELECT * FROM role_bindings ORDER BY role_id"), bindings)
        actions = self.rows("SELECT action FROM security_audit_events ORDER BY rowid")
        self.assertEqual(actions, [("team_create",), ("project_team_replace",), ("team_member_add",), ("team_member_remove",)])
        self.assertEqual(len(self.rows("SELECT * FROM workspace_invalidation_outbox WHERE kind='administration.team.changed'")), 5)

    def test_eligibility_csrf_revisions_and_current_authority(self):
        valid = {"operation": "team_member_add", "teamId": "team", "accountId": "member", "revision": 0, "candidateRevision": 0}
        self.client.headers["X-CSRF-Token"] = "invalid"
        self.assertEqual(self.change(valid).status_code, 403)
        self.actor("admin")
        self.assertEqual(self.change({**valid, "revision": 1}).status_code, 409)
        self.assertEqual(self.change({**valid, "candidateRevision": 1}).status_code, 409)
        for account in ("inactive", "former"):
            self.assertEqual(self.change({**valid, "accountId": account}).status_code, 409)
        self.actor("member")
        self.assertEqual(self.client.get(BASE + "/administration/choices").status_code, 403)
        self.assertEqual(self.change(valid).status_code, 403)
        self.actor("admin")
        with sqlite3.connect(self.database) as db:
            capabilities = [x for x in AUTHORIZATION_ACTION_RULES if x != "workspace_account_read"]
            db.execute("UPDATE roles SET capability_ids=? WHERE id='role-admin'", (json.dumps(capabilities),))
        choices = self.client.get(BASE + "/administration/choices")
        self.assertEqual(choices.status_code, 200, choices.text)
        self.assertEqual(choices.json()["accounts"], [])
        self.assertEqual(self.change(valid).status_code, 403)
        self.assertEqual(self.rows("SELECT * FROM team_memberships"), [])
        self.assertEqual(self.rows("SELECT revision FROM teams WHERE id='team'"), [(0,)])
        self.assertEqual(self.rows("SELECT * FROM security_audit_events"), [])
        self.assertEqual(self.rows("SELECT * FROM workspace_invalidation_outbox"), [])

    def test_required_cue_failure_rolls_back_membership(self):
        with sqlite3.connect(self.database) as db:
            db.execute("CREATE TRIGGER uc20_fail_cue BEFORE INSERT ON workspace_invalidation_outbox BEGIN SELECT RAISE(ABORT, 'cue failure'); END")
        result = self.change({"operation": "team_member_add", "teamId": "team", "accountId": "member", "revision": 0, "candidateRevision": 0})
        self.assertGreaterEqual(result.status_code, 400, result.text)
        self.assertEqual(self.rows("SELECT * FROM team_memberships"), [])
        self.assertEqual(self.rows("SELECT revision FROM teams WHERE id='team'"), [(0,)])
        self.assertEqual(self.rows("SELECT * FROM security_audit_events"), [])
        self.assertEqual(self.rows("SELECT * FROM workspace_invalidation_outbox"), [])


if __name__ == "__main__":
    unittest.main()
