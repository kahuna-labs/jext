"""UC-150 People inspection through the actual browser, API and SQLite."""
import json
import os
import sqlite3
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

from argon2 import PasswordHasher, Type
from playwright.sync_api import sync_playwright, expect
from test_uc150_people_capacity import capacity_fixture
from test_uc151_people_work_allocation import ROOT, environment
from test_uc151_people_work_allocation_browser import free_port, wait_for_server


class PeopleCapacityBrowserTest(unittest.TestCase):
    def test_people_capacity_inspection(self):
        with tempfile.TemporaryDirectory(prefix='jext-uc150-browser-') as directory:
            temp = Path(directory)
            database = temp / 'workspace.sqlite'
            capacity_fixture(database)
            with sqlite3.connect(database) as db:
                db.execute("UPDATE accounts SET password_hash=? WHERE id IN ('admin', 'member')", (PasswordHasher(type=Type.ID).hash('correct horse battery staple'),))
            api_port, ui_port = free_port(), free_port()
            while api_port == ui_port: ui_port = free_port()
            base = f'https://127.0.0.1:{ui_port}'
            certificate, key = temp / 'cert.pem', temp / 'key.pem'
            subprocess.run(['openssl','req','-x509','-newkey','rsa:2048','-nodes','-keyout',str(key),'-out',str(certificate),'-days','1','-subj','/CN=localhost'], check=True, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=20)
            config = temp / 'vite.config.mjs'
            config.write_text(f'''import fs from 'node:fs';
export default {{ root: {json.dumps(str(ROOT))}, server: {{ host: '127.0.0.1', port: {ui_port}, strictPort: true,
 https: {{ key: fs.readFileSync({json.dumps(str(key))}), cert: fs.readFileSync({json.dumps(str(certificate))}) }},
 proxy: {{ '/api': {{ target: 'http://127.0.0.1:{api_port}', xfwd: true, configure: p => p.on('proxyReq', r => r.setHeader('x-forwarded-proto','https')) }} }} }} }};''')
            env = os.environ.copy()
            env.update(environment(database, base))
            env.update({'PYTHONDONTWRITEBYTECODE':'1','PYTHONWARNINGS':'ignore'})
            processes = []
            with open(temp/'api.log','w+') as api_log, open(temp/'vite.log','w+') as vite_log:
                try:
                    processes.append(subprocess.Popen([sys.executable,'-m','uvicorn','backend.app:create_app','--factory','--host','127.0.0.1','--port',str(api_port),'--proxy-headers','--forwarded-allow-ips','127.0.0.1'],cwd=ROOT,env=env,stdout=api_log,stderr=subprocess.STDOUT))
                    processes.append(subprocess.Popen([str(ROOT/'node_modules/.bin/vite'),'--config',str(config)],cwd=ROOT,env=env,stdout=vite_log,stderr=subprocess.STDOUT))
                    wait_for_server(f'http://127.0.0.1:{api_port}/docs', processes)
                    wait_for_server(base, processes)
                    with sync_playwright() as driver:
                        browser = driver.chromium.launch(headless=True,args=['--no-sandbox','--disable-dev-shm-usage'])
                        try:
                            page = browser.new_page(ignore_https_errors=True)
                            page.set_default_timeout(15000)
                            page.goto(base,wait_until='domcontentloaded')
                            page.locator('input[type=email]').first.fill('admin@example.test')
                            page.locator('input[type=password]').first.fill('correct horse battery staple')
                            page.get_by_role('button',name='Sign in',exact=True).click()
                            page.get_by_label('Workspace',exact=True).click()
                            page.get_by_role('option',name='Workspace',exact=True).click()
                            page.get_by_role('button',name='People',exact=True).click()
                            page.get_by_label('Team',exact=True).click()
                            page.get_by_role('option',name='Team',exact=True).click()
                            page.get_by_label('Start date').fill('2026-11-02')
                            page.get_by_label('End date').fill('2026-11-08')
                            with page.expect_response(lambda r: '/teams/team/scheduled-capacity?' in r.url) as response:
                                page.get_by_role('button',name='Apply interval',exact=True).click()
                            self.assertEqual(response.value.status,200,response.value.text())
                            expect(page.get_by_text('member: 22.4 scheduled hours',exact=True)).to_be_visible()
                            expect(page.get_by_text('Available hours: 36',exact=True)).to_be_visible()
                            expect(page.get_by_text('Secret Project: 14.4 scheduled hours',exact=True)).to_be_visible()
                            page.get_by_label('Presentation').click()
                            page.get_by_role('option',name='Work',exact=True).click()
                            expect(page.get_by_text('Secret Project',exact=True)).to_be_visible()
                            expect(page.get_by_text('member: 14.4 scheduled hours',exact=True)).to_be_visible()
                            with sqlite3.connect(database) as db:
                                self.assertEqual(db.execute("SELECT weekly_rate_value FROM work_allocations WHERE id='allocation'").fetchone(),(8,))
                                db.execute("DELETE FROM workspace_working_day_weights")
                            page.get_by_role('button',name='Retry capacity',exact=True).click()
                            expect(page.get_by_text('Unresolved: dailyDistribution',exact=True)).to_be_visible()
                            expect(page.get_by_text('Scheduled hours: Unavailable',exact=True)).to_be_visible()
                            member = browser.new_page(ignore_https_errors=True)
                            member.set_default_timeout(15000)
                            member.goto(base,wait_until='domcontentloaded')
                            member.locator('input[type=email]').first.fill('member@example.test')
                            member.locator('input[type=password]').first.fill('correct horse battery staple')
                            member.get_by_role('button',name='Sign in',exact=True).click()
                            member.get_by_label('Workspace',exact=True).click()
                            member.get_by_role('option',name='Workspace',exact=True).click()
                            member.get_by_role('button',name='People',exact=True).click()
                            member.get_by_label('Team',exact=True).click()
                            member.get_by_role('option',name='Team',exact=True).click()
                            expect(member.get_by_text('Team choices were denied.')).to_have_count(0)
                            member.close()
                        finally:
                            browser.close()
                finally:
                    for process in reversed(processes): process.terminate()
                    for process in reversed(processes):
                        try: process.wait(timeout=10)
                        except subprocess.TimeoutExpired:
                            process.kill()
                            process.wait(timeout=5)

if __name__ == '__main__': unittest.main()
