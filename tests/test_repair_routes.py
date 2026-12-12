"""Two routes and combined receipt on disposable operational fixtures only."""
import copy
import io
import json
import unittest
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone
from unittest.mock import patch

from cmms.assignment import config, task
from cmms.auth import Auth, permissions_for, workflow_settings
from cmms.db import audit, connect, js, now, verify_audit
from cmms.service import Error
from tests.operational_fixtures import IDS, body, step, values
from tests import test_assignment as existing


QUICK={'route':'QUICK','needs':[],'stage':'REPAIR','local_ready':True}


def complex_plan(needs,stage='ASSESSMENT'):
    return {'route':'COMPLEX','needs':needs,'stage':stage,'local_ready':False}


class RepairRoutes(unittest.TestCase):
    def setUp(self):
        self.fixture=existing.AssignmentTests('test_roster_preserves_8_people_38_unique_departments')
        self.fixture.setUp();self.addCleanup(self.fixture.tearDown)
        self.f=self.fixture.f;self.s=self.f['service'];self.db=self.f['db']

    def detail(self,actor=None):
        return self.s.detail(actor or IDS['technician'],self.f['asset_id'])

    def request(self):
        self.rid=step(self.f,'report')['id']
        return self.rid

    def accept_payload(self,handling=QUICK,actor=None,begin=True):
        if not hasattr(self,'rid'):self.request()
        with connect(self.db) as c:revision=task(c,self.rid)['revision']
        return step(self.f,'accept',actor_id=actor or IDS['technician'],prepare_only=True,
                    handling=copy.deepcopy(handling),receive_now=True,assignment_revision=revision,begin_now=begin)

    def confirm(self,prepared,action='accept'):
        return self.s.mutate(prepared['actor_id'],action,prepared['entity_id'],prepared['payload'])

    def open(self,handling=QUICK,begin=True):
        self.wid=self.confirm(self.accept_payload(handling,begin=begin))['id']
        return self.wid

    def act(self,action,actor=None,**fields):
        actor=actor or IDS['technician'];wo=self.detail(actor)['orders'][0]
        return self.s.mutate(actor,action,wo['id'],body(revision=wo['revision'],**fields))

    def plan(self,handling,actor=None,links=()):
        return self.act('plan',actor,handling=handling,reason='QA confirmed change only',
                        notes='QA synthetic progress and next action',existing_evidence_links=list(links))

    def source_file(self):
        draft=self.s.save_draft(IDS['technician'],body(action='plan',entity_id=self.wid,expected_revision=0,
            fields={'handling':complex_plan(['SUPPLIER','PURCHASE'],'REPAIR'),'reason':'QA','notes':'QA source'}))
        context={k:draft[k] for k in ('device_id','request_id','wo_id','stage','event_seq')}
        raw=b'QA SYNTHETIC SUPPLIER CONCLUSION AND PURCHASE RECEIPT; NOT REAL EVIDENCE\n'
        file=self.f['registry'].upload_stream(IDS['technician'],body(file_name='qa-route-source.txt',title='QA ROUTE SOURCE',
            classification='DOCUMENT',metadata={'source_ref':'QA ONLY'},repair_context=context,
            devices=[{'device_id':self.f['device_id'],'expected_revision':self.f['registry'].detail(IDS['technician'],self.f['device_id'])['revision']}]),io.BytesIO(raw),len(raw))
        self.f['storage'].drain()
        return file

    def finish(self,file=None,**fields):
        prepared=step(self.f,'finish',prepare_only=True,**fields)
        if file:prepared['payload']['existing_evidence_links']=[file['repair_link_id']]
        return self.confirm(prepared,'finish')

    def final_gates(self,**check_fields):
        step(self.f,'check',with_files=True,**check_fields)
        self.assertEqual(self.detail()['orders'][0]['status'],'CHO_DUYET')
        self.assertNotEqual(self.detail()['asset']['sim_state'],'DUOC_SU_DUNG')
        step(self.f,'release')
        return step(self.f,'handover')

    def basic_route(self,handling):
        from cmms.operational import KEYS
        with connect(self.db) as c:
            for key in KEYS:c.execute('DELETE FROM registry_meta WHERE key=?',(key,))
        self.open(handling);file=self.source_file()
        extra={}
        if handling['route']=='COMPLEX':
            self.plan(complex_plan(['SUPPLIER','PURCHASE'],'REPAIR'),links=[file['repair_link_id']])
            extra={'handling_ready':True,'supplier_report_version_id':file['version_id'],
                   'purchase_source_version_id':file['version_id'],'vendor_engineers':'QA external engineer only'}
        self.finish(file,**extra)
        with self.assertRaises(Error):self.act('release',IDS['releaser'],**values('release'))
        with connect(self.db) as c:self.assertEqual(workflow_settings(c,'repair_policy')['checklist'],[])
        with self.assertRaises(Error) as exc:step(self.f,'check',with_files=True,checklist=[])
        self.assertEqual(exc.exception.status,409)
        with connect(self.db) as c:
            self.assertFalse(c.execute("SELECT 1 FROM inspections WHERE purpose='SAU_SUA'").fetchone())
            self.assertEqual(c.execute('SELECT count(*) FROM releases').fetchone()[0],0)
            self.assertTrue(verify_audit(c)['valid'])
            self.assertFalse(c.execute('PRAGMA foreign_key_check').fetchall())
            for key in KEYS:self.assertFalse(c.execute('SELECT 1 FROM registry_meta WHERE key=?',(key,)).fetchone())

    def test_unclassified_quick_basic_management_waits_for_technical_basis(self):
        self.basic_route(QUICK)

    def test_unclassified_complex_basic_management_keeps_sources_and_waits_for_technical_basis(self):
        self.basic_route(complex_plan(['SUPPLIER','PURCHASE']))

    def test_combined_receipt_retains_ack_initial_inspection_and_start(self):
        self.open()
        with connect(self.db) as c:
            row=task(c,self.rid);wo=dict(c.execute('SELECT * FROM work_orders').fetchone())
            self.assertEqual(row['acknowledged_by'],IDS['technician'])
            self.assertEqual(row['primary_id'],row['lead_id'])
            self.assertEqual(wo['status'],'DANG_SUA');self.assertIsNotNone(wo['started_at'])
            for action in ('ASSIGNMENT_ACK','ACCEPT','START'):
                self.assertEqual(c.execute('SELECT COUNT(*) FROM audit WHERE action=?',(action,)).fetchone()[0],1)
            self.assertEqual(c.execute("SELECT COUNT(*) FROM inspections WHERE purpose='BAN_DAU'").fetchone()[0],1)
            self.assertTrue(verify_audit(c)['valid'])

    def test_draft_does_not_acknowledge_start_or_create_work_order(self):
        self.accept_payload()
        with connect(self.db) as c:
            self.assertIsNone(task(c,self.rid)['acknowledged_at'])
            self.assertFalse(c.execute('SELECT 1 FROM work_orders').fetchone())
            self.assertEqual(c.execute('SELECT status FROM requests').fetchone()[0],'MOI_BAO')

    def test_missing_explicit_receipt_still_blocks_old_call(self):
        prepared=self.accept_payload();prepared['payload']['receive_now']=False
        with self.assertRaises(Error):self.confirm(prepared)
        with connect(self.db) as c:self.assertIsNone(task(c,self.rid)['acknowledged_at'])

    def test_combined_confirmation_is_idempotent(self):
        prepared=self.accept_payload();first=self.confirm(prepared);second=self.confirm(prepared)
        self.assertEqual(first,second)
        with connect(self.db) as c:
            self.assertEqual(c.execute('SELECT COUNT(*) FROM work_orders').fetchone()[0],1)
            self.assertEqual(c.execute("SELECT COUNT(*) FROM audit WHERE action='START'").fetchone()[0],1)

    def test_racing_keys_create_one_work_order_and_ack(self):
        prepared=self.accept_payload()
        def call(key):
            p=copy.deepcopy(prepared);p['payload']['request_key']=key
            try:return self.confirm(p)['id']
            except Error:return None
        with ThreadPoolExecutor(max_workers=2) as pool:results=list(pool.map(call,['QA-COMBINE-ONE','QA-COMBINE-TWO']))
        self.assertEqual(sum(x is not None for x in results),1)
        with connect(self.db) as c:self.assertEqual(c.execute('SELECT COUNT(*) FROM work_orders').fetchone()[0],1)

    def test_peer_receipt_keeps_primary_and_records_actual_starter(self):
        peer=self.fixture.members['tech_02'];prepared=self.accept_payload(actor=peer)
        prepared['payload']['receipt_reason']='QA support in same group'
        self.wid=self.confirm(prepared)['id']
        with connect(self.db) as c:
            self.assertEqual(task(c,self.rid)['lead_id'],IDS['technician'])
            self.assertEqual(task(c,self.rid)['acknowledged_by'],peer)
            from cmms.repair_workflow import Workflow
            wo=dict(c.execute('SELECT * FROM work_orders').fetchone())
            self.assertIn(peer,Workflow(self.s).participants(c,wo))

    def test_failure_at_start_rolls_back_receipt_f02_links_and_work_order(self):
        prepared=self.accept_payload()
        with connect(self.db) as c:before=c.execute('SELECT COUNT(*) FROM audit').fetchone()[0]
        def fail(c,actor,action,*args):
            if action=='START':raise RuntimeError('QA injected start failure')
            return audit(c,actor,action,*args)
        with patch('cmms.repair_workflow.audit',side_effect=fail),self.assertRaises(RuntimeError):self.confirm(prepared)
        with connect(self.db) as c:
            self.assertIsNone(task(c,self.rid)['acknowledged_at'])
            self.assertFalse(c.execute('SELECT 1 FROM work_orders').fetchone())
            self.assertFalse(c.execute("SELECT 1 FROM repair_forms WHERE stage IN ('accept','start')").fetchone())
            self.assertEqual(c.execute('SELECT COUNT(*) FROM audit').fetchone()[0],before)

    def test_stale_assignment_blocks_combined_confirmation(self):
        prepared=self.accept_payload();self.fixture.act(self.rid,'handoff',target_id=self.fixture.members['tech_02'],reason='QA handoff')
        with self.assertRaises(Error):self.confirm(prepared)
        with connect(self.db) as c:self.assertFalse(c.execute('SELECT 1 FROM work_orders').fetchone())

    def test_revoked_grants_after_combined_draft_do_not_acknowledge_or_start(self):
        prepared=self.accept_payload()
        auth=Auth(self.db,storage=self.f['storage'])
        for grant in ('GRANT-technician','QA-TEAM-GRANT-0'):
            auth.manage(self.f['admin'],'revoke',body(grant_id=grant))
        with self.assertRaises(Error) as error:self.confirm(prepared)
        self.assertEqual(error.exception.status,403)
        with connect(self.db) as c:
            self.assertIsNone(task(c,self.rid)['acknowledged_at'])
            self.assertFalse(c.execute('SELECT 1 FROM work_orders').fetchone())
            self.assertTrue(verify_audit(c)['valid'])

    def test_expired_grants_refuse_combined_confirmation_receipt_replay(self):
        prepared=self.accept_payload();self.confirm(prepared)
        with connect(self.db) as c:
            expired=(datetime.now(timezone.utc)-timedelta(seconds=1)).isoformat()
            c.execute('UPDATE department_grants SET valid_to=? WHERE actor_id=?',(expired,IDS['technician']))
            audit(c,self.f['admin'],'QA_EXPIRE_GRANTS',IDS['technician'],None,{'valid_to':expired,'fixture_only':True})
        with self.assertRaises(Error) as error:self.confirm(prepared)
        self.assertEqual(error.exception.status,403)
        with connect(self.db) as c:
            self.assertEqual(c.execute('SELECT COUNT(*) FROM work_orders').fetchone()[0],1)
            self.assertEqual(c.execute("SELECT COUNT(*) FROM audit WHERE action='START'").fetchone()[0],1)
            self.assertTrue(verify_audit(c)['valid'])

    def test_start_identity_without_assignment_survives_account_reconciliation(self):
        with connect(self.db) as c:settings=config(c)
        self.fixture.a.save_settings(self.f['admin'],body(revision=settings['revision'],enabled=False,
            members=self.fixture.members,departments=self.fixture.deps,reason='QA no assignment task fixture'))
        raw=b'QA SYNTHETIC AUTHORITY AND IDENTITY SOURCE; NEVER OPERATIONAL EVIDENCE\n'
        source=self.f['registry'].upload_stream(self.f['admin'],body(file_name='qa-route-authority.txt',
            title='QA TEMP AUTHORITY AND IDENTITY',classification='DOCUMENT',metadata={'source_ref':'QA ONLY'},
            devices=[{'device_id':self.f['device_id'],'expected_revision':self.f['registry'].detail(self.f['admin'],self.f['device_id'])['revision']}]),io.BytesIO(raw),len(raw))
        self.f['storage'].drain();auth=Auth(self.db,storage=self.f['storage'])
        authority={'department_id':'QA-DEP','site':'QA-SITE','authority_ref':'QA TEMP AUTHORITY',
            'authority_document_id':source['document_id'],'authority_version_id':source['version_id'],'valid_from':now()}
        auth.manage(self.f['admin'],'grant',body(actor_id=IDS['technician'],role='dispatcher',**authority))
        self.request()
        prepared=step(self.f,'accept',actor_id=IDS['technician'],prepare_only=True,
            handling=copy.deepcopy(QUICK),receive_now=False,begin_now=True)
        self.wid=self.confirm(prepared)['id']
        with connect(self.db) as c:
            self.assertIsNone(task(c,self.rid))
            for pid in ('QA-PERSON-technician','QA-PERSON-REBOUND'):
                c.execute('INSERT INTO catalog_records VALUES(?,?,?,?,?,?,1,1)',
                    (pid,'person',pid,'QA SYNTHETIC PERSON',None,js({'name':'QA SYNTHETIC PERSON'})))
        identity={'organization':'QA TEMP ORGANIZATION','source_ref':'QA ONLY','department_id':'QA-DEP',
            'document_id':source['document_id'],'version_id':source['version_id'],'identity_verified':True}
        auth.manage(self.f['admin'],'identity',body(actor_id=IDS['technician'],person_id='QA-PERSON-REBOUND',**identity))
        auth.manage(self.f['admin'],'identity',body(actor_id=IDS['inspector'],person_id='QA-PERSON-technician',**identity))
        file=self.source_file();self.finish(file)
        option=next(o for o in self.detail(IDS['inspector'])['actions'] if o['action']=='check')
        self.assertFalse(option['enabled'])
        with self.assertRaises(Error) as error:
            self.act('check',IDS['inspector'],**values('check'),existing_evidence_links=[file['repair_link_id']])
        self.assertEqual(error.exception.status,403)
        auth.manage(self.f['admin'],'grant',body(actor_id=IDS['policy_approver'],role='inspector',**authority))
        step(self.f,'check',actor_id=IDS['policy_approver'],with_files=True)
        auth.manage(self.f['admin'],'grant',body(actor_id=IDS['inspector'],role='releaser',**authority))
        option=next(o for o in self.detail(IDS['inspector'])['actions'] if o['action']=='release')
        self.assertFalse(option['enabled'])
        with self.assertRaises(Error) as error:self.act('release',IDS['inspector'],**values('release'))
        self.assertEqual(error.exception.status,403)
        with connect(self.db) as c:
            self.assertFalse(c.execute('SELECT 1 FROM assignment_updates').fetchone())
            self.assertEqual(c.execute("SELECT COUNT(*) FROM repair_forms WHERE stage='start'").fetchone()[0],1)
            self.assertEqual(c.execute('SELECT COUNT(*) FROM releases').fetchone()[0],0)
            self.assertTrue(verify_audit(c)['valid'])

    def test_quick_requires_all_conditions_and_rejects_high_risk(self):
        self.request()
        invalid=[{**QUICK,'local_ready':False},{**QUICK,'needs':['SUPPLIER']},{**QUICK,'stage':'PURCHASE'},{**QUICK,'needs':[True]}]
        for handling in invalid:
            with self.subTest(handling=handling),self.assertRaises(Error):
                self.s.mutate(IDS['technician'],'accept',self.rid,body(revision=1,**values('accept'),handling=handling,receive_now=True,assignment_revision=1))
        with self.assertRaises(Error):
            self.s.mutate(IDS['technician'],'accept',self.rid,body(revision=1,**{**values('accept'),'risk':'CAO','isolated':True},handling=QUICK,receive_now=True,assignment_revision=1))
        with connect(self.db) as c:self.assertIsNone(task(c,self.rid)['acknowledged_at'])

    def test_quick_uses_existing_evidence_and_retains_final_gates(self):
        self.open();file=self.source_file()
        with connect(self.db) as c:before=c.execute('SELECT COUNT(*) FROM storage_blobs').fetchone()[0]
        self.finish(file)
        with connect(self.db) as c:self.assertEqual(c.execute('SELECT COUNT(*) FROM storage_blobs').fetchone()[0],before)
        with self.assertRaises(Error):self.act('handover',IDS['reporter'],notes='QA premature receipt refused')
        self.assertEqual(self.final_gates()['status'],'DONG')

    def test_complex_needs_current_conclusion_before_finish(self):
        self.open(complex_plan(['SUPPLIER','PURCHASE']))
        file=self.source_file()
        with self.assertRaises(Error):self.finish(file,handling_ready=True,supplier_report_version_id=file['version_id'],purchase_source_version_id=file['version_id'],vendor_engineers='QA external engineer')
        self.assertEqual(self.detail()['orders'][0]['status'],'DANG_SUA')

    def test_complex_full_route_reuses_sources_and_closes_after_decision(self):
        self.open(complex_plan(['SUPPLIER','PURCHASE']));file=self.source_file()
        self.plan(complex_plan(['SUPPLIER','PURCHASE'],'REPAIR'),links=[file['repair_link_id']])
        self.finish(file,handling_ready=True,supplier_report_version_id=file['version_id'],purchase_source_version_id=file['version_id'],vendor_engineers='QA external engineer, not a real identity')
        data=self.detail();finish=next(f for f in reversed(data['forms']) if f['stage']=='finish')
        self.assertEqual(finish['payload']['handling_evidence']['supplier_report_version_id']['version_id'],file['version_id'])
        self.assertEqual(data['handling']['needs'],['SUPPLIER','PURCHASE'])
        self.assertEqual(self.final_gates()['status'],'DONG')

    def test_purchase_only_does_not_require_vendor(self):
        self.open(complex_plan(['PURCHASE'],'REPAIR'));file=self.source_file()
        self.finish(file,handling_ready=True,purchase_source_version_id=file['version_id'])
        self.assertEqual(self.detail()['orders'][0]['status'],'CHO_KIEM_TRA')

    def test_vendor_only_does_not_require_purchase(self):
        self.open(complex_plan(['SUPPLIER'],'REPAIR'));file=self.source_file()
        self.finish(file,handling_ready=True,supplier_report_version_id=file['version_id'],vendor_engineers='QA vendor person')
        self.assertEqual(self.detail()['orders'][0]['status'],'CHO_KIEM_TRA')

    def test_missing_conditional_source_or_readiness_does_not_finish(self):
        self.open(complex_plan(['SUPPLIER','PURCHASE'],'REPAIR'));file=self.source_file()
        for extra in ({'handling_ready':True},{'handling_ready':False,'supplier_report_version_id':file['version_id'],'purchase_source_version_id':file['version_id'],'vendor_engineers':'QA'},
                      {'handling_ready':True,'supplier_report_version_id':'WRONG-VERSION','purchase_source_version_id':file['version_id'],'vendor_engineers':'QA'}):
            payload=body(revision=self.detail()['orders'][0]['revision'],**values('finish'),existing_evidence_links=[file['repair_link_id']],**extra)
            with self.subTest(extra=extra),self.assertRaises(Error):self.s.mutate(IDS['technician'],'finish',self.wid,payload)
        self.assertEqual(self.detail()['orders'][0]['status'],'DANG_SUA')

    def test_escalation_keeps_one_wo_and_original_initial_form(self):
        self.open();before=self.detail()['forms'][1]['payload']
        self.plan(complex_plan(['SUPPLIER'],'SUPPLIER_REQUEST'))
        self.assertEqual(len(self.detail()['orders']),1);self.assertEqual(self.detail()['handling']['route'],'COMPLEX')
        self.assertEqual(self.detail()['forms'][1]['payload'],before)

    def test_downgrade_requires_dispatcher_evidence_and_keeps_history(self):
        self.open(complex_plan(['SUPPLIER'],'REPAIR'));file=self.source_file()
        with self.assertRaises(Error):self.plan(QUICK,links=[file['repair_link_id']])
        with self.assertRaises(Error):self.plan(QUICK,IDS['dispatcher'])
        self.plan(QUICK,IDS['dispatcher'],[file['repair_link_id']])
        self.assertEqual(self.detail()['handling']['route'],'QUICK')
        with connect(self.db) as c:
            source=json.loads(c.execute('SELECT triage_json FROM requests').fetchone()[0])
            self.assertEqual(source['handling']['route'],'COMPLEX');self.assertTrue(verify_audit(c)['valid'])

    def test_wait_before_start_and_unknown_followup_preserve_state(self):
        self.open(complex_plan(['SUPPLIER']),begin=False)
        self.act('wait',waiting_for='SUPPLIER',reason='QA wait for supplier',owner=IDS['technician'],next_step='QA ask for confirmed appointment',next_at_unconfirmed=True)
        wo=self.detail()['orders'][0];self.assertEqual(wo['status'],'CHO');self.assertIsNone(wo['started_at']);self.assertNotIn('next_at',wo['wait'])
        self.act('resume',reason='QA appointment confirmed')
        self.assertEqual(self.detail()['orders'][0]['status'],'DA_GIAO')
        with connect(self.db) as c:
            settings=json.loads(c.execute("SELECT value FROM registry_meta WHERE key='assignment_config'").fetchone()[0])
            self.assertFalse(settings['timers_enabled'])

    def test_wait_owner_name_is_available_after_owner_account_inactivation(self):
        self.open(complex_plan(['SUPPLIER']),begin=False)
        self.act('wait',waiting_for='SUPPLIER',reason='QA wait',owner=IDS['dispatcher'],
                 next_step='QA follow up',next_at_unconfirmed=True)
        with connect(self.db) as c:
            c.execute('UPDATE actors SET active=0,name=? WHERE id=?',('QA Người theo dõi',IDS['dispatcher']))
        self.assertNotIn(IDS['dispatcher'],[a['id'] for a in self.s.bootstrap(IDS['technician'])['actors']])
        wo=self.detail()['orders'][0]
        self.assertEqual(wo['wait']['owner'],IDS['dispatcher'])
        self.assertEqual(wo['wait_presentation']['owner']['source'],'CURRENT')
        self.assertIn('QA Người theo dõi',wo['wait_presentation']['owner']['label'])
        self.assertIn('(tên hiện tại)',wo['wait_presentation']['owner']['label'])

    def test_waiting_after_finish_resumes_inspection_without_repair(self):
        self.open();file=self.source_file();self.finish(file)
        revision=self.detail()['orders'][0]['repair_revision']
        self.act('wait',waiting_for='CHECK',reason='QA wait for independent inspection',owner=IDS['technician'],next_step='QA arrange inspection',next_at_unconfirmed=True)
        waiting=self.detail()['orders'][0]
        self.assertEqual(waiting['status'],'CHO');self.assertEqual(waiting['previous_status'],'CHO_KIEM_TRA')
        self.act('resume',reason='QA inspection can proceed')
        resumed=self.detail()['orders'][0]
        self.assertEqual(resumed['status'],'CHO_KIEM_TRA');self.assertEqual(resumed['repair_revision'],revision)
        with connect(self.db) as c:
            self.assertEqual(c.execute("SELECT count(*) FROM repair_forms WHERE stage='finish'").fetchone()[0],1)
            self.assertFalse(c.execute('SELECT 1 FROM releases').fetchone())

    def test_inspector_with_release_role_cannot_decide_own_check(self):
        self.open();file=self.source_file();self.finish(file);step(self.f,'check',with_files=True)
        with connect(self.db) as c:
            c.execute('INSERT INTO department_grants VALUES(?,?,?,?,?,?,0)',('QA-EXTRA-RELEASE',IDS['inspector'],'QA-DEP',js(permissions_for('releaser')),now(),None))
            c.execute('INSERT INTO auth_grant_details VALUES(?,?,?,?)',('QA-EXTRA-RELEASE','releaser','QA-SITE','QA TEMP AUTHORITY'))
        option=next(o for o in self.detail(IDS['inspector'])['actions'] if o['action']=='release')
        self.assertFalse(option['enabled'])
        with self.assertRaises(Error):step(self.f,'release',actor_id=IDS['inspector'])

    def test_reopening_requires_new_inspection_and_decision(self):
        self.open();file=self.source_file();self.finish(file);step(self.f,'check',with_files=True);step(self.f,'release')
        self.act('reopen',IDS['dispatcher'],reason='QA new technical issue')
        with self.assertRaises(Error):step(self.f,'handover')
        self.assertTrue(self.detail()['releases'][0]['no_longer_applies'])

    def test_unclassified_existing_path_remains_supported(self):
        self.request();self.fixture.act(self.rid,'ack');step(self.f,'accept');step(self.f,'start')
        self.assertIsNone(self.detail()['handling'])
        step(self.f,'finish',with_files=True)
        self.assertEqual(self.final_gates()['status'],'DONG')


if __name__=='__main__':unittest.main()
