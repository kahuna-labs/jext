"""UC-156: exercise Persona management and Story selection in the real browser."""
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
from test_uc156_persona import CAPABILITIES, PASSWORD, ROOT, environment, seed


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


class PersonaBrowserTest(unittest.TestCase):
    def test_personas_and_story_selection(self) -> None:
        with tempfile.TemporaryDirectory(prefix="jext-uc156-browser-") as directory:
            temp = Path(directory)
            database = temp / "db.sqlite"
            seed(database)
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
                            page.set_default_timeout(12000)
                            errors: list[str] = []
                            page.on("pageerror", lambda error: errors.append(str(error)))
                            signed_in = [False]
                            page.on("response", lambda response: errors.append(f"HTTP {response.status}: {response.url}")
                                    if response.status >= 400 and "/api/" in response.url and "/live/invalidations" not in response.url
                                    and not (not signed_in[0] and response.status == 401 and response.url.endswith("/api/session")) else None)
                            try:
                                page.goto(origin, wait_until="domcontentloaded")
                                page.get_by_label("Email").first.fill("owner@example.test")
                                page.get_by_label("Password").first.fill(PASSWORD)
                                page.get_by_role("button", name="Sign in", exact=True).click()
                                page.get_by_label("Workspace", exact=True).click()
                                signed_in[0] = True
                                page.get_by_role("option", name="Workspace", exact=True).click()
                                page.get_by_label("Product", exact=True).click()
                                page.get_by_role("option", name="Product", exact=True).click()
                                page.get_by_role("button", name="Personas", exact=True).click()
                                page.get_by_text("No Personas.", exact=True).wait_for()
                                page.get_by_role("button", name="Add Persona", exact=True).click()
                                dialog = page.get_by_role("dialog", name="Add Persona")
                                dialog.get_by_label("Name", exact=True).fill("Researcher")
                                dialog.get_by_label("Description", exact=True).fill("Researches")
                                dialog.get_by_label("Attributes (JSON object)").fill('{"goals":["learn"]}')
                                with page.expect_response(lambda response: response.request.method == "POST" and
                                                          response.url.endswith("/api/workspaces/w/products/p/personas")) as created:
                                    dialog.get_by_role("button", name="Save", exact=True).click()
                                self.assertEqual(created.value.status, 200)
                                self.assertIn("jext_session=", created.value.request.all_headers().get("cookie", ""))
                                self.assertTrue(created.value.request.headers.get("x-csrf-token"))
                                self.assertEqual(created.value.request.post_data_json["fields"]["name"], "Researcher")
                                page.get_by_text("Persona saved.", exact=True).wait_for()
                                page.get_by_role("dialog", name="Researcher").get_by_role("button", name="Edit", exact=True).click()
                                page.get_by_label("Description", exact=True).fill("Updated")
                                page.get_by_role("dialog", name="Researcher").get_by_role("button", name="Save", exact=True).click()
                                page.get_by_text("Persona saved.", exact=True).wait_for()
                                page.get_by_role("dialog", name="Researcher").get_by_text("Updated", exact=True).wait_for()
                                page.get_by_role("dialog", name="Researcher").get_by_role("button", name="Close", exact=True).click()
                                page.get_by_role("button", name="Overview", exact=True).click()
                                page.get_by_role("button", name="Prioritization", exact=True).click()
                                page.get_by_role("button", name="Storyboard", exact=True).click()
                                page.get_by_text("Story", exact=True).click()
                                story = page.get_by_role("dialog", name="Story")
                                form = story.get_by_role("form", name="Edit work item")
                                persona = form.get_by_label("Persona", exact=True)
                                expect(persona).to_be_enabled()
                                persona.click()
                                self.assertEqual(page.get_by_role("option", name="Other Persona", exact=True).count(), 0)
                                page.get_by_role("option", name="Researcher", exact=True).click()
                                form.get_by_role("button", name="Save details", exact=True).click()
                                story.get_by_text("Changes saved.", exact=True).wait_for()
                                with sqlite3.connect(database) as db:
                                    persona_id = db.execute("SELECT id FROM personas WHERE product_id='p'").fetchone()[0]
                                    self.assertEqual(db.execute("SELECT persona_id FROM stories WHERE id='s'").fetchone()[0], persona_id)
                                    self.assertEqual(db.execute("SELECT name, description, revision FROM personas WHERE id=?", (persona_id,)).fetchone(),
                                                     ("Researcher", "Updated", 1))
                                    self.assertEqual(db.execute("SELECT count(*) FROM role_bindings").fetchone()[0], 2)
                                story.get_by_role("button", name="Close", exact=True).click()
                                page.get_by_label("Persona", exact=True).click()
                                page.get_by_role("option", name="Researcher", exact=True).click()
                                page.get_by_text("Story", exact=True).wait_for()
                                with sqlite3.connect(database) as db:
                                    db.execute("UPDATE roles SET capability_ids=? WHERE id='owner-role'",
                                               (json.dumps([c for c in CAPABILITIES if c != "persona_manage"]),))
                                page.reload(wait_until="domcontentloaded")
                                page.get_by_role("navigation", name="Workspace navigation").wait_for()
                                page.get_by_label("Workspace", exact=True).click()
                                page.get_by_role("option", name="Workspace", exact=True).click()
                                page.get_by_label("Product", exact=True).click()
                                page.get_by_role("option", name="Product", exact=True).click()
                                page.get_by_role("button", name="Personas", exact=True).click()
                                expect(page.get_by_role("button", name="Add Persona", exact=True)).to_be_disabled()
                                page.get_by_role("button", name="Researcher", exact=True).click()
                                readonly = page.get_by_role("dialog", name="Researcher")
                                readonly.get_by_text("Updated", exact=True).wait_for()
                                expect(readonly.get_by_role("button", name="Edit", exact=True)).to_be_disabled()
                                readonly.get_by_role("button", name="Close", exact=True).click()
                                page.get_by_role("button", name="Overview", exact=True).click()
                                page.get_by_role("button", name="Prioritization", exact=True).click()
                                page.get_by_role("button", name="Storyboard", exact=True).click()
                                page.get_by_text("Story", exact=True).click()
                                story = page.get_by_role("dialog", name="Story")
                                form = story.get_by_role("form", name="Edit work item")
                                form.get_by_label("Persona", exact=True).click()
                                page.get_by_role("option", name="None", exact=True).click()
                                form.get_by_role("button", name="Save details", exact=True).click()
                                story.get_by_text("Changes saved.", exact=True).wait_for()
                                with sqlite3.connect(database) as db:
                                    self.assertIsNone(db.execute("SELECT persona_id FROM stories WHERE id='s'").fetchone()[0])
                                    self.assertNotIn("persona_manage", json.loads(db.execute("SELECT capability_ids FROM roles WHERE id='owner-role'").fetchone()[0]))
                                self.assertEqual(errors, [])
                                with sqlite3.connect(database) as db:
                                    db.execute("UPDATE roles SET capability_ids=? WHERE id='owner-role'",
                                               (json.dumps([c for c in CAPABILITIES if c != "persona_read"]),))
                                denied_page = browser.new_page(ignore_https_errors=True, viewport={"width": 1400, "height": 900})
                                try:
                                    denied_page.set_default_timeout(12000)
                                    persona_reads = []
                                    denied_page.on("request", lambda request: persona_reads.append(request.url)
                                                   if "/api/workspaces/w/products/p/personas" in request.url else None)
                                    denied_page.goto(origin, wait_until="domcontentloaded")
                                    denied_page.get_by_label("Email").first.fill("owner@example.test")
                                    denied_page.get_by_label("Password").first.fill(PASSWORD)
                                    denied_page.get_by_role("button", name="Sign in", exact=True).click()
                                    denied_page.get_by_label("Workspace", exact=True).click()
                                    denied_page.get_by_role("option", name="Workspace", exact=True).click()
                                    denied_page.get_by_label("Product", exact=True).click()
                                    denied_page.get_by_role("option", name="Product", exact=True).click()
                                    denied_page.get_by_role("button", name="Prioritization", exact=True).click()
                                    denied_page.get_by_role("button", name="Storyboard", exact=True).click()
                                    expect(denied_page.get_by_label("Persona", exact=True)).to_be_disabled()
                                    with denied_page.expect_response(lambda response: response.request.method == "GET" and
                                            response.url.endswith("/api/workspaces/w/products/p/objects/story/s")) as story_read:
                                        denied_page.get_by_text("Story", exact=True).click()
                                    self.assertEqual(story_read.value.status, 200)
                                    self.assertEqual(story_read.value.json()["personaChoicesControl"]["decision"], "denied")
                                    denied_story = denied_page.get_by_role("dialog", name="Story")
                                    expect(denied_story.get_by_label("Persona", exact=True)).to_be_disabled()
                                    self.assertEqual(persona_reads, [])
                                finally:
                                    denied_page.close()
                            except Exception:
                                print("Browser body:", page.locator("body").inner_text()[:5000])
                                print("Browser/API errors:", errors[-15:])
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
