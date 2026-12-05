"""UC-165: Task handoff, response and managed assignment through the protected API."""
from __future__ import annotations

import json
import os
from pathlib import Path
import sqlite3
import tempfile
import unittest
from unittest.mock import patch

from fastapi.testclient import TestClient
from backend.app import create_app
from test_uc91_task_blocker import BASE, CAPABILITIES, PASSWORD, environment, seed

OWNERSHIP_CAPABILITIES = CAPABILITIES + [
    "task_recipients_read", "task_recipient_account_read", "task_receive_handoff",
    "task_receive_managed_owner", "handoff", "accept_handoff", "refuse_handoff", "managed_owner",
]
TASK = BASE + "/tasks/t"


def seed_handoff(path: Path) -> None:
    seed(path)
    with sqlite3.connect(path) as db:
        db.execute("UPDATE roles SET capability_ids=?", (json.dumps(OWNERSHIP_CAPABILITIES),))
        db.execute("UPDATE tasks SET blocked=1 WHERE id='t'")


class TaskReassignmentTest(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory(prefix="jext-uc165-")
        self.addCleanup(self.tmp.cleanup)
        self.database = Path(self.tmp.name) / "db.sqlite"
        seed_handoff(self.database)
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
            return (db.execute("SELECT owner_id, reassignment_pending, reassignment_original_owner_id, blocked, revision FROM tasks WHERE id='t'").fetchone(),
                    db.execute("SELECT task_id, author_id, body, flag FROM work_messages ORDER BY rowid").fetchall(),
                    db.execute("SELECT task_id, actor_id, action, before_values, after_values FROM work_activity_events ORDER BY rowid").fetchall(),
                    db.execute("SELECT kind FROM workspace_invalidation_outbox ORDER BY rowid").fetchall())

    def choices(self):
        return self.client.get("/api/workspaces/w/account-choices", params={"project_id": "pr", "sprint_id": "sp", "task_id": "t"})

    def test_handoff_accept_refuse_and_managed_owner(self) -> None:
        assigned = self.login("assigned")
        read = self.client.get(BASE + "/objects/task/t")
        self.assertEqual(read.status_code, 200, read.text)
        self.assertEqual(next(c for c in read.json()["controls"] if c["action"] == "handoff")["decision"], "allowed")
        choices = self.choices()
        self.assertEqual(choices.status_code, 200, choices.text)
        self.assertEqual((choices.json()["actorId"], choices.json()["taskId"], choices.json()["taskRevision"]), ("assigned", "t", 0))
        recipients = {c["accountId"] for c in choices.json()["recipients"]}
        self.assertIn("other", recipients)
        self.assertNotIn("owner", recipients)
        initial = self.snapshot()
        self.assertEqual(self.client.post(TASK + "/handoffs", json={"recipientId": "other", "reason": "Help", "revision": 0}).status_code, 403)
        self.assertEqual(self.client.post(TASK + "/handoffs", headers=assigned, json={"recipientId": "other", "reason": "  ", "revision": 0}).status_code, 422)
        self.assertEqual(self.client.post(TASK + "/handoffs", headers=assigned, json={"recipientId": "other", "reason": "Help", "revision": 1}).status_code, 409)
        self.assertEqual(self.client.post(TASK + "/handoffs", headers=assigned, json={"recipientId": "owner", "reason": "Help", "revision": 0}).status_code, 403)
        self.assertEqual(self.snapshot(), initial)
        handoff = self.client.post(TASK + "/handoffs", headers=assigned, json={"recipientId": "other", "reason": "Please take over", "revision": 0})
        self.assertEqual(handoff.status_code, 200, handoff.text)
        receipt = handoff.json()
        self.assertEqual((receipt["ownerId"], receipt["reassignmentPending"], receipt["reassignmentOriginalOwnerId"], receipt["revision"]), ("other", True, "assigned", 1))
        self.assertEqual((receipt["reassignmentMessage"]["body"], receipt["reassignmentMessage"]["authorId"], receipt["reassignmentMessage"]["flag"]), ("Please take over", "assigned", "reassignment"))
        self.assertEqual((receipt["activity"]["actorId"], receipt["activity"]["after"]["owner_id"]), ("assigned", "other"))
        pending = self.snapshot()
        self.assertEqual(pending[0], ("other", 1, "assigned", 1, 1))
        self.assertEqual((len(pending[1]), len(pending[2]), len(pending[3])), (1, 1, 1))
        self.assertEqual(self.client.post(TASK + "/handoff-responses", headers=assigned, json={"response": "accept", "revision": 1}).status_code, 403)
        self.assertEqual(self.client.post(TASK + "/handoffs", headers=assigned, json={"recipientId": "other", "reason": "Again", "revision": 1}).status_code, 403)
        other = self.login("other")
        attention = self.client.get("/api/workspaces/w/for-you")
        self.assertEqual(attention.status_code, 200, attention.text)
        self.assertIn("t", attention.json()["assignedTaskIds"])
        self.assertTrue(next(t for t in attention.json()["assignedTasks"] if t["id"] == "t")["reassignmentPending"])
        self.assertTrue(any(m["body"] == "Please take over" and m["flag"] == "reassignment" for m in attention.json()["messages"]))
        read = self.client.get(BASE + "/objects/task/t")
        self.assertEqual(read.status_code, 200, read.text)
        for action in ("accept_handoff", "refuse_handoff"):
            self.assertEqual(next(c for c in read.json()["controls"] if c["action"] == action)["decision"], "allowed")
        self.assertEqual(self.client.post(TASK + "/handoff-responses", headers=other, json={"response": "refuse", "revision": 0}).status_code, 409)
        self.assertEqual(self.snapshot(), pending)
        refusal = self.client.post(TASK + "/handoff-responses", headers=other, json={"response": "refuse", "revision": 1})
        self.assertEqual(refusal.status_code, 200, refusal.text)
        self.assertEqual(refusal.json(), {"taskId": "t", "ownerId": "assigned", "reassignmentPending": False, "reassignmentOriginalOwnerId": None, "revision": 2})
        self.assertEqual(self.snapshot()[0], ("assigned", 0, None, 1, 2))
        assigned = self.login("assigned")
        handoff = self.client.post(TASK + "/handoffs", headers=assigned, json={"recipientId": "other", "reason": "Take over", "revision": 2})
        self.assertEqual(handoff.status_code, 200, handoff.text)
        other = self.login("other")
        acceptance = self.client.post(TASK + "/handoff-responses", headers=other, json={"response": "accept", "revision": 3})
        self.assertEqual(acceptance.status_code, 200, acceptance.text)
        self.assertEqual(acceptance.json(), {"taskId": "t", "ownerId": "other", "reassignmentPending": False, "reassignmentOriginalOwnerId": None, "revision": 4})
        self.assertEqual(self.snapshot()[0], ("other", 0, None, 1, 4))
        manager = self.login("manager")
        choices = self.choices()
        self.assertEqual(choices.status_code, 200, choices.text)
        self.assertIn("assigned", {c["accountId"] for c in choices.json()["recipients"]})
        assignment = self.client.put(TASK + "/managed-owner", headers=manager, json={"recipientId": "assigned", "revision": 4})
        self.assertEqual(assignment.status_code, 200, assignment.text)
        self.assertEqual(assignment.json(), {"taskId": "t", "ownerId": "assigned", "reassignmentPending": False, "reassignmentOriginalOwnerId": None, "revision": 5})
        self.assertEqual(self.snapshot()[2][-1][1:3], ("manager", "Task owner changed"))

    def test_eligibility_revalidation_and_atomic_rollback(self) -> None:
        headers = self.login("assigned")
        self.assertIn("other", {c["accountId"] for c in self.choices().json()["recipients"]})
        initial = self.snapshot()
        with sqlite3.connect(self.database) as db:
            db.execute("UPDATE roles SET capability_ids=? WHERE id='assigned-role'", (json.dumps([c for c in OWNERSHIP_CAPABILITIES if c != "handoff"]),))
        self.assertEqual(self.client.post(TASK + "/handoffs", headers=headers, json={"recipientId": "other", "reason": "Help", "revision": 0}).status_code, 403)
        self.assertEqual(self.client.put(TASK + "/managed-owner", headers=headers, json={"recipientId": "other", "revision": 0}).status_code, 403)
        self.assertEqual(self.snapshot(), initial)
        with sqlite3.connect(self.database) as db:
            db.execute("UPDATE roles SET capability_ids=? WHERE id='assigned-role'", (json.dumps(OWNERSHIP_CAPABILITIES),))
        with sqlite3.connect(self.database) as db:
            db.execute("DELETE FROM team_memberships WHERE account_id='other'")
        self.assertEqual(self.client.post(TASK + "/handoffs", headers=headers, json={"recipientId": "other", "reason": "Help", "revision": 0}).status_code, 403)
        self.assertEqual(self.snapshot(), initial)
        with sqlite3.connect(self.database) as db:
            db.execute("INSERT INTO team_memberships VALUES ('w', 'team', 'other')")
            db.execute("CREATE TRIGGER fail_uc165_activity BEFORE INSERT ON work_activity_events BEGIN SELECT RAISE(ABORT, 'test failure'); END")
        self.assertEqual(self.client.post(TASK + "/handoffs", headers=headers, json={"recipientId": "other", "reason": "Help", "revision": 0}).status_code, 500)
        self.assertEqual(self.snapshot(), initial)
        with sqlite3.connect(self.database) as db:
            db.execute("DROP TRIGGER fail_uc165_activity")
            db.execute("UPDATE sprints SET state='completed' WHERE id='sp'")
        self.assertIn(self.client.post(TASK + "/handoffs", headers=headers, json={"recipientId": "other", "reason": "Help", "revision": 0}).status_code, (403, 409))
        self.assertEqual(self.snapshot(), initial)


if __name__ == "__main__":
    unittest.main()
