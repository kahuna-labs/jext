"""UC-6: sign-in through the actual FastAPI/SQLite application and browser.

Run: LD_LIBRARY_PATH=<sqlite-3.51.3-lib> python -m unittest discover -s tests -p 'test_uc6_account_sign_in.py'

UC-6 actor and starting state: an unauthenticated user, active and inactive
accounts, and initially no workspace membership for the active account.
Evidence by flow step:
1-2. The browser test captures the entered credentials, TOTP and attempt ID.
3. The authentication producer receives the credentials. HTTP checks cover
   MFA, durable rate limits and session persistence on success and failure.
4. Browser confirmation matches the submitted session; HTTP checks establish
   that workspace discovery and membership are separately authorized.
"""
import base64
from datetime import datetime, timedelta, timezone
from hashlib import sha256
import hmac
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
from fastapi.testclient import TestClient
from playwright.sync_api import sync_playwright
import pyotp

from backend.app import create_app
from backend.config.runtime_contracts import SQLITE_MIGRATION_CHECKSUMS

ROOT = Path(__file__).resolve().parents[1]
ORIGIN = "https://jext.test"
EMAIL = "person@example.test"
PASSWORD = "account sign in password"
TOTP_SECRET = b"JBSWY3DPEHPK3PXP"


def free_port():
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        return sock.getsockname()[1]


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


class AccountSignInTest(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(prefix="jext-uc6-")
        self.addCleanup(self.temp.cleanup)
        self.directory = Path(self.temp.name)
        self.database = self.directory / "workspace.sqlite"
        password_hash = PasswordHasher(type=Type.ID).hash(PASSWORD)
        with sqlite3.connect(self.database) as db:
            for name in ("sqlite_schema.sql", "sqlite_project_workflow_rules_schema.sql"):
                db.executescript((ROOT / "backend/persistence" / name).read_text())
            db.executemany("INSERT INTO schema_migrations VALUES (?, ?)", SQLITE_MIGRATION_CHECKSUMS.items())
            db.executemany("INSERT INTO accounts VALUES (?, ?, ?, ?, ?, 0)", [
                ("person", "Person", EMAIL, password_hash, 1),
                ("inactive", "Inactive", "inactive@example.test", password_hash, 0),
            ])
            db.execute("INSERT INTO workspaces VALUES ('w1', 'Private workspace', 40, 0)")
        self.env = {
            "JEXT_DATABASE_PATH": str(self.database),
            "JEXT_TRUSTED_ORIGINS": ORIGIN,
            "JEXT_SESSION_COOKIE_NAME": "jext_session",
            "JEXT_SESSION_CSRF_SECRET": base64.urlsafe_b64encode(b"x" * 32).rstrip(b"=").decode(),
            "JEXT_SESSION_LIFETIME_SECONDS": "3600",
            "JEXT_RECOVERY_LIFETIME_SECONDS": "3600",
            "JEXT_ALLOCATION_CHOICES_PATH": "/api/workspaces/{workspace_id}/allocation-choices",
        }
        self.client = self.new_client()

    def new_client(self):
        with patch.dict(os.environ, self.env):
            app = create_app()
        client = TestClient(app, base_url=ORIGIN, raise_server_exceptions=False)
        client.__enter__()
        self.addCleanup(client.__exit__, None, None, None)
        return client

    def rows(self, query, args=()):
        with sqlite3.connect(self.database) as db:
            return db.execute(query, args).fetchall()

    def sign_in(self, email=EMAIL, password=PASSWORD, attempt="attempt-1", totp=None, client=None):
        body = {"email": email, "password": password, "attemptId": attempt}
        if totp is not None:
            body["totp"] = totp
        return (client or self.client).post("/api/session/sign-in", headers={"Origin": ORIGIN}, json=body)

    def test_authentication_session_transport_and_separate_authorization(self):
        for email, password in ((EMAIL, "wrong"), (EMAIL.upper(), PASSWORD), ("missing@example.test", PASSWORD),
                                ("inactive@example.test", PASSWORD)):
            response = self.sign_in(email, password)
            self.assertEqual(response.status_code, 401, response.text)
            self.assertNotIn("set-cookie", response.headers)
        self.assertEqual(self.rows("SELECT id FROM account_sessions"), [])

        controller = next(route.endpoint.__self__ for route in self.client.app.routes
                          if getattr(route, "path", None) == "/api/session/sign-in")
        authentication = controller._authentication
        with patch.object(authentication, "verifyCredentials", wraps=authentication.verifyCredentials) as verify:
            response = self.sign_in(attempt="browser-attempt")
        credentials = verify.call_args.args[0]
        self.assertEqual((credentials.email, credentials.password, credentials.totp), (EMAIL, PASSWORD, None))
        self.assertEqual(response.status_code, 200, response.text)
        identity = response.json()
        self.assertEqual(set(identity), {"accountId", "sessionId", "originatingAttemptId"})
        self.assertEqual((identity["accountId"], identity["originatingAttemptId"]), ("person", "browser-attempt"))
        self.assertEqual(response.headers["cache-control"], "no-store")
        expected_csrf = base64.urlsafe_b64encode(
            hmac.digest(b"x" * 32, identity["sessionId"].encode(), "sha256")
        ).rstrip(b"=").decode()
        self.assertEqual(response.headers["x-csrf-token"], expected_csrf)
        cookie = response.headers["set-cookie"].lower()
        self.assertTrue(cookie.startswith("jext_session="))
        for attribute in ("secure", "httponly", "samesite=lax"):
            self.assertIn(attribute, cookie)
        stored = self.rows("SELECT id, account_id, originating_attempt_id, token_digest FROM account_sessions")
        self.assertEqual(stored[0][:3], (identity["sessionId"], "person", "browser-attempt"))
        token = self.client.cookies.get("jext_session")
        assert token is not None
        self.assertEqual(stored[0][3], sha256(token.encode()).hexdigest())
        for secret in (token, PASSWORD, expected_csrf):
            self.assertNotIn(secret, response.text)
        read = self.client.get("/api/session", headers={"Origin": ORIGIN})
        self.assertEqual(read.status_code, 200, read.text)
        self.assertEqual(read.json(), identity)
        self.assertEqual(read.headers["x-csrf-token"], response.headers["x-csrf-token"])
        self.assertEqual(read.headers["cache-control"], "no-store")
        self.assertEqual(self.client.get("/api/session").status_code, 403)
        self.assertEqual(self.client.get("/api/session", headers={"Sec-Fetch-Site": "same-origin"}).status_code, 200)
        self.assertEqual(self.client.get("/api/session", headers={"Sec-Fetch-Site": "cross-site"}).status_code, 403)
        with TestClient(self.client.app, base_url=ORIGIN, raise_server_exceptions=False) as anonymous:
            self.assertEqual(anonymous.get("/api/session", headers={"Origin": ORIGIN}).status_code, 401)
            anonymous.cookies.set("jext_session", "invalid")
            self.assertEqual(anonymous.get("/api/session", headers={"Origin": ORIGIN}).status_code, 401)
        with TestClient(self.client.app, base_url="https://other.test", raise_server_exceptions=False) as untrusted:
            self.assertEqual(untrusted.get("/api/session", headers={"Sec-Fetch-Site": "same-origin"}).status_code, 403)
        choices = self.client.get("/api/workspaces/discovery")
        self.assertEqual(choices.status_code, 200, choices.text)
        self.assertEqual(choices.json()["workspaces"], [])
        self.assertEqual(self.client.get("/api/workspaces/w1/discovery").status_code, 401)
        # Membership alone does not provide the separate discovery capability.
        with sqlite3.connect(self.database) as db:
            db.execute("INSERT INTO workspace_memberships VALUES ('w1', 'person', 1, NULL)")
        self.assertEqual(self.client.get("/api/workspaces/discovery").json()["workspaces"], [])
        denied = self.client.get("/api/workspaces/w1/discovery")
        self.assertEqual(denied.status_code, 200, denied.text)
        self.assertEqual(denied.json()["outcome"], "denied")
        with sqlite3.connect(self.database) as db:
            db.execute("INSERT INTO roles VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
                       ("discovery", "w1", "Discovery", None, "workspace", "w1", json.dumps(["workspace_discover"]), 0))
            db.execute("INSERT INTO role_bindings VALUES (?, ?, ?, ?, ?, ?)",
                       ("w1", "discovery", "account", "person", "workspace", "w1"))
        allowed = self.client.get("/api/workspaces/discovery")
        self.assertEqual(allowed.status_code, 200, allowed.text)
        self.assertEqual([row["id"] for row in allowed.json()["workspaces"]], ["w1"])
        with sqlite3.connect(self.database) as db:
            db.execute("UPDATE workspace_memberships SET active=0 WHERE workspace_id='w1' AND account_id='person'")
        self.assertEqual(self.client.get("/api/workspaces/w1/discovery").status_code, 401)
        self.assertEqual(self.client.get("/api/session", headers={"Origin": ORIGIN}).status_code, 200)

    def test_origin_transport_validation_and_failed_persistence(self):
        body = {"email": EMAIL, "password": PASSWORD, "attemptId": "policy"}
        self.assertEqual(self.client.post("/api/session/sign-in", json=body).status_code, 403)
        self.assertEqual(self.client.post("/api/session/sign-in", headers={"Origin": "https://other.test"}, json=body).status_code, 403)
        with TestClient(self.client.app, base_url="http://jext.test", raise_server_exceptions=False) as http:
            self.assertEqual(http.post("/api/session/sign-in", headers={"Origin": ORIGIN}, json=body).status_code, 403)
        self.assertEqual(self.client.post("/api/session/sign-in", headers={"Origin": ORIGIN}, json={**body, "password": ""}).status_code, 422)
        self.assertEqual(self.rows("SELECT id FROM account_sessions"), [])
        with sqlite3.connect(self.database) as db:
            db.execute("UPDATE accounts SET active=1, password_hash=? WHERE id='inactive'",
                       (PasswordHasher(type=Type.I).hash(PASSWORD),))
        legacy = self.sign_in(email="inactive@example.test")
        self.assertEqual(legacy.status_code, 503, legacy.text)
        self.assertNotIn("set-cookie", legacy.headers)
        self.assertEqual(self.rows("SELECT id FROM account_sessions"), [])
        with sqlite3.connect(self.database) as db:
            db.execute("CREATE TRIGGER uc6_reject_session BEFORE INSERT ON account_sessions BEGIN SELECT RAISE(ABORT, 'write failed'); END")
        failed = self.sign_in()
        self.assertGreaterEqual(failed.status_code, 500)
        self.assertNotIn("set-cookie", failed.headers)
        self.assertEqual(self.rows("SELECT id FROM account_sessions"), [])

    def test_totp_and_durable_failure_limit(self):
        with sqlite3.connect(self.database) as db:
            db.execute("INSERT INTO account_mfa_credentials VALUES (?, ?)", ("person", TOTP_SECRET))
        for totp in (None, "not-a-code"):
            rejected = self.sign_in(totp=totp)
            self.assertEqual(rejected.status_code, 401)
            self.assertNotIn("set-cookie", rejected.headers)
        self.assertEqual(self.rows("SELECT id FROM account_sessions"), [])
        code = pyotp.TOTP(TOTP_SECRET.decode()).now()
        success = self.sign_in(attempt="mfa", totp=code)
        self.assertEqual(success.status_code, 200, success.text)
        self.assertEqual(success.json()["originatingAttemptId"], "mfa")
        self.assertEqual(self.rows("SELECT * FROM authentication_rate_limits WHERE bucket_key=?", (sha256(EMAIL.encode()).hexdigest(),)), [])
        with sqlite3.connect(self.database) as db:
            db.execute("DELETE FROM account_mfa_credentials WHERE account_id='person'")
        for _ in range(5):
            self.assertEqual(self.sign_in(password="wrong").status_code, 401)
        restarted = self.new_client()
        self.assertEqual(self.sign_in(attempt="blocked", client=restarted).status_code, 401)
        self.assertEqual(self.rows("SELECT attempt_count FROM authentication_rate_limits WHERE bucket_key=?", (sha256(EMAIL.encode()).hexdigest(),)), [(6,)])
        self.assertEqual(len(self.rows("SELECT id FROM account_sessions")), 1)
        with sqlite3.connect(self.database) as db:
            db.execute("UPDATE authentication_rate_limits SET window_start_utc=?", ((datetime.now(timezone.utc) - timedelta(minutes=16)).isoformat(),))
        self.assertEqual(self.sign_in(attempt="after-window", client=restarted).status_code, 200)
        self.assertEqual(self.rows("SELECT * FROM authentication_rate_limits"), [])

    def test_browser_form_and_session_confirmation(self):
        with sqlite3.connect(self.database) as db:
            db.execute("INSERT INTO account_mfa_credentials VALUES (?, ?)", ("person", TOTP_SECRET))
        api_port, web_port = free_port(), free_port()
        while api_port == web_port:
            web_port = free_port()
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
        env = dict(os.environ, **self.env)
        env.update(JEXT_TRUSTED_ORIGINS=origin, PYTHONDONTWRITEBYTECODE="1")
        processes = []
        sensitive_values = [PASSWORD, TOTP_SECRET.decode(), self.env["JEXT_SESSION_CSRF_SECRET"]]
        with (self.directory / "servers.log").open("wb") as log:
            try:
                dist = os.environ.get("JEXT_UC6_DIST")
                if dist:
                    app_module = self.directory / "integration_app.py"
                    app_module.write_text("from fastapi.staticfiles import StaticFiles\nfrom backend.app import create_app\n"
                                          f"app = create_app()\napp.mount('/', StaticFiles(directory={dist!r}, html=True), name='frontend')\n")
                    api = subprocess.Popen([sys.executable, "-m", "uvicorn", "integration_app:app", "--app-dir", str(self.directory),
                        "--host", "127.0.0.1", "--port", str(web_port), "--ssl-keyfile", str(key), "--ssl-certfile", str(cert),
                        "--timeout-graceful-shutdown", "5"], cwd=ROOT, env=env, stdout=log, stderr=subprocess.STDOUT)
                    processes.append(api)
                    await_port(web_port, api)
                else:
                    api = subprocess.Popen([sys.executable, "-m", "uvicorn", "backend.app:create_app", "--factory",
                        "--host", "127.0.0.1", "--port", str(api_port), "--proxy-headers", "--forwarded-allow-ips", "127.0.0.1",
                        "--timeout-graceful-shutdown", "5"], cwd=ROOT, env=env, stdout=log, stderr=subprocess.STDOUT)
                    processes.append(api)
                    await_port(api_port, api)
                    vite = subprocess.Popen([str(ROOT / "node_modules/.bin/vite"), "--config", str(config)], cwd=ROOT,
                                            env=env, stdout=log, stderr=subprocess.STDOUT)
                    processes.append(vite)
                    await_port(web_port, vite)
                with sync_playwright() as driver:
                    browser = driver.chromium.launch(headless=True, args=["--no-sandbox", "--disable-dev-shm-usage",
                                                                           "--disable-gpu", "--single-process", "--no-zygote"])
                    try:
                        page = browser.new_page(ignore_https_errors=True)
                        page.set_default_timeout(12000)
                        errors = []
                        page.on("pageerror", lambda error: errors.append(str(error)))
                        page.goto(origin, wait_until="domcontentloaded")
                        page.get_by_role("button", name="Request recovery").wait_for()
                        page.get_by_label("Invitation or recovery challenge").wait_for()
                        page.goto(origin + "/#entry", wait_until="domcontentloaded")
                        page.go_back(wait_until="domcontentloaded")
                        page.reload(wait_until="domcontentloaded")
                        page.get_by_role("button", name="Sign in", exact=True).click()
                        page.get_by_text("Enter your email address.").wait_for()
                        page.get_by_text("Enter your password.").wait_for()
                        self.assertEqual(self.rows("SELECT id FROM account_sessions"), [])
                        page.locator('input[autocomplete="username"]').fill("invalid-address")
                        page.locator('input[autocomplete="current-password"]').fill(PASSWORD)
                        page.get_by_role("button", name="Sign in", exact=True).click()
                        page.get_by_text("Enter a valid email address.").wait_for()
                        self.assertEqual(self.rows("SELECT id FROM account_sessions"), [])
                        page.locator('input[autocomplete="username"]').fill(EMAIL)
                        page.locator('input[autocomplete="current-password"]').fill("   ")
                        page.get_by_role("button", name="Sign in", exact=True).click()
                        page.get_by_text("Enter your password.").wait_for()
                        self.assertEqual(self.rows("SELECT * FROM authentication_rate_limits"), [])
                        page.locator('input[autocomplete="current-password"]').fill(PASSWORD)
                        page.get_by_label("Verification code").fill("abc")
                        page.get_by_role("button", name="Sign in", exact=True).click()
                        page.get_by_text("Enter a six-digit verification code.").wait_for()
                        self.assertEqual(self.rows("SELECT * FROM authentication_rate_limits"), [])
                        page.get_by_label("Verification code").fill("")
                        with page.expect_response(lambda r: r.url.endswith("/api/session/sign-in")) as failed:
                            page.locator('input[autocomplete="current-password"]').press("Enter")
                        self.assertEqual(failed.value.status, 401)
                        page.get_by_text("Sign-in was rejected.").wait_for()
                        verification_code = pyotp.TOTP(TOTP_SECRET.decode()).now()
                        page.get_by_label("Verification code").fill(verification_code)
                        # Delay the real request, then exercise both submit paths
                        # while it is pending. The request still reaches FastAPI.
                        page.evaluate("""() => {
                          const original = window.fetch;
                          const gate = new Promise(resolve => { window.uc6Release = resolve; });
                          window.fetch = (...args) => {
                            if (args[0] instanceof Request && args[0].url.endsWith('/api/session/sign-in')) {
                              return gate.then(() => { window.fetch = original; return original(...args); });
                            }
                            return original(...args);
                          };
                        }""")
                        posts = []
                        page.on("request", lambda req: posts.append(req) if req.url.endswith("/api/session/sign-in") else None)
                        with page.expect_response(lambda r: r.url.endswith("/api/session")) as confirmed:
                            with page.expect_response(lambda r: r.url.endswith("/api/session/sign-in")) as submitted:
                                page.get_by_role("button", name="Sign in", exact=True).click()
                                self.assertTrue(page.get_by_role("button", name="Signing in…").is_disabled())
                                page.locator('input[autocomplete="current-password"]').press("Enter")
                                page.evaluate("window.uc6Release()")
                        self.assertEqual(submitted.value.status, 200)
                        self.assertEqual(confirmed.value.status, 200)
                        self.assertEqual(submitted.value.json(), confirmed.value.json())
                        payload = submitted.value.request.post_data_json
                        self.assertEqual(payload["email"], EMAIL)
                        self.assertEqual(payload["password"], PASSWORD)
                        self.assertEqual(payload["totp"], verification_code)
                        self.assertEqual(payload["attemptId"], submitted.value.json()["originatingAttemptId"])
                        self.assertEqual(submitted.value.json()["accountId"], "person")
                        self.assertIn("jext_session=", confirmed.value.request.all_headers()["cookie"])
                        page.get_by_role("navigation", name="Workspace navigation").wait_for()
                        self.assertEqual(len(posts), 1)
                        self.assertEqual(len(self.rows("SELECT id FROM account_sessions")), 1)
                        self.assertEqual(self.rows("SELECT * FROM workspace_memberships"), [])

                        # A failed dispatch followed by a valid but older session
                        # cannot confirm this new attempt or trigger a retry.
                        old_identity = confirmed.value.json()
                        page.route("**/api/session", lambda route: route.abort())
                        page.reload(wait_until="domcontentloaded")
                        page.get_by_text("Session confirmation is unavailable.").wait_for()
                        page.unroute("**/api/session")
                        page.locator('input[autocomplete="username"]').fill(EMAIL)
                        page.locator('input[autocomplete="current-password"]').fill(PASSWORD)
                        page.get_by_label("Verification code").fill(pyotp.TOTP(TOTP_SECRET.decode()).now())
                        page.route("**/api/session/sign-in", lambda route: route.abort())
                        with page.expect_response(lambda r: r.url.endswith("/api/session")) as prior:
                            page.get_by_role("button", name="Sign in", exact=True).click()
                        self.assertEqual(prior.value.status, 200)
                        self.assertEqual(prior.value.json(), old_identity)
                        page.get_by_text("Sign-in could not be confirmed.").wait_for()
                        self.assertEqual(len(posts), 2)
                        self.assertEqual(len(self.rows("SELECT id FROM account_sessions")), 1)
                        page.unroute_all()

                        # Discard the real POST response after the browser has
                        # received its cookie. The matching stored session read
                        # must resolve the uncertain outcome without resending.
                        page.evaluate("""() => {
                          const original = window.fetch;
                          window.fetch = async (...args) => {
                            const response = await original(...args);
                            if (args[0] instanceof Request && args[0].url.endsWith('/api/session/sign-in')) {
                              window.fetch = original;
                              throw new TypeError('Simulated lost sign-in response');
                            }
                            return response;
                          };
                        }""")
                        page.get_by_label("Verification code").fill(pyotp.TOTP(TOTP_SECRET.decode()).now())
                        with page.expect_response(lambda r: r.url.endswith("/api/session")) as recovered:
                            with page.expect_response(lambda r: r.url.endswith("/api/session/sign-in")) as committed:
                                page.get_by_role("button", name="Sign in", exact=True).click()
                        self.assertEqual(committed.value.status, 200)
                        self.assertEqual(recovered.value.status, 200)
                        sign_in_body = committed.value.request.post_data_json
                        assert sign_in_body is not None
                        self.assertEqual(sign_in_body["attemptId"], recovered.value.json()["originatingAttemptId"])
                        self.assertNotEqual(recovered.value.json()["originatingAttemptId"], old_identity["originatingAttemptId"])
                        self.assertEqual(self.rows("SELECT account_id FROM account_sessions WHERE id=?", (recovered.value.json()["sessionId"],)), [("person",)])
                        page.get_by_role("navigation", name="Workspace navigation").wait_for()
                        self.assertEqual(len(posts), 3)
                        self.assertEqual(len(self.rows("SELECT id FROM account_sessions")), 2)
                        # A real unavailable discovery decision must remain visible
                        # after sign-in and must not select an undisclosed workspace.
                        with sqlite3.connect(self.database) as db:
                            db.execute("INSERT INTO workspace_memberships VALUES ('w1', 'person', 1, 40)")
                            db.execute("INSERT INTO roles VALUES ('r', 'w1', 'Role', 'delivery_manager', 'workspace', 'w1', ?, 0)",
                                       (json.dumps(["workspace_discover"]),))
                            db.execute("INSERT INTO role_bindings VALUES ('w1', 'r', 'account', 'person', 'workspace', 'w1')")
                            db.execute("INSERT INTO security_policies VALUES ('invalid-policy', 'w1', 'workspace', 'w1', '{\"unknown\":true}', 0)")
                        page.reload(wait_until="domcontentloaded")
                        page.get_by_text("Workspace initialization could not be completed.").wait_for()
                        self.assertEqual(page.get_by_text("Private workspace", exact=True).count(), 0)
                        self.assertEqual(errors, [])
                        sensitive_values.extend(cookie["value"] for cookie in page.context.cookies()
                                                if cookie["name"] == "jext_session")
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
        server_log = (self.directory / "servers.log").read_text()
        self.assertTrue(all(value not in server_log for value in sensitive_values),
                        "Sensitive authentication data appeared in server logs")


if __name__ == "__main__":
    unittest.main()
