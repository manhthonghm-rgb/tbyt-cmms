"""Production boundaries on disposable local fake-account databases only.

These fixtures deliberately omit the test marker, like trusted-console tests,
to exercise the production refusal boundary; they are never deployable evidence.
"""
import json
import hashlib
import secrets
import shutil
import sqlite3
import subprocess
import sys
import tempfile
import unittest
import zipfile
from pathlib import Path
from unittest.mock import patch

from cmms.auth import Auth,actor
from cmms.backup import backup_database
from cmms.clean import create_empty
from cmms.db import audit,connect,js,verify_audit
from cmms.lifecycle import Lifecycle,current,require_context
from cmms.lifecycle_migration import (BASE_INDEXES,PERFORMANCE_INDEXES,PRODUCTION_KEY,
    install_schema,migrate,migrate_production,require_production,verify_schema,verify_backup_bundle)
from cmms.registry import Registry
from cmms.service import Error
from cmms.storage import Storage,StorageConfig,hash_file

def registry(path):return Registry(path,Storage(path,StorageConfig(tenant='cmms-operational')))

def snapshot(path):
    with connect(path) as c:
        return {r[0]:[list(v) for v in c.execute('SELECT * FROM "'+r[0]+'" ORDER BY rowid')]
                for r in c.execute("SELECT name FROM sqlite_master WHERE type='table' AND name NOT LIKE 'sqlite_%'")}

class LifecycleProduction(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.seed=tempfile.TemporaryDirectory(prefix='CMMS_PRODUCTION_GATE_QA_TEMPLATE_')
        cls.template=Path(cls.seed.name)/'cmms.sqlite3'
        create_empty(cls.template,tenant='cmms-operational',operational=True)
        cls.admin=Auth(cls.template).bootstrap_admin('qa-admin','QA TEMP CONSOLE ADMIN',secrets.token_urlsafe(32))['actor_id']
        saved=registry(cls.template).save(cls.admin,{'operational_ack':True,'request_key':'QA-SEED','reason':'QA ONLY',
            'data':{'device_name':'QA ONLY DEVICE','site':'QA-SITE','using_department_id':None,'device_quantity':1,'source_ref':'QA ONLY'}})
        cls.did=saved['device_id']

    @classmethod
    def tearDownClass(cls):cls.seed.cleanup()

    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory(prefix='CMMS_PRODUCTION_GATE_QA_');self.addCleanup(self.tmp.cleanup)
        self.root=Path(self.tmp.name);self.db=self.root/'cmms.sqlite3';self.backups=self.root/'backups'
        shutil.copyfile(self.template,self.db)

    def run_migration(self,**changes):
        values={'path':self.db,'backup_dir':self.backups,'actor_id':self.admin,
                'authorization_ref':'QA USER DEPLOYMENT AUTHORIZATION ONLY','release_ref':'QA SOURCE RELEASE ONLY',**changes}
        return migrate_production(**values)

    def reject(self,fn,status):
        with self.assertRaises(Error) as error:fn()
        self.assertEqual(error.exception.status,status,str(error.exception))

    def assert_uninstalled(self):
        with connect(self.db) as c:
            self.assertIsNone(c.execute("SELECT 1 FROM sqlite_master WHERE name='lifecycle_events'").fetchone())
            self.assertIsNone(c.execute('SELECT 1 FROM registry_meta WHERE key=?',(PRODUCTION_KEY,)).fetchone())
            self.assertTrue(verify_audit(c)['valid'])

    def test_migration_preserves_records_permissions_and_has_fresh_verified_backup(self):
        before=snapshot(self.db);result=self.run_migration();after=snapshot(self.db)
        self.assertEqual(result['status'],'APPLIED');self.assertEqual(result['rights_granted'],0)
        self.assertEqual(result['records_inferred'],0);self.assertFalse(result['policy_approved'])
        for table,rows in before.items():
            if table not in ('audit','registry_meta'):self.assertEqual(after[table],rows,table)
        self.assertEqual(after['lifecycle_events'],[])
        oldmeta=dict(before['registry_meta']);newmeta=dict(after['registry_meta'])
        self.assertEqual({k:v for k,v in newmeta.items() if k not in ('lifecycle_schema_version',PRODUCTION_KEY)},oldmeta)
        with connect(self.db) as c:
            self.assertEqual(require_production(c),result['activation'])
            self.assertEqual(current(c,self.did),{'revision':0,'technical':'UNKNOWN','disposition':'MANAGED'})
            self.assertIsNone(c.execute("SELECT 1 FROM registry_meta WHERE key='lifecycle_policy'").fetchone())
            self.assertEqual([r[0] for r in c.execute('SELECT action FROM audit ORDER BY seq')][-2:],['SAO_LUU','LIFECYCLE_PRODUCTION_ACTIVATE'])
            self.assertFalse(c.execute('PRAGMA foreign_key_check').fetchall());self.assertTrue(verify_audit(c)['valid'])
        with connect(self.backups/result['backup']['file']) as c:
            self.assertIsNone(c.execute("SELECT 1 FROM sqlite_master WHERE name='lifecycle_events'").fetchone())
            self.assertEqual(verify_audit(c),result['backup']['audit'])

    def test_installed_history_is_append_only_after_an_explicit_qa_event(self):
        self.run_migration()
        with connect(self.db) as c:
            c.execute('INSERT INTO lifecycle_events VALUES(?,?,?,?,?,?)',
                      (self.did,1,js({'technical':'UNKNOWN','disposition':'MANAGED'}),self.admin,'QA ONLY EVENT','2000-01-01T00:00:00+00:00'))
            for sql in ('DELETE FROM lifecycle_events',"UPDATE lifecycle_events SET reason='QA changed'"):
                with self.assertRaises(sqlite3.IntegrityError):c.execute(sql)
            self.assertEqual(c.execute('SELECT reason FROM lifecycle_events').fetchone()[0],'QA ONLY EVENT')

    def test_missing_relative_or_symlink_database_never_created(self):
        missing=self.root/'absent.sqlite3';self.reject(lambda:self.run_migration(path=missing),403)
        self.assertFalse(missing.exists());self.reject(lambda:self.run_migration(path=Path('cmms.sqlite3')),403)
        self.reject(lambda:self.run_migration(backup_dir=Path('backups')),403)
        self.assertFalse(self.backups.exists());self.assert_uninstalled()

    def test_explicit_authorization_and_release_are_required_before_any_write(self):
        before=snapshot(self.db)
        for key in ('actor_id','authorization_ref','release_ref'):
            for value in ('',None,' '*3):self.reject(lambda key=key,value=value:self.run_migration(**{key:value}),422)
        self.assertEqual(snapshot(self.db),before);self.assertFalse(self.backups.exists())

    def test_fixture_demo_and_trial_markers_cannot_activate_production(self):
        for key in ('test_fixture_only','lifecycle_staging_scope','lifecycle_trial','repair_demo_only','custom_fixture','other_only'):
            with connect(self.db) as c:c.execute('INSERT INTO registry_meta VALUES(?,?)',(key,'QA ONLY'))
            before=snapshot(self.db);self.reject(self.run_migration,403);self.assertEqual(snapshot(self.db),before)
            with connect(self.db) as c:c.execute('DELETE FROM registry_meta WHERE key=?',(key,))
        self.assertFalse(self.backups.exists());self.assert_uninstalled()

    def test_wrong_tenant_nonoperational_mode_and_simulated_actor_refused(self):
        for sql,value in (("UPDATE storage_meta SET value=? WHERE key='tenant'",'clean-candidate'),
                          ("UPDATE registry_meta SET value=? WHERE key='runtime_mode'",'LOCAL_MO_PHONG')):
            with connect(self.db) as c:c.execute(sql,(value,))
            before=snapshot(self.db);self.reject(self.run_migration,403);self.assertEqual(snapshot(self.db),before)
            shutil.copyfile(self.template,self.db)
        with connect(self.db) as c:c.execute('UPDATE actors SET simulation=1')
        self.reject(self.run_migration,403);self.assertFalse(self.backups.exists());self.assert_uninstalled()

    def test_disabled_expired_or_revoked_backup_actor_refused_before_backup(self):
        for sql in ('UPDATE auth_users SET active=0',"UPDATE auth_users SET valid_until='2000-01-01T00:00:00+00:00'",'UPDATE department_grants SET revoked=1'):
            with connect(self.db) as c:c.execute(sql)
            before=snapshot(self.db);self.reject(self.run_migration,403);self.assertEqual(snapshot(self.db),before)
            shutil.copyfile(self.template,self.db)
        self.assertFalse(self.backups.exists());self.assert_uninstalled()

    def test_revocation_between_backup_and_install_is_rechecked(self):
        def revoked(*args):
            saved=backup_database(*args)
            with connect(self.db) as c:c.execute('UPDATE department_grants SET revoked=1')
            return saved
        with patch('cmms.backup.backup_database',side_effect=revoked):self.reject(self.run_migration,403)
        self.assert_uninstalled()

    def test_business_write_after_snapshot_requires_another_fresh_backup(self):
        def changed(*args):
            saved=backup_database(*args)
            with connect(self.db) as c:audit(c,self.admin,'QA_INTERLEAVED_WRITE','QA',None,{'change':True})
            return saved
        with patch('cmms.backup.backup_database',side_effect=changed):self.reject(self.run_migration,409)
        self.assert_uninstalled()

    def test_corrupt_backup_bundle_stops_before_ddl(self):
        def corrupt(*args):
            saved=backup_database(*args);(self.backups/saved['bundle']).write_bytes(b'QA corrupt ZIP');return saved
        with patch('cmms.backup.backup_database',side_effect=corrupt):self.reject(self.run_migration,409)
        self.assert_uninstalled()

    def test_valid_crc_bundle_with_wrong_database_or_missing_extra_duplicate_entry_is_refused(self):
        for defect in ('wrong_database','missing_database','extra_file','duplicate_database'):
            def corrupt(*args):
                saved=backup_database(*args);bundle=self.backups/saved['bundle']
                with zipfile.ZipFile(bundle) as archive:entries=[(info.filename,archive.read(info)) for info in archive.infolist()]
                with zipfile.ZipFile(bundle,'w',zipfile.ZIP_DEFLATED) as archive:
                    for name,data in entries:
                        if name==saved['file']:
                            if defect=='missing_database':continue
                            if defect=='wrong_database':data=b'QA DIFFERENT DATABASE WITH VALID ZIP CRC'
                        archive.writestr(name,data)
                    if defect=='extra_file':archive.writestr('QA-EXTRA.txt',b'QA ONLY')
                    if defect=='duplicate_database':
                        with self.assertWarns(UserWarning):archive.writestr(saved['file'],b'QA DUPLICATE')
                return saved
            with patch('cmms.backup.backup_database',side_effect=corrupt):self.reject(self.run_migration,409)
            self.assert_uninstalled()

    def test_original_attachment_in_bundle_must_match_exact_manifest_bytes(self):
        raw=b'QA ORIGINAL ATTACHMENT ONLY\n'*100;snapshot_file=self.root/'qa-snapshot.sqlite3'
        shutil.copyfile(self.db,snapshot_file)
        value={'file':snapshot_file.name,'sha256':hash_file(snapshot_file)[0],'storage':{'directory':'qa.files',
               'files':[{'key':'objects/qa.txt','sha256':hashlib.sha256(raw).hexdigest(),'bytes':len(raw)}]}}
        manifest=snapshot_file.with_suffix('.manifest.json');manifest.write_text(js(value),encoding='utf-8')
        bundle=snapshot_file.with_suffix('.zip')
        for defect in ('valid','wrong_bytes','missing_original'):
            with zipfile.ZipFile(bundle,'w',zipfile.ZIP_DEFLATED) as archive:
                archive.write(snapshot_file,snapshot_file.name);archive.write(manifest,manifest.name)
                if defect!='missing_original':archive.writestr('qa.files/objects/qa.txt',raw if defect=='valid' else b'QA REPLACEMENT')
            if defect=='valid':verify_backup_bundle(bundle,snapshot_file,value)
            else:self.reject(lambda:verify_backup_bundle(bundle,snapshot_file,value),409)
        self.assert_uninstalled()

    def test_schema_or_activation_failure_rolls_back_ddl_and_release_marker(self):
        before=snapshot(self.db)
        with patch('cmms.lifecycle_migration.verify_schema',side_effect=Error('QA migration failure',409)):
            self.reject(self.run_migration,409)
        self.assert_uninstalled();after=snapshot(self.db)
        for table,rows in before.items():
            if table!='audit':self.assertEqual(after[table],rows,table)
        original_audit=audit
        def fail_activation(c,aid,action,*args):
            if action=='LIFECYCLE_PRODUCTION_ACTIVATE':raise Error('QA activation failure',409)
            return original_audit(c,aid,action,*args)
        with patch('cmms.lifecycle_migration.audit',side_effect=fail_activation):self.reject(self.run_migration,409)
        self.assert_uninstalled()

    def test_v1_upgrade_adds_indexes_and_never_infers_states(self):
        with connect(self.db) as c:
            c.execute('BEGIN IMMEDIATE');install_schema(c)
            for sql in PERFORMANCE_INDEXES:c.execute('DROP INDEX '+sql.split()[2])
            c.execute("UPDATE registry_meta SET value='1' WHERE key='lifecycle_schema_version'")
        before=snapshot(self.db);result=self.run_migration();after=snapshot(self.db)
        self.assertEqual(result['status'],'UPGRADED');self.assertEqual(result['from_schema_version'],'1')
        for table,rows in before.items():
            if table not in ('audit','registry_meta'):self.assertEqual(after[table],rows,table)
        with connect(self.db) as c:verify_schema(c);self.assertEqual(current(c,self.did)['technical'],'UNKNOWN')

    def test_drift_is_refused_without_repairing_schema_or_renewing_activation(self):
        result=self.run_migration()
        with connect(self.db) as c:
            c.execute('DROP INDEX registry_scope_codes');c.execute(BASE_INDEXES[1].replace('$.site','$.SITE'))
        self.reject(self.run_migration,409)
        with connect(self.db) as c:
            self.assertEqual(json.loads(c.execute('SELECT value FROM registry_meta WHERE key=?',(PRODUCTION_KEY,)).fetchone()[0]),result['activation'])
            self.assertIn('$.SITE',c.execute("SELECT sql FROM sqlite_master WHERE name='registry_scope_codes'").fetchone()[0])

    def test_activation_requires_audit_and_is_bound_to_exact_database_path(self):
        result=self.run_migration();value={**result['activation'],'release_ref':'QA FORGED RELEASE'}
        with connect(self.db) as c:
            c.execute('UPDATE registry_meta SET value=? WHERE key=?',(js(value),PRODUCTION_KEY))
            self.reject(lambda:require_production(c),403)
            c.execute('UPDATE registry_meta SET value=? WHERE key=?',(js(result['activation']),PRODUCTION_KEY))
        copied=self.root/'copy.sqlite3';shutil.copyfile(self.db,copied)
        with connect(copied) as c:self.reject(lambda:require_production(c),403)

    def test_migration_does_not_approve_policy_or_grant_lifecycle_permissions(self):
        self.run_migration();current_registry=registry(self.db)
        self.assertEqual(Lifecycle(current_registry).detail(self.admin,self.did)['allowed_actions'],[])
        with connect(self.db) as c:
            current_actor=actor(c,self.admin)
            self.reject(lambda:require_context(c,current_actor),409)
            self.reject(lambda:actor(c,self.admin,'lifecycle_disposition'),403)
            value={'mode':'OPERATIONAL','approved':True,'source_ref':'QA TEMP POLICY ONLY'}
            c.execute("INSERT INTO registry_meta VALUES('lifecycle_policy',?)",(js(value),))
            self.assertEqual(require_context(c,current_actor),value)
            value['approved']=False;c.execute("UPDATE registry_meta SET value=? WHERE key='lifecycle_policy'",(js(value),))
            self.reject(lambda:require_context(c,current_actor),409)

    def test_staging_api_still_refuses_a_real_context_even_after_activation(self):
        self.run_migration();before=snapshot(self.db);self.reject(lambda:migrate(self.db),403)
        self.assertEqual(snapshot(self.db),before)

    def test_cli_production_needs_explicit_full_arguments(self):
        before=snapshot(self.db)
        result=subprocess.run([sys.executable,'-m','cmms.lifecycle_migration','--db',str(self.db),'--production'],
                              capture_output=True,text=True,check=False)
        self.assertEqual(result.returncode,2);self.assertIn('requires all',result.stderr)
        self.assertEqual(snapshot(self.db),before);self.assertFalse(self.backups.exists())
