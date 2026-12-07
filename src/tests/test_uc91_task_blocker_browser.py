"""UC-91: the real Board, popup, protected API and SQLite in Chromium."""
from __future__ import annotations

import json
import os
import re
from pathlib import Path
import socket
import sqlite3
import subprocess
import sys
import tempfile
import time
import unittest

from playwright.sync_api import expect, sync_playwright
from test_uc91_task_blocker import CAPABILITIES, PASSWORD, ROOT, environment, seed


def free_port() -> int:
    with socket.socket() as listener:
        listener.bind(("127.0.0.1", 0))
        return listener.getsockname()[1]


def ready(port: int, processes: list[subprocess.Popen]) -> None:
    deadline = time.monotonic() + 30
    while time.monotonic() < deadline:
        if any(process.poll() is not None for process in processes):
            raise RuntimeError("A server exited before becoming ready")
        try:
            with socket.create_connection(("127.0.0.1", port), timeout=0.2):
                return
        except OSError:
            time.sleep(0.1)
    raise RuntimeError("Local server did not become ready")


class TaskBlockerBrowserTest(unittest.TestCase):
    def test_board_popup_confirmation_and_shared_history(self) -> None:
        def assert_red(locator):
            color = locator.evaluate("el => getComputedStyle(el).color")
            match = re.fullmatch(r"rgb\((\d+),\s*(\d+),\s*(\d+)\)", color)
            self.assertIsNotNone(match, color)
            red, green, blue = map(int, match.groups())
            self.assertGreater(red, 1.5 * green)
            self.assertGreater(red, 1.5 * blue)

        with tempfile.TemporaryDirectory(prefix="jext-uc91-browser-") as directory:
            temp = Path(directory)
            database = temp / "db.sqlite"
            seed(database)
            api_port, web_port = free_port(), free_port()
            while web_port == api_port:
                web_port = free_port()
            origin = f"https://127.0.0.1:{web_port}"
            key, cert = temp / "key.pem", temp / "cert.pem"
            subprocess.run(["openssl", "req", "-x509", "-newkey", "rsa:2048", "-nodes", "-days", "1",
                            "-subj", "/CN=localhost", "-keyout", str(key), "-out", str(cert)],
                           check=True, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=20)
            config = temp / "vite.config.mjs"
            config.write_text(f'''import fs from 'node:fs';
export default {{ root: {json.dumps(str(ROOT))}, server: {{ host: '127.0.0.1', port: {web_port}, strictPort: true,
  https: {{ key: fs.readFileSync({json.dumps(str(key))}), cert: fs.readFileSync({json.dumps(str(cert))}) }},
  proxy: {{ '/api/workspaces/w/projects/pr/sprints/sp/tasks/t/blocker': {{
    target: 'http://127.0.0.1:{api_port}', xfwd: true, selfHandleResponse: true,
    configure: proxy => {{
      proxy.on('proxyReq', req => req.setHeader('x-forwarded-proto', 'https'));
      proxy.on('proxyRes', (upstream, req, res) => setTimeout(() => {{
        res.writeHead(upstream.statusCode, upstream.headers); upstream.pipe(res);
      }}, 4000));
    }}
  }}, '/api': {{ target: 'http://127.0.0.1:{api_port}', xfwd: true,
    configure: proxy => proxy.on('proxyReq', req => req.setHeader('x-forwarded-proto', 'https')) }} }} }} }};''')
            env = dict(os.environ, **environment(database, origin), PYTHONDONTWRITEBYTECODE="1", PYTHONWARNINGS="ignore")
            processes: list[subprocess.Popen] = []
            with (temp / "servers.log").open("w+") as log:
                try:
                    processes.append(subprocess.Popen([sys.executable, "-m", "uvicorn", "backend.app:create_app", "--factory",
                        "--host", "127.0.0.1", "--port", str(api_port), "--proxy-headers", "--forwarded-allow-ips", "127.0.0.1"],
                        cwd=ROOT, env=env, stdout=log, stderr=subprocess.STDOUT))
                    processes.append(subprocess.Popen([str(ROOT / "node_modules/.bin/vite"), "--config", str(config)],
                        cwd=ROOT, env=env, stdout=log, stderr=subprocess.STDOUT))
                    ready(api_port, processes)
                    ready(web_port, processes)
                    with sync_playwright() as playwright:
                        browser = playwright.chromium.launch(headless=True, args=["--no-sandbox"])
                        try:
                            page = browser.new_page(ignore_https_errors=True, viewport={"width": 1400, "height": 900})
                            page.set_default_timeout(12000)
                            errors: list[str] = []
                            commands: list[str] = []
                            requests = []
                            page.on("pageerror", lambda error: errors.append(str(error)))
                            page.on("request", lambda request: commands.append(request.method) if request.url.endswith("/tasks/t/blocker") else None)
                            page.on("request", lambda request: requests.append(request) if request.url.endswith("/tasks/t/blocker") else None)
                            try:
                                page.goto(origin, wait_until="domcontentloaded")
                                page.get_by_label("Email").first.fill("manager@example.test")
                                page.get_by_label("Password").first.fill(PASSWORD)
                                with page.expect_response(lambda response: response.url.endswith("/api/session/sign-in")) as login:
                                    page.get_by_role("button", name="Sign in", exact=True).click()
                                self.assertEqual(login.value.json()["accountId"], "manager")
                                csrf = login.value.headers["x-csrf-token"]
                                page.get_by_label("Workspace", exact=True).click()
                                page.get_by_role("option", name="Workspace", exact=True).click()
                                page.get_by_label("Project", exact=True).click()
                                page.get_by_role("option", name="Project", exact=True).click()
                                page.get_by_role("button", name="Board", exact=True).click()
                                page.get_by_label("Sprint", exact=True).click()
                                page.get_by_role("option").filter(has=page.get_by_text("Sprint", exact=True)).click()
                                actions = page.get_by_role("button", name="Actions for Delivery Task")
                                actions.wait_for()
                                observer = browser.new_page(ignore_https_errors=True, viewport={"width": 1400, "height": 900})
                                observer.set_default_timeout(12000)
                                observer.goto(origin, wait_until="domcontentloaded")
                                observer.get_by_label("Email").first.fill("assigned@example.test")
                                observer.get_by_label("Password").first.fill(PASSWORD)
                                observer.get_by_role("button", name="Sign in", exact=True).click()
                                observer.get_by_label("Workspace", exact=True).click()
                                observer.get_by_role("option", name="Workspace", exact=True).click()
                                observer.get_by_label("Project", exact=True).click()
                                observer.get_by_role("option", name="Project", exact=True).click()
                                observer.get_by_role("button", name="Board", exact=True).click()
                                observer.get_by_label("Sprint", exact=True).click()
                                observer.get_by_role("option").filter(has=observer.get_by_text("Sprint", exact=True)).click()
                                observer.get_by_role("button", name="Actions for Delivery Task").wait_for()
                                deadline = time.monotonic() + 10
                                while (temp / "servers.log").read_text().count('GET /api/workspaces/w/live/invalidations HTTP/1.1" 200') < 2:
                                    if time.monotonic() >= deadline:
                                        raise RuntimeError("Live subscriptions did not start")
                                    time.sleep(0.1)
                                actions.click()
                                page.get_by_role("menuitem", name="Set blocker").click()
                                popup = page.get_by_role("dialog", name="Delivery Task")
                                confirmation = page.get_by_role("dialog", name="Set blocker?")
                                confirmation.wait_for()
                                reason = confirmation.get_by_label(re.compile(r"^Blocker reason"))
                                expect(reason).to_have_attribute("required", "")
                                expect(confirmation.get_by_role("button", name="Yes", exact=True)).to_be_disabled()
                                reason.fill("   ")
                                expect(confirmation.get_by_role("button", name="Yes", exact=True)).to_be_disabled()
                                reason.fill("\u001c")
                                expect(confirmation.get_by_role("button", name="Yes", exact=True)).to_be_disabled()
                                self.assertEqual(commands, [])
                                confirmation.get_by_label(re.compile(r"^Blocker reason")).fill("discard this draft")
                                expect(confirmation.get_by_role("button", name="Yes", exact=True)).to_be_enabled()
                                confirmation.get_by_role("button", name="No", exact=True).click()
                                self.assertEqual(commands, [])
                                with sqlite3.connect(database) as db:
                                    self.assertEqual(db.execute("SELECT blocked, revision FROM tasks WHERE id='t'").fetchone(), (0, 0))
                                    self.assertEqual(db.execute("SELECT count(*) FROM work_messages").fetchone()[0], 0)
                                popup.get_by_role("button", name="Open discussion").click()
                                popup.get_by_text("No messages.").wait_for()
                                popup.get_by_role("button", name="Activity", exact=True).click()
                                popup.get_by_text("No activity.").wait_for()
                                popup.get_by_role("button", name="Set blocker", exact=True).click()
                                confirmation.wait_for()
                                self.assertEqual(confirmation.get_by_label(re.compile(r"^Blocker reason")).input_value(), "")
                                confirmation.get_by_label(re.compile(r"^Blocker reason")).fill("Waiting for supplier")
                                confirmation.get_by_role("button", name="Yes", exact=True).click()
                                confirmation.get_by_text("Blocker: pending").wait_for()
                                self.assertTrue(confirmation.get_by_role("button", name="Yes", exact=True).is_disabled())
                                self.assertTrue(confirmation.get_by_role("button", name="No", exact=True).is_disabled())
                                observer.get_by_text("Blocked", exact=True).wait_for()
                                self.assertEqual(page.locator('p').get_by_text("Not blocked", exact=True).count(), 1)
                                self.assertEqual(page.get_by_text("Waiting for supplier", exact=True).count(), 0)
                                confirmation.wait_for(state="hidden")
                                popup.get_by_text("Blocked", exact=True).wait_for()
                                popup.get_by_text("Waiting for supplier", exact=True).wait_for()
                                popup.get_by_label("Activity", exact=True).get_by_text("Task marked blocked", exact=False).wait_for()
                                flag = popup.get_by_text("· blocker", exact=True)
                                flag.wait_for()
                                assert_red(flag)
                                self.assertEqual(commands, ["POST"])
                                self.assertEqual(requests[0].post_data_json, {"revision": 0, "reason": "Waiting for supplier"})
                                self.assertEqual(requests[0].headers["x-csrf-token"], csrf)
                                self.assertIn("jext_session=", requests[0].all_headers()["cookie"])
                                observer.get_by_role("button", name="For You", exact=True).click()
                                messages = observer.get_by_role("list", name="Messages")
                                messages.get_by_text("Waiting for supplier", exact=False).wait_for()
                                message = messages.get_by_role("listitem").filter(has_text="Waiting for supplier")
                                assert_red(message.get_by_text("· Blocked", exact=True))
                                observer.get_by_role("button", name="Board", exact=True).click()
                                observer.get_by_text("Blocked", exact=True).wait_for()
                                popup.get_by_role("button", name="Close", exact=True).click()
                                actions.wait_for()
                                page.get_by_text("Blocked", exact=True).wait_for()
                                actions.click()
                                page.get_by_role("menuitem", name="Resolve blocker").click()
                                resolution = page.get_by_role("dialog", name="Resolve blocker?")
                                resolution.wait_for()
                                resolution.get_by_role("button", name="Yes", exact=True).click()
                                resolution.wait_for(state="hidden")
                                popup = page.get_by_role("dialog", name="Delivery Task")
                                popup.get_by_text("Not blocked", exact=True).wait_for()
                                popup.get_by_role("button", name="Open discussion").click()
                                popup.get_by_text("Waiting for supplier", exact=True).wait_for()
                                self.assertEqual(commands, ["POST", "DELETE"])
                                self.assertEqual(requests[1].post_data_json, {"revision": 1})
                                self.assertEqual(requests[1].headers["x-csrf-token"], csrf)
                                expect(observer.get_by_text("Blocked", exact=True)).to_have_count(0)
                                with sqlite3.connect(database) as db:
                                    self.assertEqual(db.execute("SELECT blocked, revision FROM tasks WHERE id='t'").fetchone(), (0, 2))
                                    self.assertEqual(db.execute("SELECT body, flag FROM work_messages WHERE task_id='t'").fetchall(), [("Waiting for supplier", "blocker")])
                                    self.assertEqual(db.execute("SELECT count(*) FROM work_activity_events WHERE task_id='t'").fetchone()[0], 1)
                                popup.get_by_role("button", name="Set blocker", exact=True).click()
                                confirmation.wait_for()
                                with sqlite3.connect(database) as db:
                                    db.execute("UPDATE roles SET capability_ids=? WHERE id='manager-role'",
                                               (json.dumps([c for c in CAPABILITIES if c != "set_blocker"]),))
                                confirmation.get_by_label(re.compile(r"^Blocker reason")).fill("Authority check")
                                confirmation.get_by_role("button", name="Yes", exact=True).click()
                                confirmation.get_by_text("Blocker: denied").wait_for()
                                confirmation.get_by_role("button", name="No", exact=True).click()
                                popup.get_by_text("Not blocked", exact=True).wait_for()
                                with sqlite3.connect(database) as db:
                                    self.assertEqual(db.execute("SELECT blocked, revision FROM tasks WHERE id='t'").fetchone(), (0, 2))
                                    self.assertEqual(db.execute("SELECT count(*) FROM work_messages WHERE task_id='t'").fetchone()[0], 1)
                                    db.execute("UPDATE roles SET capability_ids=? WHERE id='manager-role'", (json.dumps(CAPABILITIES),))
                                    db.execute("CREATE TRIGGER fail_uc91_activity BEFORE INSERT ON work_activity_events BEGIN SELECT RAISE(ABORT, 'test failure'); END")
                                popup.get_by_role("button", name="Set blocker", exact=True).click()
                                confirmation.wait_for()
                                confirmation.get_by_label(re.compile(r"^Blocker reason")).fill("Retain this reason")
                                confirmation.get_by_role("button", name="Yes", exact=True).click()
                                confirmation.get_by_text("Blocker: outcome uncertain").wait_for()
                                self.assertEqual(confirmation.get_by_label(re.compile(r"^Blocker reason")).input_value(), "Retain this reason")
                                self.assertTrue(confirmation.get_by_role("button", name="Close", exact=True).is_enabled())
                                confirmation.get_by_role("button", name="Close", exact=True).click()
                                popup.get_by_text("Not blocked", exact=True).wait_for()
                                popup.get_by_role("button", name="Set blocker", exact=True).click()
                                confirmation.wait_for()
                                self.assertEqual(confirmation.get_by_label(re.compile(r"^Blocker reason")).input_value(), "Retain this reason")
                                confirmation.get_by_role("button", name="No", exact=True).click()
                                with sqlite3.connect(database) as db:
                                    self.assertEqual(db.execute("SELECT blocked, revision FROM tasks WHERE id='t'").fetchone(), (0, 2))
                                    self.assertEqual(db.execute("SELECT count(*) FROM work_messages WHERE task_id='t'").fetchone()[0], 1)
                                self.assertEqual(errors, [])
                            except Exception:
                                print("Browser body:", page.locator("body").inner_text()[:5000])
                                print("Browser errors:", errors)
                                log.flush()
                                print("Server log:", (temp / "servers.log").read_text()[-5000:])
                                raise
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
