"""UC-171: Board personalization through Chromium, the real API, and SQLite."""
from __future__ import annotations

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
from typing import Any

from playwright.sync_api import expect, sync_playwright
from test_uc171_personalize import CAPABILITIES, PASSWORD, ROOT, environment, seed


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
    raise RuntimeError("Server did not become ready")


def open_board(page, origin: str, actor: str) -> None:
    page.goto(origin, wait_until="domcontentloaded")
    page.get_by_label("Email").first.fill(actor + "@example.test")
    page.get_by_label("Password").first.fill(PASSWORD)
    page.get_by_role("button", name="Sign in", exact=True).click()
    page.get_by_label("Workspace", exact=True).click()
    page.get_by_role("option", name="Workspace", exact=True).click()
    page.get_by_label("Project", exact=True).click()
    page.get_by_role("option", name="Project", exact=True).click()
    page.get_by_role("button", name="Board", exact=True).click()
    page.get_by_label("Sprint", exact=True).click()
    page.get_by_role("option").filter(has=page.get_by_text("Sprint", exact=True)).click()
    page.get_by_role("button", name=re.compile(r"In progress · 1 displayed")).wait_for()


class PersonalizeBrowserTest(unittest.TestCase):
    def test_personal_presentation_persistence_and_failed_refresh(self) -> None:
        with tempfile.TemporaryDirectory(prefix="jext-uc171-browser-") as directory:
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
            delay_reads = temp / "delay-reads"
            config.write_text(f'''import fs from 'node:fs';
export default {{ root: {json.dumps(str(ROOT))}, server: {{ host: '127.0.0.1', port: {web_port}, strictPort: true,
  https: {{ key: fs.readFileSync({json.dumps(str(key))}), cert: fs.readFileSync({json.dumps(str(cert))}) }},
  proxy: {{ '/api/workspaces/w/personal-arrangements/Board': {{ target: 'http://127.0.0.1:{api_port}', xfwd: true,
    selfHandleResponse: true, configure: proxy => {{
      proxy.on('proxyReq', req => req.setHeader('x-forwarded-proto', 'https'));
      proxy.on('proxyRes', (upstream, req, res) => {{
        const deliver = () => setTimeout(() => {{
          res.writeHead(upstream.statusCode, upstream.headers); upstream.pipe(res);
        }}, req.method === 'PUT' ? 3000 : 0);
        if (!fs.existsSync({json.dumps(str(delay_reads))})) return deliver();
        const timer = setInterval(() => {{
          if (!fs.existsSync({json.dumps(str(delay_reads))})) {{ clearInterval(timer); deliver(); }}
        }}, 20);
      }});
    }} }}, '/api': {{ target: 'http://127.0.0.1:{api_port}', xfwd: true,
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
                            writes: list[Any] = []
                            arrangement_requests = []
                            board_reads = []
                            page.on("pageerror", lambda error: errors.append(str(error)))
                            page.on("request", lambda request: (writes.append(request.post_data_json), arrangement_requests.append(request))
                                    if request.method == "PUT" and request.url.endswith("/personal-arrangements/Board") else None)
                            page.on("request", lambda request: board_reads.append(request)
                                    if request.method == "GET" and "/projects/pr/sprints/sp/work?collection=board_tasks" in request.url else None)
                            try:
                                open_board(page, origin, "manager")
                                self.assertTrue(board_reads)
                                self.assertIn("jext_session=", board_reads[0].all_headers().get("cookie", ""))
                                page.get_by_text("Personal arrangement: confirmed", exact=False).wait_for()
                                progress = page.get_by_role("button", name="In progress · 1 displayed · Collapse")
                                progress.focus()
                                page.keyboard.press("Enter")
                                collapsed = page.get_by_role("button", name="In progress · 1 displayed · Expand")
                                expect(collapsed).to_have_attribute("aria-expanded", "false")
                                expect(page.get_by_role("button", name="Actions for Delivery Task")).to_have_count(0)
                                page.get_by_text("Personal arrangement: saving", exact=False).wait_for()
                                page.get_by_role("button", name="Backlog · 0 displayed · Collapse").click()
                                page.get_by_role("button", name="Review · 0 displayed · Collapse").click()
                                page.get_by_text("Personal arrangement: confirmed", exact=False).wait_for()
                                self.assertEqual(len(writes), 2)
                                self.assertIn("/api/workspaces/w/personal-arrangements/Board", arrangement_requests[0].url)
                                self.assertIn("jext_session=", arrangement_requests[0].all_headers().get("cookie", ""))
                                self.assertTrue(arrangement_requests[0].headers.get("x-csrf-token"))
                                self.assertEqual((writes[0]["revision"], writes[0]["collapsedColumns"]), (-1, ["in_progress"]))
                                self.assertEqual(writes[1]["revision"], 0)
                                self.assertEqual(set(writes[1]["collapsedColumns"]), {"in_progress", "backlog", "review"})
                                with sqlite3.connect(database) as db:
                                    self.assertEqual(db.execute("SELECT workflow_status, revision FROM tasks WHERE id='t'").fetchone(), ("in_progress", 0))
                                    self.assertEqual(db.execute("SELECT revision FROM personal_workspace_arrangements WHERE account_id='manager'").fetchone(), (1,))
                                fresh = browser.new_page(ignore_https_errors=True, viewport={"width": 1400, "height": 900})
                                fresh.set_default_timeout(12000)
                                open_board(fresh, origin, "manager")
                                fresh.get_by_text("Personal arrangement: confirmed", exact=False).wait_for()
                                expect(fresh.get_by_role("button", name="In progress · 1 displayed · Expand")).to_have_attribute("aria-expanded", "false")
                                expect(fresh.get_by_role("button", name="Backlog · 0 displayed · Expand")).to_have_attribute("aria-expanded", "false")
                                fresh.close()
                                page.get_by_role("button", name="For You", exact=True).click()
                                page.get_by_role("button", name="Board", exact=True).click()
                                expect(page.get_by_role("button", name="In progress · 1 displayed · Expand")).to_have_attribute("aria-expanded", "false")
                                page.get_by_text("Personal arrangement: confirmed", exact=False).wait_for()
                                with sqlite3.connect(database) as db:
                                    db.execute("UPDATE roles SET capability_ids=? WHERE id='manager-role'", (json.dumps([c for c in CAPABILITIES if c != "personal_arrangement_read"]),))
                                page.get_by_role("button", name="For You", exact=True).click()
                                with page.expect_response(lambda response: response.request.method == "GET" and response.url.endswith("/personal-arrangements/Board") and response.status == 403):
                                    page.get_by_role("button", name="Board", exact=True).click()
                                page.get_by_text("Personal arrangement: denied", exact=False).wait_for()
                                page.get_by_role("button", name="In progress · 1 displayed · Expand").click()
                                expect(page.get_by_role("button", name="In progress · 1 displayed · Collapse")).to_have_attribute("aria-expanded", "true")
                                page.wait_for_timeout(500)
                                self.assertEqual(len(writes), 2)
                                with sqlite3.connect(database) as db:
                                    self.assertEqual(db.execute("SELECT revision FROM personal_workspace_arrangements WHERE account_id='manager'").fetchone(), (1,))
                                    self.assertEqual(db.execute("SELECT workflow_status, revision FROM tasks WHERE id='t'").fetchone(), ("in_progress", 0))

                                # A failed refresh while a save is in flight stops
                                # its queued follow-up even after the first receipt.
                                other = browser.new_page(ignore_https_errors=True, viewport={"width": 1400, "height": 900})
                                other.set_default_timeout(12000)
                                other_writes: list[Any] = []
                                other.on("request", lambda request: other_writes.append(request.post_data_json) if request.method == "PUT" and request.url.endswith("/personal-arrangements/Board") else None)
                                open_board(other, origin, "other")
                                other.get_by_text("Personal arrangement: confirmed", exact=False).wait_for()
                                other.get_by_role("button", name="In progress · 1 displayed · Collapse").click()
                                other.get_by_text("Personal arrangement: saving", exact=False).wait_for()
                                other.get_by_role("button", name="Backlog · 0 displayed · Collapse").click()
                                with sqlite3.connect(database) as db:
                                    db.execute("UPDATE roles SET capability_ids=? WHERE id='other-role'", (json.dumps([c for c in CAPABILITIES if c != "personal_arrangement_read"]),))
                                other.get_by_role("button", name="For You", exact=True).click()
                                with other.expect_response(lambda response: response.request.method == "GET" and response.url.endswith("/personal-arrangements/Board") and response.status == 403):
                                    other.get_by_role("button", name="Board", exact=True).click()
                                other.get_by_text("Personal arrangement: denied", exact=False).wait_for()
                                other.wait_for_timeout(3500)
                                other.get_by_text("Personal arrangement: denied", exact=False).wait_for()
                                self.assertEqual(len(other_writes), 1)
                                with sqlite3.connect(database) as db:
                                    row = db.execute("SELECT collapsed_columns, revision FROM personal_workspace_arrangements WHERE account_id='other'").fetchone()
                                    self.assertEqual((json.loads(row[0]), row[1]), (["in_progress"], 0))
                                other.close()

                                # The refresh can begin before a toggle changes the
                                # save ledger, then fail while that save is pending.
                                racer = browser.new_page(ignore_https_errors=True, viewport={"width": 1400, "height": 900})
                                racer.set_default_timeout(12000)
                                racer_writes: list[Any] = []
                                racer.on("request", lambda request: racer_writes.append(request.post_data_json) if request.method == "PUT" and request.url.endswith("/personal-arrangements/Board") else None)
                                open_board(racer, origin, "racer")
                                racer.get_by_text("Personal arrangement: confirmed", exact=False).wait_for()
                                with sqlite3.connect(database) as db:
                                    db.execute("UPDATE roles SET capability_ids=? WHERE id='racer-role'", (json.dumps([c for c in CAPABILITIES if c != "personal_arrangement_read"]),))
                                racer.get_by_role("button", name="For You", exact=True).click()
                                delay_reads.touch()
                                with racer.expect_request(lambda request: request.method == "GET" and request.url.endswith("/personal-arrangements/Board")):
                                    racer.get_by_role("button", name="Board", exact=True).click()
                                with racer.expect_request(lambda request: request.method == "PUT" and request.url.endswith("/personal-arrangements/Board")):
                                    racer.get_by_role("button", name="In progress · 1 displayed · Collapse").click()
                                racer.get_by_role("button", name="Backlog · 0 displayed · Collapse").click()
                                delay_reads.unlink()
                                racer.get_by_text("Personal arrangement: denied", exact=False).wait_for()
                                racer.wait_for_timeout(3500)
                                racer.get_by_text("Personal arrangement: denied", exact=False).wait_for()
                                self.assertEqual(len(racer_writes), 1)
                                with sqlite3.connect(database) as db:
                                    row = db.execute("SELECT collapsed_columns, revision FROM personal_workspace_arrangements WHERE account_id='racer'").fetchone()
                                    self.assertEqual((json.loads(row[0]), row[1]), (["in_progress"], 0))
                                racer.close()

                                initially_denied = browser.new_page(ignore_https_errors=True, viewport={"width": 1400, "height": 900})
                                initially_denied.set_default_timeout(12000)
                                denied_writes: list[Any] = []
                                initially_denied.on("request", lambda request: denied_writes.append(request.post_data_json) if request.method == "PUT" and request.url.endswith("/personal-arrangements/Board") else None)
                                open_board(initially_denied, origin, "other")
                                initially_denied.get_by_text("Personal arrangement: denied", exact=False).wait_for()
                                initially_denied.get_by_role("button", name="In progress · 1 displayed · Collapse").click()
                                expect(initially_denied.get_by_role("button", name="In progress · 1 displayed · Expand")).to_have_attribute("aria-expanded", "false")
                                initially_denied.wait_for_timeout(500)
                                self.assertEqual(denied_writes, [])
                                initially_denied.close()

                                # Another member sees their own empty arrangement. A
                                # concurrent creation makes their next save conflict.
                                member = browser.new_page(ignore_https_errors=True, viewport={"width": 1400, "height": 900})
                                member.set_default_timeout(12000)
                                member_writes: list[Any] = []
                                member.on("request", lambda request: member_writes.append(request.post_data_json) if request.method == "PUT" and request.url.endswith("/personal-arrangements/Board") else None)
                                open_board(member, origin, "member")
                                member.get_by_text("Personal arrangement: confirmed", exact=False).wait_for()
                                with sqlite3.connect(database) as db:
                                    db.execute("INSERT INTO personal_workspace_arrangements VALUES ('w', 'member', 'Board', ?, 0)", (json.dumps(["backlog"]),))
                                member.get_by_role("button", name="In progress · 1 displayed · Collapse").click()
                                member.get_by_text("Personal arrangement: conflict", exact=False).wait_for()
                                expect(member.get_by_role("button", name="In progress · 1 displayed · Expand")).to_have_attribute("aria-expanded", "false")
                                member.get_by_role("button", name="Review · 0 displayed · Collapse").click()
                                member.wait_for_timeout(500)
                                self.assertEqual(len(member_writes), 1)
                                with sqlite3.connect(database) as db:
                                    self.assertEqual(db.execute("SELECT collapsed_columns, revision FROM personal_workspace_arrangements WHERE account_id='member'").fetchone(), (json.dumps(["backlog"]), 0))
                                    self.assertEqual(db.execute("SELECT workflow_status, revision FROM tasks WHERE id='t'").fetchone(), ("in_progress", 0))
                                member.close()

                                # A fresh session reloads the authoritative preference
                                # after conflict. A failed write remains unconfirmed.
                                recovered = browser.new_page(ignore_https_errors=True, viewport={"width": 1400, "height": 900})
                                recovered.set_default_timeout(12000)
                                recovery_writes: list[Any] = []
                                recovered.on("request", lambda request: recovery_writes.append(request.post_data_json) if request.method == "PUT" and request.url.endswith("/personal-arrangements/Board") else None)
                                open_board(recovered, origin, "member")
                                recovered.get_by_text("Personal arrangement: confirmed", exact=False).wait_for()
                                expect(recovered.get_by_role("button", name="Backlog · 0 displayed · Expand")).to_have_attribute("aria-expanded", "false")
                                with sqlite3.connect(database) as db:
                                    db.execute("CREATE TRIGGER uc171_fail_update BEFORE UPDATE ON personal_workspace_arrangements BEGIN SELECT RAISE(ABORT, 'test failure'); END")
                                recovered.get_by_role("button", name="In progress · 1 displayed · Collapse").click()
                                recovered.get_by_text("Personal arrangement: uncertain", exact=False).wait_for()
                                expect(recovered.get_by_role("button", name="In progress · 1 displayed · Expand")).to_have_attribute("aria-expanded", "false")
                                recovered.get_by_role("button", name="Review · 0 displayed · Collapse").click()
                                recovered.wait_for_timeout(500)
                                self.assertEqual(len(recovery_writes), 1)
                                with sqlite3.connect(database) as db:
                                    self.assertEqual(db.execute("SELECT collapsed_columns, revision FROM personal_workspace_arrangements WHERE account_id='member'").fetchone(), (json.dumps(["backlog"]), 0))
                                    self.assertEqual(db.execute("SELECT workflow_status, revision FROM tasks WHERE id='t'").fetchone(), ("in_progress", 0))
                                recovered.close()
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
