"""Synthetic maintenance acceptance: immutable records, scope, clocks and actual counters."""
import io
import json
import sqlite3
import tempfile
import unittest
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest.mock import patch

from cmms.db import connect, js, verify_audit
from cmms.maintenance import Maintenance, initialize_maintenance
from cmms.service import Error
from tests.integration_fixtures import configure
from tests.repair_fixtures import seed, services, body

DISPATCH='SIM-DIEU-PHOI';TECH='SIM-KTV-01';CHECK='SIM-KIEM-TRA';RELEASE='SIM-DUYET';ADMIN='SIM-QUAN-TRI'


class MaintenanceTests(unittest.TestCase):
    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory();self.db,_=seed(Path(self.tmp.name));configure(self.db);initialize_maintenance(self.db)
        self.s,self.r,self.storage,self.scanner=services(self.db)
        self.instant=datetime(2028,2,28,17,tzinfo=timezone.utc);self.pm=Maintenance(self.r,lambda:self.instant)
        with connect(self.db) as c:
            p=json.loads(c.execute("SELECT value FROM registry_meta WHERE key='department_policy'").fetchone()[0]);p['timezone']='Asia/Ho_Chi_Minh'
            c.execute("UPDATE registry_meta SET value=? WHERE key='department_policy'",(js(p),))
        self.device=next(d for d in self.r.list(ADMIN) if d['data']['site']=='CS1');self.did=self.device['device_id']

    def tearDown(self):self.tmp.cleanup()

    def test_list_keeps_device_options_order_lifecycle_and_scope_with_bounded_reads(self):
        from cmms.lifecycle import projection
        self.plan()
        expected=[]
        with connect(self.db) as c:
            current=self.s.actor(c,ADMIN)
            for row in c.execute("SELECT device_id FROM registry_devices WHERE state<>'CANCELLED' ORDER BY device_id"):
                device=self.r._device(c,current,row[0])
                expected.append({'device_id':row[0],'data':device['data'],'lifecycle':projection(c,row[0])})
        with patch.object(self.r,'_device',wraps=self.r._device) as reads:
            result=self.pm.list(ADMIN)
        self.assertEqual(result['devices'],expected)
        self.assertEqual(result['total'],1)
        self.assertLessEqual(reads.call_count,len(result['rows'])+1)

    def test_list_lifecycle_queries_stay_bounded_for_device_options(self):
        from cmms.db import Connection
        original=Connection.execute;queries=[]
        def execute(c,sql,*args,**kwargs):
            if 'lifecycle_events' in sql:queries.append(sql)
            return original(c,sql,*args,**kwargs)
        with patch.object(Connection,'execute',execute):result=self.pm.list(ADMIN)
        self.assertGreater(len(result['devices']),20)
        self.assertLessEqual(len(queries),3)
        self.assertIsNot(result['devices'][0]['lifecycle'],result['devices'][1]['lifecycle'])

    def test_list_rechecks_committed_revocation_and_device_move(self):
        original=self.pm.assignees
        with connect(self.db) as c:c.execute('PRAGMA journal_mode=WAL')
        for change in ('scope','revoke'):
            actor='SIM-BAO-CS1' if change=='scope' else TECH
            with self.subTest(change=change):
                with connect(self.db) as c:
                    c.execute('UPDATE department_grants SET revoked=0 WHERE actor_id=?',(TECH,))
                    c.execute('UPDATE registry_devices SET data_json=? WHERE device_id=?',(js(self.device['data']),self.did))
                self.assertIn(self.did,[d['device_id'] for d in self.pm.list(actor)['devices']])
                def changed(*args,**kwargs):
                    result=original(*args,**kwargs)
                    with connect(self.db) as c:
                        if change=='scope':c.execute('UPDATE registry_devices SET data_json=? WHERE device_id=?',(js({**self.device['data'],'site':'CS2'}),self.did))
                        else:c.execute('UPDATE department_grants SET revoked=1 WHERE actor_id=?',(TECH,))
                    return result
                with patch.object(self.pm,'assignees',side_effect=changed):
                    with self.assertRaises(Error) as caught:self.pm.list(actor)
                self.assertEqual(caught.exception.status,403)

    def plan(self,**fields):
        return self.pm.mutate(DISPATCH,'plan',body(device_id=self.did,expected_revision=0,fields={
            'kind':'BOTH','anticipated_on':'2028-02-28','due_on':'2028-03-07','schedule_source':'QA maintenance plan',
            'assignee_id':TECH,'performer_unit':'QA unit','procedure_ref':'QA procedure, no clinical specification',
            'release_required':True,'reminder_days':[7,2],**fields}))

    def mutate(self,row,action,fields=None,actor=None,**extra):
        actors={'edit':DISPATCH,'confirm_schedule':DISPATCH,'check':CHECK,'release':RELEASE}
        return self.pm.mutate(actor or actors.get(action,TECH),action,body(device_id=self.did,record_id=row['record_id'],expected_revision=row['revision'],fields=fields or {},**extra))

    def record(self,row,actor=TECH):return self.pm.record(actor,row['record_id'])

    def confirm(self,row,next=False):return self.mutate(row,'confirm_schedule',{'completion':True,'next':next})

    def complete(self,row,**fields):
        return self.mutate(row,'complete',{'started_on':'2028-02-28','completed_on':'2028-02-29',
            'work_done':'QA work','before_condition':'QA before','after_result':'QA after',**fields})

    def meter(self,kind,value,revision=0,**fields):
        return self.pm.mutate(TECH,'meter',body(device_id=self.did,expected_revision=revision,
            fields={'kind':kind,'value':value,'observed_at':self.instant.isoformat(),'source_ref':'QA actual reading',**fields}))

    def file(self,device=None):
        d=device or self.device;data=b'MAINTENANCE SYNTHETIC EVIDENCE\n'*100
        result=self.r.upload_stream(ADMIN,body(file_name='maintenance-QA.txt',title='QA maintenance evidence',classification='DOCUMENT',
            metadata={'source_ref':'QA only'},devices=[{'device_id':d['device_id'],'expected_revision':d['revision']}]),io.BytesIO(data),len(data))
        self.storage.drain();return {k:result[k] for k in ('document_id','version_id')}

    def test_append_only_one_occurrence_revisions_and_shared_identity(self):
        r=self.plan();r=self.mutate(r,'update',{'started_on':'2028-02-28','work_done':'First entry'})
        d=self.pm.detail(TECH,self.did);self.assertEqual(len(d['records']),1);item=self.record(r)
        self.assertEqual(len(item['revisions']),2);self.assertEqual(item['device_snapshot']['data']['serial_number'],self.device['data']['serial_number'])
        self.assertIsNone(item['revisions'][1]['payload']['work_done']);self.assertEqual(item['payload']['status'],'IN_PROGRESS')
        with connect(self.db) as c:
            for sql in ('DELETE FROM maintenance_revisions','UPDATE maintenance_revisions SET revision=4'):
                with self.assertRaises(sqlite3.IntegrityError):c.execute(sql)
            self.assertTrue(verify_audit(c)['valid']);self.assertFalse(c.execute('PRAGMA foreign_key_check').fetchall())

    def test_expected_revision_and_idempotent_retry(self):
        p=body(device_id=self.did,expected_revision=0,fields={'kind':'MAINTENANCE','assignee_id':TECH})
        first=self.pm.mutate(DISPATCH,'plan',p);self.assertEqual(first,self.pm.mutate(DISPATCH,'plan',p));self.assertEqual(self.pm.list(TECH)['total'],1)
        with self.assertRaises(Error):self.pm.mutate(DISPATCH,'plan',{**p,'fields':{**p['fields'],'kind':'BOTH'}})
        updated=self.mutate(first,'update',{'work_done':'A'})
        with self.assertRaises(Error) as e:self.mutate(first,'update',{'work_done':'B'})
        self.assertEqual(e.exception.status,409);self.assertEqual(self.record(updated)['payload']['work_done'],'A')

    def test_simultaneous_update_has_one_winner(self):
        r=self.plan()
        def update(value):
            try:self.mutate(r,'update',{'work_done':value});return 'OK'
            except Error as e:return e.status
        with ThreadPoolExecutor(2) as pool:results=list(pool.map(update,['A','B']))
        self.assertCountEqual(results,['OK',409]);self.assertEqual(len(self.record(r)['revisions']),2)

    def test_transaction_failure_has_no_partial_revision_or_receipt(self):
        r=self.plan();p=body(device_id=self.did,record_id=r['record_id'],expected_revision=1,fields={'work_done':'QA'})
        with patch('cmms.maintenance.audit',side_effect=RuntimeError('injected')):
            with self.assertRaises(RuntimeError):self.pm.mutate(TECH,'update',p)
        self.assertEqual(self.record(r)['revision'],1)
        with connect(self.db) as c:self.assertFalse(c.execute('SELECT 1 FROM mutation_receipts WHERE request_key=?',(p['request_key'],)).fetchone())
        self.pm.mutate(TECH,'update',p);self.assertEqual(self.record(r)['revision'],2)

    def test_permissions_scope_assignee_and_replay_rechecked(self):
        r=self.plan()
        with self.assertRaises(Error):self.mutate(r,'update',{'work_done':'X'},actor=CHECK)
        with self.assertRaises(Error):self.pm.record('SIM-BAO-CS2',r['record_id'])
        self.assertEqual(self.pm.list('SIM-BAO-CS2')['total'],0)
        with self.assertRaises(Error):self.plan(assignee_id='SIM-BAO-CS1')
        with connect(self.db) as c:
            c.execute("INSERT INTO actors VALUES('QA-OTHER','QA other','technician',NULL,NULL,1,1)")
            c.execute("INSERT INTO department_grants VALUES('QA-G','QA-OTHER','*',?,'2000-01-01T00:00:00+00:00',NULL,0)",(js(['read','finish']),))
        with self.assertRaises(Error):self.mutate(r,'update',{'work_done':'X'},actor='QA-OTHER')
        p=body(device_id=self.did,record_id=r['record_id'],expected_revision=1,fields={'work_done':'QA'})
        self.pm.mutate(TECH,'update',p)
        with connect(self.db) as c:c.execute('UPDATE department_grants SET revoked=1 WHERE actor_id=?',(TECH,))
        with self.assertRaises(Error):self.pm.mutate(TECH,'update',p)
        with self.assertRaises(Error):self.pm.reminders(TECH)

    def test_server_managed_states_reject_injection(self):
        r=self.plan()
        for field in ('status','check','release','schedule_confirmed','device_snapshot','entered_by'):
            with self.subTest(field=field),self.assertRaises(Error):self.mutate(r,'update',{field:True})
        with self.assertRaises(Error):self.mutate(r,'update',{'next_schedule':{'confirmed':True}})
        with self.assertRaises(Error):self.mutate(r,'update',{'open_findings':[{'text':'X','status':'RESOLVED'}]})
        for fields in ({'next_schedule':False},{'next_schedule':[]},{'next_schedule':{'due_hours':10**400}}, {'open_findings':[{'id':0,'text':'X'}]}):
            with self.subTest(fields=fields),self.assertRaises(Error):self.mutate(r,'update',fields)

    def test_date_validation_and_no_invented_schedule(self):
        r=self.plan(anticipated_on=None,due_on=None,schedule_source=None,reminder_days=[])
        item=self.record(r);self.assertEqual(item['state']['completion']['state'],'unscheduled');self.assertFalse(self.pm.reminders(TECH)['items'])
        with self.assertRaises(Error):self.confirm(r)
        for f in ({'due_on':'2028-02-27'},{'due_on':'2027-02-29'},{'anticipated_on':7},{'reminder_days':[-1]},{'reminder_days':[True]},{'reminder_days':[7,7]}):
            with self.subTest(f=f),self.assertRaises(Error):self.plan(**f)
        r=self.plan()
        with self.assertRaises(Error):self.complete(r,completed_on='2028-03-01')
        with self.assertRaises(Error):self.complete(r,completed_on='2028-02-27')

    def test_deadline_timezone_thresholds_and_completed_stops(self):
        r=self.plan();self.assertEqual(self.pm.list(TECH)['today'],'2028-02-29');self.assertFalse(self.pm.reminders(TECH)['items']);r=self.confirm(r)
        for delta,state,remaining in ((0,'soon',7),(5,'soon',2),(7,'due',0),(8,'overdue',-1)):
            self.instant=datetime(2028,2,28,17,tzinfo=timezone.utc)+timedelta(days=delta)
            items=self.pm.reminders(TECH)['items'];self.assertEqual(len(items),1);self.assertEqual(items[0]['state'],state);self.assertEqual(items[0]['remaining'],remaining)
        self.assertEqual(self.pm.reminders(TECH)['items'],self.pm.reminders(TECH)['items']);self.assertFalse(self.pm.reminders(DISPATCH)['items'])
        r=self.complete(r);self.assertEqual(self.record(r)['state']['completion']['state'],'completed');self.assertFalse(self.pm.reminders(TECH)['items'])

    def test_calendar_year_rollover(self):
        self.instant=datetime(2027,12,31,17,tzinfo=timezone.utc)
        r=self.plan(anticipated_on=None,due_on='2028-01-01');self.confirm(r)
        self.assertEqual(self.pm.reminders(TECH)['today'],'2028-01-01');self.assertEqual(self.pm.reminders(TECH)['items'][0]['state'],'due')

    def test_confirmed_schedule_correction_requires_reason_and_reconfirmation(self):
        r=self.confirm(self.plan())
        with self.assertRaises(Error):self.mutate(r,'edit',{'due_on':'2028-03-08'})
        r=self.mutate(r,'edit',{'due_on':'2028-03-08'},reason='QA rescheduling')
        self.assertFalse(self.record(r)['payload']['schedule_confirmed']);self.assertFalse(self.pm.reminders(TECH)['items'])
        self.confirm(r);self.assertEqual(self.record(r)['state']['completion']['state'],'later')

    def test_finish_check_and_release_are_independent(self):
        r=self.plan();asset=self.device['legacy_asset_id']
        with connect(self.db) as c:before=c.execute('SELECT sim_state FROM assets WHERE id=?',(asset,)).fetchone()[0]
        r=self.complete(r);item=self.record(r);self.assertEqual(item['payload']['status'],'COMPLETED');self.assertEqual(item['state']['release'],'PENDING')
        with self.assertRaises(Error):self.mutate(r,'release',{'decision':'ALLOWED','notes':'QA','authority_ref':'PILOT-QUYEN-MO-PHONG-v1'})
        r=self.mutate(r,'check',{'result':'PASSED','notes':'QA verified'})
        with self.assertRaises(Error):self.mutate(r,'release',{'decision':'ALLOWED','notes':'QA','authority_ref':'wrong'})
        r=self.mutate(r,'release',{'decision':'ALLOWED','notes':'QA release','authority_ref':'PILOT-QUYEN-MO-PHONG-v1'})
        self.assertEqual(self.record(r)['state']['release'],'ALLOWED')
        with connect(self.db) as c:self.assertEqual(c.execute('SELECT sim_state FROM assets WHERE id=?',(asset,)).fetchone()[0],before)
        with self.assertRaises(Error):self.mutate(r,'update',{'work_done':'overwrite'})
        r=self.mutate(r,'correct',{'work_done':'QA correction'},reason='Correct typo')
        self.assertIsNone(self.record(r)['payload']['check']);self.assertIsNone(self.record(r)['payload']['release']);self.assertEqual(len(self.record(r)['revisions']),5)

    def test_verified_same_person_cannot_check_or_release(self):
        r=self.complete(self.plan())
        with connect(self.db) as c:c.execute('UPDATE actor_identities SET person_id=(SELECT person_id FROM actor_identities WHERE actor_id=?) WHERE actor_id=?',(TECH,CHECK))
        with self.assertRaises(Error):self.mutate(r,'check',{'result':'PASSED','notes':'QA'})
        with connect(self.db) as c:c.execute('UPDATE actor_identities SET person_id=? WHERE actor_id=?',('QA independent',CHECK))
        r=self.mutate(r,'check',{'result':'PASSED','notes':'QA'})
        with connect(self.db) as c:c.execute('UPDATE actor_identities SET person_id=(SELECT person_id FROM actor_identities WHERE actor_id=?) WHERE actor_id=?',(CHECK,RELEASE))
        with self.assertRaises(Error):self.mutate(r,'release',{'decision':'ALLOWED','notes':'QA','authority_ref':'PILOT-QUYEN-MO-PHONG-v1'})

    def test_findings_survive_completion_and_schedule_fulfillment(self):
        r=self.plan(open_findings=[{'text':'QA unresolved'}]);fid=self.record(r)['payload']['open_findings'][0]['id'];r=self.complete(r)
        self.assertEqual(self.pm.reminders(TECH)['items'][0]['type'],'finding')
        with self.assertRaises(Error):self.mutate(r,'correct',{'open_findings':[]},reason='Cannot erase')
        r=self.mutate(r,'check',{'result':'PASSED','notes':'QA'})
        with self.assertRaises(Error):self.mutate(r,'release',{'decision':'ALLOWED','notes':'QA','authority_ref':'PILOT-QUYEN-MO-PHONG-v1'})
        self.assertEqual(len(self.pm.detail(TECH,self.did)['summary']['open_findings']),1)
        r=self.mutate(r,'resolve_finding',{'finding_id':fid,'resolution':'QA handled'})
        self.assertFalse(self.pm.reminders(TECH)['items']);self.assertFalse(self.pm.detail(TECH,self.did)['summary']['open_findings']);self.assertIsNone(self.record(r)['payload']['check'])

    def test_next_schedule_unknown_meter_explicit_threshold_and_linked_completion(self):
        r=self.plan(next_schedule={'due_on':'2028-03-01','due_hours':100,'due_cycles':20,'source_ref':'QA source',
            'reminder_days':[2],'reminder_hours':[5],'reminder_cycles':[3]})
        r=self.confirm(r,True);self.assertEqual(self.record(r)['state']['next'][1]['state'],'pending_completion');r=self.complete(r)
        item=self.record(r);self.assertEqual(item['state']['next'][1]['state'],'unknown');self.assertIsNone(item['state']['next'][1]['remaining'])
        self.assertEqual([x['dimension'] for x in self.pm.reminders(TECH)['items']],['date'])
        self.meter('HOURS',95);self.meter('CYCLES',20)
        items=self.pm.reminders(TECH)['items'];self.assertCountEqual([x['state'] for x in items],['soon','soon','due']);self.assertEqual(len({x['key'] for x in items}),3)
        nxt=self.plan(follows_record_id=r['record_id'])
        with self.assertRaises(Error):self.plan(follows_record_id=r['record_id'])
        self.assertEqual(len(self.pm.detail(TECH,self.did)['summary']['next_schedules']),1)
        self.complete(nxt);self.assertFalse(self.pm.detail(TECH,self.did)['summary']['next_schedules']);self.assertTrue(all(s['state']=='fulfilled' for s in self.record(r)['state']['next']))
        self.assertFalse(self.pm.reminders(TECH)['items'])

    def test_next_confirmation_requires_source_and_no_default_threshold(self):
        r=self.plan(next_schedule={'due_on':'2028-03-01'})
        with self.assertRaises(Error):self.confirm(r,True)
        r=self.mutate(r,'edit',{'next_schedule':{'due_on':'2028-03-01','source_ref':'QA'}});r=self.confirm(r,True);r=self.complete(r)
        self.assertFalse(self.pm.reminders(TECH)['items'])
        self.instant+=timedelta(days=1);self.assertEqual(self.record(r)['state']['next'][0]['state'],'due');self.assertFalse(self.pm.reminders(TECH)['items'])
        r=self.mutate(r,'edit',{'next_schedule':{'due_on':'2028-03-01','source_ref':'QA','reminder_days':[0]}},reason='QA explicit reminder')
        r=self.confirm(r,True);self.assertEqual(self.pm.reminders(TECH)['items'][0]['state'],'due')

    def test_deadline_without_configured_milestone_is_display_only(self):
        r=self.confirm(self.plan(due_on='2028-02-29',reminder_days=[]))
        self.assertEqual(self.record(r)['state']['completion']['state'],'due');self.assertFalse(self.pm.reminders(TECH)['items'])
        self.instant+=timedelta(days=1)
        self.assertEqual(self.record(r)['state']['completion']['state'],'overdue');self.assertFalse(self.pm.reminders(TECH)['items'])
        r=self.mutate(r,'edit',{'reminder_days':[0]},reason='QA selected due reminder');self.confirm(r)
        self.assertEqual(self.pm.reminders(TECH)['items'][0]['state'],'overdue')

    def test_actual_meter_monotonic_revision_source_and_immutable(self):
        self.meter('HOURS',10)
        for kw in ({'value':9,'observed_at':(self.instant+timedelta(seconds=1)).isoformat()}, {'value':11}, {'value':float('nan')}, {'value':11,'source_ref':''}):
            with self.subTest(kw=kw),self.assertRaises(Error):self.meter('HOURS',kw.pop('value'),1,**kw)
        self.instant+=timedelta(seconds=1);self.meter('HOURS',10,1)
        with self.assertRaises(Error):self.meter('CYCLES',1.5)
        self.meter('CYCLES',0)
        self.assertEqual(self.pm.detail(TECH,self.did)['meters']['CYCLES']['value'],0)
        with connect(self.db) as c:
            with self.assertRaises(sqlite3.IntegrityError):c.execute('DELETE FROM maintenance_readings')

    def test_latest_completion_uses_actual_date_not_entry_order(self):
        latest=self.complete(self.plan());old=self.complete(self.plan(),started_on='2028-02-20',completed_on='2028-02-21')
        s=self.pm.detail(TECH,self.did)['summary'];self.assertEqual(s['latest_completed']['record_id'],latest['record_id']);self.assertEqual(s['counts']['COMPLETED'],2)
        self.assertNotEqual(s['latest_completed']['record_id'],old['record_id'])

    def test_attachments_correct_device_safe_version_and_finance_redaction(self):
        f=self.file();r=self.plan(attachments=[f],cost_amount='000123.50',cost_currency='VND',parts=[{'name':'QA component','quantity':2,'unit':'piece'}])
        self.assertEqual(self.record(r,ADMIN)['payload']['cost_amount'],'000123.50');self.assertIsNone(self.record(r)['payload']['cost_amount'])
        self.assertIsNone(self.record(r)['revisions'][0]['payload']['cost_amount']);self.assertEqual(self.record(r)['payload']['attachments'],[f])
        other=next(d for d in self.r.list(ADMIN) if d['device_id']!=self.did);wrong=self.file(other)
        with self.assertRaises(Error):self.mutate(r,'update',{'attachments':[wrong]})
        with self.assertRaises(Error):self.mutate(r,'update',{'attachments':[{**f,'version_id':'wrong-version'}]})
        with connect(self.db) as c:c.execute("UPDATE storage_attachments SET safety='UNVERIFIED' WHERE version_id=?",(f['version_id'],))
        with self.assertRaises(Error):self.complete(r)
        self.assertEqual(self.record(r)['payload']['status'],'PLANNED')

    def test_initialization_refuses_non_synthetic_assets(self):
        with connect(self.db) as c:c.execute("UPDATE assets SET source_ref='unconfirmed' WHERE id=?",(self.device['legacy_asset_id'],))
        with self.assertRaises(Error):initialize_maintenance(self.db)

    def test_linked_period_cannot_be_repurposed_or_closed_by_older_work(self):
        r=self.complete(self.confirm(self.plan(next_schedule={'due_on':'2028-03-05','source_ref':'QA'}),True));nxt=self.plan(follows_record_id=r['record_id'])
        with self.assertRaises(Error):self.mutate(r,'edit',{'next_schedule':{'due_on':'2028-03-20','source_ref':'QA new'}},reason='Must edit successor')
        with self.assertRaises(Error):self.complete(nxt,started_on='2028-02-20',completed_on='2028-02-21')
        self.assertEqual(len(self.pm.detail(TECH,self.did)['summary']['next_schedules']),1)
        self.complete(nxt);self.assertFalse(self.pm.detail(TECH,self.did)['summary']['next_schedules'])

    def test_snapshot_and_original_revision_survive_master_change(self):
        r=self.plan();original=self.record(r)['device_snapshot']
        with connect(self.db) as c:
            data=dict(self.device['data']);data['serial_number']='QA-NEW-SERIAL'
            c.execute('UPDATE registry_devices SET data_json=?,revision=revision+1 WHERE device_id=?',(js(data),self.did))
        r=self.mutate(r,'update',{'work_done':'QA update'})
        self.assertEqual(self.record(r)['device_snapshot'],original)
        self.assertEqual(self.pm.detail(TECH,self.did)['data']['serial_number'],'QA-NEW-SERIAL')

    def test_finance_redacted_from_list_summary_and_every_history_revision(self):
        r=self.complete(self.plan(cost_amount='123456.78',cost_currency='VND'))
        for result in (self.pm.list(TECH),self.pm.detail(TECH,self.did),self.record(r)):
            self.assertNotIn('123456.78',js(result))
        self.assertIn('123456.78',js(self.pm.detail(ADMIN,self.did)))

    def test_actual_completion_invalidates_earlier_confirmed_next_date(self):
        r=self.confirm(self.plan(next_schedule={'due_on':'2028-03-01','source_ref':'QA','reminder_days':[0]}),True)
        self.instant=datetime(2028,3,3,5,tzinfo=timezone.utc)
        r=self.complete(r,completed_on='2028-03-03');p=self.record(r)
        self.assertFalse(p['payload']['next_schedule']['confirmed']);self.assertEqual(p['state']['next'][0]['state'],'unconfirmed');self.assertFalse(self.pm.reminders(TECH)['items'])
        with self.assertRaises(Error):self.confirm(r,True)
        r=self.mutate(r,'edit',{'next_schedule':{'due_on':'2028-03-04','source_ref':'QA new','reminder_days':[0]}},reason='QA corrected next date')
        r=self.confirm(r,True);self.instant+=timedelta(days=2)
        r=self.mutate(r,'correct',{'completed_on':'2028-03-05'},reason='QA actual corrected')
        self.assertFalse(self.record(r)['payload']['next_schedule']['confirmed'])

    def test_release_revalidates_checker_and_current_decision_authority(self):
        r=self.mutate(self.complete(self.plan()),'check',{'result':'PASSED','notes':'QA'})
        with connect(self.db) as c:c.execute('UPDATE department_grants SET revoked=1 WHERE actor_id=?',(CHECK,))
        with self.assertRaises(Error):self.mutate(r,'release',{'decision':'ALLOWED','notes':'QA','authority_ref':'PILOT-QUYEN-MO-PHONG-v1'})
        self.assertEqual(self.record(r)['payload']['check']['result'],'PASSED');self.assertEqual(self.record(r)['state']['check'],'PENDING')
        with connect(self.db) as c:c.execute('UPDATE department_grants SET revoked=0 WHERE actor_id=?',(CHECK,))
        r=self.mutate(r,'release',{'decision':'ALLOWED','notes':'QA','authority_ref':'PILOT-QUYEN-MO-PHONG-v1'})
        self.assertEqual(self.record(r)['state']['release'],'ALLOWED')
        with connect(self.db) as c:c.execute('UPDATE department_grants SET revoked=1 WHERE actor_id=?',(RELEASE,))
        item=self.record(r);self.assertEqual(item['payload']['release']['decision'],'ALLOWED');self.assertEqual(item['state']['release'],'UNCONFIRMED');self.assertIn('release_invalid_reason',item['state'])


if __name__=='__main__':unittest.main()
