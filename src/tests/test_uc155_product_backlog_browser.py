"""UC-155: Product inspection in Chromium against the real API and SQLite."""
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
from test_uc155_product_backlog import PASSWORD, ROOT, environment, seed


def port() -> int:
    with socket.socket() as listener:
        listener.bind(("127.0.0.1", 0))
        return listener.getsockname()[1]


def ready(number: int, processes: list[subprocess.Popen]) -> None:
    until = time.monotonic() + 30
    while time.monotonic() < until:
        if any(process.poll() is not None for process in processes):
            raise RuntimeError("A server exited before becoming ready")
        try:
            with socket.create_connection(("127.0.0.1", number), timeout=0.2):
                return
        except OSError:
            time.sleep(0.1)
    raise RuntimeError("Server did not become ready")


def snapshot(database: Path) -> dict[str, list[tuple]]:
    with sqlite3.connect(database) as db:
        return {table: db.execute(f"SELECT * FROM {table} ORDER BY 1, 2").fetchall()
                for table in ("products", "product_owners", "initiatives", "epics", "stories", "tasks",
                              "sprint_stories", "sprint_tasks", "story_proposals")}


class ProductBacklogBrowserTest(unittest.TestCase):
    def test_navigation_horizons_descendants_and_choices(self) -> None:
        with tempfile.TemporaryDirectory(prefix="jext-uc155-browser-") as directory:
            temp = Path(directory)
            database = temp / "db.sqlite"
            seed(database)
            with sqlite3.connect(database) as db:
                db.execute("INSERT INTO team_memberships VALUES ('w', 'team', 'owner')")
                db.execute("INSERT INTO products VALUES ('p2', 'w', 'Second Product', 'Second goal', '', 0, 0)")
                db.execute("INSERT INTO product_owners VALUES ('ownership2', 'p2', 'w', 'owner', 0)")
                db.execute("INSERT INTO initiatives VALUES ('i2', 'p', 'Second Initiative', '', '', 2, 0)")
                db.execute("INSERT INTO epics VALUES ('e2', 'p', 'i2', NULL, 'E-3', 'Second Epic', '', '', 'now', 1, 0)")
                db.execute("INSERT INTO stories VALUES ('s2', 'p', 'e2', NULL, NULL, 'S-3', 'Second Story', '', '', '', 'now', 1, 0, NULL, 0)")
                for number in range(3, 12):
                    db.execute("INSERT INTO tasks VALUES (?, 's', ?, ?, '', '', NULL, 'backlog', 0, 0, NULL, 0, 0, NULL, 0)",
                               (f"t{number:02d}", f"T-{number}", f"Extra Task {number:02d}"))
            before = snapshot(database)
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
                            page = browser.new_page(ignore_https_errors=True, viewport={"width": 1400, "height": 900})
                            page.set_default_timeout(15000)
                            errors: list[str] = []
                            branch_reads: list[str] = []
                            initiative_reads: list[str] = []
                            page.on("pageerror", lambda error: errors.append(str(error)))
                            page.on("request", lambda req: branch_reads.append(req.url) if "branchType=story" in req.url else None)
                            page.on("request", lambda req: initiative_reads.append(req.url) if "branchType=initiative" in req.url else None)
                            try:
                                page.goto(origin, wait_until="domcontentloaded")
                                page.get_by_label("Email").first.fill("owner@example.test")
                                page.get_by_label("Password").first.fill(PASSWORD)
                                page.get_by_role("button", name="Sign in", exact=True).click()
                                page.get_by_label("Workspace", exact=True).click()
                                page.get_by_role("option", name="Workspace", exact=True).click()
                                page.get_by_role("button", name="Product Backlog", exact=True).click()
                                page.get_by_label("Product", exact=True).click()
                                expect(page.get_by_role("option", name="Other Product", exact=True)).to_have_count(0)
                                with page.expect_response(lambda response: response.request.method == "GET" and
                                                          response.url.endswith("/api/workspaces/w/products/p/hierarchy")) as hierarchy:
                                    page.get_by_role("option", name="Product", exact=True).click()
                                self.assertEqual(hierarchy.value.status, 200)
                                self.assertIn("jext_session=", hierarchy.value.request.all_headers().get("cookie", ""))
                                page.get_by_text("Product goal", exact=True).wait_for()
                                page.get_by_text("Product summary", exact=True).wait_for()
                                page.get_by_role("button", name="Prioritization", exact=True).click()
                                page.get_by_text("Current Epic", exact=True).wait_for()
                                expect(page.get_by_text("Done Epic", exact=True)).to_have_count(0)
                                page.get_by_role("button", name="Options", exact=True).click()
                                page.get_by_role("menuitem", name="Show Done").click()
                                page.get_by_text("Done Epic", exact=True).wait_for()
                                page.get_by_role("button", name="Storyboard", exact=True).first.click()
                                story = page.locator('section[aria-label="Current Epic"]')
                                story.get_by_text("Current Story", exact=True).wait_for()
                                story.get_by_text("Admitted", exact=True).wait_for()
                                story.get_by_text("Provisional Story points: 8", exact=True).wait_for()
                                story.get_by_text("Task-derived points: 3 · 10 unestimated · complete", exact=True).last.wait_for()
                                expect(story.get_by_text("Done Story", exact=True)).to_have_count(0)
                                page.get_by_role("button", name="Options", exact=True).click()
                                page.get_by_role("menuitem", name="Show Done").click()
                                story.get_by_text("Done Story", exact=True).wait_for()
                                story.get_by_text("Proposed", exact=True).wait_for()
                                page.get_by_role("button", name="Options", exact=True).click()
                                page.get_by_role("menuitem", name="Hide Done").click()
                                expect(story.get_by_text("Done Story", exact=True)).to_have_count(0)
                                page.get_by_role("button", name="Show Tasks for Current Story").click()
                                page.get_by_role("button", name="First Task", exact=False).wait_for()
                                page.get_by_role("button", name="Load more Tasks for Current Story").click()
                                page.get_by_role("button", name="Second Task", exact=False).wait_for()
                                self.assertEqual(len(branch_reads), 2)
                                self.assertIn("continuation=", branch_reads[1])
                                page.get_by_role("button", name="First Task", exact=False).click()
                                page.get_by_role("dialog", name="First Task").get_by_role("button", name="Close", exact=True).click()
                                page.get_by_label("Actions for Current Story").click()
                                page.get_by_role("menuitem", name="Send to Outline").click()
                                dialog = page.get_by_role("dialog")
                                dialog.get_by_label("Project", exact=True).click()
                                page.get_by_role("option", name="Connected Project", exact=True).wait_for()
                                expect(page.get_by_role("option", name="Other Project", exact=True)).to_have_count(0)
                                page.keyboard.press("Escape")
                                dialog.get_by_role("button", name="Cancel", exact=True).click()
                                page.get_by_label("Initiative", exact=True).click()
                                page.get_by_role("option", name="Second Initiative", exact=True).click()
                                page.get_by_text("Second Story", exact=True).wait_for()
                                expect(page.get_by_text("Current Story", exact=True)).to_have_count(0)
                                self.assertTrue(any("branchId=i2" in url for url in initiative_reads))
                                page.get_by_label("Product", exact=True).click()
                                page.get_by_role("option", name="Second Product", exact=True).click()
                                page.get_by_text("Second goal", exact=True).wait_for()
                                expect(page.get_by_text("Second Story", exact=True)).to_have_count(0)
                                self.assertEqual(snapshot(database), before)
                                self.assertEqual(errors, [])
                            except Exception:
                                print("Browser body:", page.locator("body").inner_text()[:5000])
                                print("Page errors:", errors[-10:])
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
