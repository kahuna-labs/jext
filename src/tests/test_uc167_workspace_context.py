"""UC-167: authorized workspace discovery and personal context via the real API."""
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
CAPABILITIES = ["workspace_discover", "live_subscribe", "personal_arrangement_read",
                "personal_arrangement_update", "project_read", "team_read", "sprint_read",
                "delivery_work_read", "timeline_calendar_read", "report_read"]


def seed(path: Path) -> None:
    with sqlite3.connect(path) as db:
        for schema in ("sqlite_schema.sql", "sqlite_project_workflow_rules_schema.sql"):
            db.executescript((ROOT / "backend/persistence" / schema).read_text())
        db.executemany("INSERT INTO schema_migrations VALUES (?, ?)", SQLITE_MIGRATION_CHECKSUMS.items())
        db.executemany("INSERT INTO workspaces VALUES (?, ?, 40, 0)",
                       [("w", "Workspace"), ("w2", "Second Workspace"), ("hidden", "Hidden Workspace")])
        hashed = PasswordHasher().hash(PASSWORD)
        db.execute("INSERT INTO accounts VALUES ('actor', 'Actor', 'actor@example.test', ?, 1, 0)", (hashed,))
        for workspace, active in (("w", 1), ("w2", 1), ("hidden", 0)):
            db.execute("INSERT INTO workspace_memberships VALUES (?, 'actor', ?, 40)", (workspace, active))
            db.execute("INSERT INTO roles VALUES (?, ?, 'Contributor', 'contributor', 'workspace', ?, ?, 0)",
                       (workspace + '-role', workspace, workspace, json.dumps(CAPABILITIES)))
            db.execute("INSERT INTO role_bindings VALUES (?, ?, 'account', 'actor', 'workspace', ?)",
                       (workspace, workspace + '-role', workspace))
        db.executemany("INSERT INTO products VALUES (?, ?, ?, '', '', 0, 0)",
                       [("p", "w", "Product"), ("p2", "w2", "Second Product")])
        db.executemany("INSERT INTO teams VALUES (?, ?, ?, 0)",
                       [("team", "w", "Team"), ("other", "w", "Other Team"), ("team2", "w2", "Second Team")])
        db.executemany("INSERT INTO team_memberships VALUES (?, ?, 'actor')", [("w", "team"), ("w2", "team2")])
        db.executemany("INSERT INTO projects VALUES (?, ?, ?, ?, ?, 0)",
                       [("a", "w", "p", "A", "Alpha"), ("b", "w", "p", "B", "Beta"),
                        ("z", "w", "p", "Z", "Secret Project"), ("c", "w2", "p2", "C", "Gamma")])
        db.executemany("INSERT INTO project_team_associations VALUES (?, ?, ?)",
                       [("a", "w", "team"), ("b", "w", "team"), ("z", "w", "other"), ("c", "w2", "team2")])
        db.executemany("INSERT INTO sprints VALUES (?, ?, ?, ?, '', '2020-01-01', '2020-01-14', 20, 'active', 0)",
                       [("sp", "w", "a", "Alpha Sprint"), ("secret", "w", "z", "Secret Sprint")])
        db.executemany("INSERT INTO sprint_teams VALUES (?, ?)", [("sp", "team"), ("secret", "other")])


def environment(path: Path, origin: str = "https://testserver") -> dict[str, str]:
    return {"JEXT_DATABASE_PATH": str(path), "JEXT_TRUSTED_ORIGINS": origin,
            "JEXT_SESSION_COOKIE_NAME": "jext_session", "JEXT_SESSION_LIFETIME_SECONDS": "3600",
            "JEXT_RECOVERY_LIFETIME_SECONDS": "3600",
            "JEXT_SESSION_CSRF_SECRET": base64.urlsafe_b64encode(b"s" * 32).decode().rstrip("="),
            "JEXT_ALLOCATION_CHOICES_PATH": "/api/workspaces/{workspace_id}/allocation-choices"}


class WorkspaceContextApiTest(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory(prefix="jext-uc167-")
        self.addCleanup(self.tmp.cleanup)
        self.database = Path(self.tmp.name) / "db.sqlite"
        seed(self.database)
        env = patch.dict(os.environ, environment(self.database))
        env.start()
        self.addCleanup(env.stop)
        self.client = TestClient(create_app(), base_url="https://testserver", raise_server_exceptions=False)
        self.client.__enter__()
        self.addCleanup(self.client.__exit__, None, None, None)
        signed_in = self.client.post("/api/session/sign-in", headers={"Origin": "https://testserver"},
                                     json={"email": "actor@example.test", "password": PASSWORD, "attemptId": "test"})
        self.assertEqual(signed_in.status_code, 200, signed_in.text)
        self.session = signed_in.json()
        self.csrf = {"X-CSRF-Token": signed_in.headers["X-CSRF-Token"]}

    def capabilities(self, values: list[str]) -> None:
        with sqlite3.connect(self.database) as db:
            db.execute("UPDATE roles SET capability_ids=?, revision=revision+1 WHERE id='w-role'", (json.dumps(values),))

    def discovery(self, suffix: str = "") -> dict:
        response = self.client.get("/api/workspaces/w/discovery" + suffix)
        self.assertEqual(response.status_code, 200, response.text)
        return response.json()

    def test_workspace_and_project_choices_use_authorized_content(self) -> None:
        controller = next(route.endpoint.__self__ for route in self.client.app.routes
                          if getattr(route, "path", "") == "/api/workspaces/{workspace_id}/discovery")
        content = controller._authorized_content
        with patch.object(content, "readDiscovery", wraps=content.readDiscovery) as read:
            self.assertEqual(self.client.get("/api/workspaces/discovery").status_code, 200)
            self.assertEqual(self.client.get("/api/workspaces/w/discovery?projectId=a").status_code, 200)
            self.assertEqual(read.await_count, 2)
            self.assertEqual(read.await_args_list[0].args[1], {"workspaceId": None, "projectId": None})
            self.assertEqual(read.await_args_list[1].args[1], {"workspaceId": "w", "projectId": "a"})
            self.assertEqual(read.await_args_list[1].args[0].account_id, "actor")

    def test_scoped_choices_and_personal_presentation(self) -> None:
        response = self.client.get("/api/workspaces/discovery")
        self.assertEqual(response.status_code, 200, response.text)
        choices = response.json()
        self.assertEqual(choices['actorId'], 'actor')
        self.assertEqual(choices['sessionId'], self.session['sessionId'])
        self.assertEqual({row['id'] for row in choices['workspaces']}, {'w', 'w2'})
        selected = self.discovery('?projectId=a')
        self.assertEqual((selected['requestedWorkspaceId'], selected['requestedProjectId']), ('w', 'a'))
        self.assertEqual({row['id'] for row in selected['projects']}, {'a', 'b'})
        alpha = next(row for row in selected['projects'] if row['id'] == 'a')
        self.assertEqual((alpha['associatedTeam']['id'], alpha['associatedTeam']['actorIsMember']), ('team', True))
        self.assertEqual(self.discovery('?projectId=z')['outcome'], 'denied')
        self.assertEqual(self.client.get('/api/workspaces/hidden/discovery').status_code, 401)
        self.assertEqual(self.client.get('/api/workspaces/w/projects/a/delivery-sprints/sp/context').status_code, 200)
        self.assertIn(self.client.get('/api/workspaces/w/projects/z/delivery-sprints/secret/context').status_code, (403, 404))
        arrangement = '/api/workspaces/w/personal-arrangements/Board'
        with sqlite3.connect(self.database) as db:
            before = (db.execute('SELECT * FROM projects ORDER BY id').fetchall(),
                      db.execute('SELECT * FROM sprints ORDER BY id').fetchall(),
                      db.execute('SELECT * FROM team_memberships ORDER BY team_id').fetchall())
        self.assertEqual(self.client.get(arrangement).json()['revision'], -1)
        self.assertEqual(self.client.put(arrangement, json={'collapsedColumns': ['done'], 'revision': -1}).status_code, 403)
        saved = self.client.put(arrangement, headers=self.csrf, json={'collapsedColumns': ['done'], 'revision': -1})
        self.assertEqual(saved.status_code, 200, saved.text)
        self.assertEqual((saved.json()['collapsedColumns'], saved.json()['revision']), (['done'], 0))
        self.assertEqual(self.client.put(arrangement, headers=self.csrf, json={'collapsedColumns': [], 'revision': -1}).status_code, 409)
        with sqlite3.connect(self.database) as db:
            self.assertEqual((db.execute('SELECT * FROM projects ORDER BY id').fetchall(),
                              db.execute('SELECT * FROM sprints ORDER BY id').fetchall(),
                              db.execute('SELECT * FROM team_memberships ORDER BY team_id').fetchall()), before)

    def test_perspectives_follow_surface_decisions(self) -> None:
        def posture(name: str) -> tuple[str, str | None]:
            item = next(row for row in self.discovery()['perspectives'] if row['perspective'] == name)
            return item['decision'], item['posture']

        self.capabilities([value for value in CAPABILITIES if value not in ('timeline_calendar_read', 'report_read')])
        self.assertEqual(posture('Timeline'), ('denied', None))
        self.assertEqual(posture('Pulse'), ('denied', None))
        denied_calendar = self.client.get('/api/workspaces/w/timeline/calendar?startDate=2020-01-01&endDate=2020-01-14')
        self.assertEqual(denied_calendar.status_code, 403)
        self.capabilities(CAPABILITIES)
        self.assertEqual(posture('Timeline'), ('allowed', 'READ_ONLY'))
        self.assertEqual(posture('Pulse'), ('allowed', 'READ_ONLY'))
        self.capabilities([value for value in CAPABILITIES if value != 'project_read'])
        self.assertEqual(self.discovery()['projects'], [])
        self.assertEqual(posture('Timeline'), ('allowed', 'READ_ONLY'))
        calendar = self.client.get('/api/workspaces/w/timeline/calendar?startDate=2020-01-01&endDate=2020-01-14')
        self.assertEqual(calendar.status_code, 200, calendar.text)
        self.assertEqual(calendar.json()['lanes'], [])
        self.assertEqual(posture('Pulse'), ('denied', None))


if __name__ == '__main__':
    unittest.main()
