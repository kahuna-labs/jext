"""UC-150 protected capacity inspection against the real application and SQLite."""
import json
import os
import sqlite3
import tempfile
import unittest
from pathlib import Path

from fastapi.testclient import TestClient
from backend.app import create_app
from test_uc151_people_work_allocation import BASE, environment, seed_database

INTERVAL = 'startDate=2026-11-02&endDate=2026-11-08'


def capacity_fixture(path):
    seed_database(path)
    with sqlite3.connect(path) as db:
        db.execute("UPDATE workspace_memberships SET active=0 WHERE account_id='inactive'")
        db.execute("INSERT INTO workspace_working_day_weights VALUES ('ws',1,1,1,1,1,0,0)")
        db.execute("INSERT INTO projects VALUES ('project2','ws','product','P2','Secret Project',0)")
        db.execute("INSERT INTO project_team_associations VALUES ('project2','ws','team')")
        db.execute("UPDATE team_project_allocation_defaults SET percentage=60 WHERE team_id='team'")
        db.execute("INSERT INTO team_project_allocation_defaults VALUES ('team','project2',40,'2026-01-01',NULL,0)")
        db.execute("INSERT INTO member_availability_periods VALUES ('leave','ws','member','2026-11-02','2026-11-02',50,0)")
        db.execute("INSERT INTO work_allocations VALUES ('allocation','ws','member','project','2026-11-02','2026-11-08','hours_per_week',8,NULL,NULL,NULL,0)")


class PeopleCapacityTest(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory(prefix='jext-uc150-')
        self.addCleanup(temp.cleanup)
        self.database = Path(temp.name) / 'workspace.sqlite'
        capacity_fixture(self.database)
        settings = environment(self.database, 'https://testserver')
        old = {key: os.environ.get(key) for key in settings}
        os.environ.update(settings)
        def restore():
            for key, value in old.items():
                if value is None: os.environ.pop(key, None)
                else: os.environ[key] = value
        self.addCleanup(restore)
        self.client = TestClient(create_app(), base_url='https://testserver', raise_server_exceptions=False)
        self.client.__enter__()
        self.addCleanup(self.client.__exit__, None, None, None)
        self.client.cookies.set('jext_session', 'token-admin')

    def get(self):
        response = self.client.get(f'{BASE}/scheduled-capacity?{INTERVAL}')
        self.assertEqual(response.status_code, 200, response.text)
        return response.json()

    def test_capacity_authorization_and_unresolved_inputs(self):
        data = self.get()
        self.assertEqual((data['actorId'], data['teamId'], data['interval']), ('admin', 'team', {'startDate':'2026-11-02','endDate':'2026-11-08'}))
        self.assertEqual(data['unresolvedInputs'], [])
        self.assertAlmostEqual(data['scheduledHours'], 62.4)
        member = next(m for m in data['members'] if m['accountId'] == 'member')
        self.assertEqual(member['availableHours'], 36)
        self.assertAlmostEqual(member['scheduledHours'], 22.4)
        self.assertEqual({p['projectId']: p['scheduledHours'] for p in member['projectHours']}, {'project': 8, 'project2': 14.4})
        self.assertEqual(member['allocations'][0]['weeklyRateValue'], 8)
        self.assertEqual(member['availabilityOverrides'][0]['percentage'], 50)
        with sqlite3.connect(self.database) as db:
            db.execute("INSERT INTO security_policies VALUES ('hide-name','ws','project','project2',?,0)", (json.dumps({'deniedFields':[{'action':'project_read','field':'name'}]}),))
        hidden = self.get()
        self.assertNotIn('Secret Project', json.dumps(hidden))
        self.assertNotIn('name', next(p for p in next(m for m in hidden['members'] if m['accountId']=='member')['projectHours'] if p['projectId']=='project2'))
        with sqlite3.connect(self.database) as db:
            db.execute("DELETE FROM security_policies WHERE id='hide-name'")
            db.execute("INSERT INTO security_policies VALUES ('hide-project','ws','project','project2',?,0)", (json.dumps({'deniedCapabilities':['project_read']}),))
        restricted = self.get()
        self.assertNotIn('project2', json.dumps(restricted))
        self.assertIsNone(restricted['scheduledHours'])
        self.assertEqual(next(m for m in restricted['members'] if m['accountId']=='member')['availableHours'], 36)
        with sqlite3.connect(self.database) as db:
            db.execute("DELETE FROM security_policies WHERE id='hide-project'")
            db.execute("DELETE FROM workspace_working_day_weights")
        missing = self.get()
        self.assertIn('dailyDistribution', missing['unresolvedInputs'])
        self.assertIsNone(missing['scheduledHours'])
        self.assertIsNone(next(m for m in missing['members'] if m['accountId']=='member')['availableHours'])
        with sqlite3.connect(self.database) as db:
            db.execute("INSERT INTO security_policies VALUES ('deny-capacity','ws','team','team',?,0)", (json.dumps({'deniedCapabilities':['capacity_read']}),))
        self.assertEqual(self.client.get(f'{BASE}/scheduled-capacity?{INTERVAL}').status_code, 403)

    def test_team_choices_for_capacity_readers_do_not_require_administration(self):
        self.client.cookies.set('jext_session', 'token-member')
        path = '/api/workspaces/ws/people/team-choices'
        result = self.client.get(path)
        self.assertEqual(result.status_code, 200, result.text)
        self.assertEqual((result.json()['actorId'], result.json()['sessionId'], result.json()['workspaceId']),
                         ('member', 'session-member', 'ws'))
        self.assertEqual(result.json()['teams'], [{'id': 'team', 'name': 'Team', 'revision': 0}])
        self.assertEqual(self.client.get('/api/workspaces/ws/administration/choices?resourceType=team').status_code, 403)
        self.assertEqual(self.client.get(path + '?unexpected=1').status_code, 422)
        with sqlite3.connect(self.database) as db:
            original = db.execute("SELECT capability_ids FROM roles WHERE id='role-member'").fetchone()[0]
            capabilities = json.loads(original)
            db.execute("UPDATE roles SET capability_ids=? WHERE id='role-member'",
                       (json.dumps([value for value in capabilities if value != 'team_read']),))
        denied_team = self.client.get(path)
        self.assertEqual(denied_team.status_code, 200, denied_team.text)
        self.assertEqual(denied_team.json()['teams'], [])
        with sqlite3.connect(self.database) as db:
            db.execute("UPDATE roles SET capability_ids=? WHERE id='role-member'",
                       (json.dumps([value for value in capabilities if value != 'capacity_read']),))
        denied_capacity = self.client.get(path)
        self.assertEqual(denied_capacity.status_code, 200, denied_capacity.text)
        self.assertEqual(denied_capacity.json()['teams'], [])

if __name__ == '__main__': unittest.main()
