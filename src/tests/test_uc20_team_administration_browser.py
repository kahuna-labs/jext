"""UC-20 browser journey against the real application and database."""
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
from test_uc20_team_administration import ROOT, SECRET, seed_database


def free_port():
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        return sock.getsockname()[1]


def wait_for_server(url, processes):
    deadline = time.monotonic() + 30
    while time.monotonic() < deadline:
        if any(process.poll() is not None for process in processes):
            raise RuntimeError("Test server exited before readiness")
        try:
            with urlopen(url, context=ssl._create_unverified_context(), timeout=0.5) as response:
                if response.status < 500:
                    return
        except OSError:
            time.sleep(0.2)
    raise RuntimeError(f"Test server did not become ready: {url}")


class TeamAdministrationBrowserTest(unittest.TestCase):
    def test_create_add_remove_and_conflict_recovery(self):
        with tempfile.TemporaryDirectory(prefix="jext-uc20-browser-") as directory:
            temp = Path(directory)
            database = temp / "workspace.sqlite"
            seed_database(database)
            with sqlite3.connect(database) as db:
                db.execute("UPDATE accounts SET password_hash=? WHERE id='admin'",
                           (PasswordHasher(type=Type.ID).hash("correct horse battery staple"),))
            api_port, ui_port = free_port(), free_port()
            while ui_port == api_port:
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
                "JEXT_SESSION_COOKIE_NAME": "jext_session", "JEXT_SESSION_CSRF_SECRET": base64.urlsafe_b64encode(SECRET).rstrip(b"=").decode(),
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
                            page.set_default_timeout(12000)
                            errors = []
                            choice_responses = []
                            changes = []
                            page.on("pageerror", lambda error: errors.append(str(error)))
                            page.on("request", lambda request: changes.append(request)
                                    if request.method == "POST" and request.url.endswith("/api/workspaces/ws/administration/changes") else None)
                            page.on("response", lambda response: choice_responses.append((response.url, response.status))
                                    if "/administration/choices" in response.url else None)
                            page.goto(base, wait_until="domcontentloaded")
                            page.locator("input[type=email]").first.fill("admin@example.test")
                            page.locator("input[type=password]").first.fill("correct horse battery staple")
                            with page.expect_response(lambda response: response.url.endswith("/api/session/sign-in")) as login:
                                page.get_by_role("button", name="Sign in", exact=True).click()
                            self.assertEqual(login.value.json()["accountId"], "admin")
                            csrf = login.value.headers["x-csrf-token"]
                            page.get_by_label("Workspace", exact=True).click()
                            page.get_by_role("option", name="Workspace", exact=True).click()
                            page.get_by_role("button", name="Administration", exact=True).click()
                            page.get_by_role("tab", name="Teams", exact=True).click()
                            page.get_by_label("New Team name").fill("New Team")
                            page.get_by_role("button", name="Create Team", exact=True).click()
                            page.get_by_text("Change confirmed.", exact=True).wait_for()
                            self.assertEqual(changes[0].post_data_json, {"operation": "team_create", "name": "New Team"})
                            self.assertEqual(changes[0].headers["x-csrf-token"], csrf)
                            self.assertIn("jext_session=", changes[0].all_headers()["cookie"])
                            # Hold one real response while changing views to reproduce an
                            # overlapping unscoped discovery read without replacing it.
                            page.evaluate("""() => {
                              const original = window.fetch;
                              window.fetch = async (...args) => {
                                const response = await original(...args);
                                const url = new URL(args[0] instanceof Request ? args[0].url : String(args[0]), location.href);
                                if (url.pathname.endsWith('/administration/choices') && !url.search && !window.uc20Held) {
                                  window.uc20Held = true;
                                  await new Promise(resolve => { window.uc20Release = resolve; });
                                }
                                return response;
                              };
                              window.uc20RestoreFetch = () => { window.fetch = original; };
                            }""")
                            page.get_by_role("button", name="Refresh choices", exact=True).click()
                            page.wait_for_function("window.uc20Held === true")
                            page.get_by_role("tab", name="Projects", exact=True).click()
                            page.wait_for_timeout(300)
                            page.evaluate("window.uc20Release(); window.uc20RestoreFetch()")
                            try:
                                page.get_by_role("button", name="Change team", exact=True).click()
                            except Exception as error:
                                raise AssertionError(f"Project choices failed: {page.locator('body').inner_text()}\nChoices: {choice_responses}\nErrors: {errors}") from error
                            try:
                                page.get_by_label("Replacement Team").click()
                            except Exception as error:
                                raise AssertionError(f"Team choices failed: {page.locator('body').inner_text()}\nChoices: {choice_responses}\nErrors: {errors}") from error
                            page.get_by_role("option", name="New Team", exact=False).click()
                            page.get_by_role("button", name="Confirm change", exact=True).click()
                            page.get_by_text("Team change confirmed. Review the refreshed Project association.").wait_for()
                            with sqlite3.connect(database) as db:
                                association = db.execute("SELECT t.name FROM project_team_associations a JOIN teams t ON t.id=a.team_id WHERE a.project_id='project'").fetchone()
                            self.assertEqual(association, ("New Team",))
                            with sqlite3.connect(database) as db:
                                db.execute("INSERT INTO teams VALUES ('hidden-team', 'ws', 'Restricted Team', 0)")
                                db.execute("INSERT INTO team_memberships VALUES ('ws', 'hidden-team', 'admin')")
                                db.execute("INSERT INTO security_policies VALUES ('team-policy', 'ws', 'team', 'hidden-team', ?, 0)",
                                           (json.dumps({"deniedRelationships": [{"action": "team_read", "relationship": "members"}]}),))
                            page.get_by_role("button", name="Cancel", exact=True).click()
                            page.get_by_role("tab", name="Teams", exact=True).click()
                            page.get_by_role("combobox", name="Team", exact=True).click()
                            with page.expect_response(lambda response: "/administration/choices?" in response.url and
                                                      "resourceId=hidden-team" in response.url) as scoped_response:
                                page.get_by_role("option", name="Restricted Team", exact=True).click()
                            self.assertEqual(scoped_response.value.status, 200)
                            self.assertNotIn("teamMemberships", scoped_response.value.json())
                            page.get_by_text("Team membership is unavailable.").wait_for()
                            self.assertEqual(page.get_by_role("button", name="Remove member", exact=True).count(), 0)
                            self.assertTrue(page.get_by_role("button", name="Add member", exact=True).is_disabled())
                            page.get_by_role("combobox", name="Team", exact=True).click()
                            page.get_by_role("option", name="New Team", exact=True).click()
                            try:
                                page.get_by_text("No Team members were returned.").wait_for()
                            except Exception as error:
                                raise AssertionError(f"New Team membership did not load: {page.locator('body').inner_text()}\nChoices: {choice_responses}\nErrors: {errors}") from error
                            page.get_by_label("Account", exact=True).click()
                            self.assertEqual(page.get_by_role("option", name="Inactive", exact=True).count(), 0)
                            self.assertEqual(page.get_by_role("option", name="Former", exact=True).count(), 0)
                            page.get_by_role("option", name="Member", exact=True).click()
                            page.get_by_role("button", name="Add member", exact=True).click()
                            page.get_by_role("button", name="Remove member", exact=True).wait_for()
                            added = next(request for request in changes if request.post_data_json.get("operation") == "team_member_add")
                            self.assertEqual(added.post_data_json["accountId"], "member")
                            self.assertEqual(added.headers["x-csrf-token"], csrf)
                            page.get_by_role("button", name="Remove member", exact=True).click()
                            page.get_by_text("No Team members were returned.").wait_for()
                            removed = next(request for request in changes if request.post_data_json.get("operation") == "team_member_remove")
                            self.assertEqual((removed.post_data_json["teamId"], removed.post_data_json["accountId"]),
                                             (added.post_data_json["teamId"], "member"))
                            self.assertEqual(removed.headers["x-csrf-token"], csrf)
                            page.get_by_role("combobox", name="Team", exact=True).click()
                            page.get_by_role("option", name="Existing Team", exact=True).click()
                            page.get_by_label("Account", exact=True).click()
                            page.get_by_role("option", name="Member", exact=True).click()
                            raced: list[bool] = []

                            def competing_change(route):
                                body = route.request.post_data_json
                                if body.get("operation") != "team_member_add" or raced:
                                    route.continue_()
                                    return
                                raced.append(True)
                                session = context.request.get(base + "/api/session", headers={"Origin": base})
                                self.assertEqual(session.status, 200, session.text())
                                response = context.request.post(base + "/api/workspaces/ws/administration/changes",
                                    headers={"Origin": base, "X-CSRF-Token": session.headers["x-csrf-token"]},
                                    data={"operation": "team_edit", "teamId": "team", "revision": 0, "name": "Renamed Team"})
                                self.assertEqual(response.status, 200, response.text())
                                route.continue_()

                            page.route("**/administration/changes", competing_change)
                            page.get_by_role("button", name="Add member", exact=True).click()
                            page.get_by_text("The Team or account changed. Refresh and review the retained draft and selection.").wait_for()
                            self.assertTrue(page.get_by_role("button", name="Add member", exact=True).is_disabled())
                            page.get_by_role("combobox", name="Team", exact=True).get_by_text("Renamed Team").wait_for()
                            # Keep a real recovery read in flight while a second committed
                            # Team change delivers a live invalidation for the same queries.
                            page.evaluate("""() => {
                              const original = window.fetch;
                              window.fetch = async (...args) => {
                                const response = await original(...args);
                                const url = new URL(args[0] instanceof Request ? args[0].url : String(args[0]), location.href);
                                if (url.pathname.endsWith('/administration/choices') && !url.search && !window.uc20RecoveryHeld) {
                                  window.uc20RecoveryHeld = true;
                                  await new Promise(resolve => { window.uc20ReleaseRecovery = resolve; });
                                }
                                if (url.pathname.endsWith('/administration/choices') && url.searchParams.get('resourceId') === 'team') {
                                  const body = await response.clone().json();
                                  if (body.teams?.some(team => team.id === 'team' && team.revision === 2)) window.uc20LiveRefresh = true;
                                }
                                return response;
                              };
                              window.uc20RestoreRecoveryFetch = () => { window.fetch = original; };
                            }""")
                            page.get_by_role("button", name="Refresh choices", exact=True).last.click()
                            page.wait_for_function("window.uc20RecoveryHeld === true")
                            session = context.request.get(base + "/api/session", headers={"Origin": base})
                            self.assertEqual(session.status, 200, session.text())
                            response = context.request.post(base + "/api/workspaces/ws/administration/changes",
                                headers={"Origin": base, "X-CSRF-Token": session.headers["x-csrf-token"]},
                                data={"operation": "team_edit", "teamId": "team", "revision": 1, "name": "Concurrent Team"})
                            self.assertEqual(response.status, 200, response.text())
                            page.wait_for_function("window.uc20LiveRefresh === true")
                            page.evaluate("window.uc20ReleaseRecovery(); window.uc20RestoreRecoveryFetch()")
                            try:
                                page.get_by_text("Choices refreshed. Review the current Team and membership before retrying.").wait_for()
                            except Exception as error:
                                raise AssertionError(f"Refresh failed: {page.locator('body').inner_text()}\nChoices: {choice_responses}\nErrors: {errors}") from error
                            page.get_by_role("button", name="Add member", exact=True).click()
                            page.get_by_role("button", name="Remove member", exact=True).wait_for()
                            with sqlite3.connect(database) as db:
                                self.assertEqual(set(db.execute("SELECT team_id, account_id FROM team_memberships").fetchall()),
                                                 {("team", "member"), ("hidden-team", "admin")})
                                self.assertEqual(db.execute("SELECT name, revision FROM teams WHERE id='team'").fetchone(), ("Concurrent Team", 3))
                            self.assertTrue(raced)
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
