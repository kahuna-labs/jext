"""UC-155: real Product hierarchy reads, disclosure and delivery boundaries."""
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
CAPABILITIES = ["workspace_discover", "product_read", "persona_read", "product_handoff",
                "proposal_project_read", "proposal_sprint_read", "project_read", "sprint_read", "delivery_work_read"]
BASE = "/api/workspaces/w/products/p"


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
        db.execute("INSERT INTO products VALUES ('p', 'w', 'Product', 'Product goal', 'Product summary', 0, 0)")
        db.execute("INSERT INTO products VALUES ('other', 'w', 'Other Product', '', '', 0, 0)")
        db.execute("INSERT INTO product_owners VALUES ('ownership', 'p', 'w', 'owner', 0)")
        db.execute("INSERT INTO product_owners VALUES ('other-ownership', 'other', 'w', 'outsider', 0)")
        db.execute("INSERT INTO teams VALUES ('team', 'w', 'Delivery Team', 0)")
        db.execute("INSERT INTO teams VALUES ('other-team', 'w', 'Other Team', 0)")
        db.execute("INSERT INTO projects VALUES ('pr', 'w', 'p', 'PR', 'Connected Project', 0)")
        db.execute("INSERT INTO project_team_associations VALUES ('pr', 'w', 'team')")
        db.execute("INSERT INTO projects VALUES ('other-pr', 'w', 'other', 'OT', 'Other Project', 0)")
        db.execute("INSERT INTO project_team_associations VALUES ('other-pr', 'w', 'other-team')")
        db.execute("INSERT INTO initiatives VALUES ('i', 'p', 'Initiative', '', '', 1, 0)")
        db.execute("INSERT INTO epics VALUES ('e', 'p', 'i', 'pr', 'E-1', 'Current Epic', '', '', 'now', 1, 0)")
        db.execute("INSERT INTO epics VALUES ('done-e', 'p', 'i', NULL, 'E-2', 'Done Epic', '', '', 'done', 2, 0)")
        db.execute("INSERT INTO personas VALUES ('persona', 'p', 'Researcher', '', '{}', 0)")
        db.execute("INSERT INTO stories VALUES ('s', 'p', 'e', 'pr', 'persona', 'S-1', 'Current Story', '', '', '', 'now', 1, 0, 8, 0)")
        db.execute("INSERT INTO stories VALUES ('done-s', 'p', 'e', NULL, NULL, 'S-2', 'Done Story', '', '', '', 'done', 2, 1, NULL, 0)")
        db.execute("INSERT INTO tasks VALUES ('t1', 's', 'T-1', 'First Task', '', '', 3, 'in_progress', 20, 0, NULL, 0, 0, NULL, 0)")
        db.execute("INSERT INTO tasks VALUES ('t2', 's', 'T-2', 'Second Task', '', '', NULL, 'backlog', 0, 0, NULL, 0, 0, NULL, 0)")
        db.execute("INSERT INTO sprints VALUES ('sp', 'w', 'pr', 'Sprint', '', '2020-01-01', '2020-01-14', 20, 'active', 0)")
        db.execute("INSERT INTO sprint_teams VALUES ('sp', 'team')")
        db.execute("INSERT INTO sprint_stories VALUES ('sp', 's', '2020-01-01T00:00:00+00:00', NULL, 0)")
        db.execute("INSERT INTO story_proposals VALUES ('done-s', 'proposal', 'sp', 'owner', '2020-01-01T00:00:00+00:00', 0)")


class ProductBacklogTest(unittest.TestCase):
    def setUp(self) -> None:
        self.temp = tempfile.TemporaryDirectory(prefix="jext-uc155-")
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

    def test_owned_hierarchy_pagination_disclosure_and_project_boundary(self) -> None:
        self.assertEqual(self.client.get(BASE + "/hierarchy").status_code, 401)
        self.login("owner")
        discovery = self.client.get("/api/workspaces/w/discovery")
        self.assertEqual(discovery.status_code, 200, discovery.text)
        self.assertEqual([p["id"] for p in discovery.json()["productDirectory"]["products"]], ["p"])
        self.assertEqual(discovery.json()["projects"], [])
        self.assertEqual(self.client.get("/api/workspaces/w/products/other/hierarchy").status_code, 403)
        choices = self.client.get(BASE + "/handoff-projects", params={"sourceType": "story", "sourceId": "s"})
        self.assertEqual(choices.status_code, 200, choices.text)
        self.assertEqual([(x["projectId"], x.get("name")) for x in choices.json()["projects"]], [("pr", "Connected Project")])
        self.assertEqual(self.client.get("/api/workspaces/w/projects/pr/delivery-sprints").status_code, 403)

        items = []
        cursor = None
        while True:
            params = {"pageSize": 2}
            if cursor:
                params["continuation"] = cursor
            page = self.client.get(BASE + "/hierarchy", params=params)
            self.assertEqual(page.status_code, 200, page.text)
            body = page.json()
            self.assertEqual(body["product"]["goal"], "Product goal")
            self.assertEqual(body["derivedTaskPoints"], {"points": 3.0, "unestimatedTaskCount": 1, "complete": True})
            items.extend(body["items"])
            cursor = body["continuation"]
            if cursor is None:
                break
            wrong = self.client.get(BASE + "/hierarchy", params={"pageSize": 3, "continuation": cursor})
            self.assertEqual(wrong.status_code, 422, wrong.text)
        self.assertEqual({x["id"] for x in items}, {"i", "e", "done-e", "s", "done-s", "t1", "t2"})
        story = next(x for x in items if x["id"] == "s")
        self.assertEqual((story["parentId"], story["horizon"], story["personaId"], story["provisionalStoryPoints"]), ("e", "now", "persona", 8))
        self.assertNotIn("admissions", story)  # Product ownership alone does not grant delivery access.
        proposed = next(x for x in items if x["id"] == "done-s")
        self.assertEqual(proposed["proposal"]["sprintId"], "sp")

        with sqlite3.connect(self.database) as db:
            db.execute("INSERT INTO team_memberships VALUES ('w', 'team', 'owner')")
            db.execute("INSERT INTO security_policies VALUES ('restricted', 'w', 'item', 't1', ?, 0)",
                       (json.dumps({"deniedFields": [{"action": "product_read", "field": "title"}]}),))
        branch = self.client.get(BASE + "/hierarchy", params={"branchType": "story", "branchId": "s", "pageSize": 2})
        self.assertEqual(branch.status_code, 200, branch.text)
        branch_body = branch.json()
        self.assertEqual(branch_body["items"][0]["admissions"], [{"storyId": "s", "projectId": "pr", "sprintId": "sp"}])
        self.assertNotIn("title", next(x for x in branch_body["items"] if x["id"] == "t1"))
        self.assertIsNotNone(branch_body["continuation"])
        next_page = self.client.get(BASE + "/hierarchy", params={"branchType": "story", "branchId": "s", "pageSize": 2, "continuation": branch_body["continuation"]})
        self.assertEqual(next_page.status_code, 200, next_page.text)
        self.assertEqual([x["id"] for x in next_page.json()["items"]], ["t2"])
        filtered = self.client.get(BASE + "/hierarchy", params={"filters": json.dumps({"search": "First Task"})})
        self.assertEqual(filtered.status_code, 200, filtered.text)
        self.assertEqual(filtered.json()["items"], [])
        with sqlite3.connect(self.database) as db:
            db.execute("INSERT INTO security_policies VALUES ('delivery-fields', 'w', 'workspace', 'w', ?, 0)",
                       (json.dumps({"deniedFields": [{"action": "project_read", "field": "id"},
                                                    {"action": "sprint_read", "field": "id"}]}),))
        partial = self.client.get(BASE + "/objects/story/s")
        self.assertEqual(partial.status_code, 200, partial.text)
        self.assertEqual(partial.json()["admissions"], [{"storyId": "s"}])
        with sqlite3.connect(self.database) as db:
            db.execute("UPDATE security_policies SET settings=? WHERE id='delivery-fields'",
                       (json.dumps({"deniedRelationships": [{"action": "delivery_work_read", "relationship": "sprint"}]}),))
        hidden = self.client.get(BASE + "/objects/story/s")
        self.assertEqual(hidden.status_code, 200, hidden.text)
        self.assertNotIn("admissions", hidden.json())
        self.login("outsider")
        self.assertEqual(self.client.get(BASE + "/hierarchy").status_code, 403)
        self.login("owner")
        with sqlite3.connect(self.database) as db:
            db.execute("UPDATE products SET archived=1 WHERE id='p'")
        archived = self.client.get(BASE + "/hierarchy")
        self.assertEqual(archived.status_code, 403)
        self.assertNotIn("Current Story", archived.text)


if __name__ == "__main__":
    unittest.main()
