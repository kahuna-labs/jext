"""UC-159 policy review and recovery in the running browser and API."""
from __future__ import annotations

import json
import os
from pathlib import Path
import sqlite3
import subprocess
import sys
import tempfile
import unittest

from playwright.sync_api import sync_playwright

from test_uc141_role_administration import ROOT, PASSWORD, environment, seed
from test_uc141_role_administration_browser import free_port, ready
from test_uc159_security_policy import POLICY_CAPS


class SecurityPolicyBrowserTest(unittest.TestCase):
    def test_policy_review_stale_recovery_and_project_scope(self):
        with tempfile.TemporaryDirectory(prefix="jext-uc159-browser-") as directory:
            temp = Path(directory)
            database = temp / "workspace.sqlite"
            seed(database)
            with sqlite3.connect(database) as db:
                db.execute("UPDATE roles SET capability_ids=? WHERE id='admin_role'", (json.dumps(POLICY_CAPS),))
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
                        browser = playwright.chromium.launch(headless=True, args=["--no-sandbox", "--single-process", "--no-zygote", "--disable-gpu", "--disable-dev-shm-usage"])
                        try:
                            page = browser.new_page(ignore_https_errors=True, viewport={"width": 1400, "height": 900})
                            page.set_default_timeout(12000)
                            errors: list[str] = []
                            page.on("pageerror", lambda error: errors.append(str(error)))
                            page.goto(origin, wait_until="domcontentloaded")
                            page.get_by_label("Email").first.fill("admin@example.test")
                            page.locator('input[autocomplete="current-password"]').fill(PASSWORD)
                            page.get_by_role("button", name="Sign in", exact=True).click()
                            page.get_by_label("Workspace", exact=True).click()
                            page.get_by_role("option", name="Workspace", exact=True).click()
                            page.get_by_role("button", name="Administration", exact=True).click()
                            page.get_by_role("tab", name="Roles and policies").click()
                            view = page.get_by_role("region", name="Roles and policies")
                            view.get_by_text("Current catalog", exact=True).wait_for()
                            review_button = view.get_by_role("button", name="Review policy change")
                            view.get_by_label("Denied capabilities").fill("workspace_account_read")
                            with page.expect_response(lambda response: response.request.method == "POST" and
                                                      response.url.endswith("/api/workspaces/w/security/reviews")) as review:
                                review_button.click()
                            self.assertEqual(review.value.status, 200)
                            self.assertIn("jext_session=", review.value.request.all_headers().get("cookie", ""))
                            self.assertTrue(review.value.request.headers.get("x-csrf-token"))
                            dialog = page.get_by_role("dialog", name="Review security change")
                            dialog.get_by_text('"workspace_account_read"', exact=False).wait_for()
                            with sqlite3.connect(database) as db:
                                self.assertEqual(db.execute("SELECT count(*) FROM security_policies").fetchone()[0], 0)
                            with page.expect_response(lambda response: response.request.method == "POST" and
                                                      "/security/reviews/" in response.url and response.url.endswith("/confirm")) as confirmed:
                                dialog.get_by_role("button", name="Confirm", exact=True).click()
                            self.assertEqual(confirmed.value.status, 200)
                            self.assertTrue(confirmed.value.request.headers.get("x-csrf-token"))
                            self.assertEqual(confirmed.value.request.post_data_json["scope"]["workspaceId"], "w")
                            view.get_by_text("Security change confirmed.", exact=True).wait_for()
                            with sqlite3.connect(database) as db:
                                policy_id = db.execute("SELECT id FROM security_policies").fetchone()[0]
                            view.get_by_text(f"{policy_id} (revision 0", exact=False).wait_for()
                            view.get_by_label("Operation", exact=True).nth(2).click()
                            page.get_by_role("option", name="update", exact=True).click()
                            view.get_by_label("Policy", exact=True).click()
                            page.get_by_role("option", name=policy_id, exact=True).click()
                            view.get_by_label("Denied capabilities").fill("workspace_account_read, project_read")
                            review_button.click()
                            dialog.get_by_role("button", name="Confirm", exact=True).wait_for()
                            with sqlite3.connect(database) as db:
                                db.execute("UPDATE roles SET capability_ids=?, revision=revision+1 WHERE id='admin_role'",
                                           (json.dumps([c for c in POLICY_CAPS if c != "security_policy_manage"]),))
                            # Restore authority only after the real server has rejected
                            # this confirmation, so the following catalog refresh is usable.
                            def reject_after_revocation(route):
                                response = route.fetch()
                                self.assertEqual(response.status, 403)
                                with sqlite3.connect(database) as db:
                                    db.execute("UPDATE roles SET capability_ids=?, revision=revision+1 WHERE id='admin_role'", (json.dumps(POLICY_CAPS),))
                                route.fulfill(response=response)
                            page.route("**/security/reviews/*/confirm", reject_after_revocation, times=1)
                            dialog.get_by_role("button", name="Confirm", exact=True).click()
                            view.get_by_text("Confirmation denied. The draft is retained; select current choices and request a new review.", exact=True).wait_for()
                            self.assertEqual(view.get_by_label("Denied capabilities").input_value(), "workspace_account_read, project_read")
                            with sqlite3.connect(database) as db:
                                self.assertEqual(db.execute("SELECT count(*) FROM security_audit_events").fetchone()[0], 1)
                            review_button.wait_for(state="visible")
                            review_button.click()
                            dialog.get_by_role("button", name="Confirm", exact=True).wait_for()
                            with sqlite3.connect(database) as db:
                                db.execute("UPDATE security_policies SET revision=revision+1 WHERE id=?", (policy_id,))
                            dialog.get_by_role("button", name="Confirm", exact=True).click()
                            view.get_by_text("Confirmation stale. The draft is retained; select current choices and request a new review.", exact=True).wait_for()
                            view.get_by_text(f"{policy_id} (revision 1", exact=False).wait_for()
                            view.get_by_label("Policy", exact=True).click()
                            page.get_by_role("option", name=policy_id, exact=True).click()
                            self.assertEqual(view.get_by_label("Denied capabilities").input_value(), "workspace_account_read, project_read")
                            self.assertTrue(review_button.is_enabled())
                            review_button.click()
                            dialog.get_by_role("button", name="Confirm", exact=True).wait_for()
                            # Let the real server commit, then lose its response to exercise outcome recovery.
                            def lose_confirmation(route):
                                response = route.fetch()
                                self.assertEqual(response.status, 200)
                                route.abort()
                            page.route("**/security/reviews/*/confirm", lose_confirmation, times=1)
                            dialog.get_by_role("button", name="Confirm", exact=True).click()
                            dialog.get_by_text("The confirmation outcome is uncertain; retain and recover the original operation.", exact=True).wait_for()
                            dialog.get_by_role("button", name="Recover outcome").click()
                            view.get_by_text("Security change confirmed by recovery.", exact=True).wait_for()
                            view.get_by_text(f"{policy_id} (revision 2", exact=False).wait_for()
                            with sqlite3.connect(database) as db:
                                revision, settings = db.execute("SELECT revision, settings FROM security_policies WHERE id=?", (policy_id,)).fetchone()
                                self.assertEqual(revision, 2)
                                self.assertEqual(json.loads(settings)["deniedCapabilities"], ["workspace_account_read", "project_read"])
                                self.assertEqual(db.execute("SELECT count(*) FROM security_audit_events").fetchone()[0], 2)
                            self.assertEqual(errors, [])

                            # Project-administrator authority is independently checked
                            # through the API; exercise the scope control in this session.
                            project_page, project_view = page, view
                            project_view.get_by_label("Scope", exact=True).click()
                            project_page.get_by_role("option", name="project", exact=True).click()
                            project_view.get_by_label("Scope ID", exact=True).fill("project")
                            project_view.get_by_role("button", name="Open scope").click()
                            project_view.get_by_text("Current catalog", exact=True).wait_for()
                            project_view.get_by_label("Denied fields").fill("security_catalog_read=roles")
                            project_view.get_by_role("button", name="Review policy change").click()
                            project_page.get_by_role("dialog", name="Review security change").get_by_role("button", name="Confirm", exact=True).click()
                            project_view.get_by_text("Security change confirmed.", exact=True).wait_for()
                            with sqlite3.connect(database) as db:
                                self.assertEqual(db.execute("SELECT scope_kind, scope_id FROM security_policies WHERE scope_kind='project'").fetchone(), ("project", "project"))
                        finally:
                            browser.close()
                finally:
                    if sys.exc_info()[0] is not None:
                        log.flush()
                        log.seek(0)
                        print(log.read()[-3000:], file=sys.stderr)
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
