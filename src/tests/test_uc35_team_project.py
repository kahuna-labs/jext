"""UC-35: protected Team/Project share administration against the real app.

Actor/start: a WorkspaceAdministrator and a Team associated with two Projects.
1-2. The browser submits a dated share set and captures scope, values, session
     and CSRF; totals other than 100% cannot be submitted.
3. Scoped reads and policy checks verify eligible Projects and action decisions.
4. The server checks current authority, associations, revisions and intervals;
   database, audit and cue assertions cover commitment and rollback.
The user confirmed that effective shares must total exactly 100%.
"""
from __future__ import annotations

import base64
import hashlib
import json
import os
import sqlite3
import tempfile
import unittest
import warnings
from pathlib import Path
from unittest.mock import patch

warnings.filterwarnings("ignore", message="Items .* are using the `ReadOnly` qualifier")

from fastapi.testclient import TestClient

from backend.app import create_app
from backend.config.backend_runtime_config import derive_session_csrf_evidence
from backend.config.runtime_contracts import SQLITE_MIGRATION_CHECKSUMS
from backend.domain.security import AUTHORIZATION_ACTION_RULES

ROOT = Path(__file__).resolve().parents[1]
SECRET = b"uc35-test-secret-32-bytes-long!!!"
PATH = "/api/workspaces/ws/teams/team/project-shares"


def seed_database(path: Path) -> None:
    with sqlite3.connect(path) as db:
        db.executescript((ROOT / "backend/persistence/sqlite_schema.sql").read_text())
        db.executescript((ROOT / "backend/persistence/sqlite_project_workflow_rules_schema.sql").read_text())
        db.executemany("INSERT INTO schema_migrations VALUES (?, ?)", SQLITE_MIGRATION_CHECKSUMS.items())
        db.execute("INSERT INTO workspaces VALUES ('ws', 'Workspace', 40, 0)")
        for actor in ("admin", "member"):
            db.execute("INSERT INTO accounts VALUES (?, ?, ?, 'unused', 1, 0)", (actor, actor, f"{actor}@example.test"))
            db.execute("INSERT INTO workspace_memberships VALUES ('ws', ?, 1, 40)", (actor,))
            db.execute("INSERT INTO account_sessions VALUES (?, ?, 'attempt', ?, '2099-01-01T00:00:00+00:00', 0)",
                       (f"session-{actor}", actor, hashlib.sha256(f"token-{actor}".encode()).hexdigest()))
            db.execute("INSERT INTO roles VALUES (?, 'ws', ?, ?, 'workspace', 'ws', ?, 0)",
                       (f"role-{actor}", actor, "workspace_administrator" if actor == "admin" else "contributor",
                        json.dumps(list(AUTHORIZATION_ACTION_RULES))))
            db.execute("INSERT INTO role_bindings VALUES ('ws', ?, 'account', ?, 'workspace', 'ws')", (f"role-{actor}", actor))
        db.execute("INSERT INTO products VALUES ('product', 'ws', 'Product', '', '', 0, 0)")
        db.execute("INSERT INTO teams VALUES ('team', 'ws', 'Team', 0)")
        db.execute("INSERT INTO teams VALUES ('other-team', 'ws', 'Other Team', 0)")
        db.execute("INSERT INTO team_memberships VALUES ('ws', 'team', 'member')")
        for project, team in (("one", "team"), ("two", "team"), ("other", "other-team")):
            db.execute("INSERT INTO projects VALUES (?, 'ws', 'product', ?, ?, 0)", (project, project, project.title()))
            db.execute("INSERT INTO project_team_associations VALUES (?, 'ws', ?)", (project, team))


class TeamProjectSharesTest(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory(prefix="jext-uc35-")
        self.addCleanup(self.tmp.cleanup)
        self.database = Path(self.tmp.name) / "workspace.sqlite"
        seed_database(self.database)
        config = {
            "JEXT_DATABASE_PATH": str(self.database),
            "JEXT_TRUSTED_ORIGINS": "https://testserver",
            "JEXT_SESSION_COOKIE_NAME": "jext_session",
            "JEXT_SESSION_CSRF_SECRET": base64.urlsafe_b64encode(SECRET).rstrip(b"=").decode(),
            "JEXT_SESSION_LIFETIME_SECONDS": "3600",
            "JEXT_RECOVERY_LIFETIME_SECONDS": "3600",
            "JEXT_ALLOCATION_CHOICES_PATH": "/api/workspaces/{workspace_id}/allocation-choices",
        }
        self.old_env = {key: os.environ.get(key) for key in config}
        os.environ.update(config)
        self.addCleanup(self.restore_env)
        self.client = TestClient(create_app(), base_url="https://testserver", raise_server_exceptions=False)
        self.client.__enter__()
        self.addCleanup(self.client.__exit__, None, None, None)
        self.actor("admin")

    def restore_env(self) -> None:
        for key, value in self.old_env.items():
            if value is None:
                os.environ.pop(key, None)
            else:
                os.environ[key] = value

    def actor(self, name: str) -> None:
        self.client.cookies.set("jext_session", f"token-{name}")
        self.client.headers["X-CSRF-Token"] = derive_session_csrf_evidence(SECRET, f"session-{name}")

    def read(self, start="2026-01-01", end=None):
        params = {"projectId": "one", "startDate": start}
        if end:
            params["endDate"] = end
        return self.client.get(PATH, params=params)

    @staticmethod
    def command(a=60, b=40, expected=(), start="2026-01-01", end=None):
        return {"validFrom": start, "validTo": end,
                "shares": [{"projectId": "one", "percentage": a}, {"projectId": "two", "percentage": b}],
                "expectedRevisions": list(expected)}

    def records(self):
        with sqlite3.connect(self.database) as db:
            shares = db.execute("SELECT project_id, percentage, valid_from, valid_to, revision FROM team_project_allocation_defaults ORDER BY project_id, valid_from").fetchall()
            audit = db.execute("SELECT id, action FROM security_audit_events ORDER BY id").fetchall()
            cues = db.execute("SELECT kind, scope FROM workspace_invalidation_outbox ORDER BY sequence").fetchall()
            return shares, audit, cues

    def test_share_lifecycle_authority_revision_and_intervals(self):
        choices = self.client.get("/api/workspaces/ws/administration/choices")
        self.assertEqual(choices.status_code, 200, choices.text)
        data = choices.json()
        self.assertEqual({p["id"] for p in data["projects"] if p["teamId"] == "team"}, {"one", "two"})
        initial = self.read()
        self.assertEqual(initial.status_code, 200, initial.text)
        initial_data = initial.json()
        self.assertEqual(initial_data["shares"], [])
        self.assertFalse(initial_data["complete"])
        self.assertTrue(initial_data["snapshotComplete"])
        self.assertEqual({p["projectId"] for p in initial_data["associations"]}, {"one", "two"})
        self.assertTrue(all(c["decision"] == "allowed" for c in initial_data["controls"]))
        # The confirmed rule rejects both under-allocation and over-allocation.
        self.assertEqual(self.client.put(PATH, json=self.command(60, 30)).status_code, 422)
        self.assertEqual(self.client.put(PATH, json=self.command(60, 50)).status_code, 422)
        self.assertEqual(self.client.put(PATH, json=self.command(start="2026-02-02", end="2026-02-01")).status_code, 422)
        incomplete = self.command()
        incomplete["shares"] = [{"projectId": "one", "percentage": 100}]
        self.assertEqual(self.client.put(PATH, json=incomplete).status_code, 422)
        self.assertEqual(self.records(), ([], [], []))
        bad = self.command()
        bad["shares"][1]["projectId"] = "other"
        self.assertEqual(self.client.put(PATH, json=bad).status_code, 422)
        self.actor("member")
        self.assertEqual(self.client.put(PATH, json=self.command()).status_code, 403)
        self.actor("admin")
        csrf = self.client.headers.pop("X-CSRF-Token")
        self.assertEqual(self.client.put(PATH, json=self.command()).status_code, 403)
        self.client.headers["X-CSRF-Token"] = csrf
        controller = next(route.endpoint.__self__ for route in self.client.app.routes
                          if getattr(route, "path", "").endswith("/teams/{team_id}/project-shares")
                          and "PUT" in route.methods)
        with patch.object(controller._authorization, "evaluate", wraps=controller._authorization.evaluate) as authorize:
            saved = self.client.put(PATH, json=self.command())
        self.assertTrue(any(call.args[1] == "capacity_share_update" and call.kwargs["principal_id"] == "admin"
                            and call.kwargs["resource_id"] == "team" for call in authorize.call_args_list))
        self.assertEqual(saved.status_code, 200, saved.text)
        receipt = saved.json()
        self.assertEqual({(p["projectId"], p["percentage"]) for p in receipt["shares"]}, {("one", 60), ("two", 40)})
        shares, audit, cues = self.records()
        self.assertEqual(len(shares), 2)
        self.assertEqual(audit, [(receipt["auditEventId"], "capacity_share_update")])
        self.assertEqual(len(cues), 2)
        self.assertEqual({(kind, json.loads(scope)["teamId"], json.loads(scope)["projectId"],
                           json.loads(scope)["startDate"], json.loads(scope)["endDate"]) for kind, scope in cues},
                         {("capacity.share.changed", "team", "one", "2026-01-01", None),
                          ("capacity.share.changed", "team", "two", "2026-01-01", None)})
        current = self.read().json()
        self.assertTrue(current["complete"])
        expected = [{"projectId": row["projectId"], "validFrom": row["validFrom"], "revision": row["revision"]} for row in current["shares"]]
        update = self.command(25, 75, expected, start="2026-02-01", end="2026-02-28")
        updated = self.client.put(PATH, json=update)
        self.assertEqual(updated.status_code, 200, updated.text)
        after = self.records()
        self.assertEqual(self.client.put(PATH, json=update).status_code, 409)
        self.assertEqual(after, self.records())
        for date, expected_shares in (("2026-01-31", {("one", 60), ("two", 40)}),
                                      ("2026-02-15", {("one", 25), ("two", 75)}),
                                      ("2026-03-01", {("one", 60), ("two", 40)})):
            response = self.read(date, date)
            self.assertEqual(response.status_code, 200, response.text)
            self.assertTrue(response.json()["complete"])
            self.assertEqual({(s["projectId"], s["percentage"]) for s in response.json()["shares"]}, expected_shares)

    def test_share_audit_and_cue_rollback_are_atomic(self):
        with sqlite3.connect(self.database) as db:
            db.execute("CREATE TRIGGER fail_uc35_cue BEFORE INSERT ON workspace_invalidation_outbox BEGIN SELECT RAISE(ABORT, 'cue failure'); END")
        result = self.client.put(PATH, json=self.command())
        self.assertEqual(result.status_code, 500, result.text)
        self.assertEqual(self.records(), ([], [], []))

    def test_project_disclosure_and_authority_are_rechecked(self):
        saved = self.client.put(PATH, json=self.command())
        self.assertEqual(saved.status_code, 200, saved.text)
        snapshot = self.read().json()
        expected = [{"projectId": row["projectId"], "validFrom": row["validFrom"], "revision": row["revision"]}
                    for row in snapshot["shares"]]
        with sqlite3.connect(self.database) as db:
            db.execute("INSERT INTO security_policies VALUES ('policy', 'ws', 'project', 'two', ?, 0)",
                       (json.dumps({"deniedCapabilities": ["project_read", "administration_project_read"]}),))
        limited = self.read()
        self.assertEqual(limited.status_code, 200, limited.text)
        self.assertEqual([item["projectId"] for item in limited.json()["associations"]], ["one"])
        self.assertEqual([item["projectId"] for item in limited.json()["shares"]], ["one"])
        self.assertFalse(limited.json()["snapshotComplete"])
        self.assertFalse(limited.json()["complete"])
        self.assertEqual(self.client.get(PATH, params={"projectId": "two", "startDate": "2026-01-01"}).status_code, 403)
        before = self.records()
        self.assertEqual(self.client.put(PATH, json=self.command(40, 60, expected)).status_code, 403)
        self.assertEqual(self.records(), before)


if __name__ == "__main__":
    unittest.main()
