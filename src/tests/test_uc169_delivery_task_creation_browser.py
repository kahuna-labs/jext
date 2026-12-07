"""UC-169: real Outline and popup Task creation in a browser."""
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
from test_uc169_delivery_task_creation import ROOT, PASSWORD, environment, seed


def port() -> int:
    with socket.socket() as listener:
        listener.bind(("127.0.0.1", 0))
        return listener.getsockname()[1]


def ready(number: int, processes: list[subprocess.Popen]) -> None:
    deadline = time.monotonic() + 30
    while time.monotonic() < deadline:
        if any(process.poll() is not None for process in processes):
            raise RuntimeError("A server exited before becoming ready")
        try:
            with socket.create_connection(("127.0.0.1", number), timeout=0.2):
                return
        except OSError:
            time.sleep(0.1)
    raise RuntimeError("Server did not become ready")


class DeliveryTaskCreationBrowserTest(unittest.TestCase):
    def test_outline_create_cancel_and_refresh(self) -> None:
        with tempfile.TemporaryDirectory(prefix="jext-uc169-browser-") as directory:
            temp = Path(directory)
            database = temp / "db.sqlite"
            seed(database)
            api_port, web_port = port(), port()
            while api_port == web_port:
                web_port = port()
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
                            page.set_default_timeout(12000)
                            errors: list[str] = []
                            page.on("pageerror", lambda error: errors.append(str(error)))
                            try:
                                page.goto(origin, wait_until="domcontentloaded")
                                page.get_by_label("Email").first.fill("manager@example.test")
                                page.get_by_label("Password").first.fill(PASSWORD)
                                page.get_by_role("button", name="Sign in", exact=True).click()
                                page.get_by_label("Workspace", exact=True).click()
                                page.get_by_role("option", name="Workspace", exact=True).click()
                                page.get_by_label("Project", exact=True).click()
                                page.get_by_role("option", name="Project", exact=True).click()
                                page.get_by_role("button", name="Outline", exact=True).click()
                                page.get_by_label("Sprint", exact=True).click()
                                page.get_by_role("option").filter(has=page.get_by_text("Sprint", exact=True)).click()
                                proposed = page.locator("aside")
                                proposed.get_by_role("button", name="Add Task").click()
                                popup = page.get_by_role("dialog", name="Proposed Story")
                                popup.get_by_text("New Task", exact=True).wait_for()
                                expect(popup.get_by_role("form", name="Edit work item").get_by_label("Title", exact=True)).to_be_disabled()
                                popup.get_by_role("region", name="Create Task").get_by_label("Work key", exact=True).fill("CANCELLED")
                                popup.get_by_role("region", name="Create Task").get_by_label("Title", exact=True).fill("Cancelled draft")
                                popup.get_by_role("button", name="Cancel", exact=True).click()
                                expect(popup.get_by_text("New Task", exact=True)).to_be_hidden()
                                with sqlite3.connect(database) as db:
                                    self.assertEqual(db.execute("SELECT count(*) FROM tasks").fetchone()[0], 0)
                                popup.get_by_role("button", name="Create Task", exact=True).click()
                                expect(popup.get_by_role("region", name="Create Task").get_by_label("Work key", exact=True)).to_have_value("")
                                popup.get_by_role("region", name="Create Task").get_by_label("Work key", exact=True).fill("T-PROP")
                                popup.get_by_role("region", name="Create Task").get_by_label("Title", exact=True).fill("Proposed task")
                                with page.expect_response(lambda response: response.request.method == "POST" and response.url.endswith(
                                        "/api/workspaces/w/projects/pr/sprints/sp/stories/proposed/tasks")) as created:
                                    popup.get_by_role("button", name="Create", exact=True).click()
                                self.assertEqual(created.value.status, 200)
                                self.assertIn("jext_session=", created.value.request.all_headers().get("cookie", ""))
                                self.assertTrue(created.value.request.headers.get("x-csrf-token"))
                                self.assertEqual(created.value.json()["storyId"], "proposed")
                                self.assertIsNone(created.value.json()["membership"])
                                popup.get_by_text("Task created.", exact=True).wait_for()
                                popup.get_by_role("button", name="Close", exact=True).click()
                                page.get_by_role("button", name="Admitted Story", exact=False).first.click()
                                popup = page.get_by_role("dialog", name="Admitted Story")
                                popup.get_by_role("button", name="Create Task", exact=True).click()
                                popup.get_by_role("region", name="Create Task").get_by_label("Work key", exact=True).fill("T-ADMIT")
                                popup.get_by_role("region", name="Create Task").get_by_label("Title", exact=True).fill("Admitted task")
                                with page.expect_response(lambda response: response.request.method == "POST" and response.url.endswith(
                                        "/api/workspaces/w/projects/pr/sprints/sp/stories/admitted/tasks")) as admitted_created:
                                    popup.get_by_role("button", name="Create", exact=True).click()
                                self.assertEqual(admitted_created.value.status, 200)
                                self.assertIn("jext_session=", admitted_created.value.request.all_headers().get("cookie", ""))
                                self.assertTrue(admitted_created.value.request.headers.get("x-csrf-token"))
                                self.assertEqual(admitted_created.value.json()["membership"]["storyId"], "admitted")
                                self.assertEqual(admitted_created.value.json()["membership"]["sprintId"], "sp")
                                popup.get_by_text("Task created.", exact=True).wait_for()
                                popup.get_by_role("button", name="Close", exact=True).click()
                                page.get_by_text("Admitted task", exact=False).first.wait_for()
                                page.get_by_role("button", name="Plan", exact=True).click()
                                available = page.get_by_role("complementary", name="Available Stories")
                                available.get_by_role("button", name="Epic", exact=True).click()
                                available.get_by_role("button", name="PROPOSED · Proposed Story").click()
                                popup = page.get_by_role("dialog", name="Proposed Story")
                                expect(popup.get_by_role("form", name="Edit work item")).to_have_count(0)
                                popup.get_by_role("button", name="Create Task", exact=True).click()
                                popup.get_by_role("region", name="Create Task").get_by_label("Work key", exact=True).fill("T-PLAN")
                                popup.get_by_role("region", name="Create Task").get_by_label("Title", exact=True).fill("Plan task")
                                with sqlite3.connect(database) as db:
                                    db.execute("UPDATE stories SET revision=revision+1 WHERE id='proposed'")
                                popup.get_by_role("button", name="Create", exact=True).click()
                                popup.get_by_text("The Story changed. Refresh it before retrying; your Task draft is retained.", exact=True).wait_for()
                                expect(popup.get_by_role("button", name="Create", exact=True)).to_be_disabled()
                                popup.get_by_role("button", name="Refresh Story", exact=True).click()
                                popup.get_by_text("Story refreshed. Review your Task draft before retrying.", exact=True).wait_for()
                                expect(popup.get_by_role("region", name="Create Task").get_by_label("Title", exact=True)).to_have_value("Plan task")
                                popup.get_by_role("button", name="Create", exact=True).click()
                                popup.get_by_text("Task created.", exact=True).wait_for()
                                popup.get_by_role("button", name="Close", exact=True).click()
                                with sqlite3.connect(database) as db:
                                    self.assertEqual(db.execute("SELECT story_id, work_key FROM tasks ORDER BY work_key").fetchall(),
                                                     [("admitted", "T-ADMIT"), ("proposed", "T-PLAN"), ("proposed", "T-PROP")])
                                    self.assertEqual(db.execute("SELECT story_id FROM sprint_tasks").fetchall(), [("admitted",)])
                                self.assertEqual(errors, [])
                            except Exception:
                                print("Browser body:", page.locator("body").inner_text()[:5000])
                                print("Browser errors:", errors)
                                raise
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
