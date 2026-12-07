"""UC-112 browser journey against the real UI, API and SQLite database."""
from __future__ import annotations

import base64
import json
import os
import socket
import sqlite3
import ssl
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path
from urllib.request import urlopen

from argon2 import PasswordHasher, Type
from playwright.sync_api import sync_playwright
from test_uc112_working_week import ROOT, SECRET, seed_database
from backend.domain.security import AUTHORIZATION_ACTION_RULES


def free_port():
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        return sock.getsockname()[1]


def wait_for_server(url, processes):
    deadline = time.monotonic() + 30
    while time.monotonic() < deadline:
        if any(process.poll() is not None for process in processes):
            raise RuntimeError("A test server exited before readiness")
        try:
            with urlopen(url, context=ssl._create_unverified_context(), timeout=0.5) as response:
                if response.status < 500:
                    return
        except OSError:
            time.sleep(0.2)
    raise RuntimeError(f"Test server did not become ready: {url}")


class WorkingWeekBrowserTest(unittest.TestCase):
    def test_edit_conflict_recovery_and_read_only_controls(self):
        with tempfile.TemporaryDirectory(prefix="jext-uc112-browser-") as directory:
            temp = Path(directory)
            database = temp / "workspace.sqlite"
            seed_database(database)
            with sqlite3.connect(database) as db:
                db.execute("UPDATE accounts SET password_hash=? WHERE id='admin'",
                           (PasswordHasher(type=Type.ID).hash("correct horse battery staple"),))
            api_port, ui_port = free_port(), free_port()
            while api_port == ui_port:
                ui_port = free_port()
            base = f"https://127.0.0.1:{ui_port}"
            certificate, key = temp / "certificate.pem", temp / "key.pem"
            subprocess.run(["openssl", "req", "-x509", "-newkey", "rsa:2048", "-nodes", "-keyout", str(key),
                            "-out", str(certificate), "-days", "1", "-subj", "/CN=localhost"],
                           check=True, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=20)
            config = temp / "vite.config.mjs"
            config.write_text(f'''import fs from 'node:fs';
export default {{ root: {json.dumps(str(ROOT))}, server: {{ host: '127.0.0.1', port: {ui_port}, strictPort: true,
  https: {{ key: fs.readFileSync({json.dumps(str(key))}), cert: fs.readFileSync({json.dumps(str(certificate))}) }},
  proxy: {{ '/api': {{ target: 'http://127.0.0.1:{api_port}', xfwd: true,
    configure: proxy => proxy.on('proxyReq', req => req.setHeader('x-forwarded-proto', 'https')) }} }} }} }};''')
            environment = os.environ.copy()
            environment.update({"JEXT_DATABASE_PATH": str(database), "JEXT_TRUSTED_ORIGINS": base,
                "JEXT_SESSION_COOKIE_NAME": "jext_session",
                "JEXT_SESSION_CSRF_SECRET": base64.urlsafe_b64encode(SECRET).rstrip(b"=").decode(),
                "JEXT_SESSION_LIFETIME_SECONDS": "3600", "JEXT_RECOVERY_LIFETIME_SECONDS": "3600",
                "JEXT_ALLOCATION_CHOICES_PATH": "/api/workspaces/{workspace_id}/allocation-choices",
                "PYTHONDONTWRITEBYTECODE": "1", "PYTHONWARNINGS": "ignore"})
            processes = []
            with open(temp / "api.log", "w+") as api_log, open(temp / "vite.log", "w+") as vite_log:
                try:
                    processes.append(subprocess.Popen([sys.executable, "-m", "uvicorn", "backend.app:create_app", "--factory",
                        "--host", "127.0.0.1", "--port", str(api_port), "--proxy-headers", "--forwarded-allow-ips", "127.0.0.1"],
                        cwd=ROOT, env=environment, stdout=api_log, stderr=subprocess.STDOUT))
                    processes.append(subprocess.Popen([str(ROOT / "node_modules/.bin/vite"), "--config", str(config)],
                        cwd=ROOT, env=environment, stdout=vite_log, stderr=subprocess.STDOUT))
                    wait_for_server(f"http://127.0.0.1:{api_port}/docs", processes)
                    wait_for_server(base, processes)
                    with sync_playwright() as driver:
                        browser = driver.chromium.launch(headless=True, args=["--no-sandbox"])
                        try:
                            context = browser.new_context(ignore_https_errors=True)
                            page = context.new_page()
                            page.set_default_timeout(15000)
                            errors = []
                            writes = []
                            page.on("pageerror", lambda error: errors.append(str(error)))
                            page.on("request", lambda request: writes.append(request)
                                    if request.method == "PUT" and request.url.endswith("/api/workspaces/ws/working-week") else None)
                            page.goto(base, wait_until="domcontentloaded")
                            page.locator("input[type=email]").first.fill("admin@example.test")
                            page.locator("input[type=password]").first.fill("correct horse battery staple")
                            with page.expect_response(lambda response: response.url.endswith("/api/session/sign-in")) as login:
                                page.get_by_role("button", name="Sign in", exact=True).click()
                            self.assertEqual(login.value.json()["accountId"], "admin")
                            csrf = login.value.headers["x-csrf-token"]
                            page.get_by_label("Workspace", exact=True).click()
                            page.get_by_role("option", name="Workspace", exact=True).click()
                            page.get_by_role("button", name="People", exact=True).click()
                            page.get_by_label("Team", exact=True).click()
                            page.get_by_role("option", name="Team", exact=True).click()
                            page.get_by_label("Start date").fill("2026-11-02")
                            page.get_by_label("End date").fill("2026-11-15")
                            with page.expect_response(lambda response: "/teams/team/scheduled-capacity?" in response.url) as capacity:
                                page.get_by_role("button", name="Apply interval", exact=True).click()
                            self.assertEqual(capacity.value.status, 200, capacity.value.text())
                            # Populate the Plan query with its real protected Sprint read.
                            await_sprint = page.evaluate("""async () => {
                              const { queryClient, planningQueryKeys } = await import('/frontend/queries/QueryClient.ts');
                              const { UseWorkspaceUiStore } = await import('/frontend/state/useWorkspaceUiStore.ts');
                              const { CapacityInterface } = await import('/frontend/api/CapacityInterface.ts');
                              const context = UseWorkspaceUiStore.getState().acceptedContext;
                              const scope = { actorId: context.actorId, sessionId: context.sessionId,
                                workspaceId: context.workspaceId, projectId: 'project', sprintId: 'sprint' };
                              const result = await queryClient.fetchQuery({ queryKey: planningQueryKeys.scheduledCapacity(scope),
                                queryFn: () => new CapacityInterface().readSprintCapacity(scope) });
                              return result.sprintId;
                            }""")
                            self.assertEqual(await_sprint, "sprint")
                            page.get_by_role("button", name="Administration", exact=True).click()
                            page.get_by_role("button", name="Working week", exact=True).click()
                            page.get_by_text("Standard week: 40 hours", exact=False).wait_for()
                            page.get_by_role("button", name="Edit working week", exact=True).click()
                            hours = page.get_by_label("Standard week hours", exact=True)
                            hours.fill("32.5")
                            # Delay only response delivery so a newer draft can be entered
                            # while the real committed request is awaiting confirmation.
                            page.evaluate("""() => {
                              const original = window.fetch;
                              window.fetch = async (...args) => {
                                const response = await original(...args);
                                const request = args[0];
                                if (request instanceof Request && request.method === 'PUT' &&
                                    new URL(request.url).pathname.endsWith('/working-week')) {
                                  window.uc112Held = true;
                                  await new Promise(resolve => { window.uc112Release = resolve; });
                                }
                                return response;
                              };
                              window.uc112Restore = () => { window.fetch = original; };
                            }""")
                            page.get_by_role("button", name="Save working week", exact=True).click()
                            page.wait_for_function("window.uc112Held === true")
                            self.assertEqual(writes[0].post_data_json, {"standardWeekHours": 32.5, "revision": 0})
                            self.assertEqual(writes[0].headers["x-csrf-token"], csrf)
                            self.assertIn("jext_session=", writes[0].all_headers()["cookie"])
                            page.get_by_text("Working-week change is pending confirmation.", exact=True).wait_for()
                            self.assertTrue(page.get_by_role("button", name="Save working week", exact=True).is_disabled())
                            hours.fill("34")
                            page.evaluate("window.uc112Release(); window.uc112Restore()")
                            page.get_by_text("The submitted week was confirmed; newer draft values are retained.", exact=True).wait_for()
                            self.assertEqual(hours.input_value(), "34")
                            page.get_by_text("Standard week: 32.5 hours", exact=False).wait_for()
                            page.get_by_role("button", name="Cancel", exact=True).click()
                            # Inspect the real query populated above before reselecting its interval.
                            invalidated = page.evaluate("""async () => {
                              const { queryClient } = await import('/frontend/queries/QueryClient.ts');
                              return queryClient.getQueryCache().getAll().some(query =>
                                query.queryKey[0] === 'people-capacity' && query.queryKey[4] === 'team' &&
                                query.queryKey[5] === '2026-11-02' && query.queryKey[6] === '2026-11-15' &&
                                query.state.isInvalidated);
                            }""")
                            self.assertTrue(invalidated)
                            sprint_invalidated = page.evaluate("""async () => {
                              const { queryClient } = await import('/frontend/queries/QueryClient.ts');
                              return queryClient.getQueryCache().getAll().some(query =>
                                query.queryKey[0] === 'plan-sprint-scheduled-capacity' &&
                                query.queryKey[4] === 'project' && query.queryKey[5] === 'sprint' &&
                                query.state.isInvalidated);
                            }""")
                            self.assertTrue(sprint_invalidated)
                            page.get_by_role("button", name="People", exact=True).click()
                            page.get_by_label("Start date").fill("2026-11-02")
                            page.get_by_label("End date").fill("2026-11-15")
                            with page.expect_response(lambda response: "/teams/team/scheduled-capacity?" in response.url) as refreshed:
                                page.get_by_role("button", name="Apply interval", exact=True).click()
                            self.assertEqual(refreshed.value.status, 200, refreshed.value.text())
                            page.get_by_role("button", name="Administration", exact=True).click()
                            page.get_by_role("button", name="Working week", exact=True).click()
                            page.get_by_text("Standard week: 32.5 hours", exact=False).wait_for()
                            page.get_by_role("button", name="Edit working week", exact=True).click()
                            hours = page.get_by_label("Standard week hours", exact=True)
                            hours.fill("35")
                            raced: list[bool] = []
                            def competing_change(route):
                                if route.request.method != "PUT" or raced:
                                    route.continue_()
                                    return
                                raced.append(True)
                                session = context.request.get(base + "/api/session", headers={"Origin": base})
                                self.assertEqual(session.status, 200, session.text())
                                change = context.request.put(base + "/api/workspaces/ws/working-week",
                                    headers={"Origin": base, "X-CSRF-Token": session.headers["x-csrf-token"]},
                                    data={"standardWeekHours": 30, "revision": 1})
                                self.assertEqual(change.status, 200, change.text())
                                route.continue_()
                            page.route("**/working-week", competing_change)
                            page.get_by_role("button", name="Save working week", exact=True).click()
                            page.get_by_text("The working-week outcome is stale or uncertain.", exact=False).wait_for()
                            self.assertEqual(hours.input_value(), "35")
                            page.unroute("**/working-week", competing_change)
                            page.get_by_role("button", name="Refresh", exact=True).click()
                            page.get_by_text("Working week refreshed. Review the retained draft before retrying.", exact=True).wait_for()
                            page.get_by_role("button", name="Review current revision", exact=True).click()
                            page.get_by_role("button", name="Save working week", exact=True).click()
                            page.get_by_text("Working week confirmed.", exact=True).wait_for()
                            with sqlite3.connect(database) as db:
                                self.assertEqual(db.execute("SELECT standard_week_hours, revision FROM workspaces WHERE id='ws'").fetchone(), (35, 3))
                            # A separately dispatched write must cause the mounted view to
                            # reread the authorized basis through the live invalidation stream.
                            page.get_by_text("Live updates connected.", exact=True).wait_for()
                            other = driver.request.new_context(ignore_https_errors=True)
                            try:
                                login = other.post(base + "/api/session/sign-in", headers={"Origin": base},
                                    data={"email": "admin@example.test", "password": "correct horse battery staple", "attemptId": "uc112-other-session"})
                                self.assertEqual(login.status, 200, login.text())
                                session = other.get(base + "/api/session", headers={"Origin": base})
                                self.assertEqual(session.status, 200, session.text())
                                external = other.put(base + "/api/workspaces/ws/working-week",
                                    headers={"Origin": base, "X-CSRF-Token": session.headers["x-csrf-token"]},
                                    data={"standardWeekHours": 37, "revision": 3})
                                self.assertEqual(external.status, 200, external.text())
                            finally:
                                other.dispose()
                            page.get_by_text("Standard week: 37 hours", exact=False).wait_for()
                            page.get_by_role("button", name="Edit working week", exact=True).click()
                            hours = page.get_by_label("Standard week hours", exact=True)
                            hours.fill("39")
                            lost = []
                            def lose_committed_response(route):
                                if route.request.method != "PUT":
                                    route.continue_()
                                    return
                                committed = route.fetch()
                                self.assertEqual(committed.status, 200)
                                lost.append(True)
                                route.abort()
                            page.route("**/working-week", lose_committed_response)
                            page.get_by_role("button", name="Save working week", exact=True).click()
                            page.get_by_text("The outcome is uncertain. Refresh and review the retained draft.", exact=True).wait_for()
                            self.assertEqual(hours.input_value(), "39")
                            page.unroute("**/working-week", lose_committed_response)
                            page.get_by_role("button", name="Refresh", exact=True).click()
                            page.get_by_text("Working week refreshed. Review the retained draft before retrying.", exact=True).wait_for()
                            page.get_by_text("Standard week: 39 hours", exact=False).wait_for()
                            self.assertEqual(hours.input_value(), "39")
                            page.get_by_role("button", name="Cancel", exact=True).click()
                            self.assertTrue(lost)
                            with sqlite3.connect(database) as db:
                                self.assertEqual(db.execute("SELECT standard_week_hours, revision FROM workspaces WHERE id='ws'").fetchone(), (39, 5))
                                capabilities = [item for item in AUTHORIZATION_ACTION_RULES if item != "capacity_working_week_update"]
                                db.execute("UPDATE roles SET capability_ids=? WHERE id='role-admin'", (json.dumps(capabilities),))
                            self.assertTrue(raced)
                            page.get_by_role("button", name="People", exact=True).click()
                            page.get_by_role("button", name="Administration", exact=True).click()
                            page.get_by_role("button", name="Working week", exact=True).click()
                            page.get_by_text("Standard week: 39 hours", exact=False).wait_for()
                            self.assertTrue(page.get_by_role("button", name="Edit working week", exact=True).is_disabled())
                            self.assertEqual(errors, [])
                        finally:
                            browser.close()
                finally:
                    for process in processes:
                        process.terminate()
                    for process in processes:
                        try:
                            process.wait(timeout=5)
                        except subprocess.TimeoutExpired:
                            process.kill()
                            process.wait()


if __name__ == "__main__":
    unittest.main()
