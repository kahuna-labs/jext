"""UC-165: handoff and recipient responses in the real popup and protected API."""
from __future__ import annotations

import json
import os
from pathlib import Path
import sqlite3
import subprocess
import sys
import tempfile
import time
import unittest

from playwright.sync_api import expect, sync_playwright
from test_uc91_task_blocker import PASSWORD, ROOT, environment
from test_uc91_task_blocker_browser import free_port, ready
from test_uc165_task_reassignment import OWNERSHIP_CAPABILITIES, seed_handoff


class TaskReassignmentBrowserTest(unittest.TestCase):
    def test_popup_handoff_refusal_acceptance_and_manager_assignment(self) -> None:
        with tempfile.TemporaryDirectory(prefix="jext-uc165-browser-") as directory:
            temp = Path(directory)
            database = temp / "db.sqlite"
            seed_handoff(database)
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
  proxy: {{ '/api/workspaces/w/projects/pr/sprints/sp/tasks/t/': {{
    target: 'http://127.0.0.1:{api_port}', xfwd: true, selfHandleResponse: true,
    configure: proxy => {{
      proxy.on('proxyReq', req => req.setHeader('x-forwarded-proto', 'https'));
      proxy.on('proxyRes', (upstream, req, res) => setTimeout(() => {{
        res.writeHead(upstream.statusCode, upstream.headers); upstream.pipe(res);
      }}, 2500));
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
                            def board(actor):
                                page = browser.new_page(ignore_https_errors=True, viewport={"width": 1400, "height": 900})
                                page.set_default_timeout(12000)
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
                                page.get_by_role("button", name="Actions for Delivery Task").wait_for()
                                return page

                            def open_action(page, action):
                                page.get_by_role("button", name="Actions for Delivery Task").click()
                                page.get_by_role("menuitem", name=action, exact=True).click()
                                popup = page.get_by_role("dialog", name="Delivery Task")
                                popup.wait_for()
                                return popup

                            def choose_recipient(popup, label):
                                popup.get_by_label("Recipient").click()
                                popup.page.get_by_role("option", name=label, exact=True).click()

                            no_receivers = [cap for cap in OWNERSHIP_CAPABILITIES if cap != "task_receive_handoff"]
                            with sqlite3.connect(database) as db:
                                db.execute("UPDATE roles SET capability_ids=?", (json.dumps(no_receivers),))
                                db.execute("UPDATE roles SET capability_ids=? WHERE id='assigned-role'", (json.dumps([cap for cap in no_receivers if cap != "task_recipients_read"]),))
                            sender = board("assigned")
                            commands = []
                            command_requests = []
                            sender.on("request", lambda request: (commands.append(request.method), command_requests.append(request))
                                      if request.url.endswith("/tasks/t/handoffs") else None)
                            popup = open_action(sender, "Hand off Task")
                            popup.get_by_text("Access to Recipient choices was denied.").wait_for()
                            with sqlite3.connect(database) as db:
                                db.execute("UPDATE roles SET capability_ids=? WHERE id='assigned-role'", (json.dumps(no_receivers),))
                            popup.get_by_role("button", name="Retry", exact=True).click()
                            popup.get_by_text("No eligible recipients.").wait_for()
                            with sqlite3.connect(database) as db:
                                db.execute("UPDATE roles SET capability_ids=?", (json.dumps(OWNERSHIP_CAPABILITIES),))
                            popup.get_by_role("button", name="Close", exact=True).click()
                            popup = open_action(sender, "Hand off Task")
                            recipient = board("other")
                            choose_recipient(popup, "Other")
                            self.assertTrue(popup.get_by_role("button", name="Hand off", exact=True).is_disabled())
                            popup.get_by_label("Handoff reason").fill("Please take over")
                            popup.get_by_role("button", name="Hand off", exact=True).click()
                            confirmation = sender.get_by_role("dialog", name="Confirm Task handoff")
                            confirmation.wait_for()
                            confirmation.get_by_role("button", name="Cancel", exact=True).click()
                            self.assertEqual(commands, [])
                            with sqlite3.connect(database) as db:
                                self.assertEqual(db.execute("SELECT owner_id, reassignment_pending, revision FROM tasks WHERE id='t'").fetchone(), ("assigned", 0, 0))
                                db.execute("CREATE TRIGGER fail_uc165_browser BEFORE INSERT ON work_activity_events BEGIN SELECT RAISE(ABORT, 'test failure'); END")
                            popup.get_by_role("button", name="Hand off", exact=True).click()
                            confirmation.get_by_role("button", name="Confirm handoff", exact=True).click()
                            confirmation.get_by_text("Handoff: outcome uncertain").wait_for()
                            expect(confirmation.get_by_role("button", name="Confirm handoff", exact=True)).to_be_enabled()
                            expect(confirmation.get_by_text("Reason: Please take over", exact=True)).to_be_visible()
                            with sqlite3.connect(database) as db:
                                self.assertEqual(db.execute("SELECT owner_id, reassignment_pending, revision FROM tasks WHERE id='t'").fetchone(), ("assigned", 0, 0))
                                db.execute("DROP TRIGGER fail_uc165_browser")
                            confirmation.get_by_role("button", name="Cancel", exact=True).click()
                            popup.get_by_role("button", name="Hand off", exact=True).click()
                            held_handoff = []
                            def hold_handoff(route):
                                held_handoff.append(route)
                            sender.route("**/tasks/t/handoffs", hold_handoff, times=1)
                            confirmation.get_by_role("button", name="Confirm handoff", exact=True).click()
                            confirmation.get_by_text("Handoff: pending").wait_for()
                            background = sender.locator('[role="dialog"]').filter(
                                has=sender.get_by_text("Owner: assigned", exact=True))
                            expect(background).to_have_count(1)
                            expect(background.get_by_text("No reassignment pending", exact=True)).to_have_count(1)
                            deadline = time.monotonic() + 5
                            while not held_handoff and time.monotonic() < deadline:
                                sender.wait_for_timeout(50)
                            self.assertEqual(len(held_handoff), 1)
                            with sqlite3.connect(database) as db:
                                self.assertEqual(db.execute("SELECT owner_id, reassignment_pending, revision FROM tasks WHERE id='t'").fetchone(), ("assigned", 0, 0))
                            held_handoff[0].continue_()
                            recipient.get_by_text("Reassignment pending", exact=True).wait_for()
                            confirmation.wait_for(state="hidden")
                            popup.get_by_text("Owner: other", exact=True).wait_for()
                            popup.get_by_text("Reassignment pending", exact=True).wait_for()
                            self.assertEqual(commands, ["POST", "POST"])
                            self.assertIn("/api/workspaces/w/projects/pr/sprints/sp/tasks/t/handoffs", command_requests[-1].url)
                            self.assertIn("jext_session=", command_requests[-1].all_headers().get("cookie", ""))
                            self.assertTrue(command_requests[-1].headers.get("x-csrf-token"))
                            self.assertEqual(command_requests[-1].post_data_json,
                                             {"recipientId": "other", "reason": "Please take over", "revision": 0})
                            # The sender's confirmed handoff has been checked; release
                            # its page before exercising the recipient's response.
                            popup.get_by_role("button", name="Close", exact=True).click()
                            sender.close()

                            popup2 = open_action(recipient, "Refuse Task")
                            popup2.get_by_text("Owner: other", exact=True).wait_for()
                            with sqlite3.connect(database) as db:
                                db.execute("CREATE TRIGGER fail_uc165_response BEFORE UPDATE ON tasks BEGIN SELECT RAISE(ABORT, 'test failure'); END")
                            popup2.get_by_role("button", name="Refuse Task", exact=True).click()
                            popup2.get_by_text("Handoff response: pending").wait_for()
                            expect(popup2.get_by_text("Owner: other", exact=True)).to_be_visible()
                            expect(popup2.get_by_text("Reassignment pending", exact=True)).to_be_visible()
                            self.assertTrue(popup2.get_by_role("button", name="Accept Task", exact=True).is_disabled())
                            self.assertTrue(popup2.get_by_role("button", name="Refuse Task", exact=True).is_disabled())
                            popup2.get_by_text("Handoff response: outcome uncertain").wait_for()
                            expect(popup2.get_by_role("button", name="Refuse Task", exact=True)).to_be_enabled()
                            expect(popup2.get_by_text("Owner: other", exact=True)).to_be_visible()
                            with sqlite3.connect(database) as db:
                                self.assertEqual(db.execute("SELECT owner_id, reassignment_pending, revision FROM tasks WHERE id='t'").fetchone(), ("other", 1, 1))
                                db.execute("DROP TRIGGER fail_uc165_response")
                            popup2.get_by_role("button", name="Refuse Task", exact=True).click()
                            popup2.get_by_text("Owner: assigned", exact=True).wait_for()
                            popup2.get_by_text("No reassignment pending", exact=True).wait_for()
                            popup2.get_by_text("Blocked", exact=True).wait_for()
                            popup2.get_by_role("button", name="Close", exact=True).click()
                            recipient.close()

                            # Open the refreshed Task after the refusal and accept the next handoff.
                            sender = board("assigned")
                            popup = open_action(sender, "Hand off Task")
                            choose_recipient(popup, "Other")
                            popup.get_by_label("Handoff reason").fill("Second handoff")
                            popup.get_by_role("button", name="Hand off", exact=True).click()
                            sender.get_by_role("dialog", name="Confirm Task handoff").get_by_role("button", name="Confirm handoff", exact=True).click()
                            popup.get_by_text("Owner: other", exact=True).wait_for()
                            sender.close()
                            recipient = board("other")
                            popup2 = open_action(recipient, "Accept Task")
                            popup2.get_by_role("button", name="Accept Task", exact=True).click()
                            popup2.get_by_text("No reassignment pending", exact=True).wait_for()
                            popup2.get_by_text("Owner: other", exact=True).wait_for()
                            recipient.close()

                            manager = board("manager")
                            popup3 = open_action(manager, "Assign owner")
                            choose_recipient(popup3, "Assigned")
                            popup3.get_by_role("button", name="Assign owner", exact=True).click()
                            popup3.get_by_text("Owner change: pending").wait_for()
                            expect(popup3.get_by_text("Owner: other", exact=True)).to_be_visible()
                            popup3.get_by_text("Owner: assigned", exact=True).wait_for()
                            with sqlite3.connect(database) as db:
                                self.assertEqual(db.execute("SELECT owner_id, reassignment_pending, reassignment_original_owner_id, blocked, revision FROM tasks WHERE id='t'").fetchone(), ("assigned", 0, None, 1, 5))
                                self.assertEqual(db.execute("SELECT body, flag FROM work_messages ORDER BY rowid").fetchall(), [("Please take over", "reassignment"), ("Second handoff", "reassignment")])
                        finally:
                            browser.close()
                except Exception:
                    log.flush()
                    print((temp / "servers.log").read_text()[-6000:], file=sys.stderr)
                    raise
                finally:
                    for process in processes:
                        process.terminate()
                    for process in processes:
                        try:
                            process.wait(timeout=10)
                        except subprocess.TimeoutExpired:
                            process.kill()
                            process.wait(timeout=10)


if __name__ == "__main__":
    unittest.main()
