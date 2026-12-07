"""UC-172: authenticated, scoped delivery inspection through the real API."""
from __future__ import annotations

import base64
from datetime import datetime, timedelta, timezone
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
from backend.api.delivery_scope_controller import DeliveryScopeController
from backend.config.runtime_contracts import SQLITE_MIGRATION_CHECKSUMS

ROOT = Path(__file__).resolve().parents[1]
PASSWORD = "correct horse battery staple"
CAPS = ["workspace_discover", "live_subscribe", "personal_arrangement_read", "project_read", "team_read",
        "sprint_read", "delivery_work_read", "proposed_work_read", "proposal_work_read",
        "proposal_inspection_read", "proposal_estimate_read", "proposal_eligibility_read"]
PROJECT = "/api/workspaces/w/projects/pr"
SPRINT = PROJECT + "/sprints/sp"


def environment(path: Path, origin: str = "https://testserver") -> dict[str, str]:
    return {"JEXT_DATABASE_PATH": str(path), "JEXT_TRUSTED_ORIGINS": origin,
            "JEXT_SESSION_COOKIE_NAME": "jext_session", "JEXT_SESSION_LIFETIME_SECONDS": "3600",
            "JEXT_RECOVERY_LIFETIME_SECONDS": "3600",
            "JEXT_SESSION_CSRF_SECRET": base64.urlsafe_b64encode(b"s" * 32).decode().rstrip("="),
            "JEXT_ALLOCATION_CHOICES_PATH": "/api/workspaces/{workspace_id}/allocation-choices"}


def seed(path: Path) -> None:
    today = datetime.now(timezone.utc).date()
    with sqlite3.connect(path) as db:
        for name in ("sqlite_schema.sql", "sqlite_project_workflow_rules_schema.sql"):
            db.executescript((ROOT / "backend/persistence" / name).read_text())
        db.executemany("INSERT INTO schema_migrations VALUES (?, ?)", SQLITE_MIGRATION_CHECKSUMS.items())
        db.execute("INSERT INTO workspaces VALUES ('w', 'Workspace', 40, 0)")
        hashed = PasswordHasher().hash(PASSWORD)
        for actor, role in (("manager", "delivery_manager"), ("contributor", "contributor"),
                            ("viewer", "viewer"), ("admin", "workspace_administrator")):
            db.execute("INSERT INTO accounts VALUES (?, ?, ?, ?, 1, 0)", (actor, actor.title(), actor + "@example.test", hashed))
            db.execute("INSERT INTO workspace_memberships VALUES ('w', ?, 1, 40)", (actor,))
            db.execute("INSERT INTO roles VALUES (?, 'w', ?, ?, 'workspace', 'w', ?, 0)",
                       (actor + '-role', actor, role, json.dumps(CAPS)))
            db.execute("INSERT INTO role_bindings VALUES ('w', ?, 'account', ?, 'workspace', 'w')", (actor + '-role', actor))
        db.execute("INSERT INTO products VALUES ('p', 'w', 'Product', '', '', 0, 0)")
        db.executemany("INSERT INTO teams VALUES (?, 'w', ?, 0)", [("team", "Team"), ("other", "Other team")])
        db.executemany("INSERT INTO team_memberships VALUES ('w', 'team', ?)", [("manager",), ("contributor",), ("viewer",)])
        db.executemany("INSERT INTO projects VALUES (?, 'w', 'p', ?, ?, 0)", [("pr", "PR", "Project"), ("hidden", "H", "Hidden")])
        db.executemany("INSERT INTO project_team_associations VALUES (?, 'w', ?)", [("pr", "team"), ("hidden", "other")])
        db.execute("INSERT INTO initiatives VALUES ('i', 'p', 'Initiative', '', '', NULL, 0)")
        db.execute("INSERT INTO epics VALUES ('e', 'p', 'i', 'pr', 'E', 'Epic', '', '', 'now', NULL, 0)")
        for sid, title in (("story", "Admitted Story"), ("proposed", "Proposed Story"), ("removed", "Removed Story")):
            db.execute("INSERT INTO stories VALUES (?, 'p', 'e', 'pr', NULL, ?, ?, '', '', '', 'now', NULL, 0, 8, 0)", (sid, sid, title))
        for tid, story, title, points, owner in (("own", "story", "My Task", 3, "contributor"),
                                                 ("other-task", "story", "Other Task", None, "manager"),
                                                 ("removed-task", "removed", "Removed Task", 50, "manager")):
            db.execute("INSERT INTO tasks VALUES (?, ?, ?, ?, '', '', ?, 'backlog', 0, 0, ?, 0, 0, NULL, 0)", (tid, story, tid, title, points, owner))
        for sid, name, start, end in (("sp", "Current Sprint", today - timedelta(days=2), today + timedelta(days=5)),
                                       ("current-new", "New Current", today - timedelta(days=1), today + timedelta(days=1)),
                                       ("past", "Past Sprint", today - timedelta(days=30), today - timedelta(days=20)),
                                       ("future", "Future Sprint", today + timedelta(days=1), today + timedelta(days=10))):
            db.execute("INSERT INTO sprints VALUES (?, 'w', 'pr', ?, 'Deliver the goal', ?, ?, 20, 'active', 0)",
                       (sid, name, start.isoformat(), end.isoformat()))
            db.execute("INSERT INTO sprint_teams VALUES (?, 'team')", (sid,))
        db.execute("INSERT INTO sprint_stories VALUES ('sp', 'story', '2020-01-01T00:00:00+00:00', NULL, 0)")
        db.execute("INSERT INTO sprint_stories VALUES ('sp', 'removed', '2020-01-01T00:00:00+00:00', '2020-01-02T00:00:00+00:00', 0)")
        for tid in ("own", "other-task"):
            db.execute("INSERT INTO sprint_tasks VALUES ('sp', ?, 'story', '2020-01-01T00:00:00+00:00', NULL, 0)", (tid,))
        db.execute("INSERT INTO sprint_tasks VALUES ('sp', 'removed-task', 'removed', '2020-01-01T00:00:00+00:00', '2020-01-02T00:00:00+00:00', 0)")
        db.execute("INSERT INTO story_proposals VALUES ('proposed', 'proposal', 'sp', 'manager', '2020-01-01T00:00:00+00:00', 0)")


class OutlineInspectionTest(unittest.TestCase):
    def setUp(self) -> None:
        self.temp = tempfile.TemporaryDirectory(prefix="jext-uc172-")
        self.addCleanup(self.temp.cleanup)
        self.database = Path(self.temp.name) / "db.sqlite"
        seed(self.database)
        env = patch.dict(os.environ, environment(self.database))
        env.start()
        self.addCleanup(env.stop)
        self.client = TestClient(create_app(), base_url="https://testserver")
        self.client.__enter__()
        self.addCleanup(self.client.__exit__, None, None, None)

    def login(self, actor: str) -> None:
        response = self.client.post("/api/session/sign-in", headers={"Origin": "https://testserver"},
            json={"email": actor + "@example.test", "password": PASSWORD, "attemptId": actor})
        self.assertEqual(response.status_code, 200, response.text)

    def get_json(self, path: str, **params: str) -> dict:
        result = self.client.get(path, params=params)
        self.assertEqual(result.status_code, 200, result.text)
        return result.json()

    def test_outline_page_uses_authorized_content_for_each_returned_object(self) -> None:
        self.login("contributor")
        route = next(route for route in self.client.app.routes
                     if getattr(route, "path", "") == "/api/workspaces/{workspace_id}/projects/{project_id}/sprints/{sprint_id}/work")
        controller = next(cell.cell_contents for cell in route.endpoint.__closure__
                          if isinstance(cell.cell_contents, DeliveryScopeController))
        content = controller._authorized_content
        with patch.object(content, "readDeliveryPageInSession", wraps=content.readDeliveryPageInSession) as read, \
             patch.object(content, "allowsDeliverySprintInSession", wraps=content.allowsDeliverySprintInSession) as sprint_read:
            choices = self.get_json(PROJECT + "/delivery-sprints")
            self.assertTrue(sprint_read.called)
            self.assertEqual({call.kwargs["record"].id for call in sprint_read.call_args_list},
                             {choice["sprintId"] for choice in choices["sprints"]})
            self.assertTrue(all(call.kwargs["record"].project_id == "pr" for call in sprint_read.call_args_list))
            page = self.get_json(SPRINT + "/work", collection="outline_stories")
            read.assert_called_once()
            self.assertEqual((read.call_args.kwargs["workspace_id"], read.call_args.kwargs["project_id"],
                              read.call_args.kwargs["sprint_id"]), ("w", "pr", "sp"))
            self.assertEqual(set(read.call_args.kwargs["objects"]),
                             {(item["objectType"], item["id"], item["revision"]) for item in page["items"]})

    def test_discovery_shared_work_and_read_only_inspection(self) -> None:
        self.assertEqual(self.client.get(PROJECT + "/delivery-sprints").status_code, 401)
        identities = []
        for actor in ("manager", "contributor", "viewer"):
            self.login(actor)
            discovery = self.get_json("/api/workspaces/w/discovery")
            self.assertEqual([project["id"] for project in discovery["projects"]], ["pr"])
            choices = self.get_json(PROJECT + "/delivery-sprints")
            self.assertEqual([row["sprintId"] for row in choices["sprints"]], ["current-new", "sp", "past"])
            self.assertEqual([row["sprintId"] for row in self.get_json(PROJECT + "/delivery-sprints", search="past")["sprints"]], ["past"])
            self.assertEqual(self.client.get(PROJECT + "/delivery-sprints/future/context").status_code, 403)
            context = self.get_json(PROJECT + "/delivery-sprints/sp/context")
            self.assertEqual((context["projectName"], context["goal"]), ("Project", "Deliver the goal"))
            work = self.get_json(SPRINT + "/work", collection="outline_stories")
            identities.append({(item["objectType"], item["id"]) for item in work["items"]})
            self.assertEqual(work["derivedTaskPoints"], {"points": 3, "unestimatedTaskCount": 1, "complete": False})
            self.assertEqual(self.get_json(SPRINT + "/objects/task/other-task")["title"], "Other Task")
            self.assertEqual(self.get_json(SPRINT + "/objects/story/story")["title"], "Admitted Story")
            self.assertEqual([item["storyId"] for item in self.get_json(SPRINT + "/proposed-work")["items"]], ["proposed"])
            self.assertEqual(self.client.get(SPRINT + "/objects/story/removed").status_code, 404)
        self.assertEqual(identities, [{("story", "story"), ("task", "own"), ("task", "other-task")}] * 3)
        self.login("admin")
        self.assertEqual(self.client.get(PROJECT + "/delivery-sprints").status_code, 403)
        self.assertEqual(self.client.get(SPRINT + "/work", params={"collection": "outline_stories"}).status_code, 403)
        with sqlite3.connect(self.database) as db:
            self.assertEqual(db.execute("SELECT story_id, removed_at_utc FROM sprint_stories ORDER BY story_id").fetchall(), [("removed", "2020-01-02T00:00:00+00:00"), ("story", None)])
            self.assertEqual(db.execute("SELECT id, owner_id FROM tasks ORDER BY id").fetchall(), [("other-task", "manager"), ("own", "contributor"), ("removed-task", "manager")])
            self.assertEqual(db.execute("SELECT story_id, sprint_id FROM story_proposals").fetchall(), [("proposed", "sp")])

    def test_restricted_sprint_and_work_relationships_do_not_disclose(self) -> None:
        self.login("contributor")
        with sqlite3.connect(self.database) as db:
            db.execute("INSERT INTO security_policies VALUES ('policy', 'w', 'project', 'pr', ?, 0)",
                       (json.dumps({"deniedRelationships": [{"action": "sprint_read", "relationship": "project"}]}),))
        self.assertEqual(self.get_json(PROJECT + "/delivery-sprints")["sprints"], [])
        self.assertEqual(self.client.get(PROJECT + "/delivery-sprints/sp/context").status_code, 403)
        self.assertEqual(self.client.get(SPRINT + "/work", params={"collection": "outline_stories"}).status_code, 403)
        self.assertEqual(self.client.get(SPRINT + "/proposed-work").status_code, 403)
        with sqlite3.connect(self.database) as db:
            db.execute("UPDATE security_policies SET scope_kind='item', scope_id='other-task', settings=? WHERE id='policy'",
                       (json.dumps({"deniedRelationships": [{"action": "delivery_work_read", "relationship": "sprint"}]}),))
        work = self.get_json(SPRINT + "/work", collection="outline_stories")
        self.assertNotIn("other-task", [item["id"] for item in work["items"]])
        self.assertIsNone(work["derivedTaskPoints"]["points"])
        self.assertFalse(work["derivedTaskPoints"]["complete"])
        self.assertEqual(self.client.get(SPRINT + "/objects/task/other-task").status_code, 403)

    def test_bounded_continuations_keep_scope_order_and_full_totals(self) -> None:
        today = datetime.now(timezone.utc).date()
        with sqlite3.connect(self.database) as db:
            for index in range(51):
                sid = f"old-{index:02d}"
                start = today - timedelta(days=100 + index)
                db.execute("INSERT INTO sprints VALUES (?, 'w', 'pr', ?, '', ?, ?, 20, 'completed', 0)",
                           (sid, f"Older {index:02d}", start.isoformat(), (start + timedelta(days=7)).isoformat()))
                db.execute("INSERT INTO sprint_teams VALUES (?, 'team')", (sid,))
            for index in range(50):
                sid = f"bulk-{index:02d}"
                db.execute("INSERT INTO stories VALUES (?, 'p', 'e', 'pr', NULL, ?, ?, '', '', '', 'now', NULL, 0, NULL, 0)",
                           (sid, sid, sid))
                db.execute("INSERT INTO sprint_stories VALUES ('sp', ?, '2020-01-01T00:00:00+00:00', NULL, 0)", (sid,))
        self.login("contributor")
        first = self.get_json(PROJECT + "/delivery-sprints")
        self.assertEqual(len(first["sprints"]), 50)
        self.assertEqual([row["sprintId"] for row in first["sprints"][:3]], ["current-new", "sp", "past"])
        cursor = first["continuation"]
        self.assertIsNotNone(cursor)
        second = self.get_json(PROJECT + "/delivery-sprints", continuation=cursor)
        self.assertEqual(len(second["sprints"]), 4)
        self.assertIsNone(second["continuation"])
        self.assertEqual(self.client.get(PROJECT + "/delivery-sprints", params={"search": "old", "continuation": cursor}).status_code, 409)
        first_work = self.get_json(SPRINT + "/work", collection="outline_stories")
        self.assertEqual(len(first_work["items"]), 50)
        self.assertEqual(first_work["derivedTaskPoints"], {"points": 3, "unestimatedTaskCount": 1, "complete": False})
        work_cursor = first_work["continuation"]
        self.assertIsNotNone(work_cursor)
        second_work = self.get_json(SPRINT + "/work", collection="outline_stories", continuation=work_cursor)
        self.assertEqual({item["id"] for item in second_work["items"]}, {"story", "own", "other-task"})
        self.assertEqual(second_work["derivedTaskPoints"], first_work["derivedTaskPoints"])
        self.assertIsNone(second_work["continuation"])
        self.login("manager")
        self.assertEqual(self.client.get(SPRINT + "/work", params={"collection": "outline_stories", "continuation": work_cursor}).status_code, 409)


if __name__ == "__main__":
    unittest.main()
