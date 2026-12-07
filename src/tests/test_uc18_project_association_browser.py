"""UC-18 browser journey against the real application and SQLite."""
from __future__ import annotations

import json
import os
import re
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
from test_uc18_project_association import ROOT, seed_database, settings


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


class ProjectAssociationBrowserTest(unittest.TestCase):
    def test_create_change_product_replace_team_and_conflict(self):
        with tempfile.TemporaryDirectory(prefix="jext-uc18-browser-") as directory:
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
            environment.update(settings(database, base))
            environment.update({"PYTHONDONTWRITEBYTECODE": "1", "PYTHONWARNINGS": "ignore"})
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
                        browser = driver.chromium.launch(headless=True, args=["--no-sandbox", "--no-zygote", "--single-process", "--disable-gpu"])
                        try:
                            context = browser.new_context(ignore_https_errors=True)
                            page = context.new_page()
                            page.set_default_timeout(12000)
                            errors = []
                            changes = []
                            page.on("request", lambda request: changes.append(request)
                                    if request.method == "POST" and request.url.endswith("/api/workspaces/ws/administration/changes") else None)
                            page.on("pageerror", lambda error: errors.append(str(error)))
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
                            page.get_by_role("tab", name="Projects", exact=True).click()
                            page.get_by_text("Product First Product · Team First Team", exact=False).wait_for()
                            page.get_by_role("button", name="New Project", exact=True).click()
                            save = page.get_by_role("button", name="Save Project", exact=True)
                            self.assertTrue(save.is_disabled())
                            page.get_by_label("Project name").fill("New Project")
                            page.get_by_label("Project key").fill("NEW")
                            self.assertTrue(save.is_disabled())
                            page.get_by_role("combobox", name=re.compile(r"^Product\b")).click()
                            page.get_by_role("option", name="First Product", exact=True).click()
                            self.assertTrue(save.is_disabled())
                            page.get_by_role("combobox", name="Team", exact=True).click()
                            page.get_by_role("option", name="First Team", exact=True).click()
                            save.click()
                            page.get_by_text("Change confirmed.", exact=True).wait_for()
                            self.assertEqual(changes[0].post_data_json, {"operation": "project_create", "name": "New Project",
                                                                        "projectKey": "NEW", "productId": "product1", "teamId": "team1"})
                            self.assertEqual(changes[0].headers["x-csrf-token"], csrf)
                            self.assertIn("jext_session=", changes[0].all_headers()["cookie"])
                            with sqlite3.connect(database) as db:
                                project_id = db.execute("SELECT id FROM projects WHERE project_key='NEW'").fetchone()[0]
                            row = page.get_by_text(f"Project {project_id} ·", exact=False).locator("xpath=../..")
                            row.get_by_text("Product First Product · Team First Team", exact=False).wait_for()
                            row.get_by_role("button", name="Edit", exact=True).click()
                            page.get_by_role("combobox", name=re.compile(r"^Product\b")).click()
                            page.get_by_role("option", name="Second Product", exact=True).click()
                            page.get_by_role("button", name="Save Project", exact=True).click()
                            row.get_by_text("Product Second Product · Team First Team", exact=False).wait_for()
                            row.get_by_role("button", name="Change team", exact=True).click()
                            dialog = page.get_by_role("dialog", name="Change team")
                            replacement = dialog.get_by_role("combobox", name="Replacement Team")
                            option = page.get_by_role("option", name="Second Team", exact=False)
                            for attempt in range(3):
                                replacement.click()
                                try:
                                    option.wait_for(timeout=2000)
                                    break
                                except Exception:
                                    if attempt == 2:
                                        raise
                            option.click()
                            with sqlite3.connect(database) as db:
                                self.assertEqual(db.execute("SELECT team_id FROM project_team_associations WHERE project_id=?", (project_id,)).fetchall(), [("team1",)])
                            dialog.get_by_role("button", name="Confirm change", exact=True).click()
                            dialog.get_by_text("Team change confirmed. Review the refreshed Project association.").wait_for()
                            replacement_request = next(request for request in changes
                                                       if request.post_data_json.get("operation") == "project_team_replace")
                            self.assertEqual((replacement_request.post_data_json["projectId"], replacement_request.post_data_json["teamId"],
                                              replacement_request.post_data_json["revision"], replacement_request.post_data_json["teamRevision"]),
                                             (project_id, "team2", 1, 0))
                            self.assertEqual(replacement_request.headers["x-csrf-token"], csrf)
                            dialog.get_by_role("button", name="Cancel", exact=True).click()
                            row.get_by_text("Product Second Product · Team Second Team", exact=False).wait_for()
                            with sqlite3.connect(database) as db:
                                self.assertEqual(db.execute("SELECT p.product_id, p.revision, a.team_id FROM projects p JOIN project_team_associations a ON a.project_id=p.id WHERE p.id=?", (project_id,)).fetchall(), [("product2", 2, "team2")])
                            # Submit an outdated draft after an independent, authorized change.
                            row.get_by_role("button", name="Edit", exact=True).click()
                            page.get_by_label("Project name").fill("Retained draft")
                            session = context.request.get(base + "/api/session", headers={"Origin": base})
                            self.assertEqual(session.status, 200, session.text())
                            raced = []
                            def competing_change(route):
                                if route.request.post_data_json.get("operation") != "project_edit" or raced:
                                    route.continue_()
                                    return
                                raced.append(True)
                                result = context.request.post(base + "/api/workspaces/ws/administration/changes",
                                    headers={"Origin": base, "X-CSRF-Token": session.headers["x-csrf-token"]},
                                    data={"operation": "project_edit", "projectId": project_id, "revision": 2, "fields": {"projectKey": "OTHER"}})
                                self.assertEqual(result.status, 200, result.text())
                                route.continue_()
                            page.route("**/administration/changes", competing_change)
                            page.get_by_role("button", name="Save Project", exact=True).click()
                            page.get_by_text("The Project or its choices changed. Refresh and review the retained draft.").wait_for()
                            self.assertEqual(page.get_by_label("Project name").input_value(), "Retained draft")
                            self.assertTrue(page.get_by_role("button", name="Save Project", exact=True).is_disabled())
                            self.assertTrue(raced)
                            self.assertEqual(errors, [])
                        except Exception as error:
                            try:
                                body = page.locator("body").inner_text(timeout=1000)
                            except Exception:
                                body = "Page unavailable"
                            raise AssertionError(f"Browser journey failed: {body}\nPage errors: {errors}") from error
                        finally:
                            browser.close()
                finally:
                    for process in reversed(processes):
                        process.terminate()
                    for process in reversed(processes):
                        try:
                            process.wait(timeout=10)
                        except subprocess.TimeoutExpired:
                            process.kill()
                            process.wait(timeout=5)


if __name__ == "__main__":
    unittest.main()
