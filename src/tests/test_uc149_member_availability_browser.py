"""UC-149 browser journey using the real UI, API and SQLite."""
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
from test_uc149_member_availability import ROOT, environment, seed_database
from backend.domain.security import AUTHORIZATION_ACTION_RULES


def free_port() -> int:
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        return sock.getsockname()[1]


def wait_for_server(url: str, processes: list[subprocess.Popen]) -> None:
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


class MemberAvailabilityBrowserTest(unittest.TestCase):
    def test_member_editor_crud_and_capacity_refresh(self):
        with tempfile.TemporaryDirectory(prefix="jext-uc149-browser-") as directory:
            temp = Path(directory)
            database = temp / "workspace.sqlite"
            seed_database(database)
            with sqlite3.connect(database) as db:
                db.execute("UPDATE accounts SET password_hash=? WHERE id='admin'",
                           (PasswordHasher(type=Type.ID).hash("correct horse battery staple"),))
                original_shares = db.execute("SELECT * FROM team_project_allocation_defaults").fetchall()
                original_points = db.execute("SELECT id, story_points, revision FROM tasks").fetchall()
            api_port, ui_port = free_port(), free_port()
            while api_port == ui_port:
                ui_port = free_port()
            base = f"https://127.0.0.1:{ui_port}"
            certificate, key = temp / "certificate.pem", temp / "key.pem"
            subprocess.run(["openssl", "req", "-x509", "-newkey", "rsa:2048", "-nodes", "-keyout", str(key),
                            "-out", str(certificate), "-days", "1", "-subj", "/CN=localhost"], check=True,
                           stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=20)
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
                            page.goto(base, wait_until="domcontentloaded")
                            page.locator("input[type=email]").first.fill("admin@example.test")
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
                            baseline = capacity.value.json()
                            self.assertEqual(next((m["defaultWeeklyHours"], m["availabilityOverrides"]) for m in baseline["members"] if m["accountId"] == "member"), (40, []))
                            self.assertEqual(page.evaluate("""async () => {
                              const { queryClient, planningQueryKeys } = await import('/frontend/queries/QueryClient.ts');
                              const { UseWorkspaceUiStore } = await import('/frontend/state/useWorkspaceUiStore.ts');
                              const { CapacityInterface } = await import('/frontend/api/CapacityInterface.ts');
                              const c = UseWorkspaceUiStore.getState().acceptedContext;
                              const scope = { actorId: c.actorId, sessionId: c.sessionId, workspaceId: c.workspaceId, projectId: 'project', sprintId: 'sprint' };
                              return (await queryClient.fetchQuery({ queryKey: planningQueryKeys.scheduledCapacity(scope),
                                queryFn: () => new CapacityInterface().readSprintCapacity(scope) })).sprintId;
                            }"""), "sprint")
                            page.get_by_role("button", name="Administration", exact=True).click()
                            page.get_by_role("list", name="Account choices").get_by_text("member", exact=True).click()
                            page.get_by_role("button", name="Account actions", exact=True).click()
                            page.get_by_role("menuitem", name="Availability", exact=True).click()
                            page.get_by_text("No overrides. Default availability applies.", exact=True).wait_for()
                            start = page.get_by_label("Start date (inclusive)")
                            end = page.get_by_label("End date (inclusive)")
                            slider = page.get_by_role("slider")
                            self.assertEqual((slider.get_attribute("aria-valuemin"), slider.get_attribute("aria-valuemax"), slider.get_attribute("aria-valuenow")), ("0", "100", "100"))
                            start.fill("2026-11-02")
                            end.fill("2026-11-08")
                            slider.press("ArrowLeft")
                            page.get_by_text("Availability: 95%", exact=True).wait_for()
                            page.get_by_role("button", name="Cancel", exact=True).click()
                            with sqlite3.connect(database) as db:
                                self.assertEqual(db.execute("SELECT COUNT(*) FROM member_availability_periods").fetchone()[0], 0)
                            page.get_by_role("button", name="Account actions", exact=True).click()
                            page.get_by_role("menuitem", name="Availability", exact=True).click()
                            start = page.get_by_label("Start date (inclusive)")
                            end = page.get_by_label("End date (inclusive)")
                            start.fill("2026-11-02")
                            end.fill("2026-11-08")
                            slider = page.get_by_role("slider")
                            for _ in range(10): slider.press("ArrowLeft")
                            page.get_by_text("Availability: 50%", exact=True).wait_for()
                            save = page.get_by_role("button", name="Save", exact=True)
                            with page.expect_response(lambda r: r.request.method == "POST" and r.url.endswith("/accounts/member/availability-periods")) as created:
                                save.click()
                            self.assertEqual(created.value.status, 200, created.value.text())
                            self.assertTrue(created.value.request.headers.get("x-csrf-token"))
                            self.assertIn("jext_session=", created.value.request.all_headers().get("cookie", ""))
                            self.assertEqual(created.value.request.post_data_json,
                                             {"startDate": "2026-11-02", "endDate": "2026-11-08", "availabilityPercentage": 50})
                            period_id = created.value.json()["periodId"]
                            page.get_by_text("Availability change confirmed.", exact=True).wait_for()
                            row = page.get_by_role("list", name="Availability periods").get_by_role("listitem").filter(has_text="2026-11-02")
                            row.get_by_text("2026-11-02 – 2026-11-08: 50%", exact=True).wait_for()
                            invalidated = page.evaluate("""async () => {
                              const { queryClient } = await import('/frontend/queries/QueryClient.ts');
                              const all = queryClient.getQueryCache().getAll();
                              return ['people-capacity', 'plan-sprint-scheduled-capacity'].map(family => all.some(q => q.queryKey[0] === family && q.state.isInvalidated));
                            }""")
                            self.assertEqual(invalidated, [True, True])
                            changed_capacity = context.request.get(base + "/api/workspaces/ws/teams/team/scheduled-capacity?startDate=2026-11-02&endDate=2026-11-15")
                            self.assertEqual(changed_capacity.status, 200, changed_capacity.text())
                            member = next(m for m in changed_capacity.json()["members"] if m["accountId"] == "member")
                            self.assertEqual(member["defaultWeeklyHours"], 40)
                            self.assertEqual(member["availabilityOverrides"][0]["percentage"], 50)
                            # Edit the same authoritative record and delete it.
                            row.get_by_role("button", name="Edit", exact=True).click()
                            page.get_by_text("Edit availability for member", exact=True).wait_for()
                            slider = page.get_by_role("slider")
                            slider.press("ArrowRight")
                            page.get_by_text("Availability: 55%", exact=True).wait_for()
                            with page.expect_response(lambda r: r.request.method == "PATCH" and r.url.endswith(period_id)) as edited:
                                page.get_by_role("button", name="Save", exact=True).click()
                            self.assertEqual(edited.value.status, 200, edited.value.text())
                            row.get_by_text("2026-11-02 – 2026-11-08: 55%", exact=True).wait_for()
                            # A separate authenticated session changes the same period while a draft is open.
                            page.get_by_text("Live updates connected.", exact=True).wait_for()
                            row.get_by_role("button", name="Edit", exact=True).click()
                            page.get_by_role("slider").press("ArrowLeft")
                            page.get_by_text("Availability: 50%", exact=True).wait_for()
                            other = driver.request.new_context(ignore_https_errors=True)
                            try:
                                login = other.post(base + "/api/session/sign-in", headers={"Origin": base},
                                    data={"email": "admin@example.test", "password": "correct horse battery staple", "attemptId": "uc149-other-session"})
                                self.assertEqual(login.status, 200, login.text())
                                session = other.get(base + "/api/session", headers={"Origin": base})
                                self.assertEqual(session.status, 200, session.text())
                                changed = other.patch(base + f"/api/workspaces/ws/accounts/member/availability-periods/{period_id}",
                                    headers={"Origin": base, "X-CSRF-Token": session.headers["x-csrf-token"]},
                                    data={"startDate": "2026-11-02", "endDate": "2026-11-08", "availabilityPercentage": 65, "revision": 1})
                                self.assertEqual(changed.status, 200, changed.text())
                            finally:
                                other.dispose()
                            row.get_by_text("2026-11-02 – 2026-11-08: 65%", exact=True).wait_for()
                            page.get_by_text("Availability: 50%", exact=True).wait_for()
                            self.assertTrue(page.get_by_role("button", name="Save", exact=True).is_disabled())
                            page.get_by_role("button", name="Review current period", exact=True).click()
                            with page.expect_response(lambda r: r.request.method == "PATCH" and r.url.endswith(period_id)) as reviewed:
                                page.get_by_role("button", name="Save", exact=True).click()
                            self.assertEqual(reviewed.value.status, 200, reviewed.value.text())
                            row.get_by_text("2026-11-02 – 2026-11-08: 50%", exact=True).wait_for()
                            # Losing the response after commit must leave the draft unconfirmed until reviewed.
                            row.get_by_role("button", name="Edit", exact=True).click()
                            page.get_by_role("slider").press("ArrowLeft")
                            lost = []
                            def lose_response(route):
                                if route.request.method != "PATCH":
                                    route.continue_()
                                    return
                                response = route.fetch()
                                self.assertEqual(response.status, 200)
                                lost.append(True)
                                route.abort()
                            page.route("**/accounts/member/availability-periods/*", lose_response)
                            page.get_by_role("button", name="Save", exact=True).click()
                            page.get_by_text("The outcome is uncertain. Refresh and review the retained draft.", exact=True).wait_for()
                            self.assertTrue(lost)
                            page.get_by_text("Availability: 45%", exact=True).wait_for()
                            page.unroute("**/accounts/member/availability-periods/*", lose_response)
                            page.get_by_role("button", name="Refresh availability", exact=True).click()
                            page.get_by_text("Availability refreshed. Review the retained draft before retrying.", exact=True).wait_for()
                            row.get_by_text("2026-11-02 – 2026-11-08: 45%", exact=True).wait_for()
                            page.get_by_role("button", name="Cancel", exact=True).click()
                            with page.expect_response(lambda r: r.request.method == "DELETE" and r.url.endswith(period_id)) as deleted:
                                row.get_by_role("button", name="Delete", exact=True).click()
                            self.assertEqual(deleted.value.status, 200, deleted.value.text())
                            page.get_by_text("No overrides. Default availability applies.", exact=True).wait_for()
                            page.get_by_role("button", name="People", exact=True).click()
                            page.get_by_label("Start date").fill("2026-11-02")
                            page.get_by_label("End date").fill("2026-11-15")
                            with page.expect_response(lambda r: "/teams/team/scheduled-capacity?" in r.url) as refreshed:
                                page.get_by_role("button", name="Apply interval", exact=True).click()
                            self.assertEqual(refreshed.value.status, 200, refreshed.value.text())
                            self.assertEqual(next((m["defaultWeeklyHours"], m["availabilityOverrides"]) for m in refreshed.value.json()["members"] if m["accountId"] == "member"), (40, []))
                            # Read access is independent of availability management authority.
                            session = context.request.get(base + "/api/session", headers={"Origin": base})
                            restored = context.request.post(base + "/api/workspaces/ws/accounts/member/availability-periods",
                                headers={"Origin": base, "X-CSRF-Token": session.headers["x-csrf-token"]},
                                data={"startDate": "2026-11-02", "endDate": "2026-11-08", "availabilityPercentage": 35})
                            self.assertEqual(restored.status, 200, restored.text())
                            with sqlite3.connect(database) as db:
                                capabilities = [c for c in AUTHORIZATION_ACTION_RULES if c not in
                                                ("capacity_availability_create", "capacity_availability_update", "capacity_availability_delete")]
                                db.execute("UPDATE roles SET capability_ids=? WHERE id='role-admin'", (json.dumps(capabilities),))
                            page.reload(wait_until="domcontentloaded")
                            self.assertEqual(context.request.get(base + "/api/session", headers={"Origin": base}).status, 200)
                            page.get_by_label("Workspace", exact=True).click()
                            page.get_by_role("option", name="Workspace", exact=True).click()
                            page.get_by_role("button", name="Administration", exact=True).click()
                            page.get_by_role("list", name="Account choices").get_by_text("member", exact=True).click()
                            page.get_by_role("button", name="Account actions", exact=True).click()
                            page.get_by_role("menuitem", name="Availability", exact=True).click()
                            readonly = page.get_by_role("list", name="Availability periods").get_by_role("listitem").filter(has_text="2026-11-02")
                            readonly.get_by_text("2026-11-02 – 2026-11-08: 35%", exact=True).wait_for()
                            self.assertTrue(readonly.get_by_role("button", name="Edit", exact=True).is_disabled())
                            self.assertTrue(readonly.get_by_role("button", name="Delete", exact=True).is_disabled())
                            self.assertTrue(page.get_by_role("button", name="Save", exact=True).is_disabled())
                            with sqlite3.connect(database) as db:
                                self.assertEqual(db.execute("SELECT * FROM team_project_allocation_defaults").fetchall(), original_shares)
                                self.assertEqual(db.execute("SELECT id, story_points, revision FROM tasks").fetchall(), original_points)
                            self.assertEqual(errors, [])
                        finally:
                            browser.close()
                finally:
                    for process in processes:
                        process.terminate()
                    for process in processes:
                        try: process.wait(timeout=10)
                        except subprocess.TimeoutExpired:
                            process.kill()
                            process.wait(timeout=10)


if __name__ == "__main__":
    unittest.main()
