"""UC-9: session inspection and revocation against the real ASGI app and SQLite.

Run with the documented backend/test dependencies and SQLite >= 3.51.3:
python -m unittest discover -s tests -p 'test_uc9_account_session_revocation.py'

UC-9 actors and starting state: a signed-in AccountHolder with multiple own
sessions and a signed-in WorkspaceAdministrator with an in-scope target.
Evidence by flow step:
1-2. Browser checks inspect own and administrative sessions and capture each
   scoped request, session cookie and CSRF evidence.
3. HTTP checks trace inspection through the authorization producer and content
   retrieval controller. Browser checks apply per-session decisions.
4. Revocation, logout and denial checks verify the target's persisted session
   state and subsequent protected access, including transaction failure.
"""
import base64
from datetime import datetime, timedelta, timezone
import json
import os
from pathlib import Path
import socket
import sqlite3
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from unittest.mock import patch

from argon2 import PasswordHasher
from fastapi.testclient import TestClient
import httpx
from playwright.sync_api import sync_playwright

from backend.app import create_app
from backend.config.runtime_contracts import SQLITE_MIGRATION_CHECKSUMS

ROOT = Path(__file__).resolve().parents[1]
ORIGIN = "https://jext.test"
PASSWORD = "session test password"
ADMIN_CAPS = ["workspace_discover", "administration_choices_read", "workspace_account_read", "session_inspect", "session_revoke", "live_subscribe"]


class SessionRevocationIntegration(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(prefix="jext-uc9-")
        self.addCleanup(self.temp.cleanup)
        self.database = Path(self.temp.name) / "workspace.sqlite"
        password_hash = PasswordHasher().hash(PASSWORD)
        with sqlite3.connect(self.database) as db:
            for name in ("sqlite_schema.sql", "sqlite_project_workflow_rules_schema.sql"):
                db.executescript((ROOT / "backend/persistence" / name).read_text())
            db.executemany("INSERT INTO schema_migrations VALUES (?, ?)", SQLITE_MIGRATION_CHECKSUMS.items())
            db.executemany("INSERT INTO workspaces VALUES (?, ?, 40, 0)", [("w1", "First"), ("w2", "Second")])
            db.executemany("INSERT INTO accounts VALUES (?, ?, ?, ?, 1, 0)", [
                (account, account.title(), f"{account}@example.test", password_hash)
                for account in ("admin", "person", "outsider")
            ])
            db.executemany("INSERT INTO workspace_memberships VALUES (?, ?, 1, NULL)",
                           [("w1", "admin"), ("w1", "person"), ("w2", "outsider")])
            db.execute("INSERT INTO roles VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
                       ("role", "w1", "Admin", "workspace_administrator", "workspace", "w1", json.dumps(ADMIN_CAPS), 0))
            db.execute("INSERT INTO role_bindings VALUES (?, ?, ?, ?, ?, ?)",
                       ("w1", "role", "account", "admin", "workspace", "w1"))
        self.env = {
            "JEXT_DATABASE_PATH": str(self.database), "JEXT_TRUSTED_ORIGINS": ORIGIN,
            "JEXT_SESSION_COOKIE_NAME": "jext_session",
            "JEXT_SESSION_CSRF_SECRET": base64.urlsafe_b64encode(b"x" * 32).rstrip(b"=").decode(),
            "JEXT_SESSION_LIFETIME_SECONDS": "3600", "JEXT_RECOVERY_LIFETIME_SECONDS": "3600",
            "JEXT_ALLOCATION_CHOICES_PATH": "/api/workspaces/{workspace_id}/allocation-choices",
        }
        with patch.dict(os.environ, self.env):
            self.app = create_app()
        self.admin, self.admin_id, self.admin_csrf = self.login("admin", "admin")
        self.person, self.person_id, self.person_csrf = self.login("person", "person")
        self.other, self.other_id, self.other_csrf = self.login("person", "other")
        self.outsider, self.outsider_id, self.outsider_csrf = self.login("outsider", "outsider")

    def login(self, account, attempt):
        client = TestClient(self.app, base_url=ORIGIN, raise_server_exceptions=False)
        client.__enter__()
        self.addCleanup(client.__exit__, None, None, None)
        response = client.post("/api/session/sign-in", headers={"Origin": ORIGIN}, json={
            "email": f"{account}@example.test", "password": PASSWORD, "attemptId": attempt,
        })
        self.assertEqual(response.status_code, 200, response.text)
        return client, response.json()["sessionId"], response.headers["X-CSRF-Token"]

    def caps(self, values):
        with sqlite3.connect(self.database) as db:
            db.execute("UPDATE roles SET capability_ids=? WHERE id='role'", (json.dumps(values),))

    def stored(self, session_id):
        with sqlite3.connect(self.database) as db:
            return db.execute("SELECT revoked FROM account_sessions WHERE id=?", (session_id,)).fetchone()[0]

    def test_own_session_inspection_and_revocation(self):
        response = self.person.get("/api/account/sessions")
        self.assertEqual(response.status_code, 200, response.text)
        rows = {row["sessionId"]: row for row in response.json()}
        self.assertEqual(set(rows), {self.person_id, self.other_id})
        for row in rows.values():
            self.assertEqual(set(row), {"sessionId", "revoked", "expiresAtUtc", "revocationDecision"})
            self.assertEqual((row["revoked"], row["revocationDecision"]), (False, "allowed"))
        path = f"/api/account/sessions/{self.other_id}"
        self.assertEqual(self.person.delete(path).status_code, 403)
        self.assertEqual(self.person.delete(path, headers={"X-CSRF-Token": self.other_csrf}).status_code, 403)
        self.assertEqual(self.person.delete(f"/api/account/sessions/{self.outsider_id}",
                                           headers={"X-CSRF-Token": self.person_csrf}).status_code, 403)
        self.assertEqual(self.stored(self.other_id), 0)
        result = self.person.delete(path, headers={"X-CSRF-Token": self.person_csrf})
        self.assertEqual(result.status_code, 200, result.text)
        self.assertEqual(result.json(), {"sessionId": self.other_id, "revoked": True})
        self.assertEqual(self.stored(self.other_id), 1)
        self.assertEqual(self.other.get("/api/account/profile").status_code, 401)
        self.assertEqual(self.person.get("/api/account/profile").status_code, 200)
        rows = {row["sessionId"]: row for row in self.person.get("/api/account/sessions").json()}
        self.assertTrue(rows[self.other_id]["revoked"])
        result = self.person.delete(f"/api/account/sessions/{self.person_id}", headers={"X-CSRF-Token": self.person_csrf})
        self.assertEqual(result.status_code, 200, result.text)
        self.assertEqual(self.person.get("/api/session", headers={"Origin": ORIGIN}).status_code, 401)
        self.assertEqual(self.person.get("/api/account/profile").status_code, 401)

    def test_administrative_inspection_and_revocation_are_separate(self):
        path = "/api/workspaces/w1/accounts/person/sessions"
        self.caps([cap for cap in ADMIN_CAPS if cap != "session_revoke"])
        controller = next(route.endpoint.__self__ for route in self.app.routes
                          if getattr(route, "path", None) == "/api/workspaces/{workspace_id}/accounts/{account_id}/sessions")
        authorization = controller._authorization
        content = controller._authorized_content
        with patch.object(authorization, "authorizeSessionInspection", wraps=authorization.authorizeSessionInspection) as inspect, \
             patch.object(content, "readSessions", wraps=content.readSessions) as read_sessions:
            response = self.admin.get(path)
        inspection_context = inspect.call_args.args[1]
        self.assertEqual((inspection_context.account_id, inspection_context.workspace_id), ("admin", "w1"))
        self.assertEqual(inspect.call_args.args[2:], ("w1", "person"))
        self.assertEqual(read_sessions.await_count, 1)
        self.assertEqual(read_sessions.await_args.args[1:], ("person", "w1"))
        self.assertEqual(response.status_code, 200, response.text)
        rows = {row["sessionId"]: row for row in response.json()}
        self.assertEqual(set(rows), {self.person_id, self.other_id})
        self.assertTrue(all(row["revocationDecision"] == "denied" for row in rows.values()))
        self.assertEqual(self.admin.delete(f"{path}/{self.person_id}", headers={"X-CSRF-Token": self.admin_csrf}).status_code, 403)
        self.assertEqual(self.stored(self.person_id), 0)
        self.caps([cap for cap in ADMIN_CAPS if cap != "session_inspect"])
        self.assertEqual(self.admin.get(path).status_code, 403)
        response = self.admin.delete(f"{path}/{self.other_id}", headers={"X-CSRF-Token": self.admin_csrf})
        self.assertEqual(response.status_code, 200, response.text)
        self.assertEqual(self.other.get("/api/account/profile").status_code, 401)
        self.caps(ADMIN_CAPS)
        self.assertIn(self.admin.get("/api/workspaces/w1/accounts/outsider/sessions").status_code, (403, 404))
        self.assertIn(self.admin.delete(f"/api/workspaces/w1/accounts/outsider/sessions/{self.outsider_id}",
                                        headers={"X-CSRF-Token": self.admin_csrf}).status_code, (403, 404))
        self.assertEqual(self.stored(self.outsider_id), 0)
        self.assertEqual(self.person.get(f"/api/workspaces/w1/accounts/admin/sessions").status_code, 403)
        self.assertEqual(self.admin.delete(f"{path}/{self.person_id}", headers={"X-CSRF-Token": "wrong"}).status_code, 403)
        response = self.admin.get(path)
        self.assertEqual(response.status_code, 200, response.text)
        self.assertTrue(all(row["revocationDecision"] == "allowed" for row in response.json()))
        with patch.object(authorization, "authorizeSessionRevocation", wraps=authorization.authorizeSessionRevocation) as revoke:
            response = self.admin.delete(f"{path}/{self.person_id}", headers={"X-CSRF-Token": self.admin_csrf})
        revocation_context = revoke.call_args.args[1]
        self.assertEqual((revocation_context.account_id, revocation_context.workspace_id), ("admin", "w1"))
        self.assertEqual(revoke.call_args.args[2:], ("w1", "person", self.person_id))
        self.assertEqual(response.status_code, 200, response.text)
        self.assertEqual(response.json(), {"sessionId": self.person_id, "revoked": True})
        self.assertEqual(self.person.get("/api/account/profile").status_code, 401)
        self.assertEqual(self.admin.get("/api/account/profile").status_code, 200)
        self.assertEqual(self.other.get("/api/account/profile").status_code, 401)

    def test_expired_inactive_and_uncommitted_sessions_fail_closed(self):
        with sqlite3.connect(self.database) as db:
            db.execute("UPDATE account_sessions SET expires_at_utc=? WHERE id=?",
                       ((datetime.now(timezone.utc) - timedelta(seconds=1)).isoformat(), self.other_id))
            db.execute("UPDATE accounts SET active=0 WHERE id='outsider'")
            db.execute("CREATE TRIGGER reject_uc9_revoke BEFORE UPDATE OF revoked ON account_sessions "
                       "BEGIN SELECT RAISE(ABORT, 'revocation unavailable'); END")
        self.assertEqual(self.other.get("/api/account/profile").status_code, 401)
        self.assertEqual(self.outsider.get("/api/account/profile").status_code, 401)
        response = self.person.delete(f"/api/account/sessions/{self.person_id}", headers={"X-CSRF-Token": self.person_csrf})
        self.assertGreaterEqual(response.status_code, 500)
        self.assertEqual(self.stored(self.person_id), 0)
        self.assertEqual(self.person.get("/api/account/profile").status_code, 200)

    def test_browser_account_administration_and_logout(self):
        extra_admin, extra_admin_id, _ = self.login("admin", "extra-admin")
        def free_port():
            with socket.socket() as listener:
                listener.bind(("127.0.0.1", 0))
                return listener.getsockname()[1]

        api_port, web_port = free_port(), free_port()
        while api_port == web_port:
            web_port = free_port()
        origin = f"https://127.0.0.1:{web_port}"
        directory = Path(self.temp.name)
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
        env = dict(os.environ)
        env.update(self.env)
        env.update(JEXT_TRUSTED_ORIGINS=origin, PYTHONDONTWRITEBYTECODE="1", PYTHONWARNINGS="ignore")
        processes = []
        log = (directory / "servers.log").open("w+")
        stream = None
        try:
            dist = os.environ.get("JEXT_UC9_DIST")
            if dist:
                app_module = directory / "integration_app.py"
                app_module.write_text("from fastapi.staticfiles import StaticFiles\nfrom backend.app import create_app\n"
                                      f"app = create_app()\napp.mount('/', StaticFiles(directory={dist!r}, html=True), name='frontend')\n")
                processes.append(subprocess.Popen([sys.executable, "-m", "uvicorn", "integration_app:app", "--app-dir", str(directory),
                    "--host", "127.0.0.1", "--port", str(web_port), "--ssl-keyfile", str(key), "--ssl-certfile", str(cert),
                    "--timeout-graceful-shutdown", "5"], cwd=ROOT, env=env, stdout=log, stderr=subprocess.STDOUT))
                ports = (web_port,)
                live_origin = origin
            else:
                processes.append(subprocess.Popen([sys.executable, "-m", "uvicorn", "backend.app:create_app", "--factory",
                    "--host", "127.0.0.1", "--port", str(api_port), "--proxy-headers", "--forwarded-allow-ips", "127.0.0.1",
                    "--timeout-graceful-shutdown", "5"], cwd=ROOT, env=env, stdout=log, stderr=subprocess.STDOUT))
                processes.append(subprocess.Popen([str(ROOT / "node_modules/.bin/vite"), "--config", str(config)],
                    cwd=ROOT, env=env, stdout=log, stderr=subprocess.STDOUT))
                ports = (api_port, web_port)
                live_origin = f"http://127.0.0.1:{api_port}"
            for port in ports:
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
            stream_ready, stream_ended = threading.Event(), threading.Event()
            stream_results: list[int | str] = []
            admin_cookie = extra_admin.cookies.get("jext_session")
            assert admin_cookie is not None
            def consume_live():
                try:
                    with httpx.Client(verify=False, timeout=8, trust_env=False) as client:
                        with client.stream("GET", f"{live_origin}/api/workspaces/w1/live/invalidations",
                                           cookies={"jext_session": admin_cookie}) as response:
                            stream_results.append(response.status_code)
                            stream_ready.set()
                            for _ in response.iter_bytes():
                                pass
                except Exception as exc:
                    stream_results.append(str(exc))
                finally:
                    stream_ready.set()
                    stream_ended.set()
            stream = threading.Thread(target=consume_live, daemon=True)
            stream.start()
            self.assertTrue(stream_ready.wait(8), "Live subscription did not respond")
            self.assertEqual(stream_results, [200])
            with sync_playwright() as driver:
                browser = driver.chromium.launch(headless=True, args=["--no-sandbox", "--disable-dev-shm-usage",
                                                                       "--disable-gpu", "--single-process", "--no-zygote"])
                try:
                    page = browser.new_page(ignore_https_errors=True, viewport={"width": 1400, "height": 900})
                    page.set_default_timeout(12000)
                    errors = []
                    page.on("pageerror", lambda error: errors.append(str(error)))
                    page.goto(origin, wait_until="domcontentloaded")

                    def sign_in():
                        page.get_by_label("Email").first.fill("admin@example.test")
                        page.locator('input[autocomplete="current-password"]').fill(PASSWORD)
                        with page.expect_response(lambda r: r.url.endswith("/api/session/sign-in")) as pending:
                            page.get_by_role("button", name="Sign in", exact=True).click()
                        self.assertEqual(pending.value.status, 200)
                        session_id = pending.value.json()["sessionId"]
                        page.get_by_label("Workspace", exact=True).click()
                        page.get_by_role("option", name="First", exact=True).click()
                        return session_id, pending.value.headers["x-csrf-token"]

                    browser_id, browser_csrf = sign_in()
                    page.get_by_role("button", name="Account", exact=True).click()
                    with page.expect_response(lambda response: response.url.endswith("/api/account/sessions") and response.request.method == "GET") as own_sessions:
                        page.get_by_role("button", name="Show sessions", exact=True).click()
                    self.assertEqual(own_sessions.value.status, 200)
                    own_rows = {row["sessionId"]: row for row in own_sessions.value.json()}
                    self.assertIn(browser_id, own_rows)
                    self.assertEqual(own_rows[self.admin_id]["revocationDecision"], "allowed")
                    self.assertIn("jext_session=", own_sessions.value.request.all_headers()["cookie"])
                    self.assertEqual(own_sessions.value.request.headers.get("x-csrf-token"), browser_csrf)
                    other_row = page.get_by_text(f"Session: {self.admin_id}", exact=True).locator("..")
                    with page.expect_response(lambda response: response.url.endswith(f"/api/account/sessions/{self.admin_id}")
                                              and response.request.method == "DELETE") as own_revoke:
                        other_row.get_by_role("button", name="Revoke session").click()
                    self.assertEqual(own_revoke.value.json(), {"sessionId": self.admin_id, "revoked": True})
                    self.assertEqual(own_revoke.value.request.headers["x-csrf-token"], browser_csrf)
                    page.get_by_text("Session revocation confirmed. Check the session list for updates.").wait_for()
                    other_row.get_by_text("Status: Revoked", exact=True).wait_for()
                    self.assertEqual(self.admin.get("/api/account/profile").status_code, 401)
                    self.assertEqual(self.stored(browser_id), 0)

                    # Interrupt only the follow-up reads; the real DELETE still commits.
                    page.route("**/api/account/sessions", lambda route: route.abort())
                    page.route("**/api/session", lambda route: route.abort())
                    extra_row = page.get_by_text(f"Session: {extra_admin_id}", exact=True).locator("..")
                    extra_row.get_by_role("button", name="Revoke session").click()
                    page.get_by_text("Session revocation confirmed, but the session list refresh and the identity recheck was unavailable.").wait_for()
                    self.assertEqual(self.stored(extra_admin_id), 1)
                    self.assertEqual(self.stored(browser_id), 0)
                    self.assertTrue(stream_ended.wait(6), "Revoked session's live stream remained open")
                    self.assertEqual(stream_results, [200])
                    self.assertEqual(extra_admin.get("/api/workspaces/w1/live/invalidations").status_code, 401)
                    page.get_by_text(f"Session: {browser_id}", exact=True).wait_for()
                    self.assertTrue(extra_row.get_by_role("button", name="Revoke session").is_disabled())
                    page.unroute("**/api/account/sessions")
                    page.unroute("**/api/session")
                    page.get_by_role("button", name="Refresh sessions", exact=True).click()
                    extra_row.get_by_text("Status: Revoked", exact=True).wait_for()

                    self.caps([cap for cap in ADMIN_CAPS if cap != "session_revoke"])
                    admin_writes = []
                    page.on("request", lambda request: admin_writes.append(request)
                            if request.method == "DELETE" and
                            request.url.endswith(f"/api/workspaces/w1/accounts/person/sessions/{self.person_id}") else None)
                    page.get_by_role("button", name="Administration", exact=True).click()
                    page.get_by_text("Person", exact=True).click()
                    page.get_by_role("button", name="Account actions").click()
                    with page.expect_response(lambda response: response.url.endswith("/api/workspaces/w1/accounts/person/sessions")
                                              and response.request.method == "GET") as admin_sessions:
                        page.get_by_role("menuitem", name="Inspect sessions").click()
                    self.assertEqual(admin_sessions.value.status, 200)
                    admin_rows = {row["sessionId"]: row for row in admin_sessions.value.json()}
                    self.assertEqual(admin_rows[self.person_id]["revocationDecision"], "denied")
                    self.assertIn("jext_session=", admin_sessions.value.request.all_headers()["cookie"])
                    self.assertEqual(admin_sessions.value.request.headers.get("x-csrf-token"), browser_csrf)
                    revoke = page.get_by_role("button", name=f"Revoke session {self.person_id}")
                    revoke.wait_for()
                    self.assertTrue(revoke.is_disabled())
                    revoke.evaluate("button => button.click()")
                    self.assertEqual(admin_writes, [])

                    self.caps(ADMIN_CAPS)
                    page.get_by_text("Person", exact=True).first.click()
                    page.get_by_role("button", name="Account actions").click()
                    page.get_by_role("menuitem", name="Inspect sessions").click()
                    revoke.wait_for(state="visible")
                    # Wait for the new inspection to replace its prior denied decision.
                    from playwright.sync_api import expect
                    expect(revoke).to_be_enabled()
                    self.caps([cap for cap in ADMIN_CAPS if cap != "session_revoke"])
                    with page.expect_response(lambda response: response.url.endswith(
                            f"/api/workspaces/w1/accounts/person/sessions/{self.person_id}")
                            and response.request.method == "DELETE") as denied_revoke:
                        revoke.click()
                    self.assertEqual(denied_revoke.value.status, 403)
                    self.assertEqual(denied_revoke.value.request.headers["x-csrf-token"], browser_csrf)
                    page.get_by_text("Session revocation was denied.").wait_for()
                    self.assertEqual(self.stored(self.person_id), 0)
                    self.caps(ADMIN_CAPS)
                    page.get_by_role("button", name="Refresh sessions", exact=True).click()
                    expect(revoke).to_be_enabled()
                    with page.expect_response(lambda response: response.url.endswith(
                            f"/api/workspaces/w1/accounts/person/sessions/{self.person_id}")
                            and response.request.method == "DELETE") as admin_revoke:
                        revoke.click()
                    self.assertEqual(admin_revoke.value.json(), {"sessionId": self.person_id, "revoked": True})
                    self.assertEqual(admin_revoke.value.request.headers["x-csrf-token"], browser_csrf)
                    page.get_by_text("Session revocation confirmed.", exact=True).wait_for()
                    self.assertEqual(self.person.get("/api/account/profile").status_code, 401)
                    self.assertEqual(self.stored(browser_id), 0)

                    page.get_by_role("button", name="Account", exact=True).click()
                    page.get_by_role("button", name="Show sessions", exact=True).click()
                    page.get_by_text(f"Session: {browser_id}", exact=True).wait_for()
                    requests = []
                    page.on("request", lambda request: requests.append((request.method, request.url, request.headers)))
                    page.get_by_role("button", name="Log out", exact=True).click()
                    page.get_by_role("heading", name="Sign in", exact=True).wait_for()
                    self.assertEqual(self.stored(browser_id), 1)
                    relevant = [(method, url, headers) for method, url, headers in requests
                                if url.endswith((f"/api/account/sessions/{browser_id}", "/api/account/sessions", "/api/session"))]
                    self.assertEqual([method for method, _, _ in relevant[:3]], ["DELETE", "GET", "GET"])
                    self.assertTrue(relevant[0][1].endswith(f"/api/account/sessions/{browser_id}"))
                    self.assertIn("x-csrf-token", relevant[0][2])
                    self.assertTrue(relevant[1][1].endswith("/api/account/sessions"))
                    self.assertTrue(relevant[2][1].endswith("/api/session"))

                    browser_id, browser_csrf = sign_in()
                    page.get_by_role("button", name="Account", exact=True).click()
                    page.get_by_role("button", name="Show sessions", exact=True).click()
                    own_row = page.get_by_text(f"Session: {browser_id}", exact=True).locator("..")
                    own_row.get_by_role("button", name="Revoke session").click()
                    page.get_by_role("heading", name="Sign in", exact=True).wait_for()
                    self.assertEqual(self.stored(browser_id), 1)
                    self.assertEqual(errors, [])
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
            if stream is not None:
                stream.join(timeout=10)
            log.close()


if __name__ == "__main__":
    unittest.main()
