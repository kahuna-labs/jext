"""UC-171: personal Board preferences through the protected API and SQLite."""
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
CAPABILITIES = ["workspace_discover", "live_subscribe", "personal_arrangement_read", "personal_arrangement_update",
                "project_read", "team_read", "sprint_read", "delivery_work_read"]
ARRANGEMENT = "/api/workspaces/w/personal-arrangements/Board"
WORK = "/api/workspaces/w/projects/pr/sprints/sp/work?collection=board_tasks"


def seed(path: Path) -> None:
    with sqlite3.connect(path) as db:
        for filename in ("sqlite_schema.sql", "sqlite_project_workflow_rules_schema.sql"):
            db.executescript((ROOT / "backend/persistence" / filename).read_text())
        db.executemany("INSERT INTO schema_migrations VALUES (?, ?)", SQLITE_MIGRATION_CHECKSUMS.items())
        db.execute("INSERT INTO workspaces VALUES ('w', 'Workspace', 40, 0)")
        hashed = PasswordHasher().hash(PASSWORD)
        for actor, role in (("manager", "delivery_manager"), ("member", "contributor"), ("other", "contributor"), ("racer", "contributor"), ("admin", "workspace_administrator")):
            db.execute("INSERT INTO accounts VALUES (?, ?, ?, ?, 1, 0)", (actor, actor.title(), actor + "@example.test", hashed))
            db.execute("INSERT INTO workspace_memberships VALUES ('w', ?, 1, 40)", (actor,))
            db.execute("INSERT INTO roles VALUES (?, 'w', ?, ?, 'workspace', 'w', ?, 0)",
                       (actor + "-role", actor, role, json.dumps(CAPABILITIES)))
            db.execute("INSERT INTO role_bindings VALUES ('w', ?, 'account', ?, 'workspace', 'w')", (actor + "-role", actor))
        db.execute("INSERT INTO products VALUES ('p', 'w', 'Product', '', '', 0, 0)")
        db.execute("INSERT INTO product_owners VALUES ('po', 'p', 'w', 'manager', 0)")
        db.execute("INSERT INTO teams VALUES ('team', 'w', 'Team', 0)")
        db.executemany("INSERT INTO team_memberships VALUES ('w', 'team', ?)", [("manager",), ("member",), ("other",), ("racer",)])
        db.execute("INSERT INTO projects VALUES ('pr', 'w', 'p', 'PR', 'Project', 0)")
        db.execute("INSERT INTO project_team_associations VALUES ('pr', 'w', 'team')")
        db.execute("INSERT INTO initiatives VALUES ('i', 'p', 'Initiative', '', '', NULL, 0)")
        db.execute("INSERT INTO epics VALUES ('e', 'p', 'i', 'pr', 'E-1', 'Epic', '', '', 'now', NULL, 0)")
        db.execute("INSERT INTO stories VALUES ('s', 'p', 'e', 'pr', NULL, 'S-1', 'Story', '', '', '', 'now', NULL, 0, NULL, 0)")
        db.execute("INSERT INTO tasks VALUES ('t', 's', 'T-1', 'Delivery Task', '', '', 3, 'in_progress', 20, 0, 'member', 0, 0, NULL, 0)")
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


class PersonalizeApiTest(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory(prefix="jext-uc171-")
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

    def task_state(self):
        with sqlite3.connect(self.database) as db:
            return (db.execute("SELECT * FROM tasks ORDER BY id").fetchall(),
                    db.execute("SELECT * FROM sprint_tasks ORDER BY task_id").fetchall())

    def test_personal_read_uses_authorized_content_scope(self) -> None:
        self.login("manager")
        controller = next(route.endpoint.__self__ for route in self.client.app.routes
                          if getattr(route, "path", "") == "/api/workspaces/{workspace_id}/personal-arrangements/{personal_context}"
                          and "GET" in route.methods)
        content = controller._authorized_content
        with patch.object(content, "readPersonalArrangementInSession", wraps=content.readPersonalArrangementInSession) as read:
            response = self.client.get(ARRANGEMENT)
            self.assertEqual(response.status_code, 200, response.text)
            read.assert_called_once()
            self.assertEqual((read.call_args.args[1].account_id, read.call_args.args[2].workspace_id,
                              read.call_args.args[2].account_id, read.call_args.args[2].personal_context),
                             ("manager", "w", "manager", "Board"))

    def test_authorized_personal_revision_csrf_and_isolation(self) -> None:
        csrf = self.login("manager")
        before = self.task_state()
        work = self.client.get(WORK)
        self.assertEqual(work.status_code, 200, work.text)
        self.assertEqual([item["id"] for item in work.json()["items"]], ["t"])
        empty = self.client.get(ARRANGEMENT)
        self.assertEqual(empty.status_code, 200, empty.text)
        self.assertEqual(empty.json(), {"workspaceId": "w", "accountId": "manager", "personalContext": "Board",
                                        "collapsedColumns": [], "revision": -1})
        self.assertEqual(self.client.put(ARRANGEMENT, json={"collapsedColumns": ["in_progress"], "revision": -1}).status_code, 403)
        saved = self.client.put(ARRANGEMENT, headers=csrf, json={"collapsedColumns": ["in_progress"], "revision": -1})
        self.assertEqual(saved.status_code, 200, saved.text)
        self.assertEqual((saved.json()["collapsedColumns"], saved.json()["revision"]), (["in_progress"], 0))
        self.assertEqual(self.client.put(ARRANGEMENT, headers=csrf, json={"collapsedColumns": [], "revision": -1}).status_code, 409)
        self.assertEqual(self.client.put(ARRANGEMENT, headers=csrf, json={"collapsedColumns": [], "revision": 1}).status_code, 409)
        self.assertEqual(self.client.get(ARRANGEMENT).json(), saved.json())
        updated = self.client.put(ARRANGEMENT, headers=csrf, json={"collapsedColumns": [], "revision": 0})
        self.assertEqual(updated.status_code, 200, updated.text)
        self.assertEqual((updated.json()["collapsedColumns"], updated.json()["revision"]), ([], 1))
        member = self.login("member")
        self.assertEqual(self.client.get(ARRANGEMENT).json()["revision"], -1)
        self.assertEqual(self.client.put(ARRANGEMENT, headers=member, json={"collapsedColumns": ["done"], "revision": -1}).status_code, 200)
        csrf = self.login("manager")
        self.assertEqual(self.client.get(ARRANGEMENT).json(), updated.json())
        with sqlite3.connect(self.database) as db:
            db.execute("UPDATE roles SET capability_ids=? WHERE id='manager-role'", (json.dumps([c for c in CAPABILITIES if c != "personal_arrangement_update"]),))
        self.assertEqual(self.client.put(ARRANGEMENT, headers=csrf, json={"collapsedColumns": ["review"], "revision": 1}).status_code, 403)
        self.assertEqual(self.client.get(ARRANGEMENT).json(), updated.json())
        self.assertEqual(self.task_state(), before)
        self.login("admin")
        self.assertIn(self.client.get(WORK).status_code, (403, 404))


if __name__ == "__main__":
    unittest.main()
