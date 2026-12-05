"""Recoverable Task commands through a real browser, fault-injecting proxy and API."""

import base64
from hashlib import sha256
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

from argon2 import PasswordHasher
from playwright.sync_api import expect, sync_playwright
import rfc8785

from backend.persistence.initialize_storage import initialize_storage

ROOT = Path(__file__).resolve().parents[1]
PASSWORD = "recoverable execution password"
CAPS = ["workspace_discover", "live_subscribe", "personal_arrangement_read", "project_read", "team_read",
        "sprint_read", "delivery_work_read", "task_execution", "task_execution_recovery"]


def free_port():
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        return sock.getsockname()[1]


def ready(port, processes):
    deadline = time.monotonic() + 25
    while time.monotonic() < deadline:
        if any(process.poll() is not None for process in processes):
            raise RuntimeError("Test server exited before readiness")
        try:
            with socket.create_connection(("127.0.0.1", port), timeout=.2):
                return
        except OSError:
            time.sleep(.1)
    raise RuntimeError("Test server did not become ready")


def seed(database):
    initialize_storage(database)
    with sqlite3.connect(database) as db:
        db.execute("INSERT INTO workspaces VALUES ('w', 'Workspace', 40, 0)")
        db.execute("INSERT INTO accounts VALUES ('assigned', 'Assigned', 'assigned@example.test', ?, 1, 0)",
                   (PasswordHasher().hash(PASSWORD),))
        db.execute("INSERT INTO workspace_memberships VALUES ('w', 'assigned', 1, 40)")
        db.execute("INSERT INTO roles VALUES ('role', 'w', 'Contributor', 'contributor', 'workspace', 'w', ?, 0)",
                   (json.dumps(CAPS),))
        db.execute("INSERT INTO role_bindings VALUES ('w', 'role', 'account', 'assigned', 'workspace', 'w')")
        db.execute("INSERT INTO products VALUES ('p', 'w', 'Product', '', '', 0, 0)")
        db.execute("INSERT INTO teams VALUES ('team', 'w', 'Team', 0)")
        db.execute("INSERT INTO team_memberships VALUES ('w', 'team', 'assigned')")
        db.execute("INSERT INTO projects VALUES ('pr', 'w', 'p', 'PR', 'Project', 0)")
        db.execute("INSERT INTO project_team_associations VALUES ('pr', 'w', 'team')")
        statuses = ["backlog", "in_progress", "review", "done"]
        transitions = [{"from": a, "to": b} for a in statuses for b in statuses if a != b]
        db.execute("INSERT INTO project_workflow_rules VALUES ('pr', ?, ?, 0)", (json.dumps(statuses), json.dumps(transitions)))
        db.execute("INSERT INTO initiatives VALUES ('i', 'p', 'Initiative', '', '', NULL, 0)")
        db.execute("INSERT INTO epics VALUES ('e', 'p', 'i', 'pr', 'E-1', 'Epic', '', '', 'now', NULL, 0)")
        db.execute("INSERT INTO stories VALUES ('s', 'p', 'e', 'pr', NULL, 'S-1', 'Story', '', '', '', 'now', NULL, 0, NULL, 0)")
        db.execute("INSERT INTO tasks VALUES ('t', 's', 'T-1', 'Delivery Task', '', '', 3, 'in_progress', 20, 0, 'assigned', 0, 0, NULL, 0)")
        db.execute("INSERT INTO sprints VALUES ('sp', 'w', 'pr', 'Sprint', '', '2020-01-01', '2020-01-14', 20, 'active', 0)")
        db.execute("INSERT INTO sprint_teams VALUES ('sp', 'team')")
        db.execute("INSERT INTO sprint_stories VALUES ('sp', 's', '2020-01-01T00:00:00+00:00', NULL, 0)")
        db.execute("INSERT INTO sprint_tasks VALUES ('sp', 't', 's', '2020-01-01T00:00:00+00:00', NULL, 0)")


class RecoverableBrowserTest(unittest.TestCase):
    def test_lost_absent_and_unavailable_outcomes_remain_uncertain(self):
        with tempfile.TemporaryDirectory(prefix="jext-recoverable-") as directory:
            temp = Path(directory)
            database = temp / "db.sqlite3"
            dist = temp / "dist"
            seed(database)
            subprocess.run(["npm", "run", "build", "--", "--outDir", str(dist)], cwd=ROOT,
                           check=True, timeout=60, stdout=subprocess.DEVNULL)
            key, cert = temp / "key.pem", temp / "cert.pem"
            subprocess.run(["openssl", "req", "-x509", "-newkey", "rsa:2048", "-nodes", "-days", "1",
                            "-subj", "/CN=localhost", "-keyout", str(key), "-out", str(cert)], check=True,
                           stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=15)
            api_port, web_port = free_port(), free_port()
            while web_port == api_port:
                web_port = free_port()
            origin = f"https://127.0.0.1:{web_port}"
            drop_before, drop_after, drop_read = (temp / name for name in ("drop-before", "drop-after", "drop-read"))
            config = temp / "vite.config.mjs"
            config.write_text(f'''import fs from 'node:fs';
const before={json.dumps(str(drop_before))}, after={json.dumps(str(drop_after))}, read={json.dumps(str(drop_read))};
export default {{ root: {json.dumps(str(ROOT))}, plugins: [{{ name:'faults', configurePreviewServer(server) {{
  server.middlewares.use((req,res,next) => {{
    if ((req.method==='POST' && req.url.endsWith('/tasks/t/execution') && fs.existsSync(before)) ||
        (req.method==='GET' && req.url.includes('/execution-outcomes/') && fs.existsSync(read))) {{ req.socket.destroy(); return; }}
    next();
  }});
}} }}], preview: {{host:'127.0.0.1', port:{web_port}, strictPort:true,
  https:{{key:fs.readFileSync({json.dumps(str(key))}),cert:fs.readFileSync({json.dumps(str(cert))})}},
  proxy:{{'/api/workspaces/w/projects/pr/sprints/sp/tasks/t/execution':{{target:'http://127.0.0.1:{api_port}',selfHandleResponse:true,
    configure: proxy => {{
      proxy.on('proxyReq', req => req.setHeader('x-forwarded-proto','https'));
      proxy.on('proxyRes', (upstream,req,res) => {{
        if (req.method==='POST' && fs.existsSync(after)) {{upstream.resume();res.destroy();}}
        else {{res.writeHead(upstream.statusCode,upstream.headers);upstream.pipe(res);}}
      }});
    }}
  }}, '/api':{{target:'http://127.0.0.1:{api_port}',configure:proxy => proxy.on('proxyReq',req => req.setHeader('x-forwarded-proto','https'))}} }} }} }};''')
            env = dict(os.environ, JEXT_DATABASE_PATH=str(database), JEXT_TRUSTED_ORIGINS=origin,
                       JEXT_SESSION_COOKIE_NAME="jext_session", JEXT_SESSION_CSRF_SECRET=base64.urlsafe_b64encode(b"s" * 32).decode().rstrip("="),
                       JEXT_SESSION_LIFETIME_SECONDS="3600", JEXT_RECOVERY_LIFETIME_SECONDS="3600",
                       JEXT_ALLOCATION_CHOICES_PATH="/api/workspaces/{workspace_id}/allocation-choices")
            processes = []
            with (temp / "servers.log").open("w+") as log:
                try:
                    processes.append(subprocess.Popen([sys.executable, "-m", "uvicorn", "backend.app:create_app", "--factory",
                        "--host", "127.0.0.1", "--port", str(api_port), "--workers", "1", "--proxy-headers",
                        "--forwarded-allow-ips", "127.0.0.1", "--timeout-graceful-shutdown", "5"],
                        cwd=ROOT, env=env, stdout=log, stderr=subprocess.STDOUT))
                    processes.append(subprocess.Popen([str(ROOT / "node_modules/.bin/vite"), "preview", "--outDir", str(dist),
                        "--config", str(config)], cwd=ROOT, env=env, stdout=log, stderr=subprocess.STDOUT))
                    ready(api_port, processes)
                    ready(web_port, processes)
                    with sync_playwright() as playwright:
                        browser = playwright.chromium.launch(headless=True, args=["--no-sandbox", "--disable-dev-shm-usage",
                                                                                   "--disable-gpu", "--single-process", "--no-zygote"])
                        try:
                            page = browser.new_page(ignore_https_errors=True, viewport={"width": 1600, "height": 900}, reduced_motion="reduce")
                            page.set_default_timeout(12000)
                            page.add_init_script('''(() => {
                              window.testCues = [];
                              const Native = window.EventSource;
                              window.EventSource = class extends Native {
                                constructor(...args) { super(...args); this.addEventListener('message', e => {
                                  try { window.testCues.push(JSON.parse(e.data)); } catch {} }); }
                              };
                            })();''')
                            errors, posts, recoveries = [], [], []
                            page.on("pageerror", lambda error: errors.append(str(error)))
                            def record(request):
                                if request.method == "POST" and request.url.endswith("/tasks/t/execution"):
                                    posts.append((request.post_data_json, request.headers["idempotency-key"], request.headers["x-csrf-token"]))
                                elif request.method == "GET" and "/execution-outcomes/" in request.url:
                                    recoveries.append((request.url.rsplit("/", 1)[-1], request.headers.get("x-operation-intent-digest")))
                            page.on("request", record)
                            page.goto(origin, wait_until="domcontentloaded")
                            page.get_by_label("Email").first.fill("assigned@example.test")
                            page.get_by_label("Password").first.fill(PASSWORD)
                            page.get_by_role("button", name="Sign in", exact=True).click()
                            page.get_by_label("Workspace", exact=True).click()
                            page.get_by_role("option", name="Workspace", exact=True).click()
                            page.get_by_label("Project", exact=True).click()
                            page.get_by_role("option", name="Project", exact=True).click()
                            page.get_by_role("button", name="Board", exact=True).click()
                            page.get_by_label("Sprint", exact=True).click()
                            page.get_by_role("option", name="Sprint · sp", exact=False).click()
                            page.get_by_role("button", name="Actions for Delivery Task").wait_for()
                            page.get_by_text("Live updates connected.").wait_for()

                            drop_after.touch()
                            page.get_by_role("button", name="Actions for Delivery Task").click()
                            page.get_by_role("menuitem", name="Move to Review").click()
                            page.get_by_text("Execution outcome uncertain", exact=True).wait_for()
                            expect(page.get_by_role("button", name="Drag Delivery Task to a workflow column")).to_be_disabled()
                            command, operation_id, _ = posts[-1]
                            digest = "sha256=" + sha256(rfc8785.dumps(command)).hexdigest()
                            with sqlite3.connect(database) as db:
                                self.assertEqual(db.execute("SELECT operation_id, intent_digest FROM operation_outcomes WHERE operation_id=?",
                                                            (operation_id,)).fetchone(), (operation_id, digest))
                                self.assertEqual(db.execute("SELECT workflow_status, revision FROM tasks WHERE id='t'").fetchone(), ("review", 1))
                                db.execute("UPDATE roles SET capability_ids=? WHERE id='role'", (json.dumps([x for x in CAPS if x != "task_execution_recovery"]),))
                            with page.expect_response(lambda response: "/execution-outcomes/" in response.url) as denied:
                                page.get_by_role("button", name="Refresh status").click()
                            self.assertEqual(denied.value.status, 403)
                            page.get_by_text("Unable to load Task execution outcome.").wait_for()
                            expect(page.get_by_text("Execution outcome uncertain", exact=True)).to_have_count(1)
                            self.assertEqual(recoveries[-1], (operation_id, digest))
                            with sqlite3.connect(database) as db:
                                db.execute("UPDATE roles SET capability_ids=? WHERE id='role'", (json.dumps(CAPS),))
                            drop_read.touch()
                            with page.expect_event("requestfailed", predicate=lambda request: "/execution-outcomes/" in request.url):
                                page.get_by_role("button", name="Refresh status").click()
                            expect(page.get_by_role("button", name="Refresh status")).to_be_enabled()
                            page.get_by_text("Unable to load Task execution outcome.").wait_for()
                            expect(page.get_by_text("Execution outcome uncertain", exact=True)).to_have_count(1)
                            drop_read.unlink()
                            page.evaluate("window.testCues = []")
                            with sqlite3.connect(database) as db:
                                db.execute("INSERT INTO workspace_invalidation_outbox (workspace_id, scope, kind) VALUES ('w', ?, 'task.execution.changed')",
                                           (json.dumps({"projectId": "pr", "sprintId": "sp", "taskId": "t"}),))
                            page.wait_for_function("window.testCues.some(cue => cue.kind === 'task.execution.changed')", timeout=8000)
                            expect(page.get_by_text("Execution outcome uncertain", exact=True)).to_have_count(1)
                            expect(page.get_by_role("button", name="Drag Delivery Task to a workflow column")).to_be_disabled()
                            page.get_by_role("button", name="Refresh status").click()
                            page.get_by_role("button", name="Review · 1 displayed · Collapse").wait_for()
                            expect(page.get_by_text("Execution outcome uncertain", exact=True)).to_have_count(0)
                            self.assertEqual(recoveries[-1], (operation_id, digest))
                            self.assertEqual(len(posts), 1)

                            drop_after.unlink()
                            drop_before.touch()
                            page.get_by_role("button", name="Actions for Delivery Task").click()
                            page.get_by_role("menuitem", name="Move to Backlog").click()
                            page.get_by_text("Execution outcome uncertain", exact=True).wait_for()
                            missing_command, missing_id, csrf = posts[-1]
                            missing_digest = "sha256=" + sha256(rfc8785.dumps(missing_command)).hexdigest()
                            drop_before.unlink()
                            with sqlite3.connect(database) as db:
                                self.assertIsNone(db.execute("SELECT operation_id FROM operation_outcomes WHERE operation_id=?", (missing_id,)).fetchone())
                                self.assertEqual(db.execute("SELECT workflow_status, revision FROM tasks WHERE id='t'").fetchone(), ("review", 1))
                            with page.expect_response(lambda response: "/execution-outcomes/" in response.url) as absent:
                                page.get_by_role("button", name="Refresh status").click()
                            self.assertEqual(absent.value.status, 503)
                            page.get_by_text("Unable to load Task execution outcome.").wait_for()
                            expect(page.get_by_text("Execution outcome uncertain", exact=True)).to_have_count(1)
                            expect(page.get_by_role("button", name="Drag Delivery Task to a workflow column")).to_be_disabled()
                            self.assertEqual(recoveries[-1], (missing_id, missing_digest))
                            # Deliver the same retained intent, then recover its committed result.
                            response = page.request.post(origin + "/api/workspaces/w/projects/pr/sprints/sp/tasks/t/execution",
                                                         data=missing_command, headers={"Idempotency-Key": missing_id, "X-CSRF-Token": csrf})
                            self.assertEqual(response.status, 200, response.text())
                            page.get_by_role("button", name="Refresh status").click()
                            page.get_by_role("button", name="Backlog · 1 displayed · Collapse").wait_for()
                            expect(page.get_by_text("Execution outcome uncertain", exact=True)).to_have_count(0)
                            with sqlite3.connect(database) as db:
                                self.assertEqual(db.execute("SELECT workflow_status, revision FROM tasks WHERE id='t'").fetchone(), ("backlog", 2))
                                self.assertEqual(db.execute("SELECT count(*) FROM task_execution_events").fetchone()[0], 2)
                                self.assertEqual(db.execute("SELECT count(*) FROM operation_outcomes").fetchone()[0], 2)
                            self.assertEqual(errors, [])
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
