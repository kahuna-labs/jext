"""UC-160: shared-object authorization, edits and inspection against SQLite and FastAPI."""
from __future__ import annotations

import json
import os
from pathlib import Path
import sqlite3
import tempfile
import unittest
from unittest.mock import patch

from fastapi.testclient import TestClient
from test_uc164_task_collaboration import PASSWORD, environment, seed
from backend.app import create_app
from backend.api.delivery_scope_controller import DeliveryScopeController

PRODUCT = "/api/workspaces/w/products/p/objects/task/t"
DELIVERY = "/api/workspaces/w/projects/pr/sprints/sp/objects/task/t"
CONTENT = "/api/workspaces/w/projects/pr/sprints/sp/tasks/t/content"
DETAIL = "/api/workspaces/w/work/task/t/"
CAPABILITIES = ["workspace_discover", "live_subscribe", "personal_arrangement_read", "project_read", "team_read",
                "sprint_read", "delivery_work_read", "product_read", "product_content_update", "delivery_task_content",
                "task_execution", "activity_product_read", "attachment_product_read", "activity_delivery_read",
                "attachment_delivery_read"]


def configure(database: Path) -> None:
    seed(database)
    with sqlite3.connect(database) as db:
        db.execute("UPDATE roles SET capability_ids=?", (json.dumps(CAPABILITIES),))
        db.execute("UPDATE tasks SET description='Original description', completion_criteria='Original criteria' WHERE id='t'")


def control(body: dict, action: str, field: str | None = None) -> str:
    matches = [c for c in body["controls"] if c["action"] == action and c["field"] == field]
    if len(matches) != 1:
        raise AssertionError(f"Expected one {action}/{field} control: {matches}")
    return matches[0]["decision"]


class SharedObjectTest(unittest.TestCase):
    def setUp(self) -> None:
        self.temp = tempfile.TemporaryDirectory(prefix="jext-uc160-")
        self.addCleanup(self.temp.cleanup)
        self.database = Path(self.temp.name) / "db.sqlite"
        configure(self.database)
        env = patch.dict(os.environ, environment(self.database))
        env.start()
        self.addCleanup(env.stop)
        self.client = TestClient(create_app(), base_url="https://testserver", raise_server_exceptions=False)
        self.client.__enter__()
        self.addCleanup(self.client.__exit__, None, None, None)

    def login(self, actor: str) -> dict[str, str]:
        self.client.cookies.clear()
        r = self.client.post("/api/session/sign-in", headers={"Origin": "https://testserver"},
                             json={"email": actor + "@example.test", "password": PASSWORD, "attemptId": actor})
        self.assertEqual(r.status_code, 200, r.text)
        return {"X-CSRF-Token": r.headers["X-CSRF-Token"]}

    def policy(self, value: dict | None) -> None:
        with sqlite3.connect(self.database) as db:
            db.execute("DELETE FROM security_policies WHERE id='uc160'")
            if value is not None:
                db.execute("INSERT INTO security_policies VALUES ('uc160', 'w', 'item', 't', ?, 0)", (json.dumps(value),))

    def test_independent_product_fields_and_confirmed_activity(self) -> None:
        headers = self.login("owner")
        obj = self.client.get(PRODUCT)
        self.assertEqual(obj.status_code, 200, obj.text)
        self.assertEqual((control(obj.json(), "product_content_update"), control(obj.json(), "activity_product_read"),
                          control(obj.json(), "attachment_product_read")), ("allowed", "allowed", "allowed"))
        self.assertEqual(self.client.patch(PRODUCT, json={"fields": {"title": "No CSRF"}, "expectedRevision": 0}).status_code, 403)
        self.policy({"deniedFields": [{"action": "product_content_update", "field": "description"},
                                      {"action": "product_read", "field": "completionCriteria"}]})
        obj = self.client.get(PRODUCT).json()
        self.assertEqual(control(obj, "product_content_update", "description"), "denied")
        self.assertNotIn("completionCriteria", obj)
        for field in ("description", "completionCriteria"):
            r = self.client.patch(PRODUCT, headers=headers, json={"fields": {field: "Forbidden"}, "expectedRevision": 0})
            self.assertEqual(r.status_code, 403, r.text)
        r = self.client.patch(PRODUCT, headers=headers, json={"fields": {"title": "Owner edit"}, "expectedRevision": 0})
        self.assertEqual(r.status_code, 200, r.text)
        self.assertEqual((r.json()["objectId"], r.json()["revision"]), ("t", 1))
        self.assertEqual(self.client.patch(PRODUCT, headers=headers, json={"fields": {"title": "Stale"}, "expectedRevision": 0}).status_code, 409)
        obj = self.client.get(PRODUCT).json()
        self.assertEqual((obj["title"], obj["description"], obj["revision"]), ("Owner edit", "Original description", 1))
        activity = self.client.get(DETAIL + "activity", params={"context": "product", "productId": "p"})
        self.assertEqual(activity.status_code, 200, activity.text)
        self.assertEqual(activity.json()["activities"][0]["action"], "Product content updated")
        self.assertEqual(self.client.get(DETAIL + "attachments", params={"context": "product", "productId": "p"}).status_code, 503)
        self.assertNotEqual(self.client.get(PRODUCT.replace("/products/p/", "/products/other/")).status_code, 200)
        with sqlite3.connect(self.database) as db:
            self.assertEqual(db.execute("SELECT title, description, completion_criteria, revision FROM tasks WHERE id='t'").fetchone(),
                             ("Owner edit", "Original description", "Original criteria", 1))

    def test_delivery_roles_scope_and_current_field_authority(self) -> None:
        headers = self.login("manager")
        obj = self.client.get(DELIVERY)
        self.assertEqual(obj.status_code, 200, obj.text)
        self.assertEqual((control(obj.json(), "delivery_task_content", "title"), control(obj.json(), "activity_delivery_read"),
                          control(obj.json(), "attachment_delivery_read")), ("allowed", "allowed", "allowed"))
        self.policy({"deniedFields": [{"action": "delivery_work_read", "field": "description"}]})
        self.assertNotIn("description", self.client.get(DELIVERY).json())
        r = self.client.patch(CONTENT, headers=headers, json={"fields": {"description": "Forbidden"}, "expectedRevision": 0})
        self.assertEqual(r.status_code, 403, r.text)
        r = self.client.patch(CONTENT, headers=headers, json={"fields": {"title": "Manager edit"}, "expectedRevision": 0})
        self.assertEqual(r.status_code, 200, r.text)
        self.assertEqual((r.json()["taskId"], r.json()["revision"]), ("t", 1))
        self.assertEqual(self.client.patch(CONTENT, headers=headers, json={"fields": {"title": "Stale"}, "expectedRevision": 0}).status_code, 409)
        history = self.client.get(DETAIL + "activity", params={"context": "delivery", "projectId": "pr", "sprintId": "sp"})
        self.assertEqual(history.status_code, 200, history.text)
        self.assertEqual(history.json()["activities"][0]["action"], "Task content updated")
        self.assertNotEqual(self.client.get(DELIVERY.replace("/sprints/sp/", "/sprints/other/")).status_code, 200)
        for actor in ("assigned", "owner"):
            actor_headers = self.login(actor)
            obj = self.client.get(DELIVERY)
            self.assertEqual(obj.status_code, 200, obj.text)
            self.assertEqual(control(obj.json(), "delivery_task_content", "title"), "denied")
            if actor == "owner":
                self.assertEqual(control(obj.json(), "task_execution", "completionPercentage"), "denied")
            self.assertEqual(self.client.patch(CONTENT, headers=actor_headers,
                json={"fields": {"title": "Not allowed"}, "expectedRevision": 1}).status_code, 403)
        self.login("outsider")
        self.assertEqual(self.client.get(DELIVERY).status_code, 403)

    def test_delivery_product_actions_have_separate_read_and_action_decisions(self) -> None:
        with sqlite3.connect(self.database) as db:
            manager = [c for c in CAPABILITIES if c != "product_read"] + ["planning_work_read", "product_split"]
            owner = CAPABILITIES + ["planning_work_read", "product_split"]
            db.execute("UPDATE roles SET capability_ids=? WHERE id='manager-role'", (json.dumps(manager),))
            db.execute("UPDATE roles SET capability_ids=? WHERE id='owner-role'", (json.dumps(owner),))
        self.login("manager")
        delivery = self.client.get(DELIVERY)
        self.assertEqual(delivery.status_code, 200, delivery.text)
        self.assertEqual(delivery.json()["productId"], "p")
        self.assertEqual(self.client.get(PRODUCT).status_code, 403)
        for action in ("product_split", "product_delete", "product_handoff"):
            self.assertEqual(control(delivery.json(), action), "denied")
        self.login("owner")
        delivery = self.client.get(DELIVERY)
        self.assertEqual(delivery.status_code, 200, delivery.text)
        self.assertEqual(delivery.json()["productId"], "p")
        self.assertEqual(self.client.get(PRODUCT).status_code, 200)
        self.assertEqual(control(delivery.json(), "product_split"), "allowed")

    def test_product_and_delivery_reads_use_authorized_content_boundary(self) -> None:
        routes = self.client.app.routes
        product_controller = next(route.endpoint.__self__ for route in routes
                                  if getattr(route, "path", "") == "/api/workspaces/{workspace_id}/products/{product_id}/objects/{object_type}/{object_id}"
                                  and "GET" in route.methods)
        delivery_route = next(route for route in routes
                              if getattr(route, "path", "") == "/api/workspaces/{workspace_id}/projects/{project_id}/sprints/{sprint_id}/objects/{object_type}/{object_id}"
                              and "GET" in route.methods)
        delivery_controller = next(cell.cell_contents for cell in delivery_route.endpoint.__closure__
                                   if isinstance(cell.cell_contents, DeliveryScopeController))
        content = product_controller._authorized_content
        self.assertIs(content, delivery_controller._authorized_content)
        with patch.object(content, "readObjectInSession", wraps=content.readObjectInSession) as retrieval:
            self.login("owner")
            product = self.client.get(PRODUCT)
            self.assertEqual(product.status_code, 200, product.text)
            self.assertTrue(any(call.kwargs["product_id"] == "p" and call.kwargs["object_id"] == "t"
                                for call in retrieval.call_args_list))
            retrieval.reset_mock()
            self.login("manager")
            delivery = self.client.get(DELIVERY)
            self.assertEqual(delivery.status_code, 200, delivery.text)
            self.assertTrue(any(call.kwargs["project_id"] == "pr" and call.kwargs["sprint_id"] == "sp"
                                and call.kwargs["object_id"] == "t" for call in retrieval.call_args_list))

    def test_independent_inspection_decisions_are_current(self) -> None:
        self.login("manager")
        self.policy({"deniedCapabilities": ["activity_delivery_read"]})
        obj = self.client.get(DELIVERY)
        self.assertEqual(obj.status_code, 200, obj.text)
        self.assertEqual(control(obj.json(), "activity_delivery_read"), "denied")
        self.assertEqual(control(obj.json(), "attachment_delivery_read"), "allowed")
        params = {"context": "delivery", "projectId": "pr", "sprintId": "sp"}
        self.assertEqual(self.client.get(DETAIL + "activity", params=params).status_code, 403)
        self.assertEqual(self.client.get(DETAIL + "attachments", params=params).status_code, 503)
        with sqlite3.connect(self.database) as db:
            db.execute("UPDATE sprints SET state='completed' WHERE id='sp'")
        obj = self.client.get(DELIVERY)
        self.assertEqual(obj.status_code, 200, obj.text)
        self.assertEqual(control(obj.json(), "attachment_delivery_read"), "allowed")

    def test_configured_attachment_metadata_obeys_its_own_authority(self) -> None:
        # Exercise the documented integration against a real SQLite metadata
        # source while the application retains its normal authorization checks.
        metadata_database = Path(self.temp.name) / "attachment-source.sqlite"
        with sqlite3.connect(metadata_database) as db:
            db.execute("CREATE TABLE fixture_attachments (workspace_id TEXT, object_id TEXT, id TEXT, metadata TEXT)")
            db.execute("INSERT INTO fixture_attachments VALUES ('w', 't', 'a1', ?)",
                       (json.dumps({"name": "Design.pdf"}),))

        class MetadataSource:
            def read(self, session, *, context, selection):
                with sqlite3.connect(metadata_database) as db:
                    rows = db.execute("SELECT id, metadata FROM fixture_attachments "
                        "WHERE workspace_id=? AND object_id=?", (selection["workspaceId"], selection["objectId"])).fetchall()
                return {"outcome": "allowed", "selection": selection,
                        "attachments": [{"id": row[0], "metadata": json.loads(row[1])} for row in rows]}

        with TestClient(create_app(attachment_metadata=MetadataSource()), base_url="https://testserver",
                        raise_server_exceptions=False) as client:
            response = client.post("/api/session/sign-in", headers={"Origin": "https://testserver"},
                json={"email": "manager@example.test", "password": PASSWORD, "attemptId": "metadata"})
            self.assertEqual(response.status_code, 200, response.text)
            params = {"context": "delivery", "projectId": "pr", "sprintId": "sp"}
            response = client.get(DETAIL + "attachments", params=params)
            self.assertEqual(response.status_code, 200, response.text)
            self.assertEqual(response.json()["attachments"], [{"id": "a1", "metadata": {"name": "Design.pdf"}}])
            self.policy({"deniedCapabilities": ["attachment_delivery_read"]})
            self.assertEqual(client.get(DETAIL + "attachments", params=params).status_code, 403)
            self.assertEqual(client.get(DETAIL + "activity", params=params).status_code, 200)


if __name__ == "__main__":
    unittest.main()
