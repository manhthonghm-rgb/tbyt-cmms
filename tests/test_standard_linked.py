import io,json,tempfile,unittest
from pathlib import Path
from unittest.mock import patch
from cmms.db import connect,js
from cmms.service import Service,Error
from cmms.storage import Storage
from cmms.registry import Registry
from cmms.department import Department
from cmms.certification import Certification
from cmms.maintenance import Maintenance,initialize_maintenance
from cmms.logbook import Logbook
from cmms.standard import Standard
from tests.repair_fixtures import seed,body,upload_step
from tests.integration_fixtures import configure
from tests.four_stage_fixtures import prepared

class LinkedTests(unittest.TestCase):
    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory();self.addCleanup(self.tmp.cleanup);self.root=Path(self.tmp.name)
        self.db,_=seed(self.root);configure(self.db);initialize_maintenance(self.db)
        self.storage=Storage(self.db);self.s=Service(self.db,self.storage);self.r=Registry(self.db,self.storage)
        self.d=Department(self.r);self.pm=Maintenance(self.r);self.cert=Certification(self.r)
        self.u=Standard(self.r,Logbook(self.db,self.root,self.r));self.did=self.r.list('SIM-BAO-CS1')[0]['device_id']
    def p(self,**extra):return body(device_id=self.did,expected_version=self.d.detail('SIM-BAO-CS1',self.did)['version'],**extra)
    def report(self,**extra):return self.d.mutate('SIM-BAO-CS1','report',self.p(**{'description':'QA invented issue',**extra}))
    def test_nt07_custody_retains_stop_and_does_not_force_normal(self):
        rid=self.report()['request_id'];self.d.mutate('SIM-BAO-CS1','custody',self.p(request_id=rid,description='QA receive for custody only'))
        x=self.u.detail('SIM-BAO-CS1',self.did,'http://127.0.0.1:1234');k=x['department_state']
        self.assertEqual(k['group'],'problem');self.assertFalse(k['can_normal']);self.assertEqual(k['requests'][0]['id'],rid)
        self.assertTrue(any(e['kind']=='custody' and not e['payload']['use_permission_changed'] for e in k['events']))
        self.assertFalse(any(e['kind']=='normal' for e in k['events']))
    def test_nt11_safety_feedback_stays_on_same_request_and_other_issue_is_new(self):
        rid=self.report(category='safety')['request_id'];self.d.mutate('SIM-BAO-CS1','feedback',self.p(request_id=rid,description='QA feedback'))
        second=self.report(description='Another QA issue',mode='different')['request_id']
        k=self.d.detail('SIM-BAO-CS1',self.did);self.assertEqual(len(k['requests']),2);self.assertNotEqual(rid,second)
        self.assertFalse(k['can_normal']);self.assertTrue(k['restrictions']);self.assertTrue(any(e['kind']=='feedback' and e['request_id']==rid for e in k['events']))
    def test_four_stage_safe_start_shared_but_quarantine_blocks_finish_atomic(self):
        self.report()
        for action in ('accept','start'):
            actor,entity,p,_=prepared(self.s,self.r,self.storage,self.did,action,files=False);self.s.mutate(actor,action,entity,p)
        actor,entity,p,draft=prepared(self.s,self.r,self.storage,self.did,'finish',files=True)
        before=self.s.detail(actor,self.did)
        with self.assertRaises(Error):self.s.mutate(actor,'finish',entity,p)
        after=self.s.detail(actor,self.did);self.assertEqual(after['orders'][0]['status'],before['orders'][0]['status'])
        self.assertEqual(after['orders'][0]['repair_revision'],before['orders'][0]['repair_revision'])
        x=self.u.detail('SIM-BAO-CS1',self.did,'http://127.0.0.1:1234');self.assertEqual(x['department_state']['group'],'repair')
        self.assertEqual(x['logbook']['device_id'],self.did);self.assertFalse(self.storage.scanner.available)
    def test_scanner_quarantine_preview_and_current_author_scope(self):
        self.report();actor,entity,p,_=prepared(self.s,self.r,self.storage,self.did,'accept',files=False)
        event=self.s.mutate(actor,'accept',entity,p);file,_=upload_step(self.r,event,b'QA ONLY\n'*20,actor=actor);self.storage.drain();vid=file['version_id']
        for kind in (None,'thumb','pdf'):
            with self.assertRaises(Error) as e:self.r.open_file(actor,vid,kind)
            self.assertIn(e.exception.status,(423,404) if kind else (423,))
        with connect(self.db) as c:
            d=json.loads(c.execute('SELECT data_json FROM registry_devices WHERE device_id=?',(self.did,)).fetchone()[0]);d['using_department_id']='DEP-QA-CS2'
            c.execute('UPDATE registry_devices SET data_json=?,revision=revision+1 WHERE device_id=?',(js(d),self.did))
        for call in (lambda:self.r.open_file('SIM-BAO-CS1',vid),lambda:self.r.file_status('SIM-BAO-CS1',vid),lambda:self.u.detail('SIM-BAO-CS1',self.did,'http://127.0.0.1:1234')):
            with self.assertRaises(Error) as e:call()
            self.assertEqual(e.exception.status,403)
    def test_department_expiry_revocation_list_direct_export_all_fail_closed(self):
        with connect(self.db) as c:c.execute("UPDATE department_grants SET valid_to='2001-01-01T00:00:00+00:00' WHERE actor_id='SIM-BAO-CS1'")
        for call in (lambda:self.u.list('SIM-BAO-CS1'),lambda:self.u.detail('SIM-BAO-CS1',self.did,'http://127.0.0.1:1234'),lambda:self.u.list('SIM-BAO-CS1',export=True)):
            with self.assertRaises(Error) as e:call()
            self.assertEqual(e.exception.status,403)
    def test_pm_one_occurrence_in_existing_shared_history_not_duplicate_asset(self):
        count=len(self.r.list('SIM-DIEU-PHOI'))
        plan=self.pm.mutate('SIM-DIEU-PHOI','plan',body(device_id=self.did,expected_revision=0,fields={'kind':'BOTH','anticipated_on':None,'due_on':None,'schedule_source':'QA no schedule decided','assignee_id':'SIM-KTV-01','performer_unit':'QA','procedure_ref':'QA not clinical manual','release_required':True}))
        x=self.u.detail('SIM-BAO-CS1',self.did,'http://127.0.0.1:1234');self.assertEqual(len(self.r.list('SIM-DIEU-PHOI')),count)
        self.assertTrue(x['maintenance']);self.assertEqual(x['maintenance']['device_id'],self.did);self.assertEqual(x['logbook']['maintenance'],x['maintenance'])
        self.assertFalse(any(e.get('record_id')==plan['record_id'] for e in x['logbook']['histories']['MAINTENANCE']))
    def test_cert_failed_record_restricts_use_and_passed_quarantine_cannot_confirm(self):
        self.cert.mutate('SIM-QUAN-TRI','monitor',body(device_id=self.did,expected_revision=0,mode='YES',scopes=['periodic'],relationship_verified=True,basis='QA proposed only'))
        f=self.r.upload_stream('SIM-QUAN-TRI',body(file_name='qa-cert.txt',title='QA certificate',classification='DOCUMENT',metadata={'source_ref':'QA'},devices=[{'device_id':self.did,'expected_revision':self.r.detail('SIM-QUAN-TRI',self.did)['revision']}]),io.BytesIO(b'QA certificate'),14)
        self.storage.drain()
        rec=self.cert.mutate('SIM-KIEM-TRA','save',body(device_id=self.did,fields={'scope':'periodic','result':'PASSED','performed_on':'2026-01-01','expires_on':'2099-01-01','number':'QA','organization':'QA','source_ref':'QA','source_checked':True,'document_id':f['document_id'],'version_id':f['version_id']}))
        with self.assertRaises(Error):self.cert.mutate('SIM-KIEM-TRA','confirm',body(device_id=self.did,record_id=rec['id'],record_revision=1,current_id=None,current_revision=0,effective_at='2026-01-01T00:00:00+00:00'))
        self.assertNotEqual(self.cert.detail('SIM-BAO-CS1',self.did)['label'],'valid')
    def test_scope_changed_during_projection_cannot_return_stale_device(self):
        old=self.u._recheck
        def change(actor,rows,export=False):
            with connect(self.db) as c:
                data=json.loads(c.execute('SELECT data_json FROM registry_devices WHERE device_id=?',(rows[0]['device_id'],)).fetchone()[0]);data['using_department_id']='DEP-QA-CS2'
                c.execute('UPDATE registry_devices SET data_json=?,revision=revision+1 WHERE device_id=?',(js(data),rows[0]['device_id']))
            return old(actor,rows,export)
        with patch.object(self.u,'_recheck',side_effect=change):
            with self.assertRaises(Error):self.u.list('SIM-BAO-CS1')

if __name__=='__main__':unittest.main()
