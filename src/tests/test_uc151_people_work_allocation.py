"""UC-151: allocation management against the protected API and SQLite."""
from __future__ import annotations

import base64
import hashlib
import json
import os
import sqlite3
import tempfile
import unittest
from unittest.mock import patch
import warnings
from pathlib import Path

warnings.filterwarnings("ignore", message="Items .* are using the `ReadOnly` qualifier")
from fastapi.testclient import TestClient
from backend.api.capacity_administration_controller import CapacityAdministrationController
from backend.app import create_app
from backend.config.backend_runtime_config import derive_session_csrf_evidence
from backend.config.runtime_contracts import SQLITE_MIGRATION_CHECKSUMS
from backend.domain.security import AUTHORIZATION_ACTION_RULES

ROOT = Path(__file__).resolve().parents[1]
SECRET = b"uc151-allocation-test-secret-32-bytes"
BASE = "/api/workspaces/ws/teams/team"
INTERVAL = "startDate=2026-11-02&endDate=2026-11-15"


def seed_database(path: Path) -> None:
    with sqlite3.connect(path) as db:
        db.executescript((ROOT / "backend/persistence/sqlite_schema.sql").read_text())
        db.executescript((ROOT / "backend/persistence/sqlite_project_workflow_rules_schema.sql").read_text())
        db.executemany("INSERT INTO schema_migrations VALUES (?, ?)", SQLITE_MIGRATION_CHECKSUMS.items())
        db.execute("INSERT INTO workspaces VALUES ('ws', 'Workspace', 40, 0)")
        for actor, role in (("admin", "workspace_administrator"), ("member", "contributor")):
            db.execute("INSERT INTO accounts VALUES (?, ?, ?, 'unused', 1, 0)", (actor, actor, f"{actor}@example.test"))
            db.execute("INSERT INTO workspace_memberships VALUES ('ws', ?, 1, 40)", (actor,))
            db.execute("INSERT INTO account_sessions VALUES (?, ?, 'attempt', ?, '2099-01-01T00:00:00+00:00', 0)",
                       (f"session-{actor}", actor, hashlib.sha256(f"token-{actor}".encode()).hexdigest()))
            db.execute("INSERT INTO roles VALUES (?, 'ws', ?, ?, 'workspace', 'ws', ?, 0)",
                       (f"role-{actor}", actor, role, json.dumps(list(AUTHORIZATION_ACTION_RULES))))
            db.execute("INSERT INTO role_bindings VALUES ('ws', ?, 'account', ?, 'workspace', 'ws')", (f"role-{actor}", actor))
        db.execute("INSERT INTO accounts VALUES ('inactive', 'inactive', 'inactive@example.test', 'unused', 0, 0)")
        db.execute("INSERT INTO workspace_memberships VALUES ('ws', 'inactive', 1, 40)")
        db.execute("INSERT INTO accounts VALUES ('outsider', 'outsider', 'outsider@example.test', 'unused', 1, 0)")
        db.execute("INSERT INTO workspace_memberships VALUES ('ws', 'outsider', 1, 40)")
        db.execute("INSERT INTO products VALUES ('product', 'ws', 'Product', '', '', 0, 0)")
        db.execute("INSERT INTO products VALUES ('other-product', 'ws', 'Other Product', '', '', 0, 0)")
        db.execute("INSERT INTO teams VALUES ('team', 'ws', 'Team', 0)")
        db.execute("INSERT INTO teams VALUES ('other-team', 'ws', 'Other Team', 0)")
        db.executemany("INSERT INTO team_memberships VALUES ('ws', 'team', ?)", (("admin",), ("member",), ("inactive",)))
        db.execute("INSERT INTO projects VALUES ('project', 'ws', 'product', 'P', 'Project', 0)")
        db.execute("INSERT INTO projects VALUES ('other-project', 'ws', 'other-product', 'O', 'Other Project', 0)")
        db.execute("INSERT INTO project_team_associations VALUES ('project', 'ws', 'team')")
        db.execute("INSERT INTO project_team_associations VALUES ('other-project', 'ws', 'other-team')")
        db.execute("INSERT INTO sprints VALUES ('sprint', 'ws', 'project', 'Sprint', '', '2026-11-02', '2026-11-15', 30, 'draft', 0)")
        db.execute("INSERT INTO sprint_teams VALUES ('sprint', 'team')")
        db.execute("INSERT INTO initiatives VALUES ('initiative', 'product', 'Initiative', '', '', NULL, 0)")
        db.execute("INSERT INTO epics VALUES ('epic', 'product', 'initiative', 'project', 'E', 'Epic', '', '', 'now', NULL, 0)")
        db.execute("INSERT INTO stories VALUES ('story', 'product', 'epic', 'project', NULL, 'S', 'Story', '', '', '', 'now', NULL, 0, NULL, 0)")
        db.execute("INSERT INTO sprint_stories VALUES ('sprint', 'story', '2026-11-01T00:00:00+00:00', NULL, 0)")
        db.execute("INSERT INTO initiatives VALUES ('other-initiative', 'other-product', 'Other Initiative', '', '', NULL, 0)")
        db.execute("INSERT INTO epics VALUES ('other-epic', 'other-product', 'other-initiative', 'other-project', 'OE', 'Other Epic', '', '', 'now', NULL, 0)")
        db.execute("INSERT INTO team_project_allocation_defaults VALUES ('team', 'project', 100, '2026-01-01', NULL, 0)")


def environment(path: Path, origin: str) -> dict[str, str]:
    return {"JEXT_DATABASE_PATH": str(path), "JEXT_TRUSTED_ORIGINS": origin,
            "JEXT_SESSION_COOKIE_NAME": "jext_session",
            "JEXT_SESSION_CSRF_SECRET": base64.urlsafe_b64encode(SECRET).rstrip(b"=").decode(),
            "JEXT_SESSION_LIFETIME_SECONDS": "3600", "JEXT_RECOVERY_LIFETIME_SECONDS": "3600",
            "JEXT_ALLOCATION_CHOICES_PATH": "/api/workspaces/{workspace_id}/allocation-choices"}


def allocation(**overrides):
    return {"accountId": "member", "projectId": "project", "startDate": "2026-11-02", "endDate": "2026-11-15",
            "weeklyRateUnit": "hours_per_week", "weeklyRateValue": 12, "workType": None, "workId": None, **overrides}


class AllocationApiTest(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory(prefix="jext-uc151-")
        self.addCleanup(temp.cleanup)
        self.database = Path(temp.name) / "workspace.sqlite"
        seed_database(self.database)
        settings = environment(self.database, "https://testserver")
        old = {key: os.environ.get(key) for key in settings}
        os.environ.update(settings)
        def restore():
            for key, value in old.items():
                if value is None:
                    os.environ.pop(key, None)
                else:
                    os.environ[key] = value
        self.addCleanup(restore)
        self.client = TestClient(create_app(), base_url="https://testserver", raise_server_exceptions=False)
        self.client.__enter__()
        self.addCleanup(self.client.__exit__, None, None, None)
        self.actor("admin")

    def actor(self, actor):
        self.client.cookies.set("jext_session", f"token-{actor}")
        self.client.headers["X-CSRF-Token"] = derive_session_csrf_evidence(SECRET, f"session-{actor}")

    def records(self):
        with sqlite3.connect(self.database) as db:
            return (db.execute("SELECT id, account_id, project_id, start_date, end_date, weekly_rate_unit, weekly_rate_value, revision FROM work_allocations ORDER BY id").fetchall(),
                    db.execute("SELECT action FROM security_audit_events ORDER BY rowid").fetchall(),
                    db.execute("SELECT kind FROM workspace_invalidation_outbox ORDER BY sequence").fetchall(),
                    db.execute("SELECT team_id, project_id, percentage, revision FROM team_project_allocation_defaults").fetchall())

    def test_allocation_choices_flow_through_capacity_controller_and_content(self):
        route = next(route for route in self.client.app.routes
                     if getattr(route, "path", "") == "/api/workspaces/{workspace_id}/teams/{team_id}/allocation-choices")
        controller = route.endpoint.__self__
        self.assertIsInstance(controller, CapacityAdministrationController)
        with patch.object(controller._authorized_content, "readAllocationChoices", wraps=controller._authorized_content.readAllocationChoices) as read:
            response = self.client.get(f"{BASE}/allocation-choices?{INTERVAL}")
            self.assertEqual(response.status_code, 200, response.text)
            read.assert_awaited_once()

    def test_create_edit_delete_and_authoritative_validation(self):
        choices = self.client.get(f"{BASE}/allocation-choices?{INTERVAL}")
        self.assertEqual(choices.status_code, 200, choices.text)
        self.assertEqual({m["accountId"] for m in choices.json()["members"]}, {"admin", "member"})
        self.assertEqual([p["projectId"] for p in choices.json()["projects"]], ["project"])
        self.assertEqual(choices.json()["work"], [{"type": "story", "id": "story", "label": "Story", "projectIds": ["project"]}])
        self.assertTrue(all(c["decision"] == "allowed" for c in choices.json()["controls"]))
        before = self.records()
        for bad in (allocation(accountId="outsider"), allocation(accountId="inactive"), allocation(projectId="other-project"),
                    allocation(startDate="2026-11-03"), allocation(endDate="2026-11-14"),
                    allocation(workType="epic", workId="other-epic")):
            response = self.client.post(f"{BASE}/allocations", json=bad)
            self.assertEqual(response.status_code, 422, response.text)
        self.assertEqual(self.records(), before)
        self.actor("member")
        member_capacity = self.client.get(f"{BASE}/scheduled-capacity?{INTERVAL}")
        self.assertEqual(member_capacity.status_code, 200, member_capacity.text)
        self.assertTrue(all(control["decision"] == "denied" for control in member_capacity.json()["controls"]))
        self.assertEqual(self.client.post(f"{BASE}/allocations", json=allocation()).status_code, 403)
        self.actor("admin")
        csrf = self.client.headers.pop("X-CSRF-Token")
        self.assertEqual(self.client.post(f"{BASE}/allocations", json=allocation()).status_code, 403)
        self.client.headers["X-CSRF-Token"] = csrf
        response = self.client.post(f"{BASE}/allocations", json=allocation(workType="story", workId="story"))
        self.assertEqual(response.status_code, 200, response.text)
        created = response.json()
        allocation_id = created["allocationId"]
        self.assertEqual((created["kind"], created["expectedRevision"], created["allocation"]["revision"]), ("save", None, 0))
        self.assertEqual((created["allocation"]["workType"], created["allocation"]["workId"]), ("story", "story"))
        self.assertEqual(created["affected"]["sprintHours"], [{"projectId": "project", "sprintId": "sprint"}])
        path = f"{BASE}/allocations/{allocation_id}"
        detail = self.client.get(f"{path}?{INTERVAL}")
        self.assertEqual(detail.status_code, 200, detail.text)
        self.assertEqual((detail.json()["accountId"], detail.json()["projectId"], detail.json()["revision"]), ("member", "project", 0))
        self.actor("member")
        readable = self.client.get(f"{path}?{INTERVAL}")
        self.assertEqual(readable.status_code, 200, readable.text)
        self.assertTrue(all(control["decision"] == "denied" for control in readable.json()["controls"]))
        self.assertEqual(self.client.patch(path, json=allocation(revision=0)).status_code, 403)
        self.assertEqual(self.client.request("DELETE", path, json={"revision": 0}).status_code, 403)
        self.actor("admin")
        selected_choices = self.client.get(f"{BASE}/allocation-choices?{INTERVAL}&allocationId={allocation_id}")
        self.assertEqual(selected_choices.status_code, 200, selected_choices.text)
        self.assertEqual([m["accountId"] for m in selected_choices.json()["members"]], ["member"])
        after_create = self.records()
        self.assertEqual(self.client.post(f"{BASE}/allocations", json=allocation()).status_code, 409)
        self.assertEqual(self.client.patch(path, json=allocation(accountId="admin", revision=0)).status_code, 422)
        self.assertEqual(self.client.patch(path, json=allocation(revision=4)).status_code, 409)
        self.assertEqual(self.records(), after_create)
        updated = self.client.patch(path, json=allocation(weeklyRateUnit="percentage", weeklyRateValue=25, revision=0))
        self.assertEqual(updated.status_code, 200, updated.text)
        self.assertEqual((updated.json()["allocation"]["weeklyRateUnit"], updated.json()["allocation"]["weeklyRateValue"], updated.json()["allocation"]["revision"]), ("percentage", 25, 1))
        after_update = self.records()
        self.assertEqual(self.client.request("DELETE", path, json={"revision": 0}).status_code, 409)
        self.assertEqual(self.records(), after_update)
        deleted = self.client.request("DELETE", path, json={"revision": 1})
        self.assertEqual(deleted.status_code, 200, deleted.text)
        self.assertEqual((deleted.json()["kind"], deleted.json()["allocation"], deleted.json()["accountId"]), ("delete", None, "member"))
        rows, audit, cues, defaults = self.records()
        self.assertEqual(rows, [])
        self.assertEqual(defaults, [("team", "project", 100, 0)])
        self.assertEqual([row[0] for row in audit], ["capacity_allocation_create", "capacity_allocation_update", "capacity_allocation_delete"])
        self.assertEqual(sum(kind == "administration.audit.changed" for kind, in cues), 3)
        self.assertGreaterEqual(sum(kind == "capacity.allocation.changed" for kind, in cues), 3)

    def test_required_audit_and_invalidation_failure_rolls_back(self):
        with sqlite3.connect(self.database) as db:
            db.execute("CREATE TRIGGER fail_uc151_cue BEFORE INSERT ON workspace_invalidation_outbox WHEN NEW.kind='administration.audit.changed' BEGIN SELECT RAISE(ABORT, 'cue failure'); END")
        before = self.records()
        result = self.client.post(f"{BASE}/allocations", json=allocation())
        self.assertEqual(result.status_code, 500, result.text)
        self.assertEqual(self.records(), before)

    def test_administrator_can_find_allocations_without_delivery_project_read(self):
        with sqlite3.connect(self.database) as db:
            original = db.execute("SELECT capability_ids FROM roles WHERE id='role-admin'").fetchone()[0]
            capabilities = json.loads(original)
            db.execute("UPDATE roles SET capability_ids=? WHERE id='role-admin'",
                       (json.dumps([value for value in capabilities if value != 'project_read']),))
        created = self.client.post(f"{BASE}/allocations", json=allocation())
        self.assertEqual(created.status_code, 200, created.text)
        allocation_id = created.json()['allocationId']
        capacity = self.client.get(f"{BASE}/scheduled-capacity?{INTERVAL}")
        self.assertEqual(capacity.status_code, 200, capacity.text)
        member = next(item for item in capacity.json()['members'] if item['accountId'] == 'member')
        self.assertEqual([item['id'] for item in member['allocations']], [allocation_id])
        self.assertTrue(member['allocationsComplete'])
        self.assertIsNone(member['projectHours'])
        detail = self.client.get(f"{BASE}/allocations/{allocation_id}?{INTERVAL}")
        self.assertEqual(detail.status_code, 200, detail.text)
        self.assertEqual(detail.json()['projectId'], 'project')
        with sqlite3.connect(self.database) as db:
            db.execute("UPDATE roles SET capability_ids=? WHERE id='role-admin'",
                       (json.dumps([value for value in capabilities
                                    if value not in ('project_read', 'administration_project_read')]),))
        restricted = self.client.get(f"{BASE}/scheduled-capacity?{INTERVAL}")
        self.assertEqual(restricted.status_code, 200, restricted.text)
        member = next(item for item in restricted.json()['members'] if item['accountId'] == 'member')
        self.assertEqual(member['allocations'], [])
        self.assertFalse(member['allocationsComplete'])


if __name__ == "__main__":
    unittest.main()
