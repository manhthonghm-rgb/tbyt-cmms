"""Synthetic-only catalog import regression tests; all writes in temporary fixtures."""
import base64
import concurrent.futures
import io
import json
import shutil
import tempfile
import unicodedata
import unittest
import zipfile
from pathlib import Path
from unittest.mock import patch

import openpyxl
from cmms.catalog_import import HEADERS, MAX_BYTES, read_workbook
from cmms.db import connect, verify_audit
from cmms.registry import Registry
from cmms.service import Error
from cmms.storage import Storage, StorageConfig
from tests.operational_fixtures import IDS, body, build


def workbook(units=None, people=None, change=None):
    w = openpyxl.Workbook(); w.remove(w.active)
    for name, headers in HEADERS.items():
        s = w.create_sheet(name)
        for col, value in enumerate(headers, 1): s.cell(5, col, value)
    for row in (units if units is not None else [[1, 'ĐD', 'QA UNIT ĐD', 'QA TYPE', 'QA GROUP']]):
        w['Don_vi'].append(row)
    for row in (people if people is not None else [[1, 'QA PERSON', 'QA ROLE', 'ĐD', 'QA UNIT ĐD']]):
        w['Nhan_su'].append(row)
    if change: change(w)
    stream = io.BytesIO(); w.save(stream); w.close()
    return {'filename': 'qa-synthetic.xlsx', 'content_base64': base64.b64encode(stream.getvalue()).decode()}


class CatalogImportTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.seed = tempfile.TemporaryDirectory(prefix='CMMS_OP_FIXTURE_IMPORT_SEED_')
        cls.seed_f = build(Path(cls.seed.name), mock=False)

    @classmethod
    def tearDownClass(cls): cls.seed.cleanup()

    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(prefix='CMMS_OP_FIXTURE_IMPORT_'); self.addCleanup(self.temp.cleanup)
        self.db = Path(self.temp.name) / 'cmms.sqlite3'; shutil.copyfile(self.seed_f['db'], self.db)
        self.storage = Storage(self.db, StorageConfig(tenant="clean-candidate")); self.r = Registry(self.db, self.storage); self.actor = self.seed_f['admin']

    def preview(self, source=None, actor=None):
        return self.r.preview_catalog_import(actor or self.actor, body(**(source or workbook())))

    def commit(self, preview, keys=None, reviewed=None, actor=None, **extra):
        return self.r.commit_catalog_import(actor or self.actor, body(preview_id=preview['preview_id'],
            selected_keys=keys if keys is not None else [r['key'] for r in preview['rows']],
            reviewed_keys=reviewed or [], reason='QA SYNTHETIC REVIEW ONLY', **extra))

    def fails(self, fn, status=None):
        with self.assertRaises(Error) as e: fn()
        if status: self.assertEqual(e.exception.status, status)

    def snapshot(self, names=('catalog_records', 'catalog_versions', 'actors', 'auth_users', 'actor_identities', 'department_grants', 'registry_devices', 'registry_versions', 'assets')):
        with connect(self.db) as c:
            return {name: [tuple(r) for r in c.execute('SELECT * FROM '+name)] for name in names}

    def test_preview_cancel_does_not_mutate_catalog_assets_accounts_or_identity(self):
        before = self.snapshot(); p = self.preview()
        self.assertEqual(p['accounts_created'], 0); self.assertEqual(self.snapshot(), before)
        self.assertTrue(all(r['status'] == 'READY' for r in p['rows']))
        # Cancel consists of abandoning the preview; no commit is made.
        self.assertEqual(self.snapshot(), before)

    def test_raw_unicode_codes_source_types_groups_and_person_links_preserved(self):
        units = [[i, code, 'QA UNIT '+code, 'QA TYPE '+str(i), 'QA GROUP '+str(i)] for i, code in enumerate(('ĐD', 'DD', 'BNĐ', ' 000 '), 1)]
        people = [[i, 'QA PERSON '+str(i), 'QA ROLE', code, 'QA UNIT '+code] for i, code in enumerate(('ĐD', 'DD', 'BNĐ', ' 000 '), 1)]
        before = self.snapshot(('actors','auth_users','actor_identities','department_grants','registry_devices','assets'))
        p = self.preview(workbook(units, people)); result = self.commit(p)
        self.assertEqual(result['applied'], 8); self.assertEqual(result['accounts_created'], 0)
        with connect(self.db) as c:
            deps = {r['code']: dict(r) for r in c.execute("SELECT * FROM catalog_records WHERE kind='department'")}
            for i, code in enumerate(('ĐD','DD','BNĐ',' 000 '), 1):
                data = json.loads(deps[code]['data_json'])
                self.assertEqual(data['unit_type'], 'QA TYPE '+str(i)); self.assertEqual(data['structure_group'], 'QA GROUP '+str(i))
                person = c.execute('SELECT * FROM catalog_records WHERE name=?', ('QA PERSON '+str(i),)).fetchone()
                self.assertEqual(person['department_id'], deps[code]['id']); self.assertIsNone(person['code'])
            self.assertTrue(verify_audit(c)['valid']); self.assertFalse(c.execute('PRAGMA foreign_key_check').fetchall())
        self.assertEqual(self.snapshot(tuple(before)), before)

    def test_missing_duplicate_codes_and_mismatched_names_are_conflicts(self):
        variants = [([[1,None,'QA UNIT','QA TYPE','QA GROUP']], [[1,'QA PERSON',None,None,None]]),
                    ([[1,'ĐD','QA UNIT ĐD','QA TYPE','QA GROUP'],[2,'ĐD','QA OTHER','QA TYPE','QA GROUP']], None),
                    (None, [[1,'QA PERSON',None,'ABSENT','QA UNIT']]),
                    (None, [[1,'QA PERSON',None,'ĐD','QA WRONG UNIT']])]
        for units, people in variants:
            with self.subTest(units=units, people=people):
                p = self.preview(workbook(units, people)); self.assertEqual(p['rows'][-1]['status'], 'CONFLICT')
                before = self.snapshot(); self.fails(lambda:self.commit(p)); self.assertEqual(before,self.snapshot())

    def test_normalized_duplicate_names_require_each_individual_ack(self):
        units = [[1,'ĐD','QA UNIT ĐD','QA TYPE','QA GROUP'],[2,'DD','QA UNIT DD','QA TYPE','QA GROUP']]
        people = [[1,'QA Nguyễn','ROLE A','ĐD','QA UNIT ĐD'],[2,'  qa   nguyễn  ','ROLE B','DD','QA UNIT DD'],
                  [3,unicodedata.normalize('NFD','QA Nguyễn'),'ROLE A','ĐD','QA UNIT ĐD']]
        p = self.preview(workbook(units,people)); persons = [r for r in p['rows'] if r['kind']=='person']
        self.assertTrue(all(r['requires_review'] for r in persons))
        for reviewed in ([], [persons[0]['key']], [r['key'] for r in persons[:2]]):
            self.fails(lambda:self.commit(p,reviewed=reviewed),409)
        result = self.commit(p,reviewed=[r['key'] for r in persons]); self.assertEqual(result['applied'],5)
        ids=[r['id'] for r in result['results'] if r['kind']=='person']; self.assertEqual(len(set(ids)),3)

    def test_existing_normalized_name_requires_ack_and_never_merges(self):
        self.r.save_catalog(self.actor,body(kind='person',data={'name':' QA   PERSON '},reason='QA ONLY'))
        p=self.preview(); person=p['rows'][-1]; self.assertTrue(person['requires_review']); self.assertEqual(len(person['existing_matches']),1)
        self.fails(lambda:self.commit(p),409); self.commit(p,reviewed=[person['key']])
        with connect(self.db) as c:self.assertEqual(c.execute("SELECT COUNT(*) FROM catalog_records WHERE kind='person'").fetchone()[0],2)

    def test_missing_formula_cache_reference_name_warns_but_links_by_column_d(self):
        p=self.preview(workbook(change=lambda w:setattr(w['Nhan_su']['E6'],'value','=VLOOKUP(D6,Don_vi!B6:C6,2,FALSE)')))
        person=p['rows'][-1]; self.assertEqual(person['status'],'READY'); self.assertTrue(person['warnings'])
        self.assertEqual(person['department_name'],'QA UNIT ĐD'); self.commit(p)

    def test_formula_in_each_identity_field_is_rejected(self):
        for sheet, cell in [('Don_vi','B6'),('Don_vi','C6'),('Don_vi','D6'),('Don_vi','E6'),('Nhan_su','B6'),('Nhan_su','C6'),('Nhan_su','D6')]:
            with self.subTest(sheet=sheet,cell=cell):
                p=self.preview(workbook(change=lambda w:setattr(w[sheet][cell],'value','="QA"')))
                self.assertIn('CONFLICT', [r['status'] for r in p['rows']]); self.fails(lambda:self.commit(p),409)

    def test_existing_unit_mismatch_or_disabled_is_not_overwritten(self):
        for field,value in [('name','QA DIFFERENT'),('unit_type','QA OTHER TYPE'),('structure_group','QA OTHER GROUP'),('selectable',False)]:
            data={'code':'ĐD','name':'QA UNIT ĐD','unit_type':'QA TYPE','structure_group':'QA GROUP'}; extra={}
            if field=='selectable':extra[field]=value
            else:data[field]=value
            # Each case gets a unique code, maintaining the same mismatch semantics.
            data['code']=field
            self.r.save_catalog(self.actor,body(kind='department',data=data,reason='QA',**extra))
            p=self.preview(workbook([[1,field,'QA UNIT ĐD','QA TYPE','QA GROUP']],[])); before=self.snapshot()
            self.assertEqual(p['rows'][0]['status'],'CONFLICT'); self.fails(lambda:self.commit(p)); self.assertEqual(before,self.snapshot())

    def test_explicit_selection_dependency_unknown_and_reviewed_subset(self):
        p=self.preview()
        for keys,reviewed in [([],[]),(['Nhan_su:6'],[]),(['UNKNOWN'],[]),(['Don_vi:6','Don_vi:6'],[]),(['Don_vi:6'],['Nhan_su:6'])]:
            self.fails(lambda:self.commit(p,keys,reviewed))
        self.assertEqual(self.commit(p,['Don_vi:6'])['applied'],1)

    def test_partial_preview_consumed_and_repreview_imports_only_remaining(self):
        source=workbook(); p=self.preview(source); self.commit(p,['Don_vi:6'])
        self.fails(lambda:self.commit(p,['Nhan_su:6']),409)
        p2=self.preview(source); self.assertEqual([r['status'] for r in p2['rows']],['IMPORTED','READY'])
        self.assertEqual(self.commit(p2,['Nhan_su:6'])['applied'],1)
        p3=self.preview(source); self.assertTrue(all(r['status']=='IMPORTED' for r in p3['rows'])); self.fails(lambda:self.commit(p3),409)

    def test_replay_new_request_and_actor_never_duplicates_source_rows(self):
        source=workbook(); p=self.preview(source); result=self.commit(p); self.assertEqual(self.commit(p),result)
        with connect(self.db) as c:
            other='QA-SECOND-ADMIN'; c.execute('INSERT INTO actors SELECT ?,name,role,site,authority_ref,active,simulation FROM actors WHERE id=?',(other,self.actor))
            c.execute("INSERT INTO department_grants SELECT 'QA-SECOND-GRANT',?,department_id,permissions_json,valid_from,valid_to,revoked FROM department_grants WHERE actor_id=?",(other,self.actor))
            c.execute("INSERT INTO auth_grant_details VALUES('QA-SECOND-GRANT','admin',NULL,NULL)")
            c.execute("INSERT INTO auth_users SELECT ?,'qa-second-admin',password_hash,active,valid_until,revision FROM auth_users WHERE actor_id=?",(other,self.actor))
        self.fails(lambda:self.commit(p,actor=other),403)
        p2=self.preview(source,actor=other); self.assertTrue(all(r['status']=='IMPORTED' for r in p2['rows'])); self.fails(lambda:self.commit(p2,actor=other),409)
        with connect(self.db) as c:self.assertEqual(c.execute('SELECT COUNT(*) FROM catalog_import_rows').fetchone()[0],2)

    def test_same_preview_concurrent_double_click_is_idempotent(self):
        p=self.preview()
        with concurrent.futures.ThreadPoolExecutor(2) as pool:results=list(pool.map(lambda _:self.commit(p), range(2)))
        self.assertEqual(results[0],results[1]); self.assertEqual(results[0]['applied'],2)

    def test_different_previews_concurrent_commit_one_wins_other_stale(self):
        source=workbook(); previews=[self.preview(source),self.preview(source)]
        def commit(p):
            try:return self.commit(p)
            except Error as e:return e.status
        with concurrent.futures.ThreadPoolExecutor(2) as pool:results=list(pool.map(commit,previews))
        self.assertEqual(sum(isinstance(r,dict) for r in results),1); self.assertIn(409,results)

    def test_concurrent_different_selections_consume_preview_once(self):
        p=self.preview()
        def run(keys):
            try:return self.commit(p,keys)
            except Error as e:return e.status
        with concurrent.futures.ThreadPoolExecutor(2) as pool:results=list(pool.map(run,[['Don_vi:6'],['Don_vi:6','Nhan_su:6']]))
        self.assertEqual(sum(isinstance(r,dict) for r in results),1); self.assertIn(409,results)

    def test_request_key_reuse_changed_payload_cannot_apply_other_selection(self):
        p=self.preview(); payload=body(preview_id=p['preview_id'],selected_keys=['Don_vi:6'],reason='QA')
        self.r.commit_catalog_import(self.actor,payload); before=self.snapshot()
        self.fails(lambda:self.r.commit_catalog_import(self.actor,{**payload,'selected_keys':['Nhan_su:6']}),409)
        self.assertEqual(before,self.snapshot())

    def test_stale_catalog_revision_requires_new_preview(self):
        p=self.preview(); self.r.save_catalog(self.actor,body(kind='department',data={'code':'QA NEW','name':'QA NEW UNIT'},reason='QA'))
        before=self.snapshot(); self.fails(lambda:self.commit(p),409); self.assertEqual(before,self.snapshot())

    def test_atomic_rollback_when_second_record_fails_then_retry(self):
        p=self.preview(); before=self.snapshot(); original=self.r._save_catalog_record
        def fail_person(conn,actor,payload):
            if payload['kind']=='person':raise RuntimeError('QA INJECTED FAILURE')
            return original(conn,actor,payload)
        with patch.object(self.r,'_save_catalog_record',side_effect=fail_person):
            with self.assertRaises(RuntimeError):self.commit(p)
        self.assertEqual(before,self.snapshot())
        with connect(self.db) as c:
            self.assertEqual(c.execute('SELECT COUNT(*) FROM catalog_import_rows').fetchone()[0],0)
            self.assertIsNone(c.execute('SELECT result_json FROM catalog_import_previews').fetchone()[0])
        self.assertEqual(self.commit(p)['applied'],2)

    def test_authorization_check_write_and_preview_owner(self):
        source=workbook()
        for actor in IDS.values():
            self.fails(lambda:self.preview(source,actor),403)
        for ack in ({},{'simulation_ack':True},{'operational_ack':False}):
            self.fails(lambda:self.r.preview_catalog_import(self.actor,{'request_key':'QA-KEY',**source,**ack}),422)
        p=self.preview(source)
        for actor in IDS.values():self.fails(lambda:self.commit(p,actor=actor),403)
        self.fails(lambda:self.r.commit_catalog_import(self.actor,{'request_key':'QA-KEY','preview_id':p['preview_id'],'selected_keys':['Don_vi:6'],'reason':'QA'}),422)
        # Unauthorized callers are rejected before workbook parsing.
        with patch('cmms.catalog_import.read_workbook',side_effect=AssertionError('must not parse')):
            self.fails(lambda:self.preview({'filename':'invalid','content_base64':''},IDS['reporter']),403)

    def test_invalid_workbooks_headers_payloads_and_dimensions(self):
        bad=[{'filename':'../qa.xlsx','content_base64':'AA=='},{'filename':'qa.xls','content_base64':'AA=='},
             {'filename':'qa.xlsx','content_base64':'!invalid!'},{'filename':'qa.xlsx','content_base64':base64.b64encode(b'not zip').decode()},
             workbook(change=lambda w:w.remove(w['Nhan_su'])),
             workbook(change=lambda w:setattr(w['Don_vi']['B5'],'value','WRONG')),
             workbook([],[]),workbook(change=lambda w:w['Don_vi'].cell(2006,1,'QA')),
             workbook(change=lambda w:w['Nhan_su'].cell(6,21,'QA'))]
        for source in bad:
            with self.subTest(filename=source['filename']):self.fails(lambda:read_workbook(source))
        for value in (None,[],42):self.fails(lambda:self.r.preview_catalog_import(self.actor,value))
        self.fails(lambda:read_workbook({'filename':'qa.xlsx','content_base64':'A'*(4*((MAX_BYTES+2)//3)+4)}),413)

    def test_matching_existing_unit_links_without_selected_department(self):
        existing=self.r.save_catalog(self.actor,body(kind='department',data={'code':'ĐD','name':'QA UNIT ĐD','unit_type':'QA TYPE','structure_group':'QA GROUP'},reason='QA'))
        p=self.preview(); self.assertEqual(p['rows'][0]['status'],'EXISTING')
        result=self.commit(p,['Nhan_su:6']); self.assertEqual(result['applied'],1)
        with connect(self.db) as c:
            person=c.execute("SELECT * FROM catalog_records WHERE kind='person'").fetchone()
            self.assertEqual(person['department_id'],existing['id'])
            self.assertEqual(c.execute('SELECT revision FROM catalog_records WHERE id=?',(existing['id'],)).fetchone()[0],1)

    def test_existing_department_selected_is_noop_with_receipt(self):
        self.r.save_catalog(self.actor,body(kind='department',data={'code':'ĐD','name':'QA UNIT ĐD','unit_type':'QA TYPE','structure_group':'QA GROUP'},reason='QA'))
        p=self.preview(); result=self.commit(p); self.assertEqual((result['applied'],result['no_op']),(1,1))
        with connect(self.db) as c:self.assertEqual(c.execute('SELECT COUNT(*) FROM catalog_import_rows').fetchone()[0],2)

    def test_two_previews_same_existing_unit_noop_replay_conflict_not_server_error(self):
        self.r.save_catalog(self.actor,body(kind='department',data={'code':'ĐD','name':'QA UNIT ĐD','unit_type':'QA TYPE','structure_group':'QA GROUP'},reason='QA'))
        source=workbook(people=[]); p1=self.preview(source); p2=self.preview(source)
        self.assertEqual(self.commit(p1)['no_op'],1)
        self.fails(lambda:self.commit(p2),409)

    def test_expired_preview_rejected_atomically(self):
        p=self.preview(); p['expires_at']='2000-01-01T00:00:00+00:00'
        with connect(self.db) as c:c.execute('UPDATE catalog_import_previews SET preview_json=? WHERE id=?',(json.dumps(p),p['preview_id']))
        before=self.snapshot(); self.fails(lambda:self.commit(p),409); self.assertEqual(before,self.snapshot())

    def test_replayed_commit_still_rechecks_actor_permission(self):
        p=self.preview(); payload=body(preview_id=p['preview_id'],selected_keys=[r['key'] for r in p['rows']],reason='QA')
        self.r.commit_catalog_import(self.actor,payload)
        with connect(self.db) as c:c.execute('UPDATE department_grants SET revoked=1 WHERE actor_id=?',(self.actor,))
        self.fails(lambda:self.r.commit_catalog_import(self.actor,payload),403)

    def test_audit_failure_rolls_back_rows_versions_receipts_and_audit(self):
        p=self.preview(); before=self.snapshot(('catalog_records','catalog_versions','catalog_import_rows','catalog_import_previews','mutation_receipts','audit'))
        with patch('cmms.catalog_import.audit',side_effect=RuntimeError('QA COMMIT AUDIT FAILURE')):
            with self.assertRaises(RuntimeError):self.commit(p)
        self.assertEqual(before,self.snapshot(tuple(before)))
        self.assertEqual(self.commit(p)['applied'],2)

    def test_zip_safety_expansion_external_links_and_macros(self):
        raw=base64.b64decode(workbook()['content_base64'])
        for filename,content in [('xl/vbaProject.bin',b'QA'),('xl/externalLinks/externalLink1.xml',b'QA'),('qa-bomb',b'0'*(32*1024*1024+1))]:
            stream=io.BytesIO(raw)
            with zipfile.ZipFile(stream,'a',compression=zipfile.ZIP_DEFLATED) as z:z.writestr(filename,content)
            self.fails(lambda:read_workbook({'filename':'qa.xlsx','content_base64':base64.b64encode(stream.getvalue()).decode()}))


if __name__=='__main__':unittest.main()
