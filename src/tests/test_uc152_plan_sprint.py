"""UC-152: authenticated Sprint proposals against the application and SQLite."""
from __future__ import annotations

import base64
from datetime import date, timedelta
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
from sqlalchemy import text

from backend.app import create_app
from backend.config.runtime_contracts import SQLITE_MIGRATION_CHECKSUMS
from backend.domain.categories import AccessDecisionServerCategory
from backend.domain.security import SecurityResourceScopeServerValue
from backend.persistence.security_configuration_and_audit_data_access_manager import SecurityConfigurationAndAuditDataAccessManager

ROOT = Path(__file__).resolve().parents[1]
PASSWORD = "correct horse battery staple"
CAPABILITIES = ["workspace_discover", "live_subscribe", "project_read", "team_read", "sprint_read",
                "sprint_plan", "planning_work_read", "proposal_plan_source", "proposal_managed_recovery",
                "product_read", "delivery_work_read", "proposed_work_read", "proposal_work_read",
                "proposal_inspection_read", "proposal_estimate_read", "proposal_eligibility_read"]
COMMAND = "/api/workspaces/w/planning/proposal-commands"


def environment(path: Path, origin: str = "https://testserver") -> dict[str, str]:
    return {"JEXT_DATABASE_PATH": str(path), "JEXT_TRUSTED_ORIGINS": origin,
            "JEXT_SESSION_COOKIE_NAME": "jext_session", "JEXT_SESSION_LIFETIME_SECONDS": "3600",
            "JEXT_RECOVERY_LIFETIME_SECONDS": "3600",
            "JEXT_SESSION_CSRF_SECRET": base64.urlsafe_b64encode(b"s" * 32).decode().rstrip("="),
            "JEXT_ALLOCATION_CHOICES_PATH": "/api/workspaces/{workspace_id}/allocation-choices"}


def seed(path: Path) -> None:
    today = date.today()
    with sqlite3.connect(path) as db:
        for name in ("sqlite_schema.sql", "sqlite_project_workflow_rules_schema.sql"):
            db.executescript((ROOT / "backend/persistence" / name).read_text())
        db.executemany("INSERT INTO schema_migrations VALUES (?, ?)", SQLITE_MIGRATION_CHECKSUMS.items())
        db.execute("INSERT INTO workspaces VALUES ('w', 'Workspace', 40, 0)")
        hashed = PasswordHasher().hash(PASSWORD)
        db.execute("INSERT INTO accounts VALUES ('manager', 'Manager', 'manager@example.test', ?, 1, 0)", (hashed,))
        db.execute("INSERT INTO workspace_memberships VALUES ('w', 'manager', 1, 40)")
        db.execute("INSERT INTO roles VALUES ('role', 'w', 'Manager', 'delivery_manager', 'workspace', 'w', ?, 0)", (json.dumps(CAPABILITIES),))
        db.execute("INSERT INTO role_bindings VALUES ('w', 'role', 'account', 'manager', 'workspace', 'w')")
        db.execute("INSERT INTO products VALUES ('p', 'w', 'Product', '', '', 0, 0)")
        db.execute("INSERT INTO teams VALUES ('t', 'w', 'Team', 0)")
        db.execute("INSERT INTO team_memberships VALUES ('w', 't', 'manager')")
        db.execute("INSERT INTO projects VALUES ('pr', 'w', 'p', 'PR', 'Project', 0)")
        db.execute("INSERT INTO project_team_associations VALUES ('pr', 'w', 't')")
        db.execute("INSERT INTO initiatives VALUES ('i', 'p', 'Initiative', '', '', 1, 0)")
        db.execute("INSERT INTO epics VALUES ('e', 'p', 'i', 'pr', 'E-1', 'Epic', '', '', 'now', 1, 0)")
        for story, title, horizon in (("s", "Checkout", "now"), ("later", "Later Story", "later")):
            db.execute("INSERT INTO stories VALUES (?, 'p', 'e', 'pr', NULL, ?, ?, '', '', '', ?, NULL, 0, 5, 0)",
                       (story, story.upper(), title, horizon))
        for sprint, name, state, offset in (("sp1", "First Sprint", "active", -1),
                                             ("sp2", "Second Sprint", "planned", 5),
                                             ("closed", "Closed Sprint", "completed", 10)):
            start = today + timedelta(days=offset)
            db.execute("INSERT INTO sprints VALUES (?, 'w', 'pr', ?, '', ?, ?, 30, ?, 0)",
                       (sprint, name, start.isoformat(), (start + timedelta(days=3)).isoformat(), state))
            db.execute("INSERT INTO sprint_teams VALUES (?, 't')", (sprint,))


def rev(kind: str, ident: str, value: int = 0) -> dict:
    return {"resourceType": kind, "resourceId": ident, "revision": value}


def command(kind: str, sprint: str | None = None, proposal: str | None = None,
            former: str | None = None, proposal_revision: int = 0) -> dict:
    intent: dict[str, str | None] = {"productId": "p", "storyId": "s"}
    revisions = [rev("story", "s")]
    if sprint is not None:
        intent.update(destinationProjectId="pr", destinationSprintId=sprint)
        revisions.append(rev("sprint", sprint))
    if proposal is not None:
        intent.update(formerProposalId=proposal, formerSprintId=former)
        revisions.append(rev("story_proposal", proposal, proposal_revision))
    return {"version": 1, "operationKind": "proposal.story." + kind,
            "scope": {"actorId": "manager", "workspaceId": "w"},
            "intent": intent, "expectedRevisions": revisions}


class PlanProposalApiTest(unittest.TestCase):
    def setUp(self) -> None:
        self.temp = tempfile.TemporaryDirectory(prefix="jext-uc152-api-")
        self.addCleanup(self.temp.cleanup)
        self.database = Path(self.temp.name) / "db.sqlite"
        seed(self.database)
        env = patch.dict(os.environ, environment(self.database))
        env.start()
        self.addCleanup(env.stop)
        self.client = TestClient(create_app(), base_url="https://testserver")
        self.client.__enter__()
        self.addCleanup(self.client.__exit__, None, None, None)
        response = self.client.post("/api/session/sign-in", headers={"Origin": "https://testserver"},
                                    json={"email": "manager@example.test", "password": PASSWORD, "attemptId": "login"})
        self.assertEqual(response.status_code, 200, response.text)
        self.csrf = response.headers["X-CSRF-Token"]

    def post(self, body: dict, operation: str | None = None, csrf: bool = True):
        headers = {"Idempotency-Key": operation or str(uuid4())}
        if csrf:
            headers["X-CSRF-Token"] = self.csrf
        return self.client.post(COMMAND, headers=headers, json=body)

    def test_available_work_and_proposal_follow_their_registered_boundaries(self) -> None:
        route = next(route for route in self.client.app.routes
                     if getattr(route, "path", "") == "/api/workspaces/{workspace_id}/planning/proposal-commands")
        controller = route.endpoint.__self__
        content = controller._authorized_content
        identity = controller._protected_request._identity
        with patch.object(identity, "resolveSession", wraps=identity.resolveSession) as resolve, \
             patch.object(content, "readAvailableWork", wraps=content.readAvailableWork) as available, \
             patch.object(controller._authorization, "evaluate", wraps=controller._authorization.evaluate) as decide:
            response = self.client.get("/api/workspaces/w/planning/available-work",
                                       params={"projectId": "pr", "epicId": "e", "collection": "stories"})
            self.assertEqual(response.status_code, 200, response.text)
            self.assertEqual([entry["item"]["id"] for entry in response.json()["entries"]], ["s"])
            self.assertEqual(available.await_args.args[0], "w")
            self.assertEqual(available.await_args.args[1].get("projectId"), "pr")
            self.assertEqual(available.await_args.args[2].account_id, "manager")
            resolve.reset_mock()
            result = self.post(command("create", "sp1"))
            self.assertEqual(result.status_code, 200, result.text)
            self.assertTrue(resolve.called)
            self.assertTrue(any(len(call.args) > 1 and call.args[1] == "sprint_plan" and
                                call.kwargs.get("principal_id") == "manager" and call.kwargs.get("resource_id") == "pr"
                                for call in decide.call_args_list))

    def test_available_work_uses_current_read_snapshot_without_reloading_each_policy(self) -> None:
        with sqlite3.connect(self.database) as db:
            db.execute("INSERT INTO security_policies VALUES ('hide-title', 'w', 'project', 'pr', ?, 0)",
                       (json.dumps({"deniedFields": [{"action": "planning_work_read", "field": "title"}]}),))
        calls = []
        original = SecurityConfigurationAndAuditDataAccessManager.policies
        def observe(manager, session, **kwargs):
            calls.append((session, kwargs["principal_id"], kwargs["scope"]))
            return original(manager, session, **kwargs)
        params = {"projectId": "pr", "epicId": "e", "collection": "stories"}
        with patch.object(SecurityConfigurationAndAuditDataAccessManager, "policies", autospec=True, side_effect=observe):
            hidden = self.client.get("/api/workspaces/w/planning/available-work", params=params)
        self.assertEqual(hidden.status_code, 200, hidden.text)
        self.assertNotIn("title", hidden.json()["entries"][0]["item"])
        self.assertLess(len(calls), 25, "The one-Story read made excessive scoped policy lookups")
        with sqlite3.connect(self.database) as db:
            db.execute("DELETE FROM security_policies WHERE id='hide-title'")
        visible = self.client.get("/api/workspaces/w/planning/available-work", params=params)
        self.assertEqual(visible.status_code, 200, visible.text)
        self.assertEqual(visible.json()["entries"][0]["item"]["title"], "Checkout")

    def test_write_transaction_rechecks_policy_after_a_change(self) -> None:
        route = next(route for route in self.client.app.routes
                     if getattr(route, "path", "") == "/api/workspaces/{workspace_id}/planning/proposal-commands")
        controller = route.endpoint.__self__
        producer = controller._authorization
        scope = SecurityResourceScopeServerValue("w", "project", "pr")
        policy = json.dumps({"deniedFields": [{"action": "planning_work_read", "field": "title"}]})
        def change(session):
            def decision():
                return producer.evaluate(scope, "planning_work_read", session=session, principal_id="manager",
                                         resource_kind="story", resource_id="s", field="title").decision
            before = decision()
            session.execute(text("INSERT INTO security_policies VALUES ('changed', 'w', 'project', 'pr', :policy, 0)"),
                            {"policy": policy})
            after = decision()
            session.execute(text("DELETE FROM security_policies WHERE id='changed'"))
            return before, after
        self.assertEqual(controller._authorized_content._persistence.runTransaction(change),
                         (AccessDecisionServerCategory.ALLOWED, AccessDecisionServerCategory.DENIED))

    def test_create_move_remove_and_recover_without_admission(self) -> None:
        def proposal_points(sprint: str):
            response = self.client.get(f"/api/workspaces/w/projects/pr/sprints/{sprint}/planning-details")
            self.assertEqual(response.status_code, 200, response.text)
            return response.json()["summary"].get("provisionalPoints")

        self.assertEqual(proposal_points("sp1"), 0)
        page = self.client.get("/api/workspaces/w/planning/available-work", params={"projectId": "pr", "epicId": "e", "collection": "stories"})
        self.assertEqual(page.status_code, 200, page.text)
        entries = page.json()["entries"]
        self.assertEqual([x["item"]["id"] for x in entries], ["s"])
        self.assertEqual(entries[0]["item"]["productId"], "p")
        self.assertIsNone(entries[0]["proposal"])
        self.assertEqual(entries[0]["proposalSources"][0]["control"]["decision"], "allowed")
        create = command("create", "sp1")
        self.assertEqual(self.post(create, csrf=False).status_code, 403)
        self.assertEqual(self.post(command("create", "closed")).status_code, 409)
        stale = command("create", "sp1")
        stale["expectedRevisions"][0]["revision"] = 1
        self.assertEqual(self.post(stale).status_code, 409)
        with sqlite3.connect(self.database) as db:
            db.execute("INSERT INTO security_policies VALUES ('no-plan', 'w', 'project', 'pr', ?, 0)",
                       (json.dumps({"deniedCapabilities": ["sprint_plan"]}),))
        self.assertEqual(self.post(create).status_code, 403)
        with sqlite3.connect(self.database) as db:
            db.execute("DELETE FROM security_policies WHERE id='no-plan'")
        operation = str(uuid4())
        result = self.post(create, operation)
        self.assertEqual(result.status_code, 200, result.text)
        receipt = result.json()
        self.assertEqual(proposal_points("sp1"), 5)
        proposal_id = receipt["stories"][0]["proposalId"]
        self.assertEqual(receipt["stories"][0]["sprintId"], "sp1")
        self.assertEqual(self.post(create, operation).json(), receipt)
        changed = command("create", "sp2")
        self.assertEqual(self.post(changed, operation).status_code, 409)
        digest = "sha256=" + hashlib.sha256(rfc8785.dumps(create)).hexdigest()
        url = f"/api/workspaces/w/operation-outcomes/proposal.story.create/{operation}"
        outcome = self.client.get(url, headers={"X-Operation-Intent-Digest": digest})
        self.assertEqual(outcome.status_code, 200, outcome.text)
        self.assertEqual(outcome.json()["receipt"], receipt)
        self.assertNotEqual(self.client.get(url, headers={"X-Operation-Intent-Digest": "sha256=" + "0" * 64}).status_code, 200)
        # Removal must retain any independent Sprint admission.
        with sqlite3.connect(self.database) as db:
            db.execute("INSERT INTO sprint_stories VALUES ('sp1', 's', '2026-01-01T00:00:00Z', NULL, 0)")
        move = command("move", "sp2", proposal_id, "sp1")
        result = self.post(move)
        self.assertEqual(result.status_code, 200, result.text)
        self.assertEqual(result.json()["stories"][0]["formerSprintId"], "sp1")
        self.assertEqual(proposal_points("sp1"), 0)
        self.assertEqual(proposal_points("sp2"), 5)
        self.assertEqual(self.post(command("remove", proposal=proposal_id, former="sp2", proposal_revision=0)).status_code, 409)
        result = self.post(command("remove", proposal=proposal_id, former="sp2", proposal_revision=1))
        self.assertEqual(result.status_code, 200, result.text)
        self.assertIsNone(result.json()["stories"][0]["proposalId"])
        self.assertEqual(proposal_points("sp2"), 0)
        with sqlite3.connect(self.database) as db:
            self.assertEqual(db.execute("SELECT count(*) FROM story_proposals").fetchone()[0], 0)
            self.assertEqual(db.execute("SELECT product_id, epic_id, horizon FROM stories WHERE id='s'").fetchone(), ("p", "e", "now"))
            self.assertEqual(db.execute("SELECT sprint_id, story_id, removed_at_utc FROM sprint_stories").fetchall(), [("sp1", "s", None)])


if __name__ == "__main__":
    unittest.main()
