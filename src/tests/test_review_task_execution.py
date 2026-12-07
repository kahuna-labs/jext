"""The shipped review database supports its advertised Task execution journey."""

import os
from pathlib import Path
import sqlite3
import tempfile
import unittest
from unittest.mock import patch
from uuid import uuid4

from fastapi.testclient import TestClient

from backend.app import create_app
from scripts.seed_review import create_review_database
from test_uc89_task_execution import environment


class ReviewTaskExecutionTest(unittest.TestCase):
    def test_assigned_contributor_can_progress_review_task(self):
        with tempfile.TemporaryDirectory(prefix="jext-review-execution-") as directory:
            database = Path(directory) / "review.sqlite3"
            password = "review fixture password"
            create_review_database(database, password)
            with patch.dict(os.environ, environment(database)):
                app = create_app()
            base = "/api/workspaces/harbor/projects/tracking/sprints/release-02"
            with TestClient(app, base_url="https://testserver") as client:
                login = client.post("/api/session/sign-in", headers={"Origin": "https://testserver"},
                                    json={"email": "contributor@example.test", "password": password,
                                          "attemptId": str(uuid4())})
                self.assertEqual(login.status_code, 200, login.text)
                page = client.get(base + "/work", params={"collection": "board_tasks"})
                self.assertEqual(page.status_code, 200, page.text)
                item = next(item for item in page.json()["items"] if item["id"] == "timeline-ui")
                control = next(value for value in item["controls"]
                               if value["action"] == "task_execution" and value["field"] is None)
                self.assertEqual(control["decision"], "allowed")
                self.assertIn("review", control["permittedWorkflowDestinations"])
                command = {"version": 1, "operationKind": "task.execution",
                           "scope": {"actorId": "contributor", "workspaceId": "harbor", "projectId": "tracking",
                                     "sprintId": "release-02", "taskId": "timeline-ui"},
                           "intent": {"workflowStatus": "review"},
                           "expectedRevisions": [{"resourceType": "task", "resourceId": "timeline-ui",
                                                  "revision": item["revision"]},
                                                 {"resourceType": "project_workflow", "resourceId": "tracking",
                                                  "revision": control["workflowRevision"]}]}
                result = client.post(base + "/tasks/timeline-ui/execution", json=command,
                                     headers={"X-CSRF-Token": login.headers["X-CSRF-Token"],
                                              "Idempotency-Key": str(uuid4())})
                self.assertEqual(result.status_code, 200, result.text)
                self.assertEqual((result.json()["workflowStatus"], result.json()["completionPercentage"]),
                                 ("review", 45))
                with sqlite3.connect(database) as db:
                    self.assertEqual(db.execute("SELECT workflow_status, completion_percentage, completed FROM tasks "
                                                "WHERE id='timeline-ui'").fetchone(), ("review", 45, 0))


if __name__ == "__main__":
    unittest.main()
