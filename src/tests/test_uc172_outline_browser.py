"""UC-172: browser inspection, bounded loading, and recovery against the real server."""
from __future__ import annotations

import json
import os
from pathlib import Path
import sqlite3
import socket
import subprocess
import sys
import tempfile
import time
import unittest

from playwright.sync_api import expect, sync_playwright
from test_uc172_outline_inspection import PASSWORD, ROOT, environment, seed

expect.set_options(timeout=30000)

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


class OutlineInspectionBrowserTest(unittest.TestCase):
    def test_inspection_pagination_and_recovery(self) -> None:
        with tempfile.TemporaryDirectory(prefix="jext-uc172-browser-") as directory:
            temp = Path(directory)
            database = temp / "db.sqlite"
            seed(database)
            with sqlite3.connect(database) as db:
                db.execute("INSERT INTO projects VALUES ('empty', 'w', 'p', 'EMPTY', 'Empty Project', 0)")
                db.execute("INSERT INTO project_team_associations VALUES ('empty', 'w', 'team')")
                for index in range(50):
                    sid = f"bulk-{index:02d}"
                    db.execute("INSERT INTO stories VALUES (?, 'p', 'e', 'pr', NULL, ?, ?, '', '', '', 'now', NULL, 0, NULL, 0)", (sid, sid, sid))
                    db.execute("INSERT INTO sprint_stories VALUES ('sp', ?, '2020-01-01T00:00:00+00:00', NULL, 0)", (sid,))
                db.execute("INSERT INTO security_policies VALUES ('proposal-deny', 'w', 'project', 'pr', ?, 0)",
                           (json.dumps({"deniedCapabilities": ["proposed_work_read"]}),))
            web_port = port()
            origin = f"https://127.0.0.1:{web_port}"
            # Bundle before launching Chromium so the server does not retain a
            # development transformer alongside the browser on a shared host.
            subprocess.run([str(ROOT / "node_modules/.bin/esbuild"), str(ROOT / "frontend/main.tsx"),
                            "--bundle", "--format=esm", "--platform=browser", "--define:process.env.NODE_ENV=\"production\"",
                            "--outfile=" + str(temp / "app.js")], cwd=ROOT, check=True,
                           stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=60)
            (temp / "index.html").write_text('<!doctype html><html><head><meta charset="UTF-8"></head><body><div id="root"></div><script type="module" src="/app.js"></script></body></html>')
            key, cert = temp / "key.pem", temp / "cert.pem"
            subprocess.run(["openssl", "req", "-x509", "-newkey", "rsa:2048", "-nodes", "-days", "1",
                            "-subj", "/CN=localhost", "-keyout", str(key), "-out", str(cert)],
                           check=True, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=20)
            (temp / "uc172_app.py").write_text(
                "from backend.app import create_app\nfrom fastapi.staticfiles import StaticFiles\n"
                + "app = create_app()\napp.mount('/', StaticFiles(directory=" + repr(str(temp)) + ", html=True))\n")
            env = dict(os.environ, **environment(database, origin), PYTHONDONTWRITEBYTECODE="1", PYTHONWARNINGS="ignore",
                       PYTHONPATH=os.pathsep.join((str(temp), str(ROOT))))
            processes: list[subprocess.Popen] = []
            with (temp / "servers.log").open("w+") as log:
                try:
                    processes.append(subprocess.Popen([sys.executable, "-m", "uvicorn", "uc172_app:app",
                        "--host", "127.0.0.1", "--port", str(web_port), "--ssl-keyfile", str(key), "--ssl-certfile", str(cert)],
                        cwd=ROOT, env=env, stdout=log, stderr=subprocess.STDOUT))
                    ready(web_port, processes)
                    with sync_playwright() as playwright:
                        browser = playwright.chromium.launch(headless=True, args=["--no-sandbox"])
                        try:
                            page = browser.new_page(ignore_https_errors=True, viewport={"width": 1400, "height": 900}, reduced_motion="reduce")
                            page.set_default_timeout(30000)
                            errors: list[str] = []
                            failures: list[str] = []
                            reads: list[str] = []
                            work_requests = []
                            writes: list[str] = []
                            page.on("pageerror", lambda error: errors.append(str(error)))
                            page.on("requestfailed", lambda request: failures.append(f"{request.url}: {request.failure}"))
                            page.on("request", lambda request: (reads.append(request.url), work_requests.append(request))
                                    if request.method == "GET" and "/sprints/sp/work" in request.url else None)
                            page.on("request", lambda request: writes.append(request.url) if request.method in ("POST", "PUT", "PATCH", "DELETE") and "/sprints/" in request.url else None)
                            try:
                                page.goto(origin, wait_until="domcontentloaded")
                                page.get_by_label("Email").first.fill("contributor@example.test")
                                page.get_by_label("Password").first.fill(PASSWORD)
                                page.get_by_role("button", name="Sign in", exact=True).click()
                                page.get_by_label("Workspace", exact=True).click()
                                page.get_by_role("option", name="Workspace", exact=True).click()
                                page.get_by_label("Project", exact=True).click()
                                page.get_by_role("option", name="Empty Project", exact=True).click()
                                page.get_by_role("button", name="Outline", exact=True).click()
                                expect(page.get_by_text("Select a Sprint to inspect its delivery work.")).to_be_visible()
                                self.assertEqual(reads, [])
                                page.get_by_label("Project", exact=True).click()
                                page.get_by_role("option", name="Project", exact=True).click()
                                page.get_by_label("Sprint", exact=True).click()
                                page.get_by_role("option", name="Search sprints…", exact=True).click()
                                search_dialog = page.get_by_role("dialog", name="Sprints")
                                search_dialog.get_by_label("Search Sprints").fill("Current")
                                option = search_dialog.get_by_role("button", name="Current Sprint", exact=False)
                                expect(option).to_be_visible()
                                option.click()
                                expect(page.get_by_text("Sprint goal: Deliver the goal")).to_be_visible()
                                area = page.get_by_role("region", name="User Stories")
                                rail = page.locator("aside")
                                expect(rail.get_by_text("Access to proposed work was denied.")).to_be_visible()
                                expect(area.get_by_text("Page 1 reported Task-derived points: 3; 1 unestimated; incomplete.")).to_be_visible()
                                self.assertTrue(work_requests)
                                self.assertIn("/api/workspaces/w/projects/pr/sprints/sp/work", work_requests[0].url)
                                self.assertIn("jext_session=", work_requests[0].all_headers().get("cookie", ""))
                                expect(area.get_by_text("More admitted work is available", exact=False)).to_be_visible()
                                with sqlite3.connect(database) as db:
                                    db.execute("DELETE FROM security_policies WHERE id='proposal-deny'")
                                rail.get_by_role("button", name="Retry").click()
                                expect(rail.get_by_role("button", name="Proposed Story", exact=True)).to_be_visible()
                                # Force one continuation transport failure; the retry uses the real endpoint.
                                def fail_once(route):
                                    route.fulfill(status=503, content_type="application/json", body='{"detail":"unavailable"}')
                                page.route("**/sprints/sp/work?*continuation=*", fail_once)
                                area.get_by_role("button", name="Load more work").click()
                                expect(area.get_by_text("Previously loaded work and totals may be stale.", exact=False)).to_be_visible()
                                expect(area.get_by_role("button", name="bulk-00", exact=True)).to_be_visible()
                                page.unroute("**/sprints/sp/work?*continuation=*", fail_once)
                                area.get_by_role("button", name="Retry").click()
                                expect(area.get_by_role("button", name="Admitted Story", exact=True)).to_be_visible()
                                expect(area.get_by_role("button", name="My Task", exact=True)).to_be_visible()
                                expect(area.get_by_role("button", name="Other Task", exact=True)).to_be_visible()
                                own_card = area.get_by_role("button", name="My Task", exact=True).locator("../..")
                                expect(own_card.get_by_text("Your task")).to_be_visible()
                                other_card = area.get_by_role("button", name="Other Task", exact=True).locator("../..")
                                expect(other_card.get_by_text("Your task")).to_have_count(0)
                                for name in ("Admitted Story", "Other Task"):
                                    area.get_by_role("button", name=name, exact=True).click()
                                    popup = page.get_by_role("dialog", name=name)
                                    expect(popup).to_be_visible()
                                    expect(popup.get_by_text("Key:", exact=False)).to_be_visible()
                                    popup.get_by_role("button", name="Close", exact=True).click()
                                self.assertEqual(writes, [])
                                self.assertEqual(errors, [])
                                with sqlite3.connect(database) as db:
                                    self.assertEqual(db.execute("SELECT COUNT(*) FROM sprint_stories WHERE sprint_id='sp' AND removed_at_utc IS NULL").fetchone(), (51,))
                                    self.assertEqual(db.execute("SELECT id, owner_id FROM tasks ORDER BY id").fetchall(), [("other-task", "manager"), ("own", "contributor"), ("removed-task", "manager")])
                                    self.assertEqual(db.execute("SELECT state FROM sprints WHERE id='sp'").fetchone(), ("active",))
                            except Exception:
                                if not page.is_closed():
                                    try:
                                        print("Browser body:", page.locator("body").inner_text(timeout=1000)[:5000])
                                    except Exception:
                                        pass
                                print("Browser errors:", errors)
                                print("Failed requests:", failures)
                                log.flush()
                                print("Server log:", (temp / "servers.log").read_text()[-4000:])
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
