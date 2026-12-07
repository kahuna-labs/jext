"""UC-89: Task execution through the real protected API and SQLite.

Actor/start: an assigned Contributor, a DeliveryManager, a ProductOwner and an
admitted Task in an open Sprint. Evidence by flow step:
1-3. Browser and protected reads cover shared inspection, permitted actions,
     scope, current authorization, session and CSRF evidence.
4. Browser checks cover cancellation, completion and below-100 reopening.
5. Server assertions cover current authority, revisions, workflow invariants,
   atomic execution evidence and same-column no-write behavior.
6. Browser checks distinguish pending, confirmed and uncertain outcomes and
   recover the original command while retaining the selected Sprint.
"""
from __future__ import annotations

import base64
from concurrent.futures import ThreadPoolExecutor
import hashlib
import json
import os
from pathlib import Path
import sqlite3
import subprocess
import sys
import tempfile
import threading
import unittest
from unittest.mock import patch
from uuid import uuid4

from argon2 import PasswordHasher
from fastapi.testclient import TestClient
import rfc8785

from backend.app import create_app
from backend.config.runtime_contracts import SQLITE_MIGRATION_CHECKSUMS
from backend.services.operation_outcome_service import _parse_envelope

ROOT = Path(__file__).resolve().parents[1]
PASSWORD = "correct horse battery staple"
BASE = "/api/workspaces/w/projects/pr/sprints/sp"
EXECUTION = BASE + "/tasks/t/execution"
CAPS = ["workspace_discover", "live_subscribe", "personal_arrangement_read", "project_read", "team_read",
        "sprint_read", "delivery_work_read", "task_execution", "task_execution_recovery"]
STATUSES = ["backlog", "in_progress", "review", "done"]
TRANSITIONS = [{"from": source, "to": target} for source in STATUSES for target in STATUSES if source != target]


def seed(path: Path) -> None:
    with sqlite3.connect(path) as db:
        for filename in ("sqlite_schema.sql", "sqlite_project_workflow_rules_schema.sql"):
            db.executescript((ROOT / "backend/persistence" / filename).read_text())
        db.executemany("INSERT INTO schema_migrations VALUES (?, ?)", SQLITE_MIGRATION_CHECKSUMS.items())
        db.execute("INSERT INTO workspaces VALUES ('w', 'Workspace', 40, 0)")
        hashed = PasswordHasher().hash(PASSWORD)
        for actor, role in (("manager", "delivery_manager"), ("assigned", "contributor"),
                            ("other", "contributor"), ("owner", "product_owner")):
            db.execute("INSERT INTO accounts VALUES (?, ?, ?, ?, 1, 0)", (actor, actor.title(), actor + "@example.test", hashed))
            db.execute("INSERT INTO workspace_memberships VALUES ('w', ?, 1, 40)", (actor,))
            db.execute("INSERT INTO roles VALUES (?, 'w', ?, ?, 'workspace', 'w', ?, 0)",
                       (actor + "-role", actor, role, json.dumps(CAPS)))
            db.execute("INSERT INTO role_bindings VALUES ('w', ?, 'account', ?, 'workspace', 'w')", (actor + "-role", actor))
        db.execute("INSERT INTO products VALUES ('p', 'w', 'Product', '', '', 0, 0)")
        db.execute("INSERT INTO product_owners VALUES ('po', 'p', 'w', 'owner', 0)")
        db.execute("INSERT INTO teams VALUES ('team', 'w', 'Team', 0)")
        db.executemany("INSERT INTO team_memberships VALUES ('w', 'team', ?)", [(a,) for a in ("manager", "assigned", "other", "owner")])
        db.execute("INSERT INTO projects VALUES ('pr', 'w', 'p', 'PR', 'Project', 0)")
        db.execute("INSERT INTO project_team_associations VALUES ('pr', 'w', 'team')")
        db.execute("INSERT INTO project_workflow_rules VALUES ('pr', ?, ?, 0)", (json.dumps(STATUSES), json.dumps(TRANSITIONS)))
        db.execute("INSERT INTO initiatives VALUES ('i', 'p', 'Initiative', '', '', NULL, 0)")
        db.execute("INSERT INTO epics VALUES ('e', 'p', 'i', 'pr', 'E-1', 'Epic', '', '', 'now', NULL, 0)")
        db.execute("INSERT INTO stories VALUES ('s', 'p', 'e', 'pr', NULL, 'S-1', 'Story', '', '', '', 'now', NULL, 0, NULL, 0)")
        db.execute("INSERT INTO tasks VALUES ('t', 's', 'T-1', 'Delivery Task', '', '', 3, 'in_progress', 20, 0, 'assigned', 0, 0, NULL, 0)")
        db.execute("INSERT INTO sprints VALUES ('sp', 'w', 'pr', 'Sprint', '', '2020-01-01', '2020-01-14', 20, 'active', 0)")
        db.execute("INSERT INTO sprint_teams VALUES ('sp', 'team')")
        db.execute("INSERT INTO sprint_stories VALUES ('sp', 's', '2020-01-01T00:00:00+00:00', NULL, 0)")
        db.execute("INSERT INTO sprint_tasks VALUES ('sp', 't', 's', '2020-01-01T00:00:00+00:00', NULL, 0)")


def environment(path: Path, origin: str = "https://testserver") -> dict[str, str]:
    return {"JEXT_DATABASE_PATH": str(path), "JEXT_TRUSTED_ORIGINS": origin,
            "JEXT_SESSION_COOKIE_NAME": "jext_session", "JEXT_SESSION_LIFETIME_SECONDS": "3600",
            "JEXT_RECOVERY_LIFETIME_SECONDS": "3600",
            "JEXT_SESSION_CSRF_SECRET": base64.urlsafe_b64encode(b"s" * 32).decode().rstrip("="),
            "JEXT_ALLOCATION_CHOICES_PATH": "/api/workspaces/{workspace_id}/allocation-choices"}


class TaskExecutionTest(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory(prefix="jext-uc89-")
        self.addCleanup(self.tmp.cleanup)
        self.database = Path(self.tmp.name) / "db.sqlite"
        seed(self.database)
        env = patch.dict(os.environ, environment(self.database))
        env.start()
        self.addCleanup(env.stop)
        self.client = TestClient(create_app(), base_url="https://testserver", raise_server_exceptions=False)
        self.client.__enter__()
        self.addCleanup(self.client.__exit__, None, None, None)
        self.login("assigned")

    def login(self, actor: str) -> None:
        self.client.cookies.clear()
        response = self.client.post("/api/session/sign-in", headers={"Origin": "https://testserver"},
                                    json={"email": actor + "@example.test", "password": PASSWORD, "attemptId": actor})
        self.assertEqual(response.status_code, 200, response.text)
        self.actor = actor
        self.headers = {"X-CSRF-Token": response.headers["X-CSRF-Token"]}

    def command(self, intent: dict, revision: int = 0, workflow_revision: int = 0) -> dict:
        return {"version": 1, "operationKind": "task.execution",
                "scope": {"actorId": self.actor, "workspaceId": "w", "projectId": "pr", "sprintId": "sp", "taskId": "t"},
                "intent": intent, "expectedRevisions": [
                    {"resourceType": "task", "resourceId": "t", "revision": revision},
                    {"resourceType": "project_workflow", "resourceId": "pr", "revision": workflow_revision}]}

    def post(self, command: dict, op: str | None = None, csrf: bool = True):
        return self.client.post(EXECUTION, headers={**(self.headers if csrf else {}), "Idempotency-Key": op or str(uuid4())}, json=command)

    def snapshot(self):
        with sqlite3.connect(self.database) as db:
            return (db.execute("SELECT workflow_status, completion_percentage, completed, revision, story_id, story_points, owner_id FROM tasks WHERE id='t'").fetchone(),
                    db.execute("SELECT previous_workflow_status, new_workflow_status, previous_percentage, new_percentage, previous_completed, new_completed, actor_id FROM task_execution_events ORDER BY rowid").fetchall(),
                    db.execute("SELECT count(*) FROM workspace_invalidation_outbox").fetchone()[0],
                    db.execute("SELECT count(*) FROM operation_outcomes").fetchone()[0])

    def test_execution_receipt_replay_recovery_and_invariants(self) -> None:
        page = self.client.get(BASE + "/work", params={"collection": "board_tasks"})
        self.assertEqual(page.status_code, 200, page.text)
        item = page.json()["items"][0]
        base = next(c for c in item["controls"] if c["action"] == "task_execution" and c["field"] is None)
        self.assertEqual((base["decision"], base["resourceRevision"], base["workflowRevision"]), ("allowed", 0, 0))
        self.assertEqual(set(base["permittedWorkflowDestinations"]), {"backlog", "review", "done"})
        obj = self.client.get(BASE + "/objects/task/t")
        self.assertEqual(obj.status_code, 200, obj.text)
        self.assertTrue(any(c["action"] == "task_execution" and c["field"] == "completionPercentage" and c["decision"] == "allowed" for c in obj.json()["controls"]))
        command = self.command({"completionPercentage": 45})
        op = str(uuid4())
        self.assertEqual(self.post(command, csrf=False).status_code, 403)
        controller = next(route.endpoint.__self__ for route in self.client.app.routes
                          if getattr(route, "path", "").endswith("/execution-outcomes/{operation_id}"))
        with patch.object(controller._authorization, "evaluate", wraps=controller._authorization.evaluate) as authorize:
            result = self.post(command, op)
        self.assertTrue(any(call.args[1] == "task_execution" and call.kwargs["principal_id"] == "assigned"
                            and call.kwargs["resource_id"] == "t" for call in authorize.call_args_list))
        self.assertEqual(result.status_code, 200, result.text)
        receipt = result.json()
        self.assertEqual((receipt["workflowStatus"], receipt["completionPercentage"], receipt["completed"], receipt["revision"]), ("in_progress", 45, False, 1))
        self.assertEqual(self.post(command, op).json(), receipt)
        self.assertEqual(self.post(self.command({"completionPercentage": 46}), op).status_code, 409)
        digest = "sha256=" + hashlib.sha256(rfc8785.dumps(command)).hexdigest()
        outcome = self.client.get(BASE + "/tasks/t/execution-outcomes/" + op, headers={"X-Operation-Intent-Digest": digest})
        self.assertEqual(outcome.status_code, 200, outcome.text)
        self.assertEqual(outcome.json()["receipt"], receipt)
        self.assertNotEqual(self.client.get(BASE + "/tasks/t/execution-outcomes/" + op, headers={"X-Operation-Intent-Digest": "sha256=" + "0" * 64}).status_code, 200)
        self.assertEqual(self.post(self.command({"completionPercentage": 50}, revision=0)).status_code, 409)
        self.assertEqual(self.post(self.command({"workflowStatus": "done"}, revision=1)).status_code, 422)
        self.assertEqual(self.post(self.command({"completionPercentage": 100}, revision=1)).status_code, 422)
        done = self.post(self.command({"workflowStatus": "done", "completionPercentage": 100}, revision=1))
        self.assertEqual(done.status_code, 200, done.text)
        self.assertEqual((done.json()["workflowStatus"], done.json()["completionPercentage"], done.json()["completed"]), ("done", 100, True))
        self.assertEqual(self.post(self.command({"workflowStatus": "review"}, revision=2)).status_code, 422)
        reopened = self.post(self.command({"workflowStatus": "review", "completionPercentage": 60}, revision=2))
        self.assertEqual(reopened.status_code, 200, reopened.text)
        self.assertEqual((reopened.json()["workflowStatus"], reopened.json()["completionPercentage"], reopened.json()["completed"]), ("review", 60, False))
        state, events, cues, outcomes = self.snapshot()
        self.assertEqual(state, ("review", 60, 0, 3, "s", 3, "assigned"))
        self.assertEqual(events, [("in_progress", "in_progress", 20, 45, 0, 0, "assigned"),
                                  ("in_progress", "done", 45, 100, 0, 1, "assigned"),
                                  ("done", "review", 100, 60, 1, 0, "assigned")])
        self.assertEqual((cues, outcomes), (3, 3))

    def test_current_authority_rules_sprint_and_atomicity(self) -> None:
        before = self.snapshot()
        for actor in ("other", "owner"):
            self.login(actor)
            obj = self.client.get(BASE + "/objects/task/t")
            self.assertEqual(obj.status_code, 200, obj.text)
            self.assertFalse(any(c["action"] == "task_execution" and c["decision"] == "allowed" for c in obj.json()["controls"]))
            self.assertEqual(self.post(self.command({"completionPercentage": 30})).status_code, 403)
        self.login("manager")
        self.assertEqual(self.post(self.command({"workflowStatus": "review"}, workflow_revision=1)).status_code, 409)
        with sqlite3.connect(self.database) as db:
            db.execute("UPDATE project_workflow_rules SET transitions=?, revision=1 WHERE project_id='pr'", (json.dumps([]),))
        self.assertEqual(self.post(self.command({"workflowStatus": "review"}, workflow_revision=1)).status_code, 422)
        with sqlite3.connect(self.database) as db:
            db.execute("UPDATE sprints SET start_date='2099-01-01', end_date='2099-01-14' WHERE id='sp'")
        self.assertNotEqual(self.post(self.command({"completionPercentage": 30}, workflow_revision=1)).status_code, 200)
        with sqlite3.connect(self.database) as db:
            db.execute("UPDATE sprints SET state='active', start_date='2020-01-01', end_date='2020-01-14' WHERE id='sp'")
            db.execute("UPDATE sprint_tasks SET removed_at_utc='2020-01-03T00:00:00+00:00' WHERE task_id='t'")
        self.assertNotEqual(self.post(self.command({"completionPercentage": 30}, workflow_revision=1)).status_code, 200)
        with sqlite3.connect(self.database) as db:
            db.execute("UPDATE sprint_tasks SET removed_at_utc=NULL WHERE task_id='t'")
            db.execute("CREATE TRIGGER uc89_fail_event BEFORE INSERT ON task_execution_events BEGIN SELECT RAISE(ABORT, 'test failure'); END")
        self.assertEqual(self.post(self.command({"completionPercentage": 30}, workflow_revision=1)).status_code, 500)
        self.assertEqual(self.snapshot(), before)
        with sqlite3.connect(self.database) as db:
            db.execute("DROP TRIGGER uc89_fail_event")
        result = self.post(self.command({"completionPercentage": 30}, workflow_revision=1))
        self.assertEqual(result.status_code, 200, result.text)
        with sqlite3.connect(self.database) as db:
            db.execute("UPDATE sprints SET state='completed' WHERE id='sp'")
        self.assertIn(self.post(self.command({"completionPercentage": 35}, revision=1, workflow_revision=1)).status_code, (403, 409))

    def test_each_required_execution_effect_rolls_back_and_commit_survives_restart(self) -> None:
        before = self.snapshot()
        for operation, table in (("UPDATE", "tasks"), ("INSERT", "task_execution_events"),
                                 ("INSERT", "workspace_invalidation_outbox"), ("INSERT", "operation_outcomes")):
            with self.subTest(table=table):
                with sqlite3.connect(self.database) as db:
                    db.execute(f"CREATE TRIGGER va002_fail BEFORE {operation} ON {table} "
                               "BEGIN SELECT RAISE(ABORT, 'required effect failed'); END")
                try:
                    self.assertEqual(self.post(self.command({"completionPercentage": 45})).status_code, 500)
                    self.assertEqual(self.snapshot(), before)
                finally:
                    with sqlite3.connect(self.database) as db:
                        db.execute("DROP TRIGGER va002_fail")
        result = self.post(self.command({"completionPercentage": 45}))
        self.assertEqual(result.status_code, 200, result.text)
        committed = self.snapshot()
        self.assertEqual((len(committed[1]), committed[2], committed[3]), (1, 1, 1))
        code = '''import json, sqlite3, sys
from fastapi.testclient import TestClient
from backend.app import create_app
with TestClient(create_app()):
    with sqlite3.connect(sys.argv[1]) as db:
        state = db.execute("SELECT workflow_status, completion_percentage, completed, revision, story_id, story_points, owner_id FROM tasks WHERE id='t'").fetchone()
        events = db.execute("SELECT previous_workflow_status, new_workflow_status, previous_percentage, new_percentage, previous_completed, new_completed, actor_id FROM task_execution_events ORDER BY rowid").fetchall()
        cues = db.execute("SELECT count(*) FROM workspace_invalidation_outbox").fetchone()[0]
        outcomes = db.execute("SELECT count(*) FROM operation_outcomes").fetchone()[0]
        print(json.dumps([state, events, cues, outcomes]))
'''
        restarted = subprocess.run([sys.executable, "-c", code, str(self.database)], check=True,
                                   capture_output=True, text=True, timeout=30)
        self.assertEqual(json.loads(restarted.stdout), json.loads(json.dumps(committed)))

    def test_shared_reads_and_current_scoped_authority(self) -> None:
        with sqlite3.connect(self.database) as db:
            db.execute("INSERT INTO tasks VALUES ('t2', 's', 'T-2', 'Other Task', '', '', 2, 'backlog', 0, 0, 'other', 0, 0, NULL, 0)")
            db.execute("INSERT INTO sprint_tasks VALUES ('sp', 't2', 's', '2020-01-01T00:00:00+00:00', NULL, 0)")
            verifier = db.execute("SELECT password_hash FROM accounts WHERE id='assigned'").fetchone()[0]
            for actor, role, capabilities in (("nonparticipant", "contributor", CAPS),
                                               ("admin", "workspace_administrator", ["workspace_discover", "administration_choices_read"])):
                db.execute("INSERT INTO accounts VALUES (?, ?, ?, ?, 1, 0)", (actor, actor.title(), actor + "@example.test", verifier))
                db.execute("INSERT INTO workspace_memberships VALUES ('w', ?, 1, 40)", (actor,))
                db.execute("INSERT INTO roles VALUES (?, 'w', ?, ?, 'workspace', 'w', ?, 0)",
                           (actor + "-role", actor, role, json.dumps(capabilities)))
                db.execute("INSERT INTO role_bindings VALUES ('w', ?, 'account', ?, 'workspace', 'w')", (actor + "-role", actor))
                if actor == "admin":
                    db.execute("INSERT INTO team_memberships VALUES ('w', 'team', 'admin')")
        path = BASE + "/work"
        def board():
            return self.client.get(path, params={"collection": "board_tasks"})
        assigned = board()
        self.assertEqual(assigned.status_code, 200, assigned.text)
        self.assertEqual({item["id"] for item in assigned.json()["items"]}, {"t", "t2"})
        self.login("other")
        other = board()
        self.assertEqual(other.status_code, 200, other.text)
        self.assertEqual({item["id"] for item in other.json()["items"]}, {"t", "t2"})
        other_task = next(item for item in other.json()["items"] if item["id"] == "t")
        self.assertTrue(any(control["action"] == "task_execution" and control["decision"] == "denied"
                            for control in other_task["controls"]))
        before = self.snapshot()
        with sqlite3.connect(self.database) as db:
            audit_before = db.execute("SELECT count(*) FROM security_audit_events").fetchone()[0]
        self.assertEqual(self.post(self.command({"completionPercentage": 45})).status_code, 403)
        for actor in ("nonparticipant", "admin"):
            self.login(actor)
            response = board()
            self.assertIn(response.status_code, (403, 404))
            self.assertNotIn("Delivery Task", response.text)
            self.assertIn(self.post(self.command({"completionPercentage": 45})).status_code, (403, 404))
        self.assertEqual(self.snapshot(), before)

        self.login("assigned")
        self.assertEqual(board().status_code, 200)
        self.assertEqual(self.client.get("/api/workspaces/unknown/projects/pr/sprints/sp/work",
                                         params={"collection": "board_tasks"}).status_code, 401)
        with sqlite3.connect(self.database) as db:
            db.execute("UPDATE roles SET capability_ids=? WHERE id='assigned-role'",
                       (json.dumps([cap for cap in CAPS if cap != "task_execution"]),))
        self.assertEqual(self.post(self.command({"completionPercentage": 45})).status_code, 403)
        with sqlite3.connect(self.database) as db:
            db.execute("UPDATE roles SET capability_ids=? WHERE id='assigned-role'", (json.dumps(CAPS),))
        self.assertEqual(self.post(self.command({"completionPercentage": 45}, revision=1)).status_code, 409)
        with sqlite3.connect(self.database) as db:
            db.execute("INSERT INTO security_policies VALUES ('deny', 'w', 'workspace', 'w', ?, 0)",
                       (json.dumps({"deniedCapabilities": ["task_execution"]}),))
        self.assertEqual(board().status_code, 200)
        self.assertEqual(self.post(self.command({"completionPercentage": 45})).status_code, 403)
        with sqlite3.connect(self.database) as db:
            db.execute("UPDATE security_policies SET settings='{\"unknown\":true}' WHERE id='deny'")
        unavailable = board()
        self.assertEqual(unavailable.status_code, 503)
        self.assertNotIn("Delivery Task", unavailable.text)
        self.assertEqual(self.post(self.command({"completionPercentage": 45})).status_code, 503)
        with sqlite3.connect(self.database) as db:
            db.execute("DELETE FROM security_policies WHERE id='deny'")
            db.execute("DELETE FROM team_memberships WHERE team_id='team' AND account_id='assigned'")
        self.assertIn(board().status_code, (403, 404))
        self.assertIn(self.post(self.command({"completionPercentage": 45})).status_code, (403, 404))
        self.assertEqual(self.snapshot(), before)
        with sqlite3.connect(self.database) as db:
            db.execute("INSERT INTO team_memberships VALUES ('w', 'team', 'assigned')")
            db.execute("DELETE FROM project_team_associations WHERE project_id='pr'")
        unavailable_relationship = self.client.get("/api/workspaces/w/discovery?projectId=pr")
        self.assertEqual(unavailable_relationship.status_code, 200)
        self.assertEqual(unavailable_relationship.json()["outcome"], "unavailable")
        self.assertNotIn("Delivery Task", unavailable_relationship.text)
        self.assertEqual(self.post(self.command({"completionPercentage": 45})).status_code, 503)
        with sqlite3.connect(self.database) as db:
            db.execute("INSERT INTO project_team_associations VALUES ('pr', 'w', 'team')")
            # Simulate inconsistent legacy facts after startup; ordinary writes
            # prevent this state with a database trigger.
            db.execute("DROP TRIGGER role_bindings_single_role_insert")
            db.execute("INSERT INTO roles VALUES ('conflict', 'w', 'Conflict', 'viewer', 'workspace', 'w', ?, 0)",
                       (json.dumps(CAPS),))
            db.execute("INSERT INTO role_bindings VALUES ('w', 'conflict', 'account', 'assigned', 'workspace', 'w')")
        conflicting = board()
        self.assertEqual(conflicting.status_code, 503)
        self.assertNotIn("Delivery Task", conflicting.text)
        self.assertEqual(self.post(self.command({"completionPercentage": 45})).status_code, 503)
        self.assertEqual(self.snapshot(), before)
        with sqlite3.connect(self.database) as db:
            self.assertEqual(db.execute("SELECT count(*) FROM security_audit_events").fetchone()[0], audit_before)

    def test_concurrent_same_revision_commits_once_and_recovers_original_receipt(self) -> None:
        with TestClient(self.client.app, base_url="https://testserver", raise_server_exceptions=False) as second:
            signed_in = second.post("/api/session/sign-in", headers={"Origin": "https://testserver"},
                                    json={"email": "assigned@example.test", "password": PASSWORD, "attemptId": "parallel"})
            self.assertEqual(signed_in.status_code, 200, signed_in.text)
            csrf = signed_in.headers["X-CSRF-Token"]
            commands = [self.command({"completionPercentage": value}) for value in (40, 60)]
            operation_ids = [str(uuid4()), str(uuid4())]
            barrier = threading.Barrier(2)
            def send(index):
                barrier.wait(timeout=10)
                client = self.client if index == 0 else second
                token = self.headers["X-CSRF-Token"] if index == 0 else csrf
                return client.post(EXECUTION, headers={"X-CSRF-Token": token, "Idempotency-Key": operation_ids[index]},
                                   json=commands[index])
            with ThreadPoolExecutor(max_workers=2) as pool:
                results = list(pool.map(send, (0, 1)))
            winners = [i for i, result in enumerate(results) if result.status_code == 200]
            self.assertEqual(len(winners), 1, [result.status_code for result in results])
            winner = winners[0]
            state = self.snapshot()
            self.assertEqual((state[0][1], state[0][3]), (commands[winner]["intent"]["completionPercentage"], 1))
            self.assertEqual((len(state[1]), state[2], state[3]), (1, 1, 1))
            self.assertEqual(self.post(commands[winner], operation_ids[winner]).json(), results[winner].json())
            changed = self.command({"completionPercentage": 75})
            self.assertEqual(self.post(changed, operation_ids[winner]).status_code, 409)
            duplicate = self.command({"completionPercentage": 75})
            duplicate["expectedRevisions"].append(duplicate["expectedRevisions"][0])
            self.assertEqual(self.post(duplicate).status_code, 422)
            digest = "sha256=" + hashlib.sha256(rfc8785.dumps(commands[winner])).hexdigest()
            outcome = self.client.get(BASE + "/tasks/t/execution-outcomes/" + operation_ids[winner],
                                      headers={"X-Operation-Intent-Digest": digest})
            self.assertEqual(outcome.status_code, 200, outcome.text)
            self.assertEqual(outcome.json()["receipt"], results[winner].json())
            self.assertNotEqual(self.client.get(BASE + "/tasks/t/execution-outcomes/" + str(uuid4()),
                                               headers={"X-Operation-Intent-Digest": digest}).status_code, 200)
            self.login("other")
            self.assertNotEqual(self.client.get(BASE + "/tasks/t/execution-outcomes/" + operation_ids[winner],
                                               headers={"X-Operation-Intent-Digest": digest}).status_code, 200)
            self.assertEqual(self.snapshot(), state)

    def test_recoverable_digest_preserves_array_order_and_omitted_fields(self) -> None:
        omitted = self.command({"workflowStatus": "review"})
        explicit_null = self.command({"workflowStatus": "review", "completionPercentage": None})
        reordered = self.command({"workflowStatus": "review"})
        reordered["expectedRevisions"].reverse()
        digests = [_parse_envelope(value)[1] for value in (omitted, explicit_null, reordered)]
        self.assertEqual(digests, ["sha256=" + hashlib.sha256(rfc8785.dumps(value)).hexdigest()
                                   for value in (omitted, explicit_null, reordered)])
        self.assertEqual(len(set(digests)), 3)
        same = {key: omitted[key] for key in reversed(omitted)}
        self.assertEqual(_parse_envelope(same)[1], digests[0])


if __name__ == "__main__":
    unittest.main()
