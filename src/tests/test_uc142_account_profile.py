"""UC-142: own-profile HTTP and browser integration against SQLite.

The signed-in account holder opens Account, reads the session-scoped profile,
and saves a username through the profile endpoint. The browser checks the
read-only email, submitted revision and CSRF evidence; the server checks the
identity, read/edit decisions and scoped retrieval, including stale, invalid,
revoked and failed writes without changing the account's identity or email.

Run with the documented Python/frontend dependencies and SQLite >= 3.51.3:
python -m unittest discover -s tests -p 'test_uc142_account_profile.py'
"""
import base64
import json
import os
from pathlib import Path
import socket
import sqlite3
import subprocess
import sys
import tempfile
import time
import unittest
from unittest.mock import patch

from argon2 import PasswordHasher
from fastapi.testclient import TestClient
from playwright.sync_api import expect, sync_playwright

from backend.app import create_app
from backend.config.runtime_contracts import SQLITE_MIGRATION_CHECKSUMS


ROOT = Path(__file__).resolve().parents[1]
ORIGIN = "https://jext.test"
PASSWORD = "profile test password"


def free_port():
    with socket.socket() as listener:
        listener.bind(("127.0.0.1", 0))
        return listener.getsockname()[1]


def await_port(port, process):
    deadline = time.monotonic() + 30
    while time.monotonic() < deadline:
        if process.poll() is not None:
            raise RuntimeError(f"Server exited with {process.returncode}")
        try:
            with socket.create_connection(("127.0.0.1", port), timeout=0.2):
                return
        except OSError:
            time.sleep(0.1)
    raise RuntimeError("Server did not start")


class AccountProfileIntegration(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(prefix="jext-uc142-")
        self.addCleanup(self.temp.cleanup)
        self.directory = Path(self.temp.name)
        self.database = self.directory / "workspace.sqlite"
        self.password_hash = PasswordHasher().hash(PASSWORD)
        with sqlite3.connect(self.database) as db:
            for name in ("sqlite_schema.sql", "sqlite_project_workflow_rules_schema.sql"):
                db.executescript((ROOT / "backend/persistence" / name).read_text())
            db.executemany("INSERT INTO schema_migrations VALUES (?, ?)", SQLITE_MIGRATION_CHECKSUMS.items())
            db.execute("INSERT INTO workspaces VALUES ('w1', 'Workspace', 40, 0)")
            db.executemany("INSERT INTO accounts VALUES (?, ?, ?, ?, 1, 0)", [
                ("person", "Person", "person@example.test", self.password_hash),
                ("other", "Other", "other@example.test", self.password_hash),
            ])
            db.executemany("INSERT INTO workspace_memberships VALUES ('w1', ?, 1, NULL)", [("person",), ("other",)])
            db.execute("INSERT INTO roles VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
                       ("role", "w1", "Member", "contributor", "workspace", "w1", json.dumps(["workspace_discover"]), 0))
            db.execute("INSERT INTO role_bindings VALUES ('w1', 'role', 'account', 'person', 'workspace', 'w1')")
        self.env = {
            "JEXT_DATABASE_PATH": str(self.database), "JEXT_TRUSTED_ORIGINS": ORIGIN,
            "JEXT_SESSION_COOKIE_NAME": "jext_session",
            "JEXT_SESSION_CSRF_SECRET": base64.urlsafe_b64encode(b"x" * 32).rstrip(b"=").decode(),
            "JEXT_SESSION_LIFETIME_SECONDS": "3600", "JEXT_RECOVERY_LIFETIME_SECONDS": "3600",
            "JEXT_ALLOCATION_CHOICES_PATH": "/api/workspaces/{workspace_id}/allocation-choices",
        }
        with patch.dict(os.environ, self.env):
            app = create_app()
        self.client = TestClient(app, base_url=ORIGIN, raise_server_exceptions=False)
        self.client.__enter__()
        self.addCleanup(self.client.__exit__, None, None, None)
        login = self.client.post("/api/session/sign-in", headers={"Origin": ORIGIN}, json={
            "email": "person@example.test", "password": PASSWORD, "attemptId": "api-session",
        })
        self.assertEqual(login.status_code, 200, login.text)
        self.csrf = login.headers["X-CSRF-Token"]
        self.session_id = login.json()["sessionId"]

    def rows(self):
        with sqlite3.connect(self.database) as db:
            return db.execute("SELECT id, username, email, password_hash, revision FROM accounts ORDER BY id").fetchall()

    def update(self, username, revision, csrf=None):
        headers = {} if csrf is None else {"X-CSRF-Token": csrf}
        return self.client.patch("/api/account/profile", headers=headers, json={"username": username, "revision": revision})

    def test_profile_uses_authenticated_identity_and_scoped_decisions(self):
        controller = next(route.endpoint.__self__ for route in self.client.app.routes
                          if route.path == "/api/account/profile")
        authorization = controller._authorization
        with patch.object(controller._authentication, "resolveSession", wraps=controller._authentication.resolveSession) as identity, \
             patch.object(authorization, "authorizeOwnProfile", wraps=authorization.authorizeOwnProfile) as read_decision, \
             patch.object(authorization, "authorizeOwnUsernameChange", wraps=authorization.authorizeOwnUsernameChange) as edit_decision, \
             patch.object(controller._authorized_content, "readOwnProfile", wraps=controller._authorized_content.readOwnProfile) as retrieval:
            profile = self.client.get("/api/account/profile")
            self.assertEqual(profile.status_code, 200, profile.text)
            self.assertEqual(profile.json()["accountId"], "person")
            self.assertGreaterEqual(identity.call_count, 1)
            retrieval.assert_awaited_once()
            context = retrieval.await_args.args[0]
            self.assertEqual((context.account_id, context.session_id, context.workspace_id),
                             ("person", self.session_id, None))
            self.assertGreaterEqual(read_decision.call_count, 1)
            self.assertGreaterEqual(edit_decision.call_count, 1)
            for call in read_decision.call_args_list + edit_decision.call_args_list:
                self.assertEqual((call.args[1].account_id, call.args[1].session_id), ("person", self.session_id))
            edit_decision.reset_mock()
            saved = self.update("Confirmed", profile.json()["revision"], self.csrf)
            self.assertEqual(saved.status_code, 200, saved.text)
            self.assertGreaterEqual(edit_decision.call_count, 1)
            self.assertEqual(edit_decision.call_args.args[1].account_id, "person")
            self.assertEqual(self.rows()[1][1:], ("Confirmed", "person@example.test", self.password_hash, 1))

    def test_profile_http_authority_validation_and_revision(self):
        with TestClient(self.client.app, base_url=ORIGIN, raise_server_exceptions=False) as anonymous:
            self.assertEqual(anonymous.get("/api/account/profile").status_code, 401)
            self.assertEqual(anonymous.patch("/api/account/profile", json={"username": "X", "revision": 0}).status_code, 401)
        profile = self.client.get("/api/account/profile")
        self.assertEqual(profile.status_code, 200, profile.text)
        self.assertEqual(profile.json(), {"accountId": "person", "username": "Person", "email": "person@example.test",
                                         "revision": 0, "controls": {"username": "allowed", "passwordChange": "allowed"}})
        initial = self.rows()
        for name, revision, csrf, status in [
            ("New", 0, None, 403), ("New", 0, "wrong", 403),
            ("   ", 0, self.csrf, 422), ("New", -1, self.csrf, 422),
            ("New", 0.5, self.csrf, 422), ("Other", 0, self.csrf, 409),
            ("New", 1, self.csrf, 409),
        ]:
            result = self.update(name, revision, csrf)
            self.assertEqual(result.status_code, status, result.text)
        self.assertEqual(self.rows(), initial)
        result = self.update("New name", 0, self.csrf)
        self.assertEqual(result.status_code, 200, result.text)
        self.assertEqual(result.json(), {"accountId": "person", "username": "New name", "email": "person@example.test",
                                         "revision": 1, "controls": {"username": "allowed", "passwordChange": "allowed"}})
        self.assertEqual(self.rows(), [initial[0], ("person", "New name", "person@example.test", self.password_hash, 1)])
        self.assertEqual(self.update("Stale", 0, self.csrf).status_code, 409)
        self.assertEqual(self.client.get("/api/account/profile").json(), result.json())
        # Neither a supplied account identifier nor email can redirect the
        # session-scoped update or alter the read-only email.
        result = self.client.patch("/api/account/profile", headers={"X-CSRF-Token": self.csrf}, json={
            "username": "Still person", "revision": 1, "accountId": "other", "email": "changed@example.test",
        })
        self.assertEqual(result.status_code, 200, result.text)
        self.assertEqual((result.json()["accountId"], result.json()["email"], result.json()["revision"]),
                         ("person", "person@example.test", 2))
        self.assertEqual(self.rows(), [initial[0], ("person", "Still person", "person@example.test", self.password_hash, 2)])
        with sqlite3.connect(self.database) as db:
            self.assertEqual(db.execute("SELECT account_id FROM workspace_memberships WHERE account_id='person'").fetchone(), ("person",))
            db.execute("CREATE TRIGGER fail_profile BEFORE UPDATE OF username ON accounts BEGIN SELECT RAISE(ABORT, 'failed'); END")
        self.assertGreaterEqual(self.update("Not saved", 2, self.csrf).status_code, 500)
        self.assertEqual(self.rows()[1][1:], ("Still person", "person@example.test", self.password_hash, 2))
        with sqlite3.connect(self.database) as db:
            db.execute("DROP TRIGGER fail_profile")
            db.execute("UPDATE account_sessions SET revoked=1 WHERE id=?", (self.session_id,))
        self.assertEqual(self.client.get("/api/account/profile").status_code, 401)
        self.assertEqual(self.update("Revoked", 2, self.csrf).status_code, 401)
        self.assertEqual(self.rows()[1][1:], ("Still person", "person@example.test", self.password_hash, 2))

    def test_profile_browser_journey(self):
        api_port, web_port = free_port(), free_port()
        while api_port == web_port:
            web_port = free_port()
        origin = f"https://127.0.0.1:{web_port}"
        key, cert = self.directory / "key.pem", self.directory / "cert.pem"
        subprocess.run(["openssl", "req", "-x509", "-newkey", "rsa:2048", "-nodes", "-days", "1",
                        "-subj", "/CN=localhost", "-keyout", str(key), "-out", str(cert)],
                       check=True, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=20)
        config = self.directory / "vite.config.mjs"
        config.write_text(f'''import fs from 'node:fs';
export default {{ root: {json.dumps(str(ROOT))}, server: {{ host: '127.0.0.1', port: {web_port}, strictPort: true,
  https: {{ key: fs.readFileSync({json.dumps(str(key))}), cert: fs.readFileSync({json.dumps(str(cert))}) }},
  proxy: {{ '/api': {{ target: 'http://127.0.0.1:{api_port}',
    configure: proxy => proxy.on('proxyReq', req => req.setHeader('x-forwarded-proto', 'https')) }} }} }} }};''')
        env = dict(os.environ)
        env.update(self.env, JEXT_TRUSTED_ORIGINS=origin, PYTHONDONTWRITEBYTECODE="1")
        log = (self.directory / "servers.log").open("w+")
        self.addCleanup(log.close)
        processes: list[subprocess.Popen] = []
        def stop_servers():
            for process in reversed(processes):
                if process.poll() is None:
                    process.terminate()
            for process in reversed(processes):
                try:
                    process.wait(timeout=10)
                except subprocess.TimeoutExpired:
                    process.kill()
                    process.wait(timeout=5)
        self.addCleanup(stop_servers)
        api = subprocess.Popen([sys.executable, "-m", "uvicorn", "backend.app:create_app", "--factory", "--host", "127.0.0.1",
                                "--port", str(api_port), "--proxy-headers", "--forwarded-allow-ips", "127.0.0.1"],
                               cwd=ROOT, env=env, stdout=log, stderr=subprocess.STDOUT)
        processes.append(api)
        await_port(api_port, api)
        vite = subprocess.Popen([str(ROOT / "node_modules/.bin/vite"), "--config", str(config)],
                                cwd=ROOT, env=env, stdout=log, stderr=subprocess.STDOUT)
        processes.append(vite)
        await_port(web_port, vite)
        with sync_playwright() as playwright:
            browser = playwright.chromium.launch(headless=True, args=["--no-sandbox"])
            try:
                page = browser.new_page(ignore_https_errors=True, viewport={"width": 1400, "height": 900})
                page.set_default_timeout(12000)
                errors = []
                page.on("pageerror", lambda error: errors.append(str(error)))
                page.goto(origin, wait_until="domcontentloaded")
                page.get_by_label("Email").first.fill("person@example.test")
                page.locator('input[autocomplete="current-password"]').fill(PASSWORD)
                page.get_by_role("button", name="Sign in", exact=True).click()
                page.get_by_label("Workspace", exact=True).click()
                page.get_by_role("option", name="Workspace", exact=True).click()
                with page.expect_response(lambda response: response.url.endswith("/api/account/profile")
                                          and response.request.method == "GET") as profile_read:
                    page.get_by_role("button", name="Account", exact=True).click()
                self.assertEqual(profile_read.value.status, 200)
                self.assertIn("jext_session=", profile_read.value.request.all_headers().get("cookie", ""))
                self.assertEqual(profile_read.value.json()["accountId"], "person")
                username = page.get_by_label("Username", exact=True)
                email = page.get_by_label("Email", exact=True)
                expect(username).to_have_value("Person")
                expect(email).to_have_value("person@example.test")
                self.assertEqual(email.get_attribute("readonly"), "")
                expect(username).to_be_editable()
                username.fill("   ")
                page.get_by_role("button", name="Save username").click()
                page.get_by_text("Enter a username").wait_for()
                self.assertEqual(self.rows()[1][1], "Person")

                username.fill("First name")
                def preserve_newer_draft(route):
                    if route.request.method == "PATCH":
                        username.fill("Newer draft")
                    route.continue_()
                page.route("**/api/account/profile", preserve_newer_draft)
                with page.expect_response(lambda response: response.url.endswith("/api/account/profile") and response.request.method == "PATCH") as pending:
                    page.get_by_role("button", name="Save username").click()
                self.assertEqual(pending.value.status, 200)
                self.assertIn("x-csrf-token", pending.value.request.headers)
                self.assertIn("jext_session=", pending.value.request.all_headers().get("cookie", ""))
                self.assertEqual(pending.value.request.post_data_json, {"username": "First name", "revision": 0})
                page.get_by_text("Submitted change confirmed; newer edits are unsaved.").wait_for()
                expect(username).to_have_value("Newer draft")
                self.assertEqual(self.rows()[1][1:], ("First name", "person@example.test", self.password_hash, 1))
                page.unroute("**/api/account/profile", preserve_newer_draft)
                page.get_by_role("button", name="Save username").click()
                page.get_by_text("Change confirmed.", exact=True).wait_for()
                expect(username).to_have_value("Newer draft")
                self.assertEqual(self.rows()[1][1:], ("Newer draft", "person@example.test", self.password_hash, 2))

                self.assertEqual(self.update("Other session", 2, self.csrf).status_code, 200)
                username.fill("Conflicting draft")
                page.get_by_role("button", name="Save username").click()
                page.get_by_text("The profile changed. Refresh it before trying again.").wait_for()
                expect(username).to_have_value("Conflicting draft")
                self.assertEqual(self.rows()[1][1], "Other session")
                self.assertTrue(page.get_by_role("button", name="Save username").is_disabled())
                page.get_by_role("button", name="Refresh profile").click()
                expect(username).to_have_value("Conflicting draft")
                expect(page.get_by_role("button", name="Save username")).to_be_enabled()
                page.get_by_role("button", name="Save username").click()
                page.get_by_text("Change confirmed.", exact=True).wait_for()
                self.assertEqual(self.rows()[1][1:], ("Conflicting draft", "person@example.test", self.password_hash, 4))
                self.assertEqual(errors, [])
            finally:
                browser.close()


if __name__ == "__main__":
    unittest.main()
