"""UC-157: Product work handoff through the real API and SQLite."""
from __future__ import annotations

import base64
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

from backend.app import create_app
from backend.config.runtime_contracts import SQLITE_MIGRATION_CHECKSUMS

ROOT = Path(__file__).resolve().parents[1]
PASSWORD = "correct horse battery staple"
CAPS = ["workspace_discover", "product_read", "product_handoff", "proposal_recovery",
        "proposal_project_read", "proposal_sprint_read", "project_read", "sprint_read",
        "delivery_work_read", "proposed_work_read", "proposal_work_read", "proposal_inspection_read",
        "proposal_estimate_read", "proposal_eligibility_read"]
PRODUCT = "/api/workspaces/w/products/p"
COMMAND = "/api/workspaces/w/planning/proposal-commands"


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
                       (actor + "-role", actor, json.dumps(CAPS)))
            db.execute("INSERT INTO role_bindings VALUES ('w', ?, 'account', ?, 'workspace', 'w')", (actor + "-role", actor))
        db.execute("INSERT INTO products VALUES ('p', 'w', 'Product', 'Goal', '', 0, 0)")
        db.execute("INSERT INTO products VALUES ('other', 'w', 'Other Product', '', '', 0, 0)")
        db.execute("INSERT INTO product_owners VALUES ('owner-p', 'p', 'w', 'owner', 0)")
        db.execute("INSERT INTO product_owners VALUES ('owner-other', 'other', 'w', 'outsider', 0)")
        for team, project, product, name, sprint in (("t1", "pr1", "p", "First Project", "sp1"),
                                                      ("t2", "pr2", "p", "Second Project", "sp2"),
                                                      ("t3", "pr3", "other", "Other Project", "sp3")):
            db.execute("INSERT INTO teams VALUES (?, 'w', ?, 0)", (team, team))
            db.execute("INSERT INTO projects VALUES (?, 'w', ?, ?, ?, 0)", (project, product, project.upper(), name))
            db.execute("INSERT INTO project_team_associations VALUES (?, 'w', ?)", (project, team))
            db.execute("INSERT INTO sprints VALUES (?, 'w', ?, ?, '', '2025-01-01', '2025-01-14', 20, 'planned', 0)",
                       (sprint, project, "Sprint " + sprint[-1]))
            db.execute("INSERT INTO sprint_teams VALUES (?, ?)", (sprint, team))
        db.execute("INSERT INTO accounts VALUES ('manager', 'Manager', 'manager@example.test', ?, 1, 0)", (hashed,))
        db.execute("INSERT INTO workspace_memberships VALUES ('w', 'manager', 1, 40)")
        manager_caps = CAPS + ["team_read", "sprint_plan", "proposal_plan_source", "story_admit"]
        db.execute("INSERT INTO roles VALUES ('manager-role', 'w', 'Manager', 'delivery_manager', 'workspace', 'w', ?, 0)",
                   (json.dumps(manager_caps),))
        db.execute("INSERT INTO role_bindings VALUES ('w', 'manager-role', 'account', 'manager', 'workspace', 'w')")
        db.execute("INSERT INTO team_memberships VALUES ('w', 't2', 'manager')")
        db.execute("INSERT INTO initiatives VALUES ('i', 'p', 'Initiative', '', '', 1, 0)")
        db.execute("INSERT INTO epics VALUES ('e', 'p', 'i', 'pr1', 'E-1', 'Epic', '', '', 'now', 1, 0)")
        for ident, title, horizon in (("s1", "First Story", "now"), ("s2", "Second Story", "now"), ("later", "Later Story", "later")):
            db.execute("INSERT INTO stories VALUES (?, 'p', 'e', 'pr1', NULL, ?, ?, '', '', '', ?, NULL, 0, NULL, 0)",
                       (ident, ident.upper(), title, horizon))


def revision(kind: str, ident: str, value: int = 0) -> dict:
    return {"resourceType": kind, "resourceId": ident, "revision": value}


def story_command(actor: str = "owner", project: str = "pr1", sprint: str = "sp1") -> dict:
    return {"version": 1, "operationKind": "proposal.story.create",
            "scope": {"actorId": actor, "workspaceId": "w"},
            "intent": {"productId": "p", "storyId": "s1", "destinationProjectId": project, "destinationSprintId": sprint},
            "expectedRevisions": [revision("story", "s1"), revision("sprint", sprint)]}


class ProductWorkHandoffTest(unittest.TestCase):
    def setUp(self) -> None:
        self.temp = tempfile.TemporaryDirectory(prefix="jext-uc157-")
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

    def choices(self, kind: str, source: str, project: str = "pr1", sprint: str | None = None):
        params = {"productId": "p", "sourceType": kind, "sourceId": source,
                  "kind": "affectedStories" if sprint else "sprints"}
        if sprint:
            params["sprintId"] = sprint
        return self.client.get(f"/api/workspaces/w/projects/{project}/handoff-sprints", params=params)

    def post(self, command: dict, *, csrf: bool = True, operation: str | None = None):
        headers = {"Idempotency-Key": operation or str(uuid4())}
        if csrf:
            headers.update(self.headers)
        return self.client.post(COMMAND, headers=headers, json=command)

    def test_handoff_choices_use_authorized_content_for_source_and_destination(self) -> None:
        route = next(route for route in self.client.app.routes
                     if getattr(route, "path", "") == "/api/workspaces/{workspace_id}/projects/{project_id}/handoff-sprints")
        content = route.endpoint.__self__._authorized_content
        with patch.object(content, "readObjectInSession", wraps=content.readObjectInSession) as source, \
             patch.object(content, "allowsHandoffSprintInSession", wraps=content.allowsHandoffSprintInSession) as destination:
            response = self.choices("story", "s1")
            self.assertEqual(response.status_code, 200, response.text)
            self.assertEqual((source.call_args.kwargs["object_type"], source.call_args.kwargs["object_id"],
                              source.call_args.kwargs["product_id"]), ("story", "s1", "p"))
            self.assertTrue(destination.called)
            self.assertTrue(all(call.kwargs["project_id"] == "pr1" and call.kwargs["product_id"] == "p"
                                for call in destination.call_args_list))
            source.reset_mock()
            response = self.choices("epic", "e", sprint="sp1")
            self.assertEqual(response.status_code, 200, response.text)
            self.assertTrue(any(call.kwargs["object_type"] == "epic" and call.kwargs["object_id"] == "e"
                                for call in source.call_args_list))
            self.assertTrue(any(call.kwargs["object_type"] == "story" for call in source.call_args_list))

    def test_story_choice_confirmation_and_server_revalidation(self) -> None:
        projects = self.client.get(PRODUCT + "/handoff-projects", params={"sourceType": "story", "sourceId": "s1"})
        self.assertEqual(projects.status_code, 200, projects.text)
        self.assertTrue(projects.json()["complete"])
        self.assertEqual({p["projectId"] for p in projects.json()["projects"]}, {"pr1", "pr2"})
        with sqlite3.connect(self.database) as db:
            db.execute("INSERT INTO security_policies VALUES ('hidden-name', 'w', 'project', 'pr2', ?, 0)",
                       (json.dumps({"deniedFields": [{"action": "proposal_project_read", "field": "name"}]}),))
        filtered = self.client.get(PRODUCT + "/handoff-projects", params={"sourceType": "story", "sourceId": "s1"})
        self.assertEqual(filtered.status_code, 200, filtered.text)
        self.assertNotIn("name", next(p for p in filtered.json()["projects"] if p["projectId"] == "pr2"))
        for project, sprint in (("pr1", "sp1"), ("pr2", "sp2")):
            response = self.choices("story", "s1", project)
            self.assertEqual(response.status_code, 200, response.text)
            self.assertEqual([(s["id"], s["eligible"]) for s in response.json()["sprints"]], [(sprint, True)])
        before = self.client.get(PRODUCT + "/objects/story/s1")
        self.assertEqual(before.status_code, 200, before.text)
        self.assertIsNone(before.json()["proposal"])
        command = story_command(project="pr2", sprint="sp2")
        self.assertEqual(self.post(command, csrf=False).status_code, 403)
        stale = json.loads(json.dumps(command))
        stale["expectedRevisions"][1]["revision"] = 1
        self.assertEqual(self.post(stale).status_code, 409)
        with sqlite3.connect(self.database) as db:
            db.execute("INSERT INTO security_policies VALUES ('withdraw-handoff', 'w', 'workspace', 'w', ?, 0)",
                       (json.dumps({"deniedCapabilities": ["product_handoff"]}),))
        self.assertEqual(self.post(command).status_code, 403)
        with sqlite3.connect(self.database) as db:
            db.execute("DELETE FROM security_policies WHERE id='withdraw-handoff'")
        self.assertNotEqual(self.post(story_command(project="pr3", sprint="sp3")).status_code, 200)
        self.login("outsider")
        self.assertNotEqual(self.client.get(PRODUCT + "/handoff-projects", params={"sourceType": "story", "sourceId": "s1"}).status_code, 200)
        self.assertNotEqual(self.post(story_command(actor="outsider")).status_code, 200)
        self.login("owner")
        op = str(uuid4())
        result = self.post(command, operation=op)
        self.assertEqual(result.status_code, 200, result.text)
        receipt = result.json()
        self.assertEqual((receipt["stories"][0]["storyId"], receipt["stories"][0]["sprintId"]), ("s1", "sp2"))
        self.assertEqual(self.post(command, operation=op).json(), receipt)
        after = self.client.get(PRODUCT + "/objects/story/s1")
        self.assertEqual(after.status_code, 200, after.text)
        self.assertEqual(after.json()["parentId"], "e")
        self.assertEqual(after.json()["proposal"]["sprintId"], "sp2")
        self.login("manager")
        outlined = self.client.get("/api/workspaces/w/projects/pr2/sprints/sp2/proposed-work")
        self.assertEqual(outlined.status_code, 200, outlined.text)
        self.assertEqual([item["storyId"] for item in outlined.json()["items"]], ["s1"])
        self.assertEqual(outlined.json()["items"][0]["story"]["parentId"], "e")
        with sqlite3.connect(self.database) as db:
            self.assertEqual(db.execute("SELECT product_id, epic_id, default_project_id, horizon FROM stories WHERE id='s1'").fetchone(), ("p", "e", "pr1", "now"))
            self.assertEqual(db.execute("SELECT story_id, sprint_id FROM story_proposals").fetchall(), [("s1", "sp2")])
            self.assertEqual(db.execute("SELECT count(*) FROM sprint_stories").fetchone()[0], 0)

    def test_epic_handoff_requires_current_complete_story_set(self) -> None:
        result = self.choices("epic", "e", sprint="sp1")
        self.assertEqual(result.status_code, 200, result.text)
        body = result.json()
        self.assertTrue(body["complete"])
        eligible = [s for s in body["stories"] if s["eligible"]]
        self.assertEqual([s["storyId"] for s in eligible], ["s1", "s2"])
        affected = [{"storyId": s["storyId"], "storyRevision": s["revision"],
                     "formerProposalId": None, "formerProposalRevision": None, "formerSprintId": None} for s in eligible]
        command = {"version": 1, "operationKind": "proposal.epic.handoff", "scope": {"actorId": "owner", "workspaceId": "w"},
                   "intent": {"productId": "p", "epicId": "e", "destinationProjectId": "pr1", "destinationSprintId": "sp1", "affectedStories": affected},
                   "expectedRevisions": [revision("epic", "e"), revision("sprint", "sp1"), revision("story", "s1"), revision("story", "s2")]}
        incomplete = json.loads(json.dumps(command))
        incomplete["intent"]["affectedStories"] = incomplete["intent"]["affectedStories"][:1]
        incomplete["expectedRevisions"] = [r for r in incomplete["expectedRevisions"] if r["resourceId"] != "s2"]
        self.assertEqual(self.post(incomplete).status_code, 409)
        with sqlite3.connect(self.database) as db:
            db.execute("UPDATE stories SET revision=revision+1 WHERE id='s2'")
        self.assertEqual(self.post(command).status_code, 409)
        with sqlite3.connect(self.database) as db:
            self.assertEqual(db.execute("SELECT count(*) FROM story_proposals").fetchone()[0], 0)
            db.execute("UPDATE stories SET revision=0 WHERE id='s2'")
        result = self.post(command)
        self.assertEqual(result.status_code, 200, result.text)
        self.assertEqual({s["storyId"] for s in result.json()["stories"]}, {"s1", "s2"})
        with sqlite3.connect(self.database) as db:
            self.assertEqual(db.execute("SELECT story_id, sprint_id FROM story_proposals ORDER BY story_id").fetchall(), [("s1", "sp1"), ("s2", "sp1")])
            self.assertEqual(db.execute("SELECT count(*) FROM sprint_stories").fetchone()[0], 0)
            self.assertEqual(db.execute("SELECT id, epic_id FROM stories ORDER BY id").fetchall(), [("later", "e"), ("s1", "e"), ("s2", "e")])


if __name__ == "__main__":
    unittest.main()
