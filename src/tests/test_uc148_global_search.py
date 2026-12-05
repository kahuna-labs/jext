"""UC-148: protected search and destination reads against SQLite and FastAPI."""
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
CAPABILITIES = ["workspace_discover", "product_read", "project_read", "team_read", "sprint_read",
                "delivery_work_read", "proposal_inspection_read", "workspace_account_read", "administration_choices_read"]


def seed(path: Path) -> None:
    with sqlite3.connect(path) as db:
        for name in ("sqlite_schema.sql", "sqlite_project_workflow_rules_schema.sql"):
            db.executescript((ROOT / "backend/persistence" / name).read_text())
        db.executemany("INSERT INTO schema_migrations VALUES (?, ?)", SQLITE_MIGRATION_CHECKSUMS.items())
        db.execute("INSERT INTO workspaces VALUES ('w', 'Workspace', 40, 0)")
        hashed = PasswordHasher().hash(PASSWORD)
        for actor, name, business_role in (("owner", "Atlas Owner", "product_owner"),
                                           ("manager", "Atlas Manager", "delivery_manager"),
                                           ("admin", "Atlas Admin", "workspace_administrator")):
            db.execute("INSERT INTO accounts VALUES (?, ?, ?, ?, 1, 0)", (actor, name, actor + "@example.test", hashed))
            db.execute("INSERT INTO workspace_memberships VALUES ('w', ?, 1, 40)", (actor,))
            db.execute("INSERT INTO roles VALUES (?, 'w', ?, ?, 'workspace', 'w', ?, 0)",
                       (actor + "-role", name, business_role, json.dumps(CAPABILITIES)))
            db.execute("INSERT INTO role_bindings VALUES ('w', ?, 'account', ?, 'workspace', 'w')", (actor + "-role", actor))
        db.execute("INSERT INTO products VALUES ('p', 'w', 'Atlas Product', '', 'Product preview', 0, 0)")
        db.execute("INSERT INTO product_owners VALUES ('po', 'p', 'w', 'owner', 0)")
        db.execute("INSERT INTO products VALUES ('hidden', 'w', 'Atlas Hidden Product', '', '', 0, 0)")
        db.execute("INSERT INTO initiatives VALUES ('hidden-i', 'hidden', 'Atlas Hidden Initiative', '', '', NULL, 0)")
        db.execute("INSERT INTO teams VALUES ('other-team', 'w', 'Other Team', 0)")
        db.execute("INSERT INTO projects VALUES ('other-pr', 'w', 'hidden', 'OTHER', 'Atlas Hidden Project', 0)")
        db.execute("INSERT INTO project_team_associations VALUES ('other-pr', 'w', 'other-team')")
        db.execute("INSERT INTO sprints VALUES ('other-sp', 'w', 'other-pr', 'Atlas Hidden Sprint', '', '2020-01-01', '2020-01-14', 20, 'active', 0)")
        db.execute("INSERT INTO sprint_teams VALUES ('other-sp', 'other-team')")
        db.execute("INSERT INTO teams VALUES ('team', 'w', 'Team', 0)")
        db.executemany("INSERT INTO team_memberships VALUES ('w', 'team', ?)", [("owner",), ("manager",), ("admin",)])
        db.execute("INSERT INTO projects VALUES ('pr', 'w', 'p', 'PR', 'Atlas Project', 0)")
        db.execute("INSERT INTO project_team_associations VALUES ('pr', 'w', 'team')")
        db.execute("INSERT INTO initiatives VALUES ('i', 'p', 'Atlas Initiative', '', '', NULL, 0)")
        db.execute("INSERT INTO epics VALUES ('e', 'p', 'i', 'pr', 'E-1', 'Atlas Epic', 'Epic preview', '', 'now', NULL, 0)")
        db.execute("INSERT INTO epics VALUES ('e2', 'p', 'i', 'pr', 'E-2', 'atlas epic', '', '', 'now', NULL, 0)")
        db.execute("INSERT INTO stories VALUES ('s', 'p', 'e', 'pr', NULL, 'S-1', 'Atlas Story', 'Story preview', '', '', 'now', NULL, 0, NULL, 0)")
        db.execute("INSERT INTO tasks VALUES ('t', 's', 'T-1', 'Atlas Task', 'Task preview', '', 3, 'in_progress', 20, 0, 'manager', 0, 0, NULL, 0)")
        db.execute("INSERT INTO sprints VALUES ('sp', 'w', 'pr', 'Atlas Sprint', 'Sprint preview', '2020-01-01', '2020-01-14', 20, 'active', 0)")
        db.execute("INSERT INTO sprint_teams VALUES ('sp', 'team')")
        db.execute("INSERT INTO sprint_stories VALUES ('sp', 's', '2020-01-01T00:00:00+00:00', NULL, 0)")
        db.execute("INSERT INTO sprint_tasks VALUES ('sp', 't', 's', '2020-01-01T00:00:00+00:00', NULL, 0)")


def environment(path: Path, origin: str = "https://testserver") -> dict[str, str]:
    return {"JEXT_DATABASE_PATH": str(path), "JEXT_TRUSTED_ORIGINS": origin,
            "JEXT_SESSION_COOKIE_NAME": "jext_session", "JEXT_SESSION_LIFETIME_SECONDS": "3600",
            "JEXT_RECOVERY_LIFETIME_SECONDS": "3600",
            "JEXT_SESSION_CSRF_SECRET": base64.urlsafe_b64encode(b"s" * 32).decode().rstrip("="),
            "JEXT_ALLOCATION_CHOICES_PATH": "/api/workspaces/{workspace_id}/allocation-choices"}


class GlobalSearchTest(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory(prefix="jext-uc148-")
        self.addCleanup(self.tmp.cleanup)
        self.database = Path(self.tmp.name) / "db.sqlite"
        seed(self.database)
        env = patch.dict(os.environ, environment(self.database))
        env.start()
        self.addCleanup(env.stop)
        self.client = TestClient(create_app(), base_url="https://testserver")
        self.client.__enter__()
        self.addCleanup(self.client.__exit__, None, None, None)

    def login(self, account: str) -> None:
        response = self.client.post("/api/session/sign-in", headers={"Origin": "https://testserver"},
                                    json={"email": account + "@example.test", "password": PASSWORD, "attemptId": account})
        self.assertEqual(response.status_code, 200, response.text)

    def search(self, term: str):
        return self.client.get("/api/workspaces/w/search", params={"term": term})

    def test_product_results_disclosure_and_destination(self) -> None:
        self.assertEqual(self.search("Atlas").status_code, 401)
        self.login("owner")
        self.assertEqual(self.search("  ").status_code, 422)
        self.assertEqual(self.search("missing").json(), [])
        response = self.search("  ATLAS  ")
        self.assertEqual(response.status_code, 200, response.text)
        rows = response.json()
        self.assertEqual([(x["objectType"], x["id"]) for x in rows],
                         [("product", "p"), ("initiative", "i"), ("epic", "e"), ("epic", "e2"),
                          ("story", "s"), ("task", "t"), ("project", "pr"), ("sprint", "sp")])
        self.assertEqual(rows[2]["preview"], "Epic preview")
        self.assertTrue(all(set(row) == {"objectType", "id", "label", "preview", "context"} for row in rows))
        self.assertEqual(rows[2]["context"], {"productId": "p"})
        work = self.client.get("/api/workspaces/w/products/p/objects/epic/e")
        self.assertEqual(work.status_code, 200, work.text)
        self.assertEqual((work.json()["objectType"], work.json()["id"]), ("epic", "e"))
        with sqlite3.connect(self.database) as db:
            db.execute("INSERT INTO security_policies VALUES ('restricted', 'w', 'item', 'e', ?, 0)",
                       (json.dumps({"deniedFields": [{"action": "product_read", "field": "description"}]}),))
        self.assertEqual(self.search("Epic preview").json(), [])
        restricted = self.search("Atlas Epic").json()
        self.assertIsNone(next(row for row in restricted if row["id"] == "e")["preview"])
        with sqlite3.connect(self.database) as db:
            db.execute("UPDATE security_policies SET settings=? WHERE id='restricted'",
                       (json.dumps({"deniedRelationships": [{"action": "product_read", "relationship": "parent"}]}),))
        self.assertFalse(any(row["id"] == "e" for row in self.search("Atlas Epic").json()))

    def test_delivery_and_directory_are_independently_authorized(self) -> None:
        self.login("manager")
        response = self.search("Atlas")
        self.assertEqual(response.status_code, 200, response.text)
        rows = response.json()
        self.assertEqual([(x["objectType"], x["id"]) for x in rows],
                         [("story", "s"), ("task", "t"), ("project", "pr"), ("sprint", "sp")])
        self.assertEqual(rows[0]["context"], {"projectId": "pr", "sprintId": "sp"})
        with sqlite3.connect(self.database) as db:
            db.execute("INSERT INTO stories VALUES ('proposed', 'p', 'e', 'pr', NULL, 'S-2', 'Proposed Search Story', '', '', '', 'now', NULL, 0, NULL, 0)")
            db.execute("INSERT INTO story_proposals VALUES ('proposed', 'proposal', 'sp', 'owner', '2020-01-01T00:00:00+00:00', 0)")
            db.execute("INSERT INTO sprints VALUES ('future', 'w', 'pr', 'Future Search Sprint', '', '2999-01-01', '2999-01-14', 20, 'planned', 0)")
            db.execute("INSERT INTO sprint_teams VALUES ('future', 'team')")
        proposed = self.search("Proposed Search Story")
        self.assertEqual(proposed.status_code, 200, proposed.text)
        self.assertEqual([(x["objectType"], x["id"], x["context"]) for x in proposed.json()],
                         [("story", "proposed", {"projectId": "pr", "sprintId": "sp"})])
        proposed_read = self.client.get("/api/workspaces/w/projects/pr/sprints/sp/objects/story/proposed")
        self.assertEqual(proposed_read.status_code, 200, proposed_read.text)
        self.assertEqual(self.search("Future Search Sprint").json(), [])
        for item in rows[:2]:
            destination = self.client.get(f"/api/workspaces/w/projects/pr/sprints/sp/objects/{item['objectType']}/{item['id']}")
            self.assertEqual(destination.status_code, 200, destination.text)
        sprint = self.client.get("/api/workspaces/w/projects/pr/delivery-sprints/sp/context")
        self.assertEqual(sprint.status_code, 200, sprint.text)
        with sqlite3.connect(self.database) as db:
            db.execute("UPDATE roles SET capability_ids=? WHERE id='manager-role'", (json.dumps(["workspace_discover"]),))
        self.assertEqual(self.search("Atlas").json(), [])
        self.assertEqual(self.client.get("/api/workspaces/w/projects/pr/sprints/sp/objects/task/t").status_code, 403)
        self.login("admin")
        users = [row for row in self.search("Atlas").json() if row["objectType"] == "user"]
        self.assertEqual([row["id"] for row in users], ["admin", "manager", "owner"])
        self.assertTrue(all(row["context"] == {} for row in users))


if __name__ == "__main__":
    unittest.main()
