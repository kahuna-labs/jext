"""UC-14 browser journey against the real application and database."""
from __future__ import annotations

import base64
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
from test_uc14_product_administration import ROOT, SECRET, seed_database


def free_port():
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        return sock.getsockname()[1]


def wait_for_server(url, processes):
    deadline = time.monotonic() + 30
    while time.monotonic() < deadline:
        if any(process.poll() is not None for process in processes):
            raise RuntimeError("Test server exited before readiness")
        try:
            with urlopen(url, context=ssl._create_unverified_context(), timeout=0.5) as response:
                if response.status < 500:
                    return
        except OSError:
            time.sleep(0.2)
    raise RuntimeError(f"Test server did not become ready: {url}")


class ProductAdministrationBrowserTest(unittest.TestCase):
    def test_product_and_owner_journey(self):
        with tempfile.TemporaryDirectory(prefix="jext-uc14-browser-") as directory:
            temp = Path(directory)
            database = temp / "workspace.sqlite"
            seed_database(database)
            with sqlite3.connect(database) as db:
                db.execute("UPDATE accounts SET password_hash=? WHERE id='admin'",
                           (PasswordHasher(type=Type.ID).hash("correct horse battery staple"),))
            api_port, ui_port = free_port(), free_port()
            while ui_port == api_port:
                ui_port = free_port()
            base = f"https://127.0.0.1:{ui_port}"
            certificate, key = temp / "certificate.pem", temp / "key.pem"
            subprocess.run(["openssl", "req", "-x509", "-newkey", "rsa:2048", "-nodes", "-keyout", str(key),
                            "-out", str(certificate), "-days", "1", "-subj", "/CN=localhost"],
                           check=True, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=20)
            config = temp / "vite.config.mjs"
            config.write_text(f'''import fs from 'node:fs';
export default {{ root: {json.dumps(str(ROOT))}, server: {{ host: '127.0.0.1', port: {ui_port}, strictPort: true,
  https: {{ key: fs.readFileSync({json.dumps(str(key))}), cert: fs.readFileSync({json.dumps(str(certificate))}) }},
  proxy: {{ '/api': {{ target: 'http://127.0.0.1:{api_port}', xfwd: true,
    configure: proxy => proxy.on('proxyReq', req => req.setHeader('x-forwarded-proto', 'https')) }} }} }} }};''')
            environment = os.environ.copy()
            environment.update({"JEXT_DATABASE_PATH": str(database), "JEXT_TRUSTED_ORIGINS": base,
                "JEXT_SESSION_COOKIE_NAME": "jext_session", "JEXT_SESSION_CSRF_SECRET": base64.urlsafe_b64encode(SECRET).rstrip(b"=").decode(),
                "JEXT_SESSION_LIFETIME_SECONDS": "3600", "JEXT_RECOVERY_LIFETIME_SECONDS": "3600",
                "JEXT_ALLOCATION_CHOICES_PATH": "/api/workspaces/{workspace_id}/allocation-choices",
                "PYTHONDONTWRITEBYTECODE": "1", "PYTHONWARNINGS": "ignore"})
            processes = []
            with open(temp / "api.log", "w+") as api_log, open(temp / "vite.log", "w+") as vite_log:
                try:
                    processes.append(subprocess.Popen([sys.executable, "-m", "uvicorn", "backend.app:create_app", "--factory",
                        "--host", "127.0.0.1", "--port", str(api_port), "--proxy-headers", "--forwarded-allow-ips", "127.0.0.1"],
                        cwd=ROOT, env=environment, stdout=api_log, stderr=subprocess.STDOUT))
                    processes.append(subprocess.Popen([str(ROOT / "node_modules/.bin/vite"), "--config", str(config)],
                        cwd=ROOT, env=environment, stdout=vite_log, stderr=subprocess.STDOUT))
                    wait_for_server(f"http://127.0.0.1:{api_port}/docs", processes)
                    wait_for_server(base, processes)
                    with sync_playwright() as driver:
                        browser = driver.chromium.launch(headless=True, args=["--no-sandbox"])
                        try:
                            context = browser.new_context(ignore_https_errors=True)
                            page = context.new_page()
                            page.set_default_timeout(12000)
                            errors = []
                            responses = []
                            changes = []
                            page.on("response", lambda response: responses.append((response.url, response.status)) if "/administration/" in response.url else None)
                            page.on("request", lambda request: changes.append(request)
                                    if request.method == "POST" and request.url.endswith("/api/workspaces/ws/administration/changes") else None)
                            page.on("pageerror", lambda error: errors.append(str(error)))
                            page.goto(base, wait_until="domcontentloaded")
                            page.locator("input[type=email]").first.fill("admin@example.test")
                            page.locator("input[type=password]").first.fill("correct horse battery staple")
                            with page.expect_response(lambda response: response.url.endswith("/api/session/sign-in")) as login:
                                page.get_by_role("button", name="Sign in", exact=True).click()
                            self.assertEqual(login.value.json()["accountId"], "admin")
                            csrf = login.value.headers["x-csrf-token"]
                            page.get_by_label("Workspace", exact=True).click()
                            page.get_by_role("option", name="Workspace", exact=True).click()
                            page.get_by_role("button", name="Administration", exact=True).click()
                            page.get_by_role("tab", name="Products", exact=True).click()
                            try:
                                page.get_by_role("button", name="Create Product", exact=True).click()
                            except Exception as error:
                                raise AssertionError(f"Product directory failed: {page.locator('body').inner_text()}\nResponses: {responses}\nErrors: {errors}") from error
                            form = page.get_by_role("form", name="Create Product")
                            form.get_by_label("Name").fill("New Product")
                            form.get_by_label("Goal").fill("Deliver value")
                            form.get_by_label("Summary").fill("Description")
                            form.get_by_role("button", name="Save", exact=True).click()
                            page.get_by_text("Change confirmed.", exact=True).wait_for()
                            self.assertEqual(changes[0].post_data_json, {"operation": "product_create", "name": "New Product",
                                                                        "goal": "Deliver value", "summary": "Description"})
                            self.assertEqual(changes[0].headers["x-csrf-token"], csrf)
                            self.assertIn("jext_session=", changes[0].all_headers()["cookie"])
                            page.get_by_role("combobox", name="Product", exact=True).click()
                            page.get_by_role("option", name="New Product", exact=True).click()
                            try:
                                page.get_by_role("button", name="Edit Product", exact=True).click()
                            except Exception as error:
                                raise AssertionError(f"Product controls failed: {page.locator('body').inner_text()}\nResponses: {responses}\nErrors: {errors}") from error
                            form = page.get_by_role("form", name="Edit Product")
                            form.get_by_label("Name").fill("Renamed Product")
                            # Hold a real post-commit read while a second change's
                            # live cue arrives, then verify the newer record wins.
                            page.evaluate("""() => {
                              const original = window.fetch;
                              window.fetch = async (...args) => {
                                const response = await original(...args);
                                const url = new URL(args[0] instanceof Request ? args[0].url : String(args[0]), location.href);
                                if (url.pathname.endsWith('/administration/choices') && !url.search && !window.uc14Held) {
                                  window.uc14Held = true;
                                  await new Promise(resolve => { window.uc14Release = resolve; });
                                }
                                if (url.pathname.endsWith('/administration/choices') && url.searchParams.get('resourceType') === 'product') {
                                  const body = await response.clone().json();
                                  if (body.products?.some(product => product.name === 'Concurrent Product')) window.uc14LiveSeen = true;
                                }
                                return response;
                              };
                              window.uc14Restore = () => { window.fetch = original; };
                            }""")
                            form.get_by_role("button", name="Save", exact=True).click()
                            page.wait_for_function("window.uc14Held === true")
                            with sqlite3.connect(database) as db:
                                product_id = db.execute("SELECT id FROM products WHERE name='Renamed Product'").fetchone()[0]
                            session = context.request.get(base + "/api/session", headers={"Origin": base})
                            self.assertEqual(session.status, 200, session.text())
                            concurrent = context.request.post(base + "/api/workspaces/ws/administration/changes",
                                headers={"Origin": base, "X-CSRF-Token": session.headers["x-csrf-token"]},
                                data={"operation": "product_edit", "productId": product_id, "revision": 1,
                                      "fields": {"name": "Concurrent Product"}})
                            self.assertEqual(concurrent.status, 200, concurrent.text())
                            page.wait_for_function("window.uc14LiveSeen === true")
                            page.evaluate("window.uc14Release(); window.uc14Restore()")
                            page.get_by_role("heading", name="Concurrent Product", exact=True).wait_for()
                            page.get_by_text("No Product owners were returned.").wait_for()
                            selector = page.get_by_role("combobox", name="Product owner", exact=True)
                            selector.click()
                            try:
                                page.get_by_role("option", name="Owner", exact=True).click()
                            except Exception as error:
                                raise AssertionError(f"Owner selector failed: {page.locator('body').inner_text()}\nResponses: {responses}\nErrors: {errors}") from error
                            self.assertEqual(page.get_by_role("option", name="Member", exact=True).count(), 0)
                            with sqlite3.connect(database) as db:
                                self.assertEqual(db.execute("SELECT COUNT(*) FROM product_owners").fetchone(), (0,))
                            before_cancel = len(changes)
                            page.get_by_role("button", name="Cancel", exact=True).click()
                            self.assertEqual(len(changes), before_cancel)
                            selector.click()
                            page.get_by_role("option", name="Owner", exact=True).click()
                            selector.locator("xpath=ancestor::form").get_by_role("button", name="Save", exact=True).click()
                            page.get_by_role("button", name="Remove owner", exact=True).wait_for()
                            owner_add_request = next(request for request in changes
                                                     if request.post_data_json.get("operation") == "product_owner_add")
                            self.assertEqual((owner_add_request.post_data_json["productId"], owner_add_request.post_data_json["accountId"]),
                                             (product_id, "owner"))
                            self.assertEqual(owner_add_request.headers["x-csrf-token"], csrf)
                            with sqlite3.connect(database) as db:
                                self.assertEqual(db.execute("SELECT account_id FROM product_owners").fetchall(), [("owner",)])
                                self.assertEqual(db.execute("SELECT COUNT(*) FROM team_memberships").fetchone(), (0,))
                            page.get_by_role("button", name="Remove owner", exact=True).click()
                            page.get_by_text("No Product owners were returned.").wait_for()
                            owner_remove_request = next(request for request in changes
                                                        if request.post_data_json.get("operation") == "product_owner_remove")
                            self.assertEqual((owner_remove_request.post_data_json["productId"], owner_remove_request.post_data_json["accountId"]),
                                             (product_id, "owner"))
                            self.assertEqual(owner_remove_request.headers["x-csrf-token"], csrf)
                            page.get_by_role("button", name="Edit Product", exact=True).click()
                            form = page.get_by_role("form", name="Edit Product")
                            form.get_by_label("Summary").fill("Retained draft")
                            raced: list[bool] = []
                            def competing_edit(route):
                                body = route.request.post_data_json
                                if body.get("operation") != "product_edit" or raced:
                                    route.continue_()
                                    return
                                raced.append(True)
                                response = context.request.post(base + "/api/workspaces/ws/administration/changes",
                                    headers={"Origin": base, "X-CSRF-Token": session.headers["x-csrf-token"]},
                                    data={"operation": "product_edit", "productId": product_id, "revision": 4,
                                          "fields": {"goal": "Concurrent goal"}})
                                self.assertEqual(response.status, 200, response.text())
                                route.continue_()
                            page.route("**/administration/changes", competing_edit)
                            form.get_by_role("button", name="Save", exact=True).click()
                            page.get_by_text("The Product or selection changed. Refresh and review it before trying again.").wait_for()
                            self.assertTrue(form.get_by_role("button", name="Save", exact=True).is_disabled())
                            self.assertEqual(form.get_by_label("Summary").input_value(), "Retained draft")
                            page.unroute("**/administration/changes", competing_edit)
                            page.get_by_role("button", name="Refresh", exact=True).click()
                            page.get_by_text("The Product or its management decision is no longer current. Refresh and review the draft.").wait_for()
                            self.assertTrue(form.get_by_role("button", name="Save", exact=True).is_disabled())
                            form.get_by_role("button", name="Cancel", exact=True).click()
                            self.assertTrue(raced)
                            try:
                                page.get_by_role("button", name="Archive Product", exact=True).click()
                            except Exception as error:
                                raise AssertionError(f"Conflict recovery failed: {page.locator('body').inner_text()}\nResponses: {responses}\nErrors: {errors}") from error
                            page.get_by_text("Archived", exact=True).wait_for()
                            self.assertEqual(page.get_by_role("button", name="Archive Product", exact=True).count(), 0)
                            with sqlite3.connect(database) as db:
                                self.assertEqual(db.execute("SELECT name, goal, summary, archived, revision FROM products WHERE name='Concurrent Product'").fetchone(),
                                                 ("Concurrent Product", "Concurrent goal", "Description", 1, 6))
                                self.assertEqual(db.execute("SELECT active FROM accounts WHERE id='owner'").fetchone(), (1,))
                                self.assertEqual(db.execute("SELECT COUNT(*) FROM product_owners").fetchone(), (0,))
                            # Install policy facts, then remount the real screen so
                            # it receives fresh server decisions for each control.
                            owner_add = context.request.post(base + "/api/workspaces/ws/administration/changes",
                                headers={"Origin": base, "X-CSRF-Token": session.headers["x-csrf-token"]},
                                data={"operation": "product_owner_add", "productId": "product", "accountId": "owner",
                                      "revision": 0, "candidateRevision": 0})
                            self.assertEqual(owner_add.status, 200, owner_add.text())
                            policy = {"deniedFields": [{"action": "product_create", "field": "summary"},
                                                       {"action": "product_edit", "field": "goal"}],
                                      "deniedRelationships": [{"action": "product_owner_add", "relationship": "owner"},
                                                              {"action": "product_owner_remove", "relationship": "owner"}]}
                            with sqlite3.connect(database) as db:
                                db.execute("INSERT INTO security_policies VALUES ('product-policy', 'ws', 'workspace', 'ws', ?, 0)",
                                           (json.dumps(policy),))
                            page.get_by_role("tab", name="Accounts", exact=True).click()
                            with page.expect_response(lambda response: response.url.endswith('/administration/choices') and response.status == 200):
                                page.get_by_role("tab", name="Products", exact=True).click()
                            page.get_by_role("combobox", name="Product", exact=True).click()
                            page.get_by_role("option", name="Original", exact=True).click()
                            page.get_by_role("button", name="Edit Product", exact=True).click()
                            form = page.get_by_role("form", name="Edit Product")
                            self.assertTrue(form.get_by_label("Goal").is_disabled())
                            self.assertTrue(form.get_by_label("Name").is_enabled())
                            self.assertEqual(page.get_by_role("button", name="Create Product", exact=True).count(), 0)
                            self.assertEqual(page.get_by_role("combobox", name="Product owner", exact=True).count(), 0)
                            self.assertEqual(page.get_by_role("button", name="Remove owner", exact=True).count(), 0)
                            with sqlite3.connect(database) as db:
                                db.execute("UPDATE security_policies SET settings=? WHERE id='product-policy'",
                                           (json.dumps({"deniedCapabilities": ["product_owner_candidate_read"]}),))
                            page.get_by_role("tab", name="Accounts", exact=True).click()
                            with page.expect_response(lambda response: response.url.endswith('/administration/choices') and response.status == 200):
                                page.get_by_role("tab", name="Products", exact=True).click()
                            page.get_by_role("combobox", name="Product", exact=True).click()
                            page.get_by_role("option", name="Original", exact=True).click()
                            page.get_by_role("combobox", name="Product owner", exact=True).click()
                            page.get_by_text("Access to owner candidates was denied.").wait_for()
                            self.assertEqual(errors, [])
                        finally:
                            browser.close()
                finally:
                    for process in processes:
                        process.terminate()
                    for process in processes:
                        try:
                            process.wait(timeout=5)
                        except subprocess.TimeoutExpired:
                            process.kill()
                            process.wait(timeout=5)


if __name__ == "__main__":
    unittest.main()
