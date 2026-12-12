"""Count, source predicates, authority and real HTTP on disposable synthetic DBs."""
import json
import shutil
import tempfile
import threading
import unittest
from datetime import datetime, timezone, timedelta
from pathlib import Path
from unittest.mock import patch
from http.server import ThreadingHTTPServer

from cmms.dashboard import Dashboard
from cmms.db import connect, js
from cmms.registry import Registry
from cmms.service import Error
from cmms.storage import Storage, StorageConfig
from tests.dashboard_fixtures import seed
from tests.repair_fixtures import FixtureScanner
from tests.operational_fixtures import IDS
from tests import test_catalog_import_http as http_helpers


class DashboardTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.base=tempfile.TemporaryDirectory(prefix='CMMS_OP_FIXTURE_DASH_SEED_')
        cls.f=seed(Path(cls.base.name),24)

    @classmethod
    def tearDownClass(cls):cls.base.cleanup()

    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory(prefix='CMMS_OP_FIXTURE_DASH_TEST_');self.addCleanup(self.tmp.cleanup)
        shutil.copytree(self.base.name,self.tmp.name,dirs_exist_ok=True)
        self.db=Path(self.tmp.name)/'cmms.sqlite3'
        self.r=Registry(self.db,Storage(self.db,StorageConfig(tenant='clean-candidate'),FixtureScanner()))
        self.admin=self.f['admin'];self.dash=Dashboard(self.r);self.sessions={}

    def read(self,**filters):return self.dash.read(self.admin,filters)

    def test_cards_and_drilldowns_have_identical_identity_sets(self):
        result=self.read()
        self.assertEqual([c['value'] for c in result['cards']],[25,10,2,2])
        for card in result['cards']:
            detail=self.read(view=card['key'])['detail']
            self.assertEqual(detail['total'],card['value']);self.assertEqual(len(detail['rows']),card['value'])
        self.assertEqual(sum(b['count'] for b in result['lifecycle']),25)
        self.assertEqual(sum(g['count'] for g in result['queue']['groups']),10)
        ids=[r['request_id'] for r in self.read(view='requests')['detail']['rows']]
        self.assertEqual(len(set(ids)),10);self.assertIn('QA-PRELIM',ids);self.assertNotIn('QA-VOID',ids)

    def test_multiple_requests_preserve_exact_id_and_do_not_duplicate_assets(self):
        rows=self.read(view='requests')['detail']['rows']
        pair=[r for r in rows if r['asset_id']=='QA-ASSET-00000']
        self.assertEqual({r['request_id'] for r in pair},{'QA-REQ-0','QA-REQ-SECOND'})
        self.assertEqual(len([r for r in self.read(view='dossiers')['detail']['rows'] if r['asset_id']=='QA-ASSET-00000']),1)

    def test_completion_late_not_in_overdue_and_unconfirmed_not_zero(self):
        rows=self.read(view='pm_overdue')['detail']['rows'];self.assertEqual(len(rows),2)
        self.assertEqual(self.read(view='pm_upcoming')['detail']['total'],5)
        with connect(self.db) as c:
            c.execute("DELETE FROM registry_meta WHERE key='department_policy'")
            c.execute("INSERT INTO registry_meta VALUES('restore_reconciliation',?)",(js({'policies':{'department_policy':'QA unavailable'}}),))
        result=self.read();self.assertIsNone(result['cards'][2]['value']);self.assertFalse(result['modules']['maintenance']['available'])

    def test_any_expired_scope_includes_device_whose_priority_label_is_failed(self):
        from cmms.certification import Certification
        state=Certification(self.r).detail(self.admin,'QA-DASH-00000')
        self.assertEqual(state['label'],'failed')
        rows=self.read(view='cert_expired')['detail']['rows']
        self.assertIn('QA-DASH-00000',{r['device_id'] for r in rows})
        self.assertEqual(len(rows),len({r['device_id'] for r in rows}))

    def test_grouped_unknown_matches_certification_list_filters_and_permissions(self):
        from cmms.certification import Certification, GROUP_SCHEMA
        with connect(self.db) as c:
            c.executescript(GROUP_SCHEMA)
            assignments=[('00004',['medical','safety']),('00005',['medical']),('00018',['medical']),
                         ('00006',['medical']),('00007',['medical']),('00000',['medical'])]
            for suffix,groups in assignments:
                did='QA-DASH-'+suffix
                c.execute('INSERT INTO certification_group_assignments VALUES(?,?,?,?,?,?,?)',
                          ('QA-GROUP-'+suffix,did,1,js(groups),'QA',self.admin,'2026-01-01T00:00:00Z'))
            c.execute('INSERT INTO certification_group_assignments VALUES(?,?,?,?,?,?,?)',
                      ('QA-GROUP-REMOVED','QA-DASH-00006',2,js([]),'QA',self.admin,'2026-01-02T00:00:00Z'))
            c.execute('INSERT INTO registry_links VALUES(?,?,?,?,?,?,?,?)',
                      ('QA-OLD-CERT','QA-DASH-00007',1,'KIEM_DINH',js({}),js({}),self.admin,'2026-01-01T00:00:00Z'))
        cert=Certification(self.r)
        for actor,filters in ((self.admin,{}),(self.admin,{'department_id':'QA-DEP'}),
                              (self.admin,{'site':'Cơ sở 2 (QA)'}),(IDS['reporter'],{})):
            result=self.dash.read(actor,{**filters,'view':'cert_unknown'})
            expected=cert.list(actor,{'inspection_group':'all','label':'unknown',**{k:v for k,v in filters.items() if k!='site'}})['rows']
            expected={r['device_id'] for r in expected if not filters.get('site') or r['data'].get('site')==filters['site']}
            actual={r['device_id'] for r in result['detail']['rows']}
            self.assertEqual(actual,expected);self.assertEqual(result['cert_unknown']['total'],len(expected))
            self.assertEqual(result['detail']['total'],len(expected));self.assertTrue(result['cert_unknown']['available'])
        self.assertEqual({r['device_id'] for r in self.read(view='cert_unknown')['detail']['rows']},
                         {'QA-DASH-00004','QA-DASH-00005','QA-DASH-00018'})

    def test_unknown_count_is_unavailable_without_group_feature_or_certification(self):
        from cmms.certification import GROUP_SCHEMA
        with connect(self.db) as c:c.executescript(GROUP_SCHEMA)
        result=Dashboard(self.r,inspection_groups_enabled=False).read(self.admin,{'view':'cert_unknown'})
        self.assertFalse(result['cert_unknown']['available']);self.assertIsNone(result['cert_unknown']['total'])
        self.assertIsNone(result['detail']['total'])
        with connect(self.db) as c:
            c.execute("DELETE FROM registry_meta WHERE key='department_policy'")
            c.execute("INSERT INTO registry_meta VALUES('restore_reconciliation',?)",(js({'policies':{'department_policy':'QA unavailable'}}),))
        result=self.read(view='cert_unknown')
        self.assertFalse(result['cert_unknown']['available']);self.assertIsNone(result['cert_unknown']['total'])

    def test_grouped_unknown_without_facts_does_not_add_a_query_per_device(self):
        from cmms.certification import GROUP_SCHEMA
        with connect(self.db) as c:c.executescript(GROUP_SCHEMA)
        def queries():
            statements=[]
            def traced(*args,**kwargs):
                c=connect(*args,**kwargs);c.set_trace_callback(statements.append);return c
            with patch('cmms.dashboard.connect',side_effect=traced):result=self.read()
            return len(statements),result['cert_unknown']['total']
        before,total=queries();self.assertEqual(total,0)
        with connect(self.db) as c:
            for i in range(4,16):
                c.execute('INSERT INTO certification_group_assignments VALUES(?,?,?,?,?,?,?)',
                          ('QA-SCALE-'+str(i),'QA-DASH-'+str(i).zfill(5),1,js(['medical']),'QA',self.admin,'2026-01-01T00:00:00Z'))
        after,total=queries();self.assertEqual(total,12);self.assertLessEqual(after-before,1)

    def test_summary_certificate_projection_retains_source_gates_without_document_details(self):
        from cmms.certification import Certification
        cert=Certification(self.r);did='QA-DASH-00000'
        with connect(self.db) as c:
            actor=self.r.cmms.actor(c,self.admin)
            full=cert.state(c,actor,did)
            with patch.object(self.r,'_document_access',side_effect=AssertionError('No document detail projection')):
                slim=cert.state(c,actor,did,include_documents=False)
            self.assertEqual(full['label'],slim['label']);self.assertEqual(full['nearest_expiry'],slim['nearest_expiry'])
            self.assertEqual([(s['scope'],s['label'],s['complete'],s['days_remaining']) for s in full['scopes']],
                             [(s['scope'],s['label'],s['complete'],s['days_remaining']) for s in slim['scopes']])
            with patch.object(cert,'file_ready',side_effect=Error('QA quarantined source')):
                blocked=cert.state(c,actor,did,include_documents=False)
            self.assertFalse(any(s['label']=='expired' for s in blocked['scopes']))

    def test_next_period_overdue_is_not_completion_backlog(self):
        from cmms.maintenance import Maintenance
        with connect(self.db) as c:
            source=dict(c.execute('SELECT * FROM maintenance_revisions LIMIT 1').fetchone())
            p=json.loads(source['payload_json']);p.update(status='COMPLETED',completed_on=self.f['instant'].date().isoformat())
            p['next_schedule'].update(confirmed=True,due_on='2020-01-01',reminder_days=[7])
            r={**source,'record_id':'QA-NEXT-ONLY','payload_json':js(p)}
            c.execute('INSERT INTO maintenance_revisions('+','.join(r)+') VALUES('+','.join('?' for _ in r)+')',list(r.values()))
            pm=Maintenance(self.r);row=pm.head(c,'QA-NEXT-ONLY');state,_=pm.evaluated(c,row)
            self.assertEqual(state['completion']['state'],'completed');self.assertEqual(state['next'][0]['state'],'overdue')
        self.assertNotIn('QA-NEXT-ONLY',{r['record_id'] for r in self.read(view='pm_overdue')['detail']['rows']})

    def test_count_snapshot_keeps_original_rows_when_new_work_arrives(self):
        original=self.dash._recheck
        def arrived(*args):
            with connect(self.db) as c:
                row=dict(c.execute("SELECT * FROM requests WHERE id='QA-REQ-SECOND'").fetchone());row['id']='QA-ARRIVED-AFTER-SNAPSHOT'
                c.execute('INSERT INTO requests('+','.join(row)+') VALUES('+','.join('?' for _ in row)+')',list(row.values()))
            return original(*args)
        with patch.object(self.dash,'_recheck',side_effect=arrived):result=self.read(view='requests')
        self.assertEqual(result['cards'][1]['value'],10);self.assertEqual(result['detail']['total'],10)
        self.assertEqual(self.read()['cards'][1]['value'],11)

    def test_conflicting_preliminary_claims_do_not_choose_an_arbitrary_device(self):
        with connect(self.db) as c:
            event=dict(c.execute("SELECT * FROM department_events WHERE request_id='QA-PRELIM'").fetchone())
            for i,did in enumerate(('QA-DASH-00000','QA-DASH-00023')):
                e={**event,'id':'QA-CONFLICT-'+str(i),'device_id':did,'kind':'problem'}
                c.execute('INSERT INTO department_events('+','.join(e)+') VALUES('+','.join('?' for _ in e)+')',list(e.values()))
        with self.assertRaises(Error) as e:self.dash.read(IDS['reporter'])
        self.assertEqual(e.exception.status,409)
        # An unrelated scope does not learn that this inaccessible request conflicts.
        with connect(self.db) as c:
            c.execute("UPDATE department_grants SET department_id='QA-DEP-3' WHERE actor_id=?",(IDS['reporter'],))
            c.execute("UPDATE auth_grant_details SET site='Cơ sở 2 (QA)' WHERE grant_id='GRANT-reporter'")
        self.assertEqual(self.dash.read(IDS['reporter'])['cards'][1]['value'],0)

    def test_open_queue_keeps_first_event_scope_and_ignores_archived_bindings(self):
        with connect(self.db) as c:
            event = dict(c.execute("SELECT * FROM department_events WHERE request_id='QA-PRELIM'").fetchone())
            for event_id, request_id, device_id in (
                    ('QA-CURRENT-BINDING', 'QA-PRELIM', 'QA-DASH-00000'),
                    ('QA-ARCHIVED-BINDING-A', 'QA-VOID', 'QA-DASH-00000'),
                    ('QA-ARCHIVED-BINDING-B', 'QA-VOID', 'QA-DASH-00023')):
                c.execute('INSERT INTO department_events VALUES(?,?,?,?,?,?,?,?,?,?,?)',
                          (event_id, device_id, request_id, 'QA-DEP-3', self.admin, 'problem',
                           None, event['recorded_at'], None, None, js({'site': 'Cơ sở 2 (QA)'})))
        filters = {'view': 'queue:CHO_XAC_DINH', 'site': 'QA-SITE', 'department_id': 'QA-DEP'}
        result = self.dash.read(IDS['reporter'], filters)
        self.assertEqual(result['detail']['total'], 1)
        self.assertEqual(
            [(row['request_id'], row['device_id']) for row in result['detail']['rows']],
            [('QA-PRELIM', 'QA-DASH-00000')],
        )
        exported = self.dash.read(self.admin, {**filters, 'offset': '50'}, export=True)
        self.assertEqual(exported['detail']['total'], 1)
        self.assertEqual(exported['detail']['rows'], result['detail']['rows'])
        self.assertEqual(exported['export_scopes'][0], {'site': 'QA-SITE', 'using_department_id': 'QA-DEP'})

    def test_scope_pairs_filters_unknown_and_no_financial_payload(self):
        reader=IDS['reporter']
        with connect(self.db) as c:
            c.execute("UPDATE auth_grant_details SET site='Cơ sở 2 (QA)' WHERE grant_id='GRANT-reporter'")
            c.execute("UPDATE department_grants SET department_id='QA-DEP-3' WHERE actor_id=?",(reader,))
        result=self.dash.read(reader)
        self.assertEqual(result['cards'][0]['value'],1)
        self.assertEqual(result['options']['sites'],['Cơ sở 2 (QA)'])
        self.assertEqual(self.dash.read(reader,{'site':'QA-SITE'})['cards'][0]['value'],0)
        self.assertNotIn('cost_amount',js(result));self.assertNotIn('finance',js(result));self.assertNotIn('payload_json',js(result))
        self.assertGreater(next(b['count'] for b in self.read()['lifecycle'] if b['key']=='lifecycle:UNKNOWN'),0)

    def test_final_recheck_rejects_revocation_and_current_device_transfer(self):
        original=self.dash._recheck
        def revoked(*args):
            with connect(self.db) as c:c.execute('UPDATE department_grants SET revoked=1 WHERE actor_id=?',(self.admin,))
            return original(*args)
        with patch.object(self.dash,'_recheck',side_effect=revoked),self.assertRaises(Error) as e:self.read()
        self.assertEqual(e.exception.status,403)

    def test_final_recheck_checks_scope_only_in_totals(self):
        original=self.dash._recheck
        def transfer(*args):
            with connect(self.db) as c:
                raw=c.execute("SELECT data_json FROM registry_devices WHERE device_id='QA-DASH-00023'").fetchone()[0]
                data=json.loads(raw);data['site']='QA-TRANSFERRED'
                c.execute("UPDATE registry_devices SET data_json=? WHERE device_id='QA-DASH-00023'",(js(data),))
            return original(*args)
        with patch.object(self.dash,'_recheck',side_effect=transfer),self.assertRaises(Error) as e:self.read(view='requests')
        self.assertEqual(e.exception.status,403)

    def test_revocation_after_first_recheck_batch_rejects_already_checked_scope(self):
        from cmms.auth import permissions_for
        from cmms.db import now
        reader=IDS['reporter']
        with connect(self.db) as c:
            # Exactly 500 rows in scope A, then a second batch in scope B.
            template=dict(c.execute("SELECT * FROM registry_devices WHERE device_id='QA-DASH-00000'").fetchone())
            c.execute('INSERT INTO department_grants VALUES(?,?,?,?,?,NULL,0)',('QA-RECHECK-B',reader,'QA-DEP-B',js(permissions_for('viewer')),now()))
            c.execute('INSERT INTO auth_grant_details VALUES(?,?,?,?)',('QA-RECHECK-B','viewer','QA-SITE','QA ONLY'))
            for group,count in [('A',483),('B',10)]:
                for i in range(count):
                    data=json.loads(template['data_json']);data['using_department_id']='QA-DEP' if group=='A' else 'QA-DEP-B'
                    did='QA-RECHECK-'+group+'-'+str(i).zfill(4)
                    c.execute('INSERT INTO registry_devices VALUES(?,NULL,?,1,?,?,?,?)',
                              (did,'QA-QR-'+did,template['state'],js(data),template['source_json'],template['recorded_at'] if group=='A' else '2099-01-01T00:00:00+00:00'))
        from cmms.department import scope_devices as actual_scope
        calls=[]
        def revoke_after_batch(c,actor,records):
            actual_scope(c,actor,records);calls.append(1)
            if len(calls)==2: # event scopes, then the first 500-device batch
                with connect(self.db) as writer:writer.execute("UPDATE department_grants SET revoked=1 WHERE id='GRANT-reporter'")
        with patch('cmms.dashboard.scope_devices',side_effect=revoke_after_batch),self.assertRaises(Error) as e:
            self.dash.read(reader)
        self.assertEqual(e.exception.status,403)

    def test_snapshot_survives_a_concurrent_staged_business_write(self):
        from concurrent.futures import ThreadPoolExecutor
        staged=threading.Event();start=threading.Event()
        def writer():
            self.assertTrue(start.wait(5))
            with connect(self.db) as c:
                c.execute('BEGIN IMMEDIATE')
                row=dict(c.execute("SELECT * FROM requests WHERE id='QA-REQ-SECOND'").fetchone());row['id']='QA-CONCURRENT-ARRIVAL'
                c.execute('INSERT INTO requests('+','.join(row)+') VALUES('+','.join('?' for _ in row)+')',list(row.values()))
                staged.set()
        real_connect=connect
        def traced(*args,**kwargs):
            c=real_connect(*args,**kwargs)
            def trace(sql):
                if sql.startswith('SELECT * FROM registry_devices ORDER'):
                    start.set();self.assertTrue(staged.wait(5))
            c.set_trace_callback(trace);return c
        with ThreadPoolExecutor(1) as pool:
            pending=pool.submit(writer)
            with patch('cmms.dashboard.connect',side_effect=traced):result=self.read(view='requests')
            pending.result(timeout=5)
        self.assertEqual(result['cards'][1]['value'],10);self.assertEqual(result['detail']['total'],10)
        self.assertEqual(self.read()['cards'][1]['value'],11)

    def test_transfer_after_scope_validation_rejects_old_totals(self):
        from cmms.department import scope_devices as actual_scope
        calls=[]
        def transferred(c,actor,records):
            actual_scope(c,actor,records);calls.append(1)
            if len(calls)==2:
                with connect(self.db) as writer:
                    data=json.loads(writer.execute("SELECT data_json FROM registry_devices WHERE device_id='QA-DASH-00000'").fetchone()[0])
                    data['site']='QA-OUTSIDE'
                    writer.execute("UPDATE registry_devices SET data_json=? WHERE device_id='QA-DASH-00000'",(js(data),))
        with patch('cmms.dashboard.scope_devices',side_effect=transferred),self.assertRaises(Error) as e:
            self.dash.read(IDS['reporter'])
        self.assertEqual(e.exception.status,403)

    def test_unknown_day_config_and_malformed_filters(self):
        for filters in ({'view':'money'},{'days':'-1'},{'days':'8'},{'offset':'1e6'}):
            with self.subTest(filters=filters),self.assertRaises(Error) as e:self.dash.read(self.admin,filters)
            self.assertEqual(e.exception.status,400)
        empty=self.read(site='QA-NO-MATCH')
        self.assertEqual([c['value'] for c in empty['cards']],[0,0,0,0])

    def test_paging_and_read_does_not_write(self):
        with connect(self.db) as c:before=list(c.iterdump())
        self.assertEqual(self.read(view='dossiers',offset='20')['detail']['rows'].__len__(),5)
        with connect(self.db) as c:self.assertEqual(before,list(c.iterdump()))

    def test_vietnam_day_boundary_matches_module_day(self):
        from cmms.department import Department
        for at,expected in [('2028-02-28T16:59:59+00:00','2028-02-28'),('2028-02-28T17:00:00+00:00','2028-02-29')]:
            instant=datetime.fromisoformat(at)
            result=Dashboard(self.r,lambda:instant).read(self.admin)
            self.assertEqual(result['today'],expected)
            with connect(self.db) as c:self.assertEqual(Department(self.r,lambda:instant).day(c),expected)

    request=http_helpers.CatalogImportHTTPTests.request

    def test_real_authenticated_http_route_and_private_cache(self):
        from app import make_handler
        self.server=ThreadingHTTPServer(('127.0.0.1',0),make_handler(self.db,storage=self.r.storage))
        thread=threading.Thread(target=self.server.serve_forever,daemon=True);thread.start()
        def close():self.server.shutdown();self.server.server_close();thread.join(2)
        self.addCleanup(close)
        status,_,_=self.request('/api/dashboard',user=None);self.assertIn(status,(401,403))
        status,result,headers=self.request('/api/dashboard?view=requests',user='qa-admin')
        self.assertEqual(status,200);self.assertEqual(result['detail']['total'],10)
        self.assertIn('no-store',headers.get('Cache-Control',''))

    def queued_read_rejects(self,change):
        from concurrent.futures import ThreadPoolExecutor
        from app import make_handler
        from cmms.auth import Auth
        self.server=ThreadingHTTPServer(('127.0.0.1',0),make_handler(self.db,storage=self.r.storage))
        thread=threading.Thread(target=self.server.serve_forever,daemon=True);thread.start()
        def close():self.server.shutdown();self.server.server_close();thread.join(2)
        self.addCleanup(close)
        for user in ('qa-admin','qa-reporter'):
            self.assertEqual(self.request('/api/dashboard',user=user)[0],200)
        occupied=threading.Event();release=threading.Event();authenticated=threading.Event()
        actual_read=Dashboard.read;actual_session=Auth.session
        def held(dashboard,actor_id,filters=None):
            if actor_id==self.admin:
                occupied.set()
                if not release.wait(5):raise AssertionError('Fixture release missing')
            return actual_read(dashboard,actor_id,filters)
        def observed(auth,*args,**kwargs):
            session=actual_session(auth,*args,**kwargs)
            if session and session['actor_id']==IDS['reporter']:authenticated.set()
            return session
        with patch.object(Dashboard,'read',held),patch.object(Auth,'session',observed),ThreadPoolExecutor(2) as pool:
            first=pool.submit(self.request,'/api/dashboard',user='qa-admin')
            self.assertTrue(occupied.wait(5))
            second=pool.submit(self.request,'/api/dashboard',user='qa-reporter')
            try:
                self.assertTrue(authenticated.wait(5))
                with connect(self.db) as c:c.execute(change,(IDS['reporter'],))
            finally:release.set()
            self.assertEqual(first.result(timeout=5)[0],200)
            self.assertIn(second.result(timeout=5)[0],(401,403))

    def test_waiting_http_read_rechecks_revoked_account_scope(self):
        self.queued_read_rejects('UPDATE department_grants SET revoked=1 WHERE actor_id=?')

    def test_waiting_http_read_rechecks_revoked_session_revision(self):
        self.queued_read_rejects('UPDATE auth_users SET revision=revision+1 WHERE actor_id=?')


if __name__=='__main__':unittest.main()
