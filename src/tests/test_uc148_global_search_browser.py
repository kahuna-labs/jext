"""UC-148: browser search and protected handoff through the real application."""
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
from test_uc148_global_search import CAPABILITIES, PASSWORD, ROOT, environment, seed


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


class GlobalSearchBrowserTest(unittest.TestCase):
    def test_search_navigation_and_changed_authority(self) -> None:
        with tempfile.TemporaryDirectory(prefix="jext-uc148-browser-") as directory:
            temp = Path(directory)
            database = temp / "db.sqlite"
            seed(database)
            api_port, web_port = port(), port()
            while web_port == api_port:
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
                            page.set_default_timeout(12000)
                            errors: list[str] = []
                            searches: list[str] = []
                            search_requests = []
                            page.on("pageerror", lambda error: errors.append(str(error)))
                            page.on("request", lambda request: (searches.append(request.url), search_requests.append(request)) if "/search?" in request.url else None)
                            try:
                                page.goto(origin, wait_until="domcontentloaded")
                                page.get_by_label("Email").first.fill("owner@example.test")
                                page.get_by_label("Password").first.fill(PASSWORD)
                                page.get_by_role("button", name="Sign in", exact=True).click()
                                page.get_by_label("Workspace", exact=True).click()
                                page.get_by_role("option", name="Workspace", exact=True).click()
                                search_button = page.get_by_role("button", name="Search", exact=True)
                                search_button.click()
                                search = page.get_by_role("combobox", name="Search workspace")
                                search.fill("   ")
                                self.assertEqual(len(searches), 0)
                                search.fill("  Atlas  ")
                                results = page.get_by_role("listbox", name="Search results")
                                results.get_by_role("group", name="Products").wait_for()
                                self.assertTrue(search_requests)
                                self.assertIn("/api/workspaces/w/search?", search_requests[-1].url)
                                self.assertIn("jext_session=", search_requests[-1].all_headers().get("cookie", ""))
                                self.assertEqual([group.get_attribute("aria-label") for group in results.get_by_role("group").all()],
                                                 ["Products", "Initiatives", "Epics", "Stories", "Tasks", "Projects", "Sprints"])
                                self.assertEqual(search.input_value(), "  Atlas  ")
                                search.press("ArrowDown")
                                self.assertEqual(results.get_by_role("option").first.get_attribute("aria-selected"), "true")
                                search.press("ArrowDown")
                                search.press("ArrowDown")
                                search.press("Enter")
                                popup = page.get_by_role("dialog", name="Atlas Epic")
                                popup.wait_for()
                                self.assertIn("Epic preview", popup.inner_text())
                                popup.get_by_role("button", name="Close", exact=True).click()
                                search_button.click()
                                search.fill("atlas epic")
                                results.get_by_role("option", name="Atlas Epic Epic preview").wait_for()
                                with sqlite3.connect(database) as db:
                                    db.execute("UPDATE roles SET capability_ids=? WHERE id='owner-role'",
                                               (json.dumps([x for x in CAPABILITIES if x != "product_read"]),))
                                results.get_by_role("option", name="Atlas Epic Epic preview").click()
                                page.get_by_text("Access to the destination was denied.").wait_for()
                                self.assertTrue(search.is_visible())
                                page.get_by_role("dialog", name="Search").get_by_role("button", name="Close", exact=True).click()
                                expect(search_button).to_be_focused()
                                with sqlite3.connect(database) as db:
                                    db.execute("UPDATE roles SET capability_ids=? WHERE id='owner-role'", (json.dumps(CAPABILITIES),))
                                page.keyboard.press("Control+k")
                                search.fill("Atlas Product")
                                results.get_by_role("option", name="Atlas Product Product preview").click()
                                page.get_by_role("navigation", name="Product Backlog navigation").wait_for()
                                expect(page.get_by_role("combobox", name="Product", exact=True)).to_contain_text("Atlas Product")
                                search_button.click()
                                search.fill("Atlas Project")
                                results.get_by_role("option", name="Atlas Project PR").click()
                                expect(page.get_by_role("combobox", name="Project", exact=True)).to_contain_text("Atlas Project")
                                search_button.click()
                                search.fill("Atlas Sprint")
                                results.get_by_role("option", name="Atlas Sprint Sprint preview").click()
                                page.get_by_role("heading", name="Board", exact=True).wait_for()
                                expect(page.get_by_role("combobox", name="Project", exact=True)).to_contain_text("Atlas Project")
                                self.assertEqual(errors, [])

                                manager_page = browser.new_page(ignore_https_errors=True)
                                manager_page.set_default_timeout(12000)
                                manager_page.goto(origin, wait_until="domcontentloaded")
                                manager_page.get_by_label("Email").first.fill("manager@example.test")
                                manager_page.get_by_label("Password").first.fill(PASSWORD)
                                manager_page.get_by_role("button", name="Sign in", exact=True).click()
                                manager_page.get_by_label("Workspace", exact=True).click()
                                manager_page.get_by_role("option", name="Workspace", exact=True).click()
                                manager_page.get_by_role("button", name="Search", exact=True).click()
                                manager_page.get_by_role("combobox", name="Search workspace").fill("Atlas Task")
                                manager_page.get_by_role("option", name="Atlas Task Task preview").click()
                                task = manager_page.get_by_role("dialog", name="Atlas Task")
                                task.wait_for()
                                self.assertIn("Task preview", task.inner_text())
                                manager_page.close()

                                admin_page = browser.new_page(ignore_https_errors=True)
                                admin_page.set_default_timeout(12000)
                                admin_page.goto(origin, wait_until="domcontentloaded")
                                admin_page.get_by_label("Email").first.fill("admin@example.test")
                                admin_page.get_by_label("Password").first.fill(PASSWORD)
                                admin_page.get_by_role("button", name="Sign in", exact=True).click()
                                admin_page.get_by_label("Workspace", exact=True).click()
                                admin_page.get_by_role("option", name="Workspace", exact=True).click()
                                admin_page.get_by_role("button", name="Search", exact=True).click()
                                admin_page.get_by_role("combobox", name="Search workspace").fill("Atlas Manager")
                                admin_page.get_by_role("group", name="Users").get_by_role("option", name="Atlas Manager").click()
                                user = admin_page.get_by_role("dialog", name="User")
                                user.wait_for()
                                self.assertIn("Atlas Manager", user.inner_text())
                                admin_page.close()
                            except Exception:
                                print("Browser body:", page.locator("body").inner_text()[:5000])
                                print("Browser errors:", errors)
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
