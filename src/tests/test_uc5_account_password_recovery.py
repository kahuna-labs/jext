"""UC-5: actual recovery forms, HTTP, SQLite, signing and SMTP exchange.

Run with the documented backend/test dependencies and SQLite >= 3.51.3:
python -m unittest discover -s tests -p 'test_uc5_account_password_recovery.py'

UC-5 actor and starting state: an unauthenticated user, one active account,
one inactive account, configured signing and an isolated SMTP relay.
Evidence by flow step:
1-2. The browser test submits the email and captures the recovery request.
3. The authentication producer receives the email. SMTP receipt observes the
   committed challenge and link; HTTP checks eligibility and delivery failure.
4. The authentication producer receives the challenge. Browser and HTTP
   checks verify the password, atomic update, expiry, replay and concurrency.
"""
from __future__ import annotations

import base64
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone
from email import policy
from email.parser import BytesParser
from hashlib import sha256
import json
import os
from pathlib import Path
import queue
import secrets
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
from unittest.mock import patch
from urllib.parse import parse_qs, urlsplit

from argon2 import PasswordHasher, Type
from argon2.exceptions import VerifyMismatchError
from fastapi.testclient import TestClient
from itsdangerous import URLSafeSerializer
from playwright.sync_api import sync_playwright

from backend.app import create_app
from backend.config.runtime_contracts import SQLITE_MIGRATION_CHECKSUMS
from backend.domain.identity import RecoveryChallengeServerRecord
from backend.services.authentication_identity_producer import sign_recovery_reference


ROOT = Path(__file__).resolve().parents[1]
SECRET = "recovery signing secret for UC5 tests"
ORIGINAL_PASSWORD = "original password"
EMAIL = "person@example.test"


class SMTPHandler(socketserver.StreamRequestHandler):
    def handle(self):
        server = self.server
        assert isinstance(server, SMTPServer)
        self.connection.settimeout(10)
        self.wfile.write(b"220 test relay\r\n")
        while line := self.rfile.readline():
            command = line.split(None, 1)[0].upper()
            if command == b"EHLO":
                self.wfile.write(b"250-test relay\r\n250 HELP\r\n")
            elif command in (b"HELO", b"MAIL", b"RCPT", b"RSET"):
                self.wfile.write(b"250 OK\r\n")
            elif command == b"DATA":
                self.wfile.write(b"354 Send message\r\n")
                data = bytearray()
                while True:
                    part = self.rfile.readline()
                    if not part or part == b".\r\n":
                        break
                    data.extend(part[1:] if part.startswith(b"..") else part)
                with sqlite3.connect(server.database) as db:
                    committed = db.execute(
                        "SELECT account_id, consumed FROM authentication_challenges"
                    ).fetchall()
                server.messages.put((bytes(data), committed))
                self.wfile.write(b"250 Accepted\r\n")
            elif command == b"QUIT":
                self.wfile.write(b"221 Bye\r\n")
                return
            else:
                self.wfile.write(b"500 Unsupported\r\n")


class SMTPServer(socketserver.TCPServer):
    allow_reuse_address = True
    database: Path
    messages: queue.Queue[tuple[bytes, list[tuple[str, int]]]]


def local_port() -> int:
    with socket.socket() as listener:
        listener.bind(("127.0.0.1", 0))
        return listener.getsockname()[1]


def await_port(port: int, process: subprocess.Popen) -> None:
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


class AccountPasswordRecoveryTest(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(prefix="jext-uc5-test-")
        self.addCleanup(self.temp.cleanup)
        self.directory = Path(self.temp.name)
        self.database = self.directory / "workspace.sqlite"
        self.hasher = PasswordHasher(type=Type.ID)
        with sqlite3.connect(self.database) as db:
            for filename in ("sqlite_schema.sql", "sqlite_project_workflow_rules_schema.sql"):
                db.executescript((ROOT / "backend/persistence" / filename).read_text())
            db.executemany("INSERT INTO schema_migrations VALUES (?, ?)", SQLITE_MIGRATION_CHECKSUMS.items())
            db.executemany("INSERT INTO accounts VALUES (?, ?, ?, ?, ?, ?)", [
                ("person", "Person", EMAIL, self.hasher.hash(ORIGINAL_PASSWORD), 1, 0),
                ("inactive", "Inactive", "inactive@example.test", self.hasher.hash(ORIGINAL_PASSWORD), 0, 0),
            ])

        # Redirect the documented port 25 to an isolated unprivileged test
        # relay. The SMTP exchange still uses a real socket and protocol.
        address = "127.0.0.1"
        self.smtp = SMTPServer((address, 0), SMTPHandler)
        self.smtp_port = self.smtp.server_address[1]
        self.smtp.database = self.database
        self.smtp.messages = queue.Queue()
        self.smtp_thread = threading.Thread(target=self.smtp.serve_forever, daemon=True)
        self.smtp_thread.start()
        self.addCleanup(self.stop_smtp)

        real_smtp = smtplib.SMTP
        def connect_test_relay(host, port, *args, **kwargs):
            self.assertEqual(port, 25)
            return real_smtp(host, self.smtp_port, *args, **kwargs)
        smtp_patch = patch("backend.api.account_session_controller.smtplib.SMTP", new=connect_test_relay)
        smtp_patch.start()
        self.addCleanup(smtp_patch.stop)

        self.env = {
            "JEXT_DATABASE_PATH": str(self.database),
            "JEXT_TRUSTED_ORIGINS": "https://jext.test",
            "JEXT_SESSION_COOKIE_NAME": "jext_session",
            "JEXT_SESSION_CSRF_SECRET": base64.urlsafe_b64encode(b"x" * 32).rstrip(b"=").decode(),
            "JEXT_SESSION_LIFETIME_SECONDS": "3600",
            "JEXT_RECOVERY_LIFETIME_SECONDS": "3600",
            "JEXT_ALLOCATION_CHOICES_PATH": "/api/workspaces/{workspace_id}/allocation-choices",
            "BACKEND_AUTH_LINK_SIGNING_SECRET": SECRET,
            "BACKEND_AUTH_LINK_ORIGIN": "https://jext.test",
            "BACKEND_AUTH_LINK_PATH": "/",
            "BACKEND_SMTP_HOST": address,
            "BACKEND_SMTP_SENDER": "recovery@example.test",
        }
        self.environment = patch.dict(os.environ, self.env)
        self.environment.start()
        self.addCleanup(self.environment.stop)
        self.client = TestClient(create_app(), base_url="https://jext.test", raise_server_exceptions=False)
        self.client.__enter__()
        self.addCleanup(self.client.__exit__, None, None, None)

    def stop_smtp(self):
        self.smtp.shutdown()
        self.smtp.server_close()
        self.smtp_thread.join(timeout=5)

    def rows(self, sql, params=()):
        with sqlite3.connect(self.database) as db:
            return db.execute(sql, params).fetchall()

    def issue(self, email=EMAIL):
        return self.client.post("/api/account/recovery-requests", json={"email": email})

    def redeem(self, challenge, password="replacement password"):
        return self.client.post("/api/account/recovery-redemptions", json={"challenge": challenge, "password": password})

    def receive_link(self):
        raw, committed = self.smtp.messages.get(timeout=10)
        message = BytesParser(policy=policy.default).parsebytes(raw)
        self.assertEqual(message["To"], EMAIL)
        self.assertIn(("person", 0), committed)
        part = message.get_body(preferencelist=("plain",))
        if part is None:
            self.fail("Recovery email contains no plain-text body")
        body = part.get_content()
        links = [line.strip() for line in body.splitlines() if line.startswith("https://")]
        self.assertEqual(len(links), 1, repr(body))
        return links[0]

    def challenge_from_link(self, link):
        parsed = urlsplit(link)
        challenge = parse_qs(parsed.fragment).get("challenge", [])
        self.assertEqual(len(challenge), 1)
        return challenge[0]

    def test_issuance_validation_and_atomic_rollback(self):
        for email in ("unknown@example.test", "inactive@example.test"):
            response = self.issue(email)
            self.assertEqual((response.status_code, response.json()), (200, {"outcome": "confirmed"}))
        self.assertEqual(self.rows("SELECT * FROM authentication_challenges"), [])
        controller = next(route.endpoint.__self__ for route in self.client.app.routes
                          if getattr(route, "path", None) == "/api/account/recovery-requests")
        authentication = controller._authentication
        with patch.object(authentication, "checkRecoveryEligibility", wraps=authentication.checkRecoveryEligibility) as eligibility:
            response = self.issue()
        eligibility.assert_called_once_with(EMAIL)
        self.assertEqual((response.status_code, response.json()), (200, {"outcome": "confirmed"}))
        challenge = self.challenge_from_link(self.receive_link())
        expiry = datetime.fromisoformat(self.rows("SELECT expires_at_utc FROM authentication_challenges")[0][0])
        remaining = (expiry - datetime.now(timezone.utc)).total_seconds()
        self.assertGreater(remaining, 3500)
        self.assertLessEqual(remaining, 3600)
        before = self.rows("SELECT password_hash FROM accounts WHERE id='person'")[0][0]

        serializer = URLSafeSerializer(SECRET, salt="jext-password-recovery-v1", signer_kwargs={"digest_method": sha256})
        payload = serializer.loads(challenge)
        for invalid in (challenge + "x", serializer.dumps({**payload, "purpose": "invitation"}),
                        serializer.dumps({**payload, "account_id": "inactive"})):
            self.assertNotEqual(self.redeem(invalid).json()["outcome"], "confirmed")
        self.assertEqual(self.rows("SELECT consumed FROM authentication_challenges"), [(0,)])
        self.assertEqual(self.rows("SELECT password_hash FROM accounts WHERE id='person'")[0][0], before)

        with sqlite3.connect(self.database) as db:
            db.execute("CREATE TRIGGER fail_uc5_password BEFORE UPDATE OF password_hash ON accounts "
                       "BEGIN SELECT RAISE(ABORT, 'password write failed'); END")
        self.assertEqual(self.redeem(challenge).status_code, 500)
        self.assertEqual(self.rows("SELECT consumed FROM authentication_challenges"), [(0,)])
        self.assertEqual(self.rows("SELECT password_hash FROM accounts WHERE id='person'")[0][0], before)
        with sqlite3.connect(self.database) as db:
            db.execute("DROP TRIGGER fail_uc5_password")
        with patch.object(authentication, "validateRecoveryChallenge", wraps=authentication.validateRecoveryChallenge) as validation:
            self.assertEqual(self.redeem(challenge).json(), {"outcome": "confirmed"})
        self.assertEqual(validation.call_args.args[0], challenge)
        self.assertEqual(self.redeem(challenge).json(), {"outcome": "rejected"})
        updated_hash = self.rows("SELECT password_hash FROM accounts WHERE id='person'")[0][0]
        self.assertTrue(self.hasher.verify(updated_hash, "replacement password"))
        with self.assertRaises(VerifyMismatchError):
            self.hasher.verify(updated_hash, ORIGINAL_PASSWORD)

    def test_issuance_persistence_failure_does_not_disclose_eligibility(self):
        with sqlite3.connect(self.database) as db:
            db.execute("CREATE TRIGGER fail_uc5_issuance BEFORE INSERT ON authentication_challenges "
                       "BEGIN SELECT RAISE(ABORT, 'challenge write failed'); END")
        unknown = self.issue("unknown@example.test")
        eligible = self.issue()
        self.assertEqual((eligible.status_code, eligible.json()), (unknown.status_code, unknown.json()))
        self.assertEqual(self.rows("SELECT * FROM authentication_challenges"), [])
        self.assertTrue(self.smtp.messages.empty())

    def test_expiry_delivery_failure_and_competing_redemptions(self):
        expired = RecoveryChallengeServerRecord("expired", "person", datetime.now(timezone.utc) - timedelta(seconds=1), False)
        with sqlite3.connect(self.database) as db:
            db.execute("INSERT INTO authentication_challenges VALUES (?, ?, ?, 0)",
                       (expired.id, expired.account_id, expired.expires_at_utc.isoformat()))
        before = self.rows("SELECT password_hash FROM accounts WHERE id='person'")[0][0]
        self.assertEqual(self.redeem(sign_recovery_reference(SECRET, expired)).json(), {"outcome": "rejected"})
        self.assertEqual(self.rows("SELECT consumed FROM authentication_challenges WHERE id='expired'"), [(0,)])
        self.assertEqual(self.rows("SELECT password_hash FROM accounts WHERE id='person'")[0][0], before)

        with patch.dict(os.environ, {"BACKEND_AUTH_LINK_ORIGIN": "http://insecure.test"}):
            self.assertEqual(self.issue().json(), {"outcome": "confirmed"})
        self.assertEqual(len(self.rows("SELECT id FROM authentication_challenges")), 2)
        self.assertTrue(self.smtp.messages.empty())

        # Reserve a separate address without listening so the real SMTP
        # connection is refused and no other process can claim the endpoint.
        with socket.socket() as unavailable:
            unavailable_address = f"127.78.{secrets.randbelow(254) + 1}.{secrets.randbelow(254) + 1}"
            unavailable.bind((unavailable_address, self.smtp_port))
            with patch.dict(os.environ, {"BACKEND_SMTP_HOST": unavailable_address}):
                self.assertEqual(self.issue().json(), {"outcome": "confirmed"})
        self.assertEqual(len(self.rows("SELECT id FROM authentication_challenges")), 3)
        self.assertTrue(self.smtp.messages.empty())

        self.assertEqual(self.issue().json(), {"outcome": "confirmed"})
        challenge = self.challenge_from_link(self.receive_link())
        barrier = threading.Barrier(2)
        def attempt(password):
            barrier.wait(timeout=5)
            return self.redeem(challenge, password)
        with ThreadPoolExecutor(max_workers=2) as pool:
            results = list(pool.map(attempt, ("first replacement", "second replacement")))
        outcomes = [response.json().get("outcome") for response in results if response.status_code == 200]
        self.assertEqual(outcomes.count("confirmed"), 1)
        # A concurrent SQLite write can fail without a confirmed outcome;
        # it must never create a second confirmed redemption.
        self.assertTrue(all((response.status_code == 200 and response.json()["outcome"] in ("confirmed", "rejected"))
                            or response.status_code == 500 for response in results),
                        [(response.status_code, response.text) for response in results])
        final_hash = self.rows("SELECT password_hash FROM accounts WHERE id='person'")[0][0]
        matches: list[bool] = []
        for password in ("first replacement", "second replacement"):
            try:
                matches.append(self.hasher.verify(final_hash, password))
            except VerifyMismatchError:
                matches.append(False)
        self.assertEqual(matches.count(True), 1)
        self.assertEqual(self.redeem(challenge).json(), {"outcome": "rejected"})

    def test_browser_request_link_redemption_and_sign_in(self):
        api_port, web_port = local_port(), local_port()
        while api_port == web_port:
            web_port = local_port()
        origin = f"https://127.0.0.1:{web_port}"
        cert, key = self.directory / "cert.pem", self.directory / "key.pem"
        subprocess.run(["openssl", "req", "-x509", "-newkey", "rsa:2048", "-nodes", "-days", "1",
                        "-subj", "/CN=localhost", "-keyout", str(key), "-out", str(cert)],
                       check=True, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=20)
        config = self.directory / "vite.config.mjs"
        config.write_text(f"""import fs from 'node:fs';
export default {{ root: {json.dumps(str(ROOT))}, server: {{ host: '127.0.0.1', port: {web_port}, strictPort: true,
  https: {{ key: fs.readFileSync({json.dumps(str(key))}), cert: fs.readFileSync({json.dumps(str(cert))}) }},
  proxy: {{ '/api': {{ target: 'http://127.0.0.1:{api_port}', xfwd: true,
    configure: proxy => proxy.on('proxyReq', req => req.setHeader('x-forwarded-proto', 'https')) }} }} }} }};""")
        env = dict(os.environ, JEXT_TRUSTED_ORIGINS=origin, BACKEND_AUTH_LINK_ORIGIN=origin,
                   JEXT_UC5_TEST_SMTP_PORT=str(self.smtp_port), PYTHONDONTWRITEBYTECODE="1", PYTHONWARNINGS="ignore")
        app_module = self.directory / "integration_app.py"
        app_module.write_text('''import os
import smtplib
from backend.app import create_app

real_smtp = smtplib.SMTP
def connect_test_relay(host, port, *args, **kwargs):
    if port != 25:
        raise AssertionError("Recovery must use the documented SMTP port")
    return real_smtp(host, int(os.environ["JEXT_UC5_TEST_SMTP_PORT"]), *args, **kwargs)

smtplib.SMTP = connect_test_relay
app = create_app()
''')
        processes = []
        with (self.directory / "servers.log").open("wb") as log:
            try:
                api = subprocess.Popen([sys.executable, "-m", "uvicorn", "integration_app:app", "--app-dir", str(self.directory),
                                        "--host", "127.0.0.1", "--port", str(api_port), "--proxy-headers",
                                        "--forwarded-allow-ips", "127.0.0.1"], cwd=ROOT, env=env, stdout=log, stderr=subprocess.STDOUT)
                processes.append(api)
                await_port(api_port, api)
                vite = subprocess.Popen([str(ROOT / "node_modules/.bin/vite"), "--config", str(config)],
                                        cwd=ROOT, env=env, stdout=log, stderr=subprocess.STDOUT)
                processes.append(vite)
                await_port(web_port, vite)
                with sync_playwright() as driver:
                    browser = driver.chromium.launch(headless=True, args=["--no-sandbox"])
                    try:
                        page = browser.new_page(ignore_https_errors=True)
                        page.set_default_timeout(12000)
                        errors = []
                        failures = []
                        page.on("pageerror", lambda error: errors.append(str(error)))
                        page.on("response", lambda response: failures.append((response.request.method, response.url, response.status))
                                if response.status >= 400 else None)
                        page.goto(origin, wait_until="domcontentloaded")
                        try:
                            email = page.locator('input[type="email"]').last
                            email.fill("invalid address")
                            page.get_by_role("button", name="Request recovery", exact=True).click()
                            page.get_by_text("Enter a valid email address.").wait_for()
                            self.assertEqual(self.rows("SELECT * FROM authentication_challenges"), [])
                            email.fill(EMAIL)
                        except Exception as exc:
                            raise AssertionError(f"Browser did not render recovery: {errors}; {page.content()[:4000]}") from exc
                        with page.expect_response(lambda response: response.url.endswith("/api/account/recovery-requests")) as issuance:
                            page.get_by_role("button", name="Request recovery", exact=True).click()
                        self.assertEqual(issuance.value.status, 200)
                        self.assertEqual(issuance.value.request.post_data_json, {"email": EMAIL})
                        self.assertEqual(issuance.value.json(), {"outcome": "confirmed"})
                        page.get_by_text("If the address is eligible, recovery instructions may be sent. Delivery is not confirmed.").wait_for()
                        link = self.receive_link()
                        challenge = self.challenge_from_link(link)
                        # Open the received email link in a fresh browser page.
                        page.close()
                        page = browser.new_page(ignore_https_errors=True)
                        page.set_default_timeout(12000)
                        page.on("pageerror", lambda error: errors.append(str(error)))
                        page.on("response", lambda response: failures.append((response.request.method, response.url, response.status))
                                if response.status >= 400 else None)
                        page.goto(link, wait_until="domcontentloaded")
                        self.assertEqual(page.get_by_label("Invitation or recovery challenge").input_value(), challenge)
                        page.get_by_role("button", name="Set password").click()
                        page.get_by_text("Enter a replacement password.").wait_for()
                        self.assertEqual(self.rows("SELECT consumed FROM authentication_challenges"), [(0,)])
                        page.get_by_label("New password").fill("browser replacement password")
                        with page.expect_response(lambda response: response.url.endswith("/api/account/recovery-redemptions")) as redemption:
                            page.get_by_role("button", name="Set password").click()
                        self.assertEqual(redemption.value.status, 200)
                        self.assertEqual(redemption.value.request.post_data_json,
                                         {"challenge": challenge, "password": "browser replacement password"})
                        self.assertEqual(redemption.value.json(), {"outcome": "confirmed"})
                        self.assertEqual(self.rows("SELECT account_id, consumed FROM authentication_challenges"), [("person", 1)])
                        verifier = self.rows("SELECT password_hash FROM accounts WHERE id='person'")[0][0]
                        self.assertTrue(self.hasher.verify(verifier, "browser replacement password"))
                        page.get_by_text("Password reset confirmed.").wait_for()
                        page.get_by_role("button", name="Set password").click()
                        page.get_by_text("The recovery request could not be completed.").wait_for()
                        self.assertEqual(errors, [])
                        # Anonymous session discovery legitimately returns 401.
                        self.assertTrue(all(method == "GET" and url.endswith("/api/session") and status == 401
                                            for method, url, status in failures), failures)
                        page.locator('input[type="email"]').first.fill(EMAIL)
                        page.locator('input[autocomplete="current-password"]').fill("browser replacement password")
                        with page.expect_response(lambda response: response.url.endswith("/api/session/sign-in")) as sign_in:
                            page.get_by_role("button", name="Sign in", exact=True).click()
                        self.assertEqual(sign_in.value.status, 200)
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
