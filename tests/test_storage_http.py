import base64
import concurrent.futures
import http.client
import io
import json
import hashlib
import os
import shutil
import subprocess
import sys
import tempfile
import threading
import time
import tracemalloc
import unittest
from dataclasses import replace
from http.server import ThreadingHTTPServer
from pathlib import Path
from urllib.parse import quote
from unittest.mock import patch

from app import make_handler,ROOT
from cmms.db import connect,verify_audit
from cmms.storage import Storage
from tests.storage_fixtures import ADMIN,FixtureScanner,setup,payload,picture,legacy


class RoutesTests(unittest.TestCase):
    def test_upload_receipt_get_recovers_exact_version_and_stays_read_only(self):
        meta=payload(self.devices[0],key='QA-HTTP-RECOVERY')
        out,_=self.upload(meta=meta)
        path='/api/registry/upload-result/'+meta['request_key']+'?device_id='+self.devices[0]
        self.login(ADMIN)
        with connect(self.db) as c:
            before={t:c.execute('SELECT count(*) FROM '+t).fetchone()[0] for t in ('audit','mutation_receipts','document_versions','storage_jobs')}
        for _ in range(2):
            status,raw,_=self.request(path);self.assertEqual(status,200,raw)
            found=json.loads(raw)['upload'];self.assertEqual(found['version_id'],out['version_id']);self.assertEqual(found['sha256'],out['sha256'])
            self.assertNotIn('safety',found)
        with connect(self.db) as c:
            self.assertEqual({t:c.execute('SELECT count(*) FROM '+t).fetchone()[0] for t in before},before)
        self.assertEqual(self.request('/api/registry/upload-result/QA-UNKNOWN?device_id='+self.devices[0])[0],200)
        self.assertEqual(self.request(path.replace(self.devices[0],self.devices[1]))[0],403)
        self.assertEqual(self.request(path,actor='SIM-ADMIN-CS1')[0],200)
        self.assertIsNone(json.loads(self.request(path,actor='SIM-ADMIN-CS1')[1])['upload'])

    def test_busy_scratch_admission_has_bounded_retry_then_full_verified_download(self):
        out,data=self.ready();self.login(ADMIN)
        path='/api/registry/file/'+out['version_id']
        with connect(self.db) as writer:
            writer.execute('BEGIN IMMEDIATE');start=time.monotonic()
            status,body,headers=self.request(path)
            self.assertEqual(status,429,body);self.assertEqual(headers.get('Retry-After'),'1')
            self.assertLess(time.monotonic()-start,7)
            self.assertEqual(writer.execute('SELECT COUNT(*) FROM storage_scratch').fetchone()[0],0)
        status,body,_=self.request(path)
        self.assertEqual(status,200,body);self.assertEqual(body,data)
        self.assertEqual(hashlib.sha256(body).hexdigest(),out['sha256'])
        self.close_server()  # Join the successful response's final lease cleanup.
        with connect(self.db) as c:
            self.assertEqual(c.execute('SELECT COUNT(*) FROM storage_scratch').fetchone()[0],0)
            self.assertEqual(c.execute('PRAGMA integrity_check').fetchone()[0],'ok')
            self.assertFalse(c.execute('PRAGMA foreign_key_check').fetchall())
            self.assertTrue(verify_audit(c)['valid'])

    def test_background_backup_returns_immediately_and_polls_with_current_authorization(self):
        from cmms.backup import backup_database
        copying=threading.Event();release=threading.Event()
        def delayed(*args,**kwargs):
            copying.set();assert release.wait(5);return backup_database(*args,**kwargs)
        with patch('app.backup_database',delayed):
            try:
                self.login(ADMIN);start=time.monotonic()
                status,raw,_=self.request('/api/backup',{'background':True});self.assertEqual(status,202,raw)
                self.assertLess(time.monotonic()-start,.5);job=json.loads(raw)['job_id'];self.assertTrue(copying.wait(3))
                status,raw,_=self.request('/api/backup',{'background':True});self.assertEqual(status,202);self.assertEqual(json.loads(raw)['job_id'],job)
                self.assertEqual(self.request('/api/registry/device/'+self.devices[0])[0],200)
                status,raw,_=self.request('/api/backup-status/'+job);self.assertEqual(status,200);self.assertEqual(json.loads(raw)['state'],'RUNNING')
                self.assertEqual(self.request('/api/backup-status/'+job,actor='SIM-BAO-CS1')[0],403)
                self.assertEqual(self.request('/api/backup-status/'+'0'*32)[0],404)
            finally:release.set()
            for _ in range(100):
                status,raw,_=self.request('/api/backup-status/'+job);result=json.loads(raw)
                if result['state']!='RUNNING':break
                time.sleep(.02)
            self.assertEqual(result['state'],'DONE',result)
        with connect(self.db) as c:c.execute('UPDATE actors SET active=0 WHERE id=?',(ADMIN,))
        self.assertEqual(self.request('/api/backup-status/'+job)[0],403)

    def test_background_backup_failure_is_explicit_without_completed_bundle(self):
        with patch('app.backup_database',side_effect=OSError('QA injected disk failure')):
            status,raw,_=self.request('/api/backup',{'background':True});self.assertEqual(status,202,raw);job=json.loads(raw)['job_id']
            for _ in range(100):
                status,raw,_=self.request('/api/backup-status/'+job);result=json.loads(raw)
                if result['state']!='RUNNING':break
                time.sleep(.02)
            self.assertEqual(result['state'],'FAILED');self.assertNotIn('result',result)

    def setUp(self):
        self.temp=tempfile.TemporaryDirectory();self.addCleanup(self.temp.cleanup)
        self.root=Path(self.temp.name);self.db=self.root/'routes-synthetic.sqlite3'
        self.reg,self.storage,self.scan,self.devices=setup(self.db)
        shutil.copytree(ROOT/'static',self.root/'static')
        # Join request handlers before removing their DB on Windows. Receiving
        # the HTTP body can precede the handler's final connection cleanup.
        self.server=ThreadingHTTPServer(('127.0.0.1',0),make_handler(self.db,self.root,self.storage));self.server.daemon_threads=False
        self.port=self.server.server_port
        self.thread=threading.Thread(target=self.server.serve_forever,daemon=True);self.thread.start()
        self.sessions={}
        self.addCleanup(self.close_server)

    def close_server(self):self.server.shutdown();self.server.server_close();self.thread.join(timeout=2)

    def request(self,path,body=None,actor=ADMIN,headers=None,method=None):
        h=dict(headers or {})
        if actor:
            if actor not in self.sessions:self.login(actor)
            cookie,csrf=self.sessions[actor];h.setdefault('Cookie',cookie);h.setdefault('X-CSRF-Token',csrf)
        if isinstance(body,dict):body=json.dumps(body).encode();h.setdefault('Content-Type','application/json')
        c=http.client.HTTPConnection('127.0.0.1',self.port,timeout=15)
        c.request(method or ('POST' if body is not None else 'GET'),path,body=body,headers=h)
        response=c.getresponse();data=response.read();hdr=dict(response.getheaders());status=response.status;c.close()
        return status,data,hdr

    def login(self,actor):
        status,data,_=self.request('/api/bootstrap',actor=None);b=json.loads(data)
        status,data,h=self.request('/api/session',{'actor_id':actor},actor=None,headers={'X-CSRF-Token':b['csrf']})
        self.assertEqual(status,200);s=json.loads(data);self.sessions[actor]=(h['Set-Cookie'].split(';')[0],s['csrf'])

    def upload(self,device=None,data=None,name='route.txt',actor=ADMIN,meta=None):
        data=data if data is not None else b'SYNTHETIC ROUTE EVIDENCE\n'*2000
        p=meta or payload(device or self.devices[0],name)
        status,body,_=self.request('/api/registry/upload-stream',data,actor,headers={
                'Content-Type':'application/octet-stream','X-Attachment-Metadata':quote(json.dumps(p))})
        self.assertEqual(status,202,body);return json.loads(body),data

    def ready(self,**kwargs):out,data=self.upload(**kwargs);self.storage.drain();return out,data

    def test_binary_upload_pending_list_status_download_all_use_storage(self):
        out,data=self.upload();vid=out['version_id']
        self.assertEqual(self.request('/api/registry/file/'+vid)[0],423)
        status,body,_=self.request('/api/registry/device/'+self.devices[0]);v=json.loads(body)['documents'][0]['versions'][0]
        self.assertEqual(v['process_status'],'CHECKING');self.assertEqual(v['source_sha'],out['sha256'])
        with connect(self.db) as c:
            self.assertEqual(c.execute('SELECT COUNT(*) FROM storage_attachments').fetchone()[0],1)
            self.assertEqual(c.execute('SELECT COUNT(*) FROM file_contents').fetchone()[0],0)
            self.assertIsNone(c.execute('SELECT file_sha256 FROM document_versions').fetchone()[0])
        self.storage.drain()
        status,body,_=self.request('/api/registry/file-status/'+vid);self.assertEqual(json.loads(body)['safety'],'CLEAN')
        status,body,h=self.request('/api/registry/file/'+vid);self.assertEqual(status,200);self.assertEqual(body,data)
        self.assertIn('attachment',h['Content-Disposition']);self.assertEqual(h['Cache-Control'],'private, no-store')

    def test_pdf_inline_and_authenticated_head_preserve_original_size_without_body(self):
        from tests.storage_fixtures import pdf
        out,raw=self.ready(data=pdf(),name='native.pdf');path='/api/registry/file/'+out['version_id']
        status,data,headers=self.request(path+'?inline=1')
        self.assertEqual(status,200);self.assertEqual(data,raw);self.assertTrue(headers['Content-Disposition'].startswith('inline;'))
        status,data,headers=self.request(path,method='HEAD',headers={'Range':'bytes=0-5'})
        self.assertEqual(status,200);self.assertEqual(data,b'');self.assertEqual(int(headers['Content-Length']),len(raw))
        self.assertEqual(self.request(path,method='HEAD',actor=None)[0],401)

    def test_json_adapter_route_uses_same_metadata_filesystem(self):
        data=b'SYNTHETIC JSON COMPATIBILITY\n'*2000;p=payload(self.devices[0]);p['base64']=base64.b64encode(data).decode()
        status,body,_=self.request('/api/registry/upload',p);self.assertEqual(status,200,body);vid=json.loads(body)['version_id']
        self.storage.drain();self.assertEqual(self.request('/api/registry/file/'+vid)[1],data)
        with connect(self.db) as c:self.assertEqual(c.execute('SELECT count(*) FROM file_contents').fetchone()[0],0)

    def test_range_206_416_suffix_open_end_malformed_auth_first(self):
        out,data=self.ready();url='/api/registry/file/'+out['version_id']
        for r,expected in [('bytes=3-9',data[3:10]),('bytes=-8',data[-8:]),('bytes=10-',data[10:])]:
            status,body,h=self.request(url,headers={'Range':r});self.assertEqual(status,206);self.assertEqual(body,expected);self.assertIn('Content-Range',h)
        for r in ['garbage','bytes=1-2,4-5','bytes=9999999-','bytes=-0','bytes=9-2']:
            status,body,h=self.request(url,headers={'Range':r});self.assertEqual(status,416);self.assertEqual(h['Content-Range'],'bytes */'+str(len(data)))
        status,body,h=self.request(url,actor='SIM-BAO-CS2',headers={'Range':'bytes=0-2'})
        self.assertEqual(status,403);self.assertNotIn('Content-Range',h)

    def test_acl_viewer_site_financial_all_routes(self):
        out,data=self.ready(data=picture(),name='scope.png');vid=out['version_id']
        for actor,expected in [('SIM-XEM',403),('SIM-BAO-CS2',403),(None,401)]:
            for route in ['/api/registry/file/','/api/registry/preview/','/api/registry/file-status/']:
                self.assertEqual(self.request(route+vid,actor=actor)[0],expected)
        p=payload(self.devices[0],classification='FINANCIAL');f,_=self.ready(meta=p)
        self.assertEqual(self.request('/api/registry/file/'+f['version_id'],actor='SIM-BAO-CS1')[0],403)
        self.assertEqual(self.request('/api/registry/storage-metrics',actor='SIM-BAO-CS1')[0],403)

    def test_upload_wrong_permissions_scope_csrf_host_do_not_stage(self):
        p=payload(self.devices[1]);headers={'Content-Type':'application/octet-stream','X-Attachment-Metadata':quote(json.dumps(p))}
        for actor in ['SIM-XEM','SIM-BAO-CS1','SIM-ADMIN-CS1']:
            status,_,_=self.request('/api/registry/upload-stream',b'SYNTHETIC',actor,headers=headers);self.assertEqual(status,403)
        self.assertEqual(self.request('/api/registry/upload-stream',b'SYNTHETIC',headers={**headers,'X-CSRF-Token':'wrong'})[0],403)
        self.assertEqual(self.request('/api/registry/upload-stream',b'SYNTHETIC',headers={**headers,'Host':'foreign.invalid'})[0],403)
        with connect(self.db) as c:self.assertEqual(c.execute('SELECT count(*) FROM storage_uploads').fetchone()[0],0)
    def test_capacity_429_advises_retry_without_original_bytes(self):
        from cmms.service import Error
        out,data=self.ready();url='/api/registry/file/'+out['version_id']
        with patch.object(self.storage,'open_original',side_effect=Error('QA read slots busy',429)):
            status,raw,headers=self.request(url)
        self.assertEqual(status,429);self.assertEqual(headers['Retry-After'],'1')
        self.assertNotIn('Content-Range',headers);self.assertNotEqual(raw,data)
        self.assertEqual(self.request(url,actor='SIM-BAO-CS2')[0],403)
        with self.reg.open_file(ADMIN,out['version_id']) as content:self.assertEqual(b''.join(content.chunks()),data)
    def test_actual_two_slots_wait_then_429_and_recover_without_leaked_leases(self):
        out,data=self.ready();url='/api/registry/file/'+out['version_id'];held=[]
        try:
            held=[self.reg.open_file(ADMIN,out['version_id']) for _ in range(2)]
            started=time.monotonic();status,raw,headers=self.request(url)
            self.assertEqual(status,429);self.assertEqual(headers['Retry-After'],'1')
            self.assertNotEqual(raw,data);self.assertGreaterEqual(time.monotonic()-started,4.5)
            self.assertLess(time.monotonic()-started,8)
            self.assertEqual(self.request(url,actor='SIM-BAO-CS2')[0],403)
            with concurrent.futures.ThreadPoolExecutor(max_workers=1) as pool:
                queued=pool.submit(self.request,url);time.sleep(.25);self.assertFalse(queued.done())
                held.pop().close();status,raw,_=queued.result(timeout=10)
                self.assertEqual(status,200);self.assertEqual(raw,data)
        finally:
            for content in held:content.close()
        self.close_server()
        with connect(self.db) as c:self.assertEqual(c.execute('SELECT COUNT(*) FROM storage_scratch').fetchone()[0],0)
    def test_revoke_during_file_preparation_closes_content_before_response(self):
        out,data=self.ready();original=self.storage.open_original;prepared=[]
        def revoke(row):
            content=original(row);prepared.append(content)
            with connect(self.db) as c:c.execute('UPDATE actors SET active=0 WHERE id=?',(ADMIN,))
            return content
        with patch.object(self.storage,'open_original',side_effect=revoke):
            status,raw,_=self.request('/api/registry/file/'+out['version_id'])
        self.assertEqual(status,403);self.assertNotEqual(raw,data);self.assertTrue(prepared[0].stream.closed)
        with connect(self.db) as c:
            self.assertEqual(c.execute('SELECT COUNT(*) FROM storage_scratch').fetchone()[0],0)
            c.execute('UPDATE actors SET active=1 WHERE id=?',(ADMIN,))
        with self.reg.open_file(ADMIN,out['version_id']) as content:self.assertEqual(b''.join(content.chunks()),data)

    def test_no_hash_link_path_existence_or_dedup_flag_exposed(self):
        a,_=self.ready();b,_=self.ready()
        self.assertNotIn('dedup',json.dumps(b).lower());self.assertNotIn('storage_key',b);self.assertNotIn('blob_id',b)
        for url in ['/api/registry/file/'+a['sha256'],'/api/storage/'+a['sha256'],'/objects/'+a['sha256']]:self.assertEqual(self.request(url)[0],404)
        p={**payload(self.devices[0]),'blob_id':a['sha256']}
        status,_,_=self.request('/api/registry/upload-stream',b'SYNTHETIC',headers={'Content-Type':'application/octet-stream','X-Attachment-Metadata':quote(json.dumps(p))});self.assertEqual(status,400)

    def test_preview_original_separate_shared_logbook_and_registry_metadata(self):
        out,data=self.ready(data=picture(),name='serial.png');vid=out['version_id']
        status,preview,h=self.request('/api/registry/preview/'+vid+'?kind=thumb');self.assertEqual(status,200);self.assertNotEqual(preview,data)
        self.assertEqual(h['X-Preview-Purpose'],'NAVIGATION_ONLY_NOT_ORIGINAL')
        self.assertEqual(self.request('/api/registry/file/'+vid)[1],data)
        for url in ['/api/registry/device/'+self.devices[0],'/api/logbook/device/'+self.devices[0]]:
            status,body,_=self.request(url);self.assertEqual(status,200);obj=json.loads(body);obj=obj.get('registry',obj)
            self.assertEqual(obj['documents'][0]['versions'][0]['id'],vid)
        for url in ['/registry.js','/logbook.js']:
            status,body,_=self.request(url,actor=None);self.assertEqual(status,200);self.assertIn(b'attachmentRecords(',body)
        # Batch upload/retry/session behavior is exercised by the DOM boundary suite.

    def test_live_scanner_unavailable_error_blocks_dedup_cache_range_and_legacy(self):
        first,data=self.ready(data=picture(),name='image.png');vid=first['version_id']
        self.assertEqual(self.request('/api/registry/preview/'+vid)[0],200)
        legacy_vid=legacy(self.db,self.devices[0],b'LEGACY SYNTHETIC')
        self.scan.available=False
        for url in ['/api/registry/file/'+vid,'/api/registry/preview/'+vid,'/api/registry/file/'+legacy_vid]:
            self.assertEqual(self.request(url,headers={'Range':'bytes=0-3'})[0],423)
        second,_=self.upload(data=data,name='dedup.png');self.storage.drain()
        self.assertEqual(self.request('/api/registry/file/'+second['version_id'])[0],423)
        with connect(self.db) as c:self.assertEqual(c.execute('SELECT count(*) FROM storage_blobs').fetchone()[0],1)
        self.scan.available=True;self.scan.error=True
        # Existing clean cache must not bypass a live scanner error.
        fresh,_=self.upload(data=data,name='live-error.png');self.storage.drain()
        self.assertEqual(self.request('/api/registry/preview/'+fresh['version_id'])[0],423)
        self.assertEqual(self.request('/api/registry/file/'+legacy_vid)[0],423)

    def test_route_retry_checks_rights_and_rechecks_retained_blob(self):
        out,data=self.ready();vid=out['version_id'];self.scan.error=True
        self.assertEqual(self.request('/api/registry/file/'+vid)[0],423);self.scan.error=False
        p={'simulation_ack':True,'request_key':'ROUTE-RETRY','version_id':vid}
        self.assertEqual(self.request('/api/registry/retry-file',p,actor='SIM-BAO-CS1')[0],403)
        self.assertEqual(self.request('/api/registry/retry-file',p)[0],200);self.storage.drain()
        self.assertEqual(self.request('/api/registry/file/'+vid)[1],data)

    def test_route_unlink_list_and_orphan_download_preview_block_original_retained(self):
        out,data=self.ready(data=picture(),name='unlink.png');vid=out['version_id']
        self.assertEqual(self.request('/api/registry/preview/'+vid)[0],200)
        p={'simulation_ack':True,'request_key':'ROUTE-UNLINK','document_id':out['document_id'],'device_id':self.devices[0],'reason':'Synthetic test'}
        self.assertEqual(self.request('/api/registry/unlink',p,actor='SIM-BAO-CS1')[0],403)
        self.assertEqual(self.request('/api/registry/unlink',p)[0],200)
        self.assertEqual(self.request('/api/registry/unlink',p)[0],200)
        for route in ['/api/registry/file/','/api/registry/preview/','/api/registry/file-status/']:self.assertEqual(self.request(route+vid)[0],404)
        body=json.loads(self.request('/api/registry/device/'+self.devices[0])[1]);self.assertEqual(body['documents'],[])
        with connect(self.db) as c:
            key=c.execute('SELECT storage_key FROM storage_blobs').fetchone()[0];self.assertTrue(self.storage.path(key).exists());self.assertTrue(verify_audit(c)['valid'])

    def test_shared_document_requires_all_device_sites_and_finance_access(self):
        p=payload(self.devices[0]);p['devices'].append({'device_id':self.devices[1],'expected_revision':1})
        out,data=self.ready(meta=p);vid=out['version_id']
        self.assertEqual(self.request('/api/registry/file/'+vid,actor='SIM-BAO-CS1')[0],403)
        limited=json.loads(self.request('/api/registry/device/'+self.devices[0],actor='SIM-BAO-CS1')[1]);self.assertEqual(limited['documents'],[])

    def test_cache_hit_lower_quota_and_concurrent_preview_reservations(self):
        a,_=self.ready(data=picture(),name='a.png');b,_=self.ready(data=picture(size=(640,480)),name='b.png')
        self.storage.config=replace(self.storage.config,cache_quota_bytes=350000)
        entered=threading.Event();go=threading.Event();real_parse=self.storage._parse
        def delayed(*args,**kw):
            preview=kw.get('preview') or (args[2] if len(args)>2 else None)
            if preview:entered.set();go.wait(10)
            return real_parse(*args,**kw)
        with patch.object(self.storage,'_parse',side_effect=delayed),concurrent.futures.ThreadPoolExecutor(max_workers=2) as pool:
            first=pool.submit(self.request,'/api/registry/preview/'+a['version_id'])
            self.assertTrue(entered.wait(10))
            second=self.request('/api/registry/preview/'+b['version_id']);self.assertEqual(second[0],507)
            same=self.request('/api/registry/preview/'+a['version_id']);self.assertEqual(same[0],429)
            go.set();self.assertEqual(first.result(timeout=10)[0],200)
        self.storage.config=replace(self.storage.config,cache_quota_bytes=1)
        self.assertEqual(self.request('/api/registry/preview/'+a['version_id'])[0],507)
        self.assertEqual(self.request('/api/registry/file/'+a['version_id'])[0],200)

    def test_real_process_http_uploads_overlap_separate_connections_one_blob(self):
        coord=self.root/'http-barrier';coord.mkdir();script=Path(__file__).with_name('process_http_upload.py')
        processes=[subprocess.Popen([sys.executable,'-X','utf8','-B',str(script),str(self.port),self.devices[0 if i==0 else 2],ADMIN if i==0 else 'SIM-ADMIN-CS1',str(i),str(coord)],stdout=subprocess.PIPE,stderr=subprocess.PIPE) for i in range(2)]
        try:
            until=time.monotonic()+15
            while time.monotonic()<until:
                with connect(self.db) as c:active=c.execute('SELECT count(*) FROM storage_uploads WHERE version_id IS NULL').fetchone()[0]
                if active==2:break
                time.sleep(.03)
            self.assertEqual(active,2,'Two actual upload streams must be in staging concurrently')
            (coord/'go').write_text('SYNTHETIC','ascii')
            for p in processes:
                stdout,stderr=p.communicate(timeout=20);self.assertEqual(p.returncode,0,stderr.decode(errors='replace'))
        finally:
            for p in processes:
                if p.poll() is None:p.kill();p.wait()
        self.storage.drain()
        with connect(self.db) as c:
            self.assertEqual(c.execute('SELECT count(*) FROM document_versions').fetchone()[0],2)
            self.assertEqual(c.execute('SELECT count(*) FROM storage_blobs').fetchone()[0],1)
            names=[r[0] for r in c.execute('SELECT file_name FROM document_versions ORDER BY file_name')]
            self.assertEqual(names,['process-0.txt','process-1.txt'])

    def test_server_restart_does_not_release_quarantined_upload(self):
        self.scan.available=False;out,data=self.upload();self.storage.drain()
        self.server.shutdown();self.server.server_close();self.thread.join()
        restarted=Storage(self.db) # Production default has no scanner; no test DI on restart.
        self.server=ThreadingHTTPServer(('127.0.0.1',0),make_handler(self.db,ROOT,restarted));self.server.daemon_threads=True
        self.port=self.server.server_port;self.sessions={}
        self.thread=threading.Thread(target=self.server.serve_forever,daemon=True);self.thread.start()
        for route in ['/api/registry/file/','/api/registry/preview/']:
            self.assertEqual(self.request(route+out['version_id'],headers={'Range':'bytes=0-1'})[0],423)

    def test_malformed_metadata_unsupported_header_and_fields(self):
        for h in [{'Content-Type':'text/plain'},{'Content-Type':'application/octet-stream','X-Attachment-Metadata':'not-json'},
                  {'Content-Type':'application/octet-stream','X-Attachment-Metadata':quote(json.dumps([]))}]:
            self.assertIn(self.request('/api/registry/upload-stream',b'SYNTHETIC',headers=h)[0],[400,415])
        status,body,_=self.request('/api/registry/device/'+self.devices[0]);self.assertEqual(json.loads(body)['documents'],[])

    def test_large_http_stream_memory_measured_no_request_or_response_fullbuffer(self):
        self.login(ADMIN);self.storage.config=replace(self.storage.config,max_upload_bytes=8*1024*1024)
        size=8*1024*1024
        class Source:
            def __init__(self):self.left=size
            def read(self,n):
                if n>65536:raise AssertionError('HTTP source asked for full buffer')
                n=min(n,self.left);self.left-=n;return b'L'*n
        cookie,csrf=self.sessions[ADMIN];p=payload(self.devices[0],name='http-large.txt')
        headers={'Cookie':cookie,'X-CSRF-Token':csrf,'Content-Type':'application/octet-stream',
                 'X-Attachment-Metadata':quote(json.dumps(p)),'Content-Length':str(size)}
        tracemalloc.start();c=http.client.HTTPConnection('127.0.0.1',self.port,timeout=20)
        c.request('POST','/api/registry/upload-stream',Source(),headers)
        response=c.getresponse();self.assertEqual(response.status,202);out=json.loads(response.read());c.close()
        self.storage.drain()
        c=http.client.HTTPConnection('127.0.0.1',self.port,timeout=20);c.request('GET','/api/registry/file/'+out['version_id'],headers={'Cookie':cookie})
        response=c.getresponse();self.assertEqual(response.status,200);h=hashlib.sha256();count=0
        while True:
            b=response.read(65536)
            if not b:break
            count+=len(b);h.update(b)
        c.close();_,peak=tracemalloc.get_traced_memory();tracemalloc.stop()
        self.assertEqual(count,size);self.assertEqual(h.hexdigest(),out['sha256']);self.assertLess(peak,5*1024*1024)
        (Path(os.environ.get('STORAGE_REPORT_DIR',self.root))/'http-memory-result.json').write_text(json.dumps({'source_bytes':size,'python_tracemalloc_peak_bytes':peak,'scope':'actual HTTP client+server pipeline; parser is bounded child'}),'utf-8')

    def test_backup_route_bundle_contains_db_manifest_original_and_no_partial_db_download(self):
        # Put test backup artifacts under this test's disposable directory, never main/real files.
        self.server.shutdown();self.server.server_close();self.thread.join()
        self.server=ThreadingHTTPServer(('127.0.0.1',0),make_handler(self.db,self.root,self.storage));self.server.daemon_threads=True
        self.port=self.server.server_port;self.sessions={};self.thread=threading.Thread(target=self.server.serve_forever,daemon=True);self.thread.start()
        out,data=self.ready();status,body,_=self.request('/api/backup',{});self.assertEqual(status,200,body);manifest=json.loads(body)
        self.assertEqual(len(manifest['storage']['files']),1)
        self.assertEqual(self.request('/api/backup-file/'+manifest['file'])[0],409)
        self.assertEqual(self.request('/api/backup-file/'+manifest['bundle'],actor='SIM-BAO-CS1')[0],403)
        status,bundle,_=self.request('/api/backup-file/'+manifest['bundle']);self.assertEqual(status,200)
        import zipfile
        with zipfile.ZipFile(io.BytesIO(bundle)) as archive:
            self.assertIn(manifest['file'],archive.namelist())
            self.assertIn(manifest['storage']['directory']+'/'+manifest['storage']['files'][0]['key'],archive.namelist())
