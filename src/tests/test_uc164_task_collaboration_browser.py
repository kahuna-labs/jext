"""UC-164: non-assignee review comments in the real Board and popup."""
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
from test_uc164_task_collaboration import CAPABILITIES, PASSWORD, ROOT, environment, seed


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


def release_vite_transformer(vite: subprocess.Popen) -> None:
    # Once the loaded popup and its dependencies are in the browser, Vite's
    # esbuild child is no longer needed for the discussion API proxy.
    children = Path(f"/proc/{vite.pid}/task/{vite.pid}/children")
    for child in children.read_text().split():
        process = Path(f"/proc/{child}")
        try:
            if (process / "comm").read_text().strip() == "esbuild":
                os.kill(int(child), 15)
        except FileNotFoundError:
            pass


class TaskCollaborationBrowserTest(unittest.TestCase):
    def test_review_comment_confirmation_and_rejection(self) -> None:
        with tempfile.TemporaryDirectory(prefix="jext-uc164-browser-") as directory:
            temp = Path(directory)
            database = temp / "db.sqlite"
            seed(database)
            with sqlite3.connect(database) as db:
                db.execute("UPDATE tasks SET workflow_status='review' WHERE id='t'")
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
export default {{ root: {json.dumps(str(ROOT))}, cacheDir: {json.dumps(str(temp / 'vite-cache'))}, server: {{ host: '127.0.0.1', port: {web_port}, strictPort: true,
  https: {{ key: fs.readFileSync({json.dumps(str(key))}), cert: fs.readFileSync({json.dumps(str(cert))}) }},
  proxy: {{ '/api/workspaces/w/work/task/t/discussion': {{
    target: 'http://127.0.0.1:{api_port}', xfwd: true, selfHandleResponse: true,
    configure: proxy => {{
      proxy.on('proxyReq', req => req.setHeader('x-forwarded-proto', 'https'));
      proxy.on('proxyRes', (upstream, req, res) => setTimeout(() => {{
        res.writeHead(upstream.statusCode, upstream.headers); upstream.pipe(res);
      }}, req.method === 'POST' ? 2500 : 0));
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
                        browser = playwright.chromium.launch(headless=True, args=["--no-sandbox", "--disable-dev-shm-usage", "--no-zygote", "--single-process"])
                        try:
                            page = browser.new_page(ignore_https_errors=True, viewport={"width": 1400, "height": 900})
                            page.set_default_timeout(12000)
                            errors: list[str] = []
                            signed_in = [False]
                            comment_requests = []
                            page.on("pageerror", lambda error: errors.append(str(error)))
                            page.on("response", lambda response: errors.append(f"HTTP {response.status}: {response.url}")
                                    if response.status >= 400 and not (not signed_in[0] and response.status == 401 and
                                                                       response.url.endswith("/api/session")) else None)
                            page.on("request", lambda request: comment_requests.append(request) if request.method == "POST" and
                                    request.url.endswith("/api/workspaces/w/work/task/t/discussion") else None)
                            page.on("requestfailed", lambda request: errors.append(f"Request failed: {request.url}: {request.failure}"))
                            try:
                                page.goto(origin, wait_until="domcontentloaded")
                                page.get_by_label("Email").first.fill("other@example.test")
                                page.get_by_label("Password").first.fill(PASSWORD)
                                page.get_by_role("button", name="Sign in", exact=True).click()
                                page.get_by_label("Workspace", exact=True).click()
                                signed_in[0] = True
                                page.get_by_role("option", name="Workspace", exact=True).click()
                                page.get_by_label("Project", exact=True).click()
                                page.get_by_role("option", name="Project", exact=True).click()
                                page.get_by_role("button", name="Board", exact=True).click()
                                page.get_by_label("Sprint", exact=True).click()
                                page.get_by_role("option").filter(has=page.get_by_text("Sprint", exact=True)).click()
                                page.get_by_role("button", name="Actions for Delivery Task").click()
                                page.get_by_role("menuitem", name="Inspect", exact=True).click()
                                popup = page.get_by_role("dialog", name="Delivery Task")
                                popup.get_by_role("button", name="Open discussion").click()
                                popup.get_by_text("No messages.").wait_for()
                                release_vite_transformer(processes[1])
                                comment = popup.get_by_label("Comment", exact=True)
                                comment.wait_for()
                                send = popup.get_by_role("button", name="Send", exact=True)
                                expect(send).to_be_disabled()
                                comment.fill("   ")
                                expect(send).to_be_disabled()
                                comment.fill("A review from another contributor")
                                popup.get_by_label("Review comment").check()
                                send.click()
                                popup.get_by_role("button", name="Sending…").wait_for()
                                self.assertEqual(popup.get_by_text("A review from another contributor", exact=True).count(), 0)
                                self.assertEqual(popup.get_by_text("Comment saved.").count(), 0)
                                comment.fill("A newer draft")
                                popup.get_by_text("Comment saved.").wait_for()
                                popup.get_by_text("A review from another contributor", exact=True).wait_for()
                                self.assertEqual(len(comment_requests), 1)
                                self.assertIn("jext_session=", comment_requests[0].all_headers().get("cookie", ""))
                                self.assertTrue(comment_requests[0].headers.get("x-csrf-token"))
                                self.assertEqual(comment_requests[0].post_data_json["context"], {"projectId": "pr", "sprintId": "sp"})
                                self.assertEqual(comment.input_value(), "A newer draft")
                                with sqlite3.connect(database) as db:
                                    self.assertEqual(db.execute("SELECT author_id, body, flag FROM work_messages WHERE task_id='t'").fetchall(),
                                                     [("other", "A review from another contributor", "review")])
                                    db.execute("UPDATE roles SET capability_ids=? WHERE id='other-role'",
                                               (json.dumps([c for c in CAPABILITIES if c != "comment_create"]),))
                                send.click()
                                popup.get_by_text("Comment was rejected. Your draft is retained.").wait_for()
                                expected_rejection = f"HTTP 403: {origin}/api/workspaces/w/work/task/t/discussion"
                                self.assertIn(expected_rejection, errors)
                                errors.remove(expected_rejection)
                                self.assertEqual(comment.input_value(), "A newer draft")
                                self.assertEqual(popup.get_by_text("A newer draft", exact=True).count(), 0)
                                popup.get_by_role("button", name="Refresh discussion").click()
                                popup.get_by_text("Posting is unavailable for this discussion.").wait_for()
                                with sqlite3.connect(database) as db:
                                    self.assertEqual(db.execute("SELECT count(*) FROM work_messages WHERE task_id='t'").fetchone()[0], 1)
                                    db.execute("UPDATE roles SET capability_ids=? WHERE id='other-role'", (json.dumps(CAPABILITIES),))
                                popup.get_by_role("button", name="Refresh discussion").click()
                                comment.wait_for()
                                self.assertEqual(comment.input_value(), "A newer draft")
                                self.assertEqual(errors, [])
                            except Exception:
                                if not page.is_closed():
                                    try:
                                        print("Browser body:", page.locator("body").inner_text(timeout=2000)[:5000])
                                    except Exception:
                                        pass
                                print("Page errors:", errors)
                                log.flush()
                                print("Server log:", (temp / "servers.log").read_text()[-6000:])
                                raise
                        finally:
                            browser.close()
                finally:
                    for process in reversed(processes):
                        if process.poll() is None:
                            process.terminate()
                    for process in reversed(processes):
                        try:
                            process.wait(timeout=10)
                        except subprocess.TimeoutExpired:
                            process.kill()
                            process.wait(timeout=5)


if __name__ == "__main__":
    unittest.main()
