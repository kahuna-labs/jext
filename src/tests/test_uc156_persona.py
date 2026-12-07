"""UC-156: protected Persona management and Story association using the real API."""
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
CAPABILITIES = ["workspace_discover", "product_read", "persona_read", "persona_manage", "product_content_update"]
BASE = "/api/workspaces/w/products/p"


def seed(path: Path) -> None:
    with sqlite3.connect(path) as db:
        for name in ("sqlite_schema.sql", "sqlite_project_workflow_rules_schema.sql"):
            db.executescript((ROOT / "backend/persistence" / name).read_text())
        db.executemany("INSERT INTO schema_migrations VALUES (?, ?)", SQLITE_MIGRATION_CHECKSUMS.items())
        db.execute("INSERT INTO workspaces VALUES ('w', 'Workspace', 40, 0)")
        hashed = PasswordHasher().hash(PASSWORD)
        for account in ("owner", "outsider"):
            db.execute("INSERT INTO accounts VALUES (?, ?, ?, ?, 1, 0)", (account, account.title(), account + "@example.test", hashed))
            db.execute("INSERT INTO workspace_memberships VALUES ('w', ?, 1, NULL)", (account,))
            db.execute("INSERT INTO roles VALUES (?, 'w', ?, 'product_owner', 'workspace', 'w', ?, 0)",
                       (account + "-role", account, json.dumps(CAPABILITIES)))
            db.execute("INSERT INTO role_bindings VALUES ('w', ?, 'account', ?, 'workspace', 'w')", (account + "-role", account))
        for product, name in (("p", "Product"), ("other", "Other Product")):
            db.execute("INSERT INTO products VALUES (?, 'w', ?, '', '', 0, 0)", (product, name))
            db.execute("INSERT INTO product_owners VALUES (?, ?, 'w', 'owner', 0)", ("owner-" + product, product))
        db.execute("INSERT INTO initiatives VALUES ('i', 'p', 'Initiative', '', '', NULL, 0)")
        db.execute("INSERT INTO epics VALUES ('e', 'p', 'i', NULL, 'E-1', 'Epic', '', '', 'now', NULL, 0)")
        db.execute("INSERT INTO stories VALUES ('s', 'p', 'e', NULL, NULL, 'S-1', 'Story', '', '', '', 'now', NULL, 0, NULL, 0)")
        db.execute("INSERT INTO personas VALUES ('foreign', 'other', 'Other Persona', '', '{}', 0)")


def environment(path: Path, origin: str = "https://testserver") -> dict[str, str]:
    return {"JEXT_DATABASE_PATH": str(path), "JEXT_TRUSTED_ORIGINS": origin,
            "JEXT_SESSION_COOKIE_NAME": "jext_session", "JEXT_SESSION_LIFETIME_SECONDS": "3600",
            "JEXT_RECOVERY_LIFETIME_SECONDS": "3600",
            "JEXT_SESSION_CSRF_SECRET": base64.urlsafe_b64encode(b"s" * 32).decode().rstrip("="),
            "JEXT_ALLOCATION_CHOICES_PATH": "/api/workspaces/{workspace_id}/allocation-choices"}


class PersonaTest(unittest.TestCase):
    def setUp(self) -> None:
        self.temp = tempfile.TemporaryDirectory(prefix="jext-uc156-")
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
        result = self.client.post("/api/session/sign-in", headers={"Origin": "https://testserver"},
                                  json={"email": actor + "@example.test", "password": PASSWORD, "attemptId": actor})
        self.assertEqual(result.status_code, 200, result.text)
        self.headers = {"X-CSRF-Token": result.headers["X-CSRF-Token"]}

    def create(self):
        return self.client.post(BASE + "/personas", headers=self.headers,
                                json={"fields": {"name": "Researcher", "description": "Researches", "attributes": {"goals": ["learn"]}}})

    def test_create_read_edit_and_select_story(self) -> None:
        self.assertEqual(self.client.get(BASE + "/personas").json(), {"personas": []})
        created = self.create()
        self.assertEqual(created.status_code, 200, created.text)
        saved = created.json()
        persona_id = saved["id"]
        self.assertEqual((saved["productId"], saved["revision"], set(saved["changedFields"])),
                         ("p", 0, {"name", "description", "attributes"}))
        detail = self.client.get(BASE + "/personas/" + persona_id)
        self.assertEqual(detail.status_code, 200, detail.text)
        item = detail.json()["personas"][0]
        self.assertEqual((item["id"], item["name"], item["attributes"]), (persona_id, "Researcher", {"goals": ["learn"]}))
        self.assertTrue(all(c["decision"] == "allowed" for c in item["controls"]))
        edited = self.client.patch(BASE + "/personas/" + persona_id, headers=self.headers,
                                   json={"fields": {"description": "Updated"}, "expectedRevision": 0})
        self.assertEqual(edited.status_code, 200, edited.text)
        self.assertEqual(edited.json()["revision"], 1)
        self.assertEqual(self.client.patch(BASE + "/personas/" + persona_id, headers=self.headers,
                                          json={"fields": {"name": "Stale"}, "expectedRevision": 0}).status_code, 409)
        selected = self.client.patch(BASE + "/objects/story/s", headers=self.headers,
                                     json={"fields": {"personaId": persona_id}, "expectedRevision": 0})
        self.assertEqual(selected.status_code, 200, selected.text)
        story = self.client.get(BASE + "/objects/story/s")
        self.assertEqual(story.status_code, 200, story.text)
        self.assertEqual(story.json()["personaId"], persona_id)
        self.assertEqual(self.client.patch(BASE + "/objects/story/s", headers=self.headers,
                                          json={"fields": {"personaId": "foreign"}, "expectedRevision": 1}).status_code, 422)
        with sqlite3.connect(self.database) as db:
            self.assertEqual(db.execute("SELECT persona_id FROM stories WHERE id='s'").fetchone()[0], persona_id)
            self.assertEqual(db.execute("SELECT count(*) FROM roles").fetchone()[0], 2)
            self.assertEqual(db.execute("SELECT count(*) FROM role_bindings").fetchone()[0], 2)
            self.assertEqual(db.execute("SELECT name, description, revision FROM personas WHERE id=?", (persona_id,)).fetchone(),
                             ("Researcher", "Updated", 1))

    def test_read_and_manage_are_independent_and_server_rechecks(self) -> None:
        persona_id = self.create().json()["id"]
        path = BASE + "/personas/" + persona_id
        self.assertEqual(self.client.patch(path, json={"fields": {"name": "no csrf"}, "expectedRevision": 0}).status_code, 403)
        with sqlite3.connect(self.database) as db:
            db.execute("UPDATE roles SET capability_ids=? WHERE id='owner-role'", (json.dumps([c for c in CAPABILITIES if c != "persona_manage"]),))
        detail = self.client.get(path)
        self.assertEqual(detail.status_code, 200, detail.text)
        self.assertEqual(detail.json()["personas"][0]["name"], "Researcher")
        self.assertTrue(all(c["decision"] == "denied" for c in detail.json()["personas"][0]["controls"]))
        self.assertEqual(self.client.patch(path, headers=self.headers, json={"fields": {"name": "denied"}, "expectedRevision": 0}).status_code, 403)
        self.assertEqual(self.create().status_code, 403)
        with sqlite3.connect(self.database) as db:
            db.execute("UPDATE roles SET capability_ids=? WHERE id='owner-role'", (json.dumps(CAPABILITIES),))
            db.execute("INSERT INTO security_policies VALUES ('policy', 'w', 'workspace', 'w', ?, 0)",
                       (json.dumps({"deniedFields": [{"action": "persona_read", "field": "description"},
                                                    {"action": "persona_manage", "field": "name"}]}),))
        item = self.client.get(path).json()["personas"][0]
        self.assertNotIn("description", item)
        self.assertTrue(any(c["field"] == "name" and c["decision"] == "denied" for c in item["controls"]))
        self.assertEqual(self.client.patch(path, headers=self.headers, json={"fields": {"name": "denied"}, "expectedRevision": 0}).status_code, 403)
        self.assertEqual(self.client.patch(path, headers=self.headers, json={"fields": {"description": "permitted"}, "expectedRevision": 0}).status_code, 200)
        self.assertEqual(self.client.get(BASE + "/personas/foreign").status_code, 404)
        with sqlite3.connect(self.database) as db:
            db.execute("DELETE FROM security_policies WHERE id='policy'")
            db.execute("UPDATE roles SET capability_ids=? WHERE id='owner-role'", (json.dumps([c for c in CAPABILITIES if c != "persona_read"]),))
        self.assertEqual(self.client.get(BASE + "/personas").status_code, 403)
        self.assertEqual(self.create().status_code, 200)
        self.login("outsider")
        self.assertEqual(self.client.get(BASE + "/personas").status_code, 403)
        self.assertEqual(self.create().status_code, 403)

    def test_story_supplies_persona_choice_authority_before_choices_are_requested(self) -> None:
        with sqlite3.connect(self.database) as db:
            db.execute("UPDATE roles SET capability_ids=? WHERE id='owner-role'",
                       (json.dumps([cap for cap in CAPABILITIES if cap != "persona_read"]),))
        story = self.client.get(BASE + "/objects/story/s")
        self.assertEqual(story.status_code, 200, story.text)
        self.assertIsNone(story.json()["personaId"])
        decision = story.json()["personaChoicesControl"]
        self.assertEqual((decision["actorId"], decision["workspaceId"], decision["resourceId"],
                          decision["action"], decision["decision"]),
                         ("owner", "w", "p", "persona_read", "denied"))
        self.assertEqual(self.client.get(BASE + "/personas").status_code, 403)
        with sqlite3.connect(self.database) as db:
            db.execute("UPDATE roles SET capability_ids=? WHERE id='owner-role'", (json.dumps(CAPABILITIES),))
        story = self.client.get(BASE + "/objects/story/s")
        self.assertEqual(story.status_code, 200, story.text)
        self.assertEqual(story.json()["personaChoicesControl"]["decision"], "allowed")
        self.assertEqual(self.client.get(BASE + "/personas").status_code, 200)

    def test_persona_reads_use_authorized_content_boundary(self) -> None:
        persona_id = self.create().json()["id"]
        controller = next(route.endpoint.__self__ for route in self.client.app.routes
                          if getattr(route, "path", "") == "/api/workspaces/{workspace_id}/products/{product_id}/hierarchy")
        content = controller._authorized_content
        with patch.object(content, "readPersonasInSession", wraps=content.readPersonasInSession) as read, \
             patch.object(content, "projectPersonaInSession", wraps=content.projectPersonaInSession) as project:
            collection = self.client.get(BASE + "/personas")
            self.assertEqual(collection.status_code, 200, collection.text)
            self.assertEqual(read.call_args.kwargs["product_id"], "p")
            self.assertEqual(project.call_args.kwargs["persona"].id, persona_id)
            detail = self.client.get(BASE + "/personas/" + persona_id)
            self.assertEqual(detail.status_code, 200, detail.text)
            self.assertEqual(read.call_args.kwargs["persona_id"], persona_id)
            self.assertEqual(detail.json()["personas"][0]["id"], persona_id)


if __name__ == "__main__":
    unittest.main()
