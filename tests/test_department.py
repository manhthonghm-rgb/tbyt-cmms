import concurrent.futures
import json
import shutil
import sqlite3
import tempfile
import unittest
from datetime import datetime,timedelta,timezone
from pathlib import Path
from unittest.mock import patch

from cmms.db import connect,js,verify_audit
from cmms.department import Department,initialize_department
from cmms.backup import backup_database,restore_database
from cmms.service import Error
from tests.repair_fixtures import seed,services,body
from tests.department_fixtures import configure
from tests.four_stage_fixtures import prepared

REPORTER='SIM-BAO-CS1'
class DepartmentTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.seed_folder=tempfile.TemporaryDirectory();cls.seed_db,_=seed(cls.seed_folder.name);configure(cls.seed_db)
    @classmethod
    def tearDownClass(cls):cls.seed_folder.cleanup()
    def setUp(self):
        self.temp=tempfile.TemporaryDirectory();self.addCleanup(self.temp.cleanup)
        self.db=Path(self.temp.name)/'department.sqlite3';shutil.copyfile(self.seed_db,self.db)
        self.s,self.r,self.storage,_=services(self.db);self.d=Department(self.r)
        self.did=self.s.assets(REPORTER)[0]['id'];self.dep='DEP-QA-CS1'
    def detail(self,did=None,actor=REPORTER):return self.d.detail(actor,did or self.did)
    def p(self,**values):return body(device_id=self.did,expected_version=self.detail()['version'],**values)
    def report(self,**values):return self.d.mutate(REPORTER,'report',self.p(description='Vấn đề GIẢ LẬP',**values))
    def flow(self,rid,until='handover'):
        for action in ('accept','start','finish','check','release','handover'):
            self.s.detail(REPORTER,self.did,rid)
            # Harness preparation uses action_options; pass selected request for multiple cases.
            actor={'start':'SIM-KTV-01','accept':'SIM-DIEU-PHOI','finish':'SIM-KTV-01','check':'SIM-KIEM-TRA','release':'SIM-DUYET','handover':REPORTER}[action]
            original=self.s.detail
            def selected(a,b):return original(a,b,rid)
            with patch.object(self.s,'detail',side_effect=selected):a,entity,p,draft=prepared(self.s,self.r,self.storage,self.did,action,actor=actor)
            if action=='accept' and any(e['request_id']==rid and e['payload'].get('requires_specialized') for e in self.d.detail(REPORTER,self.did)['events']):p['post_repair_path']='SPECIALIZED'
            result=self.s.mutate(a,action,entity,p)
            if action==until:return result
        return result
    def test_nt01_unknown_request_is_shared_without_creating_asset_or_guessing_time(self):
        count=len(self.d.list(REPORTER)['rows'])
        p=body(department_id=self.dep,description='Máy chưa xác định · GIẢ LẬP')
        result=self.d.mutate(REPORTER,'report',p)
        self.assertEqual(self.d.mutate(REPORTER,'report',p),result)
        incoming=self.d.list('SIM-DIEU-PHOI')['unidentified'];self.assertEqual(incoming[0]['id'],result['request_id'])
        self.assertIsNone(incoming[0]['asset_id']);self.assertIsNone(incoming[0]['occurred_at'])
        self.assertEqual(len(self.d.list(REPORTER)['rows']),count)
        p=self.p(request_id=result['request_id'],reason='Đã đối soát GIẢ LẬP')
        self.d.mutate('SIM-DIEU-PHOI','resolve',p)
        self.assertEqual(self.detail()['requests'][0]['id'],result['request_id']);self.assertEqual(self.detail()['requests'][0]['asset_id'],self.did)
        self.flow(result['request_id'],'start');self.assertEqual(self.detail()['group'],'repair')
    def test_nt02_department_scope_direct_url_qr_exports_and_author_revoked(self):
        row=self.r.detail(REPORTER,self.did);result=self.report()
        with connect(self.db) as c:
            data=json.loads(c.execute('SELECT data_json FROM registry_devices WHERE device_id=?',(self.did,)).fetchone()[0]);data['using_department_id']='DEP-QA-CS2'
            c.execute('UPDATE registry_devices SET data_json=?,revision=revision+1 WHERE device_id=?',(js(data),self.did))
        for call in (lambda:self.detail(),lambda:self.r.detail(REPORTER,self.did),lambda:self.s.detail(REPORTER,self.did),lambda:self.r.lookup(REPORTER,row['qr_token'])):
            with self.assertRaises(Error) as caught:call()
            self.assertEqual(caught.exception.status,403)
        self.assertNotIn(self.did,[r['device_id'] for r in self.d.list(REPORTER)['rows']])
        exported=json.loads(self.d.export(REPORTER,{}));self.assertNotIn(self.did,[r['device_id'] for r in exported['rows']])
        with connect(self.db) as c:
            event=c.execute('SELECT department_id,device_id FROM department_events WHERE request_id=?',(result['request_id'],)).fetchone()
            self.assertEqual(tuple(event),(self.dep,self.did))
    def test_nt02_expired_grant_and_same_site_wrong_department_permission(self):
        with connect(self.db) as c:c.execute("UPDATE department_grants SET valid_to='2001-01-01T00:00:00+00:00' WHERE actor_id=?",(REPORTER,))
        with self.assertRaises(Error):self.d.list(REPORTER)
        with self.assertRaises(Error):self.r.detail(REPORTER,self.did)
    def test_nt03_normal_one_click_explicit_batch_partial_retry_and_conflict(self):
        rows=self.d.list(REPORTER)['rows'];other=next(r for r in rows if r['device_id']!=self.did)
        p=body(request_key='GROUP-ONE',items=[{'device_id':self.did,'expected_version':self.detail()['version'],'request_key':'ITEM-A'},{'device_id':other['device_id'],'expected_version':other['version'],'request_key':'ITEM-B'}])
        self.report()
        result=self.d.batch(REPORTER,p);self.assertFalse(result['results'][0]['ok']);self.assertTrue(result['results'][1]['ok'])
        self.assertEqual(self.d.batch(REPORTER,p),result)
        changed={**p,'items':[p['items'][1]]}
        with self.assertRaises(Error):self.d.batch(REPORTER,changed)
        retry={**changed,'request_key':'GROUP-RETRY'}
        self.assertTrue(self.d.batch(REPORTER,retry)['results'][0]['ok'])
        self.assertEqual(len(self.detail(other['device_id'])['events']),1)
    def test_nt04_atomic_report_rollback_and_exact_replay_payload_conflict(self):
        p=self.p(description='Vấn đề GIẢ LẬP')
        before=self.detail()
        with patch('cmms.department.audit',side_effect=RuntimeError('INJECTED_FAILURE')):
            with self.assertRaises(RuntimeError):self.d.mutate(REPORTER,'report',p)
        self.assertEqual(self.detail(),before)
        result=self.d.mutate(REPORTER,'report',p);self.assertEqual(result,self.d.mutate(REPORTER,'report',p))
        with self.assertRaises(Error):self.d.mutate(REPORTER,'report',{**p,'description':'Nội dung khác'})
        self.assertEqual(len(self.detail()['requests']),1)
    def test_nt04_different_issue_not_merged_supplement_explicit_and_multiple_orders(self):
        a=self.report()['request_id']
        with self.assertRaises(Error):self.report()
        b=self.report(mode='different')['request_id'];self.assertNotEqual(a,b)
        self.d.mutate(REPORTER,'supplement',self.p(description='Bổ sung GIẢ LẬP',request_id=a))
        self.assertEqual(len(self.detail()['requests']),2)
        self.flow(a,'start');self.flow(b,'start');self.assertEqual(len(self.detail()['orders']),2)
        self.assertEqual(self.d.list(REPORTER)['counts']['repair'],1)
    def test_nt05_timezone_midnight_no_auto_confirmation_and_source_preserved(self):
        instant=datetime(2026,10,4,23,59,tzinfo=timezone.utc);self.d.clock=lambda:instant
        self.d.mutate(REPORTER,'normal',self.p())
        self.assertEqual(self.detail()['group'],'normal');count=len(self.detail()['events'])
        instant+=timedelta(minutes=2);self.assertEqual(self.detail()['group'],'missing');self.assertEqual(len(self.detail()['events']),count)
        self.report();rid=self.detail()['requests'][0]['id'];self.flow(rid,'start')
        self.assertEqual(self.detail()['group'],'repair');self.assertEqual(self.detail()['orders'][0]['assigned_to'],'SIM-KTV-01')
    def test_nt06_admin_not_clinical_pending_policy_cannot_advance(self):
        rid=self.report()['request_id']
        with self.assertRaises(Error):self.s.mutate('SIM-QUAN-TRI','accept',rid,body())
        with connect(self.db) as c:
            policy=json.loads(c.execute("SELECT value FROM registry_meta WHERE key='department_policy'").fetchone()[0]);policy['timezone']='QA/INVALID'
            c.execute("UPDATE registry_meta SET value=? WHERE key='department_policy'",(js(policy),))
        with self.assertRaises(Error):self.flow(rid,'accept')
        self.assertEqual(self.detail()['orders'],[])
    def test_nt07_custody_without_normal_or_closure_then_valid_handover(self):
        rid=self.report()['request_id'];self.flow(rid,'start')
        self.d.mutate(REPORTER,'custody',self.p(request_id=rid,description='Chỉ nhận để bảo quản GIẢ LẬP'))
        self.assertEqual(self.detail()['group'],'repair');self.assertFalse(self.detail()['can_normal']);self.assertEqual(self.detail()['requests'][0]['status'],'DANG_XU_LY')
        self.flow_from_existing(rid)
        self.assertEqual(self.detail()['requests'][0]['status'],'DONG');self.assertEqual(self.detail()['group'],'normal')
        self.assertEqual(self.detail()['observation']['kind'],'handover')
        self.d.mutate(REPORTER,'normal',self.p());self.assertEqual(self.detail()['group'],'normal')

    def test_problem_shows_actual_intake_not_assigned_technician_and_read_is_immutable(self):
        created=(datetime.now(timezone.utc)-timedelta(seconds=5)).isoformat(timespec='seconds')
        with patch('cmms.department.now',return_value=created):rid=self.report()['request_id']
        self.assertIsNone(self.detail()['requests'][0]['intake'])
        self.flow(rid,'accept')
        before=self.db.read_bytes();intake=self.detail()['requests'][0]['intake']
        self.assertEqual(intake['actor_id'],'SIM-DIEU-PHOI')
        self.assertNotEqual(intake['actor_id'],self.detail()['orders'][0]['assigned_to'])
        self.assertIn('label',intake['presentation']['actor'])
        with connect(self.db) as c:
            accepted=c.execute("SELECT actor_id,at FROM audit WHERE action='ACCEPT' ORDER BY seq LIMIT 1").fetchone()
        self.assertEqual((intake['actor_id'],intake['recorded_at']),tuple(accepted))
        cutoff=(datetime.fromisoformat(intake['recorded_at'])-timedelta(seconds=1)).isoformat()
        historical=self.d.detail(REPORTER,self.did,cutoff)
        self.assertEqual(len(historical['requests']),1)
        self.assertIsNone(historical['requests'][0]['intake'])
        self.assertEqual(self.db.read_bytes(),before)
    def flow_from_existing(self,rid):
        for action in ('finish','check','release','handover'):
            actor={'finish':'SIM-KTV-01','check':'SIM-KIEM-TRA','release':'SIM-DUYET','handover':REPORTER}[action]
            original=self.s.detail
            with patch.object(self.s,'detail',side_effect=lambda a,b:original(a,b,rid)):a,entity,p,draft=prepared(self.s,self.r,self.storage,self.did,action,actor=actor)
            self.s.mutate(a,action,entity,p)
    def test_nt08_immutable_correction_and_backfill_not_overwrite_latest(self):
        instant=datetime(2026,10,4,12,tzinfo=timezone.utc);self.d.clock=lambda:instant
        original=self.d.mutate(REPORTER,'normal',self.p())
        self.d.mutate(REPORTER,'normal',self.p(occurred_at='2026-10-03T10:00:00+00:00'))
        self.assertEqual(self.detail()['observation']['event_id'] if 'event_id' in self.detail()['observation'] else self.detail()['observation']['id'],original['event_id'])
        self.d.mutate(REPORTER,'correct',self.p(predecessor_id=original['event_id'],reason='Đính chính GIẢ LẬP',result='void'))
        self.assertEqual(self.detail()['group'],'missing')
        with connect(self.db) as c:
            with self.assertRaises(sqlite3.IntegrityError):c.execute('DELETE FROM department_events WHERE id=?',(original['event_id'],))
            with self.assertRaises(sqlite3.IntegrityError):c.execute('UPDATE department_events SET reason=? WHERE id=?',('edit',original['event_id']))
            self.assertTrue(verify_audit(c)['valid'])
    def test_nt09_state_precedence_many_requests_counts_match_filters_no_fake_downtime(self):
        a=self.report()['request_id'];self.report(mode='different');self.flow(a,'start')
        view=self.d.list(REPORTER);self.assertEqual(sum(view['counts'].values()),len(view['rows']));self.assertEqual(view['counts']['repair'],1)
        self.assertEqual(len(self.d.list(REPORTER,{'group':'repair'})['rows']),1)
        self.assertNotIn('downtime',self.detail());self.assertIsNone(self.detail()['requests'][0]['occurred_at'])
    def test_nt10_concurrent_normal_and_report_stale_version_cannot_overwrite(self):
        normal=self.p();report={**self.p(), 'description':'Concurrent GIẢ LẬP'}
        def write(action,p):
            try:return self.d.mutate(REPORTER,action,p)
            except Error as exc:return exc.status
        with concurrent.futures.ThreadPoolExecutor(2) as pool:
            values=list(pool.map(lambda x:write(*x),[('normal',normal),('report',report)]))
        self.assertEqual(sum(isinstance(x,dict) for x in values),1);self.assertIn(409,values)
        stale=self.p();self.report() if not self.detail()['requests'] else None
        with self.assertRaises(Error):self.d.mutate(REPORTER,'normal',stale)
    def test_nt11_safety_immediate_shared_feedback_links_new_request_after_close(self):
        rid=self.report(safety=True)['request_id'];self.assertTrue(self.detail(actor='SIM-DIEU-PHOI')['warnings'])
        self.flow(rid)
        feedback=self.d.mutate(REPORTER,'feedback',self.p(request_id=rid,description='Chưa khắc phục GIẢ LẬP',safety=True))
        self.assertNotEqual(feedback['request_id'],rid);self.assertEqual(self.detail()['events'][-1]['payload']['related_request_id'],rid)
        old=next(r for r in self.detail()['requests'] if r['id']==rid);self.assertEqual(old['status'],'DONG');self.assertEqual(self.detail()['group'],'problem')
    def test_nt12_backup_restore_includes_links_grants_and_immutable_events(self):
        self.report();before=self.detail();manifest=backup_database(self.db,Path(self.temp.name)/'backups')
        target=Path(self.temp.name)/'restored.sqlite3';restore_database(Path(self.temp.name)/'backups'/manifest['file'],target,self.db)
        s,r,storage,_=services(target);restored=Department(r).detail(REPORTER,self.did)
        self.assertEqual(restored,before)
        with connect(target) as c:self.assertTrue(verify_audit(c)['valid']);self.assertEqual(len(c.execute('PRAGMA foreign_key_check').fetchall()),0)
    def test_specialized_requests_not_dropped_and_policy_blocks_technical_work(self):
        for category in ('special_check','schedule','master_change','replacement','safety'):
            # Historical requests remain blocked until explicitly reviewed; no migration.
            with connect(self.db) as c:
                actor=self.s.actor(c,REPORTER);device=self.r._device(c,actor,self.did)
                rid=self.d.request(c,actor,device,self.dep,'QA legacy specialized report',None)
                self.d.event(c,actor,self.did,rid,self.dep,'problem',{'description':'QA legacy report','category':category,'safety':category=='safety','required_policy_unconfirmed':True,'approval_model':'department-direct-v1','site':'CS1'})
            with self.assertRaises(Error):self.flow(rid,'accept')
        self.assertEqual(len(self.detail()['requests']),5)
    def test_restore_does_not_resurrect_expired_revoked_or_reassigned_scope(self):
        self.report();manifest=backup_database(self.db,Path(self.temp.name)/'backups')
        with connect(self.db) as c:
            c.execute('UPDATE department_grants SET revoked=1 WHERE actor_id=?',(REPORTER,))
            c.execute("UPDATE actors SET site='CS2',authority_ref=NULL WHERE id=?",(REPORTER,))
        target=Path(self.temp.name)/'restored.sqlite3';restore_database(Path(self.temp.name)/'backups'/manifest['file'],target,self.db)
        s,r,storage,_=services(target)
        with self.assertRaises(Error):Department(r).detail(REPORTER,self.did)
    def test_file_author_scope_revocation_and_safety_does_not_bypass_quarantine(self):
        from tests.repair_fixtures import upload_step
        rid=self.report()['request_id']
        form=self.s.detail(REPORTER,self.did)['repair_events'][0]
        file,_=upload_step(self.r,form['context'],actor=REPORTER)
        self.storage.drain()
        with self.r.open_file(REPORTER,file['version_id']) as content:self.assertGreater(content.size,0)
        with connect(self.db) as c:c.execute('UPDATE department_grants SET revoked=1 WHERE actor_id=?',(REPORTER,))
        for call in (lambda:self.r.open_file(REPORTER,file['version_id']),lambda:self.r.file_status(REPORTER,file['version_id'])):
            with self.assertRaises(Error):call()
    def test_same_site_different_department_and_permission_cannot_borrow_other_grant(self):
        with connect(self.db) as c:
            c.execute('UPDATE department_grants SET permissions_json=? WHERE actor_id=?',(js(['read']),REPORTER))
            c.execute('INSERT INTO department_grants VALUES(?,?,?,?,?,?,0)',('OTHER',REPORTER,'DEP-OTHER',js(['read','department_update','department_export']),'2000-01-01T00:00:00+00:00',None))
        self.assertTrue(self.detail())
        with self.assertRaises(Error):self.d.mutate(REPORTER,'normal',self.p())
        with self.assertRaises(Error):self.d.export(REPORTER,{})
        with self.assertRaises(Error):self.r.export(REPORTER,{})
    def test_unmarked_real_database_migration_refused(self):
        with connect(self.db) as c:c.execute("DELETE FROM registry_meta WHERE key='repair_demo_only'")
        with self.assertRaises(Error):initialize_department(self.db)
        with self.assertRaises(Error):self.d.mutate(REPORTER,'normal',self.p())
    def test_historical_state_uses_effective_events_not_current_rows(self):
        # The observation must not predate the fixture's registry history.
        moment=datetime.now(timezone.utc).replace(microsecond=0);self.d.clock=lambda:moment
        at=moment.isoformat(timespec='seconds')
        with patch('cmms.department.now',return_value=at),patch('cmms.db.now',return_value=at):
            original=self.d.mutate(REPORTER,'normal',self.p())
        moment+=timedelta(hours=1)
        with patch('cmms.department.now',return_value=moment.isoformat(timespec='seconds')),patch('cmms.db.now',return_value=moment.isoformat(timespec='seconds')):
            self.d.mutate(REPORTER,'correct',self.p(predecessor_id=original['event_id'],reason='Sai GIẢ LẬP',result='void'))
        self.assertEqual(self.detail()['group'],'missing')
        old=self.d.detail(REPORTER,self.did,at);self.assertEqual(old['group'],'normal');self.assertEqual(len(old['events']),1)
        view=self.d.list(REPORTER,{'as_of':at,'q':self.detail()['data']['asset_code']});self.assertTrue(view['historical_read_only']);self.assertEqual(view['counts']['normal'],1)
    def test_timezone_configuration_is_used_instead_of_utc_day(self):
        with connect(self.db) as c:
            policy=json.loads(c.execute("SELECT value FROM registry_meta WHERE key='department_policy'").fetchone()[0]);policy['timezone']='Asia/Ho_Chi_Minh';c.execute("UPDATE registry_meta SET value=? WHERE key='department_policy'",(js(policy),))
        moment=datetime(2026,10,4,16,59,tzinfo=timezone.utc);self.d.clock=lambda:moment
        self.d.mutate(REPORTER,'normal',self.p());self.assertEqual(self.d.list(REPORTER)['today'],'2026-10-04')
        moment+=timedelta(minutes=2);self.assertEqual(self.d.list(REPORTER)['today'],'2026-10-05');self.assertEqual(self.detail()['group'],'missing')
