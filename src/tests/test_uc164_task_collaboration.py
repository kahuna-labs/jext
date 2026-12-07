"""UC-164: task discussion through protected routes and real SQLite state."""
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
PASSWORD = "correct horse battery staple"
CAPABILITIES = ["workspace_discover", "live_subscribe", "personal_arrangement_read", "project_read", "team_read",
                "sprint_read", "delivery_work_read", "product_read", "discussion_read", "comment_create",
                "workspace_account_read"]
PATH = "/api/workspaces/w/work/task/t/discussion"
CONTEXT = {"projectId": "pr", "sprintId": "sp"}


def seed(path: Path) -> None:
    with sqlite3.connect(path) as db:
        for name in ("sqlite_schema.sql", "sqlite_project_workflow_rules_schema.sql"):
            db.executescript((ROOT / "backend/persistence" / name).read_text())
        db.executemany("INSERT INTO schema_migrations VALUES (?, ?)", SQLITE_MIGRATION_CHECKSUMS.items())
        db.execute("INSERT INTO workspaces VALUES ('w', 'Workspace', 40, 0)")
        hashed = PasswordHasher().hash(PASSWORD)
        for actor, role in (("manager", "delivery_manager"), ("assigned", "contributor"),
                            ("other", "contributor"), ("owner", "product_owner"), ("outsider", "contributor")):
            db.execute("INSERT INTO accounts VALUES (?, ?, ?, ?, 1, 0)", (actor, actor.title(), actor + "@example.test", hashed))
            db.execute("INSERT INTO workspace_memberships VALUES ('w', ?, 1, 40)", (actor,))
            db.execute("INSERT INTO roles VALUES (?, 'w', ?, ?, 'workspace', 'w', ?, 0)",
                       (actor + "-role", actor, role, json.dumps(CAPABILITIES)))
            db.execute("INSERT INTO role_bindings VALUES ('w', ?, 'account', ?, 'workspace', 'w')", (actor + "-role", actor))
        db.execute("INSERT INTO products VALUES ('p', 'w', 'Product', '', '', 0, 0)")
        db.execute("INSERT INTO product_owners VALUES ('po', 'p', 'w', 'owner', 0)")
        db.execute("INSERT INTO teams VALUES ('team', 'w', 'Team', 0)")
        db.executemany("INSERT INTO team_memberships VALUES ('w', 'team', ?)", [(a,) for a in ("manager", "assigned", "other", "owner")])
        db.execute("INSERT INTO projects VALUES ('pr', 'w', 'p', 'PR', 'Project', 0)")
        db.execute("INSERT INTO project_team_associations VALUES ('pr', 'w', 'team')")
        db.execute("INSERT INTO initiatives VALUES ('i', 'p', 'Initiative', '', '', NULL, 0)")
        db.execute("INSERT INTO epics VALUES ('e', 'p', 'i', 'pr', 'E-1', 'Epic', '', '', 'now', NULL, 0)")
        db.execute("INSERT INTO stories VALUES ('s', 'p', 'e', 'pr', NULL, 'S-1', 'Story', '', '', '', 'now', NULL, 0, NULL, 0)")
        db.execute("INSERT INTO tasks VALUES ('t', 's', 'T-1', 'Delivery Task', '', '', 3, 'in_progress', 20, 0, 'assigned', 0, 0, NULL, 0)")
        db.execute("INSERT INTO sprints VALUES ('sp', 'w', 'pr', 'Sprint', '', '2020-01-01', '2020-01-14', 20, 'active', 0)")
        db.execute("INSERT INTO sprint_teams VALUES ('sp', 'team')")
        db.execute("INSERT INTO sprint_stories VALUES ('sp', 's', '2020-01-01T00:00:00+00:00', NULL, 0)")
        db.execute("INSERT INTO sprint_tasks VALUES ('sp', 't', 's', '2020-01-01T00:00:00+00:00', NULL, 0)")


def environment(path: Path, origin: str = "https://testserver") -> dict[str, str]:
    return {"JEXT_DATABASE_PATH": str(path), "JEXT_TRUSTED_ORIGINS": origin,
            "JEXT_SESSION_COOKIE_NAME": "jext_session", "JEXT_SESSION_LIFETIME_SECONDS": "3600",
            "JEXT_RECOVERY_LIFETIME_SECONDS": "3600",
            "JEXT_SESSION_CSRF_SECRET": base64.urlsafe_b64encode(b"s" * 32).decode().rstrip("="),
            "JEXT_ALLOCATION_CHOICES_PATH": "/api/workspaces/{workspace_id}/allocation-choices"}


class TaskCollaborationTest(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory(prefix="jext-uc164-")
        self.addCleanup(self.tmp.cleanup)
        self.database = Path(self.tmp.name) / "db.sqlite"
        seed(self.database)
        env = patch.dict(os.environ, environment(self.database))
        env.start()
        self.addCleanup(env.stop)
        self.client = TestClient(create_app(), base_url="https://testserver", raise_server_exceptions=False)
        self.client.__enter__()
        self.addCleanup(self.client.__exit__, None, None, None)

    def login(self, actor: str) -> dict[str, str]:
        self.client.cookies.clear()
        response = self.client.post("/api/session/sign-in", headers={"Origin": "https://testserver"},
                                    json={"email": actor + "@example.test", "password": PASSWORD, "attemptId": actor})
        self.assertEqual(response.status_code, 200, response.text)
        return {"X-CSRF-Token": response.headers["X-CSRF-Token"]}

    def read(self):
        return self.client.get(PATH, params=CONTEXT)

    def test_task_discussion_uses_authorized_content_scope(self) -> None:
        self.login("assigned")
        controller = next(route.endpoint.__self__ for route in self.client.app.routes
                          if getattr(route, "path", "") == "/api/workspaces/{workspace_id}/work/{object_type}/{object_id}/discussion"
                          and "GET" in route.methods)
        content = controller._authorized_content
        with patch.object(content, "readDiscussionInSession", wraps=content.readDiscussionInSession) as read:
            result = self.read()
            self.assertEqual(result.status_code, 200, result.text)
            read.assert_called_once()
            self.assertEqual((read.call_args.kwargs["project_id"], read.call_args.kwargs["sprint_id"],
                              read.call_args.kwargs["object_id"]), ("pr", "sp", "t"))

    def post(self, headers: dict[str, str], body: str, *, flag: str | None = None, revision: int = 0, context=CONTEXT):
        return self.client.post(PATH, headers=headers, json={"body": body, "flag": flag, "revision": revision, "context": context})

    def test_roles_review_and_confirmed_history(self) -> None:
        for actor, allowed in (("other", False), ("owner", False), ("assigned", True), ("manager", True)):
            headers = self.login(actor)
            read = self.read()
            self.assertEqual(read.status_code, 200, read.text)
            self.assertEqual(read.json()["postingControl"]["decision"], "allowed" if allowed else "denied")
            posted = self.post(headers, actor + " before review")
            self.assertEqual(posted.status_code, 200 if allowed else 403, posted.text)
            if allowed:
                self.assertEqual((posted.json()["ownerType"], posted.json()["ownerId"], posted.json()["authorId"]), ("task", "t", actor))

        self.login("outsider")
        self.assertEqual(self.read().status_code, 403)
        with sqlite3.connect(self.database) as db:
            db.execute("UPDATE tasks SET workflow_status='review', revision=1 WHERE id='t'")
        for actor in ("other", "owner"):
            headers = self.login(actor)
            read = self.read()
            self.assertEqual(read.status_code, 200, read.text)
            self.assertEqual((read.json()["postingControl"]["decision"], read.json()["postingControl"]["resourceRevision"]), ("allowed", 1))
            posted = self.post(headers, actor + " review", flag="review", revision=1)
            self.assertEqual(posted.status_code, 200, posted.text)
            self.assertEqual((posted.json()["authorId"], posted.json()["body"], posted.json()["flag"]), (actor, actor + " review", "review"))
            history = self.read().json()["messages"]
            self.assertEqual(history[-1]["id"], posted.json()["id"])
        with sqlite3.connect(self.database) as db:
            messages = db.execute("SELECT task_id, author_id, body, flag FROM work_messages ORDER BY rowid").fetchall()
        self.assertEqual(messages, [("t", "assigned", "assigned before review", None),
                                    ("t", "manager", "manager before review", None),
                                    ("t", "other", "other review", "review"),
                                    ("t", "owner", "owner review", "review")])

    def test_current_authority_validation_and_scope(self) -> None:
        headers = self.login("assigned")
        self.assertEqual(self.post({}, "No CSRF").status_code, 403)
        self.assertEqual(self.post(headers, "   ").status_code, 422)
        self.assertEqual(self.post(headers, "Wrong revision", revision=1).status_code, 409)
        self.assertEqual(self.post(headers, "Not in review", flag="review").status_code, 422)
        self.assertNotEqual(self.post(headers, "Wrong sprint", context={"projectId": "pr", "sprintId": "other"}).status_code, 200)
        self.assertEqual(self.client.post(PATH.replace("/task/t/", "/story/s/"), headers=headers,
                         json={"body": "Story", "flag": None, "revision": 0, "context": CONTEXT}).status_code, 422)
        with sqlite3.connect(self.database) as db:
            db.execute("UPDATE roles SET capability_ids=? WHERE id='assigned-role'", (json.dumps([c for c in CAPABILITIES if c != "comment_create"]),))
        self.assertEqual(self.read().json()["postingControl"]["decision"], "denied")
        self.assertEqual(self.post(headers, "Removed authority").status_code, 403)
        with sqlite3.connect(self.database) as db:
            self.assertEqual(db.execute("SELECT count(*) FROM work_messages").fetchone()[0], 0)
            db.execute("UPDATE roles SET capability_ids=? WHERE id='assigned-role'", (json.dumps([c for c in CAPABILITIES if c != "discussion_read"]),))
        self.assertEqual(self.read().status_code, 403)


if __name__ == "__main__":
    unittest.main()
