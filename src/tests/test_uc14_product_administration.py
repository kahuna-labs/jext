"""UC-14 Product administration through the real ASGI application and SQLite.

Actor/start: a WorkspaceAdministrator, an existing Product and accounts with
distinct responsibilities and membership states. Evidence by flow step:
1-2. The browser creates, edits, archives and manages owners, recording the
     scoped commands, session cookie and CSRF evidence.
3. Scoped choices, eligibility and browser controls are checked against policy.
4. The server checks current authorization, eligibility and revisions; database
   assertions cover retained Product/account identities and participation.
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
SECRET = b"uc14-product-administration-key!"
BASE = "/api/workspaces/ws"


def seed_database(path: Path) -> None:
    with sqlite3.connect(path) as db:
        for schema in ("sqlite_schema.sql", "sqlite_project_workflow_rules_schema.sql"):
            db.executescript((ROOT / "backend/persistence" / schema).read_text())
        db.executemany("INSERT INTO schema_migrations VALUES (?, ?)", SQLITE_MIGRATION_CHECKSUMS.items())
        db.execute("INSERT INTO workspaces VALUES ('ws', 'Workspace', 40, 0)")
        people = (("admin", "workspace_administrator", 1, 1),
                  ("owner", "product_owner", 1, 1),
                  ("member", "contributor", 1, 1),
                  ("inactive", "product_owner", 0, 1),
                  ("former", "product_owner", 1, 0))
        for actor, role, active, member_active in people:
            db.execute("INSERT INTO accounts VALUES (?, ?, ?, 'unused', ?, 0)",
                       (actor, actor.title(), f"{actor}@example.test", active))
            db.execute("INSERT INTO workspace_memberships VALUES ('ws', ?, ?, 40)", (actor, member_active))
            db.execute("INSERT INTO account_sessions VALUES (?, ?, 'attempt', ?, '2099-01-01T00:00:00+00:00', 0)",
                       (f"session-{actor}", actor, hashlib.sha256(f"token-{actor}".encode()).hexdigest()))
            db.execute("INSERT INTO roles VALUES (?, 'ws', ?, ?, 'workspace', 'ws', ?, 0)",
                       (f"role-{actor}", actor, role, json.dumps(list(AUTHORIZATION_ACTION_RULES))))
            db.execute("INSERT INTO role_bindings VALUES ('ws', ?, 'account', ?, 'workspace', 'ws')", (f"role-{actor}", actor))
        db.execute("INSERT INTO products VALUES ('product', 'ws', 'Original', 'Goal', 'Summary', 0, 0)")
        db.execute("INSERT INTO teams VALUES ('team', 'ws', 'Team', 0)")
        db.execute("INSERT INTO projects VALUES ('project', 'ws', 'product', 'P', 'Project', 0)")
        db.execute("INSERT INTO project_team_associations VALUES ('project', 'ws', 'team')")


class ProductAdministrationTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(prefix="jext-uc14-")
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

    def test_product_lifecycle_and_owner_associations(self):
        choice = self.client.get(BASE + "/administration/choices")
        self.assertEqual(choice.status_code, 200, choice.text)
        self.assertTrue(any(p["id"] == "product" for p in choice.json()["products"]))
        controller = next(route.endpoint.__self__ for route in self.client.app.routes
                          if getattr(route, "path", None) == "/api/workspaces/{workspace_id}/administration/changes")
        with patch.object(controller._authorization, "evaluate", wraps=controller._authorization.evaluate) as authorize:
            created = self.change({"operation": "product_create", "name": "New", "goal": "Outcome", "summary": "Description"})
        self.assertTrue(any(call.args[1] == "product_create" and call.kwargs["principal_id"] == "admin"
                            and call.args[0].workspace_id == "ws" for call in authorize.call_args_list))
        self.assertEqual(created.status_code, 200, created.text)
        product = created.json()["productId"]
        self.assertEqual(created.json()["productRevision"], 0)
        edited = self.change({"operation": "product_edit", "productId": product, "revision": 0,
                              "fields": {"name": "Renamed", "goal": "New outcome", "summary": "New description"}})
        self.assertEqual(edited.status_code, 200, edited.text)
        self.assertEqual(edited.json()["productRevision"], 1)
        # This existing Product has a Project, so the ownership check can
        # prove that adding its owner does not admit them to that Project.
        owner_product = "product"
        path = BASE + f"/administration/products/{owner_product}/owners"
        owner_read = self.client.get(path)
        self.assertEqual(owner_read.status_code, 200, owner_read.text)
        self.assertEqual(owner_read.json()["owners"], [])
        self.assertEqual([c["accountId"] for c in owner_read.json()["candidates"]], ["owner"])
        self.assertNotIn("unused", owner_read.text)
        bindings = self.rows("SELECT * FROM role_bindings ORDER BY role_id")
        added = self.change({"operation": "product_owner_add", "productId": owner_product, "accountId": "owner",
                             "revision": 0, "candidateRevision": 0})
        self.assertEqual(added.status_code, 200, added.text)
        self.assertEqual(added.json()["productRevision"], 1)
        owners = self.client.get(path).json()
        self.assertEqual([o["accountId"] for o in owners["owners"]], ["owner"])
        self.assertEqual(owners["candidates"], [])
        self.assertEqual(self.rows("SELECT * FROM team_memberships"), [])
        self.actor("owner")
        discovery = self.client.get(BASE + "/discovery")
        self.assertEqual(discovery.status_code, 200, discovery.text)
        self.assertFalse(any(p["id"] == "project" for p in discovery.json()["projects"]))
        self.actor("admin")
        association = owners["owners"][0]
        removal = {"operation": "product_owner_remove", "productId": owner_product, "accountId": "owner",
                   "revision": 1, "associationId": association["associationId"],
                   "associationRevision": association["associationRevision"]}
        self.assertEqual(self.change({**removal, "associationId": "wrong"}).status_code, 409)
        self.assertEqual(self.change({**removal, "associationRevision": 1}).status_code, 409)
        self.assertEqual([o["accountId"] for o in self.client.get(path).json()["owners"]], ["owner"])
        removed = self.change({"operation": "product_owner_remove", "productId": owner_product, "accountId": "owner",
                               "revision": 1, "associationId": association["associationId"],
                               "associationRevision": association["associationRevision"]})
        self.assertEqual(removed.status_code, 200, removed.text)
        self.assertEqual(removed.json()["productRevision"], 2)
        self.assertEqual(self.client.get(path).json()["owners"], [])
        self.assertEqual(self.rows("SELECT active FROM accounts WHERE id='owner'"), [(1,)])
        self.assertEqual(self.rows("SELECT * FROM role_bindings ORDER BY role_id"), bindings)
        archived = self.change({"operation": "product_archive", "productId": product, "revision": 1})
        self.assertEqual(archived.status_code, 200, archived.text)
        self.assertEqual(self.rows(f"SELECT name, goal, summary, archived, revision FROM products WHERE id='{product}'"),
                         [("Renamed", "New outcome", "New description", 1, 2)])
        self.assertEqual(self.rows("SELECT action FROM security_audit_events ORDER BY rowid"),
                         [("product_create",), ("product_edit",), ("product_owner_add",), ("product_owner_remove",), ("product_archive",)])
        self.assertGreaterEqual(len(self.rows("SELECT * FROM workspace_invalidation_outbox WHERE kind='administration.product.changed'")), 5)

    def test_authority_eligibility_and_conflicts_are_rechecked(self):
        intent = {"operation": "product_owner_add", "productId": "product", "accountId": "owner", "revision": 0, "candidateRevision": 0}
        self.client.headers["X-CSRF-Token"] = "bad"
        self.assertEqual(self.change(intent).status_code, 403)
        self.actor("admin")
        self.assertEqual(self.change({**intent, "revision": 1}).status_code, 409)
        self.assertEqual(self.change({**intent, "candidateRevision": 1}).status_code, 409)
        for actor in ("member", "inactive", "former"):
            self.assertEqual(self.change({**intent, "accountId": actor}).status_code, 409)
        self.actor("member")
        self.assertEqual(self.client.get(BASE + "/administration/choices").status_code, 403)
        self.assertEqual(self.change(intent).status_code, 403)
        self.actor("admin")
        self.assertEqual([c["accountId"] for c in self.client.get(BASE + "/administration/products/product/owners").json()["candidates"]], ["owner"])
        with sqlite3.connect(self.database) as db:
            db.execute("DELETE FROM role_bindings WHERE principal_id='owner'")
        self.assertEqual(self.change(intent).status_code, 409)
        self.assertEqual(self.rows("SELECT * FROM product_owners"), [])
        self.assertEqual(self.rows("SELECT revision FROM products WHERE id='product'"), [(0,)])
        self.assertEqual(self.rows("SELECT * FROM security_audit_events"), [])
        self.assertEqual(self.rows("SELECT * FROM workspace_invalidation_outbox"), [])

    def test_scoped_field_relationship_and_candidate_decisions(self):
        policy = {"deniedFields": [{"action": "product_create", "field": "summary"},
                                    {"action": "product_edit", "field": "goal"}],
                  "deniedRelationships": [{"action": "product_owner_add", "relationship": "owner"},
                                          {"action": "product_owner_remove", "relationship": "owner"}]}
        with sqlite3.connect(self.database) as db:
            db.execute("INSERT INTO security_policies VALUES ('product-policy', 'ws', 'workspace', 'ws', ?, 0)",
                       (json.dumps(policy),))
        response = self.client.get(BASE + "/administration/choices", params={
            "resourceType": "product", "resourceId": "product", "productId": "product"})
        self.assertEqual(response.status_code, 200, response.text)
        controls = response.json()["controls"]
        def decision(action, field=None, relationship=None):
            return next(c["decision"] for c in controls if c["action"] == action and
                        c["field"] == field and c["relationship"] == relationship)
        self.assertEqual(decision("product_create"), "allowed")
        self.assertEqual(decision("product_create", "summary"), "denied")
        self.assertEqual(decision("product_edit"), "allowed")
        self.assertEqual(decision("product_edit", "goal"), "denied")
        self.assertEqual(decision("product_owner_add"), "allowed")
        self.assertEqual(decision("product_owner_add", relationship="owner"), "denied")
        self.assertEqual(self.change({"operation": "product_create", "name": "Blocked", "goal": "", "summary": ""}).status_code, 403)
        self.assertEqual(self.change({"operation": "product_edit", "productId": "product", "revision": 0,
                                      "fields": {"goal": "Blocked"}}).status_code, 403)
        self.assertEqual(self.change({"operation": "product_owner_add", "productId": "product", "accountId": "owner",
                                      "revision": 0, "candidateRevision": 0}).status_code, 403)
        with sqlite3.connect(self.database) as db:
            db.execute("UPDATE security_policies SET settings=? WHERE id='product-policy'",
                       (json.dumps({"deniedCapabilities": ["product_owner_candidate_read"]}),))
        directory = self.client.get(BASE + "/administration/choices", params={
            "resourceType": "product", "resourceId": "product", "productId": "product"})
        self.assertEqual(directory.status_code, 200, directory.text)
        self.assertNotIn("productOwnerCandidates", directory.json())
        candidates = self.client.get(BASE + "/administration/choices", params={"productId": "product"})
        self.assertEqual(candidates.status_code, 403, candidates.text)
        self.assertEqual(self.rows("SELECT revision FROM products WHERE id='product'"), [(0,)])

    def test_required_cue_failure_rolls_back_product_change(self):
        with sqlite3.connect(self.database) as db:
            db.execute("CREATE TRIGGER uc14_fail_cue BEFORE INSERT ON workspace_invalidation_outbox BEGIN SELECT RAISE(ABORT, 'cue failure'); END")
        result = self.change({"operation": "product_owner_add", "productId": "product", "accountId": "owner", "revision": 0, "candidateRevision": 0})
        self.assertGreaterEqual(result.status_code, 400, result.text)
        self.assertEqual(self.rows("SELECT * FROM product_owners"), [])
        self.assertEqual(self.rows("SELECT revision FROM products WHERE id='product'"), [(0,)])
        self.assertEqual(self.rows("SELECT * FROM security_audit_events"), [])
        self.assertEqual(self.rows("SELECT * FROM workspace_invalidation_outbox"), [])


if __name__ == "__main__":
    unittest.main()
