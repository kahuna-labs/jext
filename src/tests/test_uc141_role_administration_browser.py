"""UC-141 role selection and reviewed persistence in the running application."""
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

from playwright.sync_api import sync_playwright
from test_uc141_role_administration import ADMIN_CAPS, ROOT, PASSWORD, environment, seed


def free_port() -> int:
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        return sock.getsockname()[1]


def ready(port: int, process: subprocess.Popen) -> None:
    end = time.monotonic() + 30
    while time.monotonic() < end:
        if process.poll() is not None:
            raise RuntimeError(f"Server exited: {process.returncode}")
        try:
            with socket.create_connection(("127.0.0.1", port), timeout=0.2):
                return
        except OSError:
            time.sleep(0.1)
    raise RuntimeError("Server did not start")


class RoleAdministrationBrowserTest(unittest.TestCase):
    def test_role_definition_review_and_assignment(self) -> None:
        with tempfile.TemporaryDirectory(prefix="jext-uc141-browser-") as directory:
            temp = Path(directory)
            database = temp / "workspace.sqlite"
            seed(database)
            with sqlite3.connect(database) as db:
                db.execute("INSERT INTO role_bindings VALUES ('w', 'project_role', 'account', 'project_admin', 'workspace', 'w')")
                db.execute("UPDATE roles SET capability_ids=? WHERE id='project_role'", (json.dumps(ADMIN_CAPS + ["project_read"]),))
            api_port, web_port = free_port(), free_port()
            while web_port == api_port:
                web_port = free_port()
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
                    api = subprocess.Popen([sys.executable, "-m", "uvicorn", "backend.app:create_app", "--factory",
                        "--host", "127.0.0.1", "--port", str(api_port), "--proxy-headers", "--forwarded-allow-ips", "127.0.0.1"],
                        cwd=ROOT, env=env, stdout=log, stderr=subprocess.STDOUT)
                    processes.append(api)
                    ready(api_port, api)
                    web = subprocess.Popen([str(ROOT / "node_modules/.bin/vite"), "--config", str(config)],
                        cwd=ROOT, env=env, stdout=log, stderr=subprocess.STDOUT)
                    processes.append(web)
                    ready(web_port, web)
                    with sync_playwright() as playwright:
                        browser = playwright.chromium.launch(headless=True, args=["--no-sandbox"])
                        try:
                            page = browser.new_page(ignore_https_errors=True, viewport={"width": 1400, "height": 900})
                            page.set_default_timeout(12000)
                            errors: list[str] = []
                            page.on("pageerror", lambda error: errors.append(str(error)))
                            page.goto(origin, wait_until="domcontentloaded")
                            page.get_by_label("Email").first.fill("admin@example.test")
                            page.locator('input[autocomplete="current-password"]').fill(PASSWORD)
                            with page.expect_response(lambda response: response.url.endswith("/api/session/sign-in")) as login:
                                page.get_by_role("button", name="Sign in", exact=True).click()
                            self.assertEqual(login.value.json()["accountId"], "admin")
                            csrf = login.value.headers["x-csrf-token"]
                            page.get_by_label("Workspace", exact=True).click()
                            page.get_by_role("option", name="Workspace", exact=True).click()
                            page.get_by_role("button", name="Administration", exact=True).click()
                            page.get_by_role("tab", name="Roles and policies").click()
                            role = page.get_by_role("region", name="Roles and policies")
                            role.get_by_text("Current catalog", exact=True).wait_for()
                            role.get_by_label("Name", exact=True).fill("Browser reader")
                            button = role.get_by_role("button", name="Review role change")
                            self.assertTrue(button.is_disabled())
                            role.get_by_label("Business responsibility").click()
                            page.get_by_role("option", name="viewer", exact=True).click()
                            role.get_by_label("Capabilities", exact=True).click()
                            page.get_by_role("option", name="workspace_discover", exact=True).click()
                            page.keyboard.press("Escape")
                            with page.expect_response(lambda response: response.request.method == "POST"
                                                      and response.url.endswith("/api/workspaces/w/security/reviews")) as review:
                                button.click()
                            self.assertEqual(review.value.status, 200)
                            proposed = review.value.request.post_data_json
                            self.assertEqual((proposed["kind"], proposed["operation"], proposed["name"]),
                                             ("role", "create", "Browser reader"))
                            self.assertEqual(proposed["scope"], {"kind": "workspace", "resourceId": "w"})
                            self.assertEqual(proposed["capabilityIds"], ["workspace_discover"])
                            self.assertEqual(review.value.request.headers["x-csrf-token"], csrf)
                            self.assertIn("jext_session=", review.value.request.all_headers()["cookie"])
                            review_id = review.value.json()["reviewId"]
                            dialog = page.get_by_role("dialog", name="Review security change")
                            dialog.get_by_text('"workspace_discover"', exact=False).wait_for()
                            with sqlite3.connect(database) as db:
                                self.assertEqual(db.execute("SELECT count(*) FROM roles WHERE name='Browser reader'").fetchone()[0], 0)
                            with page.expect_response(lambda response: response.request.method == "POST"
                                                      and response.url.endswith(f"/api/workspaces/w/security/reviews/{review_id}/confirm")) as confirmation:
                                dialog.get_by_role("button", name="Confirm", exact=True).click()
                            self.assertEqual(confirmation.value.status, 200)
                            self.assertEqual(confirmation.value.request.post_data_json["scope"],
                                             {"actorId": "admin", "workspaceId": "w", "reviewId": review_id})
                            self.assertEqual(confirmation.value.request.post_data_json["intent"], proposed)
                            self.assertEqual(confirmation.value.request.headers["x-csrf-token"], csrf)
                            role.get_by_text("Security change confirmed.", exact=True).wait_for()
                            role.get_by_text("Browser reader", exact=False).first.wait_for()
                            with sqlite3.connect(database) as db:
                                role_id, revision = db.execute("SELECT id, revision FROM roles WHERE name='Browser reader'").fetchone()
                                self.assertEqual(revision, 0)

                            role.get_by_label("Operation", exact=True).nth(0).click()
                            page.get_by_role("option", name="update", exact=True).click()
                            role.get_by_label("Role", exact=True).nth(0).click()
                            page.get_by_role("option", name=f"Browser reader ({role_id})").click()
                            role.get_by_label("Name", exact=True).fill("Revised reader")
                            role.get_by_label("Capabilities", exact=True).click()
                            page.get_by_role("option", name="workspace_account_read", exact=True).click()
                            page.keyboard.press("Escape")
                            button.click()
                            dialog.get_by_role("button", name="Confirm", exact=True).wait_for()
                            # A concurrent edit changes the reviewed basis. The
                            # stale review must not commit and the draft can be retried.
                            with sqlite3.connect(database) as db:
                                db.execute("UPDATE roles SET revision=revision+1 WHERE id=?", (role_id,))
                            dialog.get_by_role("button", name="Confirm", exact=True).click()
                            role.get_by_text("Confirmation stale. The draft is retained; select current choices and request a new review.", exact=True).wait_for()
                            role.get_by_text(f"Browser reader ({role_id}, workspace/w, revision 1", exact=False).first.wait_for()
                            role.get_by_label("Role", exact=True).nth(0).click()
                            page.get_by_role("option", name=f"Browser reader ({role_id})").click()
                            self.assertEqual(role.get_by_label("Name", exact=True).input_value(), "Revised reader")
                            button.click()
                            dialog.get_by_role("button", name="Confirm", exact=True).click()
                            role.get_by_text("Security change confirmed.", exact=True).wait_for()
                            role.get_by_text("Revised reader", exact=False).first.wait_for()

                            role.get_by_label("Role", exact=True).nth(1).click()
                            page.get_by_role("option", name=f"Revised reader ({role_id})").click()
                            role.get_by_label("Principal", exact=True).click()
                            page.get_by_role("option", name="target (target)").click()
                            role.get_by_role("button", name="Review binding change").click()
                            dialog.get_by_role("button", name="Confirm", exact=True).click()
                            role.get_by_text("Security change confirmed.", exact=True).wait_for()
                            with sqlite3.connect(database) as db:
                                name, revision, caps = db.execute("SELECT name, revision, capability_ids FROM roles WHERE id=?", (role_id,)).fetchone()
                                self.assertEqual((name, revision, set(json.loads(caps))),
                                                 ("Revised reader", 2, {"workspace_discover", "workspace_account_read"}))
                                self.assertEqual(db.execute("SELECT count(*) FROM role_bindings WHERE role_id=? AND principal_id='target'", (role_id,)).fetchone()[0], 1)
                                self.assertEqual(db.execute("SELECT count(*) FROM security_audit_events").fetchone()[0], 3)
                            role.get_by_label("Operation", exact=True).nth(0).click()
                            page.get_by_role("option", name="delete", exact=True).click()
                            role.get_by_text("This role is assigned and cannot be deleted until its bindings are removed.", exact=True).wait_for()
                            self.assertTrue(button.is_disabled())
                            role.get_by_label("Operation", exact=True).nth(1).click()
                            page.get_by_role("option", name="Remove", exact=True).click()
                            role.get_by_label("Binding to remove", exact=True).click()
                            page.get_by_role("option", name=f"{role_id} → account target (workspace/w)", exact=True).click()
                            role.get_by_role("button", name="Review binding change").click()
                            dialog.get_by_role("button", name="Confirm", exact=True).click()
                            role.get_by_text("Security change confirmed.", exact=True).wait_for()
                            with sqlite3.connect(database) as db:
                                self.assertEqual(db.execute("SELECT count(*) FROM role_bindings WHERE role_id=?", (role_id,)).fetchone()[0], 0)
                                self.assertEqual(db.execute("SELECT count(*) FROM roles WHERE id=?", (role_id,)).fetchone()[0], 1)
                            role.get_by_label("Role", exact=True).nth(0).click()
                            page.get_by_role("option", name=f"Revised reader ({role_id})").click()
                            with page.expect_response(lambda response: response.request.method == "POST"
                                                      and response.url.endswith("/api/workspaces/w/security/reviews")) as deletion:
                                button.click()
                            self.assertEqual((deletion.value.request.post_data_json["operation"],
                                              deletion.value.request.post_data_json["roleId"]), ("delete", role_id))
                            with sqlite3.connect(database) as db:
                                self.assertEqual(db.execute("SELECT count(*) FROM roles WHERE id=?", (role_id,)).fetchone()[0], 1)
                            dialog.get_by_role("button", name="Confirm", exact=True).click()
                            role.get_by_text("Security change confirmed.", exact=True).wait_for()
                            with sqlite3.connect(database) as db:
                                self.assertEqual(db.execute("SELECT count(*) FROM roles WHERE id=?", (role_id,)).fetchone()[0], 0)
                                self.assertEqual(db.execute("SELECT count(*) FROM security_audit_events").fetchone()[0], 5)
                            page.clock.install()
                            role.get_by_label("Operation", exact=True).nth(0).click()
                            page.get_by_role("option", name="create", exact=True).click()
                            role.get_by_label("Name", exact=True).fill("Expiring review")
                            button.click()
                            dialog.get_by_role("button", name="Confirm", exact=True).wait_for()
                            page.clock.fast_forward(601_000)
                            dialog.get_by_text("This review has expired. Return to the draft and request a new review.", exact=True).wait_for()
                            self.assertTrue(dialog.get_by_role("button", name="Confirm", exact=True).is_disabled())
                            dialog.get_by_role("button", name="Return to draft").click()
                            with sqlite3.connect(database) as db:
                                self.assertEqual(db.execute("SELECT count(*) FROM roles WHERE name='Expiring review'").fetchone()[0], 0)
                                self.assertEqual(db.execute("SELECT count(*) FROM security_audit_events").fetchone()[0], 5)
                            self.assertEqual(errors, [])

                            # Project administration must be reachable using
                            # scoped catalog authority without inspection access.
                            project_page = browser.new_page(ignore_https_errors=True, viewport={"width": 1400, "height": 900})
                            project_page.set_default_timeout(12000)
                            project_page.goto(origin, wait_until="domcontentloaded")
                            project_page.get_by_label("Email").first.fill("project_admin@example.test")
                            project_page.locator('input[autocomplete="current-password"]').fill(PASSWORD)
                            project_page.get_by_role("button", name="Sign in", exact=True).click()
                            project_page.get_by_label("Workspace", exact=True).click()
                            project_page.get_by_role("option", name="Workspace", exact=True).click()
                            project_page.get_by_role("button", name="Administration", exact=True).click()
                            project_page.get_by_role("tab", name="Roles and policies").click()
                            project_region = project_page.get_by_role("region", name="Roles and policies")
                            project_region.get_by_label("Scope", exact=True).click()
                            project_page.get_by_role("option", name="project", exact=True).click()
                            project_region.get_by_label("Scope ID", exact=True).fill("project")
                            project_region.get_by_role("button", name="Open scope").click()
                            project_region.get_by_text("Current catalog", exact=True).wait_for()
                            project_region.get_by_label("Name", exact=True).fill("Project reader")
                            project_region.get_by_label("Capabilities", exact=True).click()
                            project_page.get_by_role("option", name="workspace_discover", exact=True).click()
                            project_page.keyboard.press("Escape")
                            project_region.get_by_role("button", name="Review role change").click()
                            project_page.get_by_role("dialog", name="Review security change").get_by_role("button", name="Confirm", exact=True).click()
                            project_region.get_by_text("Security change confirmed.", exact=True).wait_for()
                            with sqlite3.connect(database) as db:
                                self.assertEqual(db.execute("SELECT scope_kind, scope_id FROM roles WHERE name='Project reader'").fetchone(), ("project", "project"))
                            project_page.close()
                        finally:
                            browser.close()
                finally:
                    for process in reversed(processes):
                        if process.poll() is None:
                            process.terminate()
                    for process in reversed(processes):
                        try:
                            process.wait(timeout=10)
                        except subprocess.TimeoutExpired:
                            process.kill()
                            process.wait(timeout=5)


if __name__ == "__main__":
    unittest.main()
