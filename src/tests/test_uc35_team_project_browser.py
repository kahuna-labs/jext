"""UC-35 browser integration; install tests/requirements.txt and Playwright Chromium."""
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
from collections.abc import Callable
from contextlib import AbstractContextManager
from pathlib import Path
from typing import TYPE_CHECKING
from urllib.request import urlopen

from argon2 import PasswordHasher, Type

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from test_uc35_team_project import SECRET, seed_database

if TYPE_CHECKING:
    from playwright.sync_api import Playwright

sync_playwright: Callable[[], AbstractContextManager[Playwright]] | None
try:
    from playwright.sync_api import sync_playwright as _sync_playwright
    sync_playwright = _sync_playwright
except ImportError:
    sync_playwright = None


def free_port() -> int:
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        return sock.getsockname()[1]


def wait_for_server(url: str, processes: list[subprocess.Popen]) -> None:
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


@unittest.skipIf(sync_playwright is None, "Playwright is required for this browser test")
class TeamProjectBrowserTest(unittest.TestCase):
    def test_editor_creation_and_conflict_recovery(self):
        if sync_playwright is None:
            self.skipTest("Playwright is required for this browser test")
        with tempfile.TemporaryDirectory(prefix="jext-uc35-browser-") as directory:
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
            environment.update({
                "JEXT_DATABASE_PATH": str(database), "JEXT_TRUSTED_ORIGINS": base,
                "JEXT_SESSION_COOKIE_NAME": "jext_session",
                "JEXT_SESSION_CSRF_SECRET": base64.urlsafe_b64encode(SECRET).rstrip(b"=").decode(),
                "JEXT_SESSION_LIFETIME_SECONDS": "3600", "JEXT_RECOVERY_LIFETIME_SECONDS": "3600",
                "JEXT_ALLOCATION_CHOICES_PATH": "/api/workspaces/{workspace_id}/allocation-choices",
                "PYTHONDONTWRITEBYTECODE": "1", "PYTHONWARNINGS": "ignore",
            })
            processes: list[subprocess.Popen] = []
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
                            errors: list[str] = []
                            writes = []
                            page.on("pageerror", lambda error: errors.append(str(error)))
                            page.on("request", lambda request: writes.append(request)
                                    if request.method == "PUT" and request.url.endswith("/api/workspaces/ws/teams/team/project-shares") else None)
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
                            page.get_by_label("Team", exact=True).click()
                            page.get_by_role("option", name="Team", exact=True).click()
                            page.get_by_label("Associated Project", exact=True).click()
                            page.get_by_role("option", name="One", exact=True).click()
                            page.get_by_label("Valid from", exact=True).fill("2026-01-01")
                            page.get_by_label("Share percentage", exact=True).fill("60")
                            page.get_by_label("Two share percentage", exact=True).fill("30")
                            save = page.get_by_role("button", name="Save shares", exact=True)
                            self.assertTrue(save.is_disabled())
                            self.assertEqual(writes, [])
                            page.get_by_label("Two share percentage", exact=True).fill("50")
                            self.assertTrue(save.is_disabled())
                            self.assertEqual(writes, [])
                            page.get_by_label("Two share percentage", exact=True).fill("40")
                            save.click()
                            page.get_by_text("Share set confirmed.", exact=True).wait_for()
                            self.assertEqual(writes[0].post_data_json["validFrom"], "2026-01-01")
                            self.assertEqual({(row["projectId"], row["percentage"]) for row in writes[0].post_data_json["shares"]},
                                             {("one", 60), ("two", 40)})
                            self.assertEqual(writes[0].headers["x-csrf-token"], csrf)
                            self.assertIn("jext_session=", writes[0].all_headers()["cookie"])
                            page.get_by_label("Share percentage", exact=True).fill("70")
                            page.get_by_label("Two share percentage", exact=True).fill("30")
                            raced: list[bool] = []

                            def competing_write(route):
                                if route.request.method != "PUT" or raced:
                                    route.continue_()
                                    return
                                raced.append(True)
                                endpoint = base + "/api/workspaces/ws/teams/team/project-shares"
                                observed = context.request.get(endpoint, params={"projectId": "one", "startDate": "2026-01-01"}).json()
                                expected = [{"projectId": row["projectId"], "validFrom": row["validFrom"], "revision": row["revision"]}
                                            for row in observed["shares"]]
                                session = context.request.get(base + "/api/session", headers={"Origin": base})
                                self.assertEqual(session.status, 200, session.text())
                                response = context.request.put(endpoint, headers={"Origin": base, "X-CSRF-Token": session.headers["x-csrf-token"]},
                                    data={"validFrom": "2026-01-01", "validTo": None,
                                          "shares": [{"projectId": "one", "percentage": 20}, {"projectId": "two", "percentage": 80}],
                                          "expectedRevisions": expected})
                                self.assertEqual(response.status, 200, response.text())
                                route.continue_()

                            page.route("**/project-shares", competing_write)
                            save.click()
                            page.get_by_role("button", name="Refresh shares", exact=True).wait_for()
                            self.assertEqual(page.get_by_label("Share percentage", exact=True).input_value(), "70")
                            self.assertEqual(page.get_by_label("Two share percentage", exact=True).input_value(), "30")
                            page.get_by_role("button", name="Refresh shares", exact=True).click()
                            page.get_by_text("Share evidence refreshed. Review the retained values before retrying.", exact=True).wait_for()
                            save.click()
                            page.get_by_text("Share set confirmed.", exact=True).wait_for()
                            with sqlite3.connect(database) as db:
                                rows = db.execute("SELECT project_id, percentage FROM team_project_allocation_defaults WHERE team_id='team' ORDER BY project_id").fetchall()
                            self.assertEqual(rows, [("one", 70), ("two", 30)])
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
