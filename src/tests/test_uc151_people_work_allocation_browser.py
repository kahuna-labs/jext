"""UC-151 browser journey through the real People UI, API and SQLite."""
from __future__ import annotations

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
from pathlib import Path
from urllib.request import urlopen

from argon2 import PasswordHasher, Type
from playwright.sync_api import sync_playwright
from test_uc151_people_work_allocation import ROOT, environment, seed_database


def free_port():
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        return sock.getsockname()[1]


def wait_for_server(url, processes):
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


class AllocationBrowserTest(unittest.TestCase):
    def test_admin_manages_overrides(self):
        with tempfile.TemporaryDirectory(prefix="jext-uc151-browser-") as directory:
            temp = Path(directory)
            database = temp / "workspace.sqlite"
            seed_database(database)
            with sqlite3.connect(database) as db:
                db.execute("UPDATE accounts SET password_hash=? WHERE id IN ('admin', 'member')",
                           (PasswordHasher(type=Type.ID).hash("correct horse battery staple"),))
            api_port, ui_port = free_port(), free_port()
            while api_port == ui_port:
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
            env = os.environ.copy()
            env.update(environment(database, base))
            env.update({"PYTHONDONTWRITEBYTECODE": "1", "PYTHONWARNINGS": "ignore"})
            processes = []
            with open(temp / "api.log", "w+") as api_log, open(temp / "vite.log", "w+") as vite_log:
                try:
                    processes.append(subprocess.Popen([sys.executable, "-m", "uvicorn", "backend.app:create_app", "--factory",
                        "--host", "127.0.0.1", "--port", str(api_port), "--proxy-headers", "--forwarded-allow-ips", "127.0.0.1"],
                        cwd=ROOT, env=env, stdout=api_log, stderr=subprocess.STDOUT))
                    processes.append(subprocess.Popen([str(ROOT / "node_modules/.bin/vite"), "--config", str(config)],
                        cwd=ROOT, env=env, stdout=vite_log, stderr=subprocess.STDOUT))
                    wait_for_server(f"http://127.0.0.1:{api_port}/docs", processes)
                    wait_for_server(base, processes)
                    with sync_playwright() as driver:
                        browser = driver.chromium.launch(headless=True, args=["--no-sandbox"])
                        try:
                            context = browser.new_context(ignore_https_errors=True)
                            page = context.new_page()
                            page.set_default_timeout(15000)
                            errors = []
                            page.on("pageerror", lambda error: errors.append(str(error)))
                            def open_people(actor):
                                page.goto(base, wait_until="domcontentloaded")
                                page.locator("input[type=email]").first.fill(f"{actor}@example.test")
                                page.locator("input[type=password]").first.fill("correct horse battery staple")
                                page.get_by_role("button", name="Sign in", exact=True).click()
                                page.get_by_label("Workspace", exact=True).click()
                                page.get_by_role("option", name="Workspace", exact=True).click()
                                page.get_by_role("button", name="People", exact=True).click()
                                page.get_by_label("Team", exact=True).click()
                                page.get_by_role("option", name="Team", exact=True).click()
                                page.get_by_label("Start date").fill("2026-11-02")
                                page.get_by_label("End date").fill("2026-11-15")
                                with page.expect_response(lambda r: "/teams/team/scheduled-capacity?" in r.url) as capacity:
                                    page.get_by_role("button", name="Apply interval", exact=True).click()
                                self.assertEqual(capacity.value.status, 200, capacity.value.text())
                            open_people("admin")
                            page.get_by_role("button", name="New allocation", exact=True).click()
                            editor = page.get_by_role("region", name="Allocation editor")
                            editor.get_by_label("Member", exact=True).click()
                            page.get_by_role("option", name="member", exact=True).click()
                            editor.get_by_label("Project", exact=True).click()
                            page.get_by_role("option", name="Project", exact=True).click()
                            editor.get_by_label("Weekly rate", exact=True).fill("12")
                            editor.get_by_label("Work (optional)", exact=True).click()
                            page.get_by_role("option", name="Story", exact=True).click()
                            with page.expect_response(lambda response: response.request.method == "POST" and
                                                      response.url.endswith("/api/workspaces/ws/teams/team/allocations")) as created:
                                page.get_by_role("button", name="Save allocation", exact=True).click()
                            self.assertEqual(created.value.status, 200, created.value.text())
                            self.assertIn("jext_session=", created.value.request.all_headers().get("cookie", ""))
                            self.assertTrue(created.value.request.headers.get("x-csrf-token"))
                            submitted = created.value.request.post_data_json
                            self.assertEqual((submitted["accountId"], submitted["projectId"], submitted["weeklyRateValue"]),
                                             ("member", "project", 12))
                            page.get_by_text("Allocation confirmed.", exact=True).wait_for()
                            page.get_by_text("Override — project: 12 hours_per_week (2026-11-02–2026-11-15)", exact=True).wait_for()
                            page.get_by_role("button", name="Inspect allocation", exact=True).click()
                            editor.wait_for(timeout=8000)
                            editor.get_by_label("Weekly unit", exact=True).click()
                            page.get_by_role("option", name="Percentage", exact=True).click()
                            editor.get_by_label("Weekly rate", exact=True).fill("25")
                            page.get_by_role("button", name="Save allocation", exact=True).click()
                            page.get_by_text("Override — project: 25 percentage (2026-11-02–2026-11-15)", exact=True).wait_for()
                            # A capacity refresh while an authorized detail read is in
                            # flight must not discard the independently scoped detail.
                            page.evaluate("""() => {
                              const original = window.fetch;
                              window.fetch = async (...args) => {
                                const response = await original(...args);
                                const request = args[0];
                                if (request instanceof Request && request.method === 'GET' &&
                                    new URL(request.url).pathname.includes('/allocations/')) {
                                  window.uc151DetailHeld = true;
                                  await new Promise(resolve => { window.uc151DetailRelease = resolve; });
                                }
                                if (request instanceof Request && request.method === 'GET' &&
                                    new URL(request.url).pathname.endsWith('/scheduled-capacity') && window.uc151HoldCapacity) {
                                  window.uc151HoldCapacity = false;
                                  window.uc151CapacityHeld = true;
                                  await new Promise(resolve => { window.uc151CapacityRelease = resolve; });
                                }
                                return response;
                              };
                              window.uc151DetailRestore = () => { window.fetch = original; };
                            }""")
                            page.get_by_role("button", name="Inspect allocation", exact=True).click()
                            page.wait_for_function("window.uc151DetailHeld === true")
                            page.evaluate("""async () => {
                              const { queryClient } = await import('/frontend/queries/QueryClient.ts');
                              window.uc151HoldCapacity = true;
                              void queryClient.invalidateQueries({ queryKey: ['people-capacity'] });
                            }""")
                            page.wait_for_function("window.uc151CapacityHeld === true")
                            page.evaluate("""async () => {
                              const { queryClient } = await import('/frontend/queries/QueryClient.ts');
                              await queryClient.invalidateQueries({ queryKey: ['people-capacity'] });
                              const query = queryClient.getQueryCache().getAll().find(q => q.queryKey[0] === 'people-capacity' && q.queryKey[4] === 'team');
                              if (!query || query.state.status !== 'success' || query.state.isInvalidated) throw Error('Capacity refresh did not settle: ' + JSON.stringify({status: query?.state.status, invalid: query?.state.isInvalidated, error: query?.state.error?.message, fetching: query?.state.fetchStatus}));
                            }""")
                            page.evaluate("window.uc151CapacityRelease(); window.uc151DetailRelease(); window.uc151DetailRestore()")
                            editor.wait_for(timeout=8000)
                            # Hold the real DELETE response after the server commits: the
                            # editor must remain pending until the receipt is delivered.
                            page.evaluate("""() => {
                              const original = window.fetch;
                              window.fetch = async (...args) => {
                                const response = await original(...args);
                                const request = args[0];
                                if (request instanceof Request && request.method === 'DELETE' &&
                                    new URL(request.url).pathname.includes('/allocations/')) {
                                  window.uc151Held = true;
                                  await new Promise(resolve => { window.uc151Release = resolve; });
                                }
                                return response;
                              };
                              window.uc151Restore = () => { window.fetch = original; };
                            }""")
                            page.get_by_role("button", name="Delete allocation", exact=True).click()
                            page.wait_for_function("window.uc151Held === true")
                            page.get_by_text("Allocation change is pending confirmation.", exact=True).wait_for()
                            self.assertTrue(page.get_by_role("button", name="Delete allocation", exact=True).is_disabled())
                            self.assertEqual(page.get_by_text("Allocation override removed. Any applicable Team–Project default remains.", exact=True).count(), 0)
                            page.evaluate("window.uc151Release(); window.uc151Restore()")
                            page.get_by_text("Allocation override removed. Any applicable Team–Project default remains.", exact=True).wait_for()
                            page.get_by_role("button", name="Inspect allocation", exact=True).wait_for(state="detached")
                            with sqlite3.connect(database) as db:
                                self.assertEqual(db.execute("SELECT count(*) FROM work_allocations").fetchone()[0], 0)
                                self.assertEqual(db.execute("SELECT percentage FROM team_project_allocation_defaults WHERE team_id='team' AND project_id='project'").fetchone(), (100,))
                                capabilities = json.loads(db.execute("SELECT capability_ids FROM roles WHERE id='role-admin'").fetchone()[0])
                                db.execute("UPDATE roles SET capability_ids=? WHERE id='role-admin'",
                                           (json.dumps([value for value in capabilities if value != 'project_read']),))
                            with page.expect_response(lambda r: "/teams/team/scheduled-capacity?" in r.url) as restricted:
                                page.get_by_role("button", name="Retry capacity", exact=True).click()
                            self.assertEqual(restricted.value.status, 200)
                            member = next(item for item in restricted.value.json()["members"] if item["accountId"] == "member")
                            self.assertIsNone(member["projectHours"])
                            page.get_by_role("button", name="New allocation", exact=True).click()
                            editor = page.get_by_role("region", name="Allocation editor")
                            editor.get_by_label("Member", exact=True).click()
                            page.get_by_role("option", name="member", exact=True).click()
                            editor.get_by_label("Project", exact=True).click()
                            page.get_by_role("option", name="Project", exact=True).click()
                            editor.get_by_label("Weekly rate", exact=True).fill("10")
                            page.get_by_role("button", name="Save allocation", exact=True).click()
                            page.get_by_text("Override — project: 10 hours_per_week (2026-11-02–2026-11-15)", exact=True).wait_for()
                            page.get_by_role("button", name="Inspect allocation", exact=True).click()
                            editor.get_by_label("Weekly rate", exact=True).fill("15")
                            page.get_by_role("button", name="Save allocation", exact=True).click()
                            page.get_by_text("Override — project: 15 hours_per_week (2026-11-02–2026-11-15)", exact=True).wait_for()
                            page.get_by_role("button", name="Inspect allocation", exact=True).click()
                            page.get_by_role("button", name="Delete allocation", exact=True).click()
                            page.get_by_text("Allocation override removed. Any applicable Team–Project default remains.", exact=True).wait_for()
                            with sqlite3.connect(database) as db:
                                self.assertEqual(db.execute("SELECT count(*) FROM work_allocations").fetchone()[0], 0)
                            self.assertEqual(errors, [])
                            context.close()
                        finally:
                            browser.close()
                finally:
                    for process in processes:
                        process.terminate()
                    for process in processes:
                        try:
                            process.wait(timeout=10)
                        except subprocess.TimeoutExpired:
                            process.kill()
                            process.wait(timeout=5)


if __name__ == "__main__":
    unittest.main()
