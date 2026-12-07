"""UC-89: Board and popup execution through Chromium and the real API."""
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

from playwright.sync_api import Request, expect, sync_playwright
from test_uc89_task_execution import CAPS, ROOT, PASSWORD, environment, seed


def free_port() -> int:
    with socket.socket() as listener:
        listener.bind(("127.0.0.1", 0))
        return listener.getsockname()[1]


def ready(port: int, processes: list[subprocess.Popen]) -> None:
    deadline = time.monotonic() + 30
    while time.monotonic() < deadline:
        if any(process.poll() is not None for process in processes):
            raise RuntimeError("Server exited before becoming ready")
        try:
            with socket.create_connection(("127.0.0.1", port), timeout=0.2):
                return
        except OSError:
            time.sleep(0.1)
    raise RuntimeError("Server did not become ready")


def open_board(page, origin: str, actor: str) -> str:
    page.goto(origin, wait_until="domcontentloaded")
    page.get_by_label("Email").first.fill(actor + "@example.test")
    page.get_by_label("Password").first.fill(PASSWORD)
    with page.expect_response(lambda response: response.url.endswith("/api/session/sign-in")) as login:
        page.get_by_role("button", name="Sign in", exact=True).click()
    if login.value.json()["accountId"] != actor:
        raise AssertionError("The signed-in account does not match the requested actor")
    csrf = login.value.headers["x-csrf-token"]
    page.get_by_label("Workspace", exact=True).click()
    page.get_by_role("option", name="Workspace", exact=True).click()
    page.get_by_label("Project", exact=True).click()
    page.get_by_role("option", name="Project", exact=True).click()
    page.get_by_role("button", name="Board", exact=True).click()
    page.get_by_label("Sprint", exact=True).click()
    page.get_by_role("option").filter(has=page.get_by_text("Sprint", exact=True)).click()
    page.get_by_role("button", name="Actions for Delivery Task").wait_for()
    return csrf


class TaskExecutionBrowserTest(unittest.TestCase):
    def test_board_popup_confirmation_and_uncertain_recovery(self) -> None:
        with tempfile.TemporaryDirectory(prefix="jext-uc89-browser-") as directory:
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
            lose_response = temp / "lose-response"
            config = temp / "vite.config.mjs"
            config.write_text(f'''import fs from 'node:fs';
export default {{ root: {json.dumps(str(ROOT))}, server: {{ host: '127.0.0.1', port: {web_port}, strictPort: true,
  https: {{ key: fs.readFileSync({json.dumps(str(key))}), cert: fs.readFileSync({json.dumps(str(cert))}) }},
  proxy: {{ '/api/workspaces/w/projects/pr/sprints/sp/tasks/t/execution': {{
    target: 'http://127.0.0.1:{api_port}', xfwd: true, selfHandleResponse: true,
    configure: proxy => {{
      proxy.on('proxyReq', req => req.setHeader('x-forwarded-proto', 'https'));
      proxy.on('proxyRes', (upstream, req, res) => setTimeout(() => {{
        if (req.method === 'POST' && fs.existsSync({json.dumps(str(lose_response))})) {{ upstream.resume(); res.destroy(); }}
        else {{ res.writeHead(upstream.statusCode, upstream.headers); upstream.pipe(res); }}
      }}, req.method === 'POST' ? 1200 : 0));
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
                            page = browser.new_page(ignore_https_errors=True, viewport={"width": 1600, "height": 900})
                            page.set_default_timeout(15000)
                            errors: list[str] = []
                            posts: list[dict] = []
                            execution_requests: list[Request] = []
                            page.on("pageerror", lambda error: errors.append(str(error)))
                            def record_execution(request: Request) -> None:
                                if request.method == "POST" and request.url.endswith("/tasks/t/execution"):
                                    body = request.post_data_json
                                    assert isinstance(body, dict)
                                    posts.append(body)
                                    execution_requests.append(request)
                            page.on("request", record_execution)
                            page.emulate_media(reduced_motion="reduce")
                            csrf = open_board(page, origin, "assigned")
                            drag = page.get_by_role("button", name="Drag Delivery Task to a workflow column")
                            expect(drag).to_be_enabled()
                            # A same-column drop does not write or create a shared order.
                            source = drag.bounding_box()
                            target = page.get_by_role("button", name="In progress · 1 displayed · Collapse").bounding_box()
                            assert source is not None and target is not None
                            page.mouse.move(source["x"] + source["width"] / 2, source["y"] + source["height"] / 2)
                            page.mouse.down()
                            page.mouse.move(source["x"] + source["width"] / 2 + 30, source["y"] + source["height"] / 2, steps=8)
                            page.wait_for_timeout(150)
                            self.assertNotEqual(page.get_by_role("button", name="In progress · 1 displayed · Collapse").locator("..").evaluate("el => getComputedStyle(el).outlineStyle"), "none")
                            page.mouse.up()
                            page.wait_for_timeout(250)
                            self.assertEqual(posts, [])
                            drag.focus()
                            page.keyboard.press("Space")
                            expect(drag).to_have_attribute("aria-pressed", "true")
                            page.wait_for_timeout(100)
                            page.keyboard.press("ArrowRight")
                            page.keyboard.press("Escape")
                            expect(drag).not_to_have_attribute("aria-pressed", "true")
                            self.assertEqual(posts, [])
                            # Inspection and a percentage-only update in the shared popup.
                            page.get_by_role("button", name="Delivery Task", exact=False).first.click()
                            popup = page.get_by_role("dialog", name="Delivery Task")
                            popup.get_by_role("form", name="Task execution").wait_for()
                            popup.get_by_label("Completion (%)").fill("35")
                            popup.get_by_role("button", name="Update execution").click()
                            popup.get_by_text("Execution pending").wait_for()
                            expect(popup.get_by_role("button", name="Update execution")).to_be_disabled()
                            popup.get_by_text("Task execution confirmed.").wait_for()
                            popup.get_by_role("button", name="Close", exact=True).click()
                            page.get_by_text("Completion: 35%").wait_for()
                            self.assertEqual(posts[0]["intent"], {"completionPercentage": 35})
                            self.assertEqual(posts[0]["scope"], {"actorId": "assigned", "workspaceId": "w", "projectId": "pr",
                                                                "sprintId": "sp", "taskId": "t"})
                            self.assertEqual(execution_requests[0].headers["x-csrf-token"], csrf)
                            self.assertIn("jext_session=", execution_requests[0].all_headers()["cookie"])
                            self.assertTrue(execution_requests[0].headers["idempotency-key"])
                            # An eligible drag moves the Task without changing its percentage.
                            expect(drag).to_be_enabled()
                            source = drag.bounding_box()
                            target = page.get_by_role("button", name="Review · 0 displayed · Collapse").bounding_box()
                            assert source is not None and target is not None
                            page.mouse.move(source["x"] + source["width"] / 2, source["y"] + source["height"] / 2)
                            page.mouse.down()
                            page.mouse.move(source["x"] + source["width"] / 2 + 12, source["y"] + source["height"] / 2, steps=3)
                            page.wait_for_timeout(150)
                            review_column = page.get_by_role("button", name="Review · 0 displayed · Collapse").locator("..")
                            found = False
                            for step in range(1, 31):
                                x = source["x"] + source["width"] / 2 + (target["x"] + target["width"] / 2 - source["x"] - source["width"] / 2) * step / 30
                                page.mouse.move(x, source["y"] + source["height"] / 2)
                                page.wait_for_timeout(30)
                                if review_column.evaluate("el => getComputedStyle(el).outlineStyle") != "none":
                                    found = True
                                    break
                            self.assertTrue(found, "Review was not offered as a drag target")
                            page.mouse.up()
                            page.get_by_text("Execution pending").wait_for()
                            page.get_by_text("Task move confirmed.").wait_for()
                            page.get_by_role("button", name="Review · 1 displayed · Collapse").wait_for()
                            self.assertEqual(posts[1]["intent"], {"workflowStatus": "review"})
                            # Completion cancellation sends nothing, confirmation sets both fields.
                            page.get_by_role("button", name="Actions for Delivery Task").click()
                            page.get_by_role("menuitem", name="Move to Done").click()
                            confirm = page.get_by_role("dialog", name="Complete Task")
                            confirm.get_by_role("button", name="Cancel").click()
                            self.assertEqual(len(posts), 2)
                            page.get_by_role("button", name="Actions for Delivery Task").click()
                            page.get_by_role("menuitem", name="Move to Done").click()
                            page.get_by_role("dialog", name="Complete Task").get_by_role("button", name="Confirm").click()
                            page.get_by_text("Execution pending").wait_for()
                            page.get_by_text("Task move confirmed.").wait_for()
                            page.get_by_role("button", name="Done · 1 displayed · Collapse").wait_for()
                            self.assertEqual(posts[2]["intent"], {"workflowStatus": "done", "completionPercentage": 100})
                            # Reopening requires a sub-100 value. Lose the response after commit,
                            # then resolve only via the matching Task-specific outcome.
                            page.get_by_role("button", name="Actions for Delivery Task").click()
                            page.get_by_role("menuitem", name="Move to Review").click()
                            reopen = page.get_by_role("dialog", name="Reopen Task")
                            reopen.get_by_label("Completion after reopening (%)").fill("100")
                            expect(reopen.get_by_role("button", name="Confirm")).to_be_disabled()
                            reopen.get_by_label("Completion after reopening (%)").fill("60")
                            lose_response.touch()
                            reopen.get_by_role("button", name="Confirm").click()
                            page.get_by_text("Execution outcome uncertain", exact=True).wait_for()
                            expect(page.get_by_role("button", name="Drag Delivery Task to a workflow column")).to_be_disabled()
                            with sqlite3.connect(database) as db:
                                db.execute("UPDATE roles SET capability_ids=? WHERE id='assigned-role'", (json.dumps([c for c in CAPS if c != "task_execution_recovery"]),))
                            page.get_by_role("button", name="Refresh status").click()
                            page.get_by_text("Unable to load Task execution outcome.").wait_for()
                            expect(page.get_by_text("Execution outcome uncertain", exact=True)).to_have_count(1)
                            expect(page.get_by_role("button", name="Drag Delivery Task to a workflow column")).to_be_disabled()
                            with sqlite3.connect(database) as db:
                                db.execute("UPDATE roles SET capability_ids=? WHERE id='assigned-role'", (json.dumps(CAPS),))
                            page.get_by_role("button", name="Refresh status").click()
                            page.get_by_role("button", name="Review · 1 displayed · Collapse").wait_for()
                            expect(page.get_by_text("Execution outcome uncertain", exact=True)).to_have_count(0)
                            self.assertEqual(len(posts), 4)
                            self.assertEqual(posts[3]["intent"], {"workflowStatus": "review", "completionPercentage": 60})
                            with sqlite3.connect(database) as db:
                                self.assertEqual(db.execute("SELECT workflow_status, completion_percentage, completed, revision FROM tasks WHERE id='t'").fetchone(), ("review", 60, 0, 4))
                                self.assertEqual(db.execute("SELECT count(*) FROM task_execution_events").fetchone()[0], 4)
                            # A stale projection receives a real revision conflict and refreshes.
                            lose_response.unlink()
                            with sqlite3.connect(database) as db:
                                db.execute("UPDATE tasks SET revision=revision+1 WHERE id='t'")
                            page.get_by_role("button", name="Actions for Delivery Task").click()
                            page.get_by_role("menuitem", name="Move to Backlog").click()
                            page.get_by_text("Task or workflow changed. Refresh before retrying.").wait_for()
                            page.get_by_role("button", name="Review · 1 displayed · Collapse").wait_for()
                            with sqlite3.connect(database) as db:
                                self.assertEqual(db.execute("SELECT workflow_status, revision FROM tasks WHERE id='t'").fetchone(), ("review", 5))
                                self.assertEqual(db.execute("SELECT count(*) FROM task_execution_events").fetchone()[0], 4)
                            # A Product owner can inspect but cannot progress the Task.
                            page.close()
                            other = browser.new_page(ignore_https_errors=True, viewport={"width": 1600, "height": 900})
                            other.set_default_timeout(15000)
                            open_board(other, origin, "owner")
                            expect(other.get_by_role("button", name="Drag Delivery Task to a workflow column")).to_be_disabled()
                            other.get_by_role("button", name="Delivery Task", exact=False).first.click()
                            other_popup = other.get_by_role("dialog", name="Delivery Task")
                            other_popup.wait_for()
                            expect(other_popup.get_by_role("form", name="Task execution")).to_have_count(0)
                            other.close()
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
