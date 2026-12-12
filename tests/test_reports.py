"""Management report semantics and authorization on disposable synthetic data."""
import json
import shutil
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest.mock import patch

from cmms.db import audit, connect, js
from cmms.registry import Registry
from cmms.reports import Reports, TITLES
from cmms.service import Error
from cmms.storage import Storage, StorageConfig
from tests.dashboard_fixtures import seed
from tests.operational_fixtures import IDS
from tests.repair_fixtures import FixtureScanner


class ReportsTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.base = tempfile.TemporaryDirectory(prefix='CMMS_OP_FIXTURE_REPORT_SEED_')
        cls.addClassCleanup(cls.base.cleanup)
        cls.f = seed(Path(cls.base.name), 24)

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(prefix='CMMS_OP_FIXTURE_REPORT_TEST_')
        self.addCleanup(self.tmp.cleanup)
        shutil.copytree(self.base.name, self.tmp.name, dirs_exist_ok=True)
        self.db = Path(self.tmp.name) / 'cmms.sqlite3'
        self.r = Registry(self.db, Storage(self.db, StorageConfig(tenant='clean-candidate'), FixtureScanner()))
        self.admin = self.f['admin']
        self.instant = self.f['instant']
        self.today = (self.instant + timedelta(hours=7)).date()
        self.reports = Reports(self.r, lambda: self.instant)
        self.period = {'from': (self.today - timedelta(days=14)).isoformat(),
                       'to': (self.today + timedelta(days=30)).isoformat()}

    def read(self, report='utilization', actor=None, export=False, **filters):
        return self.reports.read(actor or self.admin, {**self.period, 'report': report, **filters}, export=export)

    @staticmethod
    def metrics(result):
        return {m['id']: m['value'] for m in result['metrics']}

    @staticmethod
    def insert(c, table, row):
        c.execute('INSERT INTO ' + table + '(' + ','.join(row) + ') VALUES(' +
                  ','.join('?' for _ in row) + ')', list(row.values()))

    def request(self, rid, at, **changes):
        with connect(self.db) as c:
            row = dict(c.execute("SELECT * FROM requests WHERE id='QA-REQ-SECOND'").fetchone())
            self.insert(c, 'requests', {**row, 'id': rid, 'created_at': at, **changes})

    def event(self, eid, rid, did=None, **changes):
        with connect(self.db) as c:
            row = dict(c.execute("SELECT * FROM department_events WHERE request_id='QA-PRELIM' LIMIT 1").fetchone())
            self.insert(c, 'department_events', {**row, 'id': eid, 'request_id': rid, 'device_id': did, **changes})

    def maintenance(self, record_id, **changes):
        with connect(self.db) as c:
            source = dict(c.execute('SELECT * FROM maintenance_revisions ORDER BY rowid LIMIT 1').fetchone())
            latest = c.execute('SELECT MAX(revision) FROM maintenance_revisions WHERE record_id=?', (record_id,)).fetchone()[0]
            p = {**json.loads(source['payload_json']), **changes}
            self.insert(c, 'maintenance_revisions', {**source, 'record_id': record_id,
                        'revision': (latest or 0) + 1, 'payload_json': js(p)})

    def confirmed_plan(self, record_id, due, *, completed=None, verified=False, **changes):
        with connect(self.db) as c:
            at = c.execute('SELECT at FROM maintenance_revisions ORDER BY rowid LIMIT 1').fetchone()[0]
        source = 'Synthetic confirmed plan: ' + record_id
        values = {'due_on': due, 'status': 'COMPLETED' if completed else 'PLANNED',
                  'completed_on': completed, 'started_on': None,
                  'schedule_confirmed': True, 'schedule_source': source,
                  'schedule_confirmation': {'actor_id': IDS['dispatcher'], 'at': at, 'source_ref': source},
                  'work_done': 'Synthetic work only' if completed else None,
                  'after_result': 'Synthetic result only' if completed else None,
                  'check': {'actor_id': IDS['inspector'], 'at': at, 'result': 'PASSED',
                            'notes': 'Synthetic independent check only'} if verified else None,
                  **changes}
        self.maintenance(record_id, **values)
        return values

    def form(self, fid, stage, revision, payload, wo_id='QA-WO-1', predecessor=None):
        with connect(self.db) as c:
            order = c.execute('SELECT * FROM work_orders WHERE id=?', (wo_id,)).fetchone()
            audit(c, self.admin, 'QA_REPORT_FORM', fid, after={'synthetic': True})
            seq = c.execute('SELECT MAX(seq) FROM audit').fetchone()[0]
            c.execute('INSERT INTO repair_forms VALUES(?,?,?,?,?,?,?,?,?,?,?)',
                      (fid, order['request_id'], wo_id, stage, revision, self.admin,
                       self.instant.isoformat(), js(payload), seq, predecessor,
                       'Synthetic correction' if predecessor else None))

    def ready_timing(self, started=None, completed=None):
        start = started if started is not None else (self.instant - timedelta(hours=2)).isoformat()
        end = completed if completed is not None else (self.instant - timedelta(hours=1)).isoformat()
        self.form('QA-START', 'start', 0, {'started_at': start})
        self.form('QA-FINISH', 'finish', 1, {'completed_at': end, 'work_done': 'Công việc QA', 'result': 'Đã ghi QA'})
        with connect(self.db) as c:
            c.execute("UPDATE work_orders SET status='CHO_BAN_GIAO',repair_revision=1,started_at=? WHERE id='QA-WO-1'", (start,))

    def test_seven_flat_dtos_are_read_only_and_do_not_expose_finance_or_raw_records(self):
        with connect(self.db) as c:
            before = list(c.iterdump())
        for report in TITLES:
            with self.subTest(report=report):
                result = self.read(report)
                self.assertEqual(result['report'], report)
                self.assertEqual(result['report_code'], 'BC' + str(list(TITLES).index(report) + 1).zfill(2))
                self.assertEqual(result['timezone'], 'Asia/Ho_Chi_Minh')
                self.assertEqual(result['period'], self.period)
                self.assertTrue(result['basis'])
                self.assertTrue(result['generated_at'])
                self.assertEqual(result['report_version'], '1.1')
                self.assertEqual(result['total'], len(result['rows']))
                for row in result['rows']:
                    self.assertTrue(row.get('source_ref'))
                    self.assertTrue(all(v is None or isinstance(v, (str, int, float, bool)) for v in row.values()))
                serialized = js(result)
                for forbidden in ('cost_amount', 'cost_currency', 'payload_json', 'raw_json', 'repair_json', 'export_device_ids'):
                    self.assertNotIn(forbidden, serialized)
        with connect(self.db) as c:
            self.assertEqual(before, list(c.iterdump()))

    def test_summary_matches_all_seven_projections_without_writes_or_raw_disclosure(self):
        with connect(self.db) as c:
            before = list(c.iterdump())
        result = self.read('summary')
        self.assertEqual(result['report_code'], 'BCTH')
        self.assertEqual(result['title'], 'Báo cáo quản lý và sử dụng thiết bị y tế')
        self.assertEqual(result['report_version'], '1.1')
        self.assertEqual(result['total'], 7)
        self.assertEqual(len(result['rows']), 7)
        self.assertEqual([s['report'] for s in result['sections']], list(TITLES))
        for section in result['sections']:
            detail = self.read(section['report'])
            for key in ('report', 'report_code', 'title', 'basis', 'metrics', 'notes', 'missing_metrics', 'total'):
                self.assertEqual(section[key], detail[key])
        for row in result['rows']:
            self.assertEqual(set(row), {'content', 'result'})
            self.assertTrue(all(isinstance(v, str) for v in row.values()))
        serialized = js(result)
        for field in ('cost_amount', 'cost_currency', 'payload_json', 'raw_json', 'repair_json', 'export_device_ids'):
            self.assertNotIn(field, serialized)
        with connect(self.db) as c:
            self.assertEqual(before, list(c.iterdump()))

    def test_summary_projects_open_enquiries_once_and_keeps_search_specific_to_each_section(self):
        from cmms import department_enquiries
        self.event('QA-SHARED-ISSUE', None, self.f['devices'][1], kind='enquiry',
                   payload_json=js({'category': 'support', 'site': 'QA-SITE', 'description': 'Synthetic support'}))
        with patch.object(department_enquiries, 'projection', wraps=department_enquiries.projection) as project:
            summary = self.read('summary', q='thẩm quyền')
        self.assertEqual(project.call_count, 1)
        sections = {item['report']: item for item in summary['sections']}
        self.assertEqual(sections['issues']['total'], 0)
        self.assertEqual(sections['improvement']['total'], 1)

    def test_summary_uses_one_clock_and_sqlite_snapshot_when_event_arrives_between_sections(self):
        with connect(self.db) as c:
            c.execute('PRAGMA journal_mode=WAL')
        before = self.read('summary')
        original = self.reports._utilization
        def concurrent_arrival(ctx):
            result = original(ctx)
            self.request('QA-SUMMARY-ARRIVAL', self.instant.isoformat())
            self.assertIsNone(ctx['c'].execute("SELECT id FROM requests WHERE id='QA-SUMMARY-ARRIVAL'").fetchone())
            return result
        with patch.object(self.reports, '_utilization', side_effect=concurrent_arrival), \
                patch.object(self.reports, 'clock', return_value=self.instant) as clock, \
                patch('cmms.reports.connect', wraps=connect) as reader:
            result = self.read('summary')
        self.assertEqual(clock.call_count, 1)
        self.assertEqual(reader.call_count, 1)
        self.assertEqual(result['sections'], before['sections'])
        after = self.read('summary')
        self.assertEqual(self.metrics(after['sections'][1])['reports'],
                         self.metrics(before['sections'][1])['reports'] + 1)

    def test_summary_export_keeps_all_contributors_and_sections_before_pagination(self):
        full = self.read('summary')
        page = self.read('summary', offset='2', limit='1')
        exported = self.read('summary', export=True, offset='2', limit='1')
        self.assertEqual(page['rows'], full['rows'][2:3])
        self.assertEqual(page['sections'], full['sections'])
        self.assertEqual(exported['rows'], full['rows'])
        self.assertEqual(exported['sections'], full['sections'])
        devices, assets, scopes = set(), set(), set()
        for report in TITLES:
            part = self.read(report, export=True)
            devices.update(part['export_device_ids'])
            assets.update(part['export_asset_ids'])
            scopes.update(js(scope) for scope in part['export_scopes'])
        self.assertEqual(set(exported['export_device_ids']), devices)
        self.assertEqual(set(exported['export_asset_ids']), assets)
        self.assertEqual({js(scope) for scope in exported['export_scopes']}, scopes)

    def test_summary_rechecks_grants_after_full_snapshot_before_return(self):
        original = self.reports._recheck
        def revoke(*args):
            with connect(self.db) as c:
                c.execute('UPDATE department_grants SET revoked=1 WHERE actor_id=?', (self.admin,))
            return original(*args)
        with patch.object(self.reports, '_recheck', side_effect=revoke), self.assertRaises(Error) as raised:
            self.read('summary', export=True)
        self.assertEqual(raised.exception.status, 403)

    def test_totals_and_metrics_precede_pagination_and_export_includes_option_scope(self):
        whole = self.read()
        page = self.read(limit='2', offset='2')
        exported = self.read(export=True, limit='2', offset='2')
        self.assertEqual(whole['total'], 25)
        self.assertEqual(page['rows'], whole['rows'][2:4])
        self.assertEqual(page['metrics'], whole['metrics'])
        self.assertEqual(exported['rows'], whole['rows'])
        self.assertEqual(exported['offset'], 0)
        self.assertIsNone(exported['limit'])
        narrowed = self.read(export=True, site='QA-SITE')
        self.assertEqual(len(narrowed['export_device_ids']), narrowed['total'])
        self.assertNotIn('QA-DASH-00023', narrowed['export_device_ids'])
        self.assertEqual(narrowed['options']['sites'], ['QA-SITE'])
        searched = self.read(export=True, site='QA-SITE', q='00001')
        self.assertEqual(set(searched['export_device_ids']), {r['device_id'] for r in searched['rows']})
        self.assertEqual(searched['options']['sites'], ['QA-SITE'])

    def test_mixed_read_and_export_grants_only_check_contributing_export_scope(self):
        from cmms.auth import permissions_for
        from cmms.db import now
        reader = IDS['reporter']
        with connect(self.db) as c:
            c.execute('INSERT INTO department_grants VALUES(?,?,?,?,?,NULL,0)',
                      ('QA-READ-ONLY-B', reader, 'QA-DEP-3', js(permissions_for('viewer')), now()))
            c.execute('INSERT INTO auth_grant_details VALUES(?,?,?,?)',
                      ('QA-READ-ONLY-B', 'viewer', 'Cơ sở 2 (QA)', 'Synthetic mixed grant'))
        interactive = self.read(actor=reader)
        self.assertEqual(set(interactive['options']['sites']), {'QA-SITE', 'Cơ sở 2 (QA)'})
        selected = self.read(actor=reader, export=True, site='QA-SITE', department_id='QA-DEP')
        self.assertEqual(selected['total'], 17)
        self.assertEqual(selected['options']['sites'], ['QA-SITE'])
        self.assertEqual({d['id'] for d in selected['options']['departments']}, {'QA-DEP'})
        self.assertEqual(set(selected['export_device_ids']), {r['device_id'] for r in selected['rows']})
        searched = self.read(actor=reader, export=True, q='QA-DASH-00001')
        self.assertEqual(searched['total'], 1)
        self.assertEqual(searched['export_device_ids'], ['QA-DASH-00001'])
        summary = self.read('summary', actor=reader, export=True, site='QA-SITE', department_id='QA-DEP')
        self.assertEqual(summary['total'], 7)
        self.assertEqual(set(summary['export_device_ids']), set(selected['export_device_ids']))
        self.assertEqual(summary['options']['sites'], ['QA-SITE'])
        for filters in ({}, {'site': 'Cơ sở 2 (QA)', 'department_id': 'QA-DEP-3'}):
            with self.subTest(filters=filters), self.assertRaises(Error) as raised:
                self.read(actor=reader, export=True, **filters)
            self.assertEqual(raised.exception.status, 403)
            with self.subTest(summary_filters=filters), self.assertRaises(Error) as raised:
                self.read('summary', actor=reader, export=True, **filters)
            self.assertEqual(raised.exception.status, 403)

    def test_scope_pair_and_filters_never_reveal_inaccessible_records_or_options(self):
        reader = IDS['reporter']
        with connect(self.db) as c:
            c.execute("UPDATE department_grants SET department_id='QA-DEP-3' WHERE actor_id=?", (reader,))
            c.execute("UPDATE auth_grant_details SET site='Cơ sở 2 (QA)' WHERE grant_id='GRANT-reporter'")
        for report in TITLES:
            result = self.read(report, actor=reader)
            self.assertEqual(result['options']['sites'], ['Cơ sở 2 (QA)'])
            self.assertEqual({d['id'] for d in result['options']['departments']}, {'QA-DEP-3'})
            self.assertTrue(all(row['site'] == 'Cơ sở 2 (QA)' and row['department_id'] == 'QA-DEP-3'
                                for row in result['rows']))
            self.assertEqual(self.read(report, actor=reader, site='QA-SITE')['total'], 0)
        self.assertEqual(self.read(actor=reader)['total'], 1)

    def test_final_recheck_rejects_revoked_grant(self):
        original = self.reports._recheck
        def revoked(*args):
            with connect(self.db) as c:
                c.execute('UPDATE department_grants SET revoked=1 WHERE actor_id=?', (self.admin,))
            return original(*args)
        with patch.object(self.reports, '_recheck', side_effect=revoked), self.assertRaises(Error) as raised:
            self.read()
        self.assertEqual(raised.exception.status, 403)

    def test_final_recheck_covers_device_only_in_filter_options(self):
        original = self.reports._recheck
        def moved(*args):
            with connect(self.db) as c:
                raw = c.execute("SELECT data_json FROM registry_devices WHERE device_id='QA-DASH-00023'").fetchone()[0]
                data = json.loads(raw)
                data['site'] = 'QA-TRANSFERRED'
                c.execute("UPDATE registry_devices SET data_json=? WHERE device_id='QA-DASH-00023'", (js(data),))
            return original(*args)
        with patch.object(self.reports, '_recheck', side_effect=moved), self.assertRaises(Error) as raised:
            self.read('repairs', site='QA-SITE', limit='1')
        self.assertEqual(raised.exception.status, 403)

    def test_read_snapshot_does_not_mix_request_arriving_during_recheck(self):
        original = self.reports._recheck
        def arrived(*args):
            self.request('QA-ARRIVED', self.instant.isoformat())
            return original(*args)
        with patch.object(self.reports, '_recheck', side_effect=arrived):
            result = self.read('repairs')
        self.assertEqual(result['total'], 10)
        self.assertEqual(self.metrics(result)['reports'], 10)
        self.assertEqual(self.read('repairs')['total'], 11)

    def test_created_at_boundary_is_inclusive_vietnam_day_and_exclusive_next_midnight(self):
        for rid, stamp in [('QA-BOUND-BEFORE', '2026-01-14T16:59:59.999999Z'),
                           ('QA-BOUND-START', '2026-01-14T17:00:00Z'),
                           ('QA-BOUND-END', '2026-01-15T16:59:59.999999+00:00'),
                           ('QA-BOUND-AFTER', '2026-01-15T17:00:00+00:00')]:
            self.request(rid, stamp)
        result = self.read('repairs', **{'from': '2026-01-15', 'to': '2026-01-15'})
        self.assertEqual({r['request_id'] for r in result['rows']}, {'QA-BOUND-START', 'QA-BOUND-END'})
        self.assertEqual(self.metrics(result)['reports'], 2)

    def test_invalid_dates_reversed_period_maximum_and_pagination_are_rejected(self):
        invalid = [{'from': '2026-02-30'}, {'from': '2026-1-01'}, {'from': '2026-02-02', 'to': '2026-02-01'},
                   {'from': '2026-01-01', 'to': '2027-01-02'}, {'to': '9999-12-31'},
                   {'limit': '0'}, {'limit': '101'}, {'offset': '-1'}, {'report': 'unknown'}]
        for filters in invalid:
            with self.subTest(filters=filters), self.assertRaises(Error) as raised:
                self.read(**filters)
            self.assertEqual(raised.exception.status, 400)
        self.assertEqual(self.read(**{'from': '2026-01-01', 'to': '2027-01-01'})['total'], 25)

    def test_closed_requests_are_counted_once_and_void_support_are_excluded(self):
        with connect(self.db) as c:
            c.execute("UPDATE requests SET status='DONG' WHERE id='QA-REQ-0'")
        for n in range(3):
            self.event('QA-DUP-' + str(n), 'QA-REQ-0', 'QA-DASH-00000', kind='feedback')
        self.request('QA-SUPPORT', self.instant.isoformat())
        self.event('QA-SUPPORT-EVENT', 'QA-SUPPORT', 'QA-DASH-00000', kind='enquiry',
                   payload_json=js({'site': 'QA-SITE', 'category': 'support', 'description': 'QA support'}))
        result = self.read('repairs')
        ids = [r['request_id'] for r in result['rows']]
        self.assertEqual(len(ids), len(set(ids)))
        self.assertEqual(len(ids), 10)
        self.assertNotIn('QA-VOID', ids)
        self.assertNotIn('QA-SUPPORT', ids)
        self.assertEqual(self.metrics(result)['closed'], 1)
        self.assertEqual(self.metrics(result)['unidentified'], 1)

    def test_bound_preliminary_request_uses_current_scope_and_aggregates_by_site(self):
        self.event('QA-BOUND-PRELIM', 'QA-PRELIM', 'QA-DASH-00000', kind='resolved')
        with connect(self.db) as c:
            raw = c.execute("SELECT data_json FROM registry_devices WHERE device_id='QA-DASH-00000'").fetchone()[0]
            data = json.loads(raw)
            data.update(site='Cơ sở 2 (QA)', using_department_id='QA-DEP-3')
            c.execute("UPDATE registry_devices SET data_json=? WHERE device_id='QA-DASH-00000'", (js(data),))
        all_rows = self.read('repairs')
        old = self.read('repairs', site='QA-SITE', department_id='QA-DEP')
        new = self.read('repairs', site='Cơ sở 2 (QA)', department_id='QA-DEP-3')
        self.assertNotIn('QA-PRELIM', {r['request_id'] for r in old['rows']})
        self.assertIn('QA-PRELIM', {r['request_id'] for r in new['rows']})
        self.assertEqual(sum(self.read('repairs', site=s)['total'] for s in all_rows['options']['sites']), all_rows['total'])
        # Origin remains a read/export authorization requirement for unbridged legacy requests.
        self.assertNotIn('QA-PRELIM', {r['request_id'] for r in self.read('repairs', actor=IDS['reporter'])['rows']})

    def test_conflicting_device_claims_fail_closed_without_disclosing_unrelated_scope(self):
        self.event('QA-CLAIM-1', 'QA-PRELIM', 'QA-DASH-00000', kind='problem')
        self.event('QA-CLAIM-2', 'QA-PRELIM', 'QA-DASH-00023', kind='problem')
        with self.assertRaises(Error) as raised:
            self.read('repairs', actor=IDS['reporter'])
        self.assertEqual(raised.exception.status, 409)
        with connect(self.db) as c:
            c.execute("UPDATE department_grants SET department_id='QA-DEP-3' WHERE actor_id=?", (IDS['reporter'],))
            c.execute("UPDATE auth_grant_details SET site='Cơ sở 2 (QA)' WHERE grant_id='GRANT-reporter'")
        self.assertEqual(self.read('repairs', actor=IDS['reporter'])['total'], 0)

    def test_period_filter_still_checks_conflicting_claim_for_a_linked_historical_request(self):
        self.request('QA-OLD-CLAIM', (self.instant - timedelta(days=90)).isoformat(), asset_id='QA-ASSET-00000')
        self.event('QA-OLD-CLAIM-EVENT', 'QA-OLD-CLAIM', 'QA-DASH-00001', kind='problem')
        for report in ('repairs', 'timing', 'summary'):
            with self.subTest(report=report), self.assertRaises(Error) as raised:
                self.read(report)
            self.assertEqual(raised.exception.status, 409)

    def test_maintenance_uses_latest_revision_and_separate_due_completed_cohorts(self):
        result = self.read('maintenance')
        self.assertEqual(result['total'], 8)
        self.assertEqual(len({r['record_id'] for r in result['rows']}), 8)
        self.assertEqual(self.metrics(result)['completed'], 1)
        self.assertEqual(self.metrics(result)['late'], 1)
        self.assertEqual(self.metrics(result)['overdue'], 2)
        self.maintenance('QA-COMPLETE-OUTSIDE-DUE', status='COMPLETED', schedule_confirmed=True,
                         due_on=(self.today - timedelta(days=20)).isoformat(), completed_on=self.today.isoformat())
        self.maintenance('QA-UNCONFIRMED', status='PLANNED', schedule_confirmed=False,
                         due_on=self.today.isoformat(), completed_on=None)
        daily = self.read('maintenance', **{'from': self.today.isoformat(), 'to': self.today.isoformat()})
        rows = {r['record_id']: r for r in daily['rows']}
        self.assertFalse(rows['QA-COMPLETE-OUTSIDE-DUE']['due_in_period'])
        self.assertTrue(rows['QA-COMPLETE-OUTSIDE-DUE']['completed_in_period'])
        self.assertEqual(self.metrics(daily)['completed'], 2)
        self.assertEqual(self.metrics(daily)['unconfirmed'], 1)

    def test_pm_original_plan_partition_keeps_unverified_completed_records_in_denominator(self):
        due = (self.today - timedelta(days=1)).isoformat()
        self.confirmed_plan('QA-PM-E', due, completed=due, verified=True)
        self.confirmed_plan('QA-PM-L', due, completed=self.today.isoformat(), verified=True)
        self.confirmed_plan('QA-PM-U', due)
        self.confirmed_plan('QA-PM-X-NOCHECK', due, completed=due)
        self.confirmed_plan('QA-PM-X-MISSING', due, status='COMPLETED', completed_on=None)
        result = self.read('maintenance', q='QA-PM-')
        values = self.metrics(result)
        self.assertEqual(values['pm_eligible'], 5)
        self.assertEqual([values[k] for k in ('pm_on_time', 'pm_late', 'pm_unfinished', 'pm_unverified')], [1, 1, 1, 2])
        self.assertEqual(values['pm_eligible'], sum(values[k] for k in
            ('pm_on_time', 'pm_late', 'pm_unfinished', 'pm_unverified')))
        self.assertEqual(values['pm_on_time_rate'], 20.0)
        self.assertEqual(values['pm_plan_unknown'], 0)
        rows = {r['record_id']: r for r in result['rows']}
        self.assertEqual(rows['QA-PM-X-NOCHECK']['status'], 'Đã hoàn thành')
        self.assertEqual(rows['QA-PM-X-NOCHECK']['pm_group'], 'X')
        self.assertTrue(any(g['label'] == 'Xác minh kết quả bảo trì' for g in result['missing_metrics']))

    def test_pm_evidence_does_not_accept_same_person_or_revoked_checker_as_independent(self):
        due = (self.today - timedelta(days=1)).isoformat()
        self.confirmed_plan('QA-PM-CHECK', due, completed=due, verified=True)
        self.assertEqual(self.metrics(self.read('maintenance', q='QA-PM-CHECK'))['pm_on_time'], 1)
        with connect(self.db) as c:
            c.execute('UPDATE actor_identities SET person_id=(SELECT person_id FROM actor_identities WHERE actor_id=?) WHERE actor_id=?',
                      (IDS['technician'], IDS['inspector']))
        result = self.read('maintenance', q='QA-PM-CHECK')
        self.assertEqual(self.metrics(result)['pm_unverified'], 1)
        with connect(self.db) as c:
            c.execute('UPDATE actor_identities SET person_id=? WHERE actor_id=?', ('QA-PERSON-inspector', IDS['inspector']))
            c.execute('UPDATE department_grants SET revoked=1 WHERE actor_id=?', (IDS['inspector'],))
        self.assertEqual(self.metrics(self.read('maintenance', q='QA-PM-CHECK'))['pm_unverified'], 1)

    def test_pm_date_only_deadline_enters_denominator_at_next_vietnam_midnight(self):
        due = self.today.isoformat()
        self.confirmed_plan('QA-PM-BOUNDARY', due)
        boundary = datetime.combine(self.today + timedelta(days=1), datetime.min.time(),
                                    timezone(timedelta(hours=7))).astimezone(timezone.utc)
        filters = {**self.period, 'report': 'maintenance', 'q': 'QA-PM-BOUNDARY', 'from': due, 'to': due}
        before = Reports(self.r, lambda: boundary - timedelta(microseconds=1)).read(self.admin, filters)
        after = Reports(self.r, lambda: boundary).read(self.admin, filters)
        self.assertEqual(self.metrics(before)['pm_eligible'], 0)
        self.assertIsNone(self.metrics(before)['pm_on_time_rate'])
        self.assertEqual(self.metrics(after)['pm_eligible'], 1)
        self.assertEqual(self.metrics(after)['pm_unfinished'], 1)

    def test_pm_due_date_edit_preserves_original_obligation_and_reports_current_date_separately(self):
        due = (self.today - timedelta(days=1)).isoformat()
        original = self.confirmed_plan('QA-PM-MOVED', due)
        moved = (self.today + timedelta(days=40)).isoformat()
        self.maintenance('QA-PM-MOVED', **{**original, 'due_on': moved, 'schedule_confirmed': False})
        result = self.read('maintenance', q='QA-PM-MOVED', **{'from': due, 'to': due})
        self.assertEqual(result['total'], 1)
        row = result['rows'][0]
        self.assertEqual(row['due_on'], moved)
        self.assertEqual(row['plan_due_on'], due)
        self.assertFalse(row['due_in_period'])
        self.assertTrue(row['pm_eligible'])
        self.assertEqual(self.metrics(result)['pm_changed_due'], 1)
        self.assertEqual(self.metrics(result)['pm_unfinished'], 1)

    def test_pm_missing_original_plan_source_prevents_partial_one_hundred_percent(self):
        due = (self.today - timedelta(days=1)).isoformat()
        self.confirmed_plan('QA-PM-KNOWN', due, completed=due, verified=True)
        self.confirmed_plan('QA-PM-UNKNOWN', due, completed=due, verified=True, schedule_confirmation=None)
        self.confirmed_plan('QA-PM-UNCONFIRMED', due, schedule_confirmed=False, schedule_confirmation=None)
        result = self.read('maintenance', q='QA-PM-')
        values = self.metrics(result)
        self.assertEqual(values['pm_eligible'], 1)
        self.assertEqual(values['pm_on_time'], 1)
        self.assertEqual(values['pm_plan_unknown'], 1)
        self.assertIsNone(values['pm_on_time_rate'])
        self.assertEqual(next(r for r in result['rows'] if r['record_id'] == 'QA-PM-UNCONFIRMED')['pm_group'], 'Ngoài M')

    def test_pm_missing_reverse_or_future_completion_evidence_remains_unverified(self):
        due = (self.today - timedelta(days=1)).isoformat()
        self.confirmed_plan('QA-PM-FUTURE', due, completed=(self.today + timedelta(days=1)).isoformat(), verified=True)
        self.confirmed_plan('QA-PM-REVERSE', due, completed=due, verified=True, started_on=self.today.isoformat())
        self.confirmed_plan('QA-PM-NORESULT', due, completed=due, verified=True, after_result=None)
        self.confirmed_plan('QA-PM-NOTIME', due, completed=due, verified=True,
                            check={'actor_id': IDS['inspector'], 'result': 'PASSED', 'notes': 'Synthetic check without time'})
        result = self.read('maintenance', q='QA-PM-')
        self.assertEqual(self.metrics(result)['pm_eligible'], 4)
        self.assertEqual(self.metrics(result)['pm_unverified'], 4)
        self.assertEqual(self.metrics(result)['pm_on_time'], 0)

    def test_pm_incomplete_history_does_not_promote_a_later_plan_to_original(self):
        due = (self.today - timedelta(days=1)).isoformat()
        self.confirmed_plan('QA-PM-SOURCE', due, completed=due, verified=True)
        with connect(self.db) as c:
            row = dict(c.execute("SELECT * FROM maintenance_revisions WHERE record_id='QA-PM-SOURCE'").fetchone())
            self.insert(c, 'maintenance_revisions', {**row, 'record_id': 'QA-PM-HISTORY-GAP', 'revision': 2})
        result = self.read('maintenance', q='QA-PM-HISTORY-GAP')
        self.assertEqual(self.metrics(result)['pm_eligible'], 0)
        self.assertEqual(self.metrics(result)['pm_plan_unknown'], 1)
        self.assertIsNone(self.metrics(result)['pm_on_time_rate'])

    def test_unavailable_maintenance_never_reports_unknown_aggregate_as_zero(self):
        with connect(self.db) as c:
            c.execute("DELETE FROM registry_meta WHERE key='maintenance_policy'")
            c.execute("INSERT INTO registry_meta VALUES('restore_reconciliation',?)",
                      (js({'policies': {'maintenance_policy': 'Synthetic unavailable source'}}),))
        for report, metric_id in [('maintenance', 'due'), ('issues', 'issues'),
                                  ('timing', 'work_records'), ('improvement', 'recorded')]:
            result = self.read(report)
            self.assertIsNone(self.metrics(result)[metric_id])
            self.assertTrue(result['missing_metrics'])
        summary = self.read('summary')
        sections = {s['report']: s for s in summary['sections']}
        self.assertIsNone(self.metrics(sections['maintenance'])['pm_eligible'])
        self.assertIsNone(self.metrics(sections['issues'])['issues'])
        self.assertIn('Chưa đủ dữ liệu', summary['rows'][5]['result'])

    def test_repair_duration_requires_matching_start_finish_revision_and_keeps_missing_unknown(self):
        before = self.read('timing')
        self.assertIsNone(self.metrics(before)['repair_duration'])
        self.ready_timing()
        result = self.read('timing')
        row = next(r for r in result['rows'] if r.get('request_id') == 'QA-REQ-1')
        self.assertEqual(row['duration'], 1.0)
        self.assertEqual(row['source_ref'], 'QA-START → QA-FINISH')
        self.assertEqual(self.metrics(result)['repair_samples'], 1)
        with connect(self.db) as c:
            c.execute("UPDATE work_orders SET repair_revision=2 WHERE id='QA-WO-1'")
        self.assertIsNone(next(r for r in self.read('timing')['rows'] if r.get('request_id') == 'QA-REQ-1')['duration'])

    def test_timing_medians_use_only_valid_samples_and_keep_hours_and_calendar_days_separate(self):
        for i, hours in enumerate((1, 2, 100), 1):
            order = 'QA-WO-' + str(i)
            self.form('QA-MEDIAN-START-' + str(i), 'start', 0,
                      {'started_at': (self.instant - timedelta(hours=hours + 1)).isoformat()}, wo_id=order)
            self.form('QA-MEDIAN-FINISH-' + str(i), 'finish', 1,
                      {'completed_at': (self.instant - timedelta(hours=1)).isoformat()}, wo_id=order)
            with connect(self.db) as c:
                c.execute("UPDATE work_orders SET repair_revision=1,status='CHO_BAN_GIAO' WHERE id=?", (order,))
            self.maintenance('QA-MEDIAN-PM-' + str(i), status='COMPLETED',
                             started_on=(self.today - timedelta(days=hours)).isoformat(), completed_on=self.today.isoformat())
        values = self.metrics(self.read('timing'))
        self.assertEqual(values['repair_samples'], 3)
        self.assertEqual(values['repair_duration'], 34.33)
        self.assertEqual(values['repair_duration_median'], 2)
        self.assertEqual(values['maintenance_samples'], 3)
        self.assertEqual(values['maintenance_duration_median'], 2)
        self.maintenance('QA-MEDIAN-PM-SAME-DAY', status='COMPLETED',
                         started_on=self.today.isoformat(), completed_on=self.today.isoformat())
        self.assertEqual(self.metrics(self.read('timing'))['maintenance_duration_median'], 1.5)

    def test_repair_time_metrics_round_only_after_aggregating_source_durations(self):
        end = self.instant - timedelta(hours=1)
        for i, seconds in enumerate((3617, 7235), 1):
            order = 'QA-WO-' + str(i)
            self.form('QA-EXACT-START-' + str(i), 'start', 0,
                      {'started_at': (end - timedelta(seconds=seconds)).isoformat()}, wo_id=order)
            self.form('QA-EXACT-FINISH-' + str(i), 'finish', 1, {'completed_at': end.isoformat()}, wo_id=order)
            with connect(self.db) as c:
                c.execute("UPDATE work_orders SET repair_revision=1,status='CHO_BAN_GIAO' WHERE id=?", (order,))
        report = self.read('timing')
        self.assertEqual(sorted(row['duration'] for row in report['rows'] if row.get('request_id')
                                and row['duration'] is not None), [1.0, 2.01])
        for metric_id in ('repair_duration', 'repair_duration_median'):
            self.assertEqual(self.metrics(report)[metric_id], 1.51)

    def test_repair_correction_reopen_and_invalid_timestamps_are_not_elapsed_work(self):
        self.ready_timing(started='2026-01-01', completed='2026-01-02')
        self.assertIsNone(self.metrics(self.read('timing'))['repair_duration'])
        self.form('QA-FINISH-CORRECTION', 'finish', None,
                  {'completed_at': self.instant.isoformat()}, predecessor='QA-FINISH')
        self.assertIsNone(self.metrics(self.read('timing'))['repair_duration'])
        with connect(self.db) as c:
            c.execute("UPDATE work_orders SET status='DANG_SUA',started_at=NULL WHERE id='QA-WO-1'")
        self.assertIsNone(self.metrics(self.read('timing'))['repair_duration'])

    def test_second_repair_round_uses_its_own_start_and_latest_finish(self):
        self.ready_timing()
        self.form('QA-START-SECOND', 'start', 1,
                  {'started_at': (self.instant - timedelta(minutes=40)).isoformat()})
        self.form('QA-FINISH-SECOND', 'finish', 2,
                  {'completed_at': (self.instant - timedelta(minutes=10)).isoformat()})
        with connect(self.db) as c:
            c.execute("UPDATE work_orders SET repair_revision=2,status='CHO_BAN_GIAO' WHERE id='QA-WO-1'")
        result = self.read('timing')
        row = next(r for r in result['rows'] if r.get('request_id') == 'QA-REQ-1')
        self.assertEqual(row['duration'], 0.5)
        self.assertEqual(row['source_ref'], 'QA-START-SECOND → QA-FINISH-SECOND')
        self.assertEqual(self.metrics(result)['repair_samples'], 1)
        with connect(self.db) as c:
            c.execute("UPDATE work_orders SET status='DANG_SUA',started_at=NULL WHERE id='QA-WO-1'")
        self.assertIsNone(self.metrics(self.read('timing'))['repair_duration'])

    def test_corrected_start_before_finish_does_not_reuse_superseded_timestamp(self):
        self.form('QA-START-ORIGINAL', 'start', 0,
                  {'started_at': (self.instant - timedelta(hours=2)).isoformat()})
        self.form('QA-START-CORRECTED', 'start', None,
                  {'started_at': (self.instant - timedelta(hours=1.5)).isoformat()}, predecessor='QA-START-ORIGINAL')
        self.form('QA-FINISH-AFTER-CORRECTION', 'finish', 1,
                  {'completed_at': (self.instant - timedelta(hours=1)).isoformat()})
        with connect(self.db) as c:
            c.execute("UPDATE work_orders SET repair_revision=1,status='CHO_BAN_GIAO' WHERE id='QA-WO-1'")
        row = next(r for r in self.read('timing')['rows'] if r.get('request_id') == 'QA-REQ-1')
        self.assertIsNone(row['duration'])
        self.assertIn('đính chính', row['duration_note'])

    def test_maintenance_same_day_is_calendar_zero_but_missing_reverse_future_are_unknown(self):
        self.maintenance('QA-SAME-DAY', status='COMPLETED', started_on=self.today.isoformat(), completed_on=self.today.isoformat())
        self.maintenance('QA-MISSING-START', status='COMPLETED', started_on=None, completed_on=self.today.isoformat())
        self.maintenance('QA-REVERSED', status='COMPLETED', started_on=(self.today + timedelta(days=1)).isoformat(), completed_on=self.today.isoformat())
        tomorrow = (self.today + timedelta(days=1)).isoformat()
        self.maintenance('QA-FUTURE', status='COMPLETED', started_on=tomorrow, completed_on=tomorrow)
        result = self.read('timing')
        rows = {r.get('record_id'): r for r in result['rows']}
        self.assertEqual(rows['QA-SAME-DAY']['duration'], 0)
        self.assertEqual(rows['QA-SAME-DAY']['duration_display'], 'Trong ngày')
        self.assertEqual(rows['QA-SAME-DAY']['duration_unit'], 'ngày lịch')
        for rid in ('QA-MISSING-START', 'QA-REVERSED', 'QA-FUTURE'):
            self.assertIsNone(rows[rid]['duration'])
            self.assertIn('chưa đủ căn cứ', rows[rid]['duration_note'])

    def test_reliability_uses_preperiod_predecessor_and_never_substitutes_mtbf_or_downtime(self):
        self.request('QA-GAP-OLD', '2026-01-01T17:00:00Z')
        self.request('QA-GAP-NEW', '2026-01-03T17:00:00Z')
        result = self.read('reliability', **{'from': '2026-01-04', 'to': '2026-01-04'})
        row = next(r for r in result['rows'] if r['device_id'] == 'QA-DASH-00000')
        self.assertEqual(row['reports_in_period'], 1)
        self.assertEqual(row['last_interval_days'], 2)
        self.assertEqual(row['source_ref'], 'QA-GAP-OLD → QA-GAP-NEW')
        self.assertIsNone(row['downtime_hours'])
        self.assertIsNone(self.metrics(result)['mtbf'])
        self.assertIsNone(self.metrics(result)['downtime'])

    def test_export_reliability_checks_origin_of_previous_request_contributing_to_interval(self):
        from cmms.auth import permissions_for
        from cmms.db import now
        reader = IDS['reporter']
        with connect(self.db) as c:
            c.execute('INSERT INTO department_grants VALUES(?,?,?,?,?,NULL,0)',
                      ('QA-READ-ORIGIN', reader, 'QA-DEP-3', js(permissions_for('viewer')), now()))
            c.execute('INSERT INTO auth_grant_details VALUES(?,?,?,?)',
                      ('QA-READ-ORIGIN', 'viewer', 'Cơ sở 2 (QA)', 'Synthetic origin grant'))
        self.request('QA-OLD-ORIGIN', '2026-01-01T17:00:00Z', asset_id=None)
        self.event('QA-OLD-ORIGIN-EVENT', 'QA-OLD-ORIGIN', department_id='QA-DEP-3',
                   payload_json=js({'site': 'Cơ sở 2 (QA)'}))
        self.event('QA-OLD-ORIGIN-BOUND', 'QA-OLD-ORIGIN', 'QA-DASH-00000', kind='resolved')
        self.request('QA-NEW-IN-PERIOD', '2026-01-03T17:00:00Z')
        filters = {'from': '2026-01-04', 'to': '2026-01-04', 'q': 'QA-DASH-00000'}
        result = self.read('reliability', actor=reader, **filters)
        self.assertEqual(result['rows'][0]['source_ref'], 'QA-OLD-ORIGIN → QA-NEW-IN-PERIOD')
        with self.assertRaises(Error) as raised:
            self.read('reliability', actor=reader, export=True, **filters)
        self.assertEqual(raised.exception.status, 403)
        with self.assertRaises(Error) as raised:
            self.read('summary', actor=reader, export=True, **filters)
        self.assertEqual(raised.exception.status, 403)
        # An unrelated pre-period request does not contribute to repairs totals.
        result = self.read('repairs', actor=reader, export=True, **filters)
        self.assertEqual(result['total'], 1)
        self.assertEqual(result['export_scopes'], [])
        # A match only in recorded improvement does not export a reliability
        # interval which did not match the query, even on the same device.
        with connect(self.db) as c:
            order = dict(c.execute("SELECT * FROM work_orders WHERE id='QA-WO-1'").fetchone())
            self.insert(c, 'work_orders', {**order, 'id': 'QA-WO-ONLY-ACTION', 'request_id': 'QA-NEW-IN-PERIOD',
                        'asset_id': 'QA-ASSET-00000', 'repair_revision': 1, 'status': 'CHO_BAN_GIAO'})
        self.form('QA-FINISH-ONLY-ACTION', 'finish', 1,
                  {'completed_at': '2026-01-04T08:00:00Z', 'work_done': 'QA-UNIQUE-IMPROVEMENT', 'result': 'Synthetic only'},
                  wo_id='QA-WO-ONLY-ACTION')
        action_only = self.read('summary', actor=reader, export=True,
                                **{**filters, 'q': 'QA-UNIQUE-IMPROVEMENT'})
        self.assertEqual(action_only['export_device_ids'], ['QA-DASH-00000'])
        self.assertEqual(action_only['export_scopes'], [])
        self.assertEqual(action_only['sections'][4]['total'], 0)
        self.assertEqual(action_only['sections'][6]['total'], 1)

    def test_summary_keeps_in_period_action_from_a_historical_work_order(self):
        self.request('QA-HISTORY-ACTION', '2026-01-01T17:00:00Z')
        with connect(self.db) as c:
            order = dict(c.execute("SELECT * FROM work_orders WHERE id='QA-WO-1'").fetchone())
            self.insert(c, 'work_orders', {**order, 'id': 'QA-WO-HISTORY-ACTION', 'request_id': 'QA-HISTORY-ACTION',
                        'asset_id': 'QA-ASSET-00000', 'repair_revision': 1, 'status': 'CHO_BAN_GIAO'})
        self.form('QA-HISTORY-FINISH', 'finish', 1,
                  {'completed_at': '2026-01-04T08:00:00Z', 'work_done': 'QA-HISTORICAL-ACTION', 'result': 'Synthetic only'},
                  wo_id='QA-WO-HISTORY-ACTION')
        result = self.read('summary', export=True, **{'from': '2026-01-04', 'to': '2026-01-04', 'q': 'QA-HISTORICAL-ACTION'})
        sections = {section['report']: section for section in result['sections']}
        self.assertEqual(sections['repairs']['total'], 0)
        self.assertEqual(sections['improvement']['total'], 1)
        self.assertEqual(result['export_device_ids'], ['QA-DASH-00000'])

    def test_current_issues_and_draft_proposals_do_not_disappear_with_past_period(self):
        past = {'from': '2026-01-01', 'to': '2026-01-02'}
        issues = self.read('issues', **past)
        self.assertEqual(self.metrics(issues)['waiting'], 1)
        improvement = self.read('improvement', **past)
        self.assertGreater(self.metrics(improvement)['proposals'], 0)
        self.assertEqual(self.metrics(improvement)['recorded'], 0)
        for row in improvement['rows']:
            self.assertTrue(row['proposal'])
            self.assertEqual(row['action_kind'], 'Đề xuất chưa giao/duyệt')
            self.assertIsNone(row['owner'])
            self.assertIsNone(row['deadline'])

    def test_open_and_resolved_findings_remain_separate_with_source_references(self):
        self.maintenance('QA-FINDINGS', open_findings=[
            {'id': 'QA-OPEN', 'text': 'Chưa xử lý QA', 'status': 'OPEN'},
            {'id': 'QA-DONE', 'text': 'Đã xử lý QA', 'status': 'RESOLVED', 'resolution': 'Khắc phục QA',
             'resolved_at': self.instant.isoformat(), 'resolved_by': IDS['technician']}])
        issues = self.read('issues')
        findings = [r for r in issues['rows'] if r.get('record_id') == 'QA-FINDINGS']
        self.assertEqual(len(findings), 1)
        self.assertTrue(findings[0]['source_ref'].endswith('QA-OPEN'))
        improvement = self.read('improvement')
        actions = [r for r in improvement['rows'] if r.get('record_id') == 'QA-FINDINGS' and not r['proposal']]
        self.assertEqual(len(actions), 1)
        self.assertEqual(actions[0]['action'], 'Khắc phục QA')
        self.assertTrue(actions[0]['source_ref'].endswith('QA-DONE'))


if __name__ == '__main__':
    unittest.main()
