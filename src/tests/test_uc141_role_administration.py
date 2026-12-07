"""UC-141: reviewed role changes through registered routes and SQLite.

Actors/start: Workspace and Project administrators with scoped role authority,
existing roles and an eligible account. Evidence by flow step:
1-2. Browser checks capture scoped role review/confirmation with session and CSRF.
3. Catalog, field and candidate checks cover scoped decisions and disclosure.
4. Tests trace authorization at review and confirmation, stale reviews, role
   conflicts and refusal to delete a bound role.
5. Browser and database assertions cover confirmed roles, bindings and audit.
"""
from __future__ import annotations

import base64
import json
import os
from pathlib import Path
import sqlite3
import tempfile
import unittest
from unittest.mock import patch
from uuid import uuid4

from argon2 import PasswordHasher
from fastapi.testclient import TestClient

from backend.app import create_app
from backend.config.runtime_contracts import SQLITE_MIGRATION_CHECKSUMS

ROOT = Path(__file__).resolve().parents[1]
ORIGIN = "https://testserver"
PASSWORD = "test password"
ADMIN_CAPS = ["workspace_discover", "administration_choices_read", "workspace_account_read",
              "security_catalog_read", "security_role_manage", "security_binding_manage"]
SCOPE = {"kind": "workspace", "resourceId": "w"}
BASE = "/api/workspaces/w/security"


def seed(path: Path) -> None:
    with sqlite3.connect(path) as db:
        for name in ("sqlite_schema.sql", "sqlite_project_workflow_rules_schema.sql"):
            db.executescript((ROOT / "backend/persistence" / name).read_text())
        db.executemany("INSERT INTO schema_migrations VALUES (?, ?)", SQLITE_MIGRATION_CHECKSUMS.items())
        db.execute("INSERT INTO workspaces VALUES ('w', 'Workspace', 40, 0)")
        password = PasswordHasher().hash(PASSWORD)
        for account in ("admin", "project_admin", "target", "other"):
            db.execute("INSERT INTO accounts VALUES (?, ?, ?, ?, 1, 0)",
                       (account, account, f"{account}@example.test", password))
            db.execute("INSERT INTO workspace_memberships VALUES ('w', ?, 1, NULL)", (account,))
        db.execute("INSERT INTO products VALUES ('product', 'w', 'Product', '', '', 0, 0)")
        for project in ("project", "other_project"):
            db.execute("INSERT INTO teams VALUES (?, 'w', ?, 0)", (project + '_team', project))
            db.execute("INSERT INTO projects VALUES (?, 'w', 'product', ?, ?, 0)", (project, project, project))
            db.execute("INSERT INTO project_team_associations VALUES (?, 'w', ?)", (project, project + '_team'))
        db.execute("INSERT INTO team_memberships VALUES ('w', 'project_team', 'project_admin')")
        for role, responsibility, caps in (
            ("admin_role", "workspace_administrator", ADMIN_CAPS),
            ("project_role", "project_administrator", ADMIN_CAPS),
            ("other_role", "viewer", ["workspace_discover"]),
        ):
            db.execute("INSERT INTO roles VALUES (?, 'w', ?, ?, 'workspace', 'w', ?, 0)",
                       (role, role, responsibility, json.dumps(caps)))
        for role, account, kind, ident in (
            ("admin_role", "admin", "workspace", "w"),
            ("project_role", "project_admin", "project", "project"),
            ("other_role", "other", "workspace", "w"),
        ):
            db.execute("INSERT INTO role_bindings VALUES ('w', ?, 'account', ?, ?, ?)",
                       (role, account, kind, ident))


def environment(path: Path, origin: str = ORIGIN) -> dict[str, str]:
    return {"JEXT_DATABASE_PATH": str(path), "JEXT_TRUSTED_ORIGINS": origin,
            "JEXT_SESSION_COOKIE_NAME": "jext_session", "JEXT_SESSION_LIFETIME_SECONDS": "3600",
            "JEXT_RECOVERY_LIFETIME_SECONDS": "3600",
            "JEXT_SESSION_CSRF_SECRET": base64.urlsafe_b64encode(b"s" * 32).decode().rstrip("="),
            "JEXT_ALLOCATION_CHOICES_PATH": "/api/workspaces/{workspace_id}/allocation-choices"}


def role_create(scope: dict = SCOPE) -> dict:
    return {"kind": "role", "operation": "create", "scope": scope, "name": "Delivery reader",
            "businessRoleId": "viewer", "capabilityIds": ["workspace_discover"]}


class RoleAdministrationTest(unittest.TestCase):
    def setUp(self) -> None:
        self.temp = tempfile.TemporaryDirectory(prefix="jext-uc141-")
        self.addCleanup(self.temp.cleanup)
        self.database = Path(self.temp.name) / "test.sqlite3"
        seed(self.database)
        env = patch.dict(os.environ, environment(self.database))
        env.start()
        self.addCleanup(env.stop)
        self.app = create_app()
        self.client, self.csrf = self.login("admin")

    def login(self, actor: str):
        client = TestClient(self.app, base_url=ORIGIN)
        client.__enter__()
        self.addCleanup(client.__exit__, None, None, None)
        response = client.post("/api/session/sign-in", headers={"Origin": ORIGIN},
                               json={"email": f"{actor}@example.test", "password": PASSWORD, "attemptId": str(uuid4())})
        self.assertEqual(response.status_code, 200, response.text)
        return client, response.headers["X-CSRF-Token"]

    def review(self, change: dict, client=None, csrf=None):
        client = client or self.client
        response = client.post(BASE + "/reviews", headers={"X-CSRF-Token": csrf or self.csrf}, json=change)
        self.assertEqual(response.status_code, 200, response.text)
        result = response.json()
        self.assertEqual(result["intent"], change)
        self.assertEqual(result["impact"]["change"], change)
        return result

    def confirm(self, review: dict, client=None, csrf=None, actor="admin"):
        body = {"version": 1, "operationKind": "security.review.confirm",
                "scope": {"actorId": actor, "workspaceId": "w", "reviewId": review["reviewId"]},
                "intent": review["intent"], "expectedRevisions": review["basisRevisions"]}
        return (client or self.client).post(BASE + "/reviews/" + review["reviewId"] + "/confirm",
                    headers={"X-CSRF-Token": csrf or self.csrf, "Idempotency-Key": str(uuid4())}, json=body)

    def test_reviewed_role_lifecycle_and_binding_constraints(self) -> None:
        choices = self.client.get(BASE + "/choices")
        self.assertEqual(choices.status_code, 200, choices.text)
        self.assertIn("workspace_discover", choices.json()["capabilityChoices"])
        self.assertIn("admin_role", [r["id"] for r in choices.json()["roles"]])
        controller = next(route.endpoint.__self__ for route in self.app.routes
                          if getattr(route, "path", "").endswith("/security/reviews") and "POST" in route.methods)
        authorization = controller._authorization
        with patch.object(authorization, "evaluateSecurityChange", wraps=authorization.evaluateSecurityChange) as authorize:
            review = self.review(role_create())
        self.assertEqual(authorize.call_args.args[0].account_id, "admin")
        self.assertEqual(authorize.call_args.args[1], role_create())
        self.assertEqual(review["basisRevisions"], [])
        with sqlite3.connect(self.database) as db:
            self.assertEqual(db.execute("SELECT count(*) FROM roles").fetchone()[0], 3)
            self.assertEqual(db.execute("SELECT count(*) FROM security_audit_events").fetchone()[0], 0)
        with patch.object(authorization, "evaluateSecurityChange", wraps=authorization.evaluateSecurityChange) as reauthorize:
            response = self.confirm(review)
        self.assertEqual(reauthorize.call_args.args[0].account_id, "admin")
        self.assertEqual(reauthorize.call_args.args[1], role_create())
        self.assertEqual(response.status_code, 200, response.text)
        role = response.json()["change"]
        self.assertEqual(role["revision"], 0)
        role_id = role["roleId"]
        update = {"kind": "role", "operation": "update", "scope": SCOPE, "roleId": role_id,
                  "revision": 0, "name": "Updated reader", "businessRoleId": "viewer",
                  "capabilityIds": ["workspace_discover", "workspace_account_read", "administration_choices_read"]}
        updated = self.confirm(self.review(update))
        self.assertEqual(updated.status_code, 200, updated.text)
        self.assertEqual(updated.json()["change"]["revision"], 1)
        binding = {"kind": "binding", "operation": "assign", "scope": SCOPE, "roleId": role_id,
                   "principalKind": "account", "principalId": "target"}
        assigned = self.confirm(self.review(binding))
        self.assertEqual(assigned.status_code, 200, assigned.text)
        target, _ = self.login("target")
        self.assertEqual(target.get("/api/workspaces/w/administration/choices").status_code, 403)
        deletion = {"kind": "role", "operation": "delete", "scope": SCOPE, "roleId": role_id, "revision": 1}
        rejected = self.client.post(BASE + "/reviews", headers={"X-CSRF-Token": self.csrf}, json=deletion)
        self.assertEqual(rejected.status_code, 409, rejected.text)
        conflicting = {**binding, "roleId": "other_role"}
        rejected = self.client.post(BASE + "/reviews", headers={"X-CSRF-Token": self.csrf}, json=conflicting)
        self.assertEqual(rejected.status_code, 409, rejected.text)
        removed = self.confirm(self.review({**binding, "operation": "remove"}))
        self.assertEqual(removed.status_code, 200, removed.text)
        deleted = self.confirm(self.review(deletion))
        self.assertEqual(deleted.status_code, 200, deleted.text)
        with sqlite3.connect(self.database) as db:
            self.assertEqual(db.execute("SELECT count(*) FROM roles WHERE id=?", (role_id,)).fetchone()[0], 0)
            self.assertEqual(db.execute("SELECT count(*) FROM role_bindings WHERE role_id=?", (role_id,)).fetchone()[0], 0)
            self.assertEqual(db.execute("SELECT count(*) FROM security_audit_events").fetchone()[0], 5)
            self.assertEqual(db.execute("SELECT count(*) FROM workspace_invalidation_outbox").fetchone()[0], 10)

    def test_scope_authority_and_stale_review_are_rechecked(self) -> None:
        project, csrf = self.login("project_admin")
        project_scope = {"kind": "project", "resourceId": "project"}
        review = self.review(role_create(project_scope), project, csrf)
        result = self.confirm(review, project, csrf, "project_admin")
        self.assertEqual(result.status_code, 200, result.text)
        binding = {"kind": "binding", "operation": "assign", "scope": project_scope,
                   "roleId": result.json()["change"]["roleId"], "principalKind": "account", "principalId": "target"}
        assigned = self.confirm(self.review(binding, project, csrf), project, csrf, "project_admin")
        self.assertEqual(assigned.status_code, 200, assigned.text)
        for scope in (SCOPE, {"kind": "project", "resourceId": "other_project"}):
            response = project.post(BASE + "/reviews", headers={"X-CSRF-Token": csrf}, json=role_create(scope))
            self.assertEqual(response.status_code, 403, response.text)
        elevated = {**role_create(project_scope), "businessRoleId": "workspace_administrator"}
        self.assertEqual(project.post(BASE + "/reviews", headers={"X-CSRF-Token": csrf}, json=elevated).status_code, 403)
        excessive = {**role_create(), "capabilityIds": ["security_policy_manage"]}
        self.assertEqual(self.client.post(BASE + "/reviews", headers={"X-CSRF-Token": self.csrf}, json=excessive).status_code, 403)
        self.assertIn(self.client.post(BASE + "/reviews", json=role_create()).status_code, (403, 422))
        viewer, viewer_csrf = self.login("other")
        self.assertEqual(viewer.post(BASE + "/reviews", headers={"X-CSRF-Token": viewer_csrf}, json=role_create()).status_code, 403)
        stale = self.review(role_create())
        with sqlite3.connect(self.database) as db:
            db.execute("UPDATE roles SET revision=revision+1 WHERE id='other_role'")
        self.assertEqual(self.confirm(stale).status_code, 409)
        authority = self.review(role_create())
        with sqlite3.connect(self.database) as db:
            db.execute("UPDATE roles SET capability_ids=? WHERE id='admin_role'",
                       (json.dumps([c for c in ADMIN_CAPS if c != 'security_role_manage']),))
        self.assertEqual(self.confirm(authority).status_code, 403)
        with sqlite3.connect(self.database) as db:
            self.assertEqual(db.execute("SELECT count(*) FROM security_audit_events").fetchone()[0], 2)

    def test_security_catalog_authority_opens_administration_perspective(self) -> None:
        with sqlite3.connect(self.database) as db:
            db.execute("INSERT INTO role_bindings VALUES ('w', 'project_role', 'account', 'project_admin', 'workspace', 'w')")
            db.execute("UPDATE roles SET capability_ids=? WHERE id='project_role'", (json.dumps(ADMIN_CAPS + ["project_read"]),))
        project, _ = self.login("project_admin")
        response = project.get("/api/workspaces/w/discovery")
        self.assertEqual(response.status_code, 200, response.text)
        perspectives = {row["perspective"]: row["decision"] for row in response.json()["perspectives"]}
        self.assertEqual(perspectives["Administration"], "allowed")
        self.assertNotIn("security_candidates", ADMIN_CAPS)

    def test_confirmation_rechecks_bindings_and_effective_group_roles(self) -> None:
        with sqlite3.connect(self.database) as db:
            db.execute("INSERT INTO roles VALUES ('candidate', 'w', 'Candidate', 'viewer', 'workspace', 'w', ?, 0)",
                       (json.dumps(["workspace_discover"]),))
            db.execute("INSERT INTO security_groups VALUES ('group', 'w')")
            db.execute("INSERT INTO security_group_memberships VALUES ('w', 'group', 'target')")
        delete = {"kind": "role", "operation": "delete", "scope": SCOPE, "roleId": "candidate", "revision": 0}
        review = self.review(delete)
        with sqlite3.connect(self.database) as db:
            db.execute("INSERT INTO role_bindings VALUES ('w', 'candidate', 'security_group', 'group', 'workspace', 'w')")
        self.assertEqual(self.confirm(review).status_code, 409)
        with sqlite3.connect(self.database) as db:
            self.assertEqual(db.execute("SELECT count(*) FROM roles WHERE id='candidate'").fetchone()[0], 1)
            self.assertEqual(db.execute("SELECT count(*) FROM security_audit_events").fetchone()[0], 0)
        expired = self.review(role_create())
        with sqlite3.connect(self.database) as db:
            db.execute("UPDATE security_impact_reviews SET valid_until_utc='2000-01-01T00:00:00+00:00' WHERE id=?",
                       (expired["reviewId"],))
        self.assertEqual(self.confirm(expired).status_code, 409)
        same_role = {"kind": "binding", "operation": "assign", "scope": SCOPE, "roleId": "candidate",
                     "principalKind": "account", "principalId": "target"}
        self.assertEqual(self.confirm(self.review(same_role)).status_code, 200)
        conflicting = {**same_role, "principalKind": "security_group", "principalId": "group", "roleId": "other_role"}
        response = self.client.post(BASE + "/reviews", headers={"X-CSRF-Token": self.csrf}, json=conflicting)
        self.assertEqual(response.status_code, 409, response.text)
        last_admin = {"kind": "role", "operation": "update", "scope": SCOPE, "roleId": "admin_role", "revision": 0,
                      "name": "Former administrator", "businessRoleId": "viewer", "capabilityIds": ADMIN_CAPS}
        response = self.client.post(BASE + "/reviews", headers={"X-CSRF-Token": self.csrf}, json=last_admin)
        self.assertEqual(response.status_code, 409, response.text)

    def test_capability_disclosure_and_policy_restrictions(self) -> None:
        with sqlite3.connect(self.database) as db:
            db.execute("INSERT INTO security_policies VALUES ('policy', 'w', 'workspace', 'w', ?, 0)",
                       (json.dumps({"deniedFields": [{"action": "security_catalog_read", "field": "capabilities"}],
                                    "deniedCapabilities": ["workspace_account_read"]}),))
        catalog = self.client.get(BASE + "/choices")
        self.assertEqual(catalog.status_code, 200, catalog.text)
        self.assertNotIn("capabilityChoices", catalog.json())
        self.assertTrue(all("capabilityIds" not in role for role in catalog.json()["roles"]))
        change = {**role_create(), "capabilityIds": ["workspace_account_read"]}
        denied = self.client.post(BASE + "/reviews", headers={"X-CSRF-Token": self.csrf}, json=change)
        self.assertEqual(denied.status_code, 403, denied.text)


if __name__ == "__main__":
    unittest.main()
