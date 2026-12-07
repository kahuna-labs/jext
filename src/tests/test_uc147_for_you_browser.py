"""UC-147: For You, shared inspection, live rereads and Sprint navigation."""
from __future__ import annotations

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

from playwright.sync_api import expect, sync_playwright
from test_uc147_for_you import CAPABILITIES, PASSWORD, ROOT, environment, seed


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


class ForYouBrowserTest(unittest.TestCase):
    def test_attention_inspection_live_refresh_and_sprint_navigation(self) -> None:
        with tempfile.TemporaryDirectory(prefix="jext-uc147-browser-") as directory:
            temp = Path(directory)
            database = temp / "db.sqlite"
            seed(database)
            with sqlite3.connect(database) as db:
                db.execute("UPDATE tasks SET blocked=0 WHERE id='t'")
                db.execute("UPDATE roles SET capability_ids=? WHERE id='assigned-role'",
                           (json.dumps(CAPABILITIES + ["timeline_calendar_read"]),))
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
  proxy: {{ '/api': {{ target: 'http://127.0.0.1:{api_port}', xfwd: true,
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
                            page.set_default_timeout(15000)
                            errors: list[str] = []
                            page.on("pageerror", lambda error: errors.append(str(error)))
                            page.goto(origin, wait_until="domcontentloaded")
                            page.get_by_label("Email").first.fill("assigned@example.test")
                            page.get_by_label("Password").first.fill(PASSWORD)
                            page.get_by_role("button", name="Sign in", exact=True).click()
                            page.get_by_label("Workspace", exact=True).click()
                            page.get_by_role("option", name="Workspace", exact=True).click()
                            page.get_by_role("button", name="For You", exact=True).click()
                            card = page.get_by_role("button", name="T-1 Delivery Task", exact=False)
                            card.wait_for()
                            card.get_by_text("Reassigned", exact=True).wait_for()
                            card.get_by_text("Review", exact=True).wait_for()
                            messages = page.get_by_role("list", name="Messages")
                            messages.get_by_text("Please review", exact=False).wait_for()
                            messages.get_by_text("Waiting for supplier", exact=False).wait_for()
                            expect(messages.get_by_text("Other person's message", exact=False)).to_have_count(0)
                            page.get_by_role("list", name="Burndown samples for Sprint").get_by_text("1 remaining Tasks").wait_for()

                            with page.expect_response(lambda r: "/projects/pr/sprints/sp/objects/task/t" in r.url) as task_response:
                                card.click()
                            self.assertEqual(task_response.value.status, 200)
                            self.assertIn("jext_session=", task_response.value.request.all_headers().get("cookie", ""))
                            self.assertEqual((task_response.value.json()["objectType"], task_response.value.json()["id"]), ("task", "t"))
                            popup = page.get_by_role("dialog", name="Delivery Task")
                            popup.wait_for()
                            popup.get_by_role("button", name="Close", exact=True).click()
                            popup.wait_for(state="hidden")

                            # A real unavailable authorization decision fails the protected
                            # reread. Existing scoped data remains visibly stale until Retry.
                            with sqlite3.connect(database) as db:
                                db.execute("INSERT INTO security_policies VALUES ('unavailable', 'w', 'item', 't', '{\"unknown\":true}', 0)")
                            page.get_by_role("button", name="Timeline", exact=True).click()
                            with page.expect_response(lambda r: r.url.endswith("/for-you")) as failed_read:
                                page.get_by_role("button", name="For You", exact=True).click()
                            self.assertEqual(failed_read.value.status, 503)
                            page.get_by_text("Previously loaded data is stale.", exact=False).wait_for()
                            card.wait_for()
                            with sqlite3.connect(database) as db:
                                db.execute("DELETE FROM security_policies WHERE id='unavailable'")
                            with page.expect_response(lambda r: r.url.endswith("/for-you")) as retried:
                                page.get_by_role("button", name="Retry", exact=True).click()
                            self.assertEqual(retried.value.status, 200)
                            expect(page.get_by_text("Previously loaded data is stale.", exact=False)).to_have_count(0)
                            card.wait_for()

                            deadline = time.monotonic() + 15
                            while 'GET /api/workspaces/w/live/invalidations HTTP/1.1" 200' not in (temp / "servers.log").read_text():
                                if time.monotonic() >= deadline:
                                    raise RuntimeError("Live subscription did not start")
                                time.sleep(0.1)
                            api = playwright.request.new_context(base_url=origin, ignore_https_errors=True)
                            try:
                                login = api.post("/api/session/sign-in", headers={"Origin": origin},
                                    data={"email": "manager@example.test", "password": PASSWORD, "attemptId": "manager"})
                                self.assertEqual(login.status, 200, login.text())
                                response = api.post("/api/workspaces/w/projects/pr/sprints/sp/tasks/t/blocker",
                                    headers={"Origin": origin, "X-CSRF-Token": login.headers["x-csrf-token"]},
                                    data={"revision": 0, "reason": "Newly blocked"})
                                self.assertEqual(response.status, 200, response.text())
                            finally:
                                api.dispose()
                            card.get_by_text("Blocked", exact=True).wait_for()
                            messages.get_by_text("Newly blocked", exact=False).wait_for()

                            with page.expect_response(lambda r: "/delivery-sprints/sp/context" in r.url) as sprint_response:
                                page.get_by_role("button", name="Sprint", exact=True).click()
                            self.assertEqual(sprint_response.value.status, 200)
                            page.get_by_role("heading", name="Outline", exact=True).wait_for()
                            page.get_by_text("Delivery Task", exact=False).first.wait_for()
                            self.assertEqual(errors, [])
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
