"""UC-154: exercise protected Product organization against SQLite and the API."""
from __future__ import annotations

import json
import os
from pathlib import Path
import sqlite3
import tempfile
import unittest
from unittest.mock import patch

from fastapi.testclient import TestClient
from sqlalchemy.exc import IntegrityError
from test_uc156_persona import BASE, PASSWORD, environment, seed
from backend.app import create_app

CAPABILITIES = ["workspace_discover", "product_read", "product_move_source", "product_move_destination", "initiative_rank"]


def seed_prioritization(path: Path) -> None:
    seed(path)
    with sqlite3.connect(path) as db:
        db.execute("UPDATE roles SET capability_ids=? WHERE id IN ('owner-role','outsider-role')", (json.dumps(CAPABILITIES),))
        db.execute("UPDATE initiatives SET rank=0 WHERE id='i'")
        db.execute("UPDATE epics SET rank=0 WHERE id='e'")
        db.execute("UPDATE stories SET rank=0 WHERE id='s'")
        db.execute("INSERT INTO initiatives VALUES ('i2', 'p', 'Second initiative', '', '', 1, 0)")
        db.execute("INSERT INTO epics VALUES ('e2', 'p', 'i', NULL, 'E-2', 'Second epic', '', '', 'now', 1, 0)")
        db.execute("INSERT INTO epics VALUES ('e3', 'p', 'i2', NULL, 'E-3', 'Third epic', '', '', 'next', 0, 0)")
        db.execute("INSERT INTO stories VALUES ('s2', 'p', 'e2', NULL, NULL, 'S-2', 'Second story', '', '', '', 'now', 0, 0, NULL, 0)")
        db.execute("INSERT INTO stories VALUES ('s3', 'p', 'e2', NULL, NULL, 'S-3', 'Third story', '', '', '', 'next', 0, 0, NULL, 0)")


def move(ids: list[str], parent: str, horizon: str, before: str | None, revisions: dict[str, int]) -> dict:
    return {"objectIds": ids, "destinationParentId": parent, "horizon": horizon, "beforeObjectId": before,
            "expectedRevisions": [{"objectId": key, "revision": value} for key, value in revisions.items()]}


class ProductPrioritizationTest(unittest.TestCase):
    def setUp(self) -> None:
        self.temp = tempfile.TemporaryDirectory(prefix="jext-uc154-")
        self.addCleanup(self.temp.cleanup)
        self.database = Path(self.temp.name) / "db.sqlite"
        seed_prioritization(self.database)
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

    def post(self, path: str, body: dict):
        return self.client.post(BASE + path, json=body, headers=self.headers)

    def test_organization_resolves_sources_and_destinations_through_authorized_content(self) -> None:
        controller = next(route.endpoint.__self__ for route in self.client.app.routes
                          if getattr(route, "path", "") == "/api/workspaces/{workspace_id}/products/{product_id}/moves")
        content = controller._authorized_content
        with patch.object(content, "readObjectInSession", wraps=content.readObjectInSession) as read:
            lane = {"direction": "down", "revision": 0, "expectedSibling": {"objectId": "i2", "revision": 0}}
            response = self.post("/initiatives/i/lane-order", lane)
            self.assertEqual(response.status_code, 200, response.text)
            self.assertTrue({("initiative", "i"), ("initiative", "i2")} <=
                            {(call.kwargs["object_type"], call.kwargs["object_id"]) for call in read.call_args_list})
            read.reset_mock()
            response = self.post("/moves", move(["e"], "i2", "next", "e3", {"e": 0, "i2": 1, "e3": 0}))
            self.assertEqual(response.status_code, 200, response.text)
            self.assertTrue({("initiative", "i2"), ("epic", "e"), ("epic", "e3")} <=
                            {(call.kwargs["object_type"], call.kwargs["object_id"]) for call in read.call_args_list})

    def test_lane_and_card_moves_commit_with_effects_and_reject_stale_or_unauthorized(self) -> None:
        with sqlite3.connect(self.database) as db:
            db.execute("INSERT INTO teams VALUES ('team', 'w', 'Team', 0)")
            db.execute("INSERT INTO team_memberships VALUES ('w', 'team', 'owner')")
            db.execute("INSERT INTO projects VALUES ('pr', 'w', 'p', 'PR', 'Project', 0)")
            db.execute("INSERT INTO project_team_associations VALUES ('pr', 'w', 'team')")
            db.execute("INSERT INTO sprints VALUES ('sp', 'w', 'pr', 'Sprint', '', '2026-11-01', '2026-11-14', 20, 'active', 2)")
            db.execute("INSERT INTO sprint_teams VALUES ('sp', 'team')")
            db.execute("INSERT INTO tasks VALUES ('t', 's', 'T-1', 'Task', '', '', 3, 'in_progress', 40, 0, 'owner', 0, 0, NULL, 0)")
            db.execute("INSERT INTO story_proposals VALUES ('s2', 'proposal', 'sp', 'owner', '2026-11-01T00:00:00+00:00', 0)")
            db.execute("INSERT INTO sprint_stories VALUES ('sp', 's', '2026-11-01T00:00:00+00:00', NULL, 0)")
            db.execute("INSERT INTO sprint_tasks VALUES ('sp', 't', 's', '2026-11-01T00:00:00+00:00', NULL, 0)")
            db.execute("INSERT INTO sprint_baselines VALUES ('baseline', 'sp', '2026-11-01T00:00:00+00:00')")
            db.execute("INSERT INTO sprint_baseline_tasks VALUES ('baseline', 't', 3, 'owner')")
            db.execute("INSERT INTO sprint_scope_events VALUES ('scope-event', 'sp', 'admitted', 's', 't', NULL, 3, 'owner', '2026-11-01T00:00:00+00:00')")
            db.execute("INSERT INTO task_execution_events VALUES ('execution-event', 'sp', 't', 'backlog', 'in_progress', 0, 40, 0, 0, 'owner', '2026-11-02T00:00:00+00:00')")
            db.execute("UPDATE stories SET default_project_id='pr' WHERE id='s'")
        hierarchy = self.client.get(BASE + "/hierarchy")
        self.assertEqual(hierarchy.status_code, 200, hierarchy.text)
        items = {item["id"]: item for item in hierarchy.json()["items"]}
        self.assertTrue(any(c["action"] == "initiative_rank" and c["decision"] == "allowed" for c in items["i"]["controls"]))
        lane = {"direction": "down", "revision": 0, "expectedSibling": {"objectId": "i2", "revision": 0}}
        result = self.post("/initiatives/i/lane-order", lane)
        self.assertEqual(result.status_code, 200, result.text)
        self.assertEqual([row["id"] for row in result.json()["initiatives"]], ["i2", "i"])
        with sqlite3.connect(self.database) as db:
            self.assertEqual(db.execute("SELECT id, initiative_id, horizon, rank FROM epics ORDER BY id").fetchall(),
                             [("e", "i", "now", 0), ("e2", "i", "now", 1), ("e3", "i2", "next", 0)])
        self.assertEqual(self.post("/initiatives/i/lane-order", lane).status_code, 409)
        # Insert Epic before the existing card in another Initiative and horizon.
        command = move(["e"], "i2", "next", "e3", {"e": 0, "i2": 1, "e3": 0})
        result = self.post("/moves", command)
        self.assertEqual(result.status_code, 200, result.text)
        self.assertEqual({row["id"]: (row["parentId"], row["horizon"], row["rank"]) for row in result.json()["items"]},
                         {"e": ("i2", "next", 0), "e2": ("i", "now", 0), "e3": ("i2", "next", 1)})
        self.assertEqual(self.post("/moves", command).status_code, 409)
        # Append Story to another Epic; the canonical Story and child relationships survive.
        result = self.post("/moves", move(["s"], "e2", "next", None, {"s": 0, "e2": 1}))
        self.assertEqual(result.status_code, 200, result.text)
        with sqlite3.connect(self.database) as db:
            self.assertEqual(db.execute("SELECT epic_id, horizon, rank FROM stories WHERE id='s'").fetchone(), ("e2", "next", 1))
            self.assertEqual(db.execute("SELECT default_project_id FROM stories WHERE id='s'").fetchone(), ("pr",))
            self.assertEqual(db.execute("SELECT story_id, workflow_status, completion_percentage FROM tasks WHERE id='t'").fetchone(), ("s", "in_progress", 40))
            self.assertEqual(db.execute("SELECT sprint_id, story_id, removed_at_utc FROM sprint_stories").fetchone(), ("sp", "s", None))
            self.assertEqual(db.execute("SELECT sprint_id, task_id, story_id, removed_at_utc FROM sprint_tasks").fetchone(), ("sp", "t", "s", None))
            self.assertEqual(db.execute("SELECT story_id, sprint_id FROM story_proposals").fetchone(), ("s2", "sp"))
            self.assertEqual(db.execute("SELECT baseline_id, task_id, story_points, owner_id FROM sprint_baseline_tasks").fetchone(), ("baseline", "t", 3, "owner"))
            self.assertEqual(db.execute("SELECT story_id, task_id, new_points FROM sprint_scope_events").fetchone(), ("s", "t", 3))
            self.assertEqual(db.execute("SELECT task_id, new_workflow_status, new_percentage FROM task_execution_events").fetchone(), ("t", "in_progress", 40))
            self.assertEqual(db.execute("SELECT count(*) FROM work_activity_events").fetchone()[0], 3)
            self.assertEqual(db.execute("SELECT count(*) FROM workspace_invalidation_outbox").fetchone()[0], 5)
        self.login("outsider")
        denied = self.post("/moves", move(["s2"], "e2", "later", None, {"s2": 0, "e2": 1}))
        self.assertEqual(denied.status_code, 403, denied.text)

    def test_multi_card_order_and_invalid_commands(self) -> None:
        result = self.post("/moves", move(["e2", "e"], "i2", "next", "e3",
                                           {"e2": 0, "e": 0, "i2": 0, "e3": 0}))
        self.assertEqual(result.status_code, 200, result.text)
        with sqlite3.connect(self.database) as db:
            self.assertEqual(db.execute("SELECT id FROM epics WHERE initiative_id='i2' AND horizon='next' ORDER BY rank").fetchall(),
                             [("e2",), ("e",), ("e3",)])
        invalid = [
            move(["e", "e"], "i2", "next", None, {"e": 1, "i2": 0}),
            move(["e", "s"], "i2", "next", None, {"e": 1, "s": 0, "i2": 0}),
            move(["e"], "e2", "next", None, {"e": 1, "e2": 1}),
            move(["e"], "i2", "later", "e3", {"e": 1, "i2": 0, "e3": 1}),
        ]
        for command in invalid:
            self.assertIn(self.post("/moves", command).status_code, (409, 422))
        self.assertEqual(self.post("/initiatives/i/lane-order", {"direction": "up", "revision": 0,
            "expectedSibling": {"objectId": "i2", "revision": 0}}).status_code, 409)
        with sqlite3.connect(self.database) as db:
            self.assertEqual(db.execute("SELECT id FROM epics WHERE initiative_id='i2' AND horizon='next' ORDER BY rank").fetchall(),
                             [("e2",), ("e",), ("e3",)])
            self.assertEqual(db.execute("SELECT count(*) FROM work_activity_events").fetchone()[0], 1)

    def test_field_authority_and_csrf_are_rechecked(self) -> None:
        with sqlite3.connect(self.database) as db:
            db.execute("INSERT INTO security_policies VALUES ('policy', 'w', 'workspace', 'w', ?, 0)",
                (json.dumps({"deniedFields": [{"action": "initiative_rank", "field": "rank"},
                    {"action": "product_move_source", "field": "horizon"},
                    {"action": "product_move_source", "field": "initiativeId"}]}),))
        lane = {"direction": "down", "revision": 0, "expectedSibling": {"objectId": "i2", "revision": 0}}
        self.assertEqual(self.post("/initiatives/i/lane-order", lane).status_code, 403)
        self.assertEqual(self.post("/moves", move(["e"], "i", "later", None, {"e": 0, "i": 0})).status_code, 403)
        self.assertEqual(self.post("/moves", move(["e"], "i2", "now", None, {"e": 0, "i2": 0})).status_code, 403)
        self.assertEqual(self.client.post(BASE + "/moves", json=move(["e"], "i", "now", None, {"e": 0, "i": 0})).status_code, 403)
        with sqlite3.connect(self.database) as db:
            self.assertEqual(db.execute("SELECT initiative_id, horizon, rank, revision FROM epics WHERE id='e'").fetchone(), ("i", "now", 0, 0))
            self.assertEqual(db.execute("SELECT count(*) FROM work_activity_events").fetchone()[0], 0)

    def test_failed_required_effect_rolls_back_placement(self) -> None:
        with sqlite3.connect(self.database) as db:
            db.execute("CREATE TRIGGER fail_outbox BEFORE INSERT ON workspace_invalidation_outbox BEGIN SELECT RAISE(ABORT, 'outbox unavailable'); END")
        with self.assertRaises(IntegrityError):
            self.post("/moves", move(["e"], "i2", "next", None, {"e": 0, "i2": 0}))
        with sqlite3.connect(self.database) as db:
            self.assertEqual(db.execute("SELECT initiative_id, horizon, rank, revision FROM epics WHERE id='e'").fetchone(), ("i", "now", 0, 0))
            self.assertEqual(db.execute("SELECT count(*) FROM work_activity_events").fetchone()[0], 0)
            self.assertEqual(db.execute("SELECT count(*) FROM workspace_invalidation_outbox").fetchone()[0], 0)


if __name__ == "__main__":
    unittest.main()
