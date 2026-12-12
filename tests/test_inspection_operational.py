"""Account-mode inspection acceptance on isolated QA data; mock scans are explicit."""
import io,json,secrets,tempfile,threading,unittest
from unittest.mock import patch
from datetime import datetime,timedelta,timezone
from pathlib import Path
from http.cookiejar import CookieJar
from http.server import ThreadingHTTPServer
from urllib.error import HTTPError
from urllib.parse import quote
from urllib.request import Request,build_opener,HTTPCookieProcessor
import app
from cmms.auth import SecurityConfig
from cmms.backup import backup_database,restore_database
from cmms.db import connect,verify_audit,now
from cmms.certification import Certification
from cmms.inspection_objects import InspectionObjects,initialize_inspection_objects
from cmms.registry import Registry
from cmms.service import Error
from cmms.storage import Storage,StorageConfig
from tests.inspection_operational_fixtures import build_inspection,room_payload,body,IDS,PASSWORD

from PIL import Image
_png=io.BytesIO();Image.new('RGB',(2,2),'white').save(_png,format='PNG');PNG=_png.getvalue()

class InspectionOperationalTests(unittest.TestCase):
    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory(prefix='CMMS_OP_FIXTURE_');self.addCleanup(self.tmp.cleanup)
        self.root=Path(self.tmp.name);self.f=build_inspection(self.root,mock=True);self.o=self.f['objects'];self.inspector=IDS['inspector']
    def fails(self,fn,status):
        with self.assertRaises(Error) as cm:fn()
        self.assertEqual(cm.exception.status,status)
    def room(self):return self.o.create(self.inspector,room_payload())['object_id']
    def upload(self,oid,revision=0,key=None):
        return self.o.upload_stream(self.f['admin'],body(object_id=oid,expected_revision=revision,request_key=key or secrets.token_hex(16),file_name='qa-only.png',title='QA ONLY',basis='QA ONLY',source_ref='QA ONLY',certificate={'number':'QA-'+str(revision),'result':'UNKNOWN'}),io.BytesIO(PNG),len(PNG))
    def test_requires_operational_ack_and_least_privilege(self):
        data=room_payload();data.pop('operational_ack');data['simulation_ack']=True
        self.fails(lambda:self.o.create(self.inspector,data),422)
        self.fails(lambda:self.o.create(IDS['technician'],room_payload()),403)
        oid=self.room();self.fails(lambda:self.o.detail(IDS['reporter'],oid),403)
        self.assertEqual(len(self.o.list(self.inspector,'ROOM')),1)
    def test_explicit_initializer_is_idempotent_and_never_touches_source(self):
        oid=self.room();before=self.o.detail(self.inspector,oid)
        initialize_inspection_objects(self.f['db'],operational_trial=True)
        self.assertEqual(self.o.detail(self.inspector,oid),before)
        with connect(self.f['db']) as c:c.execute("DELETE FROM registry_meta WHERE key='test_fixture_only'")
        self.fails(lambda:initialize_inspection_objects(self.f['db'],operational_trial=True),403)
        self.fails(lambda:initialize_inspection_objects(self.f['db']),403)
    def test_links_retry_revision_and_radiation_scope(self):
        oid=self.room();data=body(object_id=oid,kind='DEVICE',related_device_id=self.f['devices']['radiation'],expected_revision=0,basis='QA ONLY')
        first=self.o.attach(self.inspector,data);self.assertEqual(self.o.attach(self.inspector,data),first)
        invalid=body(**{k:v for k,v in data.items() if k not in ('request_key','operational_ack')});invalid['related_device_id']=self.f['devices']['medical'];invalid['expected_revision']=1
        self.fails(lambda:self.o.attach(self.inspector,invalid),409)
        self.assertEqual(len(self.o.detail(self.inspector,oid)['events']),1)
    def test_instruments_are_distinct_without_creating_registry_assets(self):
        with connect(self.f['db']) as c:before=c.execute('SELECT COUNT(*) FROM registry_devices').fetchone()[0]
        for group,kind in [('measuring','Áp kế'),('safety','Bình chịu áp lực')]:
            self.o.create(self.inspector,body(kind='INSTRUMENT',group_id=group,name='QA '+kind,code='QA-'+group,inspection_type=kind,site='CS1',department_id='QA-DEP'))
        with connect(self.f['db']) as c:self.assertEqual(c.execute('SELECT COUNT(*) FROM registry_devices').fetchone()[0],before)
    def test_file_bytes_versions_scope_revocation_and_history(self):
        oid=self.room();key=secrets.token_hex(16);first=self.upload(oid,key=key)
        self.assertEqual(first,self.upload(oid,key=key));self.f['storage'].drain()
        with self.o.open_file(self.inspector,first['ref_version_id']) as file:self.assertEqual(b''.join(file.chunks()),PNG)
        self.fails(lambda:self.o.open_file(IDS['reporter'],first['ref_version_id']),403)
        second=self.upload(oid,1);self.f['storage'].drain();self.assertNotEqual(second['ref_version_id'],first['ref_version_id'])
        self.assertEqual(len(self.o.detail(self.inspector,oid)['events']),2)
        with connect(self.f['db']) as c:
            self.assertTrue(verify_audit(c)['valid'])
            with self.assertRaises(Exception):c.execute('DELETE FROM inspection_object_events')
            c.execute('UPDATE department_grants SET revoked=1 WHERE actor_id=?',(self.inspector,))
        self.fails(lambda:self.o.open_file(self.inspector,first['ref_version_id']),403)
    def test_pending_file_is_blocked_and_restore_preserves_bytes_and_rights(self):
        oid=self.room();saved=self.upload(oid);self.fails(lambda:self.o.open_file(self.inspector,saved['ref_version_id']),423)
        self.f['storage'].drain();backup=backup_database(self.f['db'],self.root/'backups',actor=self.f['admin']);target=self.root/'restored.sqlite3'
        restore_database(self.root/'backups'/backup['file'],target,self.f['db'])
        restored=InspectionObjects(Registry(target,Storage(target,StorageConfig(tenant='clean-candidate'),self.f['storage'].scanner)))
        self.assertEqual(restored.detail(self.inspector,oid)['events'],self.o.detail(self.inspector,oid)['events'])
        with restored.open_file(self.inspector,saved['ref_version_id']) as file:self.assertEqual(b''.join(file.chunks()),PNG)
        self.fails(lambda:restored.open_file(IDS['reporter'],saved['ref_version_id']),403)
        with connect(target) as c:
            self.assertEqual(c.execute('PRAGMA integrity_check').fetchone()[0],'ok');self.assertFalse(c.execute('PRAGMA foreign_key_check').fetchall());self.assertTrue(verify_audit(c)['valid'])
    def server(self,enabled=True):
        server=ThreadingHTTPServer(('127.0.0.1',0),app.make_handler(self.f['db'],storage=self.f['storage'],inspection_objects_trial=enabled))
        threading.Thread(target=server.serve_forever,daemon=True).start();self.addCleanup(server.server_close);self.addCleanup(server.shutdown)
        return server
    def client(self,server,role='inspector'):
        base='http://127.0.0.1:'+str(server.server_port);client=build_opener(HTTPCookieProcessor(CookieJar()))
        def call(path,data=None,csrf=None,raw=None):
            headers={'Origin':base}
            if csrf:headers['X-CSRF-Token']=csrf
            if raw is not None:headers.update({'Content-Type':'application/octet-stream','X-Attachment-Metadata':quote(json.dumps(data))});payload=raw
            else:headers['Content-Type']='application/json';payload=json.dumps(data).encode() if data is not None else None
            try:
                with client.open(Request(base+path,payload,headers),timeout=20) as r:return r.status,json.load(r) if r.headers.get_content_type()=='application/json' else r.read()
            except HTTPError as e:
                with e:return e.code,json.load(e)
        _,boot=call('/api/bootstrap');status,session=call('/api/session',{'username':'qa-'+role,'password':PASSWORD},boot['csrf']);self.assertEqual(status,200,session)
        return call,session['csrf']
    def test_http_auth_csrf_upload_and_default_disabled(self):
        server=self.server();client,csrf=self.client(server)
        self.assertEqual(client('/api/inspection-objects/create',room_payload(),'wrong')[0],403)
        status,data=client('/api/inspection-objects/create',room_payload(),csrf);self.assertEqual(status,200,data);oid=data['object_id']
        metadata=body(object_id=oid,expected_revision=0,file_name='qa-only.png',title='QA',basis='QA',source_ref='QA')
        self.assertEqual(client('/api/inspection-objects/upload-stream',metadata,csrf,PNG)[0],403)
        uploader,upload_csrf=self.client(server,'admin')
        status,saved=uploader('/api/inspection-objects/upload-stream',metadata,upload_csrf,PNG);self.assertEqual(status,202,saved)
        self.f['storage'].drain();self.assertEqual(client('/api/inspection-objects/file/'+saved['ref_version_id']),(200,PNG))
        other,_=self.client(server,'reporter');self.assertEqual(other('/api/inspection-objects/file/'+saved['ref_version_id'])[0],403)
        disabled,_=self.client(self.server(False));self.assertEqual(disabled('/api/inspection-objects?kind=ROOM')[0],403)
    def test_trial_flag_refuses_public_or_unmarked_operational_database(self):
        with self.assertRaises(ValueError):app.make_handler(self.f['db'],inspection_objects_trial=True,security_config=SecurityConfig('https://qa.invalid',('127.0.0.1/32',)))
        with connect(self.f['db']) as c:c.execute("DELETE FROM registry_meta WHERE key='test_fixture_only'")
        with self.assertRaises(ValueError):app.make_handler(self.f['db'],inspection_objects_trial=True)
    def test_active_http_requires_group_for_writes_and_replays_but_keeps_history(self):
        did=self.f['registry'].save(self.f['admin'],body(data={'device_name':'QA ungrouped','site':'CS1','using_department_id':'QA-DEP'},reason='QA ONLY'))['device_id']
        seeded=body(device_id=did,fields={'scope':'QA','result':'FAILED','issued_on':'2026-01-01','source_ref':'QA ONLY','source_checked':True})
        old=Certification(self.f['registry']).mutate(self.inspector,'save',seeded)
        client,csrf=self.client(self.server())
        attempts=[('save',body(device_id=did,fields={})),('monitor',body(device_id=did,expected_revision=0,mode='YES',scopes=['QA'],relationship_verified=True,basis='QA ONLY')),
                  ('confirm',body(device_id=did,record_id=old['record_id'],record_revision=1,current_id=None,current_revision=0,effective_at=now())),('save',seeded)]
        with connect(self.f['db']) as c:before={t:c.execute('SELECT COUNT(*) FROM '+t).fetchone()[0] for t in ('certification_records','certification_monitoring','certification_confirmations','audit','mutation_receipts')}
        for action,payload in attempts:
            with self.subTest(action=action,key=payload['request_key']):self.assertEqual(client('/api/certification/action/'+action,payload,csrf)[0],409)
        with connect(self.f['db']) as c:self.assertEqual({t:c.execute('SELECT COUNT(*) FROM '+t).fetchone()[0] for t in before},before)
        status,history=client('/api/certification/device/'+did);self.assertEqual(status,200);self.assertTrue(history['has_inspection_history']);self.assertEqual(history['inspection_groups'],[])
        self.assertEqual(client('/api/certification/action/group',body(device_id=did,expected_revision=0,groups=['medical'],basis='QA ONLY'),csrf)[0],200)
        saved=body(device_id=did,fields={});self.assertEqual(client('/api/certification/action/save',saved,csrf)[0],200)
        self.assertEqual(client('/api/certification/action/group',body(device_id=did,expected_revision=1,groups=[],basis='QA remove group'),csrf)[0],200)
        self.assertEqual(client('/api/certification/action/save',saved,csrf)[0],409)
    def test_legacy_http_keeps_ungrouped_certificate_workflow(self):
        did=self.f['registry'].save(self.f['admin'],body(data={'device_name':'QA legacy ungrouped','site':'CS1','using_department_id':'QA-DEP'},reason='QA ONLY'))['device_id']
        client,csrf=self.client(self.server(False))
        self.assertEqual(client('/api/certification/action/monitor',body(device_id=did,expected_revision=0,mode='YES',scopes=['QA'],relationship_verified=True,basis='QA ONLY'),csrf)[0],200)
        status,saved=client('/api/certification/action/save',body(device_id=did,fields={'scope':'QA','result':'FAILED','issued_on':'2026-01-01','source_ref':'QA ONLY','source_checked':True}),csrf)
        self.assertEqual(status,200,saved)
        self.assertEqual(client('/api/certification/action/confirm',body(device_id=did,record_id=saved['record_id'],record_revision=1,current_id=None,current_revision=0,effective_at=now()),csrf)[0],200)
    def test_inspection_http_reads_recheck_session_after_projection(self):
        oid=self.room();server=self.server()
        did=self.f['devices']['medical']
        cases=[(InspectionObjects,'list','/api/inspection-objects?kind=ROOM','inspector'),(InspectionObjects,'radiation_overview','/api/inspection-objects/radiation-overview','inspector'),
               (InspectionObjects,'detail','/api/inspection-objects/detail/'+oid,'inspector'),(Certification,'detail','/api/certification/device/'+did,'inspector'),
               (Certification,'calendar','/api/certification/calendar','inspector'),(Certification,'export','/api/certification/export','admin')]
        for service_class,method,path,role in cases:
            client,_=self.client(server,role);actor=self.f['admin'] if role=='admin' else self.inspector
            original=getattr(service_class,method)
            def expire_after_projection(service,*args,**kwargs):
                result=original(service,*args,**kwargs)
                with connect(self.f['db']) as c:c.execute('DELETE FROM auth_sessions WHERE actor_id=?',(actor,))
                return result
            with self.subTest(service=service_class.__name__,method=method),patch.object(service_class,method,expire_after_projection):
                status,result=client(path)
                self.assertEqual(status,401,result)
    def test_certificate_detail_rechecks_expired_grant_after_projection(self):
        first=datetime.now(timezone.utc)+timedelta(minutes=1);moments=[first.isoformat()]
        with connect(self.f['db']) as c:c.execute('UPDATE department_grants SET valid_to=? WHERE actor_id=?',((first+timedelta(seconds=1)).isoformat(),self.inspector))
        cert=Certification(self.f['registry']);projected=cert.state
        def expire(*args,**kwargs):
            result=projected(*args,**kwargs);moments[0]=(first+timedelta(seconds=2)).isoformat();return result
        with patch('cmms.auth.now',side_effect=lambda:moments[0]),patch.object(cert,'state',expire):
            self.fails(lambda:cert.detail(self.inspector,self.f['devices']['medical']),403)

if __name__=='__main__':unittest.main()
