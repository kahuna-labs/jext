"""UC-18 Project associations through the actual ASGI app and SQLite.

Actor/start: a WorkspaceAdministrator, two eligible Products and Teams, and
members of each Team. Evidence by flow step:
1-2. The browser records creation, Product changes and Team replacement with
     the selected scope, revisions, session and CSRF evidence.
3. Choice and denial checks cover permitted Products, Teams and management.
4. Server checks trace current authority, revision and relationship validation;
   rollback checks required effects and the single Team association.
5. Browser and discovery checks verify confirmed associations and changed
   participation for the old and replacement Team members.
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
SECRET = b"uc18-project-association-secret!"
BASE = "/api/workspaces/ws"


def seed_database(path: Path) -> None:
    with sqlite3.connect(path) as db:
        for schema in ("sqlite_schema.sql", "sqlite_project_workflow_rules_schema.sql"):
            db.executescript((ROOT / "backend/persistence" / schema).read_text())
        db.executemany("INSERT INTO schema_migrations VALUES (?, ?)", SQLITE_MIGRATION_CHECKSUMS.items())
        db.executemany("INSERT INTO workspaces VALUES (?, ?, 40, 0)", [("ws", "Workspace"), ("other", "Other")])
        for actor in ("admin", "oldmember", "newmember", "former"):
            db.execute("INSERT INTO accounts VALUES (?, ?, ?, 'unused', 1, 0)",
                       (actor, actor.title(), f"{actor}@example.test"))
            db.execute("INSERT INTO workspace_memberships VALUES ('ws', ?, ?, 40)", (actor, actor != "former"))
            db.execute("INSERT INTO account_sessions VALUES (?, ?, 'attempt', ?, '2099-01-01T00:00:00+00:00', 0)",
                       (f"session-{actor}", actor, hashlib.sha256(f"token-{actor}".encode()).hexdigest()))
            db.execute("INSERT INTO roles VALUES (?, 'ws', ?, ?, 'workspace', 'ws', ?, 0)",
                       (f"role-{actor}", actor, "workspace_administrator" if actor == "admin" else "contributor",
                        json.dumps(list(AUTHORIZATION_ACTION_RULES))))
            db.execute("INSERT INTO role_bindings VALUES ('ws', ?, 'account', ?, 'workspace', 'ws')", (f"role-{actor}", actor))
        db.executemany("INSERT INTO products VALUES (?, ?, ?, '', '', 0, 0)",
                       [("product1", "ws", "First Product"), ("product2", "ws", "Second Product"), ("other-product", "other", "Other Product")])
        db.executemany("INSERT INTO teams VALUES (?, ?, ?, 0)",
                       [("team1", "ws", "First Team"), ("team2", "ws", "Second Team"), ("other-team", "other", "Other Team")])
        db.executemany("INSERT INTO team_memberships VALUES ('ws', ?, ?)",
                       [("team1", "oldmember"), ("team2", "newmember"), ("team2", "former")])
        db.execute("INSERT INTO projects VALUES ('project', 'ws', 'product1', 'P', 'Existing Project', 0)")
        db.execute("INSERT INTO project_team_associations VALUES ('project', 'ws', 'team1')")


def settings(path: Path, origin: str = "https://testserver") -> dict[str, str]:
    return {"JEXT_DATABASE_PATH": str(path), "JEXT_TRUSTED_ORIGINS": origin,
            "JEXT_SESSION_COOKIE_NAME": "jext_session",
            "JEXT_SESSION_CSRF_SECRET": base64.urlsafe_b64encode(SECRET).rstrip(b"=").decode(),
            "JEXT_SESSION_LIFETIME_SECONDS": "3600", "JEXT_RECOVERY_LIFETIME_SECONDS": "3600",
            "JEXT_ALLOCATION_CHOICES_PATH": "/api/workspaces/{workspace_id}/allocation-choices"}


class ProjectAssociationTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(prefix="jext-uc18-")
        self.addCleanup(self.tmp.cleanup)
        self.database = Path(self.tmp.name) / "workspace.sqlite"
        seed_database(self.database)
        config = settings(self.database)
        old_env = {key: os.environ.get(key) for key in config}
        os.environ.update(config)
        def restore():
            for key, value in old_env.items():
                if value is None:
                    os.environ.pop(key, None)
                else:
                    os.environ[key] = value
        self.addCleanup(restore)
        self.client = TestClient(create_app(), base_url="https://testserver", raise_server_exceptions=False)
        self.client.__enter__()
        self.addCleanup(self.client.__exit__, None, None, None)
        self.actor("admin")

    def actor(self, actor: str):
        self.client.cookies.set("jext_session", f"token-{actor}")
        self.client.headers["X-CSRF-Token"] = derive_session_csrf_evidence(SECRET, f"session-{actor}")

    def change(self, intent):
        return self.client.post(BASE + "/administration/changes", json=intent)

    def rows(self, sql, parameters=()):
        with sqlite3.connect(self.database) as db:
            return db.execute(sql, parameters).fetchall()

    def test_create_change_product_and_replace_team_updates_participation(self):
        choices = self.client.get(BASE + "/administration/choices")
        self.assertEqual(choices.status_code, 200, choices.text)
        data = choices.json()
        self.assertEqual({p["id"] for p in data["products"]}, {"product1", "product2"})
        self.assertEqual({t["id"] for t in data["teams"]}, {"team1", "team2"})
        self.assertEqual(data["projectControls"]["create"]["decision"], "allowed")
        bindings = self.rows("SELECT * FROM role_bindings ORDER BY role_id")
        controller = next(route.endpoint.__self__ for route in self.client.app.routes
                          if getattr(route, "path", None) == "/api/workspaces/{workspace_id}/administration/changes")
        with patch.object(controller._authorization, "evaluate", wraps=controller._authorization.evaluate) as authorize:
            created = self.change({"operation": "project_create", "name": "New Project", "projectKey": "NEW", "productId": "product1", "teamId": "team1"})
        self.assertTrue(any(call.args[1] == "project_create" and call.kwargs["principal_id"] == "admin"
                            and call.args[0].workspace_id == "ws" for call in authorize.call_args_list))
        self.assertEqual(created.status_code, 200, created.text)
        project_id = created.json()["projectId"]
        self.assertEqual((created.json()["projectRevision"], created.json()["productId"], created.json()["teamId"]), (0, "product1", "team1"))
        scoped = self.client.get(BASE + "/administration/choices", params={"resourceType": "project", "resourceId": project_id})
        self.assertEqual(scoped.status_code, 200, scoped.text)
        self.assertEqual(scoped.json()["team"], {"id": "team1", "name": "First Team"})
        self.assertEqual({t["id"] for t in scoped.json()["teams"]}, {"team1", "team2"})
        self.actor("oldmember")
        self.assertIn(project_id, [p["id"] for p in self.client.get(BASE + "/discovery").json()["projects"]])
        self.actor("newmember")
        self.assertNotIn(project_id, [p["id"] for p in self.client.get(BASE + "/discovery").json()["projects"]])
        self.actor("admin")
        edited = self.change({"operation": "project_edit", "projectId": project_id, "revision": 0, "fields": {"productId": "product2"}})
        self.assertEqual(edited.status_code, 200, edited.text)
        self.assertEqual((edited.json()["projectRevision"], edited.json()["productId"], edited.json()["previousProductId"]), (1, "product2", "product1"))
        replaced = self.change({"operation": "project_team_replace", "projectId": project_id, "revision": 1, "teamId": "team2", "teamRevision": 0})
        self.assertEqual(replaced.status_code, 200, replaced.text)
        self.assertEqual((replaced.json()["projectRevision"], replaced.json()["previousTeamId"], replaced.json()["teamId"]), (2, "team1", "team2"))
        refreshed = self.client.get(BASE + "/administration/choices").json()
        self.assertIn({"id": project_id, "name": "New Project", "projectKey": "NEW", "revision": 2, "productId": "product2", "teamId": "team2"}, refreshed["projects"])
        self.assertEqual(self.rows("SELECT team_id FROM project_team_associations WHERE project_id=?", (project_id,)), [("team2",)])
        self.actor("oldmember")
        self.assertNotIn(project_id, [p["id"] for p in self.client.get(BASE + "/discovery").json()["projects"]])
        self.actor("newmember")
        self.assertIn(project_id, [p["id"] for p in self.client.get(BASE + "/discovery").json()["projects"]])
        self.actor("former")
        self.assertIn(self.client.get(BASE + "/discovery").status_code, (401, 403))
        self.assertEqual(self.rows("SELECT * FROM role_bindings ORDER BY role_id"), bindings)
        self.assertEqual(self.rows("SELECT action FROM security_audit_events ORDER BY rowid"), [("project_create",), ("project_edit",), ("project_team_replace",)])
        self.assertTrue(self.rows("SELECT * FROM workspace_invalidation_outbox"))

    def test_validation_current_authority_and_revision_conflicts_do_not_commit(self):
        valid = {"operation": "project_create", "name": "New Project", "projectKey": "NEW", "productId": "product1", "teamId": "team1"}
        for field in ("name", "projectKey", "productId", "teamId"):
            missing = {k: v for k, v in valid.items() if k != field}
            self.assertEqual(self.change(missing).status_code, 422, field)
        for field, value in (("productId", "other-product"), ("teamId", "other-team")):
            self.assertIn(self.change({**valid, field: value}).status_code, (403, 409, 503))
        self.client.headers["X-CSRF-Token"] = "invalid"
        self.assertEqual(self.change(valid).status_code, 403)
        self.actor("oldmember")
        self.assertEqual(self.client.get(BASE + "/administration/choices").status_code, 403)
        self.assertEqual(self.change(valid).status_code, 403)
        self.actor("admin")
        replace = {"operation": "project_team_replace", "projectId": "project", "revision": 0, "teamId": "team2", "teamRevision": 0}
        self.assertEqual(self.change({**replace, "revision": 1}).status_code, 409)
        self.assertEqual(self.change({**replace, "teamRevision": 1}).status_code, 409)
        self.assertEqual(self.change({"operation": "project_edit", "projectId": "project", "revision": 1, "fields": {"productId": "product2"}}).status_code, 409)
        with sqlite3.connect(self.database) as db:
            capabilities = [name for name in AUTHORIZATION_ACTION_RULES if name != "project_team_replace"]
            db.execute("UPDATE roles SET capability_ids=? WHERE id='role-admin'", (json.dumps(capabilities),))
        self.assertEqual(self.change(replace).status_code, 403)
        self.assertEqual(self.rows("SELECT product_id, revision FROM projects WHERE id='project'"), [("product1", 0)])
        self.assertEqual(self.rows("SELECT team_id FROM project_team_associations WHERE project_id='project'"), [("team1",)])
        self.assertEqual(self.rows("SELECT action FROM security_audit_events"), [])
        self.assertEqual(self.rows("SELECT * FROM workspace_invalidation_outbox"), [])

    def test_required_audit_and_cue_failures_roll_back_project_changes(self):
        for table in ("security_audit_events", "workspace_invalidation_outbox"):
            with self.subTest(table=table), sqlite3.connect(self.database) as db:
                db.execute(f"CREATE TRIGGER fail_uc18 BEFORE INSERT ON {table} BEGIN SELECT RAISE(ABORT, 'required record failure'); END")
                result = self.change({"operation": "project_team_replace", "projectId": "project", "revision": 0, "teamId": "team2", "teamRevision": 0})
                self.assertGreaterEqual(result.status_code, 400, result.text)
                self.assertEqual(self.rows("SELECT revision FROM projects WHERE id='project'"), [(0,)])
                self.assertEqual(self.rows("SELECT team_id FROM project_team_associations WHERE project_id='project'"), [("team1",)])
                self.assertEqual(self.rows("SELECT * FROM security_audit_events"), [])
                self.assertEqual(self.rows("SELECT * FROM workspace_invalidation_outbox"), [])
                db.execute("DROP TRIGGER fail_uc18")


if __name__ == "__main__":
    unittest.main()
