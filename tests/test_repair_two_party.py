"""Two real confirmations on fresh, disposable QA databases only."""
import concurrent.futures
import json
import tempfile
import unittest
from datetime import datetime,timedelta,timezone
from pathlib import Path

from cmms.certification import Certification
from cmms.db import connect,verify_audit
from cmms.department import Department
from cmms.service import Error
from tests.operational_fixtures import build,body,step,policies,IDS,values

QUICK={'route':'QUICK','needs':[],'stage':'REPAIR','local_ready':True}
COMPLEX={'route':'COMPLEX','needs':[],'stage':'REPAIR','local_ready':False}


class TwoPartyTests(unittest.TestCase):
    def setUp(self):
        tmp=tempfile.TemporaryDirectory(prefix='CMMS_OP_FIXTURE_');self.addCleanup(tmp.cleanup)
        self.f=build(Path(tmp.name),mock=True);self.s=self.f['service']

    def detail(self,actor=IDS['reporter']):return self.s.detail(actor,self.f['asset_id'])

    def open(self,handling=QUICK,**extra):
        step(self.f,'report')
        step(self.f,'accept',handling=handling,post_repair_path='TWO_PARTY',post_repair_basis='QA procedure: no specialist/independent test required',**extra)
        step(self.f,'start')

    def finish(self):return step(self.f,'finish',with_files=True,technical_ready=True,handling_ready=True,safety_basis='QA actual function test and safety conditions met')

    def certification(self):
        Certification(self.f['registry']).mutate(IDS['inspector'],'monitor',body(device_id=self.f['device_id'],expected_revision=0,mode='NO',scopes=[],relationship_verified=True,basis='QA only: certification not applicable to this device'))

    def ready(self,handling=QUICK):
        self.certification();self.open(handling);return self.finish()

    def receipt_payload(self,**extra):
        d=self.detail();wo=d['orders'][0];finish=next(f for f in reversed(d['forms']) if f['stage']=='finish')
        return wo['id'],body(**{'revision':wo['revision'],'receipt_status':'NORMAL','technical_form_id':finish['id'],**extra})

    def receive(self,actor=IDS['reporter'],**extra):
        wid,p=self.receipt_payload(**extra);return self.s.mutate(actor,'handover',wid,p)

    def fails(self,fn,status=None):
        with self.assertRaises(Error) as exc:fn()
        if status:self.assertEqual(exc.exception.status,status)

    def test_normal_two_people_no_fabricated_check_release_signature_or_time(self):
        finish=self.ready();d=self.detail()
        self.assertEqual(d['orders'][0]['status'],'CHO_BAN_GIAO');self.assertFalse(d['use_allowed'])
        self.assertNotEqual(d['asset']['sim_state'],'DUOC_SU_DUNG')
        self.assertEqual(self.receive()['status'],'DONG');d=self.detail();self.assertTrue(d['use_allowed'])
        department=Department(self.f['registry'])
        state=department.detail(IDS['reporter'],self.f['device_id'])
        self.assertEqual(state['group'],'normal')
        self.assertEqual(state['observation']['kind'],'handover')
        self.assertEqual(state['observation']['actor_id'],IDS['reporter'])
        self.assertEqual(department.list(IDS['reporter'],{'group':'normal'})['counts']['normal'],1)
        before=self.f['db'].read_bytes()
        historical=department.detail(IDS['reporter'],self.f['device_id'],state['observation']['recorded_at'])
        self.assertEqual(historical['group'],'normal')
        department.clock=lambda:datetime.now(timezone.utc)+timedelta(days=1)
        self.assertEqual(department.detail(IDS['reporter'],self.f['device_id'])['group'],'missing')
        self.assertEqual(self.f['db'].read_bytes(),before)
        with connect(self.f['db']) as c:
            self.assertFalse(c.execute("SELECT 1 FROM inspections WHERE purpose='SAU_SUA'").fetchone())
            self.assertFalse(c.execute('SELECT 1 FROM releases').fetchone())
            self.assertIsNone(c.execute('SELECT release_id FROM handovers').fetchone()[0])
            self.assertEqual(c.execute('SELECT count(*) FROM document_versions').fetchone()[0],1)
            self.assertEqual(c.execute('SELECT sim_state FROM assets').fetchone()[0],'DUOC_SU_DUNG')
            rows=c.execute("SELECT actor_id,at,payload_json FROM repair_forms WHERE stage IN ('finish','handover') ORDER BY rowid").fetchall()
            self.assertEqual([r['actor_id'] for r in rows],[IDS['technician'],IDS['reporter']])
            for row in rows:self.assertNotIn('signature_evidence',json.loads(row['payload_json']))
            self.assertEqual(json.loads(rows[1]['payload_json'])['technical_confirmation_id'],finish['form_id'])
            self.assertNotIn('checked_at',json.loads(rows[1]['payload_json']))
            self.assertTrue(verify_audit(c)['valid']);self.assertFalse(c.execute('PRAGMA foreign_key_check').fetchall())

    def test_complex_route_can_use_two_parties_without_downgrading_sources(self):
        self.ready(COMPLEX);self.assertEqual(self.receive()['status'],'DONG')

    def test_two_party_finishes_and_receives_without_universally_required_file(self):
        self.certification();self.open()
        result=step(self.f,'finish',technical_ready=True,handling_ready=True,
            safety_basis='QA actual checks completed, no specialist file requirement',evidence='')
        self.assertFalse(self.detail()['use_allowed']);self.assertEqual(self.receive()['status'],'DONG')
        self.assertTrue(self.detail()['use_allowed'])
        with connect(self.f['db']) as c:
            self.assertEqual(c.execute('SELECT count(*) FROM document_versions').fetchone()[0],0)
            form=c.execute('SELECT payload_json FROM repair_forms WHERE id=?',(result['form_id'],)).fetchone()
            self.assertEqual(json.loads(form[0])['attachment_requirement'],'OPTIONAL')
            self.assertFalse(c.execute("SELECT 1 FROM inspections WHERE purpose='SAU_SUA'").fetchone())
            self.assertFalse(c.execute('SELECT 1 FROM releases').fetchone())
            self.assertTrue(verify_audit(c)['valid'])

    def test_specialized_work_still_requires_evidence(self):
        policies(self.f)
        for action in ('report','accept','start'):step(self.f,action)
        self.fails(lambda:step(self.f,'finish'),409)
        self.assertFalse(any(f['stage']=='finish' for f in self.detail()['forms']))

    def test_supplier_source_requirement_is_not_removed_by_two_party_receipt(self):
        self.open({**COMPLEX,'needs':['SUPPLIER']})
        self.fails(lambda:step(self.f,'finish',technical_ready=True,handling_ready=True,safety_basis='QA',vendor_engineers='QA vendor'),409)
        self.assertFalse(any(f['stage']=='finish' for f in self.detail()['forms']))

    def test_client_cannot_claim_attachments_optional_in_specialized_work(self):
        policies(self.f)
        for action in ('report','accept','start'):step(self.f,action)
        self.fails(lambda:step(self.f,'finish',attachment_requirement='OPTIONAL'),422)

    def test_problem_requires_reason_returns_to_repair_and_never_allows_use(self):
        self.ready();wid,p=self.receipt_payload();p['receipt_status']='PROBLEM'
        self.fails(lambda:self.s.mutate(IDS['reporter'],'handover',wid,p),422)
        p['technical_fault']='QA still stops during operation'
        result=self.s.mutate(IDS['reporter'],'handover',wid,p)
        self.assertTrue(result['handover_stopped']);self.assertEqual(result['status'],'DANG_SUA')
        d=self.detail();self.assertFalse(d['handovers']);self.assertFalse(d['use_allowed']);self.assertEqual(d['asset']['sim_state'],'DUNG_SU_DUNG')
        self.finish();self.assertEqual(self.receive()['status'],'DONG')
        with connect(self.f['db']) as c:self.assertEqual(c.execute("SELECT count(*) FROM repair_forms WHERE stage='handover'").fetchone()[0],2)

    def test_no_permission_wrong_department_or_site(self):
        self.ready();wid,p=self.receipt_payload()
        for column,value in [('department_id','OTHER'),('site','OTHER')]:
            table='department_grants' if column=='department_id' else 'auth_grant_details'
            key='id' if column=='department_id' else 'grant_id'
            with connect(self.f['db']) as c:c.execute(f'UPDATE {table} SET {column}=? WHERE {key}=?',(value,'GRANT-reporter'))
            self.fails(lambda:self.s.mutate(IDS['reporter'],'handover',wid,p),403)
            with connect(self.f['db']) as c:c.execute(f'UPDATE {table} SET {column}=? WHERE {key}=?',('QA-DEP' if column=='department_id' else 'QA-SITE','GRANT-reporter'))
        self.fails(lambda:self.s.mutate(IDS['inspector'],'handover',wid,p),403)
        with connect(self.f['db']) as c:c.execute("UPDATE department_grants SET revoked=1 WHERE id='GRANT-reporter'")
        self.fails(lambda:self.s.mutate(IDS['reporter'],'handover',wid,p),403)

    def test_same_person_alias_cannot_confirm_both_sides(self):
        self.ready()
        with connect(self.f['db']) as c:c.execute('UPDATE actor_identities SET person_id=? WHERE actor_id=?',('QA-PERSON-technician',IDS['reporter']))
        self.fails(self.receive,403)

    def test_server_owned_confirmations_cannot_be_forged(self):
        self.ready()
        for field in ('actor_snapshot','technical_confirmation_id','two_party_rule','signature_evidence','checked_at','result','checklist'):
            self.fails(lambda:self.receive(**{field:'FAKE'}),422)

    def test_repeat_and_racing_distinct_keys_create_one_receipt(self):
        self.ready();wid,p=self.receipt_payload()
        def run(payload):
            try:return self.s.mutate(IDS['reporter'],'handover',wid,payload)
            except Error as exc:return exc.status
        with concurrent.futures.ThreadPoolExecutor(2) as pool:results=list(pool.map(run,[p,{**p,'request_key':'QA-SECOND-KEY'}]))
        self.assertEqual(sum(isinstance(r,dict) for r in results),1);self.assertIn(409,results)
        first=next(r for r in results if isinstance(r,dict));winner=p if isinstance(results[0],dict) else {**p,'request_key':'QA-SECOND-KEY'}
        self.assertEqual(run(winner),first)
        self.assertEqual(run({**winner,'notes':'different'}),409)
        with connect(self.f['db']) as c:self.assertEqual(c.execute('SELECT count(*) FROM handovers').fetchone()[0],1)

    def test_old_or_unknown_records_do_not_silently_become_two_party(self):
        for action in ('report','accept','start'):step(self.f,action)
        step(self.f,'finish',with_files=True)
        self.assertFalse(self.detail()['two_party']);self.assertEqual(self.detail()['orders'][0]['status'],'CHO_KIEM_TRA')
        self.fails(self.receive,409)

    def test_unknown_certification_does_not_block_department_problem_report(self):
        self.open();self.finish()
        d=self.detail();self.assertFalse(d['return_blockers'])
        self.assertTrue(next(a for a in d['actions'] if a['action']=='handover')['enabled'])
        self.assertEqual(self.receive(receipt_status='PROBLEM',technical_fault='QA unresolved safety condition')['status'],'DANG_SUA')

    def test_withdrawn_or_specialized_policy_never_falls_back_to_basic(self):
        self.ready()
        with connect(self.f['db']) as c:c.execute('INSERT INTO registry_meta VALUES(?,?)',('repair_policy',json.dumps({'mode':'OPERATIONAL','approved':False,'withdrawn_by':'QA'})))
        self.fails(self.receive,409)

    def test_specialized_policy_keeps_actual_independent_test_and_release(self):
        policies(self.f)
        for action in ('report','accept','start'):step(self.f,action)
        step(self.f,'finish',with_files=True);self.assertFalse(self.detail()['two_party'])
        self.fails(self.receive,409)
        step(self.f,'check',with_files=True);step(self.f,'release')
        self.assertEqual(self.receive()['status'],'DONG')
        with connect(self.f['db']) as c:
            self.assertEqual(c.execute("SELECT count(*) FROM inspections WHERE purpose='SAU_SUA'").fetchone()[0],1)
            self.assertEqual(c.execute('SELECT count(*) FROM releases').fetchone()[0],1)

    def test_risk_or_unclear_assessment_cannot_enter_two_party(self):
        step(self.f,'report')
        self.fails(lambda:step(self.f,'accept',handling=QUICK,post_repair_path='TWO_PARTY',post_repair_basis='QA',risk='CAO',isolated=True),409)

    def test_stale_technical_confirmation_device_change_and_unsafe_evidence_block(self):
        self.ready();self.fails(lambda:self.receive(technical_form_id='QA-STALE-FORM'),409)
        with connect(self.f['db']) as c:c.execute('UPDATE registry_devices SET revision=revision+1')
        self.fails(self.receive,409)
        with connect(self.f['db']) as c:
            c.execute('UPDATE registry_devices SET revision=revision-1')
            c.execute("UPDATE storage_attachments SET safety='UNVERIFIED',status='QUARANTINE'")
        self.fails(self.receive,409)

    def test_old_receipt_draft_survives_new_finish_without_read_rewriting_it(self):
        first=self.ready();wo=self.detail()['orders'][0]
        fields={'technical_form_id':first['form_id'],'receipt_status':'PROBLEM','technical_fault':'QA saved department note'}
        saved=self.s.save_draft(IDS['reporter'],body(action='handover',entity_id=wo['id'],expected_revision=0,fields=fields))
        self.receive(receipt_status='PROBLEM',technical_fault='QA another confirmation requires more repair')
        second=self.finish();self.assertNotEqual(first['form_id'],second['form_id'])
        before=self.f['db'].read_bytes();restored=self.s.draft(IDS['reporter'],'handover',wo['id'])
        self.assertEqual(restored['id'],saved['id']);self.assertEqual(restored['payload'],fields)
        self.assertEqual(self.f['db'].read_bytes(),before)
        self.fails(lambda:self.receive(technical_form_id=first['form_id']),409)
        self.assertEqual(self.receive()['status'],'DONG')

    def test_draft_replay_after_committed_save_and_permission_restore_is_read_only(self):
        finish=self.ready();wo=self.detail()['orders'][0]
        payload=body(action='handover',entity_id=wo['id'],expected_revision=0,fields={'technical_form_id':finish['form_id'],'receipt_status':'PROBLEM','technical_fault':'QA original saved text'})
        first=self.s.save_draft(IDS['reporter'],payload)
        with connect(self.f['db']) as c:c.execute("UPDATE department_grants SET revoked=1 WHERE id='GRANT-reporter'")
        self.fails(lambda:self.s.save_draft(IDS['reporter'],payload),403)
        with connect(self.f['db']) as c:c.execute("UPDATE department_grants SET revoked=0 WHERE id='GRANT-reporter'")
        before=self.f['db'].read_bytes();self.assertEqual(self.s.save_draft(IDS['reporter'],payload),first)
        self.assertEqual(self.f['db'].read_bytes(),before)
        second=self.s.save_draft(IDS['reporter'],body(action='handover',entity_id=wo['id'],expected_revision=first['revision'],fields={**payload['fields'],'technical_fault':'QA newer text after resolved save'}))
        self.assertEqual(second['id'],first['id']);self.assertEqual(second['revision'],first['revision']+1)
        self.assertEqual(self.s.draft(IDS['reporter'],'handover',wo['id'])['payload']['technical_fault'],'QA newer text after resolved save')
        self.assertEqual(self.detail()['orders'][0]['status'],'CHO_BAN_GIAO')

    def test_confirmation_replay_after_restored_permission_keeps_one_handover(self):
        self.ready();wid,payload=self.receipt_payload();first=self.s.mutate(IDS['reporter'],'handover',wid,payload)
        with connect(self.f['db']) as c:c.execute("UPDATE department_grants SET revoked=1 WHERE id='GRANT-reporter'")
        self.fails(lambda:self.s.mutate(IDS['reporter'],'handover',wid,payload),403)
        with connect(self.f['db']) as c:c.execute("UPDATE department_grants SET revoked=0 WHERE id='GRANT-reporter'")
        before=self.f['db'].read_bytes();self.assertEqual(self.s.mutate(IDS['reporter'],'handover',wid,payload),first)
        self.assertEqual(self.f['db'].read_bytes(),before)
        with connect(self.f['db']) as c:self.assertEqual(c.execute('SELECT count(*) FROM handovers WHERE wo_id=?',(wid,)).fetchone()[0],1)

    def test_current_rights_rechecked_after_receipt_no_silent_use(self):
        self.ready();self.receive()
        with connect(self.f['db']) as c:c.execute("UPDATE department_grants SET revoked=1 WHERE id='GRANT-technician'")
        self.assertFalse(self.detail()['use_allowed'])
        self.assertEqual(self.detail()['asset']['sim_state'],'DUNG_SU_DUNG')
        restrictions=Department(self.f['registry']).detail(IDS['reporter'],self.f['device_id'])['restrictions']
        self.assertTrue(any(r.get('source')=='two_party' for r in restrictions))

    def test_changed_evidence_reopens_closed_work_and_stops_use(self):
        self.ready();self.receive();d=self.detail(IDS['technician'])
        event=next(e for e in reversed(d['repair_events']) if e['stage']=='finish')
        self.f['registry'].unlink_repair_file(IDS['technician'],body(repair_context=event['context'],link_id=event['attachments'][0]['link_id'],reason='QA changed basis'))
        d=self.detail();self.assertEqual(d['orders'][0]['status'],'DANG_SUA');self.assertEqual(d['asset']['sim_state'],'DUNG_SU_DUNG')
        self.assertFalse(d['use_allowed'])

    def test_expired_certification_reminder_is_separate_from_repair_receipt(self):
        self.ready();cert=Certification(self.f['registry']);f=self.f
        cert.mutate(IDS['inspector'],'monitor',body(device_id=f['device_id'],expected_revision=1,mode='YES',scopes=['periodic'],relationship_verified=True,basis='QA periodic certification required'))
        with connect(f['db']) as c:proof=dict(c.execute('SELECT document_id,version_id FROM repair_form_files LIMIT 1').fetchone())
        day=(datetime.now(timezone.utc)-timedelta(days=3)).date().isoformat()
        record=cert.mutate(IDS['inspector'],'save',body(device_id=f['device_id'],fields={'scope':'periodic','result':'PASSED','performed_on':day,'expires_on':day,'number':'QA EXPIRED','organization':'QA ONLY','source_ref':'QA expired certificate','source_checked':True,**proof}))
        cert.mutate(IDS['inspector'],'confirm',body(device_id=f['device_id'],record_id=record['id'],record_revision=1,current_id=None,current_revision=0,effective_at=(datetime.now(timezone.utc)-timedelta(seconds=1)).isoformat()))
        before=cert.detail(IDS['reporter'],f['device_id'])
        self.assertEqual(before['label'],'expired')
        self.assertEqual(self.receive()['status'],'DONG');self.assertTrue(self.detail()['use_allowed'])
        after=cert.detail(IDS['reporter'],f['device_id'])
        for key in ('monitoring','label','scopes','alerts','nearest_expiry','history','confirmations'):
            self.assertEqual(after[key],before[key])

    def test_finish_requires_explicit_actual_technical_confirmation(self):
        self.certification();self.open()
        self.fails(lambda:step(self.f,'finish',with_files=True,technical_ready=False,safety_basis='QA incomplete actual checks'),409)
        self.assertEqual(self.detail()['orders'][0]['status'],'DANG_SUA')

    def legacy_ready(self,**accept):
        self.certification();step(self.f,'report')
        step(self.f,'accept',handling=accept.pop('handling',QUICK),**accept);step(self.f,'start')
        return step(self.f,'finish',with_files=True,handling_ready=True)

    def transition(self,**extra):
        with connect(self.f['db']) as c:
            old=c.execute("SELECT id FROM repair_forms WHERE stage='finish' ORDER BY rowid DESC LIMIT 1").fetchone()[0]
            links=[r[0] for r in c.execute('SELECT link_id FROM repair_form_files WHERE form_id=?',(old,))]
            wo=dict(c.execute('SELECT * FROM work_orders').fetchone())
        aid=extra.pop('actor_id',IDS['technician']);prepare_only=extra.pop('prepare_only',False)
        fields={**values('finish'),'transition_from_form_id':old,'post_repair_path':'TWO_PARTY','post_repair_basis':'QA actual reassessment: no mandatory specialized test','technical_ready':True,'safety_basis':'QA new actual technical confirmation, not inferred from old checklist','existing_evidence_links':links,'handling_ready':True,**extra}
        payload=body(revision=wo['revision'],**fields)
        if prepare_only:return {'entity_id':wo['id'],'payload':payload}
        return self.s.mutate(aid,'finish',wo['id'],payload)

    def test_legacy_transition_new_confirmation_preserves_history_and_exact_evidence(self):
        old=self.legacy_ready();self.assertFalse(self.detail()['two_party']);self.assertTrue(self.detail()['legacy_transition']['available'])
        with connect(self.f['db']) as c:
            before=dict(c.execute('SELECT * FROM repair_forms WHERE id=?',(old['form_id'],)).fetchone());versions=c.execute('SELECT count(*) FROM document_versions').fetchone()[0]
        new=self.transition();self.assertNotEqual(new['form_id'],old['form_id']);self.assertEqual(new['repair_revision'],2)
        d=self.detail();self.assertTrue(d['two_party']);self.assertFalse(d['use_allowed']);self.assertFalse(d['legacy_transition']['available']);self.assertEqual(d['orders'][0]['status'],'CHO_BAN_GIAO')
        self.assertEqual(self.receive()['status'],'DONG');self.assertTrue(self.detail()['use_allowed'])
        with connect(self.f['db']) as c:
            self.assertEqual(dict(c.execute('SELECT * FROM repair_forms WHERE id=?',(old['form_id'],)).fetchone()),before)
            row=c.execute('SELECT * FROM repair_forms WHERE id=?',(new['form_id'],)).fetchone();data=json.loads(row['payload_json'])
            self.assertEqual(data['transition_snapshot']['prior_form_id'],old['form_id']);self.assertEqual(row['actor_id'],IDS['technician']);self.assertTrue(row['at']);self.assertIsNone(row['predecessor_id'])
            self.assertNotIn('checked_at',data);self.assertNotIn('signature_evidence',data)
            self.assertEqual(c.execute('SELECT count(*) FROM document_versions').fetchone()[0],versions)
            self.assertEqual(c.execute('SELECT version_id FROM repair_form_files WHERE form_id=?',(old['form_id'],)).fetchone()[0],c.execute('SELECT version_id FROM repair_form_files WHERE form_id=?',(new['form_id'],)).fetchone()[0])
            self.assertFalse(c.execute("SELECT 1 FROM inspections WHERE purpose='SAU_SUA'").fetchone());self.assertFalse(c.execute('SELECT 1 FROM releases').fetchone());self.assertTrue(verify_audit(c)['valid']);self.assertFalse(c.execute('PRAGMA foreign_key_check').fetchall())

    def test_legacy_transition_unknown_missing_basis_or_actual_confirmation_stays_blocked(self):
        self.legacy_ready()
        for extra in ({'post_repair_path':''},{'post_repair_path':'UNCONFIRMED'},{'post_repair_basis':''},{'technical_ready':False},{'safety_basis':''},{'transition_from_form_id':'QA STALE'},{'checked_at':datetime.now(timezone.utc).isoformat()},{'transition_snapshot':{}}):
            self.fails(lambda:self.transition(**extra))
        d=self.detail();self.assertFalse(d['two_party']);self.assertFalse(d['use_allowed']);self.assertEqual(d['orders'][0]['status'],'CHO_KIEM_TRA');self.assertEqual(len([f for f in d['forms'] if f['stage']=='finish']),1)

    def test_legacy_transition_missing_initial_or_prior_form_or_requirements_blocks(self):
        self.legacy_ready()
        with connect(self.f['db']) as c:initial=c.execute('SELECT initial_check_id FROM requests').fetchone()[0];c.execute('UPDATE requests SET initial_check_id=NULL')
        self.assertFalse(self.detail()['legacy_transition']['available']);self.fails(self.transition,409)
        with connect(self.f['db']) as c:c.execute('UPDATE requests SET initial_check_id=?',(initial,));c.execute('UPDATE work_orders SET repair_revision=repair_revision+1')
        self.fails(self.transition,409)
        with connect(self.f['db']) as c:c.execute('UPDATE work_orders SET repair_revision=repair_revision-1,requirements_json=?',(json.dumps(['QA unresolved requirement']),))
        self.fails(self.transition,409);self.assertFalse(self.detail()['use_allowed'])

    def test_legacy_transition_permissions_scope_and_assignment_are_current(self):
        self.legacy_ready()
        for aid in (IDS['reporter'],IDS['inspector'],IDS['dispatcher']):self.fails(lambda:self.transition(actor_id=aid),403)
        for table,column,key,bad,good in [('auth_grant_details','site','grant_id','OTHER','QA-SITE'),('department_grants','department_id','id','OTHER','QA-DEP')]:
            with connect(self.f['db']) as c:c.execute(f'UPDATE {table} SET {column}=? WHERE {key}=?',(bad,'GRANT-technician'))
            self.fails(self.transition,403)
            with connect(self.f['db']) as c:c.execute(f'UPDATE {table} SET {column}=? WHERE {key}=?',(good,'GRANT-technician'))
        with connect(self.f['db']) as c:
            c.execute('UPDATE department_grants SET permissions_json=? WHERE id=?',(json.dumps(['read','finish','files_read','repair_files_write']), 'GRANT-reporter'))
        self.fails(lambda:self.transition(actor_id=IDS['reporter']),403)
        with connect(self.f['db']) as c:c.execute("UPDATE department_grants SET revoked=1 WHERE id='GRANT-technician'")
        self.fails(self.transition,403)

    def test_legacy_transition_unverified_person_and_unsafe_evidence_block(self):
        self.legacy_ready()
        with connect(self.f['db']) as c:c.execute('UPDATE actor_identities SET verified=0 WHERE actor_id=?',(IDS['technician'],))
        self.fails(self.transition)
        with connect(self.f['db']) as c:c.execute('UPDATE actor_identities SET verified=1 WHERE actor_id=?',(IDS['technician'],));c.execute("UPDATE storage_attachments SET safety='UNVERIFIED',status='QUARANTINE'")
        self.fails(self.transition,423);self.assertFalse(self.detail()['two_party'])

    def test_legacy_transition_specialized_stays_independent_and_cannot_be_downgraded(self):
        self.legacy_ready();new=self.transition(post_repair_path='SPECIALIZED',post_repair_basis='QA mandatory independent test')
        self.assertEqual(new['status'],'CHO_KIEM_TRA');self.assertFalse(self.detail()['two_party']);self.assertFalse(self.detail()['legacy_transition']['available']);self.fails(self.transition,409);self.fails(self.receive,409)
        policies(self.f);step(self.f,'check',with_files=True);step(self.f,'release');self.assertEqual(self.receive()['status'],'DONG')
        with connect(self.f['db']) as c:self.assertEqual(c.execute("SELECT count(*) FROM inspections WHERE purpose='SAU_SUA'").fetchone()[0],1)

    def test_legacy_transition_approved_specialist_policy_or_prior_check_cannot_be_bypassed(self):
        self.legacy_ready();policies(self.f);self.fails(self.transition,409);step(self.f,'check',with_files=True)
        with connect(self.f['db']) as c:c.execute("DELETE FROM registry_meta WHERE key='repair_policy'");c.execute("UPDATE work_orders SET status='CHO_KIEM_TRA'")
        self.assertFalse(self.detail()['legacy_transition']['available']);self.fails(self.transition,409)

    def test_legacy_transition_high_risk_or_explicit_specialist_classification_is_not_basic(self):
        self.legacy_ready(handling=COMPLEX,risk='CAO',isolated=True)
        self.fails(self.transition,409);self.assertEqual(self.transition(post_repair_path='SPECIALIZED')['status'],'CHO_KIEM_TRA')

    def test_legacy_transition_explicit_specialist_record_not_eligible(self):
        self.legacy_ready(post_repair_path='SPECIALIZED')
        self.assertFalse(self.detail()['legacy_transition']['available']);self.fails(self.transition,409)

    def test_legacy_transition_initial_amendment_cannot_erase_specialist_classification(self):
        self.legacy_ready(post_repair_path='SPECIALIZED')
        with connect(self.f['db']) as c:initial=c.execute('SELECT initial_check_id FROM requests').fetchone()[0]
        step(self.f,'correct',predecessor_id=initial,corrected_content='QA wording only, not removal of required specialist checks',correction_reason='QA append-only amendment')
        self.assertFalse(self.detail()['legacy_transition']['available']);self.fails(self.transition,409)

    def test_legacy_transition_race_retry_and_already_transitioned(self):
        self.legacy_ready();p=self.transition(prepare_only=True);wid=p['entity_id'];body1=p['payload'];body2={**body1,'request_key':'QA LEGACY SECOND'}
        def run(payload):
            try:return self.s.mutate(IDS['technician'],'finish',wid,payload)
            except Error as exc:return exc.status
        with concurrent.futures.ThreadPoolExecutor(2) as pool:results=list(pool.map(run,[body1,body2]))
        self.assertEqual(sum(isinstance(r,dict) for r in results),1);self.assertIn(409,results)
        winner=body1 if isinstance(results[0],dict) else body2;self.assertEqual(run(winner),next(r for r in results if isinstance(r,dict)));self.assertEqual(run({**winner,'result':'different'}),409)
        self.fails(self.transition,409)
        with connect(self.f['db']) as c:self.assertEqual(c.execute("SELECT count(*) FROM repair_forms WHERE stage='finish'").fetchone()[0],2)

    def test_legacy_transition_problem_requires_new_technical_confirmation_again(self):
        self.legacy_ready();self.transition();self.assertEqual(self.receive(receipt_status='PROBLEM',technical_fault='QA still fails')['status'],'DANG_SUA');self.assertFalse(self.detail()['use_allowed'])
        p=step(self.f,'finish',with_files=True,prepare_only=True,technical_ready=False,safety_basis='QA unresolved')
        self.fails(lambda:self.s.mutate(IDS['technician'],'finish',p['entity_id'],p['payload']),409)
        self.s.mutate(IDS['technician'],'finish',p['entity_id'],{**p['payload'],'request_key':'QA resolved after problem','technical_ready':True,'safety_basis':'QA actual new safe result'})
        self.assertEqual(self.receive()['status'],'DONG');self.assertTrue(self.detail()['two_party'])

    def test_legacy_repair_transition_preserves_unknown_certification_separately(self):
        self.legacy_ready()
        Certification(self.f['registry']).mutate(IDS['inspector'],'monitor',body(device_id=self.f['device_id'],expected_revision=1,mode='UNKNOWN',scopes=[],relationship_verified=False,basis='QA applicability unresolved'))
        self.transition();self.assertEqual(self.receive()['status'],'DONG');self.assertTrue(self.detail()['use_allowed'])
        self.assertEqual(Certification(self.f['registry']).detail(IDS['reporter'],self.f['device_id'])['monitoring']['mode'],'UNKNOWN')


if __name__=='__main__':unittest.main()
