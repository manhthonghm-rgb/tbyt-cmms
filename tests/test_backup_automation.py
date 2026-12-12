"""Isolated synthetic automation tests. No enrollment, production AV or real data."""
import base64
import copy
from datetime import datetime, timedelta, timezone
from email.message import Message
import hashlib
import http.client
import json
import os
from pathlib import Path
import shutil
import tempfile
import threading
import time
import unittest
from unittest.mock import patch

import app
from cmms.auth import Auth, SecurityConfig
from cmms.backup_automation import BackupAutomation, BackupOperationLock, write_private
from cmms.backup_export import verify_export, export_is_current
from cmms.clean import create_empty
from cmms.db import connect, verify_audit
from cmms.service import Error
from cmms.storage import Storage, StorageConfig
from tests.test_backup_export import SyntheticScanner

# Fixed clearly synthetic bytes exist only in disposable temporary fixtures.
TOKEN = base64.urlsafe_b64encode(b'Q' * 32).decode().rstrip('=')
DAY = datetime(2026, 11, 13, 10, 0, tzinfo=timezone.utc)


class AutomationTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.base = tempfile.TemporaryDirectory(prefix='CMMS_AUTOMATION_QA_')
        cls.template = Path(cls.base.name)/'template.sqlite3'
        create_empty(cls.template, tenant='cmms-operational', operational=True)
        cls.actor = Auth(cls.template).bootstrap_admin('qa-admin','QA ONLY','SYNTHETIC PASS PHRASE NOT REAL 123!')['actor_id']
        with connect(cls.template) as c:
            c.execute("INSERT INTO registry_meta VALUES('test_fixture_only','OPERATIONAL_AUTH_FIXTURE_V1')")

    @classmethod
    def tearDownClass(cls): cls.base.cleanup()

    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(prefix='CMMS_AUTOMATION_QA_')
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.db = self.root/'cmms.sqlite3'; shutil.copyfile(self.template,self.db)
        self.private = self.root/'private'; self.private.mkdir(mode=0o700)
        self.config = self.private/'automation.json'
        self.value = {'version':1,'enabled':True,'actor_id':self.actor,'starts_on':'2026-11-13','machines':[
            {'id':'QA-MACHINE','actor_id':self.actor,'enabled':True,
             'token_sha256':hashlib.sha256(TOKEN.encode()).hexdigest(),'expires_at':'2099-01-01T00:00:00+00:00'}]}
        write_private(self.config,self.value)
        self.scanner = SyntheticScanner()
        self.storage = Storage(self.db,StorageConfig(tenant='cmms-operational',compression_enabled=False))
        self.lock = BackupOperationLock(self.root/'backups'/'.operation.lock')
        self.auto = self.new_automation()

    def new_automation(self):
        return BackupAutomation(self.db,self.root/'backups',self.config,self.scanner,self.storage,self.lock)

    def headers(self, **extra):
        message = Message(); message['Authorization']='Bearer '+TOKEN
        for key,value in extra.items():message[key]=value
        return message

    def create(self, day=DAY):
        self.auto.tick(day)
        state=self.auto.state()['days'][day.date().isoformat()]
        self.assertEqual(state['state'],'COMPLETED',state)
        return state

    def download(self, name='pilot-scheduled-2026-11-13.zip'):
        headers=self.headers()
        with self.auto.request(headers,'file') as (machine,fingerprint):
            with self.auto.download(name,headers,machine,fingerprint) as result:return result

    def test_exact_vietnam_boundary_disabled_and_once_after_restart(self):
        self.auto.tick(DAY-timedelta(seconds=1))
        self.assertFalse(self.auto.state_root.exists())
        self.value['enabled']=False;write_private(self.config,self.value)
        self.auto.tick(DAY);self.assertFalse(self.auto.state_root.exists())
        self.value['enabled']=True;write_private(self.config,self.value)
        item=self.create();original=list((self.root/'backups').glob('*.zip'))
        self.new_automation().tick(DAY+timedelta(hours=1))
        self.assertEqual(list((self.root/'backups').glob('*.zip')),original)
        self.assertEqual(self.auto.state()['days']['2026-11-13'],item)
        with connect(self.db) as c:self.assertEqual(c.execute("SELECT COUNT(*) FROM audit WHERE action='SAO_LUU'").fetchone()[0],1)

    def test_latest_due_catchup_does_not_invent_daily_history(self):
        self.create(DAY+timedelta(days=5))
        self.assertEqual(set(self.auto.state()['days']),{'2026-11-18'})
        self.auto.tick(DAY)
        self.assertEqual(self.auto.status_error,'AUTOMATION_CLOCK_MOVED_BACKWARD')
        self.assertEqual(len(list((self.root/'backups').glob('*.zip'))),1)

    def test_failed_export_keeps_one_snapshot_retries_then_stops(self):
        self.scanner.mode='offline'
        for minutes in (0,16,32,48):self.auto.tick(DAY+timedelta(minutes=minutes))
        item=self.auto.state()['days']['2026-11-13']
        self.assertEqual(item['state'],'LOCAL_ONLY');self.assertEqual(item['attempts'],3)
        self.assertEqual(len(list((self.root/'backups').glob('*.zip'))),1)
        self.assertEqual(self.auto.index({})['items'],[])
        with self.assertRaises(Error):self.download()
        with connect(self.db) as c:self.assertEqual(c.execute("SELECT COUNT(*) FROM audit WHERE action='SAO_LUU'").fetchone()[0],1)

    def test_infected_archive_never_gets_completed_download_receipt(self):
        self.scanner.mode='infected';self.auto.tick(DAY)
        item=self.auto.state()['days']['2026-11-13']
        self.assertEqual(item['state'],'LOCAL_ONLY')
        self.assertNotIn('sha256',item)
        self.assertEqual(self.auto.index({})['items'],[])
        with self.assertRaises(Error):self.download()

    def test_reverify_recovers_same_snapshot_no_duplicate(self):
        self.scanner.mode='offline';self.auto.tick(DAY)
        original=(self.root/'backups'/'pilot-scheduled-2026-11-13.zip').read_bytes()
        self.scanner.mode='clean';self.auto.tick(DAY+timedelta(minutes=16))
        item=self.auto.state()['days']['2026-11-13'];self.assertEqual(item['state'],'COMPLETED')
        self.assertEqual(self.download()['data'],original)
        self.assertEqual(len(list((self.root/'backups').glob('*.zip'))),1)

    def test_crash_after_zip_before_receipt_recovers_without_recreation(self):
        self.create();state=self.auto.state();item=state['days']['2026-11-13']
        item.update(state='CREATING',attempts=1);item.pop('manifest');item.pop('sha256');item.pop('bytes')
        self.auto.save(state);self.new_automation().tick(DAY+timedelta(minutes=16))
        self.assertEqual(self.auto.state()['days']['2026-11-13']['state'],'COMPLETED')
        with connect(self.db) as c:self.assertEqual(c.execute("SELECT COUNT(*) FROM audit WHERE action='SAO_LUU'").fetchone()[0],1)

    def test_partial_interruption_retained_and_never_overwritten(self):
        with patch('cmms.backup._archive_exact',side_effect=OSError('synthetic failure')):
            self.auto.tick(DAY)
        paths=list((self.root/'backups').glob('pilot-*'));self.assertTrue(paths)
        self.auto.tick(DAY+timedelta(minutes=16))
        self.assertEqual(list((self.root/'backups').glob('pilot-*')),paths)
        self.assertEqual(self.auto.index({})['items'],[])

    def test_retained_initial_verification_retries_next_day_without_new_copy(self):
        self.scanner.mode='offline'
        for minutes in (0,16,32):self.auto.tick(DAY+timedelta(minutes=minutes))
        self.scanner.mode='clean'
        self.auto.tick(DAY+timedelta(days=1))
        self.auto.tick(DAY+timedelta(days=1,minutes=1))
        self.assertEqual(self.auto.state()['days']['2026-11-13']['state'],'COMPLETED')
        self.assertEqual(len(list((self.root/'backups').glob('*.zip'))),2)

    def test_busy_manual_or_second_process_does_not_consume_retry(self):
        self.assertTrue(self.lock.acquire())
        try:
            self.auto.tick(DAY);self.assertFalse(self.auto.state_root.exists())
            other=BackupOperationLock(self.root/'backups'/'.operation.lock')
            self.assertFalse(other.acquire())
        finally:self.lock.release()
        self.create()

    def test_large_archive_retry_reuses_original_and_closes_stream(self):
        with patch('cmms.backup_automation.verify_scheduled',side_effect=ValueError('BACKUP_OBJECT_LIMIT')):
            for minutes in (0,16,32): self.auto.tick(DAY+timedelta(minutes=minutes))
        path = self.root/'backups'/'pilot-scheduled-2026-11-13.zip'
        original = path.read_bytes()
        with patch('cmms.backup_export.SCHEDULED_STAGE_BYTES',1):
            self.auto.tick(DAY+timedelta(hours=1))
            headers=self.headers()
            with self.auto.request(headers,'file') as (machine,fingerprint):
                with self.auto.download(path.name,headers,machine,fingerprint) as result:
                    result['file'].seek(0)
                    self.assertEqual(result['file'].read(),original)
                self.assertTrue(result['file'].closed)
        self.assertEqual(self.auto.state()['days']['2026-11-13']['state'],'COMPLETED')
        self.assertEqual(original,path.read_bytes())
        self.assertEqual(len(list(path.parent.glob('*.zip'))),1)
        path.unlink()
        self.assertFalse(self.auto.index({})['items'])
        self.assertEqual(self.auto.status()['unavailable_count'],1)
        self.auto.tick(DAY+timedelta(hours=2))
        self.assertFalse(path.exists())

    def exhausted_large_migration(self):
        with patch('cmms.backup_automation.verify_scheduled',side_effect=ValueError('BACKUP_OBJECT_LIMIT')):
            for minutes in (0,16,32): self.auto.tick(DAY+timedelta(minutes=minutes))
        self.scanner.mode='missing'  # The scan did not produce an acceptable proof.
        self.auto.tick(DAY+timedelta(minutes=48))
        item=self.auto.state()['days'][DAY.date().isoformat()]
        self.assertTrue(item['staged_retry'])
        self.assertEqual(item['error'],'BACKUP_SCAN_NOT_VERIFIED')
        self.assertEqual(self.auto.index({})['items'],[])
        return self.root/'backups'/item['manifest']['bundle']

    def test_scan_budget_migration_observes_backoff_and_rechecks_same_bytes(self):
        path=self.exhausted_large_migration()
        expected=path.read_bytes()
        self.scanner.mode='clean'
        self.new_automation().tick(DAY+timedelta(minutes=62))
        self.assertEqual(self.auto.index({})['items'],[])
        self.new_automation().tick(DAY+timedelta(minutes=64))
        item=self.auto.state()['days'][DAY.date().isoformat()]
        self.assertTrue(item['scan_budget_retry'])
        self.assertEqual(item['state'],'COMPLETED')
        self.assertEqual(self.download()['data'],expected)
        self.assertEqual(list(path.parent.glob('*.zip')),[path])
        with connect(self.db) as c:
            self.assertEqual(c.execute("SELECT COUNT(*) FROM audit WHERE action='SAO_LUU'").fetchone()[0],1)

    def test_scan_budget_migration_stops_after_one_failure(self):
        path=self.exhausted_large_migration()
        self.scanner.mode='infected'
        self.new_automation().tick(DAY+timedelta(minutes=64))
        item=self.auto.state()['days'][DAY.date().isoformat()]
        self.assertTrue(item['scan_budget_retry'])
        self.assertEqual(item['state'],'LOCAL_ONLY')
        self.assertNotIn('sha256',item)
        self.scanner.mode='clean'
        self.new_automation().tick(DAY+timedelta(minutes=90))
        self.assertEqual(self.auto.state()['days'][DAY.date().isoformat()],item)
        self.assertEqual(self.auto.index({})['items'],[])
        self.assertTrue(path.exists())

    def test_scan_budget_migration_never_replaces_a_removed_archive(self):
        path=self.exhausted_large_migration()
        path.unlink()
        self.scanner.mode='clean'
        self.new_automation().tick(DAY+timedelta(minutes=64))
        self.assertFalse(path.exists())
        self.assertEqual(self.auto.index({})['items'],[])

    def test_recovery_receipt_download_and_restore(self):
        import zipfile
        from tests.storage_fixtures import setup,upload
        from cmms.backup import restore_database
        db=self.root/'fixture.sqlite3'
        registry,storage,_,devices=setup(db)
        upload(registry,devices[0]);storage.drain()
        bad=upload(registry,devices[0],b'%PDF-1.4\nSYNTHETIC DAMAGED PDF\n%%EOF\n','bad.pdf')
        with connect(db) as c:
            c.execute("UPDATE storage_attachments SET status='QUARANTINE',reason='PdfReadError' WHERE version_id=?",(bad['version_id'],))
            c.execute("UPDATE storage_jobs SET state='FAILED',last_error='PdfReadError' WHERE version_id=?",(bad['version_id'],))
        from cmms.backup import backup_database
        from cmms.backup_export import verify_scheduled
        folder=self.root/'daily'
        manifest=backup_database(db,folder)
        snapshot=folder/manifest['file']
        source=snapshot.with_suffix('.zip')
        original=source.read_bytes()
        result=verify_scheduled(snapshot,self.scanner,storage,manifest)
        self.assertEqual(result['recovery_excluded'],1)
        self.assertTrue(export_is_current(result,self.scanner,storage))
        with result['file'] as data, zipfile.ZipFile(data) as z:
            z.extractall(self.root/'restore')
        extracted=self.root/'restore'/(snapshot.stem+'-recovery.sqlite3')
        restored=restore_database(extracted,self.root/'isolated.sqlite3',db)
        self.assertEqual([r['version_id'] for r in restored['excluded_files']],[bad['version_id']])
        again=verify_scheduled(snapshot,self.scanner,storage,manifest,result)
        with again['file'] as data:
            data.seek(0)
            self.assertEqual(hashlib.sha256(data.read()).hexdigest(),result['sha256'])
        self.assertEqual(source.read_bytes(),original)
        with self.assertRaisesRegex(ValueError,'ARCHIVE_MISMATCH'):
            verify_scheduled(snapshot,self.scanner,storage,manifest,{**result,'sha256':'0'*64})
        with self.assertRaisesRegex(ValueError,'ARCHIVE_MISMATCH'):
            verify_scheduled(snapshot,self.scanner,storage,manifest,{**result,'recovery_excluded':0})
        self.scanner.mode='infected'
        with self.assertRaisesRegex(ValueError,'SCAN_NOT_VERIFIED'):
            verify_scheduled(snapshot,self.scanner,storage,manifest)

    def test_failed_durable_reservation_creates_no_snapshot(self):
        with patch('cmms.backup_automation.write_private',side_effect=OSError('synthetic disk full')):
            with self.assertRaises(OSError):self.auto.tick(DAY)
        self.assertFalse(list((self.root/'backups').glob('pilot-*')))

    def test_low_disk_space_preserves_existing_backups_no_archive(self):
        with patch('cmms.backup_automation.shutil.disk_usage',return_value=type('Disk',(),{'free':1})()):self.auto.tick(DAY)
        self.assertFalse(list((self.root/'backups').glob('*.zip')))
        self.assertEqual(self.auto.state()['days']['2026-11-13']['error'],'AUTOMATION_LOW_DISK_SPACE')

    def test_status_expired_and_expiring_are_distinct_and_expose_no_secret(self):
        self.value['machines'][0]['expires_at']='2000-01-01T00:00:00+00:00'
        write_private(self.config,self.value)
        status=self.auto.status();self.assertTrue(status['credential_expired']);self.assertFalse(status['credential_expiry_warning'])
        self.value['machines'][0]['expires_at']=(datetime.now(timezone.utc)+timedelta(days=1)).isoformat()
        write_private(self.config,self.value)
        status=self.auto.status();self.assertFalse(status['credential_expired']);self.assertTrue(status['credential_expiry_warning'])
        self.assertNotIn(self.value['machines'][0]['token_sha256'],json.dumps(status))
        self.assertNotIn(str(self.config),json.dumps(status))

    def test_existing_public_backup_directory_is_not_chmodded_or_used(self):
        folder=self.root/'backups';folder.mkdir(mode=0o755);folder.chmod(0o755)
        self.auto.tick(DAY)
        self.assertEqual(folder.stat().st_mode & 0o777,0o755)
        self.assertFalse(list(folder.glob('*.zip')))
        self.assertEqual(self.auto.state()['days']['2026-11-13']['state'],'FAILED')

    def test_disabled_app_and_local_timezone_do_not_require_zoneinfo_data(self):
        import zoneinfo
        import cmms.operational  # Existing module remains available on Windows.
        with patch('zoneinfo.ZoneInfo',side_effect=zoneinfo.ZoneInfoNotFoundError('synthetic missing tzdata')):
            handler=app.make_handler(self.db,storage=self.storage)
            self.assertIsNone(handler.backup_automation)
        self.assertEqual(self.auto.due_date(DAY).isoformat(),'2026-11-13')
        self.assertEqual(self.auto.due_date(DAY-timedelta(seconds=1)).isoformat(),'2026-11-12')

    def test_config_revoked_during_scan_releases_no_data(self):
        self.create();original=self.scanner.scan
        def revoke(path):
            result=original(path)
            self.value['machines'][0]['enabled']=False;write_private(self.config,self.value)
            return result
        self.scanner.scan=revoke
        with self.assertRaises(Error) as caught:self.download()
        self.assertEqual(caught.exception.status,401)

    def test_index_pagination_safe_contract_and_only_completed(self):
        for days in range(3):self.create(DAY+timedelta(days=days))
        page=self.auto.index({'limit':['2']})
        self.assertEqual(page['next_after'],'2026-11-14');self.assertEqual(len(page['items']),2)
        self.assertEqual(self.auto.index({'after':[page['next_after']]})['items'][0]['scheduled_date'],'2026-11-15')
        for query in ({'limit':['101']},{'after':['../../']},{'token':['secret']},{'limit':['1','2']}):
            with self.assertRaises(Error):self.auto.index(query)

    def test_expired_disabled_deleted_changed_token_and_cookie_refused(self):
        self.auto.authenticate(self.headers())
        for header in ('Cookie','Origin','Sec-Fetch-Site','Range','Expect'):
            with self.assertRaises(Error):self.auto.authenticate(self.headers(**{header:'x'}))
        duplicate=self.headers();duplicate['Authorization']='Bearer '+TOKEN
        with self.assertRaises(Error):self.auto.authenticate(duplicate)
        for change in ({'enabled':False},{'expires_at':'2000-01-01T00:00:00+00:00'},{'token_sha256':'a'*64}):
            value=copy.deepcopy(self.value);value['machines'][0].update(change);write_private(self.config,value)
            with self.assertRaises(Error) as caught:self.auto.authenticate(self.headers())
            self.assertEqual(caught.exception.status,401)
        self.config.unlink()
        with self.assertRaises(Error):self.auto.authenticate(self.headers())

    def test_department_scoped_backup_permission_is_insufficient(self):
        with connect(self.db) as c:c.execute("UPDATE department_grants SET department_id='QA-DEPARTMENT'")
        with self.assertRaises(Error) as caught:self.auto.authenticate(self.headers())
        self.assertEqual(caught.exception.status,403)
        self.auto.tick(DAY);self.assertEqual(self.auto.index({})['items'],[])

    def test_account_or_config_revoked_during_scan_releases_no_data(self):
        self.create();original=self.scanner.scan
        def revoke(path):
            result=original(path)
            with connect(self.db) as c:c.execute('UPDATE auth_users SET active=0')
            return result
        self.scanner.scan=revoke
        with self.assertRaises(Error) as caught:self.download()
        self.assertEqual(caught.exception.status,403)

    def test_revocation_in_final_health_check_releases_no_data(self):
        self.create();calls=[0]
        def health():
            calls[0]+=1
            if calls[0]>=2:
                with connect(self.db) as c:c.execute('UPDATE auth_users SET active=0')
            return True
        self.scanner.refresh_health=health
        with self.assertRaises(Error):self.download()

    def test_download_rechecks_genuine_scanner_and_identical_bytes(self):
        item=self.create();self.scanner.seen.clear()
        result=self.download();self.assertTrue(self.scanner.seen)
        self.assertEqual(result['data'],(self.root/'backups'/item['manifest']['bundle']).read_bytes())
        self.assertEqual(result['sha256'],item['sha256'])
        self.scanner.mode='offline'
        with self.assertRaises(Error) as caught:self.download()
        self.assertEqual(caught.exception.status,423)
        self.scanner.mode='clean'
        path=self.root/'backups'/item['manifest']['bundle'];path.write_bytes(b'QA SUBSTITUTION')
        with self.assertRaises(Error):self.download()

    def test_generation_change_midscan_and_ttl_expiry_fail_closed(self):
        self.create();original=self.scanner.scan
        def changed(path):
            result=original(path);self.scanner.runtime_generation=lambda:'changed';return result
        self.scanner.scan=changed
        with self.assertRaises(Error):self.download()
        self.scanner.scan=original;self.scanner.runtime_generation=lambda:'synthetic-generation'
        with patch('cmms.backup_export.export_is_current',return_value=False):
            # The module-local import must also be patched at the actual consumer.
            with patch('cmms.backup_automation.export_is_current',return_value=False):
                with self.assertRaises(Error):self.download()

    def test_config_state_and_archive_paths_fail_closed(self):
        self.config.chmod(0o644)
        with self.assertRaises(ValueError):self.new_automation()
        self.config.chmod(0o600);self.create()
        for name in ('../pilot-scheduled-2026-11-13.zip','pilot-scheduled-2026-02-30.zip','pilot-scheduled-2026-11-13.sqlite3'):
            with self.assertRaises(Error):self.download(name)
        self.auto.state_path.unlink()
        with self.assertRaises(ValueError):self.auto.state()

    def test_state_path_symlink_and_corrupt_json_never_reset(self):
        self.create();self.auto.state_path.unlink();self.auto.state_path.symlink_to(self.config)
        with self.assertRaises(ValueError):self.auto.state()
        self.auto.state_path.unlink();self.auto.state_path.write_text('{bad');self.auto.state_path.chmod(0o600)
        with self.assertRaises(ValueError):self.auto.state()
        self.assertEqual(len(list((self.root/'backups').glob('*.zip'))),1)

    def test_rate_and_concurrency_bounded(self):
        with self.auto.request(self.headers(),'index'):
            with self.assertRaises(Error) as caught:
                with self.auto.request(self.headers(),'index'):pass
            self.assertEqual(caught.exception.status,429)
        for _ in range(28):
            with self.auto.request(self.headers(),'index'):pass
        with self.assertRaises(Error) as caught:
            with self.auto.request(self.headers(),'index'):pass
        self.assertEqual(caught.exception.status,429)

    def test_http_route_scoped_token_no_session_no_redirect_and_hash_header(self):
        from cmms.deployment import OperationalHTTPServer
        handler=app.make_handler(self.db,storage=self.storage,backup_scanner=self.scanner,backup_automation_config=self.config)
        handler.backup_automation.tick(DAY)
        server=OperationalHTTPServer(('127.0.0.1',0),handler);server.daemon_threads=True
        thread=threading.Thread(target=server.serve_forever,daemon=True);thread.start()
        self.addCleanup(lambda:(server.shutdown(),server.server_close(),thread.join(3)))
        def get(path,headers=None,method='GET'):
            connection=http.client.HTTPConnection('127.0.0.1',server.server_port,timeout=5)
            try:
                connection.request(method,path,headers={'Authorization':'Bearer '+TOKEN,**(headers or {})})
                response=connection.getresponse();return response.status,response.read(),dict(response.getheaders())
            finally:connection.close()
        status,body,_=get('/api/backup-automation/index');self.assertEqual(status,200,body)
        item=json.loads(body)['items'][0]
        status,body,headers=get(item['download_url']);self.assertEqual(status,200,body)
        self.assertEqual(headers['X-Content-SHA256'],hashlib.sha256(body).hexdigest())
        self.assertEqual(len(body),item['bytes'])
        self.assertEqual(get('/api/assets')[0],401)
        self.assertEqual(get('/api/backup',method='POST')[0],403)
        self.assertEqual(get('/api/backup-automation/index',{'Origin':'https://other.invalid'})[0],403)
        self.assertEqual(get('/api/backup-automation/index',{'Authorization':'Bearer wrong'})[0],401)
        self.assertEqual(get(item['download_url'],{'Range':'bytes=0-9'})[0],403)
        self.assertEqual(get('/api/backup-automation/index?token=bad')[0],400)
        self.assertNotIn('token_sha256',json.dumps(handler.backup_automation.status()))


class ArchivalReceiptTests(unittest.TestCase):
    def test_historic_evidence_age_bypass_requires_preverified_exact_receipt_and_live_guard(self):
        from tests.storage_fixtures import setup,upload
        from cmms.backup import backup_database
        with tempfile.TemporaryDirectory() as folder:
            root=Path(folder);db=root/'db.sqlite3';registry,storage,_,devices=setup(db)
            upload(registry,devices[0]);storage.drain();scanner=SyntheticScanner()
            manifest=backup_database(db,root/'backups');snapshot=root/'backups'/manifest['file']
            original=verify_export(snapshot,scanner,storage,expected_manifest=manifest)
            receipt={key:original[key] for key in ('sha256','bytes')}
            evidence_ready=storage.evidence_ready
            evidence_contexts=[]
            def expired_historical(row,connection=None):
                if connection is not None:
                    # SQLite may name deserialized memory databases "x"; identify the live DB instead.
                    live=connection.execute('PRAGMA database_list').fetchone()[2]==str(db.resolve())
                    evidence_contexts.append(live)
                    if not live:return False
                return evidence_ready(row,connection)
            # Simulates the >72h historical-context rejection while live context is
            # current. Does not change any snapshot byte or saved proof claim.
            with patch.object(storage,'evidence_ready',side_effect=expired_historical):
                with self.assertRaisesRegex(ValueError,'ATTACHMENT_RESTRICTION'):
                    verify_export(snapshot,scanner,storage,expected_manifest=manifest)
                result=verify_export(snapshot,scanner,storage,expected_manifest=manifest,expected_archive=receipt)
                self.assertTrue(export_is_current(result,scanner,storage))
                self.assertEqual(result['data'],original['data'])
                for bad in ({**receipt,'sha256':'0'*64},{**receipt,'bytes':receipt['bytes']+1}):
                    with self.assertRaisesRegex(ValueError,'COMPLETED_ARCHIVE_MISMATCH'):
                        verify_export(snapshot,scanner,storage,expected_manifest=manifest,expected_archive=bad)
            self.assertIn(False,evidence_contexts)
            self.assertIn(True,evidence_contexts)
            with connect(db) as c:c.execute("UPDATE storage_attachments SET safety='INFECTED'")
            self.assertFalse(export_is_current(result,scanner,storage))
            snapshot.with_suffix('.zip').write_bytes(b'CHANGED HISTORICAL PROOF')
            with self.assertRaisesRegex(ValueError,'COMPLETED_ARCHIVE_MISMATCH'):
                verify_export(snapshot,scanner,storage,expected_manifest=manifest,expected_archive=receipt)


class RealProofAgeTests(unittest.TestCase):
    def test_four_day_old_archive_with_real_proof_age_checks_and_live_quarantine(self):
        from tests.storage_fixtures import setup,upload
        from cmms.backup import backup_database
        from cmms.scan_verdict import SIGNATURE_MAX_AGE
        class BoundedSyntheticScanner(SyntheticScanner):
            max_signature_age=SIGNATURE_MAX_AGE
        with tempfile.TemporaryDirectory() as folder:
            root=Path(folder);db=root/'db.sqlite3';registry,storage,_,devices=setup(db)
            uploaded=upload(registry,devices[0]);storage.drain()
            # This scenario exercises a scanner that still enforces an age bound.
            storage.scanner=BoundedSyntheticScanner();scanner=SyntheticScanner()
            with connect(db) as c:
                row=dict(c.execute('SELECT a.*,b.storage_key,b.encoding FROM storage_attachments a JOIN storage_blobs b ON b.id=a.blob_id').fetchone())
            import gzip
            payload=storage.path(row['storage_key']).read_bytes()
            original=root/'synthetic-original.txt';original.write_bytes(gzip.decompress(payload) if row['encoding']=='gzip' else payload)
            def record_fresh_proof():
                proof=storage.scanner.scan(original)['evidence']
                storage._record_scan_context(proof)
                with connect(db) as c:
                    c.execute('UPDATE storage_attachments SET scan_tag=?,details_json=? WHERE version_id=?',
                              (storage.scanner.tag,json.dumps({'malware_scan':proof}),uploaded['version_id']))
            record_fresh_proof()
            manifest=backup_database(db,root/'backups');snapshot=root/'backups'/manifest['file']
            strict=verify_export(snapshot,scanner,storage,expected_manifest=manifest)
            receipt={key:strict[key] for key in ('sha256','bytes')}
            future=datetime.now(timezone.utc)+timedelta(days=4)
            for current in (scanner,storage.scanner):
                current.current_evidence.update(checked_at=future.isoformat(),signature_updated_at=future.isoformat(),signature_version='28001')
            # Use actual scan_context/open_context/verifies_original age checks,
            # not a mocked evidence_ready result. No snapshot row is rewritten.
            with patch('cmms.scan_verdict.time.time',return_value=future.timestamp()):
                record_fresh_proof()
                with self.assertRaisesRegex(ValueError,'ATTACHMENT_RESTRICTION'):
                    verify_export(snapshot,scanner,storage,expected_manifest=manifest)
                export=verify_export(snapshot,scanner,storage,expected_manifest=manifest,expected_archive=receipt)
                self.assertEqual(export['data'],strict['data'])
                self.assertTrue(export_is_current(export,scanner,storage))
                with connect(db) as c:c.execute("UPDATE storage_attachments SET safety='INFECTED'")
                self.assertFalse(export_is_current(export,scanner,storage))
                with connect(db) as c:c.execute("UPDATE storage_attachments SET safety='CLEAN',source_sha=?",('0'*64,))
                self.assertFalse(export_is_current(export,scanner,storage))

    def test_internally_consistent_forged_historical_clean_claim_cannot_get_receipt(self):
        import io
        import sqlite3
        import zipfile
        from tests.storage_fixtures import setup,upload
        from cmms.backup import backup_database
        with tempfile.TemporaryDirectory() as folder:
            root=Path(folder);db=root/'db.sqlite3';registry,storage,_,devices=setup(db)
            upload(registry,devices[0]);storage.drain();scanner=SyntheticScanner()
            manifest=backup_database(db,root/'backups');snapshot=root/'backups'/manifest['file']
            strict=verify_export(snapshot,scanner,storage,expected_manifest=manifest)
            receipt={key:strict[key] for key in ('sha256','bytes')}
            with zipfile.ZipFile(snapshot.with_suffix('.zip')) as archive:
                members={name:archive.read(name) for name in archive.namelist()}
            connection=sqlite3.connect(':memory:')
            try:
                connection.deserialize(members[snapshot.name])
                # Forged CLEAN with missing attestation, with an otherwise valid DB,
                # manifest, ZIP member set, counts and audit chain.
                connection.execute("UPDATE storage_attachments SET safety='CLEAN',scan_tag='clamd-backup-v1',details_json='{}'")
                connection.commit();members[snapshot.name]=connection.serialize()
            finally:connection.close()
            forged=dict(manifest,sha256=hashlib.sha256(members[snapshot.name]).hexdigest())
            members[snapshot.with_suffix('.manifest.json').name]=json.dumps(forged).encode()
            with zipfile.ZipFile(snapshot.with_suffix('.zip'),'w') as archive:
                for name,data in members.items():archive.writestr(name,data)
            storage.scanner=SyntheticScanner()
            with self.assertRaisesRegex(ValueError,'ATTACHMENT_RESTRICTION'):
                verify_export(snapshot,scanner,storage,expected_manifest=forged)
            with self.assertRaisesRegex(ValueError,'COMPLETED_ARCHIVE_MISMATCH'):
                verify_export(snapshot,scanner,storage,expected_manifest=forged,expected_archive=receipt)
