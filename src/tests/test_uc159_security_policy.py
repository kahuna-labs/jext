"""UC-159 reviewed policy changes through the registered API and SQLite."""
from __future__ import annotations

import json
import os
from pathlib import Path
import sqlite3
import tempfile
import unittest
from unittest.mock import patch
from uuid import uuid4

from fastapi.testclient import TestClient

from backend.app import create_app
from test_uc141_role_administration import ADMIN_CAPS, BASE, ORIGIN, PASSWORD, SCOPE, environment, seed

POLICY_CAPS = ADMIN_CAPS + ["security_policy_manage", "security_recovery", "project_read"]
PROJECT_SCOPE = {"kind": "project", "resourceId": "project"}


def policy_create(scope=SCOPE, settings=None):
    return {"kind": "policy", "operation": "create", "scope": scope,
            "settings": settings if settings is not None else {"deniedCapabilities": ["workspace_account_read"]}}


class SecurityPolicyTest(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(prefix="jext-uc159-")
        self.addCleanup(self.temp.cleanup)
        self.database = Path(self.temp.name) / "test.sqlite3"
        seed(self.database)
        with sqlite3.connect(self.database) as db:
            db.execute("UPDATE roles SET capability_ids=? WHERE id IN ('admin_role', 'project_role')", (json.dumps(POLICY_CAPS),))
            db.execute("UPDATE roles SET business_role='workspace_administrator', capability_ids=? WHERE id='other_role'", (json.dumps(POLICY_CAPS),))
        env = patch.dict(os.environ, environment(self.database))
        env.start()
        self.addCleanup(env.stop)
        self.app = create_app()
        self.client, self.csrf = self.login("admin")

    def login(self, actor):
        client = TestClient(self.app, base_url=ORIGIN, raise_server_exceptions=False)
        client.__enter__()
        self.addCleanup(client.__exit__, None, None, None)
        response = client.post("/api/session/sign-in", headers={"Origin": ORIGIN},
            json={"email": f"{actor}@example.test", "password": PASSWORD, "attemptId": str(uuid4())})
        self.assertEqual(response.status_code, 200, response.text)
        return client, response.headers["X-CSRF-Token"]

    def review(self, intent, client=None, csrf=None):
        response = (client or self.client).post(BASE + "/reviews", headers={"X-CSRF-Token": csrf or self.csrf}, json=intent)
        self.assertEqual(response.status_code, 200, response.text)
        result = response.json()
        self.assertEqual(result["intent"], intent)
        self.assertEqual(result["impact"]["change"], intent)
        return result

    def confirm(self, review, client=None, csrf=None, actor="admin", intent=None, revisions=None, operation_id=None):
        body = {"version": 1, "operationKind": "security.review.confirm",
                "scope": {"actorId": actor, "workspaceId": "w", "reviewId": review["reviewId"]},
                "intent": review["intent"] if intent is None else intent,
                "expectedRevisions": review["basisRevisions"] if revisions is None else revisions}
        return (client or self.client).post(BASE + "/reviews/" + review["reviewId"] + "/confirm",
            headers={"X-CSRF-Token": csrf or self.csrf, "Idempotency-Key": operation_id or str(uuid4())}, json=body)

    def test_policy_review_and_confirmation_use_authorized_content(self):
        controller = next(route.endpoint.__self__ for route in self.client.app.routes
                          if getattr(route, "path", "") == "/api/workspaces/{workspace_id}/security/reviews"
                          and "POST" in route.methods)
        content = controller._authorized_content
        with patch.object(content, "readSecurityReviewFactsInSession", wraps=content.readSecurityReviewFactsInSession) as facts, \
             patch.object(content, "readSecurityReviewInSession", wraps=content.readSecurityReviewInSession) as reviewed:
            review = self.review(policy_create())
            self.assertEqual(facts.call_args.args[1].account_id, "admin")
            self.assertEqual(facts.call_args.args[2].workspace_id, "w")
            response = self.confirm(review)
            self.assertEqual(response.status_code, 200, response.text)
            reviewed.assert_called_once()
            self.assertEqual(reviewed.call_args.kwargs["review_id"], review["reviewId"])
            self.assertGreaterEqual(facts.call_count, 2)

    def test_policy_lifecycle_changes_current_decisions_and_records_atomic_evidence(self):
        choices = self.client.get(BASE + "/choices")
        self.assertEqual(choices.status_code, 200, choices.text)
        self.assertGreater(len(choices.json()["principals"]), 0)
        review = self.review(policy_create())
        self.assertEqual(review["basisRevisions"], [])
        with sqlite3.connect(self.database) as db:
            self.assertEqual(db.execute("SELECT count(*) FROM security_policies").fetchone()[0], 0)
            self.assertEqual(db.execute("SELECT count(*) FROM security_audit_events").fetchone()[0], 0)
        operation_id = str(uuid4())
        response = self.confirm(review, operation_id=operation_id)
        self.assertEqual(response.status_code, 200, response.text)
        created = response.json()["change"]
        self.assertEqual((created["kind"], created["scope"], created["revision"]), ("policy", SCOPE, 0))
        replay = self.confirm(review, operation_id=operation_id)
        self.assertEqual(replay.status_code, 200, replay.text)
        self.assertEqual(replay.json(), response.json())
        choices = self.client.get(BASE + "/choices")
        self.assertEqual(choices.status_code, 200, choices.text)
        self.assertEqual(choices.json()["principals"], [])
        self.assertEqual(choices.json()["policies"][0]["settings"], policy_create()["settings"])
        policy_id = created["policyId"]
        settings = {"deniedFields": [{"action": "security_catalog_read", "field": "capabilities"}]}
        update = {"kind": "policy", "operation": "update", "scope": SCOPE,
                  "policyId": policy_id, "revision": 0, "settings": settings}
        review = self.review(update)
        self.assertEqual(review["basisRevisions"], [{"resourceType": "policy", "resourceId": policy_id, "revision": 0}])
        changed = self.confirm(review)
        self.assertEqual(changed.status_code, 200, changed.text)
        self.assertEqual(changed.json()["change"]["revision"], 1)
        choices = self.client.get(BASE + "/choices")
        self.assertEqual(choices.status_code, 200, choices.text)
        self.assertGreater(len(choices.json()["principals"]), 0)
        self.assertNotIn("capabilityChoices", choices.json())
        deletion = {"kind": "policy", "operation": "delete", "scope": SCOPE, "policyId": policy_id, "revision": 1}
        deleted = self.confirm(self.review(deletion))
        self.assertEqual(deleted.status_code, 200, deleted.text)
        self.assertEqual(deleted.json()["change"]["revision"], 1)
        self.assertIn("capabilityChoices", self.client.get(BASE + "/choices").json())
        with sqlite3.connect(self.database) as db:
            self.assertEqual(db.execute("SELECT count(*) FROM security_policies").fetchone()[0], 0)
            self.assertEqual(db.execute("SELECT action FROM security_audit_events ORDER BY recorded_at_utc").fetchall(),
                             [("security.policy.create",), ("security.policy.update",), ("security.policy.delete",)])
            self.assertEqual(db.execute("SELECT count(*) FROM workspace_invalidation_outbox").fetchone()[0], 6)
            self.assertEqual(db.execute("SELECT count(*) FROM operation_outcomes").fetchone()[0], 3)

    def test_scope_and_delegation_and_restrictions(self):
        project, csrf = self.login("project_admin")
        for scope in (SCOPE, {"kind": "project", "resourceId": "other_project"}):
            response = project.post(BASE + "/reviews", headers={"X-CSRF-Token": csrf}, json=policy_create(scope))
            self.assertEqual(response.status_code, 403, response.text)
        viewer, viewer_csrf = self.login("target")
        response = viewer.post(BASE + "/reviews", headers={"X-CSRF-Token": viewer_csrf}, json=policy_create())
        self.assertEqual(response.status_code, 403, response.text)
        response = self.client.post(BASE + "/reviews", json=policy_create())
        self.assertIn(response.status_code, (403, 422))
        settings = {"deniedFields": [{"action": "security_catalog_read", "field": "roles"}],
                    "deniedCapabilities": ["product_edit"]}
        review = self.review(policy_create(PROJECT_SCOPE, settings), project, csrf)
        response = self.confirm(review, project, csrf, "project_admin")
        self.assertEqual(response.status_code, 200, response.text)
        policy_id = response.json()["change"]["policyId"]
        choices = project.get(BASE + "/choices", params={"scopeKind": "project", "scopeId": "project"})
        self.assertEqual(choices.status_code, 200, choices.text)
        self.assertNotIn("roles", choices.json())
        self.assertIn("roles", self.client.get(BASE + "/choices").json())
        deletion = {"kind": "policy", "operation": "delete", "scope": PROJECT_SCOPE, "policyId": policy_id, "revision": 0}
        denied = project.post(BASE + "/reviews", headers={"X-CSRF-Token": csrf}, json=deletion)
        self.assertEqual(denied.status_code, 403, denied.text)  # Cannot release product_edit, which the actor does not hold.
        with sqlite3.connect(self.database) as db:
            self.assertEqual(db.execute("SELECT count(*) FROM security_policies").fetchone()[0], 1)
            self.assertEqual(db.execute("SELECT count(*) FROM security_audit_events").fetchone()[0], 1)

    def test_confirmation_revalidates_requester_intent_basis_expiry_and_authority(self):
        review = self.review(policy_create())
        other, other_csrf = self.login("other")
        self.assertEqual(self.confirm(review, other, other_csrf, "other").status_code, 404)
        modified = policy_create(settings={"deniedCapabilities": ["security_catalog_read"]})
        self.assertEqual(self.confirm(review, intent=modified).status_code, 409)
        self.assertEqual(self.confirm(review, revisions=[{"resourceType": "policy", "resourceId": "x", "revision": 0}]).status_code, 409)
        with sqlite3.connect(self.database) as db:
            db.execute("UPDATE roles SET revision=revision+1 WHERE id='other_role'")
        self.assertEqual(self.confirm(review).status_code, 409)
        expired = self.review(policy_create())
        with sqlite3.connect(self.database) as db:
            db.execute("UPDATE security_impact_reviews SET valid_until_utc='2000-01-01T00:00:00+00:00' WHERE id=?", (expired["reviewId"],))
        self.assertEqual(self.confirm(expired).status_code, 409)
        authority = self.review(policy_create())
        with sqlite3.connect(self.database) as db:
            db.execute("UPDATE roles SET capability_ids=? WHERE id='admin_role'", (json.dumps([c for c in POLICY_CAPS if c != "security_policy_manage"]),))
        self.assertEqual(self.confirm(authority).status_code, 403)
        with sqlite3.connect(self.database) as db:
            self.assertEqual(db.execute("SELECT count(*) FROM security_policies").fetchone()[0], 0)
            self.assertEqual(db.execute("SELECT count(*) FROM security_audit_events").fetchone()[0], 0)
            self.assertEqual(db.execute("SELECT count(*) FROM operation_outcomes").fetchone()[0], 0)
            self.assertEqual(db.execute("SELECT count(*) FROM workspace_invalidation_outbox").fetchone()[0], 0)

    def test_confirmation_rechecks_delegation_before_releasing_restrictions(self):
        project, csrf = self.login("project_admin")
        created = self.confirm(self.review(policy_create(PROJECT_SCOPE), project, csrf), project, csrf, "project_admin")
        self.assertEqual(created.status_code, 200, created.text)
        policy_id = created.json()["change"]["policyId"]
        deletion = {"kind": "policy", "operation": "delete", "scope": PROJECT_SCOPE,
                    "policyId": policy_id, "revision": 0}
        review = self.review(deletion, project, csrf)
        with sqlite3.connect(self.database) as db:
            db.execute("UPDATE roles SET capability_ids=?, revision=revision+1 WHERE id='project_role'",
                       (json.dumps([c for c in POLICY_CAPS if c != "workspace_account_read"]),))
        response = self.confirm(review, project, csrf, "project_admin")
        self.assertEqual(response.status_code, 403, response.text)
        with sqlite3.connect(self.database) as db:
            self.assertEqual(db.execute("SELECT count(*) FROM security_policies WHERE id=?", (policy_id,)).fetchone()[0], 1)
            self.assertEqual(db.execute("SELECT count(*) FROM security_audit_events").fetchone()[0], 1)

    def test_required_audit_failure_rolls_back_policy(self):
        review = self.review(policy_create())
        with sqlite3.connect(self.database) as db:
            db.execute("CREATE TRIGGER fail_policy_audit BEFORE INSERT ON security_audit_events BEGIN SELECT RAISE(ABORT, 'audit failed'); END")
        response = self.confirm(review)
        self.assertNotEqual(response.status_code, 200, response.text)
        with sqlite3.connect(self.database) as db:
            self.assertEqual(db.execute("SELECT count(*) FROM security_policies").fetchone()[0], 0)
            self.assertEqual(db.execute("SELECT count(*) FROM security_audit_events").fetchone()[0], 0)
            self.assertEqual(db.execute("SELECT count(*) FROM operation_outcomes").fetchone()[0], 0)
            self.assertEqual(db.execute("SELECT count(*) FROM workspace_invalidation_outbox").fetchone()[0], 0)


if __name__ == "__main__":
    unittest.main()
