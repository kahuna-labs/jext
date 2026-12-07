"""The account deactivation journey against the actual ASGI application and SQLite.

Install backend/requirements.txt and tests/requirements.txt, use the supported
SQLite version, then run: python -m unittest discover -s tests -p test_account_deactivation.py

UC-3 actor and starting state: a signed-in WorkspaceAdministrator in w1, an
active target at revision 4, and an account outside that workspace.
Evidence by flow step:
1. The browser test selects a scoped account, observes denied/allowed controls,
   and cancels or confirms the account-specific action.
2. It captures the workspace/account path, session cookie, CSRF and revision.
3. The retrieval controller receives the admitted actor and scope. Choices
   and an authority change check disclosure and current action decisions.
4. Browser and HTTP checks cover revalidation, identity, audit and session loss;
   the rollback test checks that a required effect failure commits nothing.
"""

import base64
import json
import os
import socket
import sqlite3
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path
from unittest.mock import patch

from argon2 import PasswordHasher
from fastapi.testclient import TestClient
from playwright.sync_api import expect, sync_playwright

from backend.app import create_app
from backend.config.runtime_contracts import SQLITE_MIGRATION_CHECKSUMS


ROOT = Path(__file__).resolve().parents[1]
ORIGIN = "https://jext.test"
PASSWORD = "sample-password"


class AccountDeactivationIntegration(unittest.TestCase):
    def setUp(self):
        self.directory = tempfile.TemporaryDirectory(prefix="jext-uc3-")
        self.addCleanup(self.directory.cleanup)
        self.database = Path(self.directory.name) / "workspace.sqlite3"
        with sqlite3.connect(self.database) as db:
            for name in ("sqlite_schema.sql", "sqlite_project_workflow_rules_schema.sql"):
                db.executescript((ROOT / "backend" / "persistence" / name).read_text())
            db.executemany("INSERT INTO schema_migrations VALUES (?, ?)", SQLITE_MIGRATION_CHECKSUMS.items())
            db.executemany("INSERT INTO workspaces VALUES (?, ?, 40, 0)", [("w1", "First"), ("w2", "Second")])
            password_hash = PasswordHasher().hash(PASSWORD)
            db.executemany(
                "INSERT INTO accounts VALUES (?, ?, ?, ?, 1, ?)",
                [("admin", "Admin", "admin@example.test", password_hash, 0),
                 ("target", "Target", "target@example.test", password_hash, 4),
                 ("outsider", "Outsider", "outsider@example.test", password_hash, 0)],
            )
            db.executemany("INSERT INTO workspace_memberships VALUES (?, ?, 1, NULL)",
                           [("w1", "admin"), ("w1", "target"), ("w2", "target"), ("w2", "outsider")])
            capabilities = json.dumps(["workspace_discover", "administration_choices_read", "workspace_account_read", "account_deactivate"])
            db.execute("INSERT INTO roles VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
                       ("role", "w1", "Admin", "workspace_administrator", "workspace", "w1", capabilities, 0))
            db.execute("INSERT INTO role_bindings VALUES (?, ?, ?, ?, ?, ?)",
                       ("w1", "role", "account", "admin", "workspace", "w1"))
        self.env = {
            "JEXT_DATABASE_PATH": str(self.database),
            "JEXT_TRUSTED_ORIGINS": ORIGIN,
            "JEXT_SESSION_COOKIE_NAME": "jext_session",
            "JEXT_SESSION_CSRF_SECRET": base64.urlsafe_b64encode(b"x" * 32).rstrip(b"=").decode(),
            "JEXT_SESSION_LIFETIME_SECONDS": "3600",
            "JEXT_RECOVERY_LIFETIME_SECONDS": "3600",
            "JEXT_ALLOCATION_CHOICES_PATH": "/api/workspaces/{workspace_id}/allocation-choices",
        }
        with patch.dict(os.environ, self.env):
            app = create_app()
        self.admin = TestClient(app, base_url=ORIGIN, raise_server_exceptions=False)
        self.target = TestClient(app, base_url=ORIGIN, raise_server_exceptions=False)
        self.admin.__enter__()
        self.addCleanup(self.admin.__exit__, None, None, None)
        self.target.__enter__()
        self.addCleanup(self.target.__exit__, None, None, None)
        self.admin_csrf = self.sign_in(self.admin, "admin")
        self.target_csrf = self.sign_in(self.target, "target")

    def sign_in(self, client, account):
        response = client.post("/api/session/sign-in", headers={"Origin": ORIGIN},
                               json={"email": f"{account}@example.test", "password": PASSWORD, "attemptId": f"{account}-attempt"})
        self.assertEqual(response.status_code, 200, response.text)
        return response.headers["X-CSRF-Token"]

    def choices(self):
        return self.admin.get("/api/workspaces/w1/administration/choices")

    def deactivate(self, account="target", revision=4, csrf=None):
        return self.admin.post(f"/api/workspaces/w1/administration/accounts/{account}/deactivation",
                               headers={"X-CSRF-Token": self.admin_csrf if csrf is None else csrf},
                               json={"revision": revision})

    def rows(self, query, parameters=()):
        with sqlite3.connect(self.database) as db:
            return db.execute(query, parameters).fetchall()

    def test_choices_commit_audit_cues_and_session_denial(self):
        discovery = self.admin.get("/api/workspaces/w1/discovery")
        self.assertEqual(discovery.status_code, 200, discovery.text)
        administration = next(row for row in discovery.json()["perspectives"] if row["perspective"] == "Administration")
        self.assertEqual((administration["decision"], administration["posture"]), ("allowed", "FULL_ACCESS"))
        choices_controller = next(route.endpoint.__self__ for route in self.admin.app.routes
                                  if getattr(route, "path", None) == "/api/workspaces/{workspace_id}/administration/choices")
        content = choices_controller._authorized_content
        with patch.object(content, "readAdministrationChoices", wraps=content.readAdministrationChoices) as read_choices:
            choices = self.choices()
        self.assertEqual(read_choices.await_count, 1)
        choice_context = read_choices.await_args.args[0]
        self.assertEqual((choice_context.account_id, choice_context.workspace_id), ("admin", "w1"))
        self.assertEqual(choices.status_code, 200, choices.text)
        accounts = {row["accountId"]: row for row in choices.json()["accounts"]}
        self.assertEqual(set(accounts), {"admin", "target"})
        self.assertEqual(accounts["target"]["revision"], 4)
        decision = accounts["target"]["deactivationDecision"]
        self.assertEqual((decision["actorId"], decision["workspaceId"], decision["resourceId"],
                          decision["action"], decision["resourceRevision"], decision["decision"]),
                         ("admin", "w1", "target", "account_deactivate", 4, "allowed"))
        self.assertEqual(self.target.get("/api/session", headers={"Origin": ORIGIN}).status_code, 200)
        controller = next(route.endpoint.__self__ for route in self.admin.app.routes
                          if getattr(route, "path", None) ==
                          "/api/workspaces/{workspace_id}/administration/accounts/{account_id}/deactivation")
        with patch.object(controller._authorization, "evaluate", wraps=controller._authorization.evaluate) as authorize:
            result = self.deactivate()
        authorization = authorize.call_args
        self.assertEqual(authorization.args[1], "account_deactivate")
        self.assertEqual((authorization.kwargs["principal_id"], authorization.kwargs["resource_kind"],
                          authorization.kwargs["resource_id"]), ("admin", "account", "target"))
        self.assertEqual(result.status_code, 200, result.text)
        self.assertEqual(result.json(), {"accountId": "target", "active": False, "revision": 5})
        self.assertEqual(self.rows("SELECT id, username, active, revision FROM accounts WHERE id='target'"),
                         [("target", "Target", 0, 5)])
        self.assertEqual(len(self.rows("SELECT * FROM workspace_memberships WHERE account_id='target'")), 2)
        audit = self.rows("SELECT actor_id, action, resource, scope, result, changed_values FROM security_audit_events")
        self.assertEqual(len(audit), 1)
        self.assertEqual(audit[0][:3], ("admin", "account_deactivate", "account"))
        self.assertEqual(json.loads(audit[0][3]), {"workspaceId": "w1", "accountId": "target"})
        self.assertEqual(audit[0][4], "success")
        self.assertEqual(json.loads(audit[0][5]), {"active": False, "revision": 5})
        cues = self.rows("SELECT workspace_id, kind FROM workspace_invalidation_outbox ORDER BY workspace_id, kind")
        self.assertEqual(cues, [("w1", "administration.account.changed"), ("w1", "administration.audit.changed"),
                                ("w1", "administration.workspace.changed"), ("w2", "administration.account.changed"),
                                ("w2", "administration.workspace.changed")])
        refreshed = self.choices()
        self.assertEqual(refreshed.status_code, 200, refreshed.text)
        target = next(row for row in refreshed.json()["accounts"] if row["accountId"] == "target")
        self.assertEqual((target["revision"], target["deactivationDecision"]["decision"]), (5, "denied"))
        self.assertEqual(self.target.get("/api/session", headers={"Origin": ORIGIN}).status_code, 401)
        self.assertEqual(self.target.get("/api/workspaces/w1/administration/choices").status_code, 401)
        sign_in = self.target.post("/api/session/sign-in", headers={"Origin": ORIGIN},
                                   json={"email": "target@example.test", "password": PASSWORD, "attemptId": "retry"})
        self.assertEqual(sign_in.status_code, 401)

    def test_current_authority_revision_and_csrf_are_enforced(self):
        self.assertEqual(self.choices().status_code, 200)
        self.assertEqual(self.deactivate(csrf="wrong").status_code, 403)
        self.assertEqual(self.deactivate(revision=3).status_code, 409)
        with sqlite3.connect(self.database) as db:
            db.execute("UPDATE roles SET capability_ids=? WHERE id='role'",
                       (json.dumps(["administration_choices_read", "workspace_account_read"]),))
        choices = self.choices()
        self.assertEqual(choices.status_code, 200, choices.text)
        target = next(row for row in choices.json()["accounts"] if row["accountId"] == "target")
        self.assertEqual(target["deactivationDecision"]["decision"], "denied")
        self.assertEqual(self.deactivate().status_code, 403)
        self.assertEqual(self.rows("SELECT active, revision FROM accounts WHERE id='target'"), [(1, 4)])
        self.assertEqual(self.rows("SELECT * FROM security_audit_events"), [])
        self.assertEqual(self.rows("SELECT * FROM workspace_invalidation_outbox"), [])

    def test_discovery_requires_account_disclosure(self):
        with sqlite3.connect(self.database) as db:
            db.execute("UPDATE roles SET capability_ids=? WHERE id='role'",
                       (json.dumps(["administration_choices_read", "account_deactivate"]),))
        choices = self.choices()
        self.assertEqual(choices.status_code, 200, choices.text)
        self.assertEqual(choices.json()["accounts"], [])
        response = self.deactivate(account="outsider", revision=0)
        self.assertIn(response.status_code, (403, 404, 503), response.text)
        self.assertEqual(self.rows("SELECT active, revision FROM accounts WHERE id='outsider'"), [(1, 0)])

    def test_failed_required_cue_rolls_back_account_and_audit(self):
        with sqlite3.connect(self.database) as db:
            db.execute("CREATE TRIGGER reject_uc3_cue BEFORE INSERT ON workspace_invalidation_outbox "
                       "BEGIN SELECT RAISE(ABORT, 'cue unavailable'); END")
        response = self.deactivate()
        self.assertEqual(response.status_code, 500, response.text)
        self.assertEqual(self.rows("SELECT active, revision FROM accounts WHERE id='target'"), [(1, 4)])
        self.assertEqual(self.rows("SELECT * FROM security_audit_events"), [])
        self.assertEqual(self.rows("SELECT * FROM workspace_invalidation_outbox"), [])
        self.assertEqual(self.target.get("/api/session", headers={"Origin": ORIGIN}).status_code, 200)

    def test_browser_selection_decisions_confirmation_and_deactivation(self):
        def free_port():
            with socket.socket() as listener:
                listener.bind(("127.0.0.1", 0))
                return listener.getsockname()[1]

        api_port, web_port = free_port(), free_port()
        while api_port == web_port:
            web_port = free_port()
        directory = Path(self.directory.name)
        origin = f"https://127.0.0.1:{web_port}"
        key, cert = directory / "key.pem", directory / "cert.pem"
        subprocess.run(["openssl", "req", "-x509", "-newkey", "rsa:2048", "-nodes", "-days", "1",
                        "-subj", "/CN=localhost", "-keyout", str(key), "-out", str(cert)],
                       check=True, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=20)
        config = directory / "vite.config.mjs"
        config.write_text(f'''import fs from 'node:fs';
export default {{ root: {json.dumps(str(ROOT))}, server: {{ host: '127.0.0.1', port: {web_port}, strictPort: true,
  https: {{ key: fs.readFileSync({json.dumps(str(key))}), cert: fs.readFileSync({json.dumps(str(cert))}) }},
  proxy: {{ '/api': {{ target: 'http://127.0.0.1:{api_port}',
    configure: proxy => proxy.on('proxyReq', req => req.setHeader('x-forwarded-proto', 'https')) }} }} }} }};''')
        env = dict(os.environ, **self.env)
        env.update(JEXT_TRUSTED_ORIGINS=origin, PYTHONDONTWRITEBYTECODE="1")
        processes = []
        with (directory / "servers.log").open("w+") as log:
            try:
                processes.append(subprocess.Popen(
                    [sys.executable, "-m", "uvicorn", "backend.app:create_app", "--factory", "--host", "127.0.0.1",
                     "--port", str(api_port), "--proxy-headers", "--forwarded-allow-ips", "127.0.0.1"],
                    cwd=ROOT, env=env, stdout=log, stderr=subprocess.STDOUT))
                processes.append(subprocess.Popen([str(ROOT / "node_modules/.bin/vite"), "--config", str(config)],
                                                  cwd=ROOT, env=env, stdout=log, stderr=subprocess.STDOUT))
                for port in (api_port, web_port):
                    deadline = time.monotonic() + 30
                    while True:
                        if any(process.poll() is not None for process in processes):
                            raise RuntimeError("Browser test server exited")
                        try:
                            with socket.create_connection(("127.0.0.1", port), timeout=0.2):
                                break
                        except OSError:
                            if time.monotonic() >= deadline:
                                raise RuntimeError("Browser test server did not start")
                            time.sleep(0.1)

                allowed_caps = ["workspace_discover", "administration_choices_read", "workspace_account_read", "account_deactivate"]
                def set_caps(caps):
                    with sqlite3.connect(self.database) as db:
                        db.execute("UPDATE roles SET capability_ids=? WHERE id='role'", (json.dumps(caps),))

                set_caps(allowed_caps[:-1])
                with sync_playwright() as driver:
                    browser = driver.chromium.launch(headless=True, args=["--no-sandbox", "--disable-dev-shm-usage"])
                    try:
                        page = browser.new_page(ignore_https_errors=True, viewport={"width": 1400, "height": 900})
                        page.set_default_timeout(12000)
                        writes = []
                        page.on("request", lambda request: writes.append(request)
                                if request.method == "POST" and request.url.endswith("/deactivation") else None)
                        page.goto(origin, wait_until="domcontentloaded")
                        page.get_by_label("Email").first.fill("admin@example.test")
                        page.locator('input[autocomplete="current-password"]').fill(PASSWORD)
                        with page.expect_response(lambda response: response.url.endswith("/api/session/sign-in")) as login:
                            page.get_by_role("button", name="Sign in", exact=True).click()
                        self.assertEqual(login.value.status, 200)
                        identity = login.value.json()
                        self.assertEqual(identity["accountId"], "admin")
                        self.assertEqual(self.rows("SELECT account_id FROM account_sessions WHERE id=?", (identity["sessionId"],)), [("admin",)])
                        csrf = login.value.headers["x-csrf-token"]
                        page.get_by_label("Workspace", exact=True).click()
                        page.get_by_role("option", name="First", exact=True).click()
                        with page.expect_response(lambda response: response.url.endswith("/api/workspaces/w1/administration/choices")) as choices:
                            page.get_by_role("button", name="Administration", exact=True).click()
                        accounts = {row["accountId"]: row for row in choices.value.json()["accounts"]}
                        self.assertEqual(set(accounts), {"admin", "target"})
                        self.assertEqual(accounts["target"]["deactivationDecision"]["decision"], "denied")
                        page.get_by_role("list", name="Account choices").get_by_text("Target", exact=True).click()
                        page.get_by_role("button", name="Account actions").click()
                        expect(page.get_by_role("menuitem", name="Deactivate", exact=True)).to_have_count(0)
                        self.assertEqual(writes, [])
                        page.keyboard.press("Escape")

                        set_caps(allowed_caps)
                        with page.expect_response(lambda response: response.url.endswith("/api/workspaces/w1/administration/choices")) as choices:
                            page.get_by_role("button", name="Refresh accounts").click()
                        target = next(row for row in choices.value.json()["accounts"] if row["accountId"] == "target")
                        decision = target["deactivationDecision"]
                        self.assertEqual((target["revision"], decision["actorId"], decision["workspaceId"],
                                          decision["resourceId"], decision["action"], decision["decision"]),
                                         (4, "admin", "w1", "target", "account_deactivate", "allowed"))
                        page.get_by_role("button", name="Account actions").click()
                        page.get_by_role("menuitem", name="Deactivate", exact=True).click()
                        dialog = page.get_by_role("dialog")
                        expect(dialog).to_contain_text("Target")
                        dialog.get_by_role("button", name="Cancel").click()
                        self.assertEqual(writes, [])
                        self.assertEqual(self.rows("SELECT active, revision FROM accounts WHERE id='target'"), [(1, 4)])
                        self.assertEqual(self.rows("SELECT * FROM security_audit_events"), [])

                        page.get_by_role("button", name="Account actions").click()
                        page.get_by_role("menuitem", name="Deactivate", exact=True).click()
                        set_caps(allowed_caps[:-1])
                        with page.expect_response(lambda response: response.url.endswith("/deactivation")) as rejected:
                            dialog.get_by_role("button", name="Deactivate", exact=True).click()
                        self.assertEqual(rejected.value.status, 403)
                        page.get_by_text("Deactivation was denied.").wait_for()
                        self.assertEqual(self.rows("SELECT active, revision FROM accounts WHERE id='target'"), [(1, 4)])
                        self.assertEqual(self.rows("SELECT * FROM security_audit_events"), [])

                        set_caps(allowed_caps)
                        page.get_by_role("button", name="Refresh accounts").click()
                        page.get_by_role("button", name="Account actions").click()
                        page.get_by_role("menuitem", name="Deactivate", exact=True).click()
                        with page.expect_response(lambda response: response.url.endswith("/deactivation")) as confirmed:
                            dialog.get_by_role("button", name="Deactivate", exact=True).click()
                        self.assertEqual(confirmed.value.status, 200)
                        self.assertEqual(confirmed.value.json(), {"accountId": "target", "active": False, "revision": 5})
                        request = confirmed.value.request
                        self.assertTrue(request.url.endswith("/api/workspaces/w1/administration/accounts/target/deactivation"))
                        self.assertEqual(request.post_data_json, {"revision": 4})
                        self.assertEqual(request.headers["x-csrf-token"], csrf)
                        self.assertIn("jext_session=", request.all_headers()["cookie"])
                        page.get_by_text("Deactivation confirmed.", exact=True).wait_for()
                        self.assertEqual(self.rows("SELECT id, active, revision FROM accounts WHERE id='target'"), [("target", 0, 5)])
                        self.assertEqual(self.rows("SELECT actor_id, action, result FROM security_audit_events"),
                                         [("admin", "account_deactivate", "success")])
                        self.assertEqual(self.target.get("/api/session", headers={"Origin": ORIGIN}).status_code, 401)
                    finally:
                        browser.close()
            finally:
                for process in reversed(processes):
                    process.terminate()
                for process in reversed(processes):
                    try:
                        process.wait(timeout=5)
                    except subprocess.TimeoutExpired:
                        process.kill()
                        process.wait(timeout=5)


if __name__ == "__main__":
    unittest.main()
