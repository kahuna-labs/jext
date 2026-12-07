"""UC-154: prioritize real Product cards in Chromium against the real API."""
from __future__ import annotations

import json
import os
from pathlib import Path
import sqlite3
import subprocess
import sys
import tempfile
import unittest

from playwright.sync_api import expect, sync_playwright
from test_uc154_product_prioritization import seed_prioritization
from test_uc156_persona import PASSWORD, ROOT, environment
from test_uc156_persona_browser import port, ready


class ProductPrioritizationBrowserTest(unittest.TestCase):
    def test_lane_arrows_move_dialog_and_card_drag(self) -> None:
        with tempfile.TemporaryDirectory(prefix="jext-uc154-browser-") as directory:
            temp = Path(directory)
            database = temp / "db.sqlite"
            seed_prioritization(database)
            api_port, web_port = port(), port()
            while api_port == web_port:
                web_port = port()
            origin = f"https://127.0.0.1:{web_port}"
            key, cert = temp / "key.pem", temp / "cert.pem"
            subprocess.run(["openssl", "req", "-x509", "-newkey", "rsa:2048", "-nodes", "-days", "1",
                "-subj", "/CN=localhost", "-keyout", str(key), "-out", str(cert)], check=True,
                stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=20)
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
                            page = browser.new_page(ignore_https_errors=True, viewport={"width": 1500, "height": 1000})
                            page.emulate_media(reduced_motion="reduce")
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
                                page.get_by_label("Product", exact=True).click()
                                page.get_by_role("option", name="Product", exact=True).click()
                                page.get_by_role("button", name="Prioritization", exact=True).click()
                                lane = page.get_by_role("button", name="Move Initiative down", exact=True)
                                expect(lane).to_be_enabled()
                                with page.expect_response(lambda response: "/lane-order" in response.url and response.request.method == "POST") as lane_request:
                                    lane.click()
                                self.assertEqual(lane_request.value.status, 200)
                                self.assertIn("/api/workspaces/w/products/p/", lane_request.value.url)
                                self.assertIn("jext_session=", lane_request.value.request.all_headers().get("cookie", ""))
                                self.assertTrue(lane_request.value.request.headers.get("x-csrf-token"))
                                expect(page.get_by_role("button", name="Move Initiative up", exact=True)).to_be_enabled()
                                page.get_by_role("button", name="Actions for Epic", exact=True).click()
                                page.get_by_role("menuitem", name="Move or reprioritize").click()
                                dialog = page.get_by_role("dialog", name="Move or reprioritize")
                                dialog.get_by_label("Destination").click()
                                page.get_by_role("option", name="Second initiative", exact=True).click()
                                dialog.get_by_label("Horizon").click()
                                page.get_by_role("option", name="Next", exact=True).click()
                                pending: list[bool] = []
                                def observe_pending(route):
                                    expect(page.get_by_text("Product changes are pending.", exact=False)).to_be_visible()
                                    with sqlite3.connect(database) as db:
                                        self.assertEqual(db.execute("SELECT initiative_id, horizon FROM epics WHERE id='e'").fetchone(), ("i", "now"))
                                    pending.append(True)
                                    route.continue_()
                                page.route("**/moves", observe_pending, times=1)
                                with page.expect_response(lambda response: response.url.endswith("/moves") and response.request.method == "POST") as move_request:
                                    dialog.get_by_role("button", name="Move to bottom").click()
                                self.assertEqual(pending, [True])
                                self.assertEqual(move_request.value.status, 200)
                                move_body = move_request.value.request.post_data_json
                                assert move_body is not None
                                self.assertIsNone(move_body["beforeObjectId"])
                                destination = page.get_by_role("region", name="Second initiative Next")
                                expect(destination.get_by_role("button", name="Actions for Epic", exact=True)).to_be_visible()
                                expect(page.get_by_text("Product change confirmed.")).to_be_visible()
                                # A card drop on an existing card is an insertion before it.
                                source = page.get_by_role("button", name="E-2 Second epic Now", exact=False)
                                target = destination.get_by_role("button", name="E-3 Third epic Next", exact=False)
                                source.scroll_into_view_if_needed()
                                target.scroll_into_view_if_needed()
                                start, end = source.bounding_box(), target.bounding_box()
                                assert start is not None and end is not None
                                with page.expect_response(lambda response: response.url.endswith("/moves") and response.request.method == "POST") as drag_request:
                                    page.mouse.move(start["x"] + start["width"] / 2, start["y"] + start["height"] / 2)
                                    page.mouse.down()
                                    page.mouse.move(start["x"] + start["width"] / 2 + 12, start["y"] + start["height"] / 2, steps=3)
                                    page.mouse.move(end["x"] + end["width"] / 2, end["y"] + end["height"] / 2, steps=20)
                                    page.mouse.up()
                                self.assertEqual(drag_request.value.status, 200)
                                drag_body = drag_request.value.request.post_data_json
                                assert drag_body is not None
                                self.assertEqual(drag_body["beforeObjectId"], "e3")
                                expect(destination.get_by_role("button", name="Actions for Second epic")).to_be_visible()
                                expect(page.get_by_role("button", name="Move Initiative up", exact=True)).to_be_enabled()
                                with sqlite3.connect(database) as db:
                                    self.assertEqual(db.execute("SELECT id, rank FROM initiatives ORDER BY rank").fetchall(), [("i2", 0), ("i", 1)])
                                    self.assertEqual(db.execute("SELECT id, initiative_id, horizon, rank FROM epics ORDER BY rank").fetchall(),
                                        [("e2", "i2", "next", 0), ("e3", "i2", "next", 1), ("e", "i2", "next", 2)])
                                    # Simulate a concurrent edit without updating the browser's revision.
                                    db.execute("UPDATE initiatives SET revision=revision+1 WHERE id='i'")
                                with page.expect_response(lambda response: "/lane-order" in response.url and response.request.method == "POST") as conflict:
                                    page.get_by_role("button", name="Move Initiative up", exact=True).click()
                                self.assertEqual(conflict.value.status, 409)
                                # The conflict causes an authorized reread before further editing.
                                expect(page.get_by_role("button", name="Move Initiative up", exact=True)).to_be_enabled()
                                with sqlite3.connect(database) as db:
                                    self.assertEqual(db.execute("SELECT id FROM initiatives ORDER BY rank").fetchall(), [("i2",), ("i",)])

                                # Forward a real command, but lose its response after the commit.
                                # The browser must not infer confirmation from the subsequent reread.
                                committed: list[int] = []
                                def lose_response(route):
                                    response = route.fetch()
                                    committed.append(response.status)
                                    route.abort("failed")
                                page.route("**/initiatives/i/lane-order", lose_response)
                                page.get_by_role("button", name="Move Initiative up", exact=True).click()
                                expect(page.get_by_text("Product editing is paused while the hierarchy is stale.", exact=False)).to_be_visible()
                                self.assertEqual(committed, [200])
                                expect(page.get_by_role("button", name="Move Initiative up", exact=True)).to_be_disabled()
                                with sqlite3.connect(database) as db:
                                    self.assertEqual(db.execute("SELECT id FROM initiatives ORDER BY rank").fetchall(), [("i",), ("i2",)])
                                page.get_by_role("button", name="Reload", exact=True).click()
                                expect(page.get_by_text("The earlier Product change remains unconfirmed; the hierarchy has been reloaded.")).to_be_visible()
                                expect(page.get_by_role("button", name="Move Initiative down", exact=True)).to_be_enabled()

                                # The keyboard-accessible alternative also moves Stories without changing their identity.
                                page.get_by_role("button", name="Storyboard", exact=True).nth(1).click()
                                story_actions = page.get_by_role("button", name="Actions for Story", exact=True)
                                story_actions.focus()
                                page.keyboard.press("Enter")
                                page.get_by_role("menuitem", name="Move or reprioritize").press("Enter")
                                dialog = page.get_by_role("dialog", name="Move or reprioritize")
                                dialog.get_by_label("Destination").press("Enter")
                                page.get_by_role("option", name="Second epic", exact=True).press("Enter")
                                dialog.get_by_label("Horizon").press("Enter")
                                page.get_by_role("option", name="Later", exact=True).press("Enter")
                                with page.expect_response(lambda response: response.url.endswith("/moves") and response.request.method == "POST") as story_move:
                                    dialog.get_by_role("button", name="Move to bottom").press("Enter")
                                self.assertEqual(story_move.value.status, 200)
                                story_body = story_move.value.request.post_data_json
                                assert story_body is not None
                                self.assertEqual(story_body["objectIds"], ["s"])
                                with sqlite3.connect(database) as db:
                                    self.assertEqual(db.execute("SELECT epic_id, horizon FROM stories WHERE id='s'").fetchone(), ("e2", "later"))
                                    db.execute("INSERT INTO security_policies VALUES ('policy', 'w', 'workspace', 'w', ?, 0)",
                                        (json.dumps({"deniedFields": [{"action": "initiative_rank", "field": "rank"},
                                            {"action": "product_move_source", "field": "horizon"},
                                            {"action": "product_move_source", "field": "initiativeId"}]}),))

                                # Independent field decisions must be reflected by the controls and choices.
                                page.reload(wait_until="domcontentloaded")
                                page.get_by_role("navigation", name="Workspace navigation").wait_for()
                                page.get_by_label("Workspace", exact=True).click()
                                page.get_by_role("option", name="Workspace", exact=True).click()
                                page.get_by_label("Product", exact=True).click()
                                page.get_by_role("option", name="Product", exact=True).click()
                                page.get_by_role("button", name="Prioritization", exact=True).click()
                                expect(page.get_by_role("button", name="Move Initiative down", exact=True)).to_be_disabled()
                                page.get_by_role("button", name="Actions for Epic", exact=True).click()
                                page.get_by_role("menuitem", name="Move or reprioritize").click()
                                dialog = page.get_by_role("dialog", name="Move or reprioritize")
                                dialog.get_by_label("Destination").click()
                                expect(page.get_by_role("option", name="Initiative", exact=True)).to_have_attribute("aria-disabled", "true")
                                page.keyboard.press("Escape")
                                dialog.get_by_label("Horizon").click()
                                expect(page.get_by_role("option", name="Now", exact=True)).to_have_attribute("aria-disabled", "true")
                                page.keyboard.press("Escape")
                                dialog.get_by_role("button", name="Cancel").click()
                                requests: list[str] = []
                                page.on("request", lambda request: requests.append(request.url) if request.url.endswith("/moves") else None)
                                source = page.get_by_role("button", name="E-1 Epic Next", exact=False)
                                target = page.get_by_role("region", name="Initiative Now", exact=True)
                                source.scroll_into_view_if_needed()
                                target.scroll_into_view_if_needed()
                                start, end = source.bounding_box(), target.bounding_box()
                                assert start is not None and end is not None
                                page.mouse.move(start["x"] + start["width"] / 2, start["y"] + start["height"] / 2)
                                page.mouse.down()
                                page.mouse.move(start["x"] + start["width"] / 2 + 12, start["y"] + start["height"] / 2, steps=3)
                                page.mouse.move(end["x"] + end["width"] / 2, end["y"] + end["height"] * 0.8, steps=20)
                                page.mouse.up()
                                page.wait_for_timeout(300)
                                self.assertEqual(requests, [])
                                with sqlite3.connect(database) as db:
                                    self.assertEqual(db.execute("SELECT initiative_id, horizon FROM epics WHERE id='e'").fetchone(), ("i2", "next"))
                                self.assertEqual(errors, [])
                            except Exception:
                                print("Browser body:", page.locator("body").inner_text()[:5000])
                                print("Browser errors:", errors[-10:])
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
