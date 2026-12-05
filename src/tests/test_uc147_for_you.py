"""UC-147: authorized For You projections through FastAPI and SQLite."""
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
                "sprint_read", "sprint_history_read", "delivery_work_read", "discussion_read", "activity_delivery_read",
                "workspace_account_read", "set_blocker", "resolve_blocker"]
PATH = "/api/workspaces/w/for-you"


def environment(path: Path, origin: str = "https://testserver") -> dict[str, str]:
    return {"JEXT_DATABASE_PATH": str(path), "JEXT_TRUSTED_ORIGINS": origin,
            "JEXT_SESSION_COOKIE_NAME": "jext_session", "JEXT_SESSION_LIFETIME_SECONDS": "3600",
            "JEXT_RECOVERY_LIFETIME_SECONDS": "3600",
            "JEXT_SESSION_CSRF_SECRET": base64.urlsafe_b64encode(b"s" * 32).decode().rstrip("="),
            "JEXT_ALLOCATION_CHOICES_PATH": "/api/workspaces/{workspace_id}/allocation-choices"}


def seed(path: Path) -> None:
    with sqlite3.connect(path) as db:
        for filename in ("sqlite_schema.sql", "sqlite_project_workflow_rules_schema.sql"):
            db.executescript((ROOT / "backend/persistence" / filename).read_text())
        db.executemany("INSERT INTO schema_migrations VALUES (?, ?)", SQLITE_MIGRATION_CHECKSUMS.items())
        db.execute("INSERT INTO workspaces VALUES ('w', 'Workspace', 40, 0)")
        hashed = PasswordHasher().hash(PASSWORD)
        for actor, role in (("assigned", "contributor"), ("manager", "delivery_manager"), ("other", "contributor")):
            db.execute("INSERT INTO accounts VALUES (?, ?, ?, ?, 1, 0)", (actor, actor.title(), actor + "@example.test", hashed))
            db.execute("INSERT INTO workspace_memberships VALUES ('w', ?, 1, 40)", (actor,))
            db.execute("INSERT INTO roles VALUES (?, 'w', ?, ?, 'workspace', 'w', ?, 0)",
                       (actor + "-role", actor, role, json.dumps(CAPABILITIES)))
            db.execute("INSERT INTO role_bindings VALUES ('w', ?, 'account', ?, 'workspace', 'w')", (actor + "-role", actor))
        db.execute("INSERT INTO products VALUES ('p', 'w', 'Product', '', '', 0, 0)")
        db.execute("INSERT INTO teams VALUES ('team', 'w', 'Team', 0)")
        db.executemany("INSERT INTO team_memberships VALUES ('w', 'team', ?)", [(a,) for a in ("assigned", "manager", "other")])
        db.execute("INSERT INTO projects VALUES ('pr', 'w', 'p', 'PR', 'Project', 0)")
        db.execute("INSERT INTO project_team_associations VALUES ('pr', 'w', 'team')")
        db.execute("INSERT INTO initiatives VALUES ('i', 'p', 'Initiative', '', '', NULL, 0)")
        db.execute("INSERT INTO epics VALUES ('e', 'p', 'i', 'pr', 'E-1', 'Epic', '', '', 'now', NULL, 0)")
        db.execute("INSERT INTO stories VALUES ('s', 'p', 'e', 'pr', NULL, 'S-1', 'Story', '', '', '', 'now', NULL, 0, NULL, 0)")
        db.execute("INSERT INTO tasks VALUES ('t', 's', 'T-1', 'Delivery Task', '', '', 3, 'review', 80, 0, 'assigned', 1, 1, 'manager', 0)")
        db.execute("INSERT INTO tasks VALUES ('other-task', 's', 'T-2', 'Other Task', '', '', 1, 'in_progress', 20, 0, 'other', 0, 0, NULL, 0)")
        db.execute("INSERT INTO sprints VALUES ('sp', 'w', 'pr', 'Sprint', '', '2020-01-01', '2020-01-14', 20, 'active', 0)")
        db.execute("INSERT INTO sprint_teams VALUES ('sp', 'team')")
        db.execute("INSERT INTO sprint_stories VALUES ('sp', 's', '2020-01-01T00:00:00+00:00', NULL, 0)")
        db.executemany("INSERT INTO sprint_tasks VALUES ('sp', ?, 's', '2020-01-01T00:00:00+00:00', NULL, 0)", [("t",), ("other-task",)])
        db.executemany("INSERT INTO work_messages VALUES (?, NULL, ?, 'manager', ?, ?, ?)", [
            ("m-review", "t", "Please review", "review", "2020-01-03T00:00:00+00:00"),
            ("m-blocker", "t", "Waiting for supplier", "blocker", "2020-01-02T00:00:00+00:00"),
            ("m-private", "other-task", "Other person's message", None, "2020-01-04T00:00:00+00:00"),
        ])
        db.execute("INSERT INTO work_activity_events (id, task_id, actor_id, action, recorded_at_utc) VALUES ('a', 't', 'manager', 'Started review', '2020-01-02T00:00:00+00:00')")
        db.execute("INSERT INTO sprint_baselines VALUES ('baseline', 'sp', '2020-01-01T00:00:00+00:00')")
        db.execute("INSERT INTO sprint_baseline_tasks VALUES ('baseline', 't', 3, 'assigned')")
        db.execute("INSERT INTO sprint_lifecycle_events VALUES ('start', 'sp', 'planned', 'active', 'manager', '2020-01-01T00:00:00+00:00')")
        db.execute("INSERT INTO task_execution_events VALUES ('progress', 'sp', 't', 'in_progress', 'review', 20, 80, 0, 0, 'assigned', '2020-01-02T00:00:00+00:00')")


class ForYouIntegrationTest(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory(prefix="jext-uc147-")
        self.addCleanup(self.tmp.cleanup)
        self.database = Path(self.tmp.name) / "db.sqlite"
        seed(self.database)
        env = patch.dict(os.environ, environment(self.database))
        env.start()
        self.addCleanup(env.stop)
        self.client = TestClient(create_app(), base_url="https://testserver", raise_server_exceptions=False)
        self.client.__enter__()
        self.addCleanup(self.client.__exit__, None, None, None)

    def login(self, actor: str) -> None:
        self.client.cookies.clear()
        result = self.client.post("/api/session/sign-in", headers={"Origin": "https://testserver"},
                                  json={"email": actor + "@example.test", "password": PASSWORD, "attemptId": actor})
        self.assertEqual(result.status_code, 200, result.text)

    def read(self, params=None):
        result = self.client.get(PATH, params=params)
        self.assertEqual(result.status_code, 200, result.text)
        return result.json()

    def test_assignment_review_evidence_and_read_only(self) -> None:
        self.login("assigned")
        with sqlite3.connect(self.database) as db:
            before = [db.execute(f"SELECT * FROM {table} ORDER BY rowid").fetchall() for table in
                      ("tasks", "sprint_tasks", "work_messages", "work_activity_events", "workspace_invalidation_outbox")]
        result = self.read()
        self.assertEqual((result["actorId"], result["workspaceId"], result["projectId"], result["sprintId"]), ("assigned", "w", None, None))
        self.assertEqual(result["assignedTaskIds"], ["t"])
        task = result["assignedTasks"][0]
        self.assertEqual((task["id"], task["projectId"], task["sprintId"], task["workflowStatus"], task["blocked"], task["reassignmentPending"]),
                         ("t", "pr", "sp", "review", True, True))
        self.assertTrue(result["messagesAvailable"])
        self.assertEqual([(m["type"], m["sourceId"]) for m in result["messages"][:3]],
                         [("message", "m-review"), ("activity", "a"), ("message", "m-blocker")])
        self.assertEqual({m["flag"] for m in result["messages"] if m["type"] == "task"}, {"blocker", "reassignment", "review"})
        self.assertNotIn("m-private", [m["sourceId"] for m in result["messages"]])
        chart = result["burndownCharts"][0]
        self.assertTrue(chart["available"])
        self.assertEqual([s["remainingTasks"] for s in chart["samples"]], [None, 1])
        self.assertEqual(self.read({"projectId": "pr", "sprintId": "sp"})["assignedTaskIds"], ["t"])
        self.assertEqual(self.client.get(PATH, params={"sprintId": "sp"}).status_code, 422)
        with sqlite3.connect(self.database) as db:
            after = [db.execute(f"SELECT * FROM {table} ORDER BY rowid").fetchall() for table in
                     ("tasks", "sprint_tasks", "work_messages", "work_activity_events", "workspace_invalidation_outbox")]
            self.assertEqual(before, after)
            db.execute("UPDATE tasks SET workflow_status='in_progress', completion_percentage=20 WHERE id='t'")
        changed = self.read()
        self.assertNotIn("m-review", [m["sourceId"] for m in changed["messages"]])
        self.assertNotIn("review", [m["flag"] for m in changed["messages"]])
        self.login("manager")
        self.assertEqual(self.read()["assignedTaskIds"], [])
        self.login("other")
        self.assertEqual(self.read()["assignedTaskIds"], ["other-task"])
        with sqlite3.connect(self.database) as db:
            db.execute("UPDATE workspace_memberships SET active=0 WHERE workspace_id='w' AND account_id='other'")
        self.assertIn(self.client.get(PATH).status_code, (401, 403))
        with sqlite3.connect(self.database) as db:
            db.execute("UPDATE workspace_memberships SET active=1 WHERE workspace_id='w' AND account_id='other'")
        self.assertEqual(self.read()["assignedTaskIds"], ["other-task"])

    def test_membership_participation_and_disclosure(self) -> None:
        self.login("assigned")
        with sqlite3.connect(self.database) as db:
            db.execute("INSERT INTO teams VALUES ('secret-team', 'w', 'Secret team', 0)")
            db.execute("INSERT INTO team_memberships VALUES ('w', 'secret-team', 'manager')")
            db.execute("INSERT INTO projects VALUES ('secret', 'w', 'p', 'SEC', 'Secret project', 0)")
            db.execute("INSERT INTO project_team_associations VALUES ('secret', 'w', 'secret-team')")
            db.execute("INSERT INTO sprints VALUES ('secret-sp', 'w', 'secret', 'Secret Sprint', '', '2020-01-01', '2020-01-14', 20, 'active', 0)")
            db.execute("INSERT INTO sprint_teams VALUES ('secret-sp', 'secret-team')")
            db.execute("INSERT INTO sprint_stories VALUES ('secret-sp', 's', '2020-01-01T00:00:00+00:00', NULL, 0)")
            db.execute("INSERT INTO sprint_tasks VALUES ('secret-sp', 't', 's', '2020-01-01T00:00:00+00:00', NULL, 0)")
        self.assertEqual([(t["id"], t["projectId"]) for t in self.read()["assignedTasks"]], [("t", "pr")])
        self.assertEqual(self.client.get(PATH, params={"projectId": "secret"}).status_code, 403)
        with sqlite3.connect(self.database) as db:
            db.execute("INSERT INTO security_policies VALUES ('fields', 'w', 'item', 't', ?, 0)",
                       (json.dumps({"deniedFields": [{"action": "delivery_work_read", "field": "title"},
                                                     {"action": "discussion_read", "field": "body"}]}),))
        limited = self.read()
        self.assertIsNone(limited["assignedTasks"][0]["title"])
        self.assertIsNone(next(m for m in limited["messages"] if m["sourceId"] == "m-review")["body"])
        with sqlite3.connect(self.database) as db:
            db.execute("UPDATE security_policies SET settings=? WHERE id='fields'",
                       (json.dumps({"deniedFields": [{"action": "delivery_work_read", "field": "workflowStatus"}]}),))
        hidden_review = self.read()
        self.assertFalse(hidden_review["messagesAvailable"])
        self.assertNotIn("m-review", [m["sourceId"] for m in hidden_review["messages"]])
        self.assertNotIn("review", [m["flag"] for m in hidden_review["messages"]])
        with sqlite3.connect(self.database) as db:
            db.execute("DELETE FROM security_policies WHERE id='fields'")
            db.execute("UPDATE sprint_tasks SET removed_at_utc='2020-01-05T00:00:00+00:00' WHERE sprint_id='sp' AND task_id='t'")
        self.assertEqual(self.read()["assignedTaskIds"], [])
        with sqlite3.connect(self.database) as db:
            db.execute("UPDATE sprint_tasks SET removed_at_utc=NULL WHERE sprint_id='sp' AND task_id='t'")
            db.execute("UPDATE sprint_stories SET removed_at_utc='2020-01-05T00:00:00+00:00' WHERE sprint_id='sp' AND story_id='s'")
        self.assertEqual(self.read()["assignedTaskIds"], [])
        with sqlite3.connect(self.database) as db:
            db.execute("UPDATE sprint_stories SET removed_at_utc=NULL WHERE sprint_id='sp' AND story_id='s'")
            db.execute("UPDATE sprints SET state='completed' WHERE id='sp'")
        self.assertEqual(self.read()["assignedTaskIds"], [])

    def test_bounded_feed_and_evidence_unavailability(self) -> None:
        self.login("assigned")
        with sqlite3.connect(self.database) as db:
            db.executemany("INSERT INTO work_messages VALUES (?, NULL, 't', 'manager', ?, NULL, ?)",
                           [(f"bulk-{i:02d}", f"Message {i}", f"2020-02-{1 + i // 24:02d}T{i % 24:02d}:00:00+00:00") for i in range(55)])
        result = self.read()
        self.assertEqual(len(result["messages"]), 50)
        self.assertEqual([m["sourceId"] for m in result["messages"]], [f"bulk-{i:02d}" for i in range(54, 4, -1)])
        with sqlite3.connect(self.database) as db:
            db.execute("UPDATE roles SET capability_ids=? WHERE id='assigned-role'",
                       (json.dumps([c for c in CAPABILITIES if c != "sprint_history_read"]),))
        chart = self.read()["burndownCharts"][0]
        self.assertFalse(chart["available"])
        self.assertEqual(chart["samples"], [])
        with sqlite3.connect(self.database) as db:
            db.execute("UPDATE work_messages SET created_at_utc='bad timestamp' WHERE id='bulk-54'")
        unavailable = self.read()
        self.assertFalse(unavailable["messagesAvailable"])


if __name__ == "__main__":
    unittest.main()
