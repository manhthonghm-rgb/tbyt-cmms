"""Synthetic proof/HTTP tests only. Never qualifies a real antivirus deployment."""
import hashlib
import io
import json
import tempfile
import time
import unittest
import zipfile
from datetime import datetime, timezone
from pathlib import Path
from unittest.mock import patch

from cmms.backup import backup_database, backup_space_status, restore_database
from cmms.backup_export import BackupScanner, verify_export, export_is_current
from cmms.db import connect, initialize, verify_audit
from cmms.scan_verdict import PROOF_POLICY


class SyntheticScanner(BackupScanner):
    def __init__(self):
        super().__init__(host='127.0.0.1',runtime_generation=lambda:'synthetic-generation')
        stamp=datetime.now(timezone.utc).isoformat()
        self.current_evidence=dict(engine_version='1.4.3',signature_version='28000',checked_at=stamp,
            signature_updated_at=stamp,service_enabled=True,antivirus_enabled=True)
        self.seen=[];self.mode='clean'
    def refresh_health(self):return self.mode!='offline'
    def scan_file(self, source, *, timeout):
        source.seek(0)
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / 'synthetic-bundle.zip'
            path.write_bytes(source.read())
            return self.scan(path)

    def scan(self,path):
        data=Path(path).read_bytes();self.seen.append(data)
        proof={**self.current_evidence,'policy':PROOF_POLICY,'scanner':self.tag,'job_id':'a'*64,
            'sha256':hashlib.sha256(data).hexdigest(),'bytes':len(data),'exit_code':0,'unchanged':True}
        if self.mode=='wrong_digest':proof['sha256']='0'*64
        if self.mode=='missing':return {'safety':'CLEAN'}
        if self.mode=='infected':return {'safety':'INFECTED'}
        if self.mode=='changed':self.current_evidence['signature_version']='28001'
        return {'safety':'CLEAN','evidence':proof}


class ExportTests(unittest.TestCase):
    def setUp(self):
        self.temp=tempfile.TemporaryDirectory();self.addCleanup(self.temp.cleanup)
        self.root=Path(self.temp.name);self.db=self.root/'db.sqlite3';initialize(self.db)
        self.scanner=SyntheticScanner()
    def snapshot(self,blob=None):
        if blob is not None:
            with connect(self.db) as c:
                c.execute('CREATE TABLE retained_source(content BLOB)')
                c.execute('INSERT INTO retained_source VALUES(?)',(blob,))
        info=backup_database(self.db,self.root/'backups')
        return self.root/'backups'/info['file']
    def test_scans_bundle_snapshot_manifest_and_retained_nested_bytes(self):
        buf=io.BytesIO()
        with zipfile.ZipFile(buf,'w') as z:z.writestr('original.txt',b'WHOLE SOURCE')
        snapshot=self.snapshot(b'PREPENDED SFX'+buf.getvalue())
        export=verify_export(snapshot,self.scanner)
        self.assertEqual(export['data'],snapshot.with_suffix('.zip').read_bytes())
        self.assertIn(b'WHOLE SOURCE',self.scanner.seen)
        self.assertIn(snapshot.read_bytes(),self.scanner.seen)
        self.assertTrue(export_is_current(export,self.scanner))
        snapshot.with_suffix('.zip').write_bytes(b'REPLACED AFTER VERIFICATION')
        self.assertTrue(export['data'].startswith(b'PK'))
        self.assertTrue(export_is_current(export,self.scanner))
    def test_all_scan_failures_fail_closed(self):
        snapshot=self.snapshot()
        for mode in ('wrong_digest','missing','infected','changed'):
            with self.subTest(mode=mode):
                scanner=SyntheticScanner();scanner.mode=mode
                with self.assertRaises(ValueError):verify_export(snapshot,scanner)
    def test_whole_zip_substitution_before_acquisition_is_rejected(self):
        import sqlite3
        from contextlib import closing
        snapshot=self.snapshot()
        expected=json.loads(snapshot.with_suffix('.manifest.json').read_text())
        with zipfile.ZipFile(snapshot.with_suffix('.zip')) as archive:
            members={name:archive.read(name) for name in archive.namelist()}
        with closing(sqlite3.connect(':memory:')) as connection:
            connection.deserialize(members[snapshot.name])
            connection.execute("UPDATE actors SET name='SUBSTITUTED NAME' WHERE id='SIM-QUAN-TRI'")
            connection.commit();members[snapshot.name]=connection.serialize()
        modified=dict(expected,sha256=hashlib.sha256(members[snapshot.name]).hexdigest())
        members[snapshot.with_suffix('.manifest.json').name]=json.dumps(modified).encode()
        with zipfile.ZipFile(snapshot.with_suffix('.zip'),'w') as archive:
            for name,data in members.items():archive.writestr(name,data)
        # The replacement is internally consistent; the creation receipt is the binding.
        self.assertTrue(verify_export(snapshot,self.scanner)['data'])
        with self.assertRaisesRegex(ValueError,'CREATED_MANIFEST_MISMATCH'):
            verify_export(snapshot,self.scanner,expected_manifest=expected)
    def test_missing_scanner_is_not_an_opt_in(self):
        with self.assertRaisesRegex(ValueError,'NOT_CONFIGURED'):verify_export(self.snapshot(),None)
    def test_unknown_duplicate_and_traversal_members_fail_closed(self):
        for name in ('extra','../escape'):
            snapshot=self.snapshot()
            with zipfile.ZipFile(snapshot.with_suffix('.zip'),'a') as z:z.writestr(name,b'extra')
            with self.assertRaises(ValueError):verify_export(snapshot,self.scanner)
    def test_outer_bundle_limit_is_distinct_from_member_limit(self):
        snapshot=self.snapshot()
        bundle=snapshot.with_suffix('.zip')
        with zipfile.ZipFile(bundle) as archive:
            members={name:archive.read(name) for name in archive.namelist()}
        with zipfile.ZipFile(bundle,'w',zipfile.ZIP_STORED) as archive:
            for name,data in members.items():archive.writestr(name,data)
        size=bundle.stat().st_size
        largest_member=max(map(len,members.values()))
        self.assertGreater(size,largest_member)
        with patch('cmms.backup_export.MAX_BUNDLE',size), patch('cmms.backup_export.MAX_OBJECT',largest_member):
            export=verify_export(snapshot,self.scanner,manual=True)
            with export['file'] as staged:
                self.assertEqual(export['bytes'], size)
                self.assertEqual(export['sha256'], hashlib.sha256(bundle.read_bytes()).hexdigest())
                original = bundle.read_bytes()
                bundle.write_bytes(b'replaced after verification')
                staged.seek(0)
                self.assertEqual(staged.read(), original)
                bundle.write_bytes(original)
            self.assertNotIn('data', export)
            with self.assertRaisesRegex(ValueError,'BACKUP_OBJECT_LIMIT'):
                verify_export(snapshot,self.scanner)
        with patch('cmms.backup_export.MAX_BUNDLE',size-1):
            with self.assertRaisesRegex(ValueError,'BACKUP_BUNDLE_SIZE_LIMIT'):
                verify_export(snapshot,self.scanner,manual=True)
        with patch('cmms.backup_export.MAX_OBJECT',largest_member-1):
            with self.assertRaisesRegex(ValueError,'BACKUP_MEMBER_INVALID'):
                verify_export(snapshot,self.scanner,manual=True)
            with self.assertRaisesRegex(ValueError,'BACKUP_OBJECT_LIMIT'):
                verify_export(snapshot,self.scanner)

    def test_nested_expansion_limit(self):
        buf=io.BytesIO()
        with zipfile.ZipFile(buf,'w',zipfile.ZIP_DEFLATED) as z:z.writestr('large',b'a'*100000)
        snapshot=self.snapshot(buf.getvalue())
        with patch('cmms.backup_export.MAX_TOTAL',50000):
            with self.assertRaisesRegex(ValueError,'LIMIT'):verify_export(snapshot,self.scanner)
    def test_empty_directory_count_is_bounded(self):
        buf=io.BytesIO()
        with zipfile.ZipFile(buf,'w') as z:
            for n in range(4097):z.writestr(str(n)+'/',b'')
        with self.assertRaisesRegex(ValueError,'MEMBER_LIMIT'):
            verify_export(self.snapshot(buf.getvalue()),self.scanner)
    def test_nonempty_directory_member_is_rejected(self):
        buf=io.BytesIO()
        with zipfile.ZipFile(buf,'w') as z:z.writestr('payload/',b'HIDDEN PAYLOAD')
        with self.assertRaisesRegex(ValueError,'ARCHIVE_AMBIGUOUS'):
            verify_export(self.snapshot(buf.getvalue()),self.scanner)
    def test_unsupported_archive_is_not_silently_skipped(self):
        with self.assertRaisesRegex(ValueError,'UNSUPPORTED_ARCHIVE'):
            verify_export(self.snapshot(b'Rar!unparsed'),self.scanner)
    def test_expiry_scanner_drift_offline_and_cached_digest(self):
        export=verify_export(self.snapshot(),self.scanner)
        for changed in ({'expires_at':0},{'data':b'tamper'},{'sha256':'0'*64},{'bytes':0}):
            self.assertFalse(export_is_current({**export,**changed},self.scanner))
        self.scanner.mode='offline';self.assertFalse(export_is_current(export,self.scanner))
        self.scanner.mode='clean';self.scanner.current_evidence['signature_version']='28001'
        self.assertFalse(export_is_current(export,self.scanner))
    def test_deadline_includes_scans(self):
        snapshot=self.snapshot()
        original=self.scanner.scan
        def slow(path):
            result=original(path);clock[0]=121;return result
        clock=[0]
        with patch('cmms.backup_export.time.monotonic',side_effect=lambda:clock[0]),patch.object(self.scanner,'scan',side_effect=slow):
            with self.assertRaisesRegex(ValueError,'TIMEOUT'):verify_export(snapshot,self.scanner)
    def test_internal_sqlite_blob_is_scanned(self):
        with connect(self.db) as c:
            c.execute('ANALYZE')
            c.execute("INSERT INTO sqlite_stat1 VALUES('audit',NULL,?)",(b'INTERNAL BLOB',))
        verify_export(self.snapshot(),self.scanner)
        self.assertIn(b'INTERNAL BLOB',self.scanner.seen)
    def test_runtime_generation_required_and_changed_blocks(self):
        snapshot=self.snapshot()
        self.scanner.runtime_generation=None
        with self.assertRaisesRegex(ValueError,'PROFILE_UNAVAILABLE'):verify_export(snapshot,self.scanner)
        self.scanner.runtime_generation=lambda:'before'
        export=verify_export(snapshot,self.scanner)
        self.scanner.runtime_generation=lambda:'after'
        self.assertFalse(export_is_current(export,self.scanner))
    def test_upload_client_limit_is_unchanged(self):
        from cmms.server_scanner import ClamDScanner
        self.assertEqual(ClamDScanner.max_file_bytes,8*1024*1024)
        self.assertEqual(BackupScanner.max_file_bytes,320*1024*1024)


from tests import test_storage_http as routes
from tests.storage_fixtures import ADMIN
from app import make_handler


class ExportHTTPTests(unittest.TestCase):
    close_server=routes.RoutesTests.close_server
    request=routes.RoutesTests.request
    login=routes.RoutesTests.login
    upload=routes.RoutesTests.upload
    def setUp(self):
        self.backup_scanner=SyntheticScanner()
        def handler(*args,**kwargs):return make_handler(*args,**kwargs,backup_scanner=self.backup_scanner)
        with patch.object(routes,'make_handler',side_effect=handler):routes.RoutesTests.setUp(self)
    def create(self):
        status,raw,_=self.request('/api/backup',{'background':True})
        self.assertEqual(status,202,raw);job=json.loads(raw)['job_id']
        for _ in range(100):
            status,raw,_=self.request('/api/backup-status/'+job);out=json.loads(raw)
            if out['state']!='RUNNING':break
            time.sleep(.02)
        self.assertEqual(out['state'],'DONE',out)
        self.assertIn('export',out['result'])
        return out['result']
    def test_manual_reverify_reuses_the_saved_snapshot_and_rechecks_access(self):
        def result_for(job):
            for _ in range(100):
                status,raw,_=self.request('/api/backup-status/'+job)
                self.assertEqual(status,200,raw)
                out=json.loads(raw)
                if out['state']!='RUNNING':
                    self.assertEqual(out['state'],'DONE',out)
                    return out['result']
                time.sleep(.02)
            self.fail('Backup job did not settle')

        self.backup_scanner.mode='wrong_digest'
        status,raw,_=self.request('/api/backup',{'background':True})
        self.assertEqual(status,202,raw)
        job=json.loads(raw)['job_id']
        first=result_for(job)
        self.assertEqual(first['download_block_reason'],'BACKUP_EXPORT_VERIFICATION_FAILED')
        bundle=self.root/'backups'/first['bundle']
        original=bundle.read_bytes()
        self.assertEqual(self.request('/api/backup-file/'+bundle.name)[0],423)
        request={'verify_job_id':job}
        self.assertEqual(self.request('/api/backup',request,actor='SIM-BAO-CS1')[0],403)
        self.assertEqual(self.request('/api/backup',{'verify_job_id':'0'*32})[0],404)
        self.backup_scanner.mode='clean'
        status,raw,_=self.request('/api/backup',request)
        self.assertEqual(status,202,raw)
        self.assertEqual(json.loads(raw)['job_id'],job)
        verified=result_for(job)
        self.assertEqual(verified['file'],first['file'])
        self.assertEqual(list(bundle.parent.glob('*.zip')),[bundle])
        self.assertEqual(verified['export']['sha256'],hashlib.sha256(original).hexdigest())
        status,downloaded,_=self.request(verified['export']['url'])
        self.assertEqual(status,200,downloaded)
        self.assertEqual(downloaded,original)

    def test_retry_reuses_saved_manifest_for_quarantined_backup(self):
        out,_ = self.upload(data=b'SYNTHETIC ARCHIVAL SOURCE\n' * 2000)
        self.storage.drain()
        with connect(self.db) as conn:
            conn.execute(
                "UPDATE storage_attachments SET status='QUARANTINE', safety='UNVERIFIED' WHERE version_id=?",
                (out['version_id'],),
            )

        def submit_and_wait(payload):
            status,raw,_ = self.request('/api/backup', payload)
            self.assertEqual(status, 202, raw)
            job = json.loads(raw)['job_id']
            for _ in range(100):
                status,raw,_ = self.request('/api/backup-status/' + job)
                self.assertEqual(status, 200, raw)
                state = json.loads(raw)
                if state['state'] != 'RUNNING':
                    self.assertEqual(state['state'], 'DONE', state)
                    return job, state['result']
                time.sleep(.02)
            self.fail('Backup job did not settle')

        job, first = submit_and_wait({'background': True})
        self.assertEqual(first['download_block_detail'], 'QUARANTINE')
        bundle = self.root / 'backups' / first['bundle']
        original = bundle.read_bytes()

        request = {'verify_job_id': job}
        with patch('app.print', create=True) as printed:
            same_job, retried = submit_and_wait(request)
            printed.assert_called_once_with(
                'Backup export blocked:', 'BACKUP_ATTACHMENT_RESTRICTION (QUARANTINE)', flush=True,
            )
        self.assertEqual(same_job, job)
        self.assertEqual(retried['bundle'], bundle.name)
        self.assertEqual(retried.get('download_block_detail'), 'QUARANTINE')
        self.assertNotIn('export', retried)

        sidecar = bundle.with_suffix('.manifest.json')
        manifest = json.loads(sidecar.read_bytes())
        manifest['schema_version'] += 1
        sidecar.write_text(json.dumps(manifest), encoding='utf-8')
        with patch('app.print', create=True) as printed:
            same_job, blocked = submit_and_wait(request)
            printed.assert_called_once_with('Backup export blocked:', 'BACKUP_CREATED_MANIFEST_MISMATCH', flush=True)
        self.assertEqual(same_job, job)
        self.assertNotIn('export', blocked)
        self.assertNotIn('download_block_detail', blocked)
        self.assertEqual(self.request('/api/backup-file/' + bundle.name)[0], 423)
        self.assertEqual(list(bundle.parent.glob('*.zip')), [bundle])
        self.assertEqual(bundle.read_bytes(), original)

    def test_recovery_export_and_restore_preserve_quarantine_and_revocation(self):
        accepted = b'ACCEPTED TEST RECORD\n' * 2000
        self.upload(data=accepted)
        self.storage.drain()
        rejected, raw = self.upload(data=b'%PDF-1.4\nSYNTHETIC DAMAGED PDF\n%%EOF\n', name='rejected.pdf')
        version = rejected['version_id']
        with connect(self.db) as conn:
            conn.execute("UPDATE storage_attachments SET status='QUARANTINE', reason='PdfReadError' WHERE version_id=?", (version,))
            conn.execute("UPDATE storage_jobs SET state='FAILED', last_error='PdfReadError' WHERE version_id=?", (version,))
            key = conn.execute('SELECT temp_key FROM storage_uploads WHERE version_id=?', (version,)).fetchone()[0]
            full_space = backup_space_status(conn, self.root)['required_free_bytes']
            recovery_space = backup_space_status(conn, self.root, recovery=True)['required_free_bytes']
            self.assertEqual(full_space - recovery_space, 3 * len(accepted))

        self.assertEqual(self.request('/api/backup', {'recovery_only': True}, actor='SIM-BAO-CS1')[0], 403)
        self.assertEqual(self.request('/api/backup', {'recovery_only': 'true'})[0], 400)
        code, full, _ = self.request('/api/backup', {})
        self.assertEqual(code, 200)
        self.assertEqual(json.loads(full)['download_block_detail'], 'QUARANTINE')

        def recover():
            code, body, _ = self.request('/api/backup', {'recovery_only': True})
            self.assertEqual(code, 202, body)
            job_id = json.loads(body)['job_id']
            for _ in range(100):
                code, body, _ = self.request('/api/backup-status/' + job_id)
                self.assertEqual(code, 200, body)
                job = json.loads(body)
                if job['state'] != 'RUNNING':
                    self.assertEqual(job['state'], 'DONE', job)
                    return job['result']
                time.sleep(.02)
            self.fail('Recovery job did not settle')

        result = recover()
        self.assertTrue(result['bundle'].endswith('-recovery.zip'))
        self.assertEqual(result['storage']['excluded_files'], [{
            'version_id': version, 'key': key, 'bytes': len(raw),
            'sha256': hashlib.sha256(raw).hexdigest(), 'reason': 'PdfReadError',
        }])
        self.assertEqual(len(result['storage']['files']), 1)
        self.assertEqual(self.storage.path(key).read_bytes(), raw)
        code, payload, _ = self.request(result['export']['url'])
        self.assertEqual(code, 200)
        self.assertEqual(hashlib.sha256(payload).hexdigest(), result['export']['sha256'])
        extracted = self.root / 'extracted'
        with zipfile.ZipFile(io.BytesIO(payload)) as archive:
            self.assertNotIn(result['storage']['directory'] + '/' + key, archive.namelist())
            archive.extractall(extracted)

        with connect(self.db) as conn:
            conn.execute("UPDATE actors SET active=0 WHERE id='SIM-BAO-CS1'")
        target = self.root / 'restored.sqlite3'
        recovered = restore_database(extracted / result['file'], target, self.db)
        self.assertEqual(recovered['excluded_files'], result['storage']['excluded_files'])
        self.assertIn('SIM-BAO-CS1', recovered['revoked_preserved'])
        with connect(target) as conn:
            self.assertTrue(verify_audit(conn)['valid'])
            self.assertFalse(conn.execute('PRAGMA foreign_key_check').fetchall())
            self.assertEqual(conn.execute("SELECT active FROM actors WHERE id='SIM-BAO-CS1'").fetchone()[0], 0)
            self.assertEqual(tuple(conn.execute('SELECT status,safety FROM storage_attachments WHERE version_id=?',
                                                (version,)).fetchone()), ('QUARANTINE', 'UNVERIFIED'))
        self.assertFalse((target.with_suffix('.attachments') / key).exists())

        manifest_file = (extracted / result['file']).with_suffix('.manifest.json')
        manifest = json.loads(manifest_file.read_bytes())
        manifest['storage']['excluded_files'][0]['reason'] = 'PDF_OBJECT_LIMIT'
        manifest_file.write_text(json.dumps(manifest), encoding='utf-8')
        with self.assertRaisesRegex(ValueError, 'BACKUP_INVALID_EXCLUSIONS'):
            restore_database(extracted / result['file'], self.root / 'invalid.sqlite3', self.db)

        with connect(self.db) as conn:
            conn.execute("UPDATE storage_attachments SET safety='INFECTED' WHERE version_id=?", (version,))
        blocked = recover()
        self.assertNotIn('export', blocked)
        self.assertEqual(blocked['download_block_detail'], 'QUARANTINE')

    def test_background_consumer_pins_bytes_retries_ranges_and_audits(self):
        result=self.create();receipt=result['export']
        path=self.root/'backups'/result['bundle'];before=path.read_bytes()
        path.write_bytes(b'PATH SWAPPED')
        for _ in range(2):
            status,data,_=self.request(receipt['url'])
            self.assertEqual(status,200,data);self.assertEqual(data,before)
            self.assertEqual(hashlib.sha256(data).hexdigest(),receipt['sha256'])
        status,data,_=self.request(receipt['url'],headers={'Range':'bytes=0-9'})
        self.assertEqual(status,206);self.assertEqual(data,before[:10])
        with connect(self.db) as c:
            self.assertEqual(c.execute("SELECT count(*) FROM audit WHERE action='BACKUP_DOWNLOAD_AUTHORIZED'").fetchone()[0],3)
        self.assertEqual(self.request(receipt['url'],actor='SIM-BAO-CS1')[0],403)
    def test_cache_expiry_generation_change_and_no_cache_do_not_fallback(self):
        result=self.create();url=result['export']['url']
        self.assertEqual(self.request(url.replace('.zip','.sqlite3'))[0],423)
        self.backup_scanner.runtime_generation=lambda:'restarted'
        self.assertEqual(self.request(url)[0],423)
        self.backup_scanner.runtime_generation=lambda:'synthetic-generation'
        with patch('cmms.backup_export.time.time',return_value=result['export']['expires_at']+1):
            self.assertEqual(self.request(url)[0],423)
    def test_authority_revoked_during_scanner_health_never_releases(self):
        result=self.create()
        def revoke():
            with connect(self.db) as c:c.execute('UPDATE actors SET active=0 WHERE id=?',(ADMIN,))
            return True
        self.backup_scanner.refresh_health=revoke
        self.assertEqual(self.request(result['export']['url'])[0],403)
        with connect(self.db) as c:
            self.assertEqual(c.execute("SELECT count(*) FROM audit WHERE action='BACKUP_DOWNLOAD_AUTHORIZED'").fetchone()[0],0)
    def test_quarantined_snapshot_and_later_quarantine_remain_blocked(self):
        out,_=self.upload(data=b'SYNTHETIC ARCHIVAL SOURCE\n'*2000)
        self.storage.drain()
        result=self.create()
        for state in ('INFECTED','UNVERIFIED'):
            with connect(self.db) as c:c.execute('UPDATE storage_attachments SET safety=? WHERE version_id=?',(state,out['version_id']))
            self.assertEqual(self.request(result['export']['url'])[0],423)
            status,raw,_=self.request('/api/backup',{})
            self.assertEqual(status,200,raw);body=json.loads(raw)
            self.assertNotIn('export',body)
            self.assertEqual(body['download_block_detail'],'QUARANTINE' if state=='INFECTED' else 'REVIEW_PENDING')
        with connect(self.db) as c:c.execute("UPDATE storage_attachments SET safety='CLEAN',status='QUARANTINE' WHERE version_id=?",(out['version_id'],))
        self.assertEqual(self.request(result['export']['url'])[0],423)
        status,raw,_=self.request('/api/backup',{});body=json.loads(raw)
        self.assertNotIn('export',body)
        self.assertEqual(body['download_block_detail'],'QUARANTINE')
        with connect(self.db) as c:c.execute("UPDATE storage_attachments SET status='READY',scan_tag='' WHERE version_id=?",(out['version_id'],))
        status,raw,_=self.request('/api/backup',{});body=json.loads(raw)
        self.assertNotIn('export',body)
        self.assertEqual(body['download_block_detail'],'SCAN_PROOF')
    def test_retained_import_source_is_scanned_without_upload_guard_bypass(self):
        raw=b'SYNTHETIC IMPORT SOURCE'
        with connect(self.db) as c:
            c.execute('INSERT INTO registry_imports VALUES(?,?,?,?,?,?,?,?,?)',('QA-IMPORT',hashlib.sha256(raw).hexdigest(),'source.txt',raw,'{}','PREVIEWED',None,ADMIN,'2026-11-12T00:00:00Z'))
        result=self.create()
        self.assertIn(raw,self.backup_scanner.seen)
        self.assertEqual(self.request(result['export']['url'])[0],200)
    def test_orphan_blob_blocks_export_but_preserves_snapshot(self):
        raw=b'SYNTHETIC ORPHAN SOURCE';sha=hashlib.sha256(raw).hexdigest();key='objects/qa-orphan.raw'
        target=self.storage.path(key);target.parent.mkdir(parents=True,exist_ok=True);target.write_bytes(raw)
        with connect(self.db) as c:
            c.execute('INSERT INTO storage_blobs VALUES(?,?,?,?,?,?,?,?,?,?,?)',('QA-ORPHAN',self.storage.config.tenant,'QA',sha,len(raw),key,'raw',len(raw),sha,'VERIFIED','2026-11-12T00:00:00Z'))
        status,raw,_=self.request('/api/backup',{});result=json.loads(raw)
        self.assertEqual(status,200);self.assertNotIn('export',result)
        self.assertTrue((self.root/'backups'/result['bundle']).is_file())
        self.assertEqual(self.request('/api/backup-file/'+result['bundle'])[0],423)
    def test_foreign_tenant_blob_blocks_export(self):
        raw=b'SYNTHETIC FOREIGN TENANT SOURCE'
        self.upload(data=raw);self.storage.drain()
        second,_=self.upload(data=raw);self.storage.drain()
        with connect(self.db) as c:
            row=dict(c.execute('SELECT * FROM storage_blobs').fetchone())
            original=self.storage.path(row['storage_key']).read_bytes()
            row.update(id='QA-FOREIGN',tenant='OTHER-TENANT',storage_key='objects/qa-foreign.raw')
            target=self.storage.path(row['storage_key']);target.parent.mkdir(parents=True,exist_ok=True);target.write_bytes(original)
            c.execute('INSERT INTO storage_blobs VALUES(?,?,?,?,?,?,?,?,?,?,?)',tuple(row.values()))
            c.execute('UPDATE storage_attachments SET blob_id=? WHERE version_id=?',('QA-FOREIGN',second['version_id']))
        status,raw,_=self.request('/api/backup',{});self.assertEqual(status,200)
        self.assertNotIn('export',json.loads(raw))
    def test_attachment_blob_source_mismatch_blocks_export(self):
        self.upload(data=b'SYNTHETIC SOURCE MISMATCH');self.storage.drain()
        with connect(self.db) as c:c.execute('UPDATE storage_attachments SET source_sha=?',('f'*64,))
        status,raw,_=self.request('/api/backup',{});self.assertEqual(status,200)
        self.assertNotIn('export',json.loads(raw))
    def test_shared_deduplicated_blob_remains_exportable(self):
        raw=b'SYNTHETIC SHARED BLOB'
        self.upload(data=raw);self.storage.drain()
        self.upload(data=raw);self.storage.drain()
        with connect(self.db) as c:
            self.assertEqual(c.execute('SELECT count(*) FROM storage_blobs').fetchone()[0],1)
            self.assertEqual(c.execute('SELECT count(*) FROM storage_attachments').fetchone()[0],2)
        result=self.create();self.assertEqual(self.request(result['export']['url'])[0],200)
    def test_signature_drift_blocks_until_existing_worker_rechecks_attachment(self):
        from tests.test_server_scanner import FakeClamd
        daemon=FakeClamd();self.addCleanup(daemon.close)
        self.storage.scanner=daemon.scanner()
        self.upload(data=b'SYNTHETIC EXISTING RECHECK FLOW');self.storage.drain()
        self.create()
        daemon.signature='28001';self.storage.scanner.last_probe=float('-inf')
        self.assertTrue(self.storage.scanner.refresh_health())
        status,raw,_=self.request('/api/backup',{})
        self.assertEqual(status,200);self.assertNotIn('export',json.loads(raw))
        self.assertEqual(self.storage.drain(),1)
        result=self.create();self.assertEqual(self.request(result['export']['url'])[0],200)
    def test_failed_verification_has_no_link_and_no_download(self):
        self.backup_scanner.mode='wrong_digest'
        status,raw,_=self.request('/api/backup',{})
        self.assertEqual(status,200,raw);result=json.loads(raw)
        self.assertNotIn('export',result);self.assertTrue(result['download_block_reason'])
        self.assertEqual(self.request('/api/backup-file/'+result['bundle'])[0],423)


from tests import test_account_http as accounts

class OperationalExportSessionTests(unittest.TestCase):
    setUpClass=classmethod(accounts.AccountHTTPTests.setUpClass.__func__)
    tearDownClass=classmethod(accounts.AccountHTTPTests.tearDownClass.__func__)
    call=accounts.AccountHTTPTests.call
    login=accounts.AccountHTTPTests.login
    def setUp(self):
        self.backup_scanner=SyntheticScanner()
        def handler(*args,**kwargs):return make_handler(*args,**kwargs,backup_scanner=self.backup_scanner)
        with patch('app.make_handler',side_effect=handler):accounts.AccountHTTPTests.setUp(self)
    def test_operational_saved_zip_verifies_without_previous_job_id(self):
        csrf = self.login()
        status, created, _ = self.call('/api/backup', {'operational_ack': True}, csrf)
        self.assertEqual(status, 200, created)
        zip_name = created['bundle']
        body = {'verify_saved_file': zip_name, 'operational_ack': True}

        self.assertEqual(self.call('/api/backup', {**body, 'verify_saved_file': '../'+zip_name}, csrf)[0], 400)
        self.assertEqual(self.call('/api/backup', {**body, 'verify_saved_file': 'pilot-2026-11-29T064212_0000-000000.zip'}, csrf)[0], 404)
        status, pending, _ = self.call('/api/backup', body, csrf)
        self.assertEqual(status, 202, pending)
        for _ in range(100):
            status, job, _ = self.call('/api/backup-status/'+pending['job_id'])
            self.assertEqual(status, 200, job)
            if job['state']!='RUNNING':
                break
            time.sleep(.02)
        self.assertEqual(job['state'],'DONE',job)
        self.assertEqual(job['result']['bundle'],zip_name)
        self.assertEqual(job['result']['export']['sha256'],created['export']['sha256'])

    def test_password_revision_revocation_during_health_check_blocks_export(self):
        csrf=self.login()
        status,result,_=self.call('/api/backup',{'operational_ack':True},csrf)
        self.assertEqual(status,200,result);self.assertIn('export',result)
        def revoke():
            with connect(self.db) as c:c.execute('UPDATE auth_users SET revision=revision+1 WHERE actor_id=?',(self.admin,))
            return True
        self.backup_scanner.refresh_health=revoke
        self.assertEqual(self.call(result['export']['url'])[0],401)
        with connect(self.db) as c:
            self.assertEqual(c.execute("SELECT count(*) FROM audit WHERE action='BACKUP_DOWNLOAD_AUTHORIZED'").fetchone()[0],0)

if __name__=='__main__':unittest.main()
