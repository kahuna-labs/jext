"""UC-160: real popup editing and independent inspection in Chromium."""
from __future__ import annotations

import json
import os
from pathlib import Path
import signal
import socket
import sqlite3
import subprocess
import sys
import tempfile
import time
import unittest

from playwright.sync_api import expect, sync_playwright

ROOT = Path(__file__).resolve().parents[1]
PASSWORD = "correct horse battery staple"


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


class SharedObjectBrowserTest(unittest.TestCase):
    def test_product_and_delivery_popup(self) -> None:
        with tempfile.TemporaryDirectory(prefix="jext-uc160-browser-") as directory:
            temp = Path(directory)
            database = temp / "db.sqlite"
            metadata_database = temp / "attachment-source.sqlite"
            with sqlite3.connect(metadata_database) as db:
                db.execute("CREATE TABLE fixture_attachments (workspace_id TEXT, object_id TEXT, id TEXT, metadata TEXT)")
                db.execute("INSERT INTO fixture_attachments VALUES ('w', 't', 'a1', ?)",
                           (json.dumps({"name": "Design.pdf"}),))
            web_port = port()
            origin = f"https://127.0.0.1:{web_port}"
            # Seed in a short-lived process so the browser driver does not
            # retain the backend's imported modules while Chromium runs.
            fixture = '''import json, sys
from pathlib import Path
from test_uc160_shared_object import configure
from test_uc164_task_collaboration import environment
configure(Path(sys.argv[1]))
print(json.dumps(environment(Path(sys.argv[1]), sys.argv[2])))'''
            settings = subprocess.run([sys.executable, "-c", fixture, str(database), origin], cwd=ROOT,
                env=dict(os.environ, PYTHONPATH=str(ROOT / "tests"), PYTHONWARNINGS="ignore"),
                check=True, capture_output=True, text=True, timeout=30)
            runtime_environment = json.loads(settings.stdout)
            with sqlite3.connect(database) as db:
                db.execute("INSERT INTO security_policies VALUES ('uc160', 'w', 'item', 't', ?, 0)",
                           (json.dumps({"deniedFields": [{"action": "product_content_update", "field": "description"}],
                                        "deniedCapabilities": ["activity_delivery_read"]}),))
                capabilities = json.loads(db.execute("SELECT capability_ids FROM roles WHERE id='manager-role'").fetchone()[0])
                db.execute("UPDATE roles SET capability_ids=? WHERE id='manager-role'",
                           (json.dumps([c for c in capabilities if c != "product_read"] + ["planning_work_read", "product_split"]),))
                db.execute("UPDATE roles SET capability_ids=? WHERE id='owner-role'",
                           (json.dumps(capabilities + ["product_split"]),))
            key, cert = temp / "key.pem", temp / "cert.pem"
            subprocess.run(["openssl", "req", "-x509", "-newkey", "rsa:2048", "-nodes", "-days", "1", "-subj", "/CN=localhost",
                            "-keyout", str(key), "-out", str(cert)], check=True, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=20)
            # Compile the actual application first, then serve it from the same
            # HTTPS process as the API.  This keeps the browser integration
            # executable alongside other tests in the shared environment.
            subprocess.run([str(ROOT / "node_modules/@esbuild/linux-x64/bin/esbuild"), "frontend/main.tsx", "--bundle",
                            "--format=esm", "--define:process.env.NODE_ENV=\"production\"", f"--outfile={temp / 'app.js'}"],
                           cwd=ROOT, env=dict(os.environ, GOMAXPROCS="1", GOMEMLIMIT="120MiB"),
                           check=True, stdout=subprocess.DEVNULL, stderr=subprocess.PIPE, timeout=90)
            (temp / "index.html").write_text((ROOT / "index.html").read_text().replace("/frontend/main.tsx", "/app.js"))
            env = dict(os.environ, **runtime_environment, PYTHONDONTWRITEBYTECODE="1", PYTHONWARNINGS="ignore", GOMAXPROCS="2")
            processes: list[subprocess.Popen] = []
            with (temp / "servers.log").open("w+") as log:
                try:
                    server = '''import json, sqlite3, sys, uvicorn
from fastapi.staticfiles import StaticFiles
from backend.app import create_app
class MetadataSource:
    def read(self, session, *, context, selection):
        with sqlite3.connect(sys.argv[5]) as db:
            rows = db.execute("SELECT id, metadata FROM fixture_attachments WHERE workspace_id=? AND object_id=?",
                              (selection["workspaceId"], selection["objectId"])).fetchall()
        return {"outcome": "allowed", "selection": selection,
                "attachments": [{"id": row[0], "metadata": json.loads(row[1])} for row in rows]}
app = create_app(attachment_metadata=MetadataSource())
app.mount("/", StaticFiles(directory=sys.argv[1], html=True), name="web")
uvicorn.run(app, host="127.0.0.1", port=int(sys.argv[2]), ssl_keyfile=sys.argv[3], ssl_certfile=sys.argv[4])'''
                    processes.append(subprocess.Popen([sys.executable, "-c", server, str(temp), str(web_port), str(key), str(cert), str(metadata_database)],
                        cwd=ROOT, env=env, stdout=log, stderr=subprocess.STDOUT, start_new_session=True))
                    ready(web_port, processes)
                    with sync_playwright() as playwright:
                        browser = playwright.chromium.launch(headless=True, args=["--no-sandbox", "--disable-dev-shm-usage", "--no-zygote", "--single-process", "--js-flags=--max-old-space-size=96"])
                        try:
                            page = browser.new_page(ignore_https_errors=True, viewport={"width": 1400, "height": 900})
                            page.set_default_timeout(12000)
                            errors: list[str] = []
                            page.on("pageerror", lambda error: errors.append(str(error)))
                            try:
                                page.goto(origin, wait_until="domcontentloaded")
                                page.get_by_label("Email").first.fill("owner@example.test")
                                page.get_by_label("Password").first.fill(PASSWORD)
                                page.get_by_role("button", name="Sign in", exact=True).click()
                                page.get_by_label("Workspace", exact=True).click()
                                page.get_by_role("option", name="Workspace", exact=True).click()
                                page.get_by_role("button", name="Product Backlog", exact=True).click()
                                page.get_by_label("Product", exact=True).click()
                                page.get_by_role("option", name="Product", exact=True).click()
                                page.get_by_role("button", name="Open Storyboard", exact=True).first.click()
                                page.get_by_role("button", name="Show Tasks for Story").click()
                                with page.expect_response(lambda response: response.request.method == "GET" and
                                        response.url.endswith("/api/workspaces/w/products/p/objects/task/t")) as product_read:
                                    page.get_by_role("button", name="Delivery Task", exact=False).click()
                                self.assertEqual(product_read.value.status, 200)
                                self.assertEqual(product_read.value.json()["id"], "t")
                                self.assertIn("jext_session=", product_read.value.request.all_headers().get("cookie", ""))
                                popup = page.get_by_role("dialog").filter(has=page.get_by_role("form", name="Edit work item"))
                                editor = popup.get_by_role("form", name="Edit work item")
                                title = editor.get_by_label("Title", exact=True)
                                expect(title).to_be_enabled()
                                expect(editor.get_by_label("Description", exact=True)).to_be_disabled()
                                title.fill("First edit")
                                popup.get_by_role("button", name="Activity", exact=True).click()
                                expect(popup.get_by_role("region", name="Activity")).to_contain_text("No activity.")
                                self.assertEqual(title.input_value(), "First edit")
                                popup.get_by_role("button", name="Attachments", exact=True).click()
                                expect(popup.get_by_role("region", name="Attachments")).to_contain_text("Uploads are unavailable.")
                                expect(popup.get_by_role("region", name="Activity")).to_have_count(0)
                                self.assertEqual(title.input_value(), "First edit")
                                held = []
                                writes = []
                                save_requests = []
                                def hold_save(route):
                                    if route.request.method != "PATCH":
                                        route.continue_()
                                        return
                                    writes.append(route.request.post_data_json)
                                    save_requests.append(route.request)
                                    held.append((route, route.fetch()))
                                page.route("**/api/workspaces/w/products/p/objects/task/t", hold_save)
                                editor.get_by_role("button", name="Save details").click()
                                popup.get_by_text("Saving changes…").wait_for()
                                deadline = time.monotonic() + 15
                                while not held and time.monotonic() < deadline:
                                    page.wait_for_timeout(50)
                                self.assertEqual(len(held), 1)
                                self.assertEqual(writes[0]["fields"], {"title": "First edit"})
                                self.assertEqual(writes[0]["expectedRevision"], 0)
                                self.assertIn("jext_session=", save_requests[0].all_headers().get("cookie", ""))
                                self.assertTrue(save_requests[0].headers.get("x-csrf-token"))
                                title.fill("Newer draft")
                                held[0][0].fulfill(response=held[0][1])
                                page.unroute("**/api/workspaces/w/products/p/objects/task/t", hold_save)
                                popup.get_by_text("Changes saved.").wait_for()
                                expect(title).to_have_value("Newer draft")
                                popup.get_by_role("button", name="Activity", exact=True).click()
                                expect(popup.get_by_role("region", name="Activity")).to_contain_text("Product content updated")
                                expect(popup.get_by_role("region", name="Attachments")).to_have_count(0)
                                with page.expect_response(lambda response: response.request.method == "GET" and
                                        "/work/task/t/attachments?context=product&productId=p" in response.url) as product_attachments:
                                    popup.get_by_role("button", name="Attachments", exact=True).click()
                                self.assertEqual(product_attachments.value.status, 200)
                                self.assertIn("jext_session=", product_attachments.value.request.all_headers().get("cookie", ""))
                                expect(popup.get_by_role("region", name="Attachments")).to_contain_text("Design.pdf")
                                expect(popup.get_by_role("region", name="Activity")).to_have_count(0)
                                expect(title).to_have_value("Newer draft")
                                popup.get_by_role("button", name="Close", exact=True).click()
                                confirm = page.get_by_role("dialog", name="Discard unsaved changes?")
                                confirm.get_by_role("button", name="Stay").click()
                                expect(title).to_have_value("Newer draft")
                                popup.get_by_role("button", name="Close", exact=True).click()
                                confirm.get_by_role("button", name="Discard").click()
                                with sqlite3.connect(database) as db:
                                    self.assertEqual(db.execute("SELECT title, description, revision FROM tasks WHERE id='t'").fetchone(),
                                                     ("First edit", "Original description", 1))
                                # The same Task in delivery context may offer Product
                                # actions when the Product owner has both decisions.
                                page.get_by_label("Project", exact=True).click()
                                with page.expect_response(lambda response: "/discovery?projectId=pr" in response.url) as project_discovery:
                                    page.get_by_role("option", name="Project", exact=True).click()
                                self.assertEqual(project_discovery.value.status, 200)
                                expect(page.get_by_role("combobox", name="Project", exact=True)).to_have_text("Project")
                                page.get_by_role("button", name="Board", exact=True).click()
                                page.get_by_label("Sprint", exact=True).click()
                                page.get_by_role("option").filter(has=page.get_by_text("Sprint", exact=True)).click()
                                allowed_product_requests: list[str] = []
                                page.on("request", lambda req: allowed_product_requests.append(req.url)
                                        if "/api/workspaces/w/products/p/objects/task/t" in req.url else None)
                                page.get_by_role("button", name="Actions for First edit").click()
                                with page.expect_response(lambda response: response.request.method == "GET" and
                                        response.url.endswith("/api/workspaces/w/projects/pr/sprints/sp/objects/task/t")) as owner_delivery_read:
                                    page.get_by_role("menuitem", name="Inspect", exact=True).click()
                                self.assertEqual(owner_delivery_read.value.status, 200)
                                self.assertTrue(any(control["action"] == "product_split" and control["decision"] == "allowed"
                                                    for control in owner_delivery_read.value.json()["controls"]))
                                popup = page.get_by_role("dialog").filter(has=page.get_by_role("form", name="Edit work item"))
                                expect(popup.get_by_role("button", name="Split", exact=True)).to_be_visible()
                                self.assertTrue(allowed_product_requests)
                                popup.get_by_role("button", name="Close", exact=True).click()
                                # Current decisions must also replace previously cached
                                # Product-action evidence when authority is revoked.
                                with page.expect_response(lambda response: response.request.method == "GET" and
                                        "/projects/pr/sprints/sp/work?collection=board_tasks" in response.url and
                                        response.status == 200, timeout=30000) as refreshed_board:
                                    with sqlite3.connect(database) as db:
                                        db.execute("UPDATE security_policies SET settings=? WHERE id='uc160'",
                                                   (json.dumps({"deniedFields": [{"action": "product_content_update", "field": "description"}],
                                                                "deniedCapabilities": ["activity_delivery_read", "product_read"]}),))
                                        db.execute("INSERT INTO workspace_invalidation_outbox (workspace_id, scope, kind) VALUES ('w', '{}', 'administration.workspace.changed')")
                                refreshed_task = next(value for value in refreshed_board.value.json()["items"] if value["id"] == "t")
                                self.assertEqual(refreshed_task["productId"], "p")
                                self.assertTrue(any(control["action"] == "product_split" and control["decision"] == "denied"
                                                    for control in refreshed_task["controls"]))
                                allowed_product_requests.clear()
                                page.get_by_role("button", name="Actions for First edit").click()
                                expect(page.get_by_role("menuitem", name="Split Task", exact=True)).to_have_count(0)
                                with page.expect_response(lambda response: response.request.method == "GET" and
                                        response.url.endswith("/api/workspaces/w/projects/pr/sprints/sp/objects/task/t")):
                                    page.get_by_role("menuitem", name="Inspect", exact=True).click()
                                popup = page.get_by_role("dialog").filter(has=page.get_by_role("form", name="Edit work item"))
                                expect(popup.get_by_role("button", name="Split", exact=True)).to_have_count(0)
                                self.assertEqual(allowed_product_requests, [])
                                popup.get_by_role("button", name="Close", exact=True).click()
                                page.context.clear_cookies()
                                requests: list[str] = []
                                page.on("request", lambda req: requests.append(req.url) if "/work/task/t/activity" in req.url else None)
                                page.goto(origin, wait_until="domcontentloaded")
                                page.get_by_label("Email").first.fill("manager@example.test")
                                page.get_by_label("Password").first.fill(PASSWORD)
                                page.get_by_role("button", name="Sign in", exact=True).click()
                                page.get_by_label("Workspace", exact=True).click()
                                page.get_by_role("option", name="Workspace", exact=True).click()
                                page.get_by_label("Project", exact=True).click()
                                page.get_by_role("option", name="Project", exact=True).click()
                                page.get_by_role("button", name="Board", exact=True).click()
                                page.get_by_label("Sprint", exact=True).click()
                                page.get_by_role("option").filter(has=page.get_by_text("Sprint", exact=True)).click()
                                product_requests: list[str] = []
                                page.on("request", lambda req: product_requests.append(req.url)
                                        if "/api/workspaces/w/products/p/" in req.url else None)
                                page.get_by_role("button", name="Actions for First edit").click()
                                with page.expect_response(lambda response: response.request.method == "GET" and
                                        response.url.endswith("/api/workspaces/w/projects/pr/sprints/sp/objects/task/t")) as delivery_read:
                                    page.get_by_role("menuitem", name="Inspect", exact=True).click()
                                self.assertEqual(delivery_read.value.status, 200)
                                self.assertEqual(delivery_read.value.json()["productId"], "p")
                                self.assertIn("jext_session=", delivery_read.value.request.all_headers().get("cookie", ""))
                                popup = page.get_by_role("dialog").filter(has=page.get_by_role("form", name="Edit work item"))
                                expect(popup.get_by_role("button", name="Activity", exact=True)).to_be_disabled()
                                expect(popup.get_by_role("button", name="Attachments", exact=True)).to_be_enabled()
                                for action in ("Split", "Delete", "Send to Outline"):
                                    expect(popup.get_by_role("button", name=action, exact=True)).to_have_count(0)
                                editor = popup.get_by_role("form", name="Edit work item")
                                editor.get_by_label("Title", exact=True).fill("Delivery edit")
                                with page.expect_response(lambda response: response.request.method == "PATCH" and
                                        response.url.endswith("/api/workspaces/w/projects/pr/sprints/sp/tasks/t/content")) as saved:
                                    editor.get_by_role("button", name="Save details").click()
                                self.assertEqual(saved.value.status, 200)
                                self.assertTrue(saved.value.request.headers.get("x-csrf-token"))
                                self.assertEqual(saved.value.request.post_data_json, {"fields": {"title": "Delivery edit"}, "expectedRevision": 1})
                                popup.get_by_text("Changes saved.").wait_for()
                                with page.expect_response(lambda response: response.request.method == "GET" and
                                        "/work/task/t/attachments?context=delivery&projectId=pr&sprintId=sp" in response.url) as delivery_attachments:
                                    popup.get_by_role("button", name="Attachments", exact=True).click()
                                self.assertEqual(delivery_attachments.value.status, 200)
                                expect(popup.get_by_role("region", name="Attachments")).to_contain_text("Design.pdf")
                                expect(popup.get_by_role("region", name="Attachments")).to_contain_text("Uploads are unavailable.")
                                self.assertEqual(requests, [])
                                self.assertEqual(product_requests, [])
                                with sqlite3.connect(database) as db:
                                    self.assertEqual(db.execute("SELECT title, revision FROM tasks WHERE id='t'").fetchone(), ("Delivery edit", 2))
                                self.assertEqual(errors, [])
                            except Exception:
                                if not page.is_closed():
                                    print("Browser body:", page.locator("body").inner_text(timeout=2000)[:6000])
                                print("Page errors:", errors)
                                log.flush()
                                print("Server log:", (temp / "servers.log").read_text()[-5000:])
                                raise
                        finally:
                            browser.close()
                finally:
                    for process in reversed(processes):
                        if process.poll() is None:
                            os.killpg(process.pid, signal.SIGTERM)
                    for process in reversed(processes):
                        try:
                            process.wait(timeout=10)
                        except subprocess.TimeoutExpired:
                            os.killpg(process.pid, signal.SIGKILL)
                            process.wait(timeout=5)


if __name__ == "__main__":
    unittest.main()
