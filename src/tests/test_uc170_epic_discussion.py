"""UC-170: real protected routes and SQLite discussion persistence.

Install the application requirements and tests/requirements-uc170.txt, and
use SQLite 3.51.3 or newer as required by the application.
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

from argon2 import PasswordHasher
from fastapi.testclient import TestClient

from backend.app import create_app
from backend.config.runtime_contracts import SQLITE_MIGRATION_CHECKSUMS


ROOT = Path(__file__).resolve().parents[1]
PATH = "/api/workspaces/w/work/epic/e/discussion"
READ_CAPS = ["product_read", "discussion_read", "workspace_account_read"]


class EpicDiscussionTest(unittest.TestCase):
    def setUp(self) -> None:
        self.temp = tempfile.TemporaryDirectory(prefix="jext-uc170-")
        self.addCleanup(self.temp.cleanup)
        self.database = Path(self.temp.name) / "test.sqlite3"
        with sqlite3.connect(self.database) as db:
            for name in ("sqlite_schema.sql", "sqlite_project_workflow_rules_schema.sql"):
                db.executescript((ROOT / "backend/persistence" / name).read_text())
            db.executemany("INSERT INTO schema_migrations VALUES (?, ?)", SQLITE_MIGRATION_CHECKSUMS.items())
            db.execute("INSERT INTO workspaces VALUES ('w', 'Workspace', 40, 0)")
            db.execute("INSERT INTO accounts VALUES (?, ?, ?, ?, 1, 0)",
                       ("owner", "Owner", "owner@example.test", PasswordHasher().hash("test password")))
            db.execute("INSERT INTO workspace_memberships VALUES ('w', 'owner', 1, NULL)")
            db.execute("INSERT INTO products VALUES ('p', 'w', 'Product', '', '', 0, 0)")
            db.execute("INSERT INTO products VALUES ('other', 'w', 'Other', '', '', 0, 0)")
            db.execute("INSERT INTO product_owners VALUES ('po', 'p', 'w', 'owner', 0)")
            db.execute("INSERT INTO initiatives VALUES ('i', 'p', 'Initiative', '', '', NULL, 0)")
            db.execute("INSERT INTO epics VALUES ('e', 'p', 'i', NULL, 'E-1', 'Epic', '', '', 'now', NULL, 3)")
            db.execute("INSERT INTO epics VALUES ('e2', 'p', 'i', NULL, 'E-2', 'Other Epic', '', '', 'next', NULL, 0)")
            db.execute("INSERT INTO roles VALUES ('r', 'w', 'Owner', 'product_owner', 'workspace', 'w', ?, 0)",
                       (json.dumps(READ_CAPS + ["comment_create"]),))
            db.execute("INSERT INTO role_bindings VALUES ('w', 'r', 'account', 'owner', 'workspace', 'w')")
            db.executemany("INSERT INTO work_messages VALUES (?, 'e', NULL, 'owner', ?, NULL, ?)", [
                ("b", "second", "2025-01-01T00:00:00+00:00"),
                ("a", "first", "2025-01-01T00:00:00+00:00"),
            ])
            db.execute("INSERT INTO work_messages VALUES ('other-message', 'e2', NULL, 'owner', 'Other discussion', NULL, '2025-01-01T00:00:00+00:00')")
        env = {
            "JEXT_DATABASE_PATH": str(self.database), "JEXT_TRUSTED_ORIGINS": "https://testserver",
            "JEXT_SESSION_COOKIE_NAME": "jext_session", "JEXT_SESSION_LIFETIME_SECONDS": "3600",
            "JEXT_RECOVERY_LIFETIME_SECONDS": "3600",
            "JEXT_SESSION_CSRF_SECRET": base64.urlsafe_b64encode(b"s" * 32).decode().rstrip("="),
            "JEXT_ALLOCATION_CHOICES_PATH": "/api/workspaces/{workspace_id}/allocation-choices",
        }
        environment = patch.dict(os.environ, env)
        environment.start()
        self.addCleanup(environment.stop)
        self.client = TestClient(create_app(), base_url="https://testserver")
        self.client.__enter__()
        self.addCleanup(self.client.__exit__, None, None, None)
        login = self.client.post("/api/session/sign-in", headers={"Origin": "https://testserver"},
                                 json={"email": "owner@example.test", "password": "test password", "attemptId": "attempt"})
        self.assertEqual(login.status_code, 200, login.text)
        self.csrf = login.headers["X-CSRF-Token"]

    def change_capabilities(self, capabilities: list[str]) -> None:
        with sqlite3.connect(self.database) as db:
            db.execute("UPDATE roles SET capability_ids = ?, revision = revision + 1 WHERE id = 'r'", (json.dumps(capabilities),))

    def test_epic_discussion_uses_authorized_content_scope(self) -> None:
        controller = next(route.endpoint.__self__ for route in self.client.app.routes
                          if getattr(route, "path", "") == "/api/workspaces/{workspace_id}/work/{object_type}/{object_id}/discussion"
                          and "GET" in route.methods)
        content = controller._authorized_content
        with patch.object(content, "readDiscussionInSession", wraps=content.readDiscussionInSession) as read:
            result = self.client.get(PATH, params={"productId": "p"})
            self.assertEqual(result.status_code, 200, result.text)
            read.assert_called_once()
            self.assertEqual((read.call_args.kwargs["product_id"], read.call_args.kwargs["object_id"]), ("p", "e"))

    def test_epic_read_and_confirmed_comment(self) -> None:
        read = self.client.get(PATH, params={"productId": "p"})
        self.assertEqual(read.status_code, 200, read.text)
        result = read.json()
        self.assertEqual([m["id"] for m in result["messages"]], ["a", "b"])
        self.assertEqual(result["messages"][0]["authorUsername"], "Owner")
        self.assertEqual(result["postingControl"]["decision"], "allowed")
        self.assertEqual(result["postingControl"]["resourceRevision"], 3)
        body = {"body": "A confirmed comment", "flag": None, "revision": 3, "context": {"productId": "p"}}
        post = self.client.post(PATH, headers={"X-CSRF-Token": self.csrf}, json=body)
        self.assertEqual(post.status_code, 200, post.text)
        confirmed = post.json()
        self.assertEqual((confirmed["ownerType"], confirmed["ownerId"], confirmed["authorId"], confirmed["body"]),
                         ("epic", "e", "owner", body["body"]))
        reread = self.client.get(PATH, params={"productId": "p"})
        self.assertEqual(reread.status_code, 200, reread.text)
        self.assertEqual(reread.json()["messages"][-1]["id"], confirmed["id"])

        for request in (
            {**body, "body": "   "}, {**body, "revision": 2},
            {**body, "context": {"productId": "other"}}, {**body, "flag": "review"},
        ):
            self.assertIn(self.client.post(PATH, headers={"X-CSRF-Token": self.csrf}, json=request).status_code, (403, 404, 409, 422))
        self.assertEqual(self.client.post(PATH, json=body).status_code, 403)
        self.assertEqual(self.client.get(PATH.replace("/epic/", "/story/"), params={"productId": "p"}).status_code, 422)
        with sqlite3.connect(self.database) as db:
            self.assertEqual(db.execute("SELECT count(*) FROM work_messages WHERE epic_id = 'e'").fetchone()[0], 3)
        other = self.client.get(PATH.replace("/e/", "/e2/"), params={"productId": "p"})
        self.assertEqual([message["body"] for message in other.json()["messages"]], ["Other discussion"])

        self.change_capabilities(READ_CAPS)
        read_only = self.client.get(PATH, params={"productId": "p"})
        self.assertEqual(read_only.status_code, 200, read_only.text)
        self.assertEqual(read_only.json()["postingControl"]["decision"], "denied")
        self.assertEqual(self.client.post(PATH, headers={"X-CSRF-Token": self.csrf}, json=body).status_code, 403)
        self.change_capabilities(["product_read", "workspace_account_read", "comment_create"])
        self.assertEqual(self.client.get(PATH, params={"productId": "p"}).status_code, 403)
        self.change_capabilities(["product_read", "discussion_read", "comment_create"])
        no_author_name = self.client.get(PATH, params={"productId": "p"})
        self.assertEqual(no_author_name.status_code, 200, no_author_name.text)
        self.assertIsNone(no_author_name.json()["messages"][0]["authorUsername"])
        with sqlite3.connect(self.database) as db:
            db.execute("UPDATE roles SET business_role = 'workspace_administrator' WHERE id = 'r'")
        self.assertEqual(self.client.get(PATH, params={"productId": "p"}).status_code, 403)


if __name__ == "__main__":
    unittest.main()
