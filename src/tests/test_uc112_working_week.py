"""UC-112: working-week administration through the actual protected API.

Actor/start: a WorkspaceAdministrator and a member in a 40-hour workspace.
1-2. The browser changes working hours and captures revision, session and CSRF.
3. Protected reads and controls cover workspace scope and configuration authority.
4. Server checks trace current authority and revision, the persisted basis,
   required effects and invalidation of affected capacity projections.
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
SECRET = b"uc112-working-week-secret-32-bytes!"
PATH = "/api/workspaces/ws/working-week"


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
        db.execute("INSERT INTO products VALUES ('product', 'ws', 'Product', '', '', 0, 0)")
        db.execute("INSERT INTO teams VALUES ('team', 'ws', 'Team', 0)")
        db.execute("INSERT INTO team_memberships VALUES ('ws', 'team', 'member')")
        db.execute("INSERT INTO team_memberships VALUES ('ws', 'team', 'admin')")
        db.execute("INSERT INTO projects VALUES ('project', 'ws', 'product', 'P', 'Project', 0)")
        db.execute("INSERT INTO project_team_associations VALUES ('project', 'ws', 'team')")
        db.execute("INSERT INTO sprints VALUES ('sprint', 'ws', 'project', 'Sprint', '', '2026-11-02', '2026-11-15', 30, 'draft', 0)")
        db.execute("INSERT INTO sprint_teams VALUES ('sprint', 'team')")
        db.execute("INSERT INTO team_project_allocation_defaults VALUES ('team', 'project', 100, '2026-01-01', NULL, 0)")


class WorkingWeekTest(unittest.TestCase):
    def setUp(self) -> None:
        self.temp = tempfile.TemporaryDirectory(prefix="jext-uc112-")
        self.addCleanup(self.temp.cleanup)
        self.database = Path(self.temp.name) / "workspace.sqlite"
        seed_database(self.database)
        config = {
            "JEXT_DATABASE_PATH": str(self.database), "JEXT_TRUSTED_ORIGINS": "https://testserver",
            "JEXT_SESSION_COOKIE_NAME": "jext_session",
            "JEXT_SESSION_CSRF_SECRET": base64.urlsafe_b64encode(SECRET).rstrip(b"=").decode(),
            "JEXT_SESSION_LIFETIME_SECONDS": "3600", "JEXT_RECOVERY_LIFETIME_SECONDS": "3600",
            "JEXT_ALLOCATION_CHOICES_PATH": "/api/workspaces/{workspace_id}/allocation-choices",
        }
        old = {key: os.environ.get(key) for key in config}
        os.environ.update(config)
        def restore() -> None:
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

    def actor(self, actor: str) -> None:
        self.client.cookies.set("jext_session", f"token-{actor}")
        self.client.headers["X-CSRF-Token"] = derive_session_csrf_evidence(SECRET, f"session-{actor}")

    def records(self):
        with sqlite3.connect(self.database) as db:
            return (db.execute("SELECT standard_week_hours, revision FROM workspaces WHERE id='ws'").fetchone(),
                    db.execute("SELECT id, actor_id, action, scope, changed_values FROM security_audit_events").fetchall(),
                    db.execute("SELECT kind, scope FROM workspace_invalidation_outbox ORDER BY sequence").fetchall())

    def test_read_write_authority_revision_and_effects(self):
        self.client.cookies.clear()
        self.assertEqual(self.client.get(PATH).status_code, 401)
        self.actor("admin")
        initial = self.client.get(PATH)
        self.assertEqual(initial.status_code, 200, initial.text)
        data = initial.json()
        self.assertEqual((data["actorId"], data["workspaceId"], data["standardWeekHours"], data["workspaceRevision"], data["basisRevision"]), ("admin", "ws", 40, 0, 0))
        self.assertEqual({(item["field"], item["decision"], item["resourceRevision"]) for item in data["controls"]},
                         {(None, "allowed", 0), ("standardWeekHours", "allowed", 0)})
        before = self.records()
        self.assertEqual(self.client.put(PATH, json={"standardWeekHours": -1, "revision": 0}).status_code, 422)
        self.assertEqual(self.client.put(PATH, json={"standardWeekHours": True, "revision": 0}).status_code, 422)
        self.assertEqual(self.records(), before)
        self.actor("member")
        readable = self.client.get(PATH)
        self.assertEqual(readable.status_code, 200, readable.text)
        self.assertEqual(readable.json()["standardWeekHours"], 40)
        self.assertTrue(all(item["decision"] == "denied" for item in readable.json()["controls"]))
        self.assertEqual(self.client.put(PATH, json={"standardWeekHours": 32, "revision": 0}).status_code, 403)
        self.actor("admin")
        csrf = self.client.headers.pop("X-CSRF-Token")
        self.assertEqual(self.client.put(PATH, json={"standardWeekHours": 32, "revision": 0}).status_code, 403)
        self.client.headers["X-CSRF-Token"] = csrf
        controller = next(route.endpoint.__self__ for route in self.client.app.routes
                          if getattr(route, "path", "").endswith("/working-week") and "PUT" in route.methods)
        with patch.object(controller._authorization, "evaluate", wraps=controller._authorization.evaluate) as authorize:
            saved = self.client.put(PATH, json={"standardWeekHours": 32.5, "revision": 0})
        self.assertTrue(any(call.args[1] == "capacity_working_week_update" and call.kwargs["principal_id"] == "admin"
                            and call.kwargs["resource_id"] == "ws" for call in authorize.call_args_list))
        self.assertEqual(saved.status_code, 200, saved.text)
        receipt = saved.json()
        self.assertEqual((receipt["workspaceId"], receipt["standardWeekHours"], receipt["expectedWorkspaceRevision"], receipt["workspaceRevision"], receipt["basisRevision"]), ("ws", 32.5, 0, 1, 1))
        self.assertEqual(receipt["affected"]["teamIntervals"], [{"teamId": "team", "startDate": "0001-01-01", "endDate": "9999-12-31"}])
        self.assertEqual(receipt["affected"]["sprintHours"], [{"projectId": "project", "sprintId": "sprint"}])
        basis, audit, cues = self.records()
        self.assertEqual(basis, (32.5, 1))
        self.assertEqual(len(audit), 1)
        self.assertEqual(audit[0][:3], (receipt["auditEventId"], "admin", "capacity_working_week_update"))
        self.assertEqual(json.loads(audit[0][3]), {"workspaceId": "ws"})
        self.assertEqual(json.loads(audit[0][4]), {"standardWeekHours": {"before": 40, "after": 32.5}})
        self.assertEqual({(kind, scope) for kind, scope in cues}, {("capacity.working_week.changed", "{}"), ("administration.audit.changed", "{}")})
        after = self.records()
        self.assertEqual(self.client.put(PATH, json={"standardWeekHours": 35, "revision": 0}).status_code, 409)
        self.assertEqual(self.records(), after)
        confirmed = self.client.get(PATH).json()
        self.assertEqual((confirmed["standardWeekHours"], confirmed["workspaceRevision"]), (32.5, 1))
        self.assertTrue(all(control["resourceRevision"] == 1 for control in confirmed["controls"]))
        # A formerly allowed control cannot authorize a later request after authority changes.
        with sqlite3.connect(self.database) as db:
            capabilities = [item for item in AUTHORIZATION_ACTION_RULES if item != "capacity_working_week_update"]
            db.execute("UPDATE roles SET capability_ids=? WHERE id='role-admin'", (json.dumps(capabilities),))
        readable = self.client.get(PATH)
        self.assertEqual(readable.status_code, 200, readable.text)
        self.assertEqual(readable.json()["standardWeekHours"], 32.5)
        self.assertTrue(all(item["decision"] == "denied" for item in readable.json()["controls"]))
        self.assertEqual(self.client.put(PATH, json={"standardWeekHours": 35, "revision": 1}).status_code, 403)
        self.assertEqual(self.records(), after)

    def test_audit_and_cues_commit_atomically(self):
        with sqlite3.connect(self.database) as db:
            db.execute("CREATE TRIGGER fail_uc112_audit_cue BEFORE INSERT ON workspace_invalidation_outbox WHEN NEW.kind='administration.audit.changed' BEGIN SELECT RAISE(ABORT, 'audit cue failure'); END")
        result = self.client.put(PATH, json={"standardWeekHours": 36, "revision": 0})
        self.assertEqual(result.status_code, 500, result.text)
        self.assertEqual(self.records(), ((40, 0), [], []))

    def test_each_required_audit_effect_rolls_back(self):
        cases = (
            ("security_audit_events", ""),
            ("workspace_invalidation_outbox", "WHEN NEW.kind='capacity.working_week.changed'"),
            ("workspace_invalidation_outbox", "WHEN NEW.kind='administration.audit.changed'"),
        )
        for table, condition in cases:
            with self.subTest(table=table, condition=condition):
                with sqlite3.connect(self.database) as db:
                    db.execute(f"CREATE TRIGGER va002_fail BEFORE INSERT ON {table} {condition} "
                               "BEGIN SELECT RAISE(ABORT, 'required effect failed'); END")
                try:
                    self.assertEqual(self.client.put(PATH, json={"standardWeekHours": 36, "revision": 0}).status_code, 500)
                    self.assertEqual(self.records(), ((40, 0), [], []))
                finally:
                    with sqlite3.connect(self.database) as db:
                        db.execute("DROP TRIGGER va002_fail")

    def test_administration_does_not_disclose_unrelated_sprint(self):
        with sqlite3.connect(self.database) as db:
            db.execute("DELETE FROM team_memberships WHERE team_id='team' AND account_id='admin'")
        result = self.client.put(PATH, json={"standardWeekHours": 36, "revision": 0})
        self.assertEqual(result.status_code, 200, result.text)
        self.assertEqual(result.json()["affected"]["sprintHours"], [])
        self.assertEqual(self.records()[0], (36, 1))


if __name__ == "__main__":
    unittest.main()
