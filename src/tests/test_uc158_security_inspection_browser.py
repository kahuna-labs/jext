"""Exercise UC-158 in Chromium against the actual app and protected routes."""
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

from playwright.sync_api import expect, sync_playwright
import test_uc158_security_inspection as fixture_module

ROOT = fixture_module.ROOT


def free_port() -> int:
    with socket.socket() as listener:
        listener.bind(("127.0.0.1", 0))
        return listener.getsockname()[1]


def await_port(port: int, process: subprocess.Popen) -> None:
    until = time.monotonic() + 30
    while time.monotonic() < until:
        if process.poll() is not None:
            raise RuntimeError(f"Server exited with {process.returncode}")
        try:
            with socket.create_connection(("127.0.0.1", port), timeout=0.2):
                return
        except OSError:
            time.sleep(0.1)
    raise RuntimeError("Server did not start")


class SecurityInspectionBrowserTest(unittest.TestCase):
    def test_inspection_simulation_and_obsolete_response(self) -> None:
        fixture = fixture_module.SecurityInspectionTest("test_inspection_simulation_and_current_security_facts")
        fixture.setUp()
        self.addCleanup(fixture.doCleanups)
        workdir = Path(fixture.temp.name)
        key, cert = workdir / "key.pem", workdir / "cert.pem"
        subprocess.run(["openssl", "req", "-x509", "-newkey", "rsa:2048", "-nodes", "-days", "1",
                        "-subj", "/CN=localhost", "-keyout", str(key), "-out", str(cert)],
                       check=True, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=20)
        api_port, web_port = free_port(), free_port()
        origin = f"https://127.0.0.1:{web_port}"
        env = dict(os.environ, JEXT_TRUSTED_ORIGINS=origin, UC158_KEY=str(key), UC158_CERT=str(cert),
                   UC158_API_PORT=str(api_port), PYTHONWARNINGS="ignore")
        config = workdir / "vite.config.mjs"
        config.write_text("""import { readFileSync } from 'node:fs';
export default { server: { https: { key: readFileSync(process.env.UC158_KEY), cert: readFileSync(process.env.UC158_CERT) },
  proxy: { '/api': { target: `http://127.0.0.1:${process.env.UC158_API_PORT}`,
    headers: { 'X-Forwarded-Proto': 'https' } } } } };
""")
        logs = (workdir / "servers.log").open("wb")
        self.addCleanup(logs.close)
        processes: list[subprocess.Popen] = []

        def stop() -> None:
            for process in reversed(processes):
                if process.poll() is None:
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
            browser = playwright.chromium.launch(headless=True, args=["--no-sandbox"])
            try:
                page = browser.new_page(ignore_https_errors=True, viewport={"width": 1400, "height": 900})
                page.set_default_timeout(12000)
                page.on("pageerror", lambda error: errors.append(str(error)))
                try:
                    page.goto(origin, wait_until="domcontentloaded")
                    page.get_by_label("Email").first.fill("admin@example.test")
                    page.locator('input[autocomplete="current-password"]').fill(fixture_module.PASSWORD)
                    page.get_by_role("button", name="Sign in", exact=True).click()
                    page.get_by_label("Workspace", exact=True).click()
                    page.get_by_role("option", name="Workspace", exact=True).click()
                    page.get_by_role("button", name="Administration", exact=True).click()
                    page.get_by_role("tab", name="Roles and policies").click()
                    panel = page.get_by_role("region", name="Inspect access")
                    panel.get_by_label("Principal", exact=True).click()
                    page.get_by_role("option", name="target (target)").click()
                    panel.get_by_label("Resource", exact=True).click()
                    page.get_by_role("option", name="workspace: Workspace (w)").click()
                    panel.get_by_label("Action", exact=True).click()
                    page.get_by_role("option", name="workspace_discover", exact=True).click()
                    with page.expect_response(lambda response: response.request.method == "POST" and
                                              response.url.endswith("/api/workspaces/w/security/inspections")) as inspection:
                        panel.get_by_role("button", name="Inspect", exact=True).click()
                    self.assertEqual(inspection.value.status, 200)
                    self.assertIn("jext_session=", inspection.value.request.all_headers().get("cookie", ""))
                    self.assertTrue(inspection.value.request.headers.get("x-csrf-token"))
                    self.assertEqual(inspection.value.request.post_data_json["selection"]["principalId"], "target")
                    panel.get_by_text("Decision: allowed", exact=True).wait_for()
                    panel.get_by_text("Origins: []", exact=True).wait_for()
                    panel.get_by_text("Restrictions: None disclosed", exact=True).wait_for()
                    # A policy invalidation can supersede an in-flight candidate
                    # read. The newer read must not be suppressed by the old one.
                    page.evaluate('''async () => {
                      const { queryClient } = await import('/frontend/queries/QueryClient.ts');
                      const query = queryClient.getQueryCache().getAll().find(q =>
                        q.queryKey[0] === 'security-inspection' && q.queryKey[1] === 'candidates' &&
                        q.getObserversCount() > 0);
                      if (!query) throw new Error('Inspection candidates not established');
                      window.inspectionClient = queryClient;
                      window.inspectionKey = query.queryKey;
                      window.inspectionFetch = window.fetch;
                      window.inspectionRequests = 0;
                      window.inspectionHeld = false;
                      window.fetch = async (...args) => {
                        const request = args[0];
                        const relevant = request instanceof Request &&
                          new URL(request.url).pathname.endsWith('/security/inspection-candidates');
                        if (relevant) window.inspectionRequests++;
                        const response = await window.inspectionFetch(...args);
                        if (!relevant || window.inspectionRequests !== 1) return response;
                        window.inspectionHeld = true;
                        return await new Promise((resolve, reject) => {
                          const abort = () => reject(new DOMException('Superseded', 'AbortError'));
                          if (request.signal.aborted) abort();
                          else request.signal.addEventListener('abort', abort, { once: true });
                          window.releaseInspection = () => resolve(response);
                        });
                      };
                      void queryClient.invalidateQueries({queryKey: query.queryKey, exact: true});
                    }''')
                    page.wait_for_function("window.inspectionHeld === true")
                    page.evaluate("void window.inspectionClient.invalidateQueries({queryKey: window.inspectionKey, exact: true})")
                    try:
                        page.wait_for_function("window.inspectionRequests >= 2", timeout=5000)
                        expect(panel.get_by_label("Principal", exact=True)).to_be_visible(timeout=15000)
                    finally:
                        page.evaluate("window.releaseInspection?.(); window.fetch = window.inspectionFetch")
                    panel.get_by_label("Mode", exact=True).click()
                    page.get_by_role("option", name="Simulate", exact=True).click()
                    self.assertEqual(panel.get_by_text("Decision: allowed", exact=True).count(), 0)
                    panel.get_by_label("Principal", exact=True).click()
                    page.get_by_role("option", name="target (target)").click()
                    panel.get_by_label("Resource", exact=True).click()
                    page.get_by_role("option", name="workspace: Workspace (w)").click()
                    panel.get_by_label("Action", exact=True).click()
                    page.get_by_role("option", name="workspace_discover", exact=True).click()
                    panel.get_by_role("button", name="Simulate", exact=True).click()
                    panel.get_by_text("Decision: allowed", exact=True).wait_for()

                    # Delay a real response while selecting and submitting a new principal.
                    with sqlite3.connect(fixture.database) as db:
                        db.execute("UPDATE roles SET capability_ids = '[\"project_read\"]' WHERE id = 'target_role'")
                    page.evaluate("""() => {
                        const original = window.fetch;
                        let held = false;
                        window.uc158Seen = false;
                        window.uc158Gate = new Promise(resolve => { window.uc158Release = resolve; });
                        window.fetch = async (...args) => {
                            const response = await original(...args);
                            const url = args[0] instanceof Request ? args[0].url : String(args[0]);
                            if (!held && url.includes('/security/inspections')) {
                                held = true;
                                window.uc158HeldDecision = (await response.clone().json()).decision;
                                window.uc158Seen = true;
                                await window.uc158Gate;
                                window.uc158Released = true;
                            }
                            return response;
                        };
                    }""")
                    panel.get_by_role("button", name="Simulate", exact=True).click()
                    page.wait_for_function("window.uc158Seen === true")
                    self.assertEqual(page.evaluate("window.uc158HeldDecision"), "denied")
                    self.assertTrue(panel.get_by_role("button", name="Simulate", exact=True).is_disabled())
                    panel.get_by_label("Principal", exact=True).click()
                    page.get_by_role("option", name="admin (admin)").click()
                    panel.get_by_role("button", name="Simulate", exact=True).click()
                    panel.get_by_text("Decision: allowed", exact=True).wait_for()
                    page.evaluate("window.uc158Release()")
                    page.wait_for_function("window.uc158Released === true")
                    self.assertEqual(panel.get_by_text("Decision: denied", exact=True).count(), 0)
                    self.assertEqual(panel.get_by_text("Decision: allowed", exact=True).count(), 1)

                    # A Project Administrator with separately granted workspace
                    # discovery can use the Project-scoped inspection controls.
                    with sqlite3.connect(fixture.database) as db:
                        db.execute("UPDATE role_bindings SET scope_kind='workspace', scope_id='w' WHERE role_id='project_role'")
                        db.execute("UPDATE roles SET capability_ids = ? WHERE id = 'project_role'",
                                   (json.dumps([cap for cap in fixture_module.SECURITY_CAPS
                                    if cap != "workspace_account_read"] + ["project_read", "task_recipient_account_read"]),))
                    project_page = browser.new_page(ignore_https_errors=True, viewport={"width": 1400, "height": 900})
                    project_page.set_default_timeout(12000)
                    project_page.goto(origin, wait_until="domcontentloaded")
                    project_page.get_by_label("Email").first.fill("project_admin@example.test")
                    project_page.locator('input[autocomplete="current-password"]').fill(fixture_module.PASSWORD)
                    project_page.get_by_role("button", name="Sign in", exact=True).click()
                    project_page.get_by_label("Workspace", exact=True).click()
                    project_page.get_by_role("option", name="Workspace", exact=True).click()
                    project_page.get_by_label("Project", exact=True).click()
                    project_page.get_by_role("option", name="Project", exact=True).click()
                    project_page.get_by_role("button", name="Administration", exact=True).click()
                    project_page.get_by_role("tab", name="Roles and policies").click()
                    scoped = project_page.get_by_role("region", name="Inspect access")
                    scoped.get_by_label("Principal", exact=True).click()
                    self.assertEqual(project_page.get_by_role("option", name="outsider (outsider)").count(), 0)
                    project_page.get_by_role("option", name="target (target)").click()
                    scoped.get_by_label("Resource", exact=True).click()
                    project_page.get_by_role("option", name="project: Project (project)").click()
                    scoped.get_by_label("Action", exact=True).click()
                    project_page.get_by_role("option", name="project_read", exact=True).click()
                    scoped.get_by_role("button", name="Inspect", exact=True).click()
                    scoped.get_by_text("Decision: allowed", exact=True).wait_for()
                    project_page.close()
                    self.assertEqual(errors, [])
                except Exception:
                    print("Browser body:", page.locator("body").inner_text()[:6000])
                    print("Browser errors:", errors[-10:])
                    raise
            finally:
                browser.close()


if __name__ == "__main__":
    unittest.main()
