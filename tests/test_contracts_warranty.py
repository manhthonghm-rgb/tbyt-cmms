"""Finite contract/warranty prototype acceptance on isolated invented records."""
import io
import json
from pathlib import Path
import shutil
import sqlite3
import tempfile
import unittest
from unittest.mock import patch

import openpyxl
from cmms.auth import Auth
from cmms.clean import create_empty
from cmms.contracts import Contracts, initialize_fixture, warranty_status
from cmms.db import connect, verify_audit
from cmms.registry import Registry
from cmms.service import Error
from cmms.storage import Storage, StorageConfig
from tests.contracts_fixture import fixture, contract_payload
from tests.operational_fixtures import body, IDS
from tests.storage_fixtures import FixtureScanner


class ContractWarrantyTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.base = tempfile.TemporaryDirectory(prefix='CMMS_OP_FIXTURE_CONTRACTS_BASE_')
        cls.seed = fixture(Path(cls.base.name), many=52)

    @classmethod
    def tearDownClass(cls):
        cls.base.cleanup()

    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(prefix='CMMS_OP_FIXTURE_CONTRACTS_CASE_'); self.addCleanup(self.temp.cleanup)
        self.db = Path(self.temp.name) / 'cmms.sqlite3'; shutil.copyfile(self.seed['db'], self.db)
        store = Storage(self.db, StorageConfig(tenant='clean-candidate'), FixtureScanner())
        shutil.copytree(self.seed['storage'].root, store.root, dirs_exist_ok=True)
        self.r = Registry(self.db, store); self.s = Contracts(self.r, lambda: '2026-10-23')
        self.f = {**self.seed, 'db': self.db, 'registry': self.r, 'storage': store, 'contracts': self.s}
        self.admin = self.f['admin']; self.viewer = IDS['reporter']

    def test_tracked_view_omits_unregistered_devices_without_changing_legacy(self):
        before=self.snapshot(['registry_devices','registry_versions','logbook_supplements','logbook_versions'])
        self.assertGreater(self.s.list(self.admin)['total'],50)
        self.assertEqual(self.s.list(self.admin,{'tracked':'1'})['rows'],[])
        exported=json.loads(self.s.export(self.admin,{'tracked':'1'})[0])
        self.assertEqual(exported['rows'],[])
        self.assertEqual(self.snapshot(['registry_devices','registry_versions','logbook_supplements','logbook_versions']),before)

    def test_tracked_view_keeps_recorded_contract_and_standalone_warranties(self):
        self.make_contract()
        did=self.f['extra_devices'][0]
        self.s.save_warranty(self.admin,body(device_id=did,expected_device_revision=self.r.detail(self.admin,did)['revision'],fields={'source_ref':'QA NEW PURCHASE ONLY'}))
        result=self.s.list(self.admin,{'tracked':'1'})
        self.assertEqual({r['device_id'] for r in result['rows']},{self.f['device_a'],self.f['device_b'],self.f['device_c'],did})
        scoped=self.s.list(self.viewer,{'tracked':'1'})
        self.assertEqual({r['device_id'] for r in scoped['rows']},{self.f['device_a'],did})
        exported=json.loads(self.s.export(self.viewer,{'tracked':'1'})[0])
        self.assertEqual([r['id'] for r in scoped['rows']],[r['id'] for r in exported['rows']])

    def test_tracked_view_rejects_invalid_flag(self):
        self.rejects(lambda:self.s.list(self.admin,{'tracked':'2'}),422)

    def test_list_scope_checks_do_not_reload_every_device(self):
        with patch.object(self.r, '_device', wraps=self.r._device) as reads:
            warranties=self.s.list(self.admin)
            self.s.list(self.admin, kind='contracts')
        self.assertGreater(warranties['total'],50)
        self.assertLessEqual(reads.call_count,2)

    def test_warranty_list_reads_legacy_terms_together_in_scope(self):
        self.make_contract()
        statements = []

        def traced(path):
            connection = connect(path)
            connection.set_trace_callback(statements.append)
            return connection

        with patch('cmms.contracts.connect', side_effect=traced):
            result = self.s.list(self.viewer)
        self.assertGreater(result['total'], 50)
        self.assertLessEqual(sum('FROM LOGBOOK_SUPPLEMENTS' in sql.upper() for sql in statements), 1)
        scoped = self.s.list(self.viewer, {'tracked': '1'})
        self.assertEqual([(row['device_id'], row['legacy_text']) for row in scoped['rows']],
                         [(self.f['device_a'], '2028-12-31')])

    def rejects(self, fn, status):
        with self.assertRaises(Error) as error:
            fn()
        self.assertEqual(error.exception.status, status)

    def test_nested_ci_fixture_root_keeps_marker_and_qa_guards(self):
        from cmms.contracts import fixture_path_allowed
        from cmms.contracts_migration import migrate_fixture
        with tempfile.TemporaryDirectory(prefix='cmms-contracts-ci-', dir='/tmp') as parent:
            root = Path(parent) / 'CMMS_OP_FIXTURE_CONTRACTS_NESTED'; root.mkdir()
            db = root / 'cmms.sqlite3'; shutil.copyfile(self.seed['db'], db)
            self.assertTrue(fixture_path_allowed(db))
            self.assertFalse(fixture_path_allowed(root / 'other.sqlite3'))
            self.assertFalse(fixture_path_allowed('/var/data/CMMS_OP_FIXTURE_CONTRACTS_NESTED/cmms.sqlite3'))
            initialize_fixture(db)
            self.assertEqual(migrate_fixture(db)['status'], 'ALREADY_APPLIED')
            with connect(db) as c:
                row = c.execute('SELECT device_id,data_json FROM registry_devices LIMIT 1').fetchone()
                data = json.loads(row['data_json']); data['device_name'] = 'Non QA sentinel'
                c.execute('UPDATE registry_devices SET data_json=? WHERE device_id=?', (json.dumps(data), row['device_id']))
            self.rejects(lambda: initialize_fixture(db), 403)
            self.rejects(lambda: migrate_fixture(db), 403)

    def make_contract(self, **changes):
        return self.s.save_contract(self.admin, contract_payload(self.f, **changes))

    def snapshot(self, tables=None):
        with connect(self.db) as c:
            names = tables or [r[0] for r in c.execute("SELECT name FROM sqlite_master WHERE type='table' AND name NOT LIKE 'sqlite_%'")]
            return {name: [tuple(r) for r in c.execute('SELECT * FROM "' + name + '"')] for name in names}

    def file_payload(self, raw=b'QA invented contract only\n', **changes):
        import hashlib
        p = contract_payload(self.f, devices=[], overrides={}, upload={'file_name': 'qa-contract.txt', 'bytes': len(raw), 'sha256': hashlib.sha256(raw).hexdigest()})
        p.update(changes)
        return raw, p

    def test_contract_level_upload_has_no_fake_device_or_orphan(self):
        raw, p = self.file_payload()
        result = self.s.save_file(self.admin, p, io.BytesIO(raw), len(raw))
        self.assertEqual(result['new_warranties'], 0)
        with connect(self.db) as c:
            self.assertEqual(c.execute('SELECT count(*) FROM document_asset_links WHERE document_id=?', (result['uploaded']['document_id'],)).fetchone()[0], 0)
            self.assertEqual(c.execute('SELECT count(*) FROM cw_contract_documents WHERE contract_id=?', (result['id'],)).fetchone()[0], 1)
        self.f['storage'].drain()
        with self.r.open_file(self.admin, result['uploaded']['version_id']) as content:
            self.assertEqual(b''.join(content.chunks()), raw)
        self.rejects(lambda: self.r.open_file(self.viewer, result['uploaded']['version_id']), 403)

    def test_contract_file_replay_and_changed_bytes(self):
        raw, p = self.file_payload()
        first = self.s.save_file(self.admin, p, io.BytesIO(raw), len(raw))
        self.assertEqual(first, self.s.save_file(self.admin, p, io.BytesIO(raw), len(raw)))
        self.assertEqual(self.s.result(self.admin, p['request_key'])['result'], first)
        import hashlib
        other = b'QA other file\n'
        changed = {**p, 'upload': {'file_name':'qa-contract.txt', 'bytes':len(other), 'sha256':hashlib.sha256(other).hexdigest()}}
        self.rejects(lambda: self.s.save_file(self.admin, changed, io.BytesIO(other), len(other)), 409)
        with connect(self.db) as c:
            self.assertEqual(c.execute('SELECT count(*) FROM cw_contract_versions').fetchone()[0], 1)
            self.assertEqual(c.execute('SELECT count(*) FROM storage_uploads WHERE version_id IS NULL').fetchone()[0], 0)
        self.rejects(lambda: self.s.result(self.viewer, p['request_key']), 403)

    def test_contract_file_receipt_binds_exact_fields_and_concurrent_revision(self):
        from concurrent.futures import ThreadPoolExecutor
        base = self.make_contract(devices=[], overrides={})
        before = self.snapshot(['asset_documents'])
        def send(label):
            raw, payload = self.file_payload(('QA concurrent ' + label).encode(), contract_id=base['id'], expected_revision=1)
            try:
                return self.s.save_file(self.admin, payload, io.BytesIO(raw), len(raw)), payload
            except Error as error:
                return error.status, payload
        with ThreadPoolExecutor(max_workers=2) as pool:
            outcomes = list(pool.map(send, ['A', 'B']))
        wins = [(x,p) for x,p in outcomes if isinstance(x,dict)]; losses = [x for x,p in outcomes if isinstance(x,int)]
        self.assertEqual(len(wins),1);self.assertEqual(losses,[409])
        result,payload = wins[0]
        self.assertEqual(self.s.result(self.admin,payload['request_key'],payload)['result'],result)
        self.rejects(lambda:self.s.result(self.admin,payload['request_key'],{**payload,'supplier':'QA changed after uncertain'}),409)
        with connect(self.db) as c:
            self.assertEqual(c.execute('SELECT count(*) FROM cw_contract_versions').fetchone()[0],2)
            self.assertEqual(c.execute('SELECT count(*) FROM asset_documents').fetchone()[0],len(before['asset_documents'])+1)
            self.assertEqual(c.execute('SELECT count(*) FROM storage_uploads WHERE version_id IS NULL').fetchone()[0],0)

    def test_contract_upload_failed_form_keeps_no_document_or_staging(self):
        before = self.snapshot(['asset_documents', 'document_versions', 'cw_contract_versions', 'cw_contract_documents'])
        raw, p = self.file_payload(number='')
        self.rejects(lambda: self.s.save_file(self.admin, p, io.BytesIO(raw), len(raw)), 422)
        self.assertEqual(before, self.snapshot(list(before)))
        with connect(self.db) as c:
            self.assertEqual(c.execute('SELECT count(*) FROM storage_uploads WHERE version_id IS NULL').fetchone()[0], 0)

    def test_contract_upload_invalid_content_keeps_no_document(self):
        raw, p = self.file_payload(b'QA not a real PDF')
        p['upload']['file_name'] = 'qa-invalid.pdf'
        before = self.snapshot(['asset_documents', 'document_versions', 'cw_contract_versions', 'cw_contract_documents'])
        self.rejects(lambda: self.s.save_file(self.admin, p, io.BytesIO(raw), len(raw)), 422)
        self.assertEqual(before, self.snapshot(list(before)))

    def test_required_three_fields_and_no_dates_or_file_required(self):
        for field in ('number', 'signed_on', 'supplier'):
            self.rejects(lambda field=field: self.make_contract(**{field: ''}), 422)
        saved = self.make_contract(common={}, overrides={}, documents=[])
        self.assertEqual(saved['new_warranties'], 3)
        rows = self.s.list(self.admin, {'limit':'100'})['rows']; linked = [r for r in rows if r['contract_id'] == saved['id']]
        self.assertTrue(all(r['status'] == 'UNKNOWN' for r in linked))
        self.assertTrue(all(not r['fields'].get('starts_on') for r in linked))

    def test_many_devices_two_departments_two_sites_and_override(self):
        saved = self.make_contract(); rows = {r['device_id']: r for r in self.s.list(self.admin, {'limit':'100'})['rows'] if r['contract_id'] == saved['id']}
        self.assertEqual(set(rows), {self.f[k] for k in ('device_a', 'device_b', 'device_c')})
        self.assertEqual(rows[self.f['device_b']]['fields']['expires_on'], '2028-10-09')
        self.assertEqual(rows[self.f['device_a']]['fields']['expires_on'], '2027-10-09')
        self.assertEqual(len(self.s.list(self.admin, kind='contracts')['rows']), 1)

    def test_unknown_device_dates_override_common_dates_explicitly(self):
        saved = self.make_contract(overrides={self.f['device_b']: {'starts_on': '', 'expires_on': ''}})
        rows = {r['device_id']: r for r in self.s.list(self.admin, {'limit':'100'})['rows'] if r['contract_id'] == saved['id']}
        self.assertIsNone(rows[self.f['device_b']]['fields']['starts_on'])
        self.assertIsNone(rows[self.f['device_b']]['fields']['expires_on'])
        self.assertEqual(rows[self.f['device_b']]['status'], 'UNKNOWN')
        self.assertEqual(rows[self.f['device_a']]['fields']['expires_on'], '2027-10-09')
        self.assertEqual(rows[self.f['device_a']]['status'], 'ACTIVE')

    def test_legacy_projection_keeps_raw_text_and_reports_conflict(self):
        before = self.snapshot(['logbook_supplements', 'logbook_versions'])
        self.make_contract()
        rows = {r['device_id']: r for r in self.s.list(self.admin, {'limit':'100'})['rows']}
        self.assertEqual(rows[self.f['device_a']]['legacy_text'], '2028-12-31')
        self.assertTrue(rows[self.f['device_a']]['legacy_conflict'])
        self.assertTrue(rows[self.f['device_c']]['legacy_needs_review'])
        self.assertEqual(self.snapshot(['logbook_supplements', 'logbook_versions']), before)

    def test_standalone_warranty_does_not_invent_contract(self):
        payload = body(device_id=self.f['device_a'], expected_device_revision=self.r.detail(self.admin, self.f['device_a'])['revision'], fields={'source_ref': 'QA Sổ cũ'})
        saved = self.s.save_warranty(self.admin, payload)
        row = next(r for r in self.s.list(self.admin, {'limit':'100'})['rows'] if r['id'] == saved['id'])
        self.assertIsNone(row['contract_id']); self.assertIsNone(row['contract_number']); self.assertEqual(row['status'], 'UNKNOWN')

    def test_expiry_inclusive_and_no_month_math(self):
        f = {'starts_on': '2026-10-01', 'expires_on': '2026-10-23'}
        self.assertEqual(warranty_status(f, '2026-10-23'), 'ACTIVE')
        self.assertEqual(warranty_status(f, '2026-10-24'), 'EXPIRED')
        self.assertEqual(warranty_status(f, '2026-09-30'), 'NOT_STARTED')
        self.assertEqual(warranty_status({'expires_on': '2026-10-23'}, '2026-10-23'), 'UNKNOWN')

    def test_invalid_dates_and_ranges_leave_no_partial_writes(self):
        before = self.snapshot()
        self.rejects(lambda: self.make_contract(common={'starts_on': '2025-02-29'}), 422)
        self.rejects(lambda: self.make_contract(common={'starts_on': '2026-12-31', 'expires_on': '2026-01-01'}), 422)
        self.assertEqual(before, self.snapshot())
        self.make_contract(common={'starts_on': '2028-02-29', 'expires_on': '2028-03-31'}, overrides={})

    def test_same_key_replay_and_changed_payload_409(self):
        payload = contract_payload(self.f); saved = self.s.save_contract(self.admin, payload); before = self.snapshot()
        self.assertEqual(self.s.save_contract(self.admin, payload), saved)
        self.assertEqual(self.snapshot(), before)
        self.rejects(lambda: self.s.save_contract(self.admin, {**payload, 'supplier': 'QA other'}), 409)
        self.assertEqual(self.snapshot(), before)

    def test_contract_stale_revision_does_not_overwrite(self):
        saved = self.make_contract(); payload = contract_payload(self.f, contract_id=saved['id'], expected_revision=1, devices=[], overrides={})
        self.s.save_contract(self.admin, payload); before = self.snapshot()
        self.rejects(lambda: self.s.save_contract(self.admin, {**payload, 'request_key': 'QA-stale'}), 409)
        self.assertEqual(self.snapshot(), before)

    def test_editing_common_template_does_not_rewrite_existing_warranty(self):
        saved = self.make_contract(); before = self.snapshot(['cw_warranty_versions'])
        self.s.save_contract(self.admin, contract_payload(self.f, contract_id=saved['id'], expected_revision=1, common={'expires_on': '2030-12-31'}, devices=[], overrides={}))
        self.assertEqual(self.snapshot(['cw_warranty_versions']), before)

    def test_extend_many_appends_versions_once(self):
        saved = self.make_contract(); detail = self.s.contract_detail(self.admin, saved['id'])
        payload = body(items=[{'id': w['id'], 'expected_revision': 1} for w in detail['warranties']], fields={'expires_on': '2030-12-31', 'source_ref': 'QA Phụ lục 01'})
        result = self.s.amend(self.admin, payload); before = self.snapshot()
        self.assertEqual(len(result['updated']), 3); self.assertEqual(self.s.amend(self.admin, payload), result)
        self.assertEqual(self.snapshot(), before)
        history = self.s.history(self.admin, detail['warranties'][0]['id'])['versions']
        self.assertEqual([r['revision'] for r in history], [1, 2]); self.assertEqual(history[-1]['fields']['source_ref'], 'QA Phụ lục 01')

    def test_extend_batch_one_stale_row_rolls_back_all(self):
        saved = self.make_contract(); rows = self.s.contract_detail(self.admin, saved['id'])['warranties']
        before = self.snapshot(); items = [{'id': r['id'], 'expected_revision': 1 if i else 9} for i, r in enumerate(rows)]
        self.rejects(lambda: self.s.amend(self.admin, body(items=items, fields={'expires_on': '2030-01-01'})), 409)
        self.assertEqual(self.snapshot(), before)

    def test_viewer_scopes_only_own_site_department_no_document_ids(self):
        self.make_contract(); rows = self.s.list(self.viewer, {'q': 'QA Máy'})['rows']
        self.assertTrue(all(r['department_id'] == 'QA-DEP' and r['site'] == 'QA-SITE' for r in rows))
        self.assertTrue(all(r['contract_id'] is None for r in rows))
        raw = json.dumps(self.s.list(self.viewer), ensure_ascii=False)
        self.assertNotIn(self.f['device_b'], raw); self.assertNotIn(self.f['device_c'], raw); self.assertNotIn('document_id', raw)

    def test_viewer_cannot_read_contract_options_write_or_other_history(self):
        saved = self.make_contract(); self.rejects(lambda: self.s.list(self.viewer, kind='contracts'), 403)
        self.rejects(lambda: self.s.options(self.viewer), 403); self.rejects(lambda: self.s.contract_detail(self.viewer, saved['id']), 403)
        before = self.snapshot(); self.rejects(lambda: self.s.save_contract(self.viewer, contract_payload(self.f)), 403); self.assertEqual(before, self.snapshot())
        wid = next(w['id'] for w in self.s.contract_detail(self.admin, saved['id'])['warranties'] if w['device_id'] == self.f['device_b'])
        self.rejects(lambda: self.s.history(self.viewer, wid), 403)

    def test_contract_file_protected_through_existing_generic_access(self):
        doc = self.f['document']; self.make_contract(documents=[{'document_id': doc['document_id'], 'version_id': doc['version_id']}])
        with connect(self.db) as c:
            actor = self.r.cmms.actor(c, self.viewer)
            self.rejects(lambda: self.r._document_access(c, actor, doc['document_id']), 403)
            actor = self.r.cmms.actor(c, self.admin)
            self.assertEqual(self.r._document_access(c, actor, doc['document_id'])[0]['id'], doc['document_id'])

    def test_file_version_mismatch_and_stale_device_are_atomic(self):
        before = self.snapshot(); doc = self.f['document']
        self.rejects(lambda: self.make_contract(documents=[{'document_id': doc['document_id'], 'version_id': 'QA-MISSING'}]), 409)
        self.assertEqual(before, self.snapshot())
        payload = contract_payload(self.f); payload['devices'][0]['expected_revision'] = 999
        self.rejects(lambda: self.s.save_contract(self.admin, payload), 409); self.assertEqual(before, self.snapshot())

    def test_scope_revoke_rechecked_after_projection_and_replay(self):
        original = self.s._guard
        def revoke_then_guard(*args, **kwargs):
            with connect(self.db) as c: c.execute('UPDATE department_grants SET revoked=1 WHERE actor_id=?', (self.viewer,))
            return original(*args, **kwargs)
        with patch.object(self.s, '_guard', revoke_then_guard):
            self.rejects(lambda: self.s.list(self.viewer), 403)

    def test_count_pages_and_export_same_filtered_ids_beyond_50(self):
        pages = []; offset = 0
        while True:
            page = self.s.list(self.viewer, {'limit': '7', 'offset': str(offset)})
            pages.extend(r['id'] for r in page['rows'])
            if page['next_offset'] is None: break
            offset = page['next_offset']
        exported = json.loads(self.s.export(self.viewer)[0])
        self.assertGreater(len(pages), 50); self.assertEqual(pages, [r['id'] for r in exported['rows']]); self.assertEqual(len(pages), exported['count'])
        self.assertEqual(len(pages), len(set(pages))); self.assertEqual(exported['scope'], 'ALL_FILTERED_ROWS')

    def test_filter_empty_last_page_and_invalid_range(self):
        self.make_contract(); empty = self.s.list(self.viewer, {'q': 'NO-RESULT'})
        self.assertEqual(empty['total'], 0); self.assertEqual(empty['rows'], [])
        last = self.s.list(self.viewer, {'limit': '7', 'offset': '999'})
        self.assertEqual(last['rows'], []); self.assertGreater(last['total'], 50)
        self.rejects(lambda: self.s.list(self.viewer, {'expiry_from': '2027-01-01', 'expiry_to': '2026-01-01'}), 422)

    def test_xlsx_text_is_not_formula_and_scope_matches_json(self):
        self.make_contract(supplier='=1+1')
        content, _ = self.s.export(self.admin, kind='contracts', fmt='xlsx')
        book = openpyxl.load_workbook(io.BytesIO(content)); cell = book.active['D2']
        self.assertEqual(cell.value, '=1+1'); self.assertEqual(cell.data_type, 's')
        self.assertEqual(book.active.max_row - 1, json.loads(self.s.export(self.admin, kind='contracts')[0])['count'])

    def test_export_rechecks_revoke_after_serialization(self):
        original = self.s._xlsx
        def revoke(rows, kind):
            result = original(rows, kind)
            with connect(self.db) as c: c.execute('UPDATE department_grants SET revoked=1 WHERE actor_id=?', (self.viewer,))
            return result
        with patch.object(self.s, '_xlsx', revoke):
            self.rejects(lambda: self.s.export(self.viewer, fmt='xlsx'), 403)

    def test_read_permission_does_not_grant_export(self):
        with connect(self.db) as c:
            for grant in c.execute('SELECT id,permissions_json FROM department_grants WHERE actor_id=?', (self.viewer,)).fetchall():
                permissions = [x for x in json.loads(grant['permissions_json']) if x != 'registry_export']
                c.execute('UPDATE department_grants SET permissions_json=? WHERE id=?', (json.dumps(permissions), grant['id']))
        self.assertGreater(self.s.list(self.viewer)['total'], 0)
        self.rejects(lambda: self.s.export(self.viewer), 403)

    def limit_finance_to_other_department(self):
        with connect(self.db) as c:
            for row in c.execute('SELECT id,permissions_json FROM department_grants WHERE actor_id=?', (self.admin,)).fetchall():
                permissions = [p for p in json.loads(row['permissions_json']) if p != 'finance_read']
                c.execute('UPDATE department_grants SET permissions_json=? WHERE id=?', (json.dumps(permissions), row['id']))
            c.execute('INSERT INTO department_grants VALUES(?,?,?,?,?,?,0)', ('QA-FIN-B', self.admin, 'QA-DEP-B', '["finance_read"]', '2000-01-01T00:00:00+00:00', None))
            c.execute('INSERT INTO auth_grant_details VALUES(?,?,?,?)', ('QA-FIN-B', 'admin', 'QA-SITE', 'QA ONLY'))

    def test_finance_permission_other_scope_cannot_bind_contract_file(self):
        self.limit_finance_to_other_department(); before = self.snapshot()
        doc = self.f['document']
        self.rejects(lambda: self.make_contract(documents=[{'document_id': doc['document_id'], 'version_id': doc['version_id']}]), 403)
        self.assertEqual(self.snapshot(), before)

    def test_tagged_financial_file_rechecks_exact_scope_after_grant_change(self):
        doc = self.f['document']; self.make_contract(documents=[{'document_id': doc['document_id'], 'version_id': doc['version_id']}])
        self.limit_finance_to_other_department()
        self.assertFalse(any(d['document_id'] == doc['document_id'] for d in self.s.options(self.admin)['documents']))
        with connect(self.db) as c:
            actor = self.r.cmms.actor(c, self.admin)
            self.rejects(lambda: self.r._document_access(c, actor, doc['document_id']), 403)

    def test_new_records_do_not_mutate_registry_repair_logbook_or_grants(self):
        tables = ['registry_devices', 'registry_versions', 'assets', 'requests', 'work_orders', 'logbook_supplements', 'logbook_versions', 'department_grants', 'auth_grant_details']
        before = self.snapshot(tables); saved = self.make_contract()
        rows = self.s.contract_detail(self.admin, saved['id'])['warranties']
        self.s.amend(self.admin, body(items=[{'id': w['id'], 'expected_revision': 1} for w in rows], fields={'expires_on': '2030-12-31'}))
        self.assertEqual(before, self.snapshot(tables))
        with connect(self.db) as c: self.assertTrue(verify_audit(c)['valid']); self.assertEqual(list(c.execute('PRAGMA foreign_key_check')), [])

    def test_history_tables_cannot_update_or_delete(self):
        self.make_contract()
        with connect(self.db) as c:
            for table in ('cw_contract_versions', 'cw_warranty_versions'):
                for op in ('DELETE FROM ', 'UPDATE '):
                    sql = op + table + (" SET reason='changed'" if op.startswith('UPDATE') else '')
                    with self.assertRaises(sqlite3.IntegrityError): c.execute(sql)

    def test_initializer_rejects_unmarked_or_wrong_path_without_schema(self):
        temp = tempfile.TemporaryDirectory(prefix='CMMS_OP_FIXTURE_CONTRACTS_UNMARKED_'); self.addCleanup(temp.cleanup)
        path = Path(temp.name) / 'cmms.sqlite3'; create_empty(path, operational=True)
        self.rejects(lambda: initialize_fixture(path), 403)
        with connect(path) as c: self.assertIsNone(c.execute("SELECT 1 FROM sqlite_master WHERE name LIKE 'cw_%'").fetchone())
        self.rejects(lambda: initialize_fixture(self.db.parent / 'sub' / 'missing.sqlite3'), 403)

    def test_missing_schema_read_never_initializes(self):
        temp = tempfile.TemporaryDirectory(prefix='CMMS_OP_FIXTURE_CONTRACTS_DISABLED_'); self.addCleanup(temp.cleanup)
        path = Path(temp.name) / 'cmms.sqlite3'; shutil.copyfile(self.db, path)
        with connect(path) as c:
            for table in ('cw_contract_documents', 'cw_warranty_versions', 'cw_contract_versions'): c.execute('DROP TABLE ' + table)
        service = Contracts(Registry(path, Storage(path, StorageConfig(tenant='clean-candidate'), FixtureScanner())))
        self.rejects(lambda: service.list(self.admin), 503)
        with connect(path) as c: self.assertIsNone(c.execute("SELECT 1 FROM sqlite_master WHERE name LIKE 'cw_%'").fetchone())
