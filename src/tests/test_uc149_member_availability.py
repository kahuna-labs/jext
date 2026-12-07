"""UC-149: member availability through the real protected API and SQLite."""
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
import warnings

warnings.filterwarnings("ignore", message="Items .* are using the `ReadOnly` qualifier")
from fastapi.testclient import TestClient
from backend.api.capacity_administration_controller import CapacityAdministrationController
from backend.app import create_app
from backend.config.backend_runtime_config import derive_session_csrf_evidence
from backend.config.runtime_contracts import SQLITE_MIGRATION_CHECKSUMS
from backend.domain.security import AUTHORIZATION_ACTION_RULES

ROOT = Path(__file__).resolve().parents[1]
SECRET = b"uc149-member-availability-test-secret!"
PATH = "/api/workspaces/ws/accounts/member/availability-periods"


def seed_database(path: Path) -> None:
    with sqlite3.connect(path) as db:
        db.executescript((ROOT / "backend/persistence/sqlite_schema.sql").read_text())
        db.executescript((ROOT / "backend/persistence/sqlite_project_workflow_rules_schema.sql").read_text())
        db.executemany("INSERT INTO schema_migrations VALUES (?, ?)", SQLITE_MIGRATION_CHECKSUMS.items())
        db.execute("INSERT INTO workspaces VALUES ('ws', 'Workspace', 40, 0)")
        for actor, role in (("admin", "workspace_administrator"), ("member", "contributor"), ("other", "contributor")):
            db.execute("INSERT INTO accounts VALUES (?, ?, ?, 'unused', 1, 0)", (actor, actor, f"{actor}@example.test"))
            db.execute("INSERT INTO workspace_memberships VALUES ('ws', ?, 1, 40)", (actor,))
            db.execute("INSERT INTO account_sessions VALUES (?, ?, 'attempt', ?, '2099-01-01T00:00:00+00:00', 0)",
                       (f"session-{actor}", actor, hashlib.sha256(f"token-{actor}".encode()).hexdigest()))
            db.execute("INSERT INTO roles VALUES (?, 'ws', ?, ?, 'workspace', 'ws', ?, 0)",
                       (f"role-{actor}", actor, role, json.dumps(list(AUTHORIZATION_ACTION_RULES))))
            db.execute("INSERT INTO role_bindings VALUES ('ws', ?, 'account', ?, 'workspace', 'ws')", (f"role-{actor}", actor))
        db.execute("INSERT INTO products VALUES ('product', 'ws', 'Product', '', '', 0, 0)")
        db.execute("INSERT INTO teams VALUES ('team', 'ws', 'Team', 0)")
        db.executemany("INSERT INTO team_memberships VALUES ('ws', 'team', ?)", [("member",), ("admin",)])
        db.execute("INSERT INTO projects VALUES ('project', 'ws', 'product', 'P', 'Project', 0)")
        db.execute("INSERT INTO project_team_associations VALUES ('project', 'ws', 'team')")
        db.execute("INSERT INTO sprints VALUES ('sprint', 'ws', 'project', 'Sprint', '', '2026-11-02', '2026-11-15', 30, 'draft', 0)")
        db.execute("INSERT INTO sprint_teams VALUES ('sprint', 'team')")
        db.execute("INSERT INTO team_project_allocation_defaults VALUES ('team', 'project', 100, '2026-01-01', NULL, 0)")
        db.execute("INSERT INTO initiatives VALUES ('initiative', 'product', 'Initiative', '', '', NULL, 0)")
        db.execute("INSERT INTO epics VALUES ('epic', 'product', 'initiative', 'project', 'E-1', 'Epic', '', '', 'now', NULL, 0)")
        db.execute("INSERT INTO stories VALUES ('story', 'product', 'epic', 'project', NULL, 'S-1', 'Story', '', '', '', 'now', NULL, 0, 5, 0)")
        db.execute("INSERT INTO tasks VALUES ('task', 'story', 'T-1', 'Task', '', '', 3, 'backlog', 0, 0, 'member', 0, 0, NULL, 0)")


def environment(path: Path, origin: str = "https://testserver") -> dict[str, str]:
    return {"JEXT_DATABASE_PATH": str(path), "JEXT_TRUSTED_ORIGINS": origin,
            "JEXT_SESSION_COOKIE_NAME": "jext_session",
            "JEXT_SESSION_CSRF_SECRET": base64.urlsafe_b64encode(SECRET).rstrip(b"=").decode(),
            "JEXT_SESSION_LIFETIME_SECONDS": "3600", "JEXT_RECOVERY_LIFETIME_SECONDS": "3600",
            "JEXT_ALLOCATION_CHOICES_PATH": "/api/workspaces/{workspace_id}/allocation-choices"}


class MemberAvailabilityTest(unittest.TestCase):
    def setUp(self) -> None:
        self.temp = tempfile.TemporaryDirectory(prefix="jext-uc149-")
        self.addCleanup(self.temp.cleanup)
        self.database = Path(self.temp.name) / "workspace.sqlite"
        seed_database(self.database)
        config = environment(self.database)
        old = {key: os.environ.get(key) for key in config}
        os.environ.update(config)
        def restore():
            for key, value in old.items():
                if value is None: os.environ.pop(key, None)
                else: os.environ[key] = value
        self.addCleanup(restore)
        self.client = TestClient(create_app(), base_url="https://testserver", raise_server_exceptions=False)
        self.client.__enter__()
        self.addCleanup(self.client.__exit__, None, None, None)
        self.actor("admin")

    def actor(self, actor: str) -> None:
        self.client.cookies.set("jext_session", f"token-{actor}")
        self.client.headers["X-CSRF-Token"] = derive_session_csrf_evidence(SECRET, f"session-{actor}")

    def records(self):
        with sqlite3.connect(self.database) as db:
            return {table: db.execute(f"SELECT * FROM {table} ORDER BY 1").fetchall() for table in
                    ("member_availability_periods", "security_audit_events", "workspace_invalidation_outbox",
                     "team_project_allocation_defaults", "work_allocations", "tasks", "workspace_memberships")}

    def test_availability_read_flows_through_capacity_controller_and_content(self):
        route = next(route for route in self.client.app.routes
                     if getattr(route, "path", "") == "/api/workspaces/{workspace_id}/accounts/{account_id}/availability-periods"
                     and "GET" in route.methods)
        controller = next(cell.cell_contents for cell in route.endpoint.__closure__
                          if isinstance(cell.cell_contents, CapacityAdministrationController))
        content = controller._authorized_content
        with patch.object(controller, "readAvailabilityPeriods", wraps=controller.readAvailabilityPeriods) as operation, \
             patch.object(content, "readAvailabilityPeriods", wraps=content.readAvailabilityPeriods) as read:
            response = self.client.get(PATH)
            self.assertEqual(response.status_code, 200, response.text)
            operation.assert_awaited_once()
            read.assert_awaited_once()
            self.assertEqual(read.await_args.args[:2], ("ws", "member"))

    def test_authorized_crud_validation_and_capacity_effects(self):
        self.client.cookies.clear()
        self.assertEqual(self.client.get(PATH).status_code, 401)
        self.actor("admin")
        read = self.client.get(PATH)
        self.assertEqual(read.status_code, 200, read.text)
        self.assertEqual(read.json()["periods"], [])
        self.assertTrue(read.json()["complete"])
        self.assertEqual({(c["field"], c["decision"], c["resourceRevision"]) for c in read.json()["controls"]},
                         {(None, "allowed", 0), ("startDate", "allowed", 0), ("endDate", "allowed", 0), ("availabilityPercentage", "allowed", 0)})
        before = self.records()
        valid = {"startDate": "2026-11-02", "endDate": "2026-11-08", "availabilityPercentage": 50}
        for body in ({**valid, "startDate": "2026-11-09"}, {**valid, "availabilityPercentage": 101},
                     {**valid, "availabilityPercentage": True}, {**valid, "startDate": "2026-02-30"}):
            result = self.client.post(PATH, json=body)
            self.assertEqual(result.status_code, 422, result.text)
        csrf = self.client.headers.pop("X-CSRF-Token")
        self.assertEqual(self.client.post(PATH, json=valid).status_code, 403)
        self.client.headers["X-CSRF-Token"] = csrf
        self.actor("member")
        readable = self.client.get(PATH)
        self.assertEqual(readable.status_code, 200, readable.text)
        self.assertTrue(all(c["decision"] == "denied" for c in readable.json()["controls"]))
        self.assertEqual(self.client.post(PATH, json=valid).status_code, 403)
        self.actor("admin")
        self.assertEqual(self.records(), before)
        saved = self.client.post(PATH, json=valid)
        self.assertEqual(saved.status_code, 200, saved.text)
        receipt = saved.json()
        period_id = receipt["periodId"]
        self.assertEqual(receipt["period"], {**valid, "revision": 0})
        self.assertEqual(receipt["affected"]["teamIntervals"], [{"teamId": "team", "startDate": "2026-11-02", "endDate": "2026-11-08"}])
        self.assertEqual(receipt["affected"]["sprintHours"], [{"projectId": "project", "sprintId": "sprint"}])
        current = self.client.get(PATH).json()
        self.assertEqual(current["periods"], [{"id": period_id, "accountId": "member", **valid, "revision": 0}])
        after = self.records()
        self.assertEqual(len(after["security_audit_events"]), 1)
        cues = [(row[3], json.loads(row[2])) for row in after["workspace_invalidation_outbox"]]
        self.assertIn(("capacity.availability.changed", {"accountId": "member", "startDate": "2026-11-02", "endDate": "2026-11-08"}), cues)
        for table in ("team_project_allocation_defaults", "work_allocations", "tasks", "workspace_memberships"):
            self.assertEqual(after[table], before[table])
        # Inclusive endpoints overlap; adjoining dates do not.
        overlap = self.client.post(PATH, json={**valid, "startDate": "2026-11-08", "endDate": "2026-11-10"})
        self.assertEqual(overlap.status_code, 409, overlap.text)
        self.assertEqual(self.client.patch(f"{PATH}/{period_id}", json={**valid, "revision": 1}).status_code, 409)
        self.assertEqual(self.client.request("DELETE", f"{PATH}/{period_id}", json={"revision": 1}).status_code, 409)
        self.assertEqual(self.records(), after)
        second = self.client.post(PATH, json={**valid, "startDate": "2026-11-09", "endDate": "2026-11-10"})
        self.assertEqual(second.status_code, 200, second.text)
        conflict = self.client.patch(f"{PATH}/{period_id}", json={**valid, "endDate": "2026-11-09", "revision": 0})
        self.assertEqual(conflict.status_code, 409, conflict.text)
        edited = self.client.patch(f"{PATH}/{period_id}", json={**valid, "startDate": "2026-11-03", "availabilityPercentage": 75, "revision": 0})
        self.assertEqual(edited.status_code, 200, edited.text)
        self.assertEqual(edited.json()["period"]["revision"], 1)
        self.assertEqual(edited.json()["affectedIntervals"], [{"startDate": "2026-11-02", "endDate": "2026-11-08"}, {"startDate": "2026-11-03", "endDate": "2026-11-08"}])
        wrong_member = self.client.request("DELETE", f"/api/workspaces/ws/accounts/other/availability-periods/{period_id}", json={"revision": 1})
        self.assertEqual(wrong_member.status_code, 409, wrong_member.text)
        removed = self.client.request("DELETE", f"{PATH}/{period_id}", json={"revision": 1})
        self.assertEqual(removed.status_code, 200, removed.text)
        self.assertIsNone(removed.json()["period"])
        self.assertEqual(removed.json()["periodId"], period_id)
        self.assertEqual([p["id"] for p in self.client.get(PATH).json()["periods"]], [second.json()["periodId"]])
        for table in ("team_project_allocation_defaults", "work_allocations", "tasks", "workspace_memberships"):
            self.assertEqual(self.records()[table], before[table])

    def test_audit_and_cues_are_atomic_and_authority_is_rechecked(self):
        valid = {"startDate": "2026-11-02", "endDate": "2026-11-08", "availabilityPercentage": 0}
        before = self.records()
        with sqlite3.connect(self.database) as db:
            db.execute("CREATE TRIGGER fail_uc149_cue BEFORE INSERT ON workspace_invalidation_outbox WHEN NEW.kind='capacity.availability.changed' BEGIN SELECT RAISE(ABORT, 'cue failure'); END")
        self.assertEqual(self.client.post(PATH, json=valid).status_code, 500)
        self.assertEqual(self.records(), before)
        with sqlite3.connect(self.database) as db:
            db.execute("DROP TRIGGER fail_uc149_cue")
            capabilities = [item for item in AUTHORIZATION_ACTION_RULES if item != "capacity_availability_create"]
            db.execute("UPDATE roles SET capability_ids=? WHERE id='role-admin'", (json.dumps(capabilities),))
        read = self.client.get(PATH)
        self.assertEqual(read.status_code, 200, read.text)
        self.assertTrue(all(c["decision"] == "denied" for c in read.json()["controls"]))
        self.assertEqual(self.client.post(PATH, json=valid).status_code, 403)
        self.assertEqual(self.records(), before)


if __name__ == "__main__":
    unittest.main()
