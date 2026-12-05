"""UC-144: protected Outline admission and removal against the real application."""
from __future__ import annotations

import base64
import hashlib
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
import rfc8785

from backend.app import create_app
from backend.config.runtime_contracts import SQLITE_MIGRATION_CHECKSUMS

ROOT = Path(__file__).resolve().parents[1]
PASSWORD = "correct horse battery staple"
BASE = "/api/workspaces/w/projects/pr/sprints/sp"
CAPS = ["workspace_discover", "project_read", "team_read", "sprint_read", "delivery_work_read",
        "proposed_work_read", "proposal_work_read", "proposal_inspection_read", "proposal_estimate_read",
        "proposal_eligibility_read", "planning_work_read", "sprint_plan", "proposal_plan_source",
        "story_admit", "story_remove", "membership_recovery", "managed_owner"]


def seed(path: Path) -> None:
    with sqlite3.connect(path) as db:
        for name in ("sqlite_schema.sql", "sqlite_project_workflow_rules_schema.sql"):
            db.executescript((ROOT / "backend/persistence" / name).read_text())
        db.executemany("INSERT INTO schema_migrations VALUES (?, ?)", SQLITE_MIGRATION_CHECKSUMS.items())
        db.execute("INSERT INTO workspaces VALUES ('w', 'Workspace', 40, 0)")
        hashed = PasswordHasher().hash(PASSWORD)
        for actor, role in (("manager", "delivery_manager"), ("contributor", "contributor")):
            db.execute("INSERT INTO accounts VALUES (?, ?, ?, ?, 1, 0)", (actor, actor.title(), actor + "@example.test", hashed))
            db.execute("INSERT INTO workspace_memberships VALUES ('w', ?, 1, 40)", (actor,))
            db.execute("INSERT INTO roles VALUES (?, 'w', ?, ?, 'workspace', 'w', ?, 0)",
                       (actor + "-role", actor, role, json.dumps(CAPS)))
            db.execute("INSERT INTO role_bindings VALUES ('w', ?, 'account', ?, 'workspace', 'w')", (actor + "-role", actor))
        db.execute("INSERT INTO products VALUES ('p', 'w', 'Product', '', '', 0, 0)")
        db.execute("INSERT INTO teams VALUES ('team', 'w', 'Team', 0)")
        db.executemany("INSERT INTO team_memberships VALUES ('w', 'team', ?)", [("manager",), ("contributor",)])
        db.execute("INSERT INTO projects VALUES ('pr', 'w', 'p', 'PR', 'Project', 0)")
        db.execute("INSERT INTO project_team_associations VALUES ('pr', 'w', 'team')")
        db.execute("INSERT INTO initiatives VALUES ('i', 'p', 'Initiative', '', '', NULL, 0)")
        db.execute("INSERT INTO epics VALUES ('e', 'p', 'i', 'pr', 'E-1', 'Epic', '', '', 'now', NULL, 0)")
        for story in ("proposed", "second", "unrelated"):
            db.execute("INSERT INTO stories VALUES (?, 'p', 'e', 'pr', NULL, ?, ?, '', '', '', 'now', NULL, 0, NULL, 3)",
                       (story, story.upper(), story.title() + " Story"))
        db.execute("INSERT INTO tasks VALUES ('task', 'proposed', 'T-1', 'Task One', '', '', 5, 'backlog', 0, 0, 'manager', 0, 0, NULL, 2)")
        db.execute("INSERT INTO tasks VALUES ('task2', 'proposed', 'T-2', 'Task Two', '', '', 3, 'backlog', 0, 0, NULL, 0, 0, NULL, 1)")
        db.execute("INSERT INTO tasks VALUES ('task3', 'second', 'T-3', 'Task Three', '', '', 2, 'backlog', 0, 0, NULL, 0, 0, NULL, 0)")
        db.execute("INSERT INTO sprints VALUES ('sp', 'w', 'pr', 'Sprint', '', '2020-01-01', '2020-01-14', 20, 'active', 2)")
        db.execute("INSERT INTO sprint_teams VALUES ('sp', 'team')")
        db.executemany("INSERT INTO story_proposals VALUES (?, ?, 'sp', 'manager', '2020-01-01T00:00:00+00:00', 1)",
                       [("proposed", "proposal"), ("second", "proposal2")])
        db.execute("INSERT INTO sprint_baselines VALUES ('baseline', 'sp', '2020-01-01T00:00:00+00:00')")
        db.execute("INSERT INTO sprint_baseline_tasks VALUES ('baseline', 'task', 5, 'manager')")


def environment(path: Path, origin: str = "https://testserver") -> dict[str, str]:
    return {"JEXT_DATABASE_PATH": str(path), "JEXT_TRUSTED_ORIGINS": origin,
            "JEXT_SESSION_COOKIE_NAME": "jext_session", "JEXT_SESSION_LIFETIME_SECONDS": "3600",
            "JEXT_RECOVERY_LIFETIME_SECONDS": "3600",
            "JEXT_SESSION_CSRF_SECRET": base64.urlsafe_b64encode(b"s" * 32).decode().rstrip("="),
            "JEXT_ALLOCATION_CHOICES_PATH": "/api/workspaces/{workspace_id}/allocation-choices"}


class OutlineMembershipTest(unittest.TestCase):
    def setUp(self) -> None:
        self.temp = tempfile.TemporaryDirectory(prefix="jext-uc144-")
        self.addCleanup(self.temp.cleanup)
        self.path = Path(self.temp.name) / "db.sqlite"
        seed(self.path)
        env = patch.dict(os.environ, environment(self.path))
        env.start()
        self.addCleanup(env.stop)
        self.client = TestClient(create_app(), base_url="https://testserver")
        self.client.__enter__()
        self.addCleanup(self.client.__exit__, None, None, None)
        self.login("manager")

    def login(self, actor: str) -> None:
        result = self.client.post("/api/session/sign-in", headers={"Origin": "https://testserver"},
                                  json={"email": actor + "@example.test", "password": PASSWORD, "attemptId": actor})
        self.assertEqual(result.status_code, 200, result.text)
        self.actor = actor
        self.headers = {"X-CSRF-Token": result.headers["X-CSRF-Token"]}

    def proposed(self, story: str = "proposed") -> dict:
        response = self.client.get(BASE + "/proposed-work")
        self.assertEqual(response.status_code, 200, response.text)
        return next(row for row in response.json()["items"] if row["storyId"] == story)

    def work(self) -> dict:
        response = self.client.get(BASE + "/work", params={"collection": "outline_stories"})
        self.assertEqual(response.status_code, 200, response.text)
        return response.json()

    def envelope(self, action: str, story: str, revisions: list[dict]) -> dict:
        return {"version": 1, "operationKind": "story.membership." + action,
                "scope": {"actorId": self.actor, "workspaceId": "w", "projectId": "pr", "sprintId": "sp"},
                "intent": {"storyId": story}, "expectedRevisions": revisions}

    def post(self, action: str, envelope: dict, operation_id: str | None = None, csrf: bool = True):
        headers = dict(self.headers if csrf else {}, **{"Idempotency-Key": operation_id or str(uuid4())})
        return self.client.post(BASE + ("/story-admissions" if action == "admit" else "/story-removals"),
                                headers=headers, json=envelope)

    def test_admit_remove_and_replay_preserve_identity_baseline_and_evidence(self) -> None:
        row = self.proposed()
        self.assertTrue(row["eligible"])
        self.assertTrue(any(c["action"] == "story_admit" and c["decision"] == "allowed" for c in row["story"]["controls"]))
        command = self.envelope("admit", "proposed", row["story"]["membershipRevisions"])
        op = str(uuid4())
        response = self.post("admit", command, op)
        self.assertEqual(response.status_code, 200, response.text)
        receipt = response.json()
        self.assertEqual((receipt["storyId"], receipt["sprintId"], set(receipt["taskIds"])), ("proposed", "sp", {"task", "task2"}))
        self.assertEqual(receipt["proposalEffect"]["sprintId"], None)
        self.assertEqual(len(receipt["scopeEventIds"]), 3)
        replay = self.post("admit", command, op)
        self.assertEqual(replay.status_code, 200, replay.text)
        self.assertEqual(replay.json(), receipt)
        digest = "sha256=" + hashlib.sha256(rfc8785.dumps(command)).hexdigest()
        outcome = self.client.get(f"/api/workspaces/w/operation-outcomes/story.membership.admit/{op}",
                                  headers={"X-Operation-Intent-Digest": digest})
        self.assertEqual(outcome.status_code, 200, outcome.text)
        self.assertEqual(outcome.json()["receipt"], receipt)
        self.assertNotIn("proposed", [r["storyId"] for r in self.client.get(BASE + "/proposed-work").json()["items"]])
        page = self.work()
        item = next(i for i in page["items"] if i["id"] == "proposed")
        self.assertEqual(item["parentId"], "e")
        self.assertTrue(any(c["action"] == "story_remove" and c["decision"] == "allowed" for c in item["controls"]))
        self.assertEqual({i["id"] for i in page["items"]}, {"proposed", "task", "task2"})
        removal = self.envelope("remove", "proposed", item["membershipRevisions"])
        response = self.post("remove", removal)
        self.assertEqual(response.status_code, 200, response.text)
        removed = response.json()
        self.assertEqual(set(removed["taskIds"]), {"task", "task2"})
        self.assertEqual(removed["clearedAssignments"], [{"taskId": "task", "previousOwnerId": "manager", "taskRevision": 3}])
        self.assertEqual(removed["proposalEffect"]["sprintId"], "sp")
        self.assertEqual(len(removed["scopeEventIds"]), 3)
        self.assertEqual(self.work()["items"], [])
        self.assertTrue(self.proposed()["eligible"])
        with sqlite3.connect(self.path) as db:
            self.assertEqual(db.execute("SELECT epic_id, product_id, revision FROM stories WHERE id='proposed'").fetchone(), ("e", "p", 3))
            self.assertEqual(db.execute("SELECT story_id, story_points, owner_id FROM tasks WHERE id='task'").fetchone(), ("proposed", 5, None))
            self.assertEqual(db.execute("SELECT baseline_id, task_id, story_points, owner_id FROM sprint_baseline_tasks").fetchall(), [("baseline", "task", 5, "manager")])
            self.assertEqual(db.execute("SELECT event_kind FROM sprint_scope_events ORDER BY rowid").fetchall(),
                             [("story_admitted",), ("task_admitted",), ("task_admitted",), ("story_removed",), ("task_removed",), ("task_removed",)])
            self.assertEqual(db.execute("SELECT count(*) FROM operation_outcomes").fetchone()[0], 2)

    def test_rejects_stale_unauthorized_and_invalid_scope(self) -> None:
        row = self.proposed()
        command = self.envelope("admit", "proposed", row["story"]["membershipRevisions"])
        self.assertEqual(self.post("admit", command, csrf=False).status_code, 403)
        changed = json.loads(json.dumps(command))
        changed["expectedRevisions"][0]["revision"] -= 1
        self.assertEqual(self.post("admit", changed).status_code, 409)
        changed = json.loads(json.dumps(command))
        changed["scope"]["projectId"] = "wrong"
        self.assertEqual(self.post("admit", changed).status_code, 403)
        self.login("contributor")
        command["scope"]["actorId"] = "contributor"
        self.assertEqual(self.post("admit", command).status_code, 403)
        self.login("manager")
        command["scope"]["actorId"] = "manager"
        with sqlite3.connect(self.path) as db:
            db.execute("UPDATE sprints SET state='completed' WHERE id='sp'")
        self.assertEqual(self.post("admit", command).status_code, 409)
        with sqlite3.connect(self.path) as db:
            self.assertEqual(db.execute("SELECT count(*) FROM sprint_stories").fetchone()[0], 0)
            self.assertEqual(db.execute("SELECT count(*) FROM sprint_scope_events").fetchone()[0], 0)

    def test_admission_rechecks_proposal_and_complete_child_revision_basis(self) -> None:
        row = self.proposed()
        command = self.envelope("admit", "proposed", row["story"]["membershipRevisions"])
        missing_task = json.loads(json.dumps(command))
        missing_task["expectedRevisions"] = [r for r in missing_task["expectedRevisions"] if r["resourceId"] != "task2"]
        self.assertEqual(self.post("admit", missing_task).status_code, 409)
        with sqlite3.connect(self.path) as db:
            db.execute("INSERT INTO tasks VALUES ('new-task', 'proposed', 'T-NEW', 'New task', '', '', 1, 'backlog', 0, 0, NULL, 0, 0, NULL, 0)")
        self.assertEqual(self.post("admit", command).status_code, 409)
        with sqlite3.connect(self.path) as db:
            db.execute("DELETE FROM tasks WHERE id='new-task'")
            db.execute("UPDATE tasks SET story_id='second' WHERE id='task2'")
        self.assertEqual(self.post("admit", command).status_code, 409)
        with sqlite3.connect(self.path) as db:
            db.execute("UPDATE tasks SET story_id='proposed' WHERE id='task2'")
            db.execute("INSERT INTO sprints VALUES ('other', 'w', 'pr', 'Other Sprint', '', '2020-01-01', '2020-01-14', 20, 'active', 0)")
            db.execute("INSERT INTO sprint_teams VALUES ('other', 'team')")
            db.execute("UPDATE story_proposals SET sprint_id='other' WHERE story_id='proposed'")
        self.assertEqual(self.post("admit", command).status_code, 409)
        with sqlite3.connect(self.path) as db:
            db.execute("DELETE FROM story_proposals WHERE story_id='proposed'")
        unproposed = self.envelope("admit", "proposed", [r for r in command["expectedRevisions"] if r["resourceType"] != "story_proposal"])
        self.assertEqual(self.post("admit", unproposed).status_code, 409)
        with sqlite3.connect(self.path) as db:
            self.assertEqual(db.execute("SELECT count(*) FROM sprint_stories").fetchone()[0], 0)

    def test_incompatible_membership_is_ineligible_and_cannot_be_admitted(self) -> None:
        row = self.proposed()
        command = self.envelope("admit", "proposed", row["story"]["membershipRevisions"])
        with sqlite3.connect(self.path) as db:
            db.execute("INSERT INTO sprints VALUES ('other', 'w', 'pr', 'Other Sprint', '', '2020-01-01', '2020-01-14', 20, 'active', 0)")
            db.execute("INSERT INTO sprint_teams VALUES ('other', 'team')")
            db.execute("INSERT INTO sprint_stories VALUES ('other', 'proposed', '2020-01-01T00:00:00+00:00', NULL, 0)")
        self.assertFalse(self.proposed()["eligible"])
        self.assertEqual(self.post("admit", command).status_code, 409)
        with sqlite3.connect(self.path) as db:
            self.assertEqual(db.execute("SELECT sprint_id FROM sprint_stories WHERE story_id='proposed'").fetchall(), [("other",)])

    def test_failure_of_required_evidence_rolls_back_every_effect(self) -> None:
        command = self.envelope("admit", "proposed", self.proposed()["story"]["membershipRevisions"])
        with sqlite3.connect(self.path) as db:
            db.execute("CREATE TRIGGER fail_scope BEFORE INSERT ON sprint_scope_events BEGIN SELECT RAISE(ABORT, 'scope failure'); END")
        setattr(self.client._transport, "raise_server_exceptions", False)
        self.assertEqual(self.post("admit", command).status_code, 500)
        with sqlite3.connect(self.path) as db:
            for table in ("sprint_stories", "sprint_tasks", "sprint_scope_events", "operation_outcomes", "workspace_invalidation_outbox"):
                self.assertEqual(db.execute(f"SELECT count(*) FROM {table}").fetchone()[0], 0, table)
            self.assertEqual(db.execute("SELECT id FROM story_proposals WHERE story_id='proposed'").fetchone(), ("proposal",))

    def test_failed_removal_preserves_memberships_and_assignments(self) -> None:
        command = self.envelope("admit", "proposed", self.proposed()["story"]["membershipRevisions"])
        response = self.post("admit", command)
        self.assertEqual(response.status_code, 200, response.text)
        story = next(item for item in self.work()["items"] if item["id"] == "proposed")
        removal = self.envelope("remove", "proposed", story["membershipRevisions"])
        with sqlite3.connect(self.path) as db:
            db.execute("CREATE TRIGGER fail_scope BEFORE INSERT ON sprint_scope_events BEGIN SELECT RAISE(ABORT, 'scope failure'); END")
        setattr(self.client._transport, "raise_server_exceptions", False)
        self.assertEqual(self.post("remove", removal).status_code, 500)
        with sqlite3.connect(self.path) as db:
            self.assertEqual(db.execute("SELECT removed_at_utc, revision FROM sprint_stories WHERE story_id='proposed'").fetchone(), (None, 0))
            self.assertEqual(db.execute("SELECT count(*) FROM sprint_tasks WHERE removed_at_utc IS NULL").fetchone()[0], 2)
            self.assertEqual(db.execute("SELECT owner_id, revision FROM tasks WHERE id='task'").fetchone(), ("manager", 2))
            self.assertEqual(db.execute("SELECT count(*) FROM story_proposals WHERE story_id='proposed'").fetchone()[0], 0)
            self.assertEqual(db.execute("SELECT count(*) FROM sprint_scope_events").fetchone()[0], 3)
            self.assertEqual(db.execute("SELECT count(*) FROM operation_outcomes").fetchone()[0], 1)


if __name__ == "__main__":
    unittest.main()
