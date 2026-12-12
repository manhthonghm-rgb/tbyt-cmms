"""Synthetic ClamD wire peer and real local HTTP/storage integration, not real AV acceptance."""
from datetime import datetime, timedelta, timezone
from dataclasses import replace
import hashlib
import io
import json
import sqlite3
from pathlib import Path
import socketserver
import struct
import threading
import time
import unittest
from zipfile import ZipFile
from unittest.mock import patch
from urllib.parse import quote

from cmms.db import connect,verify_audit
from cmms.server_scanner import ClamDScanner
from cmms.storage import Storage,StorageConfig,worker_loop
from tests import test_storage_http as routes
from tests import test_repair_two_party as tp
from tests.storage_fixtures import payload,picture,pdf,ADMIN
from tests.operational_fixtures import IDS,body,step


class FakeClamd:
    """A protocol fixture only: never performs malware detection."""
    def __init__(self):
        fixture=self
        self.reply=b'stream: OK\0';self.streams=[];self.signature='28000';self.change_during_scan=False
        self.updated=datetime.now(timezone.utc)-timedelta(hours=1)
        class Handler(socketserver.BaseRequestHandler):
            def exact(self,n):
                data=bytearray()
                while len(data)<n:
                    block=self.request.recv(n-len(data))
                    if not block:raise ConnectionError('fixture EOF')
                    data.extend(block)
                return bytes(data)
            def handle(self):
                self.request.settimeout(3);command=bytearray()
                try:
                    while len(command)<128:
                        command.extend(self.exact(1))
                        if command[-1]==0:break
                    if command==b'zVERSION\0':
                        stamp=fixture.updated.strftime('%a %b %d %H:%M:%S %Y')
                        self.request.sendall(f'ClamAV 1.4.3/{fixture.signature}/{stamp}\0'.encode('ascii'))
                    elif command==b'zINSTREAM\0':
                        raw=bytearray()
                        while True:
                            n=struct.unpack('!I',self.exact(4))[0]
                            if not n:break
                            if n>65536 or len(raw)+n>8*1024*1024:raise ValueError('fixture limit')
                            raw.extend(self.exact(n))
                        fixture.streams.append(bytes(raw))
                        if fixture.change_during_scan:fixture.signature=str(int(fixture.signature)+1)
                        self.request.sendall(fixture.reply)
                except (OSError,ValueError):pass
        self.server=socketserver.ThreadingTCPServer(('127.0.0.1',0),Handler)
        self.server.daemon_threads=False
        self.thread=threading.Thread(target=self.server.serve_forever,daemon=True);self.thread.start()
    def scanner(self):return ClamDScanner(host='127.0.0.1',port=self.server.server_address[1],timeout=3)
    def close(self):self.server.shutdown();self.server.server_close();self.thread.join(3)


def formats():
    from openpyxl import Workbook
    doc=io.BytesIO()
    with ZipFile(doc,'w') as package:
        package.writestr('[Content_Types].xml','<Types xmlns="http://schemas.openxmlformats.org/package/2006/content-types"><Default Extension="rels" ContentType="application/vnd.openxmlformats-package.relationships+xml"/><Default Extension="xml" ContentType="application/xml"/><Override PartName="/word/document.xml" ContentType="application/vnd.openxmlformats-officedocument.wordprocessingml.document.main+xml"/></Types>')
        package.writestr('_rels/.rels','<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships"><Relationship Id="rId1" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/officeDocument" Target="word/document.xml"/></Relationships>')
        package.writestr('word/document.xml','<w:document xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main"><w:body><w:p><w:r><w:t>SYNTHETIC QA ONLY</w:t></w:r></w:p></w:body></w:document>')
    w=Workbook();w.active['A1']='SYNTHETIC QA ONLY';sheet=io.BytesIO();w.save(sheet);w.close()
    return {'txt':b'SYNTHETIC QA ONLY\n','png':picture(),'jpg':picture('JPEG','RGB'),
        'jpeg':picture('JPEG','RGB'),'pdf':pdf(),'docx':doc.getvalue(),'xlsx':sheet.getvalue()}


class ServerUploadTests(unittest.TestCase):
    setUp=routes.RoutesTests.setUp
    close_server=routes.RoutesTests.close_server
    request=routes.RoutesTests.request
    login=routes.RoutesTests.login
    upload=routes.RoutesTests.upload

    def server_scanner(self):
        daemon=FakeClamd();self.addCleanup(daemon.close)
        self.storage.scanner=daemon.scanner()
        return daemon

    def test_all_seven_extensions_queue_offline_survive_restart_then_roundtrip_over_http(self):
        daemon=self.server_scanner();scanner=self.storage.scanner
        saved=[]
        # Server temporarily unavailable: reception, idempotency and private durable storage still work.
        with patch.object(scanner,'refresh_health',return_value=False):
            for extension,raw in formats().items():
                p=payload(self.devices[0],'qa.'+extension)
                for platform in ('Mobile QA','Desktop QA'):
                    status,reply,_=self.request('/api/registry/upload-stream',raw,headers={
                        'Content-Type':'application/octet-stream','User-Agent':platform,'X-Attachment-Metadata':quote(json.dumps(p))})
                    self.assertEqual(status,202,reply)
                    out=json.loads(reply)
                    if platform=='Mobile QA':first=out
                    else:self.assertEqual(out['version_id'],first['version_id'])
                saved.append((out,raw))
                self.assertEqual(self.request('/api/registry/file/'+out['version_id'])[0],423)
            self.assertEqual(self.storage.drain(),0)
        restarted=Storage(self.db,self.storage.config,daemon.scanner())
        self.storage.scanner=restarted.scanner
        self.assertEqual(self.storage.drain(),7)
        self.storage.scanner=daemon.scanner()  # A new process can use the persisted, endpoint-bound proof context.
        for out,raw in saved:
            with self.subTest(version=out['version_id']):
                status,reply,_=self.request('/api/registry/file-status/'+out['version_id'])
                self.assertEqual(json.loads(reply)['safety'],'CLEAN',reply)
                self.storage.scanner.last_seen=float('-inf')
                status,reply,h=self.request('/api/registry/file/'+out['version_id'])
                self.assertEqual(status,200,reply);self.assertEqual(reply,raw)
                self.assertEqual(hashlib.sha256(reply).hexdigest(),out['sha256'])
        with connect(self.db) as c:
            self.assertEqual(c.execute('SELECT count(*) FROM document_versions').fetchone()[0],7)
            self.assertEqual(c.execute("SELECT count(*) FROM storage_jobs WHERE state='DONE'").fetchone()[0],7)
            self.assertEqual(c.execute("SELECT count(*) FROM storage_blobs WHERE encoding='raw'").fetchone()[0],6)
            self.assertTrue(verify_audit(c)['valid'])
        self.assertEqual(len(daemon.streams),6)  # jpg/jpeg share the identical, already verified original.

    def test_format_magic_active_empty_size_and_unauthorized_cases(self):
        daemon=self.server_scanner()
        invalid=[('fake.png',b'SYNTHETIC TEXT'),('fake.jpg',picture()),('fake.pdf',b'%PDF-broken'),
            ('fake.docx',b'PK\x03\x04broken'),('fake.xlsx',b'PK\x03\x04broken'),
            ('bad.txt',b'\xff\xfe'),('active.pdf',pdf('active'))]
        for name,raw in invalid:
            out,_=self.upload(name=name,data=raw);self.storage.drain()
            status,reply,_=self.request('/api/registry/file-status/'+out['version_id'])
            self.assertNotEqual(json.loads(reply)['safety'],'CLEAN',name)
            self.assertEqual(self.request('/api/registry/file/'+out['version_id'])[0],423)
        for name,raw,expected in [('bad.exe',b'QA',415),('empty.txt',b'',413)]:
            p=payload(self.devices[0],name)
            status,_,_=self.request('/api/registry/upload-stream',raw,headers={
                'Content-Type':'application/octet-stream','X-Attachment-Metadata':quote(json.dumps(p))})
            self.assertEqual(status,expected,name)
        # The declared size is rejected before the server reads any body. Sending
        # 8 MiB concurrently with its early 413/close races into BrokenPipe on POSIX.
        with connect(self.db) as c:
            before=tuple(c.execute('SELECT count(*) FROM '+table).fetchone()[0]
                for table in ('document_versions','storage_jobs'))
        p=payload(self.devices[0],'large.txt')
        status,reply,_=self.request('/api/registry/upload-stream',b'',headers={
            'Content-Type':'application/octet-stream','Content-Length':str(8*1024*1024+1),
            'X-Attachment-Metadata':quote(json.dumps(p))})
        self.assertEqual(status,413,reply)
        self.assertIn('error',json.loads(reply))
        with connect(self.db) as c:
            self.assertEqual(tuple(c.execute('SELECT count(*) FROM '+table).fetchone()[0]
                for table in ('document_versions','storage_jobs')),before)
        p=payload(self.devices[1],'scope.txt')
        status,_,_=self.request('/api/registry/upload-stream',b'QA',actor='SIM-BAO-CS1',headers={
            'Content-Type':'application/octet-stream','X-Attachment-Metadata':quote(json.dumps(p))})
        self.assertEqual(status,403)
        self.assertFalse(daemon.streams)  # Malformed content never reaches AV or becomes CLEAN.

    def test_infected_error_retry_limit_and_context_change_do_not_publish(self):
        daemon=self.server_scanner();daemon.reply=b'stream: Synthetic-Test FOUND\0'
        out,_=self.upload(data=b'QA INFECTED RESPONSE ONLY');self.storage.drain()
        self.assertEqual(json.loads(self.request('/api/registry/file-status/'+out['version_id'])[1])['safety'],'INFECTED')
        daemon.reply=b'stream: ERROR\0'
        out,_=self.upload(data=b'QA ERROR RESPONSE ONLY');self.storage.drain()
        with connect(self.db) as c:
            row=c.execute('SELECT state,attempts FROM storage_jobs WHERE version_id=?',(out['version_id'],)).fetchone()
            # First failure retained for automatic retry; reconnect never requires re-upload.
            self.assertEqual(row['state'],'QUEUED');self.assertEqual(row['attempts'],1)
        for _ in range(self.storage.config.max_attempts):
            self.storage.scanner.last_probe=float('-inf');self.storage.drain()
        with connect(self.db) as c:
            row=c.execute('SELECT state,attempts FROM storage_jobs WHERE version_id=?',(out['version_id'],)).fetchone()
            self.assertEqual(row['state'],'FAILED');self.assertEqual(row['attempts'],self.storage.config.max_attempts)
        daemon.reply=b'stream: OK\0';daemon.change_during_scan=True
        out,_=self.upload(data=b'QA CONTEXT CHANGE ONLY');self.storage.scanner.last_probe=float('-inf');self.storage.drain()
        self.assertNotEqual(json.loads(self.request('/api/registry/file-status/'+out['version_id'])[1])['safety'],'CLEAN')
        self.assertEqual(self.request('/api/registry/file/'+out['version_id'])[0],423)

    def test_older_clamav_signatures_verify_uploads_and_persisted_proofs(self):
        daemon=self.server_scanner()
        daemon.updated-=timedelta(days=4)
        out,raw=self.upload(data=b'QA OLDER DEFINITIONS')
        self.assertEqual(self.storage.drain(),1)
        status,reply,_=self.request('/api/registry/file-status/'+out['version_id'])
        self.assertEqual(status,200)
        self.assertEqual(json.loads(reply)['safety'],'CLEAN')
        self.storage.scanner=daemon.scanner()
        status,reply,_=self.request('/api/registry/file/'+out['version_id'])
        self.assertEqual((status,reply),(200,raw))

    def test_future_clamav_signature_timestamp_cannot_attest(self):
        daemon=self.server_scanner()
        daemon.updated=datetime.now(timezone.utc)+timedelta(minutes=5)
        out,_=self.upload(data=b'QA INVALID SIGNATURE TIME')
        self.assertEqual(self.storage.drain(),0)
        self.assertEqual(self.request('/api/registry/file/'+out['version_id'])[0],423)

    def test_unknown_or_public_endpoint_cannot_attest(self):
        daemon=self.server_scanner()
        for host in ('8.8.8.8','10.0.0.1','example.org'):
            with self.assertRaises(ValueError):ClamDScanner(host=host)
        with self.assertRaises(ValueError):StorageConfig(scanner_mode='server-clamd')
        configured=Storage(self.db,replace(self.storage.config,scanner_mode='server-clamd',clamd_host='127.0.0.1',clamd_port=daemon.server.server_address[1]))
        self.assertIsInstance(configured.scanner,ClamDScanner)

    def test_legacy_raw_and_gzip_recheck_on_server_without_reupload_then_offline_reads(self):
        saved=[]
        for raw in (b'SYNTHETIC LEGACY GZIP\n'*3000,b'QA'):
            out,_=self.upload(data=raw);self.storage.drain();saved.append((out,raw))
        with connect(self.db) as c:
            originals=[tuple(r) for r in c.execute('SELECT id,document_id,revision FROM document_versions ORDER BY id')]
            blobs=[tuple(r) for r in c.execute('SELECT id,encoding,stored_sha FROM storage_blobs ORDER BY id')]
            self.assertEqual({r[1] for r in blobs},{'raw','gzip'})
        daemon=self.server_scanner();self.assertEqual(self.storage.drain(),2)
        self.storage.scanner=daemon.scanner()
        for out,raw in saved:
            status,data,_=self.request('/api/registry/file/'+out['version_id'])
            self.assertEqual(status,200,data);self.assertEqual(data,raw)
        with connect(self.db) as c:
            self.assertEqual([tuple(r) for r in c.execute('SELECT id,document_id,revision FROM document_versions ORDER BY id')],originals)
            self.assertEqual([tuple(r) for r in c.execute('SELECT id,encoding,stored_sha FROM storage_blobs ORDER BY id')],blobs)
            self.assertTrue(verify_audit(c)['valid'])
        self.assertEqual(len(daemon.streams),2)

    def test_mid_scan_definition_update_invalidates_old_proof_immediately_and_retains_threat_result(self):
        daemon=self.server_scanner();old,_=self.upload(data=b'QA OLD CURRENT PROOF');self.storage.drain()
        daemon.change_during_scan=True
        pending,_=self.upload(data=b'QA NEW DEFINITION DURING SCAN');self.storage.drain()
        self.assertNotEqual(json.loads(self.request('/api/registry/file-status/'+old['version_id'])[1])['safety'],'CLEAN')
        self.assertEqual(self.request('/api/registry/file/'+old['version_id'])[0],423)
        daemon.change_during_scan=False;daemon.reply=b'stream: Synthetic-Threat FOUND\0'
        self.storage.drain()
        for out in (old,pending):
            self.assertEqual(json.loads(self.request('/api/registry/file-status/'+out['version_id'])[1])['safety'],'INFECTED')
            self.assertEqual(self.request('/api/registry/file/'+out['version_id'])[0],423)

    def test_temporary_db_contention_does_not_kill_worker_or_require_reupload(self):
        self.server_scanner();scanner=self.storage.scanner
        out,_=self.upload(data=b'QA TRANSIENT DB CONTENTION')
        recorder=scanner.context_recorder;attempts=[]
        def flaky(proof):
            attempts.append(True)
            if len(attempts)==1:
                scanner.last_probe=float('-inf')
                raise sqlite3.OperationalError('QA injected database lock')
            return recorder(proof)
        scanner.context_recorder=flaky
        stop=threading.Event();worker=threading.Thread(target=worker_loop,args=(self.storage,stop))
        with self.assertLogs('cmms.storage',level='WARNING'):
            worker.start()
            try:
                deadline=time.monotonic()+6
                while time.monotonic()<deadline:
                    with connect(self.db) as c:row=c.execute('SELECT safety FROM storage_attachments WHERE version_id=?',(out['version_id'],)).fetchone()
                    if row[0]=='CLEAN':break
                    time.sleep(.02)
                self.assertEqual(row[0],'CLEAN');self.assertTrue(worker.is_alive())
            finally:stop.set();worker.join(3)
        self.assertGreaterEqual(len(attempts),2);self.assertFalse(worker.is_alive())


class ServerRepairJourneyTests(unittest.TestCase):
    def test_upload_draft_scan_finish_and_real_department_receipt(self):
        case=tp.TwoPartyTests('test_normal_two_people_no_fabricated_check_release_signature_or_time')
        case.setUp();self.addCleanup(case.doCleanups);case.certification();case.open()
        daemon=FakeClamd();self.addCleanup(daemon.close)
        f=case.f;f['storage'].scanner=daemon.scanner()
        prepared=step(f,'finish',prepare_only=True,technical_ready=True,handling_ready=True,safety_basis='QA actual technician function result')
        raw=b'SYNTHETIC SERVER JOURNEY EVIDENCE\n'
        out=f['registry'].upload_stream(IDS['technician'],body(file_name='qa-journey.txt',title='QA ONLY',classification='DOCUMENT',metadata={'source_ref':'QA ONLY'},
            repair_context=prepared['context'],devices=[{'device_id':f['device_id'],'expected_revision':f['registry'].detail(IDS['technician'],f['device_id'])['revision']}]),io.BytesIO(raw),len(raw))
        prepared['payload']['evidence_links']=[out['repair_link_id']]
        self.assertEqual(f['storage'].drain(),1)
        f['storage'].scanner.last_seen=float('-inf')  # Receipt/finish do not require a personal machine or live daemon.
        confirmed=f['service'].mutate(IDS['technician'],'finish',prepared['entity_id'],prepared['payload'])
        repeated=f['service'].mutate(IDS['technician'],'finish',prepared['entity_id'],prepared['payload'])
        self.assertEqual(confirmed,repeated)
        self.assertEqual(confirmed['status'],'CHO_BAN_GIAO')
        d=f['service'].detail(IDS['reporter'],f['asset_id']);self.assertFalse(d['use_allowed'])
        finish=next(x for x in reversed(d['forms']) if x['stage']=='finish')
        f['service'].mutate(IDS['reporter'],'handover',d['orders'][0]['id'],body(revision=d['orders'][0]['revision'],receipt_status='NORMAL',technical_form_id=finish['id']))
        d=f['service'].detail(IDS['reporter'],f['asset_id']);self.assertTrue(d['use_allowed'])
        with connect(f['db']) as c:
            self.assertFalse(c.execute('SELECT 1 FROM releases').fetchone())
            self.assertFalse(c.execute("SELECT 1 FROM inspections WHERE purpose='SAU_SUA'").fetchone())
            self.assertEqual(c.execute('SELECT count(*) FROM handovers').fetchone()[0],1)
            self.assertTrue(verify_audit(c)['valid'])


if __name__=='__main__':unittest.main()
