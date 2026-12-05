"""UC-153: Product content mutations through the real protected API and SQLite."""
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
from sqlalchemy.exc import IntegrityError

from backend.app import create_app
from backend.config.runtime_contracts import SQLITE_MIGRATION_CHECKSUMS

ROOT = Path(__file__).resolve().parents[1]
BASE = "/api/workspaces/w/products/p"
PASSWORD = "correct horse battery staple"
CAPABILITIES = ["workspace_discover", "product_read", "product_content_create", "product_content_update", "product_split", "product_delete"]


def environment(path: Path, origin: str = "https://testserver") -> dict[str, str]:
    return {"JEXT_DATABASE_PATH": str(path), "JEXT_TRUSTED_ORIGINS": origin,
            "JEXT_SESSION_COOKIE_NAME": "jext_session", "JEXT_SESSION_LIFETIME_SECONDS": "3600",
            "JEXT_RECOVERY_LIFETIME_SECONDS": "3600",
            "JEXT_SESSION_CSRF_SECRET": base64.urlsafe_b64encode(b"s" * 32).decode().rstrip("="),
            "JEXT_ALLOCATION_CHOICES_PATH": "/api/workspaces/{workspace_id}/allocation-choices"}


def seed(path: Path) -> None:
    with sqlite3.connect(path) as db:
        for name in ("sqlite_schema.sql", "sqlite_project_workflow_rules_schema.sql"):
            db.executescript((ROOT / "backend/persistence" / name).read_text())
        db.executemany("INSERT INTO schema_migrations VALUES (?, ?)", SQLITE_MIGRATION_CHECKSUMS.items())
        db.execute("INSERT INTO workspaces VALUES ('w', 'Workspace', 40, 0)")
        hashed = PasswordHasher().hash(PASSWORD)
        for actor in ("owner", "outsider"):
            db.execute("INSERT INTO accounts VALUES (?, ?, ?, ?, 1, 0)", (actor, actor.title(), actor + "@example.test", hashed))
            db.execute("INSERT INTO workspace_memberships VALUES ('w', ?, 1, NULL)", (actor,))
            db.execute("INSERT INTO roles VALUES (?, 'w', ?, 'product_owner', 'workspace', 'w', ?, 0)",
                       (actor + "-role", actor, json.dumps(CAPABILITIES)))
            db.execute("INSERT INTO role_bindings VALUES ('w', ?, 'account', ?, 'workspace', 'w')", (actor + "-role", actor))
        db.execute("INSERT INTO products VALUES ('p', 'w', 'Product', '', '', 0, 0)")
        db.execute("INSERT INTO products VALUES ('other', 'w', 'Other Product', '', '', 0, 0)")
        db.execute("INSERT INTO product_owners VALUES ('ownership', 'p', 'w', 'owner', 0)")
        db.execute("INSERT INTO product_owners VALUES ('other-ownership', 'other', 'w', 'outsider', 0)")
        db.execute("INSERT INTO initiatives VALUES ('i', 'p', 'Initiative', '', '', 0, 0)")
        db.execute("INSERT INTO epics VALUES ('e', 'p', 'i', NULL, 'E-1', 'Epic', '', '', 'now', 0, 0)")
        db.execute("INSERT INTO stories VALUES ('s', 'p', 'e', NULL, NULL, 'S-1', 'Story', '', '', '', 'now', 0, 0, NULL, 0)")
        db.execute("INSERT INTO tasks VALUES ('t', 's', 'T-1', 'Task', 'Original description', '', NULL, 'backlog', 0, 0, NULL, 0, 0, NULL, 0)")


class ProductContentTest(unittest.TestCase):
    def setUp(self) -> None:
        self.temp = tempfile.TemporaryDirectory(prefix="jext-uc153-")
        self.addCleanup(self.temp.cleanup)
        self.database = Path(self.temp.name) / "db.sqlite"
        seed(self.database)
        env = patch.dict(os.environ, environment(self.database))
        env.start()
        self.addCleanup(env.stop)
        self.client = TestClient(create_app(), base_url="https://testserver")
        self.client.__enter__()
        self.addCleanup(self.client.__exit__, None, None, None)
        self.login("owner")

    def login(self, actor: str) -> None:
        response = self.client.post("/api/session/sign-in", headers={"Origin": "https://testserver"},
            json={"email": actor + "@example.test", "password": PASSWORD, "attemptId": actor})
        self.assertEqual(response.status_code, 200, response.text)
        self.headers = {"X-CSRF-Token": response.headers["X-CSRF-Token"]}

    def create(self, kind: str, parent: str, fields: dict):
        return self.client.post(BASE + "/objects/" + kind, headers=self.headers, json={"parentId": parent, "fields": fields})

    def delete(self, kind: str, identity: str, revision: int = 0):
        return self.client.request("DELETE", BASE + f"/objects/{kind}/{identity}", headers=self.headers,
                                   json={"expectedRevision": revision})

    def test_creation_edit_and_authority(self) -> None:
        rows = [
            ("initiative", "p", {"title": "New Initiative", "description": "", "notes": ""}),
            ("epic", "i", {"workKey": "E-2", "title": "New Epic", "description": "", "businessValue": "", "horizon": "next"}),
            ("story", "e", {"workKey": "S-2", "title": "New Story", "narrative": "", "description": "", "acceptanceCriteria": "", "horizon": "now"}),
            ("task", "s", {"workKey": "T-2", "title": "New Task", "description": "", "completionCriteria": ""}),
        ]
        for kind, parent, fields in rows:
            response = self.create(kind, parent, fields)
            self.assertEqual(response.status_code, 200, response.text)
            body = response.json()
            self.assertEqual((body["objectType"], body["parentId"], body["revision"], body["created"]), (kind, parent, 0, True))
            read = self.client.get(BASE + f"/objects/{kind}/{body['objectId']}")
            self.assertEqual(read.status_code, 200, read.text)
            self.assertEqual(read.json()["title"], fields["title"])
            if kind == "task":
                self.assertEqual((read.json()["taskPoints"], read.json()["workflowStatus"], read.json()["completionPercentage"]), (None, "backlog", 0))
        edit = self.client.patch(BASE + "/objects/story/s", headers=self.headers,
                                 json={"fields": {"title": "Edited Story"}, "expectedRevision": 0})
        self.assertEqual(edit.status_code, 200, edit.text)
        self.assertEqual((edit.json()["objectId"], edit.json()["revision"]), ("s", 1))
        self.assertEqual(self.client.patch(BASE + "/objects/story/s", headers=self.headers,
                         json={"fields": {"title": "Stale"}, "expectedRevision": 0}).status_code, 409)
        self.assertEqual(self.create("task", "missing", rows[-1][2]).status_code, 404)
        self.assertEqual(self.client.patch(BASE + "/objects/story/s", json={"fields": {"title": "No CSRF"}, "expectedRevision": 1}).status_code, 403)
        with sqlite3.connect(self.database) as db:
            db.execute("INSERT INTO security_policies VALUES ('field-policy', 'w', 'workspace', 'w', ?, 0)",
                       (json.dumps({"deniedFields": [{"action": "product_content_update", "field": "title"}]}),))
        self.assertEqual(self.client.patch(BASE + "/objects/story/s", headers=self.headers,
                         json={"fields": {"title": "Denied"}, "expectedRevision": 1}).status_code, 403)
        self.login("outsider")
        self.assertEqual(self.create("task", "s", rows[-1][2]).status_code, 403)
        with sqlite3.connect(self.database) as db:
            self.assertEqual(db.execute("SELECT title, revision FROM stories WHERE id='s'").fetchone(), ("Edited Story", 1))
            self.assertEqual(db.execute("SELECT count(*) FROM sprint_tasks").fetchone()[0], 0)
            self.assertEqual(db.execute("SELECT count(*) FROM work_activity_events").fetchone()[0], 5)
            self.assertEqual(db.execute("SELECT count(*) FROM workspace_invalidation_outbox").fetchone()[0], 5)

    def test_split_and_branch_deletion(self) -> None:
        response = self.client.post(BASE + "/objects/story/s/split", headers=self.headers,
            json={"expectedRevision": 0, "results": [{"title": "First", "fields": {}}, {"title": "Second", "fields": {}}]})
        self.assertEqual(response.status_code, 200, response.text)
        split = response.json()
        self.assertEqual((split["sourceId"], split["parentId"], split["taskIds"]), ("s", "e", ["t"]))
        first, second = split["replacementIds"]
        self.assertNotIn("s", (first, second))
        with sqlite3.connect(self.database) as db:
            self.assertIsNone(db.execute("SELECT id FROM stories WHERE id='s'").fetchone())
            self.assertEqual(db.execute("SELECT story_id, revision FROM tasks WHERE id='t'").fetchone(), (first, 1))
        task_split = self.client.post(BASE + "/objects/task/t/split", headers=self.headers,
            json={"expectedRevision": 1, "results": [{"title": "Part A", "fields": {"description": "A description"}},
                                                      {"title": "Part B", "fields": {"description": "B description"}}]})
        self.assertEqual(task_split.status_code, 200, task_split.text)
        with sqlite3.connect(self.database) as db:
            self.assertEqual(db.execute("SELECT title, description, story_id FROM tasks ORDER BY title").fetchall(),
                             [("Part A", "A description", first), ("Part B", "B description", first)])
        result = self.delete("epic", "e")
        self.assertEqual(result.status_code, 200, result.text)
        self.assertEqual((result.json()["sourceId"], result.json()["parentId"]), ("e", "i"))
        with sqlite3.connect(self.database) as db:
            self.assertEqual(db.execute("SELECT count(*) FROM stories").fetchone()[0], 0)
            self.assertEqual(db.execute("SELECT count(*) FROM tasks").fetchone()[0], 0)
            self.assertEqual(db.execute("SELECT count(*) FROM work_activity_events").fetchone()[0], 3)
            self.assertEqual(db.execute("SELECT count(*) FROM workspace_invalidation_outbox").fetchone()[0], 3)

    def test_recorded_work_conflicts_and_required_effect_rollback(self) -> None:
        with sqlite3.connect(self.database) as db:
            db.execute("INSERT INTO teams VALUES ('team', 'w', 'Team', 0)")
            db.execute("INSERT INTO projects VALUES ('pr', 'w', 'p', 'PR', 'Project', 0)")
            db.execute("INSERT INTO project_team_associations VALUES ('pr', 'w', 'team')")
            db.execute("INSERT INTO sprints VALUES ('sp', 'w', 'pr', 'Sprint', '', '2026-01-01', '2026-01-14', 20, 'active', 0)")
            db.execute("INSERT INTO sprint_teams VALUES ('sp', 'team')")
            db.execute("INSERT INTO sprint_stories VALUES ('sp', 's', '2026-01-01T00:00:00+00:00', NULL, 0)")
        split = {"expectedRevision": 0, "results": [{"title": "A", "fields": {}}, {"title": "B", "fields": {}}]}
        self.assertEqual(self.client.post(BASE + "/objects/story/s/split", headers=self.headers, json=split).status_code, 409)
        self.assertEqual(self.delete("epic", "e").status_code, 409)
        self.assertEqual(self.delete("task", "t", 1).status_code, 409)
        with sqlite3.connect(self.database) as db:
            db.execute("DELETE FROM sprint_stories")
            db.execute("CREATE TRIGGER fail_outbox BEFORE INSERT ON workspace_invalidation_outbox BEGIN SELECT RAISE(ABORT, 'outbox unavailable'); END")
        with self.assertRaises(IntegrityError):
            self.client.post(BASE + "/objects/story/s/split", headers=self.headers, json=split)
        with sqlite3.connect(self.database) as db:
            self.assertEqual(db.execute("SELECT id FROM stories").fetchall(), [("s",)])
            self.assertEqual(db.execute("SELECT story_id, revision FROM tasks WHERE id='t'").fetchone(), ("s", 0))
            self.assertEqual(db.execute("SELECT count(*) FROM work_activity_events").fetchone()[0], 0)


if __name__ == "__main__":
    unittest.main()
