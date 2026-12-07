"""UC-169: protected delivery Task creation with real SQLite and FastAPI."""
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
from starlette.testclient import _TestClientTransport

from backend.app import create_app
from backend.api.delivery_scope_controller import DeliveryScopeController
from backend.config.runtime_contracts import SQLITE_MIGRATION_CHECKSUMS

ROOT = Path(__file__).resolve().parents[1]
PASSWORD = "correct horse battery staple"
CAPS = ["workspace_discover", "project_read", "team_read", "sprint_read", "delivery_work_read",
        "proposed_work_read", "proposal_work_read", "proposal_inspection_read", "proposal_estimate_read",
        "proposal_eligibility_read", "delivery_task_create", "planning_work_read", "sprint_plan"]
BASE = "/api/workspaces/w/projects/pr/sprints/sp"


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
        for story, title in (("proposed", "Proposed Story"), ("admitted", "Admitted Story"), ("unrelated", "Unrelated Story")):
            db.execute("INSERT INTO stories VALUES (?, 'p', 'e', 'pr', NULL, ?, ?, '', '', '', 'now', NULL, 0, NULL, 3)",
                       (story, story.upper(), title))
        db.execute("INSERT INTO sprints VALUES ('sp', 'w', 'pr', 'Sprint', '', '2020-01-01', '2020-01-14', 20, 'active', 2)")
        db.execute("INSERT INTO sprint_teams VALUES ('sp', 'team')")
        db.execute("INSERT INTO story_proposals VALUES ('proposed', 'proposal', 'sp', 'manager', '2020-01-01T00:00:00+00:00', 1)")
        db.execute("INSERT INTO sprint_stories VALUES ('sp', 'admitted', '2020-01-01T00:00:00+00:00', NULL, 1)")


def environment(path: Path, origin: str = "https://testserver") -> dict[str, str]:
    return {"JEXT_DATABASE_PATH": str(path), "JEXT_TRUSTED_ORIGINS": origin,
            "JEXT_SESSION_COOKIE_NAME": "jext_session", "JEXT_SESSION_LIFETIME_SECONDS": "3600",
            "JEXT_RECOVERY_LIFETIME_SECONDS": "3600",
            "JEXT_SESSION_CSRF_SECRET": base64.urlsafe_b64encode(b"s" * 32).decode().rstrip("="),
            "JEXT_ALLOCATION_CHOICES_PATH": "/api/workspaces/{workspace_id}/allocation-choices"}


def body(key: str = "T-1", revision: int = 3) -> dict:
    return {"fields": {"workKey": key, "title": "New Task", "description": "Details", "completionCriteria": "Done"},
            "expectedStoryRevision": revision}


class DeliveryTaskCreationTest(unittest.TestCase):
    def setUp(self) -> None:
        self.temp = tempfile.TemporaryDirectory(prefix="jext-uc169-")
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
        self.headers = {"X-CSRF-Token": result.headers["X-CSRF-Token"]}

    def post(self, story: str, data: dict | None = None):
        return self.client.post(f"{BASE}/stories/{story}/tasks", headers=self.headers, json=data or body())

    def test_proposed_and_admitted_reads_follow_content_boundary(self) -> None:
        route = next(route for route in self.client.app.routes
                     if getattr(route, "path", "") == "/api/workspaces/{workspace_id}/projects/{project_id}/sprints/{sprint_id}/work")
        controller = next(cell.cell_contents for cell in route.endpoint.__closure__
                          if isinstance(cell.cell_contents, DeliveryScopeController))
        content = controller._authorized_content
        identity = controller._protected_request._identity
        with patch.object(identity, "resolveSession", wraps=identity.resolveSession) as resolve, \
             patch.object(content, "readProposedCandidates", wraps=content.readProposedCandidates) as candidates, \
             patch.object(content, "readObjectInSession", wraps=content.readObjectInSession) as read_object, \
             patch.object(controller._authorization, "evaluate", wraps=controller._authorization.evaluate) as decide:
            page = self.client.get(BASE + "/proposed-work")
            self.assertEqual(page.status_code, 200, page.text)
            self.assertEqual((candidates.call_args.kwargs["workspace_id"], candidates.call_args.kwargs["project_id"],
                              candidates.call_args.kwargs["sprint_id"]), ("w", "pr", "sp"))
            for story in ("proposed", "admitted"):
                response = self.client.get(f"{BASE}/objects/story/{story}")
                self.assertEqual(response.status_code, 200, response.text)
            self.assertTrue(any(call.kwargs.get("object_id") == "proposed" and call.kwargs.get("proposed") is True
                                for call in read_object.call_args_list))
            self.assertTrue(any(call.kwargs.get("object_id") == "admitted" and not call.kwargs.get("proposed", False)
                                for call in read_object.call_args_list))
            resolve.reset_mock()
            decide.reset_mock()
            created = self.post("proposed")
            self.assertEqual(created.status_code, 200, created.text)
            self.assertTrue(resolve.called)
            actions = [call for call in decide.call_args_list if len(call.args) > 1 and call.args[1] == "delivery_task_create"]
            self.assertTrue(any(call.kwargs.get("resource_id") == "proposed" and call.kwargs.get("principal_id") == "manager"
                                for call in actions))

    def test_proposed_and_admitted_creation_preserve_story_and_scope(self) -> None:
        proposed_page = self.client.get(BASE + "/proposed-work")
        self.assertEqual(proposed_page.status_code, 200, proposed_page.text)
        row = next(item for item in proposed_page.json()["items"] if item["storyId"] == "proposed")
        self.assertTrue(all(c["decision"] == "allowed" for c in row["story"]["controls"] if c["action"] == "delivery_task_create"))
        for story in ("proposed", "admitted"):
            detail = self.client.get(f"{BASE}/objects/story/{story}")
            self.assertEqual(detail.status_code, 200, detail.text)
            controls = detail.json()["controls"]
            self.assertEqual({c["field"] for c in controls if c["action"] == "delivery_task_create" and c["decision"] == "allowed"},
                             {None, "workKey", "title", "description", "completionCriteria"})
            self.assertFalse(any(c["action"] == "product_content_update" and c["decision"] == "allowed" for c in controls))
            response = self.post(story, body("T-" + story))
            self.assertEqual(response.status_code, 200, response.text)
            receipt = response.json()
            self.assertEqual((receipt["storyId"], receipt["projectId"], receipt["sprintId"], receipt["revision"]), (story, "pr", "sp", 0))
            if story == "proposed":
                self.assertIsNone(receipt["membership"])
            else:
                self.assertEqual(receipt["membership"], {"storyId": story, "sprintId": "sp", "taskId": receipt["taskId"], "revision": 0})
            with sqlite3.connect(self.path) as db:
                task = db.execute("SELECT story_id, work_key, title, story_points, workflow_status, completion_percentage, completed, owner_id, blocked, reassignment_pending FROM tasks WHERE id=?", (receipt["taskId"],)).fetchone()
                self.assertEqual(task, (story, "T-" + story, "New Task", None, "backlog", 0, 0, None, 0, 0))
                self.assertEqual(db.execute("SELECT count(*) FROM sprint_tasks WHERE task_id=?", (receipt["taskId"],)).fetchone()[0], int(story == "admitted"))
                self.assertEqual(db.execute("SELECT revision FROM stories WHERE id=?", (story,)).fetchone()[0], 3)
        with sqlite3.connect(self.path) as db:
            self.assertEqual(db.execute("SELECT story_id, sprint_id, revision FROM story_proposals").fetchall(), [("proposed", "sp", 1)])
            self.assertEqual(db.execute("SELECT story_id FROM sprint_stories WHERE removed_at_utc IS NULL").fetchall(), [("admitted",)])
        work = self.client.get(BASE + "/work", params={"collection": "outline_stories"})
        self.assertEqual(work.status_code, 200, work.text)
        self.assertTrue(any(item.get("workKey") == "T-admitted" for item in work.json()["items"]))

    def test_rechecks_authority_context_revision_and_csrf(self) -> None:
        self.assertEqual(self.client.post(BASE + "/stories/proposed/tasks", json=body()).status_code, 403)
        self.assertEqual(self.post("proposed", body(revision=2)).status_code, 409)
        self.assertIn(self.post("unrelated").status_code, (403, 404))
        for field in ("workKey", "title"):
            invalid = body()
            invalid["fields"][field] = "   "
            self.assertEqual(self.post("proposed", invalid).status_code, 422)
        with sqlite3.connect(self.path) as db:
            db.execute("INSERT INTO security_policies VALUES ('field-policy', 'w', 'item', 'proposed', ?, 0)",
                       (json.dumps({"deniedFields": [{"action": "delivery_task_create", "field": "description"}]}),))
        detail = self.client.get(BASE + "/objects/story/proposed")
        self.assertEqual(detail.status_code, 200, detail.text)
        self.assertTrue(any(c["action"] == "delivery_task_create" and c["field"] == "description" and c["decision"] == "denied"
                            for c in detail.json()["controls"]))
        self.assertEqual(self.post("proposed").status_code, 403)
        with sqlite3.connect(self.path) as db:
            db.execute("DELETE FROM security_policies WHERE id='field-policy'")
        with sqlite3.connect(self.path) as db:
            db.execute("UPDATE roles SET capability_ids=? WHERE id='manager-role'", (json.dumps([c for c in CAPS if c != "delivery_task_create"]),))
        self.assertEqual(self.post("proposed").status_code, 403)
        with sqlite3.connect(self.path) as db:
            db.execute("UPDATE roles SET capability_ids=? WHERE id='manager-role'", (json.dumps([c for c in CAPS if c != "proposal_inspection_read"]),))
        self.assertEqual(self.post("proposed").status_code, 403)
        self.login("contributor")
        self.assertEqual(self.post("admitted").status_code, 403)
        with sqlite3.connect(self.path) as db:
            self.assertEqual(db.execute("SELECT count(*) FROM tasks").fetchone()[0], 0)

    def test_required_effect_failure_rolls_back_task_and_membership(self) -> None:
        with sqlite3.connect(self.path) as db:
            db.execute("CREATE TRIGGER fail_activity BEFORE INSERT ON work_activity_events BEGIN SELECT RAISE(ABORT, 'activity failure'); END")
        transport = self.client._transport
        assert isinstance(transport, _TestClientTransport)
        transport.raise_server_exceptions = False
        result = self.post("admitted")
        self.assertEqual(result.status_code, 500, result.text)
        with sqlite3.connect(self.path) as db:
            self.assertEqual(db.execute("SELECT count(*) FROM tasks").fetchone()[0], 0)
            self.assertEqual(db.execute("SELECT count(*) FROM sprint_tasks").fetchone()[0], 0)
            self.assertEqual(db.execute("SELECT count(*) FROM sprint_scope_events").fetchone()[0], 0)
            self.assertEqual(db.execute("SELECT count(*) FROM work_activity_events").fetchone()[0], 0)
            self.assertEqual(db.execute("SELECT count(*) FROM workspace_invalidation_outbox").fetchone()[0], 0)


if __name__ == "__main__":
    unittest.main()
