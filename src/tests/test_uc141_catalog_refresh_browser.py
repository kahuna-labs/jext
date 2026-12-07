"""Overlapping security refreshes must reconcile the newest authorized catalog."""

import json
import os
from pathlib import Path
import sqlite3
import subprocess
import sys
import tempfile
import unittest

from playwright.sync_api import expect, sync_playwright
from test_uc141_role_administration import ROOT, PASSWORD, environment, seed
from test_uc141_role_administration_browser import free_port, ready


class SecurityCatalogRefreshBrowserTest(unittest.TestCase):
    def test_overlapping_refreshes_show_the_newest_confirmed_catalog(self):
        with tempfile.TemporaryDirectory(prefix="jext-uc141-refresh-") as directory:
            temp = Path(directory)
            database = temp / "workspace.sqlite"
            seed(database)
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
            processes = []
            with (temp / "server.log").open("w+") as log:
                try:
                    processes.append(subprocess.Popen([sys.executable, "-m", "uvicorn", "backend.app:create_app", "--factory",
                        "--host", "127.0.0.1", "--port", str(api_port), "--proxy-headers", "--forwarded-allow-ips", "127.0.0.1"],
                        cwd=ROOT, env=env, stdout=log, stderr=subprocess.STDOUT))
                    processes.append(subprocess.Popen([str(ROOT / "node_modules/.bin/vite"), "--config", str(config)],
                        cwd=ROOT, env=env, stdout=log, stderr=subprocess.STDOUT))
                    for port, process in zip((api_port, web_port), processes, strict=True):
                        ready(port, process)
                    with sync_playwright() as driver:
                        browser = driver.chromium.launch(headless=True, args=["--no-sandbox"])
                        try:
                            page = browser.new_page(ignore_https_errors=True, viewport={"width": 1400, "height": 900})
                            page.set_default_timeout(15000)
                            page.goto(origin, wait_until="domcontentloaded")
                            page.get_by_label("Email").first.fill("admin@example.test")
                            page.locator('input[autocomplete="current-password"]').fill(PASSWORD)
                            page.get_by_role("button", name="Sign in", exact=True).click()
                            page.get_by_label("Workspace", exact=True).click()
                            page.get_by_role("option", name="Workspace", exact=True).click()
                            page.get_by_role("button", name="Administration", exact=True).click()
                            page.get_by_role("tab", name="Roles and policies").click()
                            region = page.get_by_role("region", name="Roles and policies")
                            region.get_by_text("Current catalog", exact=True).wait_for()
                            page.evaluate('''async () => {
                              const { queryClient } = await import('/frontend/queries/QueryClient.ts');
                              window.catalogClient = queryClient;
                              window.catalogRequests = 0;
                              const original = window.fetch;
                              window.fetch = async (...args) => {
                                const request = args[0];
                                const relevant = request instanceof Request && request.method === 'GET' &&
                                  new URL(request.url).pathname.endsWith('/security/choices');
                                if (relevant) window.catalogRequests++;
                                const response = await original(...args);
                                if (relevant && window.catalogRequests === 1) {
                                  window.catalogHeld = true;
                                  await new Promise(resolve => { window.releaseCatalog = resolve; });
                                }
                                return response;
                              };
                              window.restoreCatalogFetch = () => { window.fetch = original; };
                              void queryClient.invalidateQueries({queryKey: ['administration-roles-and-policies', 'choices']});
                            }''')
                            page.wait_for_function("window.catalogHeld === true")
                            with sqlite3.connect(database) as db:
                                db.execute("UPDATE roles SET name='Updated administrator', revision=revision+1 WHERE id='admin_role'")
                            page.evaluate("void window.catalogClient.invalidateQueries({queryKey: ['administration-roles-and-policies', 'choices']})")
                            try:
                                page.wait_for_function("window.catalogRequests >= 2", timeout=8000)
                                expect(region.get_by_text("Updated administrator", exact=False).first).to_be_visible(timeout=15000)
                            finally:
                                page.evaluate("window.releaseCatalog(); window.restoreCatalogFetch()")
                            expect(region.get_by_text("Updated administrator", exact=False).first).to_be_visible()
                            expect(region.get_by_text("Security choices could not be loaded. Configuration actions are unavailable.")).to_have_count(0)
                            expect(region.get_by_label("Capabilities", exact=True)).to_be_enabled()
                        finally:
                            browser.close()
                finally:
                    for process in reversed(processes):
                        process.terminate()
                    for process in reversed(processes):
                        try:
                            process.wait(timeout=10)
                        except subprocess.TimeoutExpired:
                            process.kill()
                            process.wait(timeout=5)


if __name__ == "__main__":
    unittest.main()
