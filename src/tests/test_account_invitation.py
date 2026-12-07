"""UC-10 invitation through the browser, application, SQLite and SMTP relay.

Actor and start: an authenticated WorkspaceAdministrator, an active in-scope
recipient, inactive and out-of-scope accounts, and configured signing/SMTP.
1-2. The browser submits the recipient through AdministrationAccountsView and
   captures the scoped request, session cookie and CSRF evidence.
3. The choices response and UI check the invitation decision; the HTTP write
   traces current authority through AuthorizationDecisionProducer.
4. The relay observes the committed challenge; the recipient opens its link,
   submits the form, and the authentication producer validates redemption.
"""

from __future__ import annotations

import base64
import json
import os
import re
import smtplib
import socket
import socketserver
import sqlite3
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from datetime import datetime, timedelta, timezone
from email import policy
from email.parser import BytesParser
from pathlib import Path
from unittest.mock import patch
from urllib.parse import parse_qs, urlsplit

from argon2 import PasswordHasher
from fastapi.testclient import TestClient
from playwright.sync_api import expect, sync_playwright

from backend.app import create_app
from backend.config.runtime_contracts import SQLITE_MIGRATION_CHECKSUMS
from backend.domain.identity import RecoveryChallengeServerRecord
from backend.services.authentication_identity_producer import sign_recovery_reference


ROOT = Path(__file__).resolve().parents[1]
ORIGIN = "https://jext.test"
SECRET = "invitation-signing-secret-at-least-32-bytes"
PASSWORD = "initial-password"


class RelayHandler(socketserver.StreamRequestHandler):
    def handle(self):
        server = self.server
        assert isinstance(server, Relay)
        self.wfile.write(b"220 local-test-relay ESMTP\r\n")
        while line := self.rfile.readline(10000):
            command = line.decode("ascii", "replace").strip().upper()
            if command.startswith(("EHLO", "HELO", "MAIL FROM", "RCPT TO")):
                self.wfile.write(b"250 OK\r\n")
            elif command == "DATA":
                self.wfile.write(b"354 End with dot\r\n")
                data = bytearray()
                while item := self.rfile.readline(100000):
                    if item == b".\r\n":
                        break
                    data.extend(item[1:] if item.startswith(b"..") else item)
                with sqlite3.connect(server.database) as db:
                    committed = db.execute("SELECT COUNT(*) FROM authentication_challenges").fetchone()[0]
                server.messages.append((bytes(data), committed))
                self.wfile.write(b"250 Accepted\r\n")
            elif command == "QUIT":
                self.wfile.write(b"221 Bye\r\n")
                break
            else:
                self.wfile.write(b"250 OK\r\n")


class Relay(socketserver.ThreadingTCPServer):
    allow_reuse_address = True
    daemon_threads = True
    database: Path
    messages: list[tuple[bytes, int]]


class AccountInvitationIntegration(unittest.TestCase):
    def setUp(self):
        self.directory = tempfile.TemporaryDirectory(prefix="jext-uc10-db-")
        self.addCleanup(self.directory.cleanup)
        self.database = Path(self.directory.name) / "workspace.sqlite3"
        with sqlite3.connect(self.database) as db:
            for name in ("sqlite_schema.sql", "sqlite_project_workflow_rules_schema.sql"):
                db.executescript((ROOT / "backend" / "persistence" / name).read_text())
            db.executemany("INSERT INTO schema_migrations VALUES (?, ?)", SQLITE_MIGRATION_CHECKSUMS.items())
            db.executemany("INSERT INTO workspaces VALUES (?, ?, 40, 0)", [("w1", "First"), ("w2", "Second")])
            verifier = PasswordHasher().hash(PASSWORD)
            db.executemany("INSERT INTO accounts VALUES (?, ?, ?, ?, ?, 0)", [
                ("admin", "Admin", "admin@example.test", verifier, 1),
                ("target", "Target", "target@example.test", verifier, 1),
                ("inactive", "Inactive", "inactive@example.test", verifier, 0),
                ("outsider", "Outsider", "outsider@example.test", verifier, 1),
            ])
            db.executemany("INSERT INTO workspace_memberships VALUES (?, ?, 1, NULL)", [
                ("w1", "admin"), ("w1", "target"), ("w1", "inactive"), ("w2", "outsider"),
            ])
            capabilities = json.dumps(["workspace_discover", "administration_choices_read", "workspace_account_read", "account_invite"])
            db.execute("INSERT INTO roles VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
                       ("role", "w1", "Admin", "workspace_administrator", "workspace", "w1", capabilities, 0))
            db.execute("INSERT INTO role_bindings VALUES (?, ?, ?, ?, ?, ?)",
                       ("w1", "role", "account", "admin", "workspace", "w1"))

        # Keep the real SMTP exchange while redirecting documented port 25
        # to an isolated test relay that does not require privileged binding.
        host = "127.0.0.1"
        self.relay = Relay((host, 0), RelayHandler)
        self.relay_port = self.relay.server_address[1]
        self.relay.database = self.database
        self.relay.messages = []
        thread = threading.Thread(target=self.relay.serve_forever, daemon=True)
        thread.start()
        self.addCleanup(thread.join, 3)
        self.addCleanup(self.relay.server_close)
        self.addCleanup(self.relay.shutdown)
        real_smtp = smtplib.SMTP
        def connect_test_relay(host, port, *args, **kwargs):
            self.assertEqual(port, 25)
            return real_smtp(host, self.relay_port, *args, **kwargs)
        smtp_patch = patch("backend.api.account_session_controller.smtplib.SMTP", new=connect_test_relay)
        smtp_patch.start()
        self.addCleanup(smtp_patch.stop)
        self.env = {
            "JEXT_DATABASE_PATH": str(self.database), "JEXT_TRUSTED_ORIGINS": ORIGIN,
            "JEXT_SESSION_COOKIE_NAME": "jext_session",
            "JEXT_SESSION_CSRF_SECRET": base64.urlsafe_b64encode(b"x" * 32).rstrip(b"=").decode(),
            "JEXT_SESSION_LIFETIME_SECONDS": "3600", "JEXT_RECOVERY_LIFETIME_SECONDS": "3600",
            "JEXT_ALLOCATION_CHOICES_PATH": "/api/workspaces/{workspace_id}/allocation-choices",
            "BACKEND_AUTH_LINK_SIGNING_SECRET": SECRET, "BACKEND_AUTH_LINK_ORIGIN": ORIGIN,
            "BACKEND_AUTH_LINK_PATH": "/", "BACKEND_SMTP_HOST": host, "BACKEND_SMTP_SENDER": "jext@example.test",
        }
        self.environment = patch.dict(os.environ, self.env)
        self.environment.start()
        self.addCleanup(self.environment.stop)
        app = create_app()
        self.admin = TestClient(app, base_url=ORIGIN, raise_server_exceptions=False)
        self.recipient = TestClient(app, base_url=ORIGIN, raise_server_exceptions=False)
        self.admin.__enter__()
        self.addCleanup(self.admin.__exit__, None, None, None)
        self.recipient.__enter__()
        self.addCleanup(self.recipient.__exit__, None, None, None)
        response = self.admin.post("/api/session/sign-in", headers={"Origin": ORIGIN},
            json={"email": "admin@example.test", "password": PASSWORD, "attemptId": "admin-attempt"})
        self.assertEqual(response.status_code, 200, response.text)
        self.csrf = response.headers["X-CSRF-Token"]

    def rows(self, query, parameters=()):
        with sqlite3.connect(self.database) as db:
            return db.execute(query, parameters).fetchall()

    def invite(self, email="target@example.test", csrf=None):
        return self.admin.post("/api/workspaces/w1/administration/invitations",
            headers={"X-CSRF-Token": self.csrf if csrf is None else csrf}, json={"email": email})

    def redeem(self, challenge):
        return self.recipient.post("/api/account/recovery-redemptions",
            json={"challenge": challenge, "password": "new-secure-password"})

    def test_issue_smtp_and_redeem_once(self):
        choices = self.admin.get("/api/workspaces/w1/administration/choices")
        self.assertEqual(choices.status_code, 200, choices.text)
        decision = choices.json()["invitationDecision"]
        self.assertEqual((decision["actorId"], decision["workspaceId"], decision["resourceId"],
                          decision["action"], decision["decision"]), ("admin", "w1", "w1", "account_invite", "allowed"))
        controller = next(route.endpoint.__self__ for route in self.admin.app.routes
                          if getattr(route, "path", None) == "/api/workspaces/{workspace_id}/administration/invitations")
        with patch.object(controller._authorization, "evaluate", wraps=controller._authorization.evaluate) as authorize:
            response = self.invite()
        decision_call = authorize.call_args
        self.assertEqual(decision_call.args[1], "account_invite")
        self.assertEqual((decision_call.kwargs["principal_id"], decision_call.kwargs["resource_id"]), ("admin", "w1"))
        self.assertEqual(response.status_code, 200, response.text)
        self.assertEqual(response.json(), {"outcome": "confirmed"})
        self.assertEqual(len(self.relay.messages), 1)
        raw, committed = self.relay.messages[0]
        self.assertEqual(committed, 1)
        message = BytesParser(policy=policy.default).parsebytes(raw)
        self.assertEqual(message["To"], "target@example.test")
        self.assertEqual(message["Subject"], "Workspace invitation")
        match = re.search(r"https://\S+", message.get_content())
        if match is None:
            self.fail("Invitation email contains no recovery link")
        link = match.group()
        challenge = parse_qs(urlsplit(link).fragment)["challenge"][0]
        records = self.rows("SELECT account_id, expires_at_utc, consumed FROM authentication_challenges")
        self.assertEqual((records[0][0], records[0][2]), ("target", 0))
        self.assertGreater(datetime.fromisoformat(records[0][1]), datetime.now(timezone.utc))
        self.assertEqual(self.redeem(challenge + "x").json()["outcome"], "rejected")
        self.assertEqual(self.rows("SELECT consumed FROM authentication_challenges"), [(0,)])
        session_controller = next(route.endpoint.__self__ for route in self.recipient.app.routes
                                  if getattr(route, "path", None) == "/api/account/recovery-redemptions")
        authentication = session_controller._authentication
        with patch.object(authentication, "validateRecoveryChallenge", wraps=authentication.validateRecoveryChallenge) as validate:
            self.assertEqual(self.redeem(challenge).json()["outcome"], "confirmed")
        self.assertEqual(validate.call_args.args[0], challenge)
        self.assertEqual(self.redeem(challenge).json()["outcome"], "rejected")
        self.assertEqual(self.rows("SELECT consumed FROM authentication_challenges"), [(1,)])
        login = self.recipient.post("/api/session/sign-in", headers={"Origin": ORIGIN},
            json={"email": "target@example.test", "password": "new-secure-password", "attemptId": "recipient-attempt"})
        self.assertEqual(login.status_code, 200, login.text)

    def test_authority_csrf_and_eligibility(self):
        self.assertEqual(self.recipient.post("/api/workspaces/w1/administration/invitations",
                                            json={"email": "target@example.test"}).status_code, 401)
        self.assertEqual(self.invite(csrf="bad").status_code, 403)
        self.assertEqual(self.invite("bad-email").status_code, 422)
        for address in ("absent@example.test", "inactive@example.test", "outsider@example.test"):
            response = self.invite(address)
            self.assertEqual(response.json(), {"outcome": "confirmed"})
        self.assertEqual(self.rows("SELECT * FROM authentication_challenges"), [])
        self.assertEqual(self.relay.messages, [])
        with sqlite3.connect(self.database) as db:
            db.execute("UPDATE roles SET capability_ids=? WHERE id='role'",
                       (json.dumps(["administration_choices_read", "workspace_account_read"]),))
        decision = self.admin.get("/api/workspaces/w1/administration/choices").json()["invitationDecision"]
        self.assertEqual(decision["decision"], "denied")
        self.assertEqual(self.invite().status_code, 403)
        with sqlite3.connect(self.database) as db:
            db.execute("UPDATE roles SET business_role='contributor', capability_ids=? WHERE id='role'",
                       (json.dumps(["account_invite"]),))
        self.assertEqual(self.invite().status_code, 403)
        self.assertEqual(self.rows("SELECT * FROM authentication_challenges"), [])

    def test_expiry_and_unavailable_relay(self):
        # Delivery configuration failure cannot turn issuance into a delivery claim.
        os.environ["BACKEND_SMTP_HOST"] = ""
        self.assertEqual(self.invite().json(), {"outcome": "confirmed"})
        row = self.rows("SELECT id, account_id FROM authentication_challenges")[0]
        self.assertEqual(self.relay.messages, [])
        expired = datetime.now(timezone.utc) - timedelta(seconds=1)
        with sqlite3.connect(self.database) as db:
            db.execute("UPDATE authentication_challenges SET expires_at_utc=? WHERE id=?", (expired.isoformat(), row[0]))
        challenge = sign_recovery_reference(SECRET, RecoveryChallengeServerRecord(row[0], row[1], expired, False), "account-invitation")
        self.assertEqual(self.redeem(challenge).json()["outcome"], "rejected")
        self.assertEqual(self.rows("SELECT consumed FROM authentication_challenges"), [(0,)])
        verifier = self.rows("SELECT password_hash FROM accounts WHERE id='target'")[0][0]
        self.assertTrue(PasswordHasher().verify(verifier, PASSWORD))

    def test_existing_password_recovery_still_works(self):
        response = self.recipient.post("/api/account/recovery-requests", json={"email": "target@example.test"})
        self.assertEqual(response.json(), {"outcome": "confirmed"})
        self.assertEqual(len(self.relay.messages), 1)
        message = BytesParser(policy=policy.default).parsebytes(self.relay.messages[0][0])
        self.assertEqual(message["Subject"], "Password recovery")
        match = re.search(r"https://\S+", message.get_content())
        if match is None:
            self.fail("Recovery email contains no recovery link")
        link = match.group()
        challenge = parse_qs(urlsplit(link).fragment)["challenge"][0]
        self.assertEqual(self.redeem(challenge).json()["outcome"], "confirmed")
        self.assertEqual(self.redeem(challenge).json()["outcome"], "rejected")

    def test_browser_invitation_and_recipient_redemption(self):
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
        app_module = directory / "integration_app.py"
        app_module.write_text('''import os
import smtplib
from backend.app import create_app

real_smtp = smtplib.SMTP
def connect_test_relay(host, port, *args, **kwargs):
    if port != 25:
        raise AssertionError("Invitation must use the documented SMTP port")
    return real_smtp(host, int(os.environ["JEXT_UC10_TEST_SMTP_PORT"]), *args, **kwargs)

smtplib.SMTP = connect_test_relay
app = create_app()
''')
        env = dict(os.environ, **self.env)
        env.update(JEXT_TRUSTED_ORIGINS=origin, BACKEND_AUTH_LINK_ORIGIN=origin,
                   JEXT_UC10_TEST_SMTP_PORT=str(self.relay_port), PYTHONDONTWRITEBYTECODE="1")
        processes = []
        with (directory / "servers.log").open("w+") as log:
            try:
                processes.append(subprocess.Popen(
                    [sys.executable, "-m", "uvicorn", "integration_app:app", "--app-dir", str(directory),
                     "--host", "127.0.0.1", "--port", str(api_port), "--proxy-headers", "--forwarded-allow-ips", "127.0.0.1"],
                    cwd=ROOT, env=env, stdout=log, stderr=subprocess.STDOUT))
                processes.append(subprocess.Popen([str(ROOT / "node_modules/.bin/vite"), "--config", str(config)],
                                                  cwd=ROOT, env=env, stdout=log, stderr=subprocess.STDOUT))
                for port in (api_port, web_port):
                    deadline = time.monotonic() + 30
                    while True:
                        if any(process.poll() is not None for process in processes):
                            raise RuntimeError("Invitation browser server exited")
                        try:
                            with socket.create_connection(("127.0.0.1", port), timeout=0.2):
                                break
                        except OSError:
                            if time.monotonic() >= deadline:
                                raise RuntimeError("Invitation browser server did not start")
                            time.sleep(0.1)

                with sync_playwright() as driver:
                    browser = driver.chromium.launch(headless=True, args=["--no-sandbox", "--disable-dev-shm-usage"])
                    try:
                        admin_page = browser.new_page(ignore_https_errors=True, viewport={"width": 1400, "height": 900})
                        admin_page.set_default_timeout(12000)
                        allowed_caps = ["workspace_discover", "administration_choices_read", "workspace_account_read", "account_invite"]
                        def set_caps(caps):
                            with sqlite3.connect(self.database) as db:
                                db.execute("UPDATE roles SET capability_ids=? WHERE id='role'", (json.dumps(caps),))
                        set_caps(allowed_caps[:-1])
                        requests = []
                        admin_page.on("request", lambda request: requests.append(request)
                                      if request.method == "POST" and request.url.endswith("/administration/invitations") else None)
                        admin_page.goto(origin, wait_until="domcontentloaded")
                        admin_page.get_by_label("Email").first.fill("admin@example.test")
                        admin_page.locator('input[autocomplete="current-password"]').fill(PASSWORD)
                        with admin_page.expect_response(lambda response: response.url.endswith("/api/session/sign-in")) as login:
                            admin_page.get_by_role("button", name="Sign in", exact=True).click()
                        self.assertEqual(login.value.status, 200)
                        self.assertEqual(login.value.json()["accountId"], "admin")
                        csrf = login.value.headers["x-csrf-token"]
                        admin_page.get_by_label("Workspace", exact=True).click()
                        admin_page.get_by_role("option", name="First", exact=True).click()
                        with admin_page.expect_response(lambda response: response.url.endswith("/api/workspaces/w1/administration/choices")) as choices:
                            admin_page.get_by_role("button", name="Administration", exact=True).click()
                        decision = choices.value.json()["invitationDecision"]
                        self.assertEqual(decision["decision"], "denied")
                        expect(admin_page.get_by_label("Recipient email")).to_have_count(0)
                        self.assertEqual(requests, [])
                        set_caps(allowed_caps)
                        with admin_page.expect_response(lambda response: response.url.endswith("/api/workspaces/w1/administration/choices")) as choices:
                            admin_page.get_by_role("button", name="Refresh accounts").click()
                        decision = choices.value.json()["invitationDecision"]
                        self.assertEqual((decision["actorId"], decision["workspaceId"], decision["action"], decision["decision"]),
                                         ("admin", "w1", "account_invite", "allowed"))
                        admin_page.get_by_label("Recipient email").fill("target@example.test")
                        set_caps(allowed_caps[:-1])
                        with admin_page.expect_response(lambda response: response.url.endswith("/api/workspaces/w1/administration/invitations")) as denied:
                            admin_page.get_by_role("button", name="Request invitation").click()
                        self.assertEqual(denied.value.status, 403)
                        admin_page.get_by_text("Invitation was denied.").wait_for()
                        self.assertEqual(self.rows("SELECT * FROM authentication_challenges"), [])
                        self.assertEqual(self.relay.messages, [])
                        set_caps(allowed_caps)
                        with admin_page.expect_response(lambda response: response.url.endswith("/api/workspaces/w1/administration/choices")):
                            admin_page.get_by_role("button", name="Refresh accounts").click()
                        admin_page.get_by_label("Recipient email").fill("target@example.test")
                        with admin_page.expect_response(lambda response: response.url.endswith("/api/workspaces/w1/administration/invitations")) as issuance:
                            admin_page.get_by_role("button", name="Request invitation").click()
                        self.assertEqual(issuance.value.status, 200)
                        self.assertEqual(issuance.value.request.post_data_json, {"email": "target@example.test"})
                        self.assertEqual(issuance.value.request.headers["x-csrf-token"], csrf)
                        self.assertIn("jext_session=", issuance.value.request.all_headers()["cookie"])
                        admin_page.get_by_text("If the address is eligible, an invitation may be sent. Delivery is not confirmed.").wait_for()
                        self.assertEqual(len(self.relay.messages), 1)
                        raw, committed = self.relay.messages[0]
                        self.assertEqual(committed, 1)
                        message = BytesParser(policy=policy.default).parsebytes(raw)
                        self.assertEqual(message["To"], "target@example.test")
                        match = re.search(r"https://\S+", message.get_content())
                        self.assertIsNotNone(match)
                        link = match.group()
                        challenge = parse_qs(urlsplit(link).fragment)["challenge"][0]
                        recipient_context = browser.new_context(ignore_https_errors=True)
                        recipient = recipient_context.new_page()
                        recipient.set_default_timeout(12000)
                        recipient.goto(link, wait_until="domcontentloaded")
                        expect(recipient.get_by_label("Invitation or recovery challenge")).to_have_value(challenge)
                        recipient.get_by_label("New password").fill("recipient replacement password")
                        with recipient.expect_response(lambda response: response.url.endswith("/api/account/recovery-redemptions")) as redemption:
                            recipient.get_by_role("button", name="Set password").click()
                        self.assertEqual(redemption.value.request.post_data_json,
                                         {"challenge": challenge, "password": "recipient replacement password"})
                        self.assertEqual(redemption.value.json(), {"outcome": "confirmed"})
                        recipient.get_by_text("Password reset confirmed.").wait_for()
                        self.assertEqual(self.rows("SELECT account_id, consumed FROM authentication_challenges"), [("target", 1)])
                        self.assertEqual(self.redeem(challenge).json()["outcome"], "rejected")
                        self.assertTrue(PasswordHasher().verify(
                            self.rows("SELECT password_hash FROM accounts WHERE id='target'")[0][0], "recipient replacement password"))
                        recipient_context.close()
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
