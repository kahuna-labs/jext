"""UC-91: protected blocker commands against the real API and SQLite.

Actor/start: an assigned Contributor and DeliveryManager with a readable Task
in an open Sprint, plus actors without blocker authority.
1-3. Browser and API checks cover the confirmation, scoped decisions, session,
     CSRF and current authority for the selected Task.
4. Database and browser assertions cover atomic Task/message/activity changes,
   denial, rollback and resolution retaining the flagged message.
The user confirmed that setting a blocker requires a nonblank reason.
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
PASSWORD = "correct horse battery staple"
CAPABILITIES = ["workspace_discover", "live_subscribe", "personal_arrangement_read", "project_read", "team_read", "sprint_read", "delivery_work_read",
                "discussion_read", "activity_delivery_read", "workspace_account_read", "set_blocker", "resolve_blocker"]
BASE = "/api/workspaces/w/projects/pr/sprints/sp"
PATH = BASE + "/tasks/t/blocker"


def seed(path: Path) -> None:
    with sqlite3.connect(path) as db:
        for filename in ("sqlite_schema.sql", "sqlite_project_workflow_rules_schema.sql"):
            db.executescript((ROOT / "backend/persistence" / filename).read_text())
        db.executemany("INSERT INTO schema_migrations VALUES (?, ?)", SQLITE_MIGRATION_CHECKSUMS.items())
        db.execute("INSERT INTO workspaces VALUES ('w', 'Workspace', 40, 0)")
        hashed = PasswordHasher().hash(PASSWORD)
        for actor, role in (("manager", "delivery_manager"), ("assigned", "contributor"),
                            ("other", "contributor"), ("owner", "product_owner")):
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


class TaskBlockerTest(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory(prefix="jext-uc91-")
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

    def snapshot(self):
        with sqlite3.connect(self.database) as db:
            return (db.execute("SELECT blocked, revision FROM tasks WHERE id='t'").fetchone(),
                    db.execute("SELECT task_id, author_id, body, flag FROM work_messages ORDER BY rowid").fetchall(),
                    db.execute("SELECT task_id, actor_id, action, before_values, after_values FROM work_activity_events ORDER BY rowid").fetchall())

    def test_authorization_revision_atomicity_and_history(self) -> None:
        assigned = self.login("assigned")
        read = self.client.get(BASE + "/objects/task/t")
        self.assertEqual(read.status_code, 200, read.text)
        self.assertEqual(next(c for c in read.json()["controls"] if c["action"] == "set_blocker")["decision"], "allowed")
        before = self.snapshot()
        self.assertEqual(self.client.post(PATH, json={"revision": 0, "reason": "Waiting for team"}).status_code, 403)
        self.assertEqual(self.client.post(PATH, headers=assigned, json={"revision": 1, "reason": "Waiting for team"}).status_code, 409)
        self.assertEqual(self.snapshot(), before)
        controller = next(route.endpoint.__self__ for route in self.client.app.routes
                          if getattr(route, "path", "").endswith("/tasks/{task_id}/blocker") and "POST" in route.methods)
        with patch.object(controller._authorization, "evaluate", wraps=controller._authorization.evaluate) as authorize:
            result = self.client.post(PATH, headers=assigned, json={"revision": 0, "reason": "Waiting for team"})
        self.assertTrue(any(call.args[1] == "set_blocker" and call.kwargs["principal_id"] == "assigned"
                            and call.kwargs["resource_id"] == "t" for call in authorize.call_args_list))
        self.assertEqual(result.status_code, 200, result.text)
        receipt = result.json()
        self.assertEqual((receipt["taskId"], receipt["blocked"], receipt["revision"]), ("t", True, 1))
        self.assertEqual((receipt["blockerMessage"]["ownerType"], receipt["blockerMessage"]["ownerId"],
                          receipt["blockerMessage"]["authorId"], receipt["blockerMessage"]["flag"], receipt["blockerMessage"]["body"]),
                         ("task", "t", "assigned", "blocker", "Waiting for team"))
        self.assertEqual((receipt["activity"]["objectId"], receipt["activity"]["actorId"], receipt["activity"]["before"], receipt["activity"]["after"]),
                         ("t", "assigned", {"blocked": False}, {"blocked": True}))
        state = self.snapshot()
        self.assertEqual(state[0], (1, 1))
        self.assertEqual(len(state[1]), 1)
        self.assertEqual(len(state[2]), 1)
        other = self.login("other")
        read = self.client.get(BASE + "/objects/task/t")
        self.assertEqual(read.status_code, 200, read.text)
        self.assertEqual(next(c for c in read.json()["controls"] if c["action"] == "resolve_blocker")["decision"], "denied")
        self.assertEqual(self.client.request("DELETE", PATH, headers=other, json={"revision": 1}).status_code, 403)
        owner = self.login("owner")
        self.assertEqual(self.client.request("DELETE", PATH, headers=owner, json={"revision": 1}).status_code, 403)
        self.assertEqual(self.snapshot(), state)
        manager = self.login("manager")
        self.assertEqual(self.client.request("DELETE", PATH, headers=manager, json={"revision": 0}).status_code, 409)
        resolved = self.client.request("DELETE", PATH, headers=manager, json={"revision": 1})
        self.assertEqual(resolved.status_code, 200, resolved.text)
        self.assertEqual(resolved.json(), {"taskId": "t", "blocked": False, "revision": 2})
        self.assertEqual(self.snapshot(), ((0, 2), state[1], state[2]))
        discussion = self.client.get("/api/workspaces/w/work/task/t/discussion", params={"projectId": "pr", "sprintId": "sp"})
        self.assertEqual(discussion.status_code, 200, discussion.text)
        self.assertEqual(discussion.json()["messages"][0]["id"], receipt["blockerMessage"]["id"])
        again = self.client.post(PATH, headers=manager, json={"revision": 2, "reason": "Waiting for supplier"})
        self.assertEqual(again.status_code, 200, again.text)
        self.assertEqual(again.json()["blockerMessage"]["body"], "Waiting for supplier")

    def test_setting_a_blocker_requires_a_nonblank_reason(self) -> None:
        headers = self.login("assigned")
        before = self.snapshot()
        schema = self.client.get("/openapi.json").json()["components"]["schemas"]["TaskBlockerTransportRequest"]
        self.assertIn("reason", schema["required"])
        with sqlite3.connect(self.database) as db:
            before_cues = db.execute("SELECT COUNT(*) FROM workspace_invalidation_outbox").fetchone()[0]
        for body in ({"revision": 0}, {"revision": 0, "reason": None},
                     {"revision": 0, "reason": ""}, {"revision": 0, "reason": " \t\n"},
                     {"revision": 0, "reason": "\u001c"}, {"revision": 0, "reason": "\u00a0"}):
            response = self.client.post(PATH, headers=headers, json=body)
            self.assertEqual(response.status_code, 422, f"{body!r}: {response.text}")
            self.assertEqual(self.snapshot(), before)
            with sqlite3.connect(self.database) as db:
                self.assertEqual(db.execute("SELECT COUNT(*) FROM workspace_invalidation_outbox").fetchone()[0], before_cues)
        result = self.client.post(PATH, headers=headers, json={"revision": 0, "reason": "Waiting for supplier"})
        self.assertEqual(result.status_code, 200, result.text)
        self.assertEqual(result.json()["blockerMessage"]["body"], "Waiting for supplier")

    def test_rechecks_authority_context_and_rolls_back_all_effects(self) -> None:
        headers = self.login("manager")
        initial = self.snapshot()
        self.assertIn(self.client.post(PATH.replace("/sp/", "/wrong/"), headers=headers,
                                       json={"revision": 0, "reason": "Dependency unavailable"}).status_code, (403, 404, 409))
        with sqlite3.connect(self.database) as db:
            db.execute("UPDATE roles SET capability_ids=? WHERE id='manager-role'", (json.dumps([c for c in CAPABILITIES if c != "set_blocker"]),))
        read = self.client.get(BASE + "/objects/task/t")
        self.assertEqual(read.status_code, 200, read.text)
        self.assertEqual(next(c for c in read.json()["controls"] if c["action"] == "set_blocker")["decision"], "denied")
        self.assertEqual(self.client.post(PATH, headers=headers, json={"revision": 0, "reason": "Dependency unavailable"}).status_code, 403)
        with sqlite3.connect(self.database) as db:
            db.execute("UPDATE roles SET capability_ids=? WHERE id='manager-role'", (json.dumps(CAPABILITIES),))
            db.execute("CREATE TRIGGER fail_uc91_activity BEFORE INSERT ON work_activity_events BEGIN SELECT RAISE(ABORT, 'test failure'); END")
        self.assertEqual(self.client.post(PATH, headers=headers, json={"revision": 0, "reason": "Dependency unavailable"}).status_code, 500)
        self.assertEqual(self.snapshot(), initial)
        with sqlite3.connect(self.database) as db:
            db.execute("DROP TRIGGER fail_uc91_activity")
        result = self.client.post(PATH, headers=headers, json={"revision": 0, "reason": "Dependency unavailable"})
        self.assertEqual(result.status_code, 200, result.text)
        self.assertEqual(result.json()["blockerMessage"]["body"], "Dependency unavailable")
        with sqlite3.connect(self.database) as db:
            db.execute("UPDATE sprints SET state='completed' WHERE id='sp'")
        self.assertIn(self.client.request("DELETE", PATH, headers=headers, json={"revision": 1}).status_code, (403, 409))


if __name__ == "__main__":
    unittest.main()
