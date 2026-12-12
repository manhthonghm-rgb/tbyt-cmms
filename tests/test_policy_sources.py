"""Policy sources in disposable operational fixtures; no hospital records."""
import hashlib
import io
import json
import tempfile
import unittest
from pathlib import Path
from cmms.db import connect,js
from cmms.operational import policies,save_policy
from cmms.service import Error
from cmms.storage import Scanner
from tests.operational_fixtures import build,body,IDS


class PolicySourceTests(unittest.TestCase):
    def setUp(self):
        self.temp=tempfile.TemporaryDirectory(prefix='CMMS_OP_FIXTURE_');self.addCleanup(self.temp.cleanup)
        self.f=build(Path(self.temp.name),mock=True);self.r=self.f['registry'];self.raw=b'QA policy source only\n'*20

    def payload(self,**extra):
        return body(policy_source=True,file_name='qa-policy.txt',classification='DOCUMENT',title='QA policy source',metadata={'source_ref':'QA v1 only'},**extra)

    def upload(self,p=None,actor=None,raw=None):
        content=self.raw if raw is None else raw
        return self.r.upload_stream(actor or self.f['admin'],p or self.payload(),io.BytesIO(content),len(content))

    def fails(self,fn,status):
        with self.assertRaises(Error) as exc:fn()
        self.assertEqual(exc.exception.status,status)

    def test_shared_source_preserves_bytes_without_device_links_or_approval(self):
        saved=self.upload();self.f['storage'].drain()
        self.assertEqual(saved['sha256'],hashlib.sha256(self.raw).hexdigest())
        self.assertEqual(self.r.download_file(IDS['policy_approver'],saved['version_id'])[1],self.raw)
        result=policies(self.r,self.f['admin'])
        self.assertEqual(result['sources'][0]['versions'][0]['source_sha'],saved['sha256'])
        self.assertTrue(result['source_upload_allowed']);self.assertTrue(result['source_read_allowed'])
        self.assertTrue(all(v is None for v in result['policies'].values()))
        with connect(self.f['db']) as c:self.assertEqual(c.execute('SELECT count(*) FROM document_asset_links WHERE document_id=?',(saved['document_id'],)).fetchone()[0],0)

    def test_scoped_reader_cannot_list_download_or_upload_shared_source(self):
        saved=self.upload();reader=IDS['reporter']
        result=policies(self.r,reader);self.assertFalse(result['source_read_allowed']);self.assertEqual(result['sources'],[])
        self.fails(lambda:self.r.file_status(reader,saved['version_id']),403)
        self.fails(lambda:self.r.download_file(reader,saved['version_id']),403)
        self.fails(lambda:self.upload(actor=reader),403)
        self.fails(lambda:self.upload(actor=IDS['policy_approver']),403)

    def test_global_policy_permission_cannot_combine_with_scoped_file_permission(self):
        saved=self.upload()
        with connect(self.f['db']) as c:
            row=c.execute('SELECT id,permissions_json FROM department_grants WHERE actor_id=?',(self.f['admin'],)).fetchone()
            perms=json.loads(row['permissions_json']);c.execute('UPDATE department_grants SET permissions_json=? WHERE id=?',(js([p for p in perms if p not in ('files_read','files_write')]),row['id']))
            c.execute("UPDATE department_grants SET permissions_json=? WHERE id='GRANT-reporter'",(js(['read','files_read','files_write','policy_manage']),))
        self.fails(lambda:self.upload(),403)
        self.assertFalse(policies(self.r,self.f['admin'])['source_read_allowed'])
        self.fails(lambda:self.r.file_status(IDS['reporter'],saved['version_id']),403)

    def test_source_cannot_masquerade_as_device_or_repair_attachment(self):
        for extra in ({'devices':[]},{'devices':[{'device_id':self.f['device_id'],'expected_revision':2}]},{'repair_context':{}},{'policy_source':False},{'classification':'PHOTO'}):
            p=self.payload();p.update(extra)
            with self.assertRaises(Error):self.upload(p)
        with connect(self.f['db']) as c:self.assertEqual(c.execute('SELECT count(*) FROM asset_documents').fetchone()[0],0)

    def test_existing_device_document_cannot_be_reclassified_as_shared_source(self):
        p=self.payload();p.pop('policy_source');p['devices']=[{'device_id':self.f['device_id'],'expected_revision':self.r.detail(self.f['admin'],self.f['device_id'])['revision']}]
        saved=self.upload(p)
        self.fails(lambda:self.upload(self.payload(document_id=saved['document_id'],expected_document_revision=1)),409)
        self.assertEqual(policies(self.r,self.f['admin'])['sources'],[])

    def test_retry_and_new_versions_are_separate_and_revision_checked(self):
        p=self.payload();saved=self.upload(p);self.assertEqual(self.upload(p)['version_id'],saved['version_id'])
        updated=self.upload(self.payload(document_id=saved['document_id'],expected_document_revision=1),raw=self.raw+b'QA v2')
        self.assertEqual(updated['document_id'],saved['document_id']);self.assertEqual(updated['revision'],2)
        self.fails(lambda:self.upload(self.payload(document_id=saved['document_id'],expected_document_revision=1),raw=b'QA stale'),409)
        source=policies(self.r,self.f['admin'])['sources'][0];self.assertEqual([v['revision'] for v in source['versions']],[2,1])

    def test_revocation_blocks_retry_and_shared_source_access(self):
        p=self.payload();saved=self.upload(p)
        with connect(self.f['db']) as c:c.execute('UPDATE department_grants SET revoked=1 WHERE actor_id=?',(self.f['admin'],))
        self.fails(lambda:self.upload(p),403)
        self.fails(lambda:self.r.file_status(self.f['admin'],saved['version_id']),403)

    def test_approval_still_requires_processed_safe_source_and_matching_version(self):
        saved=self.upload();other=self.upload()
        save_policy(self.r,self.f['admin'],body(key='department_policy',action='propose',expected_revision=0,expected_draft_revision=0,value={'source_ref':'QA only','timezone':'Etc/UTC','ordinary_report_approval':False}))
        decision=body(key='department_policy',action='approve',expected_revision=0,expected_draft_revision=1,document_id=saved['document_id'],version_id=saved['version_id'])
        self.fails(lambda:save_policy(self.r,IDS['policy_approver'],decision),423)
        self.f['storage'].drain()
        self.fails(lambda:save_policy(self.r,IDS['policy_approver'],{**decision,'version_id':other['version_id']}),422)
        result=save_policy(self.r,IDS['policy_approver'],decision)
        self.assertEqual(result['policy']['source_document_id'],saved['document_id'])
        self.assertTrue(result['policy']['approved'])

    def test_missing_scanner_keeps_uploaded_source_unavailable_for_approval(self):
        saved=self.upload();self.f['storage'].drain();self.f['storage'].scanner=Scanner(self.f['storage'].config)
        source=policies(self.r,IDS['policy_approver'])['sources'][0]['versions'][0]
        self.assertEqual(source['status'],'QUARANTINE');self.assertEqual(source['reason'],'MALWARE_SCANNER_UNAVAILABLE')
        self.assertFalse(policies(self.r,IDS['policy_approver'])['source_upload_allowed'])
        self.fails(lambda:self.r.download_file(IDS['policy_approver'],saved['version_id']),423)

    def test_restore_retains_sourced_policy_and_identity_without_reapproval_or_grant_changes(self):
        from cmms.account_activation import ensure_schema
        from cmms.auth import Auth
        from cmms.backup import backup_database,restore_database
        from cmms.db import now,verify_audit
        from cmms.registry import Registry
        from cmms.storage import Storage
        from tests.repair_fixtures import FixtureScanner
        saved=self.upload();self.f['storage'].drain()
        save_policy(self.r,self.f['admin'],body(key='department_policy',action='propose',expected_revision=0,expected_draft_revision=0,value={'source_ref':'QA restore only','timezone':'Etc/UTC','ordinary_report_approval':False}))
        approved=save_policy(self.r,IDS['policy_approver'],body(key='department_policy',action='approve',expected_revision=0,expected_draft_revision=1,document_id=saved['document_id'],version_id=saved['version_id']))['policy']
        pid='QA-PERSON-reporter'
        with connect(self.f['db']) as c:
            c.execute('INSERT INTO catalog_records VALUES(?,?,?,?,?,?,1,1)',(pid,'person','QA-PERSON','QA restore person','QA-DEP',js({'name':'QA restore person'})))
            c.execute('INSERT INTO catalog_versions VALUES(?,?,?,?)',(pid,1,js({'name':'QA restore person'}),now()))
        Auth(self.f['db'],storage=self.f['storage']).manage(self.f['admin'],'identity',body(actor_id=IDS['reporter'],person_id=pid,department_id='QA-DEP',organization='QA only',source_ref='QA restore identity',identity_verified=True,document_id=saved['document_id'],version_id=saved['version_id']))
        with connect(self.f['db']) as c:
            ensure_schema(c)
            before={t:[tuple(r) for r in c.execute('SELECT * FROM '+t+' ORDER BY 1')] for t in ('department_grants','auth_grant_details','auth_users')}
            decisions={a:c.execute('SELECT count(*) FROM audit WHERE action=?',(a,)).fetchone()[0] for a in ('POLICY_APPROVE','AUTH_IDENTITY')}
        folder=Path(self.temp.name)/'backup';manifest=backup_database(self.f['db'],folder,self.f['admin'])
        target=Path(self.temp.name)/'restored.sqlite3'
        restore_database(folder/manifest['file'],target,current_db=self.f['db'])
        with connect(target) as c:
            self.assertEqual(json.loads(c.execute("SELECT value FROM registry_meta WHERE key='department_policy'").fetchone()[0]),approved)
            issues=json.loads(c.execute("SELECT value FROM registry_meta WHERE key='restore_reconciliation'").fetchone()[0])
            self.assertEqual(issues['policies'],{})
            self.assertNotIn(IDS['reporter'],issues['identities'])
            self.assertEqual(c.execute('SELECT verified FROM actor_identities WHERE actor_id=?',(IDS['reporter'],)).fetchone()[0],1)
            for t,rows in before.items():self.assertEqual([tuple(r) for r in c.execute('SELECT * FROM '+t+' ORDER BY 1')],rows)
            for action,count in decisions.items():self.assertEqual(c.execute('SELECT count(*) FROM audit WHERE action=?',(action,)).fetchone()[0],count)
            self.assertEqual(c.execute('SELECT count(*) FROM auth_sessions').fetchone()[0],0)
            self.assertEqual(c.execute('SELECT count(*) FROM auth_activation_tokens').fetchone()[0],0)
            self.assertTrue(verify_audit(c)['valid'])
        storage=Storage(target,self.f['storage'].config,FixtureScanner())
        registry=Registry(target,storage)
        self.assertEqual(registry.download_file(IDS['policy_approver'],saved['version_id'])[1],self.raw)
        self.fails(lambda:registry.download_file(IDS['reporter'],saved['version_id']),403)
        storage.scanner=Scanner(storage.config)
        self.fails(lambda:registry.download_file(IDS['policy_approver'],saved['version_id']),423)


if __name__=='__main__':unittest.main()
