"""UC-4: own password change through the actual application and SQLite.

Run with SQLite >= 3.51.3 and the documented Python and frontend dependencies:
python -m unittest discover -s tests -p 'test_uc4_account_password_change.py'

UC-4 actor and starting state: a signed-in AccountHolder with an active own
account, a known original password, and a separate account.
Evidence by flow step:
1. The browser test enters a replacement password in AccountPage.
2. It captures the own-account request, session cookie, CSRF and submitted value.
3. Profile decisions govern the browser controls; the HTTP write checks the
   current actor/session passed to the password authorization producer.
4. HTTP and browser checks inspect the same account's Argon2id verifier, failed
   writes, independent account state and subsequent authentication.
"""
import asyncio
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

from argon2 import PasswordHasher, Type
from argon2.exceptions import VerifyMismatchError
from fastapi import HTTPException
from fastapi.routing import APIRoute
from fastapi.testclient import TestClient
from playwright.sync_api import expect, sync_playwright

from backend.api.dependencies.fast_api_protected_request_dependency import AdmittedRequestContext
from backend.api.transport.account import OwnPasswordChangeTransportRequest
from backend.app import create_app
from backend.config.runtime_contracts import SQLITE_MIGRATION_CHECKSUMS


ROOT = Path(__file__).resolve().parents[1]
ORIGIN = "https://jext.test"
EMAIL = "person@example.test"
OLD = "original password"
NEW = "replacement password"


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


class AccountPasswordChangeTest(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(prefix="jext-uc4-")
        self.addCleanup(self.temp.cleanup)
        self.directory = Path(self.temp.name)
        self.database = self.directory / "workspace.sqlite"
        old_hash = PasswordHasher(type=Type.ID).hash(OLD)
        with sqlite3.connect(self.database) as db:
            for name in ("sqlite_schema.sql", "sqlite_project_workflow_rules_schema.sql"):
                db.executescript((ROOT / "backend/persistence" / name).read_text())
            db.executemany("INSERT INTO schema_migrations VALUES (?, ?)", SQLITE_MIGRATION_CHECKSUMS.items())
            db.execute("INSERT INTO workspaces VALUES ('w1', 'Workspace', 40, 0)")
            db.executemany("INSERT INTO accounts VALUES (?, ?, ?, ?, 1, 0)", [
                ("person", "Person", EMAIL, old_hash),
                ("other", "Other", "other@example.test", old_hash),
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
        self.app = app
        self.client = TestClient(app, base_url=ORIGIN, raise_server_exceptions=False)
        self.client.__enter__()
        self.addCleanup(self.client.__exit__, None, None, None)

    def sign_in(self, client, password=OLD, email=EMAIL, attempt="attempt"):
        return client.post("/api/session/sign-in", headers={"Origin": ORIGIN}, json={
            "email": email, "password": password, "attemptId": attempt,
        })

    def accounts(self):
        with sqlite3.connect(self.database) as db:
            return db.execute("SELECT id, username, email, password_hash, active, revision FROM accounts ORDER BY id").fetchall()

    def test_password_http_authority_validation_and_persistence(self):
        path = "/api/account/password-changes"
        self.assertEqual(self.client.post(path, json={"password": NEW}).status_code, 401)
        login = self.sign_in(self.client)
        self.assertEqual(login.status_code, 200, login.text)
        csrf = login.headers["x-csrf-token"]
        session_id = login.json()["sessionId"]
        self.assertIn("secure", login.headers["set-cookie"].lower())
        self.assertIn("httponly", login.headers["set-cookie"].lower())
        self.assertIn("samesite=lax", login.headers["set-cookie"].lower())
        profile = self.client.get("/api/account/profile")
        self.assertEqual(profile.status_code, 200, profile.text)
        self.assertEqual(profile.json()["controls"]["passwordChange"], "allowed")
        original = self.accounts()
        with TestClient(self.client.app, base_url=ORIGIN, raise_server_exceptions=False) as other:
            other_login = self.sign_in(other, email="other@example.test", attempt="other")
            self.assertEqual(other_login.status_code, 200, other_login.text)
            other_csrf = other_login.headers["x-csrf-token"]
        for headers, body, status in [
            ({}, {"password": NEW}, 403),
            ({"X-CSRF-Token": "wrong"}, {"password": NEW}, 403),
            ({"X-CSRF-Token": other_csrf}, {"password": NEW}, 403),
            ({"X-CSRF-Token": csrf}, {"password": "   "}, 422),
            ({"X-CSRF-Token": csrf}, {"password": None}, 422),
            ({"X-CSRF-Token": csrf}, {}, 422),
        ]:
            response = self.client.post(path, headers=headers, json=body)
            self.assertEqual(response.status_code, status, response.text)
        self.assertEqual(self.accounts(), original)

        # Even an already-admitted context cannot turn a workspace-scoped
        # request into authority for this workspace-free own-account action.
        endpoint = next(route.endpoint for route in self.app.routes
                        if isinstance(route, APIRoute) and route.path == path)
        controller = getattr(endpoint, "__self__")
        context = AdmittedRequestContext("person", session_id, "attempt", "w1")
        with self.assertRaises(HTTPException) as denied:
            asyncio.run(controller.changePassword(context, OwnPasswordChangeTransportRequest(password=NEW)))
        # The controller treats a context for the wrong scope as inconsistent,
        # rather than accepting even a decision with that scope.
        self.assertEqual(denied.exception.status_code, 503)
        self.assertEqual(self.accounts(), original)

        with sqlite3.connect(self.database) as db:
            db.execute("CREATE TRIGGER fail_password BEFORE UPDATE OF password_hash ON accounts BEGIN SELECT RAISE(ABORT, 'failed'); END")
        response = self.client.post(path, headers={"X-CSRF-Token": csrf}, json={"password": NEW})
        self.assertGreaterEqual(response.status_code, 500)
        self.assertEqual(self.accounts(), original)
        with sqlite3.connect(self.database) as db:
            db.execute("DROP TRIGGER fail_password")

        with patch.object(controller._authorization, "authorizeOwnPasswordChange",
                          wraps=controller._authorization.authorizeOwnPasswordChange) as authorize:
            response = self.client.post(path, headers={"X-CSRF-Token": csrf},
                                        json={"password": NEW, "accountId": "other"})
        current_context = authorize.call_args.args[1]
        self.assertEqual((current_context.account_id, current_context.session_id, current_context.workspace_id),
                         ("person", session_id, None))
        self.assertEqual(response.status_code, 200, response.text)
        self.assertEqual(response.json(), {"accountId": "person"})
        updated = self.accounts()
        self.assertEqual(updated[0], original[0])
        self.assertEqual(updated[1][:3], original[1][:3])
        self.assertEqual(updated[1][4:], original[1][4:])
        verifier = updated[1][3]
        self.assertTrue(verifier.startswith("$argon2id$"))
        self.assertTrue(PasswordHasher().verify(verifier, NEW))
        with self.assertRaises(VerifyMismatchError):
            PasswordHasher().verify(verifier, OLD)
        with sqlite3.connect(self.database) as db:
            self.assertEqual(db.execute("SELECT workspace_id FROM workspace_memberships WHERE account_id='person'").fetchall(), [("w1",)])
        with TestClient(self.client.app, base_url=ORIGIN, raise_server_exceptions=False) as fresh:
            self.assertEqual(self.sign_in(fresh, OLD).status_code, 401)
            self.assertEqual(self.sign_in(fresh, NEW).status_code, 200)

        with sqlite3.connect(self.database) as db:
            db.execute("UPDATE account_sessions SET revoked=1 WHERE id=?", (session_id,))
        self.assertEqual(self.client.post(path, headers={"X-CSRF-Token": csrf}, json={"password": OLD}).status_code, 401)
        stale_context = AdmittedRequestContext("person", session_id, "attempt", None)
        # Exercise the producer and receiving decision check separately from
        # admission: a formerly admitted session no longer has authority.
        with self.assertRaises(HTTPException) as rejected_decision:
            controller._persistence.runReadOnly(
                lambda db: controller._require_password_change(db, stale_context))
        self.assertEqual(rejected_decision.exception.status_code, 403)
        with self.assertRaises(HTTPException) as expired:
            asyncio.run(controller.changePassword(stale_context, OwnPasswordChangeTransportRequest(password=OLD)))
        self.assertEqual(expired.exception.status_code, 401)
        self.assertEqual(self.accounts(), updated)

    def test_password_browser_journey(self):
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
                page.get_by_label("Email").first.fill(EMAIL)
                page.locator('input[autocomplete="current-password"]').fill(OLD)
                with page.expect_response(lambda r: r.url.endswith("/api/session/sign-in")) as login:
                    page.get_by_role("button", name="Sign in", exact=True).click()
                self.assertEqual(login.value.status, 200)
                self.assertEqual(login.value.json()["accountId"], "person")
                csrf = login.value.headers["x-csrf-token"]
                page.get_by_label("Workspace", exact=True).click()
                page.get_by_role("option", name="Workspace", exact=True).click()
                with page.expect_response(lambda r: r.url.endswith("/api/account/profile") and r.request.method == "GET") as profile:
                    page.get_by_role("button", name="Account", exact=True).click()
                self.assertEqual(profile.value.status, 200)
                self.assertEqual(profile.value.json()["accountId"], "person")
                self.assertEqual(profile.value.json()["controls"]["passwordChange"], "allowed")
                self.assertIn("jext_session=", profile.value.request.all_headers()["cookie"])
                password = page.get_by_label("Replacement password")
                button = page.get_by_role("button", name="Change password")
                expect(password).to_be_enabled()
                password_requests = []
                page.on("request", lambda request: password_requests.append(request)
                        if request.method == "POST" and request.url.endswith("/api/account/password-changes") else None)
                # Exercise the actual profile consumer with both non-allowed
                # decisions; the otherwise real profile response is retained.
                for decision in ("denied", "unavailable"):
                    def restricted_profile(route):
                        response = route.fetch()
                        body = response.json()
                        body["controls"]["passwordChange"] = decision
                        route.fulfill(response=response, json=body)
                    page.route("**/api/account/profile", restricted_profile)
                    with page.expect_response(lambda r: r.url.endswith("/api/account/profile") and r.request.method == "GET") as restricted:
                        page.get_by_role("button", name="Refresh profile").click()
                    self.assertEqual(restricted.value.json()["controls"]["passwordChange"], decision)
                    expect(password).to_be_disabled()
                    expect(button).to_be_disabled()
                    self.assertEqual(password_requests, [])
                    page.unroute("**/api/account/profile", restricted_profile)
                page.get_by_role("button", name="Refresh profile").click()
                expect(password).to_be_enabled()
                button.click()
                page.get_by_text("Enter a replacement password").wait_for()
                original = self.accounts()
                self.assertEqual(original[1][0], "person")

                password.fill(NEW)
                def preserve_newer_draft(route):
                    password.fill("newer draft")
                    route.continue_()
                page.route("**/api/account/password-changes", preserve_newer_draft)
                with page.expect_response(lambda r: r.url.endswith("/api/account/profile") and r.request.method == "GET"):
                    with page.expect_response(lambda r: r.url.endswith("/api/account/password-changes")) as pending:
                        button.click()
                self.assertEqual(pending.value.status, 200)
                self.assertEqual(pending.value.request.headers["x-csrf-token"], csrf)
                self.assertIn("jext_session=", pending.value.request.all_headers()["cookie"])
                self.assertEqual(pending.value.request.post_data_json, {"password": NEW})
                page.get_by_text("Submitted change confirmed; newer edits are unsaved.").wait_for()
                expect(password).to_have_value("newer draft")
                self.assertTrue(PasswordHasher().verify(self.accounts()[1][3], NEW))
                page.unroute("**/api/account/password-changes", preserve_newer_draft)

                expect(button).to_be_enabled()
                button.click()
                page.get_by_text("Change confirmed.", exact=True).wait_for()
                expect(password).to_have_value("")
                self.assertTrue(PasswordHasher().verify(self.accounts()[1][3], "newer draft"))

                # The server commits, but its response is lost: the UI must
                # keep the draft and never automatically repeat the command.
                expect(button).to_be_enabled()
                password.fill("uncertain password")
                attempts = []
                def lose_response(route):
                    attempts.append(route.request.method)
                    response = route.fetch()
                    self.assertEqual(response.status, 200)
                    route.abort()
                page.route("**/api/account/password-changes", lose_response)
                button.click()
                page.get_by_text("The change could not be confirmed.").wait_for()
                expect(password).to_have_value("uncertain password")
                self.assertEqual(attempts, ["POST"])
                self.assertTrue(PasswordHasher().verify(self.accounts()[1][3], "uncertain password"))
                page.unroute("**/api/account/password-changes", lose_response)

                # A confirmation naming a different account cannot confirm or
                # clear this draft, even though the real server committed it.
                password.fill("mismatched confirmation")
                profile_reads = []
                page.on("request", lambda request: profile_reads.append(request.url)
                        if request.method == "GET" and request.url.endswith("/api/account/profile") else None)
                def mismatch_response(route):
                    response = route.fetch()
                    self.assertEqual(response.status, 200)
                    route.fulfill(response=response, json={"accountId": "other"})
                page.route("**/api/account/password-changes", mismatch_response)
                button.click()
                page.get_by_text("The change could not be confirmed.").wait_for()
                expect(password).to_have_value("mismatched confirmation")
                self.assertEqual(profile_reads, [])
                self.assertTrue(PasswordHasher().verify(self.accounts()[1][3], "mismatched confirmation"))
                page.unroute("**/api/account/password-changes", mismatch_response)

                # A formerly displayed allowed control does not grant a write
                # after the actual session is revoked.
                with sqlite3.connect(self.database) as db:
                    db.execute("UPDATE account_sessions SET revoked=1 WHERE account_id='person'")
                password.fill("must not be saved")
                button.click()
                page.get_by_text("The change was not permitted.").wait_for()
                expect(password).to_have_value("must not be saved")
                self.assertTrue(PasswordHasher().verify(self.accounts()[1][3], "mismatched confirmation"))
                self.assertEqual(errors, [])
            finally:
                browser.close()


if __name__ == "__main__":
    unittest.main()
