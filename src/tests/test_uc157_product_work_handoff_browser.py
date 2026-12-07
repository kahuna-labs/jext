"""UC-157: real Product Backlog and shared-popup handoff in Chromium."""
from __future__ import annotations

import json
import os
from pathlib import Path
import socket
import ssl
import sqlite3
import subprocess
import sys
import tempfile
import time
import unittest
from urllib.error import URLError
from urllib.request import urlopen

from playwright.sync_api import expect, sync_playwright
from test_uc157_product_work_handoff import PASSWORD, ROOT, environment, seed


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


def ready_web(origin: str, processes: list[subprocess.Popen]) -> None:
    until = time.monotonic() + 30
    context = ssl._create_unverified_context()
    while time.monotonic() < until:
        if any(process.poll() is not None for process in processes):
            raise RuntimeError("A server exited before the web app was ready")
        try:
            with urlopen(origin, context=context, timeout=1) as response:
                if response.status == 200:
                    return
        except (URLError, TimeoutError, OSError):
            time.sleep(0.1)
    raise RuntimeError("Web app did not become ready")


class ProductWorkHandoffBrowserTest(unittest.TestCase):
    def test_backlog_and_popup_handoff_preserve_context_and_show_proposals(self) -> None:
        with tempfile.TemporaryDirectory(prefix="jext-uc157-browser-") as directory:
            temp = Path(directory)
            database = temp / "db.sqlite"
            seed(database)
            with sqlite3.connect(database) as db:
                db.execute("INSERT INTO security_policies VALUES ('hidden-name', 'w', 'project', 'pr2', ?, 0)",
                           (json.dumps({"deniedFields": [{"action": "proposal_project_read", "field": "name"}]}),))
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
                    ready_web(origin, processes)
                    with sync_playwright() as playwright:
                        browser = playwright.chromium.launch(headless=True, args=["--no-sandbox", "--disable-dev-shm-usage", "--disable-gpu", "--single-process", "--no-zygote"])
                        try:
                            page = browser.new_page(ignore_https_errors=True, viewport={"width": 1400, "height": 900})
                            page.set_default_timeout(20000)
                            errors: list[str] = []
                            post_results: list[int] = []
                            page.on("pageerror", lambda error: errors.append(str(error)))
                            page.on("response", lambda response: post_results.append(response.status)
                                    if response.request.method == "POST" and "/planning/proposal-commands" in response.url else None)
                            step = "opening application"
                            try:
                                page.goto(origin, wait_until="domcontentloaded", timeout=45000)
                                page.get_by_label("Email").first.fill("owner@example.test")
                                page.get_by_label("Password").first.fill(PASSWORD)
                                page.get_by_role("button", name="Sign in", exact=True).click()
                                step = "workspace navigation"
                                page.get_by_label("Workspace", exact=True).click()
                                page.get_by_role("option", name="Workspace", exact=True).click()
                                page.get_by_role("navigation", name="Workspace navigation").get_by_role("button", name="Product Backlog", exact=True).click()
                                page.get_by_label("Product", exact=True).click()
                                page.get_by_role("option", name="Product", exact=True).click()
                                page.get_by_role("heading", name="Goal", exact=True).wait_for()
                                step = "product hierarchy"
                                page.get_by_role("button", name="Prioritization", exact=True).click()
                                page.get_by_role("button", name="Storyboard", exact=True).first.click()
                                section = page.locator('section[aria-label="Epic"]')
                                section.get_by_text("First Story", exact=True).wait_for()
                                step = "backlog handoff"
                                page.get_by_label("Actions for First Story").click()
                                page.get_by_role("menuitem", name="Send to Outline").click()
                                dialog = page.get_by_role("dialog", name="Send to Outline")
                                expect(dialog.get_by_role("button", name="Propose")).to_be_disabled()
                                dialog.get_by_label("Sprint", exact=True).click()
                                page.get_by_role("option", name="Sprint 1", exact=True).click()
                                expect(dialog.get_by_role("button", name="Propose")).to_be_enabled()
                                dialog.get_by_label("Project", exact=True).click()
                                page.get_by_role("option", name="pr2", exact=True).click()
                                expect(dialog.get_by_role("button", name="Propose")).to_be_disabled()
                                dialog.get_by_label("Sprint", exact=True).click()
                                expect(page.get_by_role("option", name="Sprint 1", exact=True)).to_have_count(0)
                                page.get_by_role("option", name="Sprint 2", exact=True).click()
                                with page.expect_response(lambda response: response.request.method == "POST" and
                                                          response.url.endswith("/api/workspaces/w/planning/proposal-commands")) as proposal:
                                    dialog.get_by_role("button", name="Propose").click()
                                self.assertEqual(proposal.value.status, 200)
                                self.assertIn("jext_session=", proposal.value.request.all_headers().get("cookie", ""))
                                self.assertTrue(proposal.value.request.headers.get("x-csrf-token"))
                                intent = proposal.value.request.post_data_json["intent"]
                                self.assertEqual((intent["productId"], intent["storyId"], intent["destinationProjectId"], intent["destinationSprintId"]),
                                                 ("p", "s1", "pr2", "sp2"))
                                expect(dialog).to_have_count(0)
                                expect(section.get_by_text("Proposed", exact=True)).to_have_count(1)
                                step = "popup handoff"
                                section.locator("button[aria-pressed]").filter(has_text="Second Story").click()
                                popup = page.get_by_role("dialog", name="Second Story")
                                popup.get_by_role("button", name="Send to Outline").click()
                                dialog = page.get_by_role("dialog", name="Send to Outline")
                                expect(dialog.get_by_role("button", name="Confirm")).to_be_disabled()
                                dialog.get_by_label("Sprint", exact=True).click()
                                page.get_by_role("option", name="Sprint 1", exact=True).click()
                                dialog.get_by_label("Project", exact=True).click()
                                page.get_by_role("option", name="pr2", exact=True).click()
                                expect(dialog.get_by_role("button", name="Confirm")).to_be_disabled()
                                dialog.get_by_label("Project", exact=True).click()
                                page.get_by_role("option", name="First Project", exact=True).click()
                                dialog.get_by_label("Sprint", exact=True).click()
                                page.get_by_role("option", name="Sprint 1", exact=True).click()
                                dialog.get_by_role("button", name="Confirm").click()
                                expect(dialog).to_have_count(0)
                                popup.get_by_role("button", name="Close", exact=True).click()
                                expect(section.get_by_text("Proposed", exact=True)).to_have_count(2)
                                with sqlite3.connect(database) as db:
                                    self.assertEqual(db.execute("SELECT story_id, sprint_id FROM story_proposals ORDER BY story_id").fetchall(), [("s1", "sp2"), ("s2", "sp1")])
                                step = "Epic handoff"
                                page.get_by_label("Actions for Epic", exact=True).click()
                                page.get_by_role("menuitem", name="Send to Outline").click()
                                dialog = page.get_by_role("dialog", name="Send to Outline")
                                dialog.get_by_label("Project", exact=True).click()
                                page.get_by_role("option", name="pr2", exact=True).click()
                                dialog.get_by_label("Sprint", exact=True).click()
                                page.get_by_role("option", name="Sprint 2", exact=True).click()
                                expect(dialog.get_by_role("button", name="Propose")).to_be_enabled(timeout=20000)
                                dialog.get_by_role("button", name="Propose").click()
                                expect(dialog).to_have_count(0, timeout=20000)
                                expect(section.get_by_text("Proposed", exact=True)).to_have_count(2)
                                self.assertEqual(post_results, [200, 200, 200])
                                self.assertEqual(errors, [])
                                with sqlite3.connect(database) as db:
                                    self.assertEqual(db.execute("SELECT story_id, sprint_id FROM story_proposals ORDER BY story_id").fetchall(), [("s1", "sp2"), ("s2", "sp2")])
                                    self.assertEqual(db.execute("SELECT count(*) FROM sprint_stories").fetchone()[0], 0)
                                    self.assertEqual(db.execute("SELECT id, epic_id FROM stories ORDER BY id").fetchall(), [("later", "e"), ("s1", "e"), ("s2", "e")])
                            except Exception as exc:
                                print("Failed step:", step, "Original error:", repr(exc))
                                if not page.is_closed():
                                    try:
                                        print("Browser body:", page.locator("body").inner_text(timeout=1000)[:5000])
                                    except Exception:
                                        pass
                                print("Page errors:", errors[-10:])
                                print("Proposal responses:", post_results)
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
