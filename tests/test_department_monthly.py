"""Month ledger over sealed synthetic device records; no operational input."""
import hashlib
import json
import shutil
import tempfile
import unittest
from datetime import datetime, timezone
from pathlib import Path
from unittest.mock import patch

from cmms.db import connect, js
from cmms.department import Department
from cmms.service import Error
from tests.department_fixtures import configure
from tests.repair_fixtures import seed, services, body

REPORTER = 'SIM-BAO-CS1'


class MonthlyDepartmentTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.seed_folder = tempfile.TemporaryDirectory()
        with patch('cmms.registry_schema.now',return_value='2026-01-01T00:00:00+00:00'), patch('tests.department_fixtures.now',return_value='2026-01-01T00:00:00+00:00'):
            cls.seed_db, _ = seed(cls.seed_folder.name)
            configure(cls.seed_db)

    @classmethod
    def tearDownClass(cls):
        cls.seed_folder.cleanup()

    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.db = Path(self.temp.name) / 'monthly.sqlite3'
        shutil.copyfile(self.seed_db, self.db)
        self.s, self.r, self.storage, _ = services(self.db)
        self.moment = datetime(2026, 10, 6, 12, tzinfo=timezone.utc)
        self.d = Department(self.r, lambda: self.moment)
        self.did = self.s.assets(REPORTER)[0]['id']
        self.dep = 'DEP-QA-CS1'

    def report(self, month='2026-10', actor=REPORTER, department=None):
        return self.d.month(actor, {'month': month, 'department_id': department or self.dep})

    def row(self, report=None):
        return next(r for r in (report or self.report())['rows'] if r['device_id'] == self.did)

    def cell(self, day, report=None):
        return self.row(report)['cells'][day - 1]

    def p(self, **values):
        return body(device_id=self.did, expected_version=self.d.detail(REPORTER, self.did)['version'], **values)

    def normal(self, at):
        self.moment = at
        with patch('cmms.department.now', return_value=at.isoformat(timespec='seconds')), patch('cmms.db.now', return_value=at.isoformat(timespec='seconds')):
            return self.d.mutate(REPORTER, 'normal', self.p())

    def test_detail_and_month_show_only_authorized_people_without_writes(self):
        from cmms.account_metadata import actor_labels
        self.normal(datetime(2026, 10, 5, 9, tzinfo=timezone.utc))
        self.moment = datetime(2026, 10, 6, 12, tzinfo=timezone.utc)
        with connect(self.db) as c:
            expected = c.execute('SELECT name FROM actors WHERE id=?', (REPORTER,)).fetchone()[0]
            before = '\n'.join(c.iterdump())
        with patch('cmms.account_metadata.actor_labels', wraps=actor_labels) as lookup:
            self.report()  # A whole month should not perform per-cell name lookups.
            lookup.assert_not_called()
            detail = self.d.detail(REPORTER, self.did)
            self.assertEqual(lookup.call_count, 1)
            listed = self.d.list(REPORTER, {'q': detail['data']['asset_code'], 'limit': '1'})
            self.assertEqual(lookup.call_count, 2)
            self.assertEqual(set(lookup.call_args.args[1]), {REPORTER})
            self.assertIn(expected, listed['rows'][0]['observation']['presentation']['actor']['label'])
        self.assertEqual(detail['observation']['actor_id'], REPORTER)
        self.assertIn(expected, detail['observation']['presentation']['actor']['label'])
        self.assertEqual(detail['observation']['presentation'], detail['events'][0]['presentation'])
        filters = {'month': '2026-10', 'department_id': self.dep,
                   'date': '2026-10-05', 'device_id': self.did}
        with patch('cmms.account_metadata.actor_labels', wraps=actor_labels) as lookup:
            cell = self.d.month(REPORTER, filters)['rows'][0]['cells'][0]
            self.assertEqual(lookup.call_count, 1)
        actor = cell['detail']['observation']['presentation']['actor']
        self.assertIn(expected, actor['label'])
        self.assertEqual(actor['source'], 'CURRENT')
        self.assertIn('tên hiện tại', actor['label'])
        with patch('cmms.account_metadata.actor_labels', side_effect=AssertionError('Lookup before scope check')):
            with self.assertRaises(Error): self.d.detail('SIM-BAO-CS2', self.did)
            with self.assertRaises(Error): self.d.month('SIM-BAO-CS2', filters)
        with connect(self.db) as c:
            self.assertEqual('\n'.join(c.iterdump()), before)

    def test_month_lengths_validation_and_future_are_not_statuses(self):
        self.assertEqual(len(self.report('2024-02')['dates']), 29)
        self.assertEqual(len(self.report('2025-02')['dates']), 28)
        self.assertEqual(len(self.report('2026-04')['dates']), 30)
        self.assertEqual(len(self.report()['dates']), 31)
        self.assertEqual(self.cell(7)['code'], '')
        self.assertIsNone(self.cell(7)['group'])
        self.assertFalse(self.cell(7)['viewable'])
        for value in ('2026-00', '2026-13', '0000-01', '2026-2', '2026-01-01', None, 202610):
            with self.subTest(value=value), self.assertRaises(Error):
                self.report(value)

    def test_normal_confirmation_stays_on_its_day_and_today_uses_current_state(self):
        self.normal(datetime(2026, 10, 5, 9, tzinfo=timezone.utc))
        self.moment = datetime(2026, 10, 6, 12, tzinfo=timezone.utc)
        self.assertEqual(self.cell(5)['code'], 'BT')
        self.assertEqual(self.cell(5)['label'], 'Bình thường')
        self.assertEqual(self.cell(6)['code'], 'CC')
        self.normal(self.moment)
        self.assertEqual(self.cell(6)['code'], 'BT')
        self.assertIsNone(self.cell(6)['as_of'])

    def test_day_correction_uses_known_history_not_a_later_mutable_result(self):
        original = self.normal(datetime(2026, 10, 5, 9, tzinfo=timezone.utc))
        self.moment = datetime(2026, 10, 6, 9, tzinfo=timezone.utc)
        at = self.moment.isoformat(timespec='seconds')
        with patch('cmms.department.now', return_value=at), patch('cmms.db.now', return_value=at):
            self.d.mutate(REPORTER, 'correct', self.p(predecessor_id=original['event_id'], reason='Sai GIẢ LẬP', result='void'))
        self.assertEqual(self.cell(5)['code'], 'BT')
        self.assertEqual(self.cell(6)['code'], 'CC')
        self.assertEqual(self.d.detail(REPORTER, self.did, self.cell(5)['as_of'])['group'], 'normal')

    def test_local_calendar_cutoff_uses_configured_timezone(self):
        with connect(self.db) as c:
            policy = json.loads(c.execute("SELECT value FROM registry_meta WHERE key='department_policy'").fetchone()[0])
            policy['timezone'] = 'Asia/Ho_Chi_Minh'
            c.execute("UPDATE registry_meta SET value=? WHERE key='department_policy'", (js(policy),))
        self.normal(datetime(2026, 10, 5, 18, tzinfo=timezone.utc))
        self.moment = datetime(2026, 10, 7, 0, tzinfo=timezone.utc)
        self.assertEqual(self.cell(5)['code'], 'CC')
        self.assertEqual(self.cell(6)['code'], 'BT')
        self.assertEqual(self.cell(6)['as_of'], '2026-10-06T16:59:59.999999+00:00')

    def test_missing_policy_never_invents_normal_or_a_historical_link(self):
        with connect(self.db) as c:
            c.execute("DELETE FROM registry_meta WHERE key='department_policy'")
        report = self.report()
        self.assertIsNone(report['timezone'])
        self.assertTrue(report['policy_blocked_reason'])
        self.assertTrue(all(cell['code'] == 'CX' and not cell['viewable'] for r in report['rows'] for cell in r['cells']))

    def test_current_department_scope_and_revoked_grants_are_checked(self):
        with self.assertRaises(Error) as caught:
            self.report(department='DEP-QA-CS2')
        self.assertEqual(caught.exception.status, 403)
        with connect(self.db) as c:
            c.execute('UPDATE department_grants SET revoked=1 WHERE actor_id=?', (REPORTER,))
        with self.assertRaises(Error) as caught:
            self.report()
        self.assertEqual(caught.exception.status, 403)

    def test_duplicate_names_keep_separate_immutable_device_ids(self):
        rows = self.report()['rows']
        self.assertGreater(len(rows), 1)
        with connect(self.db) as c:
            for row in rows[:2]:
                data = row['data']
                data['device_name'] = 'Tên trùng GIẢ LẬP'
                c.execute('UPDATE registry_devices SET data_json=? WHERE device_id=?', (js(data), row['device_id']))
        matched = [r for r in self.report()['rows'] if r['data']['device_name'] == 'Tên trùng GIẢ LẬP']
        self.assertEqual(len(matched), 2)
        self.assertEqual(len({r['device_id'] for r in matched}), 2)

    def test_ledger_read_keeps_database_bytes_and_audit_unchanged(self):
        before = hashlib.sha256(self.db.read_bytes()).hexdigest()
        self.report()
        self.assertEqual(hashlib.sha256(self.db.read_bytes()).hexdigest(), before)

    def test_repair_cell_links_to_existing_work_order_and_shared_projection(self):
        # Reuse the existing repair fixture flow, including its mandatory gates.
        from tests.test_department import DepartmentTests
        self.moment = datetime.now(timezone.utc)
        result = self.d.mutate(REPORTER, 'report', self.p(description='Sự cố GIẢ LẬP'))
        DepartmentTests.flow(self, result['request_id'], 'start')
        report = self.report(self.moment.strftime('%Y-%m'))
        cell = self.cell(self.moment.day, report)
        self.assertEqual(cell['code'], 'SC')
        self.assertEqual(self.d.detail(REPORTER, self.did)['group'], 'repair')

    def test_union_export_permission_does_not_enable_print_for_another_department(self):
        self.assertTrue(self.report()['can_print'])
        with connect(self.db) as c:
            row=c.execute('SELECT id,permissions_json FROM department_grants WHERE actor_id=?',(REPORTER,)).fetchone()
            permissions=json.loads(row['permissions_json'])
            permissions.remove('department_export')
            c.execute('UPDATE department_grants SET permissions_json=? WHERE id=?',(js(permissions),row['id']))
            c.execute('INSERT INTO department_grants VALUES(?,?,?,?,?,?,0)',('QA-OTHER-EXPORT',REPORTER,'DEP-QA-CS2',js(['read','department_export']),'2000-01-01T00:00:00+00:00',None))
        with connect(self.db) as c:self.assertIn('department_export',self.s.actor(c,REPORTER)['permissions'])
        self.assertFalse(self.report()['can_print'])


    def snapshot(self, at, **changes):
        from cmms.registry_schema import fingerprint
        with connect(self.db) as c:
            row=c.execute('SELECT * FROM registry_devices WHERE device_id=?',(self.did,)).fetchone()
            data={**json.loads(row['data_json']),**changes};revision=row['revision']+1
            c.execute('INSERT INTO registry_versions VALUES(?,?,?,?,?,?,?,?)',(self.did,revision,row['state'],js(data),fingerprint(data),REPORTER,'QA historical scope',at))
            c.execute('UPDATE registry_devices SET data_json=?,revision=?,recorded_at=? WHERE device_id=?',(js(data),revision,at,self.did))

    def day_detail(self, day, **changes):
        return self.d.month(REPORTER,{'month':'2026-10','department_id':self.dep,'device_id':self.did,'date':f'2026-10-{day:02d}',**changes})['rows'][0]['cells'][0]['detail']

    def test_transfer_keeps_old_department_snapshot_without_new_department_data(self):
        self.normal(datetime(2026,10,5,9,tzinfo=timezone.utc))
        old_name=self.row()['data']['device_name']
        self.snapshot('2026-10-06T00:00:00+00:00',using_department_id='DEP-QA-CS2',site='CS2',device_name='QA NEW DEPARTMENT PRIVATE',serial_number='QA NEW SERIAL PRIVATE')
        self.moment=datetime(2026,10,7,12,tzinfo=timezone.utc)
        report=self.report();row=self.row(report)
        self.assertEqual(row['data']['device_name'],old_name)
        self.assertEqual(row['cells'][4]['code'],'BT')
        self.assertFalse(row['cells'][5]['viewable'])
        self.assertNotIn('PRIVATE',json.dumps(report))
        detail=self.day_detail(5)
        self.assertEqual(detail['data']['using_department_id'],self.dep)
        self.assertEqual(detail['allowed_actions'],[])
        self.assertTrue(detail['historical_read_only'])
        with self.assertRaises(Error) as caught:self.day_detail(6)
        self.assertEqual(caught.exception.status,404)
        with self.assertRaises(Error):self.d.detail(REPORTER,self.did)
        incoming=self.row(self.report(actor='SIM-BAO-CS2',department='DEP-QA-CS2'))
        self.assertFalse(incoming['cells'][4]['viewable'])
        self.assertEqual(incoming['cells'][5]['code'],'CC')

    def test_no_history_before_creation_and_invalid_cell_requests(self):
        self.assertEqual(self.report('2025-12')['rows'],[])
        for changes in ({'date':'2026-09-30'},{'date':'2026-10-32'},{'device_id':''},{'device_id':'NO-SUCH-QA-DEVICE'},{'date':'2026-10-07'}):
            with self.subTest(changes=changes),self.assertRaises(Error):self.day_detail(5,**changes)

    def test_later_lifecycle_events_do_not_rewrite_past_day(self):
        from cmms.lifecycle import initialize_trial
        initialize_trial(self.db)
        self.normal(datetime(2026,10,5,9,tzinfo=timezone.utc))
        with connect(self.db) as c:
            for revision,at,technical in [(1,'2026-10-06T09:00:00+00:00','IRREPARABLE'),(2,'2026-10-07T09:00:00+00:00','ACTIVE')]:
                c.execute('INSERT INTO lifecycle_events VALUES(?,?,?,?,?,?)',(self.did,revision,js({'technical':technical,'disposition':'MANAGED'}),REPORTER,'QA ONLY',at))
        self.moment=datetime(2026,10,8,12,tzinfo=timezone.utc)
        self.assertEqual([self.cell(day)['code'] for day in (5,6,7)],['BT','VD','CC'])
        self.assertEqual(self.day_detail(6)['lifecycle']['technical'],'IRREPARABLE')
        self.assertFalse(self.day_detail(5)['lifecycle']['use_authorized'])

    def test_warehouse_exit_and_withdrawal_set_the_monthly_tracking_interval(self):
        from cmms.lifecycle import initialize_trial
        initialize_trial(self.db)
        self.normal(datetime(2026,10,5,9,tzinfo=timezone.utc))
        with connect(self.db) as c:
            for revision,day,disposition in [(1,6,'PENDING'),(2,7,'MANAGED'),(3,8,'PENDING'),(4,9,'DISPOSED')]:
                c.execute('INSERT INTO lifecycle_events VALUES(?,?,?,?,?,?)',
                    (self.did,revision,js({'technical':'ACTIVE','disposition':disposition}),
                     REPORTER,'QA ONLY',f'2026-10-{day:02d}T09:00:00+00:00'))
        self.moment=datetime(2026,10,9,12,tzinfo=timezone.utc)
        cells=self.row()['cells']
        self.assertEqual([c['code'] for c in cells[4:10]],['BT','','CC','','',''])
        self.assertEqual([c['viewable'] for c in cells[4:10]],[True,False,True,False,False,False])
        self.assertEqual(self.day_detail(5)['group'],'normal')
        self.assertEqual(self.day_detail(7)['lifecycle']['disposition'],'MANAGED')
        for day in (6,8,9):
            with self.subTest(day=day),self.assertRaises(Error) as rejected:self.day_detail(day)
            self.assertEqual(rejected.exception.status,404)
        self.moment=datetime(2026,11,3,12,tzinfo=timezone.utc)
        self.assertNotIn(self.did,{row['device_id'] for row in self.report('2026-11')['rows']})
        with connect(self.db) as c:c.execute("DELETE FROM registry_meta WHERE key='department_policy'")
        unknown=self.row(self.report('2026-10'))['cells'][4]
        self.assertEqual((unknown['code'],unknown['viewable']),('CX',False))

    def test_multiple_same_day_events_and_end_of_day_fraction_are_preserved(self):
        first=self.normal(datetime(2026,10,5,9,tzinfo=timezone.utc))
        second=self.normal(datetime(2026,10,5,10,tzinfo=timezone.utc))
        self.moment=datetime(2026,10,6,12,tzinfo=timezone.utc)
        detail=self.day_detail(5)
        self.assertEqual([e['id'] for e in detail['events']],[first['event_id'],second['event_id']])
        self.assertEqual(detail['observation']['id'],second['event_id'])
        with connect(self.db) as c:
            c.execute('INSERT INTO department_events VALUES(?,?,?,?,?,?,?,?,?,?,?)',('QA-LAST-FRACTION',self.did,None,self.dep,REPORTER,'normal','2026-10-05T23:59:59.900000+00:00','2026-10-05T23:59:59.900000+00:00',None,None,js({'result':'normal','effective':True})))
        self.assertEqual(self.day_detail(5)['observation']['id'],'QA-LAST-FRACTION')

    def test_cell_rechecks_expired_grant_and_disabled_account(self):
        self.normal(datetime(2026,10,5,9,tzinfo=timezone.utc));self.moment=datetime(2026,10,6,12,tzinfo=timezone.utc)
        self.day_detail(5)
        with connect(self.db) as c:c.execute("UPDATE department_grants SET valid_to='2001-01-01T00:00:00+00:00' WHERE actor_id=?",(REPORTER,))
        with self.assertRaises(Error) as caught:self.day_detail(5)
        self.assertEqual(caught.exception.status,403)
        with connect(self.db) as c:
            c.execute('UPDATE department_grants SET valid_to=NULL WHERE actor_id=?',(REPORTER,))
            c.execute('UPDATE actors SET active=0 WHERE id=?',(REPORTER,))
        with self.assertRaises(Error):self.report()

    def test_audit_reconstruction_with_preloaded_history_matches_existing_state(self):
        from tests.test_department import DepartmentTests
        self.moment=datetime.now(timezone.utc)
        result=self.d.mutate(REPORTER,'report',self.p(description='QA historical repair'))
        DepartmentTests.flow(self,result['request_id'],'start')
        at=self.moment.replace(hour=23,minute=59,second=59,microsecond=999999).isoformat()
        from cmms.service import decode
        with connect(self.db) as c:
            actor=self.s.actor(c,REPORTER);device=self.r._device(c,actor,self.did);history={}
            for event in c.execute('SELECT * FROM audit WHERE at<=? ORDER BY seq',(at,)):
                item=decode(event);history.setdefault(item['entity_id'],[]).append(item)
            self.assertEqual(self.d.state(c,actor,device,at),self.d.state(c,actor,device,at,audit_history=history))


class MonthlyOperationalScopeTests(unittest.TestCase):
    def test_site_and_department_grants_cannot_be_combined_to_disclose_month(self):
        from tests.operational_fixtures import build,policies,IDS
        with tempfile.TemporaryDirectory(prefix='CMMS_OP_FIXTURE_') as folder:
            f=build(folder,mock=True);policies(f);d=Department(f['registry'])
            query={'month':datetime.now(timezone.utc).strftime('%Y-%m'),'department_id':'QA-DEP'}
            self.assertEqual(len(d.month(IDS['reporter'],query)['rows']),1)
            with connect(f['db']) as c:
                c.execute("UPDATE auth_grant_details SET site='QA-OTHER-SITE' WHERE grant_id='GRANT-reporter'")
                c.execute('INSERT INTO department_grants VALUES(?,?,?,?,?,?,0)',('QA-SECOND',IDS['reporter'],'QA-OTHER-DEP',js(['read','department_export']),'2000-01-01T00:00:00+00:00',None))
                c.execute('INSERT INTO auth_grant_details VALUES(?,?,?,?)',('QA-SECOND','viewer','QA-SITE','QA ONLY'))
            result=d.month(IDS['reporter'],query)
            self.assertEqual(result['rows'],[]);self.assertFalse(result['can_print'])
            with self.assertRaises(Error):d.month(IDS['reporter'],{**query,'date':datetime.now(timezone.utc).date().isoformat(),'device_id':f['device_id']})


if __name__ == '__main__':
    unittest.main()
