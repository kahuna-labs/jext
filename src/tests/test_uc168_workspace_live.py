"""UC-168: real SSE, authorized disclosure, protected rereads and recovery."""
from __future__ import annotations

import base64
from datetime import datetime, timezone
import json
import os
from pathlib import Path
import queue
import re
import shutil
import socket
import sqlite3
import subprocess
import sys
import tempfile
import threading
import time
import unittest

from argon2 import PasswordHasher
import httpx
from playwright.sync_api import expect, sync_playwright

from backend.config.runtime_contracts import SQLITE_MIGRATION_CHECKSUMS

ROOT = Path(__file__).resolve().parents[1]
PASSWORD = "correct horse battery staple"
CAPABILITIES = ["workspace_discover", "live_subscribe", "personal_arrangement_read", "timeline_calendar_read", "project_read", "team_read", "sprint_read", "delivery_work_read", "discussion_read", "activity_delivery_read", "workspace_account_read", "set_blocker", "resolve_blocker"]


def seed(path: Path) -> None:
    with sqlite3.connect(path) as db:
        for name in ("sqlite_schema.sql", "sqlite_project_workflow_rules_schema.sql"):
            db.executescript((ROOT / "backend/persistence" / name).read_text())
        db.executemany("INSERT INTO schema_migrations VALUES (?, ?)", SQLITE_MIGRATION_CHECKSUMS.items())
        db.execute("INSERT INTO workspaces VALUES ('w', 'Workspace', 40, 0)")
        hashed = PasswordHasher().hash(PASSWORD)
        for actor, role, capabilities in (("manager", "delivery_manager", CAPABILITIES),
                                           ("assigned", "contributor", CAPABILITIES),
                                           ("restricted", "contributor", ["workspace_discover", "live_subscribe"])):
            db.execute("INSERT INTO accounts VALUES (?, ?, ?, ?, 1, 0)", (actor, actor.title(), actor + "@example.test", hashed))
            db.execute("INSERT INTO workspace_memberships VALUES ('w', ?, 1, 40)", (actor,))
            db.execute("INSERT INTO roles VALUES (?, 'w', ?, ?, 'workspace', 'w', ?, 0)", (actor + "-role", actor, role, json.dumps(capabilities)))
            db.execute("INSERT INTO role_bindings VALUES ('w', ?, 'account', ?, 'workspace', 'w')", (actor + "-role", actor))
        db.execute("INSERT INTO products VALUES ('p', 'w', 'Product', '', '', 0, 0)")
        db.execute("INSERT INTO teams VALUES ('team', 'w', 'Team', 0)")
        db.executemany("INSERT INTO team_memberships VALUES ('w', 'team', ?)", [(a,) for a in ("manager", "assigned", "restricted")])
        db.execute("INSERT INTO projects VALUES ('pr', 'w', 'p', 'PR', 'Project', 0)")
        db.execute("INSERT INTO project_team_associations VALUES ('pr', 'w', 'team')")
        db.execute("INSERT INTO initiatives VALUES ('i', 'p', 'Initiative', '', '', NULL, 0)")
        db.execute("INSERT INTO epics VALUES ('e', 'p', 'i', 'pr', 'E-1', 'Epic', '', '', 'now', NULL, 0)")
        db.execute("INSERT INTO stories VALUES ('s', 'p', 'e', 'pr', NULL, 'S-1', 'Story', '', '', '', 'now', NULL, 0, NULL, 0)")
        db.execute("INSERT INTO tasks VALUES ('t', 's', 'T-1', 'Delivery Task', '', '', 3, 'in_progress', 20, 0, 'assigned', 0, 0, NULL, 0)")
        db.execute("INSERT INTO sprints VALUES ('sp', 'w', 'pr', 'Sprint', '', '2020-01-01', '2020-01-14', 20, 'active', 0)")
        db.execute("INSERT INTO sprint_teams VALUES ('sp', 'team')")
        db.execute("INSERT INTO sprint_stories VALUES ('sp', 's', '2020-01-01T00:00:00+00:00', NULL, 0)")
        db.execute("INSERT INTO sprint_tasks VALUES ('sp', 't', 's', '2020-01-01T00:00:00+00:00', NULL, 0)")


def port() -> int:
    with socket.socket() as listener:
        listener.bind(("127.0.0.1", 0))
        return listener.getsockname()[1]


def ready(number: int, processes: list[subprocess.Popen]) -> None:
    deadline = time.monotonic() + 30
    while time.monotonic() < deadline:
        if any(process.poll() is not None for process in processes):
            raise RuntimeError("Server exited before becoming ready")
        try:
            with socket.create_connection(("127.0.0.1", number), timeout=0.2):
                return
        except OSError:
            time.sleep(0.1)
    raise RuntimeError("Server did not become ready")


def login(client: httpx.Client, origin: str, actor: str) -> str:
    response = client.post("/api/session/sign-in", headers={"Origin": origin}, json={
        "email": actor + "@example.test", "password": PASSWORD, "attemptId": actor,
    })
    if response.status_code != 200:
        raise AssertionError(response.text)
    return response.headers["X-CSRF-Token"]


def read_stream(client: httpx.Client, result: queue.Queue) -> None:
    try:
        with client.stream("GET", "/api/workspaces/w/live/invalidations") as response:
            result.put(("status", response.status_code, response.headers.get("content-type")))
            for line in response.iter_lines():
                if line.startswith("data: "):
                    result.put(("cue", json.loads(line[6:])))
        result.put(("closed",))
    except Exception as error:
        result.put(("error", str(error)))


class WorkspaceLiveIntegrationTest(unittest.TestCase):
    def test_disclosure_refresh_reconnect_and_session_loss(self) -> None:
        with tempfile.TemporaryDirectory(prefix="jext-uc168-") as directory:
            temp = Path(directory)
            database = temp / "db.sqlite"
            seed(database)
            api_port, web_port = port(), port()
            while api_port == web_port:
                web_port = port()
            origin = f"https://127.0.0.1:{web_port}"
            key, cert = temp / "key.pem", temp / "cert.pem"
            subprocess.run(["openssl", "req", "-x509", "-newkey", "rsa:2048", "-nodes", "-days", "1", "-subj", "/CN=localhost", "-keyout", str(key), "-out", str(cert)], check=True, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=20)
            config = temp / "vite.config.mjs"
            config.write_text(f'''import fs from 'node:fs';
export default {{ root: {json.dumps(str(ROOT))}, server: {{ host: '127.0.0.1', port: {web_port}, strictPort: true,
  https: {{ key: fs.readFileSync({json.dumps(str(key))}), cert: fs.readFileSync({json.dumps(str(cert))}) }},
  proxy: {{ '/api': {{ target: 'http://127.0.0.1:{api_port}', xfwd: true,
    configure: proxy => proxy.on('proxyReq', req => req.setHeader('x-forwarded-proto', 'https')) }} }} }} }};''')
            dist = os.environ.get("JEXT_UC168_DIST")
            if dist:
                isolated_dist = temp / "dist"
                shutil.copytree(dist, isolated_dist)
                subprocess.run([str(ROOT / "node_modules/.bin/esbuild"), "tests/session_context_probe.mjs", "--bundle", "--minify",
                                "--format=esm", "--target=es2020", '--define:process.env.NODE_ENV="production"',
                                f"--outfile={isolated_dist / 'assets/probe.js'}"], cwd=ROOT, check=True, timeout=60,
                               stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
                index = isolated_dist / "index.html"
                content, count = re.subn(r'src="/assets/main-[a-f0-9]+\.js"', 'src="/assets/probe.js"', index.read_text())
                self.assertEqual(count, 1)
                index.write_text(content)
                config.write_text(config.read_text().replace("server: { host:", "preview: { host:", 1))
            env = dict(os.environ, JEXT_DATABASE_PATH=str(database), JEXT_TRUSTED_ORIGINS=origin,
                       JEXT_SESSION_COOKIE_NAME="jext_session", JEXT_SESSION_LIFETIME_SECONDS="3600",
                       JEXT_RECOVERY_LIFETIME_SECONDS="3600", JEXT_SESSION_CSRF_SECRET=base64.urlsafe_b64encode(b"s" * 32).decode().rstrip("="),
                       JEXT_ALLOCATION_CHOICES_PATH="/api/workspaces/{workspace_id}/allocation-choices", PYTHONDONTWRITEBYTECODE="1")
            processes: list[subprocess.Popen] = []
            threads: list[threading.Thread] = []
            with (temp / "servers.log").open("w+") as log:
                try:
                    processes.append(subprocess.Popen([sys.executable, "-m", "uvicorn", "backend.app:create_app", "--factory", "--host", "127.0.0.1", "--port", str(api_port), "--proxy-headers", "--forwarded-allow-ips", "127.0.0.1", "--timeout-graceful-shutdown", "5"], cwd=ROOT, env=env, stdout=log, stderr=subprocess.STDOUT))
                    vite = [str(ROOT / "node_modules/.bin/vite")]
                    if dist:
                        vite += ["preview", "--outDir", str(isolated_dist)]
                    processes.append(subprocess.Popen([*vite, "--config", str(config)], cwd=ROOT, env=env, stdout=log, stderr=subprocess.STDOUT))
                    ready(api_port, processes)
                    ready(web_port, processes)
                    with httpx.Client(base_url=origin, verify=False, headers={"Origin": origin}, timeout=20) as manager, \
                         httpx.Client(base_url=origin, verify=False, headers={"Origin": origin}, timeout=20) as restricted, \
                         sync_playwright() as playwright:
                        csrf = login(manager, origin, "manager")
                        login(restricted, origin, "restricted")
                        allowed_events: queue.Queue[tuple] = queue.Queue()
                        restricted_events: queue.Queue[tuple] = queue.Queue()
                        for client, events in ((manager, allowed_events), (restricted, restricted_events)):
                            thread = threading.Thread(target=read_stream, args=(client, events))
                            thread.start()
                            threads.append(thread)
                            status = events.get(timeout=10)
                            self.assertEqual(status[:2], ("status", 200))
                            self.assertTrue(status[2].startswith("text/event-stream"))
                        browser = playwright.chromium.launch(headless=True, args=["--no-sandbox", "--disable-dev-shm-usage", "--disable-gpu", "--single-process", "--no-zygote"])
                        try:
                            page = browser.new_page(ignore_https_errors=True, viewport={"width": 1400, "height": 900})
                            page.add_init_script("""(() => {
                              const NativeSource = window.EventSource;
                              window.testSources = [];
                              window.EventSource = class extends NativeSource {
                                constructor(...args) { super(...args); window.testSources.push(this); }
                              };
                            })()""")
                            page.set_default_timeout(15000)
                            page.clock.set_fixed_time(datetime(2020, 1, 5, tzinfo=timezone.utc))
                            errors: list[str] = []
                            subscriptions: list[str] = []
                            page.on("pageerror", lambda error: errors.append(str(error)))
                            page.on("request", lambda request: subscriptions.append(request.url) if request.url.endswith("/live/invalidations") else None)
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
                            page.get_by_role("option", name=re.compile(r"^Sprint(?: · Current)?(?:\s|$)")).click()
                            page.get_by_role("button", name="Actions for Delivery Task").wait_for()
                            page.get_by_text("Live updates connected.").wait_for()
                            self.assertTrue(page.evaluate("""() => {
                              const source = window.testSources.at(-1);
                              const snapshot = () => JSON.stringify(window.liveProbe.queryClient.getQueryCache().getAll().map(q => [q.queryHash, q.state.isInvalidated, q.state.dataUpdatedAt]));
                              const before = snapshot();
                              source.onmessage(new MessageEvent('message', {data: '{bad'}));
                              source.onmessage(new MessageEvent('message', {data: JSON.stringify({workspaceId: 'other', scope: {}, kind: 'administration.workspace.changed'})}));
                              return before === snapshot();
                            }""") if dist else True)
                            path = "/api/workspaces/w/projects/pr/sprints/sp/tasks/t/blocker"
                            # A failed outbox insert rolls back the mutation and must not
                            # produce a live event for either authorized subscriber.
                            with sqlite3.connect(database) as db:
                                before_outbox = db.execute("SELECT COUNT(*) FROM workspace_invalidation_outbox").fetchone()[0]
                                db.execute("CREATE TRIGGER fail_live_cue BEFORE INSERT ON workspace_invalidation_outbox BEGIN SELECT RAISE(ABORT, 'test rollback'); END")
                            failed = manager.post(path, headers={"X-CSRF-Token": csrf}, json={"revision": 0, "reason": "rolled back"})
                            self.assertGreaterEqual(failed.status_code, 500)
                            for events in (allowed_events, restricted_events):
                                with self.assertRaises(queue.Empty):
                                    events.get(timeout=1.5)
                            with sqlite3.connect(database) as db:
                                self.assertEqual(db.execute("SELECT COUNT(*) FROM workspace_invalidation_outbox").fetchone()[0], before_outbox)
                                db.execute("DROP TRIGGER fail_live_cue")
                            change = manager.post(path, headers={"X-CSRF-Token": csrf}, json={"revision": 0, "reason": "private reason"})
                            self.assertEqual(change.status_code, 200, change.text)
                            with sqlite3.connect(database) as db:
                                self.assertEqual(db.execute("SELECT COUNT(*) FROM workspace_invalidation_outbox WHERE kind='task.collaboration.changed'").fetchone()[0], 1)
                            kind, cue = allowed_events.get(timeout=12)
                            self.assertEqual((kind, cue), ("cue", {"workspaceId": "w", "scope": {"projectId": "pr", "sprintId": "sp", "taskId": "t"}, "kind": "task.collaboration.changed"}))
                            page.get_by_text("Blocked", exact=True).wait_for()
                            # An independently authorized generic cue follows the hidden Task cue;
                            # the restricted stream must receive only the generic cue.
                            with page.expect_response(lambda response: "/api/workspaces/w/discovery" in response.url, timeout=8000):
                                with sqlite3.connect(database) as db:
                                    db.execute("INSERT INTO workspace_invalidation_outbox (workspace_id, scope, kind) VALUES ('w', '{}', 'administration.workspace.changed')")
                            self.assertEqual(restricted_events.get(timeout=12), ("cue", {"workspaceId": "w", "scope": {}, "kind": "administration.workspace.changed"}))
                            # Losing discovery alone is not proof that the
                            # independently readable Board has been revoked.
                            with sqlite3.connect(database) as db:
                                db.execute("UPDATE roles SET capability_ids=? WHERE id='assigned-role'", (json.dumps([c for c in CAPABILITIES if c != "workspace_discover"]),))
                                db.execute("INSERT INTO workspace_invalidation_outbox (workspace_id, scope, kind) VALUES ('w', '{}', 'administration.workspace.changed')")
                            page.get_by_text("Perspective decisions are unavailable.").wait_for()
                            page.get_by_role("button", name="Actions for Delivery Task").wait_for()
                            with sqlite3.connect(database) as db:
                                db.execute("UPDATE roles SET capability_ids=? WHERE id='assigned-role'", (json.dumps(CAPABILITIES),))
                                db.execute("INSERT INTO workspace_invalidation_outbox (workspace_id, scope, kind) VALUES ('w', '{}', 'administration.workspace.changed')")
                            page.get_by_role("button", name="Timeline", exact=True).wait_for()
                            with sqlite3.connect(database) as db:
                                db.execute("UPDATE roles SET capability_ids='[]' WHERE id='restricted-role'")
                            self.assertEqual(restricted.get("/api/workspaces/w/live/invalidations").status_code, 403)
                            with sqlite3.connect(database) as db:
                                db.execute("UPDATE roles SET capability_ids='[null]' WHERE id='restricted-role'")
                            self.assertEqual(restricted.get("/api/workspaces/w/live/invalidations").status_code, 503)
                            with sqlite3.connect(database) as db:
                                db.execute("UPDATE roles SET capability_ids=? WHERE id='restricted-role'", (json.dumps(["workspace_discover", "live_subscribe"]),))

                            # Close the current stream through its real subscription decision,
                            # then change the Task before the browser's next connection.
                            with sqlite3.connect(database) as db:
                                db.execute("UPDATE roles SET capability_ids=? WHERE id='assigned-role'", (json.dumps([c for c in CAPABILITIES if c != "live_subscribe"]),))
                            page.get_by_text("Live updates reconnecting.").wait_for()
                            self.assertEqual(page.get_by_text("Blocked", exact=True).count(), 1)
                            previous_subscriptions = len(subscriptions)
                            with sqlite3.connect(database) as db:
                                db.execute("UPDATE roles SET capability_ids=? WHERE id='assigned-role'", (json.dumps(CAPABILITIES),))
                            change = manager.request("DELETE", path, headers={"X-CSRF-Token": csrf}, json={"revision": 1})
                            self.assertEqual(change.status_code, 200, change.text)
                            page.evaluate("() => null")
                            self.assertEqual(len(subscriptions), previous_subscriptions, "The change must precede reconnection")
                            page.get_by_text("Live updates connected.").wait_for()
                            page.get_by_text("Blocked", exact=True).wait_for(state="hidden")
                            page.get_by_role("button", name="Actions for Delivery Task").wait_for()

                            # A selected Timeline detail is a separate protected query
                            # from the calendar and must refresh with its Sprint.
                            page.get_by_role("button", name="Timeline", exact=True).click()
                            page.locator("button[data-timeline-bar]").click()
                            details = page.get_by_role("region", name="Sprint details")
                            details.get_by_role("heading", name="Sprint", exact=True).wait_for()
                            with sqlite3.connect(database) as db:
                                db.execute("UPDATE sprints SET name='Revised Sprint', revision=revision+1 WHERE id='sp'")
                                db.execute("INSERT INTO workspace_invalidation_outbox (workspace_id, scope, kind) VALUES ('w', ?, 'sprint.changed')", (json.dumps({"projectId": "pr", "sprintId": "sp"}),))
                            details.get_by_role("heading", name="Revised Sprint", exact=True).wait_for()
                            with page.expect_response(lambda response: "/timeline/projects/pr/sprints/sp" in response.url and response.status == 403):
                                with sqlite3.connect(database) as db:
                                    db.execute("INSERT INTO security_policies VALUES ('deny-sprint', 'w', 'project', 'pr', ?, 0)", (json.dumps({"deniedCapabilities": ["sprint_read"]}),))
                                    db.execute("INSERT INTO workspace_invalidation_outbox (workspace_id, scope, kind) VALUES ('w', '{}', 'administration.workspace.changed')")
                            details.get_by_role("heading", name="Revised Sprint", exact=True).wait_for(state="hidden")
                            with sqlite3.connect(database) as db:
                                db.execute("DELETE FROM security_policies WHERE id='deny-sprint'")
                            page.get_by_role("button", name="Board", exact=True).click()
                            page.get_by_role("button", name="Actions for Delivery Task").wait_for()

                            # An unavailable protected reread retains the prior projection;
                            # a later confirmed denial removes it.
                            with sqlite3.connect(database) as db:
                                db.execute("INSERT INTO security_policies VALUES ('unavailable', 'w', 'project', 'pr', '{\"unknown\":true}', 0)")
                                db.execute("INSERT INTO workspace_invalidation_outbox (workspace_id, scope, kind) VALUES ('w', '{}', 'administration.workspace.changed')")
                            page.get_by_text("Board work is unavailable.", exact=False).wait_for()
                            self.assertEqual(page.get_by_role("button", name="Actions for Delivery Task").count(), 1)
                            with sqlite3.connect(database) as db:
                                db.execute("DELETE FROM security_policies WHERE id='unavailable'")
                                db.execute("UPDATE roles SET capability_ids=? WHERE id='assigned-role'", (json.dumps([c for c in CAPABILITIES if c != "project_read"]),))
                                db.execute("INSERT INTO workspace_invalidation_outbox (workspace_id, scope, kind) VALUES ('w', '{}', 'administration.workspace.changed')")
                            page.get_by_text("Access to Board work was denied.", exact=False).wait_for()
                            self.assertEqual(page.get_by_role("button", name="Actions for Delivery Task").count(), 0)

                            # A confirmed revocation is distinct from an unavailable stream.
                            with sqlite3.connect(database) as db:
                                db.execute("UPDATE account_sessions SET revoked=1 WHERE account_id='assigned'")
                            page.get_by_role("button", name="Sign in", exact=True).wait_for()
                            self.assertEqual(page.get_by_text("Delivery Task", exact=True).count(), 0)
                            # A lost workspace membership must clear that workspace
                            # without signing out a still-valid session.
                            with sqlite3.connect(database) as db:
                                db.execute("UPDATE roles SET capability_ids=? WHERE id='assigned-role'", (json.dumps(CAPABILITIES),))
                            member = page
                            member.set_default_timeout(15000)
                            member.goto(origin, wait_until="domcontentloaded")
                            member.get_by_label("Email").first.fill("assigned@example.test")
                            member.get_by_label("Password").first.fill(PASSWORD)
                            member.get_by_role("button", name="Sign in", exact=True).click()
                            member.get_by_label("Workspace", exact=True).click()
                            member.get_by_role("option", name="Workspace", exact=True).click()
                            member.get_by_label("Project", exact=True).click()
                            member.get_by_role("option", name="Project", exact=True).click()
                            member.get_by_role("button", name="Board", exact=True).click()
                            member.get_by_label("Sprint", exact=True).click()
                            member.get_by_role("option", name=re.compile(r"^Revised Sprint(?: · Current)?(?:\s|$)")).click()
                            member.get_by_role("button", name="Actions for Delivery Task").wait_for()
                            member.get_by_text("Live updates connected.").wait_for()
                            self.assertTrue(member.evaluate("""async () => {
                              const { queryClient, UseWorkspaceUiStore } = window.liveProbe ?? {
                                ...(await import('/frontend/queries/QueryClient.ts')),
                                ...(await import('/frontend/state/useWorkspaceUiStore.ts')),
                              };
                              UseWorkspaceUiStore.getState().toggleColumn({ workspaceId: 'other', accountId: 'assigned', personalContext: 'Board' }, 'done');
                              return queryClient.getQueryCache().getAll().some(q => q.queryKey[0] === 'board' && q.queryKey[1] === 'work' && q.queryKey[4] === 'w');
                            }"""))
                            with sqlite3.connect(database) as db:
                                db.execute("UPDATE workspace_memberships SET active=0 WHERE account_id='assigned' AND workspace_id='w'")
                            member.get_by_role("button", name="Actions for Delivery Task").wait_for(state="hidden")
                            expect(member.get_by_role("combobox", name="Workspace", exact=True)).not_to_have_text("Workspace")
                            remaining = member.evaluate("""async () => {
                              const { queryClient, UseWorkspaceUiStore } = window.liveProbe ?? {
                                ...(await import('/frontend/queries/QueryClient.ts')),
                                ...(await import('/frontend/state/useWorkspaceUiStore.ts')),
                              };
                              return [queryClient.getQueryCache().getAll().filter(q => q.queryKey[0] === 'board' && q.queryKey[1] === 'work' && q.queryKey[4] === 'w')
                                .map(q => ({key: q.queryKey, hasData: q.state.data !== undefined, status: q.state.status})),
                                UseWorkspaceUiStore.getState().personalArrangements.some(a => a.workspaceId === 'other' && a.collapsedColumns.includes('done'))];
                            }""")
                            self.assertTrue(all(not entry["hasData"] for entry in remaining[0]), remaining)
                            self.assertTrue(remaining[1])
                            self.assertEqual(member.evaluate("async () => (await fetch('/api/session')).status"), 200)
                            self.assertEqual(member.get_by_role("button", name="Sign in", exact=True).count(), 0)
                            self.assertEqual(errors, [])
                        finally:
                            browser.close()
                        with sqlite3.connect(database) as db:
                            db.execute("UPDATE account_sessions SET revoked=1 WHERE account_id IN ('manager', 'restricted')")
                        for thread in threads:
                            thread.join(timeout=8)
                            self.assertFalse(thread.is_alive(), "SSE stream did not close after revocation")
                        # Persist a representative authorized change through a
                        # real process restart and read it with a fresh session.
                        with httpx.Client(base_url=origin, verify=False, headers={"Origin": origin}, timeout=20) as writer:
                            writer_csrf = login(writer, origin, "manager")
                            with sqlite3.connect(database) as db:
                                revision = db.execute("SELECT revision FROM tasks WHERE id='t'").fetchone()[0]
                            committed = writer.post(path, headers={"X-CSRF-Token": writer_csrf},
                                                    json={"revision": revision, "reason": "restart verification"})
                            self.assertEqual(committed.status_code, 200, committed.text)
                            self.assertEqual((committed.json()["taskId"], committed.json()["blocked"]), ("t", True))
                        api = processes[0]
                        api.terminate()
                        self.assertIn(api.wait(timeout=10), (0, -15))
                        self.assertIn("Application shutdown complete", (temp / "servers.log").read_text())
                        processes[0] = subprocess.Popen(api.args, cwd=ROOT, env=env, stdout=log, stderr=subprocess.STDOUT)
                        ready(api_port, processes)
                        with httpx.Client(base_url=origin, verify=False, headers={"Origin": origin}, timeout=20) as reader:
                            login(reader, origin, "manager")
                            persisted = reader.get("/api/workspaces/w/projects/pr/sprints/sp/objects/task/t")
                            self.assertEqual(persisted.status_code, 200, persisted.text)
                            self.assertEqual((persisted.json()["id"], persisted.json()["blocked"]), ("t", True))
                        with httpx.Client(base_url=origin, verify=False, headers={"Origin": origin}, timeout=20) as reader:
                            login(reader, origin, "restricted")
                            denied = reader.get("/api/workspaces/w/projects/pr/sprints/sp/objects/task/t")
                            self.assertIn(denied.status_code, (403, 404))
                            self.assertNotIn("restart verification", denied.text)
                finally:
                    for process in reversed(processes):
                        process.terminate()
                    for process in reversed(processes):
                        try:
                            process.wait(timeout=5)
                        except subprocess.TimeoutExpired:
                            process.kill()
                            process.wait(timeout=5)
                    for thread in threads:
                        thread.join(timeout=3)


if __name__ == "__main__":
    unittest.main()
