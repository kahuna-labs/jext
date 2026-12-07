"""UC-153: exercise Product content in Chromium with the real API and SQLite."""
from __future__ import annotations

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
from test_uc153_product_content import PASSWORD, ROOT, environment, seed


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


class ProductContentBrowserTest(unittest.TestCase):
    def test_create_edit_recover_split_and_confirm_delete(self) -> None:
        with tempfile.TemporaryDirectory(prefix="jext-uc153-browser-") as directory:
            temp = Path(directory)
            database = temp / "db.sqlite"
            seed(database)
            web_port = port()
            origin = f"https://127.0.0.1:{web_port}"
            key, cert = temp / "key.pem", temp / "cert.pem"
            subprocess.run(["openssl", "req", "-x509", "-newkey", "rsa:2048", "-nodes", "-days", "1",
                "-subj", "/CN=localhost", "-keyout", str(key), "-out", str(cert)], check=True,
                stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=20)
            env = dict(os.environ, **environment(database, origin), PYTHONDONTWRITEBYTECODE="1", PYTHONWARNINGS="ignore")
            processes: list[subprocess.Popen] = []
            with (temp / "servers.log").open("w+") as log:
                try:
                    dist = temp / "dist"
                    dist.mkdir()
                    subprocess.run([str(ROOT / "node_modules/.bin/esbuild"), "frontend/main.tsx", "--bundle",
                        "--format=esm", "--target=es2020", '--define:process.env.NODE_ENV="production"',
                        "--outfile=" + str(dist / "app.js")], cwd=ROOT, env=env,
                        stdout=log, stderr=subprocess.STDOUT, check=True, timeout=90)
                    (dist / "index.html").write_text((ROOT / "index.html").read_text().replace("/frontend/main.tsx", "/app.js"))
                    (temp / "uc153_server.py").write_text(
                        "from backend.app import create_app\nfrom fastapi.staticfiles import StaticFiles\n"
                        f"app = create_app()\napp.mount('/', StaticFiles(directory={str(dist)!r}, html=True), name='frontend')\n")
                    processes.append(subprocess.Popen([sys.executable, "-m", "uvicorn", "uc153_server:app",
                        "--app-dir", str(temp), "--host", "127.0.0.1", "--port", str(web_port),
                        "--ssl-keyfile", str(key), "--ssl-certfile", str(cert)],
                        cwd=ROOT, env=env, stdout=log, stderr=subprocess.STDOUT))
                    ready(web_port, processes)
                    with sync_playwright() as playwright:
                        browser = playwright.chromium.launch(headless=True, args=["--no-sandbox", "--single-process", "--no-zygote", "--disable-dev-shm-usage"])
                        try:
                            page = browser.new_page(ignore_https_errors=True, viewport={"width": 1450, "height": 1000})
                            page.emulate_media(reduced_motion="reduce")
                            page.set_default_timeout(12000)
                            errors: list[str] = []
                            page.on("pageerror", lambda error: errors.append(str(error)))
                            page.goto(origin, wait_until="domcontentloaded")
                            page.get_by_label("Email").first.fill("owner@example.test")
                            page.get_by_label("Password").first.fill(PASSWORD)
                            page.get_by_role("button", name="Sign in", exact=True).click()
                            page.get_by_label("Workspace", exact=True).click()
                            page.get_by_role("option", name="Workspace", exact=True).click()
                            page.get_by_label("Product", exact=True).click()
                            page.get_by_role("option", name="Product", exact=True).click()
                            page.get_by_role("button", name="Add Initiative", exact=True).click()
                            create = page.get_by_role("dialog", name="Create initiative")
                            create.get_by_label("Title", exact=True).fill("New Initiative")
                            with sqlite3.connect(database) as db:
                                db.execute("UPDATE products SET revision=revision+1 WHERE id='p'")
                            product_writes = []
                            page.on("request", lambda request: product_writes.append(request) if request.method == "POST" and
                                    request.url.endswith("/api/workspaces/w/products/p/objects/initiative") else None)
                            with page.expect_response(lambda response: response.request.method == "GET" and
                                                      "/api/workspaces/w/products/p/hierarchy?branchType=product" in response.url) as stale_parent:
                                create.get_by_role("button", name="Create", exact=True).click()
                            self.assertEqual(stale_parent.value.status, 200)
                            self.assertIn("jext_session=", stale_parent.value.request.all_headers().get("cookie", ""))
                            self.assertEqual(stale_parent.value.json()["product"]["revision"], 1)
                            self.assertEqual(product_writes, [])
                            create.get_by_text("The Product changed.", exact=False).wait_for()
                            expect(create.get_by_label("Title", exact=True)).to_be_disabled()
                            create.get_by_role("button", name="Refresh Product").click()
                            create.get_by_text("Review your retained draft before retrying.", exact=False).wait_for()
                            expect(create.get_by_label("Title", exact=True)).to_have_value("New Initiative")
                            with page.expect_response(lambda response: response.request.method == "POST" and
                                                      response.url.endswith("/api/workspaces/w/products/p/objects/initiative")) as created:
                                create.get_by_role("button", name="Create", exact=True).click()
                            self.assertEqual(created.value.status, 200)
                            self.assertTrue(created.value.request.headers.get("x-csrf-token"))
                            expect(create).to_have_count(0)
                            page.get_by_text("New Initiative", exact=True).wait_for()
                            page.get_by_text("Initiative", exact=True).click()
                            popup = page.get_by_role("dialog")
                            form = popup.get_by_role("form", name="Edit work item")
                            form.get_by_label("Title", exact=True).fill("Committed without response")
                            def lose_response(route):
                                response = route.fetch()
                                self.assertEqual(response.status, 200)
                                route.abort()
                            page.route("**/objects/initiative/i", lose_response, times=1)
                            form.get_by_role("button", name="Save details").click()
                            popup.get_by_text("The Product action is unconfirmed.", exact=False).wait_for()
                            expect(form.get_by_label("Title", exact=True)).to_be_disabled()
                            with sqlite3.connect(database) as db:
                                self.assertEqual(db.execute("SELECT title, revision FROM initiatives WHERE id='i'").fetchone(), ("Committed without response", 1))
                            popup.get_by_role("button", name="Refresh Product").click()
                            popup.get_by_text("The earlier action remains unconfirmed", exact=False).first.wait_for()
                            expect(form.get_by_label("Title", exact=True)).to_have_value("Committed without response")
                            expect(form.get_by_label("Title", exact=True)).to_be_enabled()
                            form.get_by_label("Title", exact=True).fill("After refresh")
                            form.get_by_role("button", name="Save details").click()
                            popup.get_by_text("Changes saved.", exact=True).wait_for()
                            form.get_by_label("Title", exact=True).fill("Retained draft")
                            def concurrent_edit(route):
                                if route.request.method == "PATCH":
                                    with sqlite3.connect(database) as db:
                                        db.execute("UPDATE initiatives SET title='Concurrent edit', revision=revision+1 WHERE id='i'")
                                route.continue_()
                            page.route("**/objects/initiative/i", concurrent_edit)
                            with page.expect_response(lambda response: response.request.method == "PATCH" and
                                                      response.url.endswith("/objects/initiative/i")) as conflict:
                                form.get_by_role("button", name="Save details").click()
                            page.unroute("**/objects/initiative/i", concurrent_edit)
                            self.assertEqual(conflict.value.status, 409)
                            popup.get_by_text("The Product changed.", exact=False).wait_for()
                            popup.get_by_role("button", name="Refresh Product").click()
                            popup.get_by_text("Review your retained draft before retrying.", exact=False).first.wait_for()
                            expect(form.get_by_label("Title", exact=True)).to_have_value("Retained draft")
                            form.get_by_role("button", name="Save details").click()
                            popup.get_by_text("Changes saved.", exact=True).wait_for()
                            popup.get_by_role("button", name="Close", exact=True).click()
                            expect(popup).to_have_count(0, timeout=2500)
                            page.get_by_role("button", name="Prioritization", exact=True).click()
                            page.get_by_role("button", name="Storyboard", exact=True).first.click()
                            page.get_by_role("button", name="Show Tasks for Story").click()
                            page.get_by_text("Task", exact=True).click()
                            task = page.get_by_role("dialog", name="Task", exact=True)
                            task.get_by_role("button", name="Split", exact=True).click()
                            task.get_by_label("Replacement 1", exact=True).fill("Task A")
                            task.get_by_label("Replacement 2", exact=True).fill("Task B")
                            description = task.get_by_label("Replacement 1 description", exact=True)
                            expect(description).to_have_value("Original description")
                            description.fill("Specific description")
                            task.get_by_role("button", name="Confirm split").click()
                            expect(task).to_have_count(0)
                            page.get_by_text("Task A", exact=True).wait_for()
                            with sqlite3.connect(database) as db:
                                self.assertEqual(db.execute("SELECT title, description FROM tasks ORDER BY title").fetchall(),
                                                 [("Task A", "Specific description"), ("Task B", "Original description")])
                            page.get_by_text("Task A", exact=True).click()
                            task = page.get_by_role("dialog", name="Task A", exact=True)
                            task.get_by_role("button", name="Delete", exact=True).click()
                            task.get_by_text("Delete Task A and its eligible branch permanently?").wait_for()
                            with sqlite3.connect(database) as db:
                                self.assertEqual(db.execute("SELECT count(*) FROM tasks WHERE title='Task A'").fetchone()[0], 1)
                            task.get_by_role("button", name="Confirm delete").click()
                            expect(task).to_have_count(0)
                            with sqlite3.connect(database) as db:
                                self.assertEqual(db.execute("SELECT title FROM tasks").fetchall(), [("Task B",)])
                            self.assertEqual(errors, [])
                        finally:
                            if sys.exc_info()[0] is not None:
                                log.flush()
                                print(f"Browser errors: {errors}; page: {page.url}", file=sys.stderr)
                                try:
                                    print(f"Page text: {page.locator('body').inner_text(timeout=2000)[:2500]}", file=sys.stderr)
                                except Exception:
                                    pass
                                print((temp / "servers.log").read_text()[-4000:], file=sys.stderr)
                            browser.close()
                finally:
                    for process in processes:
                        process.terminate()
                    for process in processes:
                        try:
                            process.wait(timeout=10)
                        except subprocess.TimeoutExpired:
                            process.kill()
                            process.wait(timeout=5)


if __name__ == "__main__":
    unittest.main()
