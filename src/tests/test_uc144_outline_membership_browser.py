"""UC-144: actual Outline button, drag, cancellation and removal journeys."""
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
from test_uc144_outline_membership import ROOT, PASSWORD, environment, seed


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


class OutlineMembershipBrowserTest(unittest.TestCase):
    def test_button_drag_cancel_removal_and_totals(self) -> None:
        with tempfile.TemporaryDirectory(prefix="jext-uc144-browser-") as directory:
            temp = Path(directory)
            database = temp / "db.sqlite"
            seed(database)
            with sqlite3.connect(database) as db:
                db.execute("INSERT INTO sprints VALUES ('other', 'w', 'pr', 'Other Sprint', '', '2020-01-01', '2020-01-14', 20, 'active', 0)")
                db.execute("INSERT INTO sprint_teams VALUES ('other', 'team')")
                db.execute("INSERT INTO story_proposals VALUES ('unrelated', 'conflict-proposal', 'sp', 'manager', '2020-01-01T00:00:00+00:00', 0)")
                db.execute("INSERT INTO sprint_stories VALUES ('other', 'unrelated', '2020-01-01T00:00:00+00:00', NULL, 0)")
                db.execute("INSERT INTO stories VALUES ('denied', 'p', 'e', 'pr', NULL, 'DENIED', 'Denied Story', '', '', '', 'now', NULL, 0, NULL, 0)")
                db.execute("INSERT INTO story_proposals VALUES ('denied', 'denied-proposal', 'sp', 'manager', '2020-01-01T00:00:00+00:00', 0)")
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
                            page = browser.new_page(ignore_https_errors=True, viewport={"width": 1400, "height": 900}, reduced_motion="reduce")
                            page.set_default_timeout(12000)
                            page.add_init_script("""window.outlineAnimations = [];
                              const originalAnimate = Element.prototype.animate;
                              Element.prototype.animate = function(keyframes, options) {
                                if (this instanceof HTMLElement && this.style.position === 'fixed' && this.textContent.trim() === 'Second Story')
                                  window.outlineAnimations.push(options.duration);
                                return originalAnimate.call(this, keyframes, options);
                              };""")
                            errors: list[str] = []
                            commands: list[dict] = []
                            page.on("pageerror", lambda error: errors.append(str(error)))
                            page.on("request", lambda request: commands.append({"url": request.url, "body": request.post_data_json, "headers": request.headers})
                                    if request.method == "POST" and (request.url.endswith("/story-admissions") or request.url.endswith("/story-removals")) else None)
                            try:
                                page.goto(origin, wait_until="domcontentloaded")
                                page.get_by_label("Email").first.fill("manager@example.test")
                                page.get_by_label("Password").first.fill(PASSWORD)
                                page.get_by_role("button", name="Sign in", exact=True).click()
                                page.get_by_label("Workspace", exact=True).click()
                                page.get_by_role("option", name="Workspace", exact=True).click()
                                self.assertTrue(any(cookie["name"] == "jext_session" for cookie in page.context.cookies()))
                                page.get_by_label("Project", exact=True).click()
                                page.get_by_role("option", name="Project", exact=True).click()
                                page.get_by_role("button", name="Outline", exact=True).click()
                                page.get_by_label("Sprint", exact=True).click()
                                page.get_by_role("option").filter(has=page.get_by_text("Sprint", exact=True)).click()
                                rail = page.locator("aside")
                                area = page.get_by_role("region", name="User Stories")
                                conflict = rail.get_by_role("button", name="Unrelated Story", exact=True).locator("..")
                                expect(conflict.get_by_text("Ineligible", exact=False)).to_be_visible()
                                expect(conflict.get_by_role("button", name="+ Sprint")).to_be_disabled()
                                expect(conflict.get_by_role("button", name="Drag Unrelated Story to admitted Stories")).to_be_disabled()
                                row = rail.get_by_role("button", name="Proposed Story", exact=True).locator("..")
                                expect(row.get_by_role("button", name="+ Sprint")).to_be_enabled()
                                expect(area.get_by_text("Page 1 reported Task-derived points: 0; 0 unestimated; complete.")).to_be_visible()
                                row.get_by_role("button", name="+ Sprint").click()
                                expect(area.get_by_role("button", name="Proposed Story", exact=True)).to_be_visible()
                                expect(area.get_by_text("Task One", exact=True)).to_be_visible()
                                expect(area.get_by_text("Task Two", exact=True)).to_be_visible()
                                expect(area.get_by_text("Page 1 reported Task-derived points: 8; 0 unestimated; complete.")).to_be_visible()
                                expect(rail.get_by_role("button", name="Proposed Story", exact=True)).to_have_count(0)
                                area.get_by_role("button", name="Proposed Story", exact=True).click()
                                popup = page.get_by_role("dialog", name="Proposed Story")
                                expect(popup.get_by_text("Key: PROPOSED", exact=True)).to_be_visible()
                                expect(popup.get_by_text("Default Project: pr", exact=True)).to_be_visible()
                                popup.get_by_role("button", name="Close", exact=True).click()
                                area.get_by_role("button", name="Actions for Proposed Story").click()
                                page.get_by_role("menuitem", name="Remove from Sprint").click()
                                expect(area.get_by_role("button", name="Proposed Story", exact=True)).to_have_count(0)
                                expect(area.get_by_text("Page 1 reported Task-derived points: 0; 0 unestimated; complete.")).to_be_visible()
                                expect(rail.get_by_role("button", name="Proposed Story", exact=True)).to_be_visible()
                                drag = rail.get_by_role("button", name="Drag Second Story to admitted Stories")
                                expect(drag).to_be_enabled()
                                # Cancelling an activated drag does not submit a command.
                                drag.focus()
                                page.keyboard.press("Space")
                                expect(drag).to_have_attribute("aria-pressed", "true")
                                page.keyboard.press("Escape")
                                expect(drag).not_to_have_attribute("aria-pressed", "true")
                                expect(drag).to_be_enabled()
                                self.assertEqual(len(commands), 2)
                                # An invalid pointer drop outside User Stories also writes nothing.
                                handle = drag.bounding_box()
                                assert handle is not None
                                page.mouse.move(handle["x"] + handle["width"] / 2, handle["y"] + handle["height"] / 2)
                                page.mouse.down()
                                page.mouse.move(handle["x"] + 20, handle["y"] + 20, steps=4)
                                page.mouse.move(10, 10, steps=5)
                                page.mouse.up()
                                expect(drag).not_to_have_attribute("aria-pressed", "true")
                                page.wait_for_timeout(300)
                                self.assertEqual(page.evaluate("window.outlineAnimations"), [])
                                self.assertEqual(len(commands), 2)
                                # A valid drag uses the same admission operation as the button.
                                handle = drag.bounding_box()
                                target = area.bounding_box()
                                assert handle is not None and target is not None
                                page.mouse.move(handle["x"] + handle["width"] / 2, handle["y"] + handle["height"] / 2)
                                page.mouse.down()
                                page.mouse.move(handle["x"] + handle["width"] / 2 + 12, handle["y"] + handle["height"] / 2, steps=4)
                                page.mouse.move(target["x"] + target["width"] / 2, target["y"] + 100, steps=12)
                                expect(area.locator("..")).to_have_css("outline-style", "solid")
                                self.assertEqual(len(commands), 2)
                                page.mouse.up()
                                expect(area.get_by_role("button", name="Second Story", exact=True)).to_be_visible()
                                expect(area.get_by_text("Task Three", exact=True)).to_be_visible()
                                expect(area.get_by_text("Page 1 reported Task-derived points: 2; 0 unestimated; complete.")).to_be_visible()
                                self.assertEqual([c["body"]["operationKind"] for c in commands],
                                                 ["story.membership.admit", "story.membership.remove", "story.membership.admit"])
                                self.assertEqual([c["body"]["intent"]["storyId"] for c in commands], ["proposed", "proposed", "second"])
                                for command in commands:
                                    self.assertIn("/api/workspaces/w/projects/pr/sprints/sp/", command["url"])
                                    self.assertTrue(command["headers"].get("x-csrf-token"))
                                with sqlite3.connect(database) as db:
                                    self.assertEqual(db.execute("SELECT story_id FROM sprint_stories WHERE sprint_id='sp' AND removed_at_utc IS NULL").fetchall(), [("second",)])
                                    self.assertEqual(db.execute("SELECT task_id FROM sprint_tasks WHERE sprint_id='sp' AND removed_at_utc IS NULL").fetchall(), [("task3",)])
                                # The server commits, but the browser loses the response. Recovery must
                                # use the original operation instead of sending a second admission.
                                def lose_admission_response(route):
                                    response = route.fetch(timeout=12000)
                                    self.assertEqual(response.status, 200)
                                    route.abort("failed")

                                page.route("**/story-admissions", lose_admission_response)
                                row = rail.get_by_role("button", name="Proposed Story", exact=True).locator("..")
                                expect(row.get_by_role("button", name="+ Sprint")).to_be_enabled()
                                row.get_by_role("button", name="+ Sprint").click()
                                uncertain = page.get_by_role("alert").filter(has_text="Story proposed: membership outcome uncertain")
                                expect(uncertain).to_be_visible()
                                expect(row.get_by_role("button", name="+ Sprint")).to_be_disabled()
                                self.assertEqual(len(commands), 4)
                                with sqlite3.connect(database) as db:
                                    self.assertEqual(db.execute("SELECT removed_at_utc FROM sprint_stories WHERE story_id='proposed'").fetchone(), (None,))
                                page.unroute("**/story-admissions", lose_admission_response)
                                uncertain.get_by_role("button", name="Recover").click()
                                expect(uncertain).to_have_count(0)
                                expect(area.get_by_role("button", name="Proposed Story", exact=True)).to_be_visible()
                                expect(area.get_by_text("Page 1 reported Task-derived points: 10; 0 unestimated; complete.")).to_be_visible()
                                self.assertEqual(len(commands), 4)
                                self.assertEqual(errors, [])
                                stale = rail.get_by_role("button", name="Denied Story", exact=True).locator("..")
                                expect(stale.get_by_role("button", name="+ Sprint")).to_be_enabled()
                                with sqlite3.connect(database) as db:
                                    db.execute("UPDATE stories SET revision=revision+1 WHERE id='denied'")
                                stale.get_by_role("button", name="+ Sprint").click()
                                conflict_alert = page.get_by_role("alert").filter(has_text="Reload Story denied before retrying")
                                expect(conflict_alert).to_be_visible()
                                expect(stale.get_by_role("button", name="+ Sprint")).to_be_disabled()
                                conflict_alert.get_by_role("button", name="Reload work").click()
                                expect(conflict_alert).to_have_count(0)
                                expect(stale.get_by_role("button", name="+ Sprint")).to_be_enabled()
                                self.assertEqual(len(commands), 5)
                                contributor = browser.new_page(ignore_https_errors=True, viewport={"width": 1400, "height": 900})
                                try:
                                    contributor.set_default_timeout(12000)
                                    contributor.goto(origin, wait_until="domcontentloaded")
                                    contributor.get_by_label("Email").first.fill("contributor@example.test")
                                    contributor.get_by_label("Password").first.fill(PASSWORD)
                                    contributor.get_by_role("button", name="Sign in", exact=True).click()
                                    contributor.get_by_label("Workspace", exact=True).click()
                                    contributor.get_by_role("option", name="Workspace", exact=True).click()
                                    contributor.get_by_label("Project", exact=True).click()
                                    contributor.get_by_role("option", name="Project", exact=True).click()
                                    contributor.get_by_role("button", name="Outline", exact=True).click()
                                    contributor.get_by_label("Sprint", exact=True).click()
                                    contributor.get_by_role("option").filter(has=contributor.get_by_text("Sprint", exact=True)).click()
                                    denied = contributor.locator("aside").get_by_role("button", name="Denied Story", exact=True).locator("..")
                                    expect(denied.get_by_text("Eligible", exact=False)).to_be_visible()
                                    expect(denied.get_by_role("button", name="+ Sprint")).to_be_disabled()
                                    expect(denied.get_by_role("button", name="Drag Denied Story to admitted Stories")).to_be_disabled()
                                finally:
                                    contributor.close()
                            except Exception:
                                print("Browser body:", page.locator("body").inner_text()[:5000])
                                print("Browser errors:", errors)
                                print("Commands:", commands)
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
