"""Exercise the actual popup and API together in Chromium over local HTTPS.

Install tests/requirements-uc170.txt, Chromium through Playwright, and the
locked frontend packages. UC170_CHROMIUM_EXECUTABLE may select an existing
Chromium executable instead of Playwright's installed browser.
"""
from __future__ import annotations

import json
import os
from pathlib import Path
import socket
import sqlite3
import subprocess
import sys
import time
import unittest

from playwright.sync_api import sync_playwright
import test_uc170_epic_discussion as fixture_module

ROOT = fixture_module.ROOT
READ_CAPS = fixture_module.READ_CAPS


def free_port() -> int:
    with socket.socket() as listener:
        listener.bind(("127.0.0.1", 0))
        return listener.getsockname()[1]


def await_port(port: int, process: subprocess.Popen[bytes]) -> None:
    until = time.monotonic() + 30
    while time.monotonic() < until:
        if process.poll() is not None:
            raise RuntimeError(f"Process exited with {process.returncode}")
        try:
            with socket.create_connection(("127.0.0.1", port), timeout=0.2):
                return
        except OSError:
            time.sleep(0.1)
    raise RuntimeError("Local server did not start")


class EpicDiscussionBrowserTest(unittest.TestCase):
    def test_popup_epic_discussion(self) -> None:
        fixture = fixture_module.EpicDiscussionTest("test_epic_read_and_confirmed_comment")
        fixture.setUp()
        self.addCleanup(fixture.doCleanups)
        fixture.client.__exit__(None, None, None)
        with sqlite3.connect(fixture.database) as db:
            db.execute("UPDATE roles SET capability_ids = ? WHERE id = 'r'",
                       (json.dumps(READ_CAPS + ["comment_create", "workspace_discover"]),))
        workdir = Path(fixture.temp.name)
        key, cert = workdir / "key.pem", workdir / "cert.pem"
        subprocess.run(["openssl", "req", "-x509", "-newkey", "rsa:2048", "-nodes", "-days", "1",
                        "-subj", "/CN=localhost", "-keyout", str(key), "-out", str(cert)],
                       check=True, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=20)
        api_port, web_port = free_port(), free_port()
        origin = f"https://127.0.0.1:{web_port}"
        env = dict(os.environ, JEXT_TRUSTED_ORIGINS=origin, UC170_KEY=str(key), UC170_CERT=str(cert),
                   UC170_API_PORT=str(api_port), PYTHONWARNINGS="ignore")
        config = workdir / "vite.config.mjs"
        config.write_text("""import { readFileSync } from 'node:fs';
export default { server: { https: { key: readFileSync(process.env.UC170_KEY), cert: readFileSync(process.env.UC170_CERT) },
  proxy: { '/api': { target: `http://127.0.0.1:${process.env.UC170_API_PORT}`,
    headers: { 'X-Forwarded-Proto': 'https' } } } } };
""")
        logs = (workdir / "servers.log").open("wb")
        self.addCleanup(logs.close)
        processes: list[subprocess.Popen[bytes]] = []
        def stop() -> None:
            for process in reversed(processes):
                process.terminate()
            for process in reversed(processes):
                try:
                    process.wait(timeout=10)
                except subprocess.TimeoutExpired:
                    process.kill()
                    process.wait(timeout=5)
        self.addCleanup(stop)
        api = subprocess.Popen([str(Path(sys.executable).parent / "uvicorn"), "backend.app:create_app", "--factory",
                                "--host", "127.0.0.1", "--port", str(api_port), "--proxy-headers", "--forwarded-allow-ips", "127.0.0.1"],
                               cwd=ROOT, env=env, stdout=logs, stderr=subprocess.STDOUT)
        processes.append(api)
        await_port(api_port, api)
        vite = subprocess.Popen([str(ROOT / "node_modules/.bin/vite"), "--config", str(config), "--host", "127.0.0.1",
                                 "--port", str(web_port), "--strictPort"], cwd=ROOT, env=env, stdout=logs, stderr=subprocess.STDOUT)
        processes.append(vite)
        await_port(web_port, vite)
        errors: list[str] = []
        with sync_playwright() as playwright:
            executable = os.environ.get("UC170_CHROMIUM_EXECUTABLE")
            browser = playwright.chromium.launch(headless=True, executable_path=executable, args=["--no-sandbox"])
            try:
                page = browser.new_page(ignore_https_errors=True, viewport={"width": 1400, "height": 900})
                page.set_default_timeout(12000)
                page.on("pageerror", lambda error: errors.append(str(error)))
                page.on("response", lambda response: errors.append(f"HTTP {response.status}: {response.url}") if response.status >= 400 and "/api/" in response.url else None)
                try:
                    page.goto(origin, wait_until="domcontentloaded")
                    page.get_by_label("Email").first.fill("owner@example.test")
                    page.locator('input[autocomplete="current-password"]').fill("test password")
                    page.get_by_role("button", name="Sign in", exact=True).click()
                    page.get_by_label("Workspace", exact=True).click()
                    page.get_by_role("option", name="Workspace", exact=True).click()
                    page.get_by_label("Product", exact=True).click()
                    page.get_by_role("option", name="Product", exact=True).click()
                    page.get_by_role("button", name="Prioritization", exact=True).click()
                    page.get_by_text("Epic", exact=True).click()
                    page.get_by_role("button", name="Open discussion").click()
                    page.get_by_text("first", exact=True).wait_for()
                    self.assertEqual(page.get_by_text("Other discussion", exact=True).count(), 0)
                    comment = page.get_by_label("Comment", exact=True)
                    self.assertTrue(page.get_by_role("button", name="Send", exact=True).is_disabled())
                    comment.fill("   ")
                    self.assertTrue(page.get_by_role("button", name="Send", exact=True).is_disabled())
                    comment.fill("Browser comment")
                    with page.expect_response(lambda response: response.request.method == "POST" and
                                              response.url.endswith("/api/workspaces/w/work/epic/e/discussion")) as sent:
                        page.get_by_role("button", name="Send", exact=True).click()
                    self.assertEqual(sent.value.status, 200)
                    self.assertIn("jext_session=", sent.value.request.all_headers().get("cookie", ""))
                    self.assertTrue(sent.value.request.headers.get("x-csrf-token"))
                    self.assertEqual(sent.value.request.post_data_json["context"], {"productId": "p"})
                    self.assertEqual((sent.value.json()["ownerType"], sent.value.json()["ownerId"]), ("epic", "e"))
                    page.get_by_text("Comment saved.").wait_for()
                    page.get_by_text("Browser comment", exact=True).wait_for()
                    self.assertEqual(comment.input_value(), "")
                    with sqlite3.connect(fixture.database) as db:
                        db.execute("UPDATE roles SET capability_ids = ? WHERE id = 'r'", (json.dumps(READ_CAPS + ["workspace_discover"]),))
                    comment.fill("Rejected draft")
                    page.get_by_role("button", name="Send", exact=True).click()
                    page.get_by_text("Comment was rejected. Your draft is retained.").wait_for()
                    self.assertEqual(comment.input_value(), "Rejected draft")
                    self.assertEqual(page.get_by_text("Rejected draft", exact=True).count(), 0)
                    self.assertEqual(page.get_by_text("Comment saved.").count(), 0)
                    page.get_by_role("button", name="Refresh discussion").click()
                    page.get_by_text("Posting is unavailable for this discussion.").wait_for()
                    self.assertEqual(comment.count(), 0)
                    with sqlite3.connect(fixture.database) as db:
                        db.execute("UPDATE roles SET capability_ids = ? WHERE id = 'r'",
                                   (json.dumps(READ_CAPS + ["comment_create", "workspace_discover"]),))
                    page.get_by_role("button", name="Refresh discussion").click()
                    comment.wait_for()
                    self.assertEqual(comment.input_value(), "Rejected draft")
                    api.terminate()
                    api.wait(timeout=10)
                    page.get_by_role("button", name="Send", exact=True).click()
                    page.get_by_text("Comment could not be confirmed. Your draft is retained.").wait_for()
                    self.assertEqual(comment.input_value(), "Rejected draft")
                    self.assertEqual(page.get_by_text("Rejected draft", exact=True).count(), 0)
                    with sqlite3.connect(fixture.database) as db:
                        self.assertEqual(db.execute("SELECT count(*) FROM work_messages WHERE body = 'Rejected draft'").fetchone()[0], 0)
                except Exception:
                    print("Browser body:", page.locator("body").inner_text()[:5000])
                    print("Browser/API errors:", errors[-15:])
                    raise
            finally:
                browser.close()


if __name__ == "__main__":
    unittest.main()
