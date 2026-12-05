"""Real browser checks for session restoration and context replacement."""

import base64
import json
import os
from pathlib import Path
import re
import socket
import sqlite3
import subprocess
import sys
import tempfile
import time
import unittest

from argon2 import PasswordHasher
from playwright.sync_api import expect, sync_playwright

from backend.persistence.initialize_storage import initialize_storage

ROOT = Path(__file__).resolve().parents[1]
PASSWORD = "workspace context password"
CAPS = ["workspace_discover", "live_subscribe", "personal_arrangement_read", "project_read", "team_read",
        "sprint_read", "delivery_work_read", "timeline_calendar_read"]


def seed(path):
    initialize_storage(path)
    with sqlite3.connect(path) as db:
        hashed = PasswordHasher().hash(PASSWORD)
        for number in (1, 2):
            workspace, actor, team, product, project = (f"w{number}", f"actor{number}", f"team{number}", f"p{number}", f"pr{number}")
            db.execute("INSERT INTO workspaces VALUES (?, ?, 40, 0)", (workspace, f"Workspace {number}"))
            db.execute("INSERT INTO accounts VALUES (?, ?, ?, ?, 1, 0)", (actor, actor, f"{actor}@example.test", hashed))
            db.execute("INSERT INTO workspace_memberships VALUES (?, ?, 1, 40)", (workspace, actor))
            db.execute("INSERT INTO roles VALUES (?, ?, 'Contributor', 'contributor', 'workspace', ?, ?, 0)",
                       (f"role{number}", workspace, workspace, json.dumps(CAPS)))
            db.execute("INSERT INTO role_bindings VALUES (?, ?, 'account', ?, 'workspace', ?)",
                       (workspace, f"role{number}", actor, workspace))
            db.execute("INSERT INTO products VALUES (?, ?, ?, '', '', 0, 0)", (product, workspace, f"Product {number}"))
            db.execute("INSERT INTO teams VALUES (?, ?, ?, 0)", (team, workspace, f"Team {number}"))
            db.execute("INSERT INTO team_memberships VALUES (?, ?, ?)", (workspace, team, actor))
            db.execute("INSERT INTO projects VALUES (?, ?, ?, ?, ?, 0)", (project, workspace, product, f"P{number}", f"Project {number}"))
            db.execute("INSERT INTO project_team_associations VALUES (?, ?, ?)", (project, workspace, team))


class SessionContextBrowserTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(prefix="jext-session-context-")
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        self.database = self.root / "db.sqlite3"
        self.dist = self.root / "dist"
        seed(self.database)
        subprocess.run(["npm", "run", "build", "--", "--outDir", str(self.dist)], cwd=ROOT,
                       check=True, timeout=60, stdout=subprocess.DEVNULL)
        if self._testMethodName == "test_session_owned_guards_and_mutations_rebind":
            subprocess.run([str(ROOT / "node_modules/.bin/esbuild"), "tests/session_context_probe.mjs", "--bundle", "--minify",
                            "--format=esm", "--target=es2020", '--define:process.env.NODE_ENV="production"',
                            f"--outfile={self.dist / 'assets/probe.js'}"], cwd=ROOT, check=True, timeout=60,
                           stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
            index = self.dist / "index.html"
            content, count = re.subn(r'src="/assets/main-[a-f0-9]+\.js"', 'src="/assets/probe.js"', index.read_text())
            self.assertEqual(count, 1)
            index.write_text(content)
        key, cert = self.root / "key.pem", self.root / "cert.pem"
        subprocess.run(["openssl", "req", "-x509", "-newkey", "rsa:2048", "-nodes", "-days", "1",
                        "-subj", "/CN=localhost", "-keyout", str(key), "-out", str(cert)],
                       check=True, timeout=15, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        with socket.socket() as listener:
            listener.bind(("127.0.0.1", 0))
            port = listener.getsockname()[1]
        self.origin = f"https://127.0.0.1:{port}"
        self.unavailable, self.hold, self.captured, self.release = (self.root / name for name in
                                                                    ("unavailable", "hold", "captured", "release"))
        self.hold_discovery, self.captured_discovery, self.release_discovery = (self.root / name for name in
            ("hold-discovery", "captured-discovery", "release-discovery"))
        (self.root / "app.py").write_text(f'''import asyncio
from pathlib import Path
from fastapi.responses import Response
from fastapi.staticfiles import StaticFiles
from backend.app import create_app
app = create_app()
@app.middleware("http")
async def session_faults(request, call_next):
    if request.method == "GET" and request.url.path == "/api/session":
        if Path({str(self.unavailable)!r}).exists():
            return Response(status_code=503)
        if Path({str(self.hold)!r}).exists() and not Path({str(self.captured)!r}).exists():
            response = await call_next(request)
            Path({str(self.captured)!r}).touch()
            while not Path({str(self.release)!r}).exists():
                await asyncio.sleep(.05)
            return response
    if (request.method == "GET" and request.url.path == "/api/workspaces/w1/discovery"
        and request.query_params.get("projectId") == "pr1"
        and Path({str(self.hold_discovery)!r}).exists() and not Path({str(self.captured_discovery)!r}).exists()):
        response = await call_next(request)
        Path({str(self.captured_discovery)!r}).touch()
        while not Path({str(self.release_discovery)!r}).exists():
            await asyncio.sleep(.05)
        return response
    return await call_next(request)
app.mount("/", StaticFiles(directory={str(self.dist)!r}, html=True), name="frontend")
''')
        env = dict(os.environ, JEXT_DATABASE_PATH=str(self.database), JEXT_TRUSTED_ORIGINS=self.origin,
                   JEXT_SESSION_COOKIE_NAME="jext_session", JEXT_SESSION_CSRF_SECRET=base64.urlsafe_b64encode(b"s" * 32).decode().rstrip("="),
                   JEXT_SESSION_LIFETIME_SECONDS="3600", JEXT_RECOVERY_LIFETIME_SECONDS="3600",
                   JEXT_ALLOCATION_CHOICES_PATH="/api/workspaces/{workspace_id}/allocation-choices")
        self.log = (self.root / "server.log").open("w+")
        self.addCleanup(self.log.close)
        self.server = subprocess.Popen([sys.executable, "-m", "uvicorn", "app:app", "--app-dir", str(self.root),
            "--host", "127.0.0.1", "--port", str(port), "--ssl-keyfile", str(key), "--ssl-certfile", str(cert),
            "--timeout-graceful-shutdown", "5"], cwd=ROOT, env=env, stdout=self.log, stderr=subprocess.STDOUT)
        self.addCleanup(self.stop_server)
        deadline = time.monotonic() + 25
        while time.monotonic() < deadline and self.server.poll() is None:
            try:
                with socket.create_connection(("127.0.0.1", port), timeout=.2):
                    break
            except OSError:
                time.sleep(.1)
        else:
            self.fail("API did not start")
        self.playwright = sync_playwright().start()
        self.addCleanup(self.playwright.stop)
        self.browser = self.playwright.chromium.launch(headless=True, args=["--no-sandbox", "--disable-dev-shm-usage",
                                                                            "--disable-gpu", "--single-process", "--no-zygote"])
        self.addCleanup(self.browser.close)
        self.page = self.browser.new_page(ignore_https_errors=True, viewport={"width": 1400, "height": 900})
        self.page.set_default_timeout(12000)
        self.page.add_init_script('''(() => {
          window.testStreams = [];
          window.testSources = [];
          const Native = window.EventSource;
          window.EventSource = class extends Native {
            constructor(...args) { super(...args); this.record = {url: args[0], closed: false}; window.testStreams.push(this.record); window.testSources.push(this); }
            close() { this.record.closed = true; return super.close(); }
          };
        })();''')
        self.errors = []
        self.page.on("pageerror", lambda error: self.errors.append(str(error)))

    def stop_server(self):
        self.release.touch()
        self.release_discovery.touch()
        if self.server.poll() is None:
            self.server.terminate()
        try:
            self.server.wait(timeout=10)
        except subprocess.TimeoutExpired:
            self.server.kill()
            self.server.wait(timeout=5)

    def sign_in(self, actor):
        page = self.page
        page.get_by_label("Email").first.fill(f"{actor}@example.test")
        page.get_by_label("Password").first.fill(PASSWORD)
        with page.expect_response(lambda response: response.url.endswith("/api/session/sign-in")) as pending:
            page.get_by_role("button", name="Sign in", exact=True).click()
        self.assertEqual(pending.value.status, 200)
        return pending.value.json()

    def select_workspace(self, number):
        self.page.get_by_label("Workspace", exact=True).click()
        self.page.get_by_role("option", name=f"Workspace {number}", exact=True).click()
        self.page.get_by_text(f"Workspace: w{number}", exact=True).wait_for()

    def race_restoration(self, revoke_old):
        page = self.page
        page.goto(self.origin, wait_until="domcontentloaded")
        old = self.sign_in("actor1")
        page.get_by_role("navigation", name="Workspace navigation").wait_for()
        self.select_workspace(1)
        page.get_by_text("Live updates connected.").wait_for()
        self.unavailable.touch()
        page.reload(wait_until="domcontentloaded")
        page.get_by_text("Session confirmation is unavailable.").wait_for()
        expect(page.get_by_role("navigation", name="Workspace navigation")).to_have_count(0)
        page.get_by_label("Email").first.fill("actor2@example.test")
        page.get_by_label("Password").first.fill(PASSWORD)
        self.unavailable.unlink()
        if revoke_old:
            with sqlite3.connect(self.database) as db:
                db.execute("UPDATE account_sessions SET revoked=1 WHERE id=?", (old["sessionId"],))
        self.hold.touch()
        page.get_by_role("button", name="Retry session").click()
        deadline = time.monotonic() + 10
        while not self.captured.exists() and time.monotonic() < deadline:
            time.sleep(.05)
        self.assertTrue(self.captured.exists(), "Old session response did not reach the hold")
        expect(page.get_by_label("Email").first).to_have_value("actor2@example.test")
        expect(page.get_by_label("Password").first).to_have_value(PASSWORD)
        with page.expect_response(lambda response: response.url.endswith("/api/session/sign-in")) as signed_in:
            page.get_by_role("button", name="Sign in", exact=True).click()
        self.assertEqual(signed_in.value.status, 200)
        new = signed_in.value.json()
        self.assertEqual(new["accountId"], "actor2")
        page.get_by_role("navigation", name="Workspace navigation").wait_for()
        self.select_workspace(2)
        with page.expect_response(lambda response: response.url.endswith("/api/session") and
                                  response.status == (401 if revoke_old else 200)) as delayed:
            self.release.touch()
        if not revoke_old:
            self.assertEqual(delayed.value.json()["accountId"], "actor1")
        expect(page.get_by_text("Workspace: w2", exact=True)).to_be_visible()
        expect(page.get_by_text("Workspace: w1", exact=True)).to_have_count(0)
        current = page.evaluate("async () => { const r = await fetch('/api/session'); return [r.status, await r.json()]; }")
        self.assertEqual((current[0], current[1]["accountId"], current[1]["sessionId"]), (200, "actor2", new["sessionId"]))
        self.assertEqual(self.errors, [])

    def test_delayed_old_confirmed_session_cannot_replace_new_sign_in(self):
        self.race_restoration(False)

    def test_delayed_old_session_loss_cannot_clear_new_sign_in(self):
        self.race_restoration(True)

    def test_old_discovery_cannot_replace_new_session_context(self):
        page = self.page
        page.goto(self.origin, wait_until="domcontentloaded")
        self.sign_in("actor1")
        page.get_by_role("navigation", name="Workspace navigation").wait_for()
        self.select_workspace(1)
        page.get_by_text("Live updates connected.").wait_for()
        page.evaluate("() => { window.oldLiveCallback = window.testSources.at(-1).onmessage; }")
        self.hold_discovery.touch()
        page.get_by_role("combobox", name="Project", exact=True).click()
        page.get_by_role("option", name="Project 1", exact=True).click()
        deadline = time.monotonic() + 10
        while not self.captured_discovery.exists() and time.monotonic() < deadline:
            time.sleep(.05)
        self.assertTrue(self.captured_discovery.exists(), "Old discovery did not reach the hold")
        page.get_by_role("button", name="Log out", exact=True).click()
        page.get_by_role("heading", name="Sign in", exact=True).wait_for()
        page.wait_for_function("window.testStreams.some(stream => stream.url.includes('/w1/') && stream.closed)")
        new = self.sign_in("actor2")
        page.get_by_role("navigation", name="Workspace navigation").wait_for()
        self.select_workspace(2)
        page.get_by_text("Live updates connected.").wait_for()
        with page.expect_response(lambda response: "/api/workspaces/w1/discovery?projectId=pr1" in response.url) as late:
            self.release_discovery.touch()
        self.assertEqual(late.value.status, 200)
        expect(page.get_by_text("Workspace: w2", exact=True)).to_be_visible()
        expect(page.get_by_text("Project: pr1", exact=True)).to_have_count(0)
        page.wait_for_function("window.testStreams.some(stream => stream.url.includes('/w2/') && !stream.closed)")
        obsolete_requests = []
        page.on("request", lambda request: obsolete_requests.append(request.url) if "/api/workspaces/w1/" in request.url else None)
        page.evaluate("""() => window.oldLiveCallback(new MessageEvent('message', {
          data: JSON.stringify({workspaceId: 'w1', scope: {}, kind: 'administration.workspace.changed'})
        }))""")
        page.wait_for_timeout(500)
        self.assertEqual(obsolete_requests, [])
        self.assertTrue(page.evaluate("window.testStreams.some(stream => stream.url.includes('/w2/') && !stream.closed)"))
        current = page.evaluate("async () => { const r = await fetch('/api/session'); return [r.status, await r.json()]; }")
        self.assertEqual((current[0], current[1]["accountId"], current[1]["sessionId"]), (200, "actor2", new["sessionId"]))
        self.assertEqual(self.errors, [])

    def test_workspace_loss_preserves_session_and_session_loss_clears_stream(self):
        page = self.page
        page.goto(self.origin, wait_until="domcontentloaded")
        session = self.sign_in("actor1")
        page.get_by_role("navigation", name="Workspace navigation").wait_for()
        self.select_workspace(1)
        page.get_by_text("Live updates connected.").wait_for()
        with sqlite3.connect(self.database) as db:
            db.execute("UPDATE workspace_memberships SET active=0 WHERE workspace_id='w1' AND account_id='actor1'")
        page.get_by_text("Workspace: w1", exact=True).wait_for(state="hidden", timeout=15000)
        expect(page.get_by_role("navigation", name="Workspace navigation")).to_be_visible()
        expect(page.get_by_role("heading", name="Sign in", exact=True)).to_have_count(0)
        self.assertEqual(page.evaluate("async () => (await fetch('/api/session')).status"), 200)
        page.wait_for_function("window.testStreams.some(stream => stream.url.includes('/w1/') && stream.closed)")
        with sqlite3.connect(self.database) as db:
            db.execute("UPDATE workspace_memberships SET active=1 WHERE workspace_id='w1' AND account_id='actor1'")
        page.reload(wait_until="domcontentloaded")
        page.get_by_role("navigation", name="Workspace navigation").wait_for()
        self.select_workspace(1)
        page.get_by_text("Live updates connected.").wait_for()
        with sqlite3.connect(self.database) as db:
            db.execute("UPDATE account_sessions SET revoked=1 WHERE id=?", (session["sessionId"],))
        page.get_by_role("heading", name="Sign in", exact=True).wait_for(timeout=15000)
        expect(page.get_by_role("navigation", name="Workspace navigation")).to_have_count(0)
        page.wait_for_function("window.testStreams.some(stream => stream.url.includes('/w1/') && stream.closed)")
        self.assertEqual(self.errors, [])

    def test_session_owned_guards_and_mutations_rebind(self):
        page = self.page
        page.goto(self.origin, wait_until="domcontentloaded")
        first = self.sign_in("actor1")
        page.get_by_role("navigation", name="Workspace navigation").wait_for()
        self.select_workspace(1)
        page.get_by_text("Live updates connected.").wait_for()
        page.get_by_role("button", name="Log out", exact=True).click()
        page.get_by_role("heading", name="Sign in", exact=True).wait_for()
        page.wait_for_function("window.contextProbe.disposals.some(entry => entry.name === 'membership')")
        page.wait_for_function("window.testStreams.some(stream => stream.url.includes('/w1/') && stream.closed)")
        second = self.sign_in("actor2")
        page.get_by_role("navigation", name="Workspace navigation").wait_for()
        self.select_workspace(2)
        page.get_by_text("Live updates connected.").wait_for()
        page.get_by_role("button", name="Log out", exact=True).click()
        page.get_by_role("heading", name="Sign in", exact=True).wait_for()
        page.wait_for_function("window.contextProbe.disposals.filter(entry => entry.name === 'membership').length >= 2")
        page.wait_for_function("window.testStreams.some(stream => stream.url.includes('/w2/') && stream.closed)")
        trace = page.evaluate("window.contextProbe")
        bindings = {item['accountId']: item for item in trace['bindings']}
        self.assertEqual((bindings['actor1']['sessionId'], bindings['actor1']['originatingAttemptId']),
                         (first['sessionId'], first['originatingAttemptId']))
        self.assertEqual((bindings['actor2']['sessionId'], bindings['actor2']['originatingAttemptId']),
                         (second['sessionId'], second['originatingAttemptId']))
        for actor in ("actor1", "actor2"):
            self.assertEqual(len({item['coordinator'] for item in trace['bindings'] if item['accountId'] == actor}), 1)
        self.assertNotEqual(bindings['actor1']['coordinator'], bindings['actor2']['coordinator'])
        for name in ("coordinator", "proposal", "execution", "collaboration", "membership"):
            disposed = [item['id'] for item in trace['disposals'] if item['name'] == name]
            self.assertEqual(len(disposed), 2, (name, disposed))
            self.assertNotEqual(disposed[0], disposed[1])
        for session in (first, second):
            identity = json.dumps([session['accountId'], session['sessionId'], session['originatingAttemptId']], separators=(',', ':'))
            self.assertIn(identity, trace['clearedGuards'])
        self.assertEqual(self.errors, [])


if __name__ == "__main__":
    unittest.main()
