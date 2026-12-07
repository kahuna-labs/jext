"""UC-152: real Plan proposal interactions and outcome recovery in Chromium."""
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
from test_uc152_plan_sprint import ROOT, PASSWORD, environment, seed


def free_port() -> int:
    with socket.socket() as listener:
        listener.bind(("127.0.0.1", 0))
        return listener.getsockname()[1]


def ready(port: int, processes: list[subprocess.Popen]) -> None:
    deadline = time.monotonic() + 35
    while time.monotonic() < deadline:
        if any(process.poll() is not None for process in processes):
            raise RuntimeError("A server exited before becoming ready")
        try:
            with socket.create_connection(("127.0.0.1", port), timeout=0.2):
                return
        except OSError:
            time.sleep(0.1)
    raise RuntimeError("Server did not become ready")


class PlanProposalBrowserTest(unittest.TestCase):
    def test_plan_menu_drag_and_uncertain_outcome(self) -> None:
        with tempfile.TemporaryDirectory(prefix="jext-uc152-browser-") as directory:
            temp = Path(directory)
            database = temp / "db.sqlite"
            seed(database)
            api_port, web_port = free_port(), free_port()
            while api_port == web_port:
                web_port = free_port()
            origin = f"https://127.0.0.1:{web_port}"
            key, cert = temp / "key.pem", temp / "cert.pem"
            subprocess.run(["openssl", "req", "-x509", "-newkey", "rsa:2048", "-nodes", "-days", "1",
                            "-subj", "/CN=localhost", "-keyout", str(key), "-out", str(cert)],
                           check=True, timeout=20, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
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
                    with sync_playwright() as driver:
                        browser = driver.chromium.launch(headless=True, args=["--no-sandbox", "--disable-dev-shm-usage", "--disable-gpu", "--single-process", "--no-zygote"])
                        try:
                            page = browser.new_page(ignore_https_errors=True, viewport={"width": 1440, "height": 1000})
                            page.emulate_media(reduced_motion="reduce")
                            page.set_default_timeout(15000)
                            errors: list[str] = []
                            page.on("pageerror", lambda error: errors.append(str(error)))
                            page.goto(origin, wait_until="domcontentloaded", timeout=45000)
                            try:
                                page.get_by_label("Email").first.wait_for()
                            except Exception as exc:
                                log.flush()
                                log.seek(0)
                                self.fail(f"Sign-in did not render: {exc}; page errors: {errors}; "
                                          f"body: {page.locator('body').inner_text()}; server log: {log.read()[-4000:]}")
                            page.get_by_label("Email").first.fill("manager@example.test")
                            page.get_by_label("Password").first.fill(PASSWORD)
                            page.get_by_role("button", name="Sign in", exact=True).click()
                            page.get_by_label("Workspace", exact=True).click()
                            page.get_by_role("option", name="Workspace", exact=True).click()
                            page.get_by_role("button", name="Plan", exact=True).click()
                            rail = page.get_by_role("complementary", name="Available Stories")
                            rail.get_by_role("button", name="Epic", exact=True).click()
                            action = rail.get_by_label("Actions for Checkout")
                            expect(action).to_be_visible()
                            self.assertEqual(rail.get_by_text("Later Story").count(), 0)
                            # An observer-options notification must not cause the shell
                            # and Plan to keep rendering each other indefinitely.
                            observer_events = page.evaluate('''async () => {
                              const { queryClient } = await import('/frontend/queries/QueryClient.ts');
                              const cache = queryClient.getQueryCache();
                              const query = cache.getAll().find(q => q.queryKey[0] === 'plan-work');
                              if (!query) throw new Error('Planning query not established');
                              let events = 0;
                              const stop = cache.subscribe(event => {
                                if (event.type === 'observerOptionsUpdated') events++;
                              });
                              cache.notify({ type: 'observerOptionsUpdated', query });
                              await new Promise(resolve => setTimeout(resolve, 500));
                              stop();
                              return events;
                            }''')
                            self.assertLess(observer_events, 100, f"Repeated observer updates: {observer_events}")
                            # A later invalidation must cancel an obsolete in-flight
                            # Story read before starting its replacement.
                            page.evaluate('''async () => {
                              const { queryClient } = await import('/frontend/queries/QueryClient.ts');
                              window.planClient = queryClient;
                              window.planFetch = window.fetch;
                              window.planHeld = false;
                              window.planAborted = false;
                              let held = false;
                              window.fetch = async (...args) => {
                                const request = args[0];
                                const relevant = request instanceof Request &&
                                  new URL(request.url).pathname.endsWith('/planning/available-work') &&
                                  new URL(request.url).searchParams.get('epicId') === 'e';
                                const response = await window.planFetch(...args);
                                if (!relevant || held) return response;
                                held = true;
                                window.planHeld = true;
                                return await new Promise((resolve, reject) => {
                                  const aborted = () => {
                                    window.planAborted = true;
                                    reject(new DOMException('Superseded', 'AbortError'));
                                  };
                                  if (request.signal.aborted) aborted();
                                  else request.signal.addEventListener('abort', aborted, { once: true });
                                  window.releasePlan = () => resolve(response);
                                });
                              };
                              void queryClient.invalidateQueries({queryKey: ['plan-epic-stories']});
                            }''')
                            page.wait_for_function("window.planHeld === true")
                            page.evaluate("void window.planClient.invalidateQueries({queryKey: ['plan-epic-stories']})")
                            try:
                                page.wait_for_function("window.planAborted === true", timeout=5000)
                            finally:
                                page.evaluate("window.releasePlan?.(); window.fetch = window.planFetch")
                            expect(action).to_be_enabled()
                            page.get_by_role("button", name="First Sprint", exact=True).click()
                            action.click()
                            create = page.get_by_role("menuitem", name="Propose to Project · First Sprint")
                            expect(create).to_be_enabled()
                            with page.expect_response(lambda response: response.request.method == "POST" and
                                                      response.url.endswith("/planning/proposal-commands")) as proposed:
                                create.click()
                            self.assertEqual(proposed.value.status, 200)
                            self.assertIn("jext_session=", proposed.value.request.all_headers().get("cookie", ""))
                            self.assertTrue(proposed.value.request.headers.get("x-csrf-token"))
                            command = proposed.value.request.post_data_json
                            self.assertEqual((command["scope"]["actorId"], command["scope"]["workspaceId"]), ("manager", "w"))
                            expect(rail.get_by_text("Proposed: Project pr, Sprint sp1", exact=False)).to_be_visible(timeout=15000)
                            expect(page.get_by_text("Provisional proposal points: 5", exact=False)).to_be_visible()
                            action.click()
                            move = page.get_by_role("menuitem", name="Propose to Project · Second Sprint")
                            expect(move).to_be_enabled()
                            move.click()
                            expect(rail.get_by_text("Proposed: Project pr, Sprint sp2", exact=False)).to_be_visible()
                            expect(page.get_by_text("Provisional proposal points: 0", exact=False)).to_be_visible()
                            # Commit the real command but drop its response to model an uncertain network outcome.
                            captured: list[tuple[str, str]] = []
                            def lose_response(route):
                                request = route.request
                                if request.method == "POST" and "/planning/proposal-commands" in request.url:
                                    captured.append((request.headers.get("idempotency-key", ""), request.post_data or ""))
                                    response = route.fetch()
                                    self.assertEqual(response.status, 200)
                                    route.abort("failed")
                                else:
                                    route.continue_()
                            page.route("**/planning/proposal-commands", lose_response)
                            action.click()
                            page.get_by_role("menuitem", name="Propose to Project · First Sprint").click()
                            expect(rail.get_by_text("Proposal outcome uncertain", exact=True)).to_be_visible()
                            action.click()
                            expect(page.get_by_role("menuitem", name="Propose to Project · Second Sprint")).to_be_disabled()
                            page.keyboard.press("Escape")
                            page.unroute("**/planning/proposal-commands", lose_response)
                            rail.get_by_role("button", name="Retry proposal outcome").click()
                            expect(rail.get_by_text("Proposal outcome uncertain", exact=True)).to_have_count(0)
                            expect(rail.get_by_text("Proposed: Project pr, Sprint sp1", exact=False)).to_be_visible()
                            self.assertEqual(len(captured), 1)
                            self.assertTrue(captured[0][0])
                            with sqlite3.connect(database) as db:
                                self.assertEqual(db.execute("SELECT story_id, sprint_id FROM story_proposals").fetchall(), [("s", "sp1")])
                                self.assertEqual(db.execute("SELECT count(*) FROM sprint_stories").fetchone()[0], 0)
                                self.assertEqual(db.execute("SELECT product_id, epic_id FROM stories WHERE id='s'").fetchone(), ("p", "e"))
                            # The Proposed Backlog drop removes the proposal rather than targeting the selected Sprint.
                            handle = rail.get_by_label("Drag Checkout", exact=True)
                            expect(handle).to_be_enabled()
                            source_box = handle.bounding_box()
                            target_box = rail.get_by_text("Proposed Backlog", exact=True).bounding_box()
                            assert source_box is not None
                            assert target_box is not None
                            sx, sy = source_box["x"] + source_box["width"] / 2, source_box["y"] + source_box["height"] / 2
                            tx, ty = target_box["x"] + target_box["width"] / 2, target_box["y"] + target_box["height"] / 2
                            page.mouse.move(sx, sy)
                            page.mouse.down()
                            page.mouse.move(sx, sy - 10, steps=4)
                            page.mouse.move(tx, ty, steps=20)
                            expect(rail.get_by_text("Proposal target available", exact=True)).to_be_visible()
                            page.mouse.up()
                            expect(rail.get_by_text("Proposed: Project pr, Sprint sp1", exact=False)).to_have_count(0)
                            with sqlite3.connect(database) as db:
                                self.assertEqual(db.execute("SELECT count(*) FROM story_proposals").fetchone()[0], 0)
                            self.assertEqual(errors, [])
                        finally:
                            browser.close()
                finally:
                    for process in reversed(processes):
                        process.terminate()
                    for process in reversed(processes):
                        try:
                            process.wait(timeout=8)
                        except subprocess.TimeoutExpired:
                            process.kill()
                            process.wait(timeout=5)


if __name__ == "__main__":
    unittest.main()
