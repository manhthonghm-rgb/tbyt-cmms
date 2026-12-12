"""Synthetic checks for the monthly parts workflow and its shared-source preview."""
from concurrent.futures import ThreadPoolExecutor
from datetime import date, datetime, timedelta, timezone
from hashlib import sha256
from http.client import HTTPConnection
from pathlib import Path
from tempfile import TemporaryDirectory
import json
import os
import threading
import unittest
from unittest.mock import patch
from uuid import uuid4

from app import make_handler, ThreadingHTTPServer
from cmms.db import connect, initialize, js, now
from cmms.parts import Parts
from cmms.parts_plan import balance, calendar_due, demand, trace_demand
from cmms.registry import Registry
from cmms.registry_schema import initialize_registry
from cmms.repair_schema import initialize_repair
from cmms.service import Error
from cmms.storage import Storage, initialize_storage
from tests.department_fixtures import configure as configure_department
from tests.storage_fixtures import FixtureScanner, upload

ADMIN = 'SIM-QUAN-TRI'
TECH = 'SIM-KTV-01'
DID = 'PARTS-FIXTURE-DEVICE'
TODAY = date(2027, 1, 15)


def body(**fields):
    return {'simulation_ack':True,'request_key':uuid4().hex,**fields}


class PartsTests(unittest.TestCase):
    def setUp(self):
        folder = TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.db = Path(folder.name)/'parts-fixture.sqlite3'
        initialize(self.db)
        initialize_registry(self.db,None)
        self.parts = Parts(Registry(self.db),clock=lambda:datetime(2027,1,15,8,tzinfo=timezone.utc))
        with connect(self.db) as c:
            c.execute("INSERT INTO registry_meta VALUES('repair_demo_only','SYNTHETIC_REPAIR_V1')")
            data = {'asset_code':'00001-TEST','device_name':'Máy giả lập','manufacturer':'Hãng giả lập','device_quantity':1,
                    'model':'Mẫu giả lập','serial_number':'00001','site':'CS1','using_department_id':'DEP-QA-CS1',
                    'device_location':'Phòng thử'}
            c.execute('INSERT INTO registry_devices VALUES(?,NULL,?,1,?,?,?,?)',
                      (DID,'qr-test-part','CONFIRMED',js(data),'{}',now()))
            content = b'Synthetic technical evidence.'
            digest = sha256(content).hexdigest()
            c.execute('INSERT INTO file_contents VALUES(?,?,?,?)',(digest,'text/plain',len(content),content))
            c.execute("INSERT INTO asset_documents VALUES('TEST-DOC','Nguon ky thuat gia lap','DOCUMENT',1,?)",(now(),))
            c.execute("INSERT INTO document_versions VALUES('TEST-VER','TEST-DOC',1,?,'fixture.txt','{}',?,?)",
                      (digest,ADMIN,now()))
            c.execute("INSERT INTO document_asset_links VALUES('TEST-DOC',?,1,'{}')",(DID,))
        initialize_repair(self.db)
        configure_department(self.db)
        with connect(self.db) as c:
            c.execute("UPDATE registry_meta SET value=json_set(value,'$.timezone','Asia/Ho_Chi_Minh') WHERE key='department_policy'")

    def item(self, *, apply=True, **fields):
        part_id = self.parts.mutate(ADMIN,'catalog',body(**{
            'code':'P-0001','name':'Hạng mục giả lập','kind':'LINH_KIEN','unit':'chiếc','part_number':'0002',**fields
        }))['part_id']
        if apply:
            self.parts.mutate(ADMIN,'catalog-application',self.application(part_id))
        return part_id

    def application(self, part_id, **fields):
        return body(**{'part_id':part_id,'reference_device_id':DID,
                       'manufacturer':'Hãng giả lập','model':'Mẫu giả lập',**fields})

    def position(self, part_id, position='Khay trái', installed='2026-11-10', device_revision=1):
        return self.parts.mutate(TECH,'confirm',body(device_id=DID,part_id=part_id,position=position,
                                 expected_device_revision=device_revision,cycle_months=1,installed_on=installed,evidence={'document_id':'TEST-DOC',
                                 'version_id':'TEST-VER','source_location':'Trang thử 1'}))['position_id']

    def preview(self, part_id, stock=None):
        return self.parts.preview(ADMIN,{'part_id':part_id,'site':'CS1','from_on':'2027-01-15',
                                  'to_on':'2027-02-28','stock':stock,'lead_days':3,'pack':1,'minimum':0})

    def replacement(self, pos, **data):
        return body(**{'device_id':DID,'position_id':pos,'expected_revision':0,'expected_basis_revision':1,
                       'replaced_on':'2027-01-15','source_ref':'TEST-WO-1 / dòng 1',**data})

    def assert_status(self, expected, action):
        with self.assertRaises(Error) as caught:
            action()
        self.assertEqual(caught.exception.status,expected)

    def test_catalogue_cycle_can_change_without_changing_confirmed_position(self):
        self.assert_status(422,lambda:self.item(cycle_months=0))
        self.assert_status(422,lambda:self.item(cycle_months=1.5))
        part = self.item(cycle_months=6)
        self.position(part)
        catalog = self.parts.catalog(ADMIN)
        self.assertEqual(catalog['items'][0]['cycle_months'],6)
        self.assertEqual(catalog['items'][0]['applications'],[{'manufacturer':'Hãng giả lập','model':'Mẫu giả lập'}])
        self.assertIn('CS1',catalog['preview_sites'])
        self.assertEqual(self.parts.catalog(TECH)['preview_sites'],[])
        change = body(part_id=part,expected_cycle_months=6,cycle_months=9)
        self.assert_status(403,lambda:self.parts.mutate(TECH,'catalog-cycle',change))
        self.parts.mutate(ADMIN,'catalog-cycle',change)
        self.assert_status(409,lambda:self.parts.mutate(ADMIN,'catalog-cycle',
                           body(part_id=part,expected_cycle_months=6,cycle_months=12)))
        self.assertEqual(self.parts.catalog(ADMIN)['items'][0]['cycle_months'],9)
        detail = self.parts.detail(TECH,DID)
        self.assertEqual(detail['positions'][0]['cycle_months'],1)
        self.assertEqual(detail['positions'][0]['next_due_on'],'2026-12-10')
        self.assertEqual(detail['documents'][0]['version_id'],'TEST-VER')
        self.assertEqual(detail['today'],'2027-01-15')

    def test_catalogue_delete_and_restore_keep_identity_and_permission_checks(self):
        part = self.item(apply=False)
        payload = body(part_id=part)
        self.assert_status(403,lambda:self.parts.mutate(TECH,'catalog-delete',payload))
        removed = self.parts.mutate(ADMIN,'catalog-delete',payload)
        self.assertEqual((removed['part_id'],removed['code']),(part,'P-0001'))
        self.assertTrue(removed['deleted_at'])
        self.assertEqual(self.parts.mutate(ADMIN,'catalog-delete',payload),removed)
        self.assert_status(409,lambda:self.parts.mutate(ADMIN,'catalog-delete',body(part_id=part)))
        catalog = self.parts.catalog(ADMIN)
        self.assertEqual(catalog['items'],[])
        self.assertEqual(catalog['deleted_items'][0]['id'],part)
        self.assertEqual(self.parts.catalog(TECH)['deleted_items'],[])
        restore = body(part_id=part)
        self.assert_status(403,lambda:self.parts.mutate(TECH,'catalog-restore',restore))
        self.assertIsNone(self.parts.mutate(ADMIN,'catalog-restore',restore)['deleted_at'])
        self.assertEqual(self.parts.mutate(ADMIN,'catalog-delete',payload),removed)
        self.assertEqual(self.parts.catalog(ADMIN)['items'][0]['id'],part)
        with connect(self.db) as c:
            audit_rows = c.execute("SELECT action,before_json FROM audit WHERE action IN ('PARTS_CATALOG_DELETE','PARTS_CATALOG_RESTORE') AND entity_id=? ORDER BY seq",
                                   (part,)).fetchall()
            self.assertEqual([r['action'] for r in audit_rows],['PARTS_CATALOG_DELETE','PARTS_CATALOG_RESTORE'])
            self.assertEqual([json.loads(r['before_json'])['code'] for r in audit_rows],['P-0001','P-0001'])
            self.assertEqual(c.execute('PRAGMA foreign_key_check').fetchall(),[])

    def test_catalogue_delete_keeps_linked_position_and_history_but_blocks_new_use(self):
        part = self.item(cycle_months=6)
        position = self.position(part)
        self.parts.mutate(TECH,'replace',self.replacement(position))
        before = self.parts.detail(TECH,DID)
        self.parts.mutate(ADMIN,'catalog-delete',body(part_id=part))
        deleted = self.parts.catalog(ADMIN)['deleted_items'][0]
        self.assertEqual(deleted['applications'],[{'manufacturer':'Hãng giả lập','model':'Mẫu giả lập'}])
        after = self.parts.detail(TECH,DID)
        self.assertEqual(after['applicable_part_ids'],[])
        self.assertTrue(after['positions'][0]['catalog_deleted_at'])
        self.assertIsNone(after['positions'][0]['next_due_on'])
        self.assertEqual(after['history'],before['history'])
        self.assert_status(409,lambda:self.position(part,position='Khay mới'))
        self.assert_status(409,lambda:self.parts.mutate(TECH,'replace',self.replacement(position,expected_revision=1)))
        self.assert_status(409,lambda:self.preview(part))
        self.assert_status(409,lambda:self.parts.mutate(ADMIN,'catalog-application',self.application(part)))
        self.assert_status(409,lambda:self.parts.mutate(ADMIN,'catalog-cycle',
                           body(part_id=part,expected_cycle_months=6,cycle_months=9)))
        self.parts.mutate(ADMIN,'catalog-restore',body(part_id=part))
        restored = self.parts.detail(TECH,DID)
        self.assertEqual(restored['positions'],before['positions'])
        self.assertEqual(restored['history'],before['history'])
        self.assertEqual(restored['applicable_part_ids'],[part])
        with connect(self.db) as c:
            self.assertEqual(c.execute('PRAGMA foreign_key_check').fetchall(),[])

    def test_cascading_equipment_options_and_compatibility_at_write(self):
        other = 'PARTS-OTHER-MACHINE'
        with connect(self.db) as c:
            data = json.loads(c.execute('SELECT data_json FROM registry_devices WHERE device_id=?',(DID,)).fetchone()[0])
            data.update(manufacturer='Hãng khác',asset_code='00002-TEST',site='CS2',using_department_id='DEP-QA-CS2')
            c.execute('INSERT INTO registry_devices VALUES(?,NULL,?,1,?,?,?,?)',
                      (other,'qr-parts-other','CONFIRMED',js(data),'{}',now()))
        choices = self.parts.equipment_options
        self.assertEqual({item['label'] for item in choices(ADMIN,{})['options']},{'Hãng giả lập','Hãng khác'})
        self.assertEqual(choices(ADMIN,{'manufacturer':'HÃNG  GIẢ LẬP'})['options'],
                         [{'value':'mẫu giả lập','label':'Mẫu giả lập'}])
        self.assertEqual([item['value'] for item in choices(ADMIN,{'manufacturer':'Hãng giả lập',
                         'model':'Mẫu giả lập'})['options']],[DID])
        self.assertEqual(choices('SIM-BAO-CS1',{'manufacturer':'Hãng khác','model':'Mẫu giả lập'})['options'],[])
        self.assert_status(422,lambda:choices(ADMIN,{'model':'Mẫu giả lập'}))
        part = self.item(apply=False)
        self.assertEqual(self.parts.detail(TECH,DID)['applicable_part_ids'],[])
        self.assert_status(422,lambda:self.position(part))
        stale_choice = self.application(part,reference_device_id=other)
        self.assert_status(422,lambda:self.parts.mutate(ADMIN,'catalog-application',stale_choice))
        self.assert_status(403,lambda:self.parts.mutate(TECH,'catalog-application',self.application(part)))
        mismatched = self.item(apply=False,code='P-0002')
        self.parts.mutate(ADMIN,'catalog-application',
                          self.application(mismatched,reference_device_id=other,manufacturer='Hãng khác'))
        self.parts.mutate(ADMIN,'catalog-application',self.application(part))
        self.assertEqual(self.parts.detail(TECH,DID)['applicable_part_ids'],[part])
        self.assert_status(422,lambda:self.position(mismatched))
        self.assert_status(409,lambda:self.position(part,device_revision=2))
        saved = self.position(part)
        # A position recorded in the previous release stays readable without a catalog model mapping.
        with connect(self.db) as c:
            c.execute('DELETE FROM part_applications WHERE part_id=?',(part,))
        detail = self.parts.detail(TECH,DID)
        self.assertEqual(detail['positions'][0]['id'],saved)
        self.assertTrue(detail['positions'][0]['verified'])
        self.assertEqual(self.preview(part)['demand_total'],1)

    def test_replay_competing_edit_and_partial_replacement(self):
        part = self.item()
        left = self.position(part)
        right = self.position(part,'Khay phải')
        payload = self.replacement(left)
        first = self.parts.mutate(TECH,'replace',payload)
        self.assertEqual(first,self.parts.mutate(TECH,'replace',payload))
        self.assert_status(409,lambda:self.parts.mutate(TECH,'replace',self.replacement(left)))
        self.assert_status(409,lambda:self.parts.mutate(TECH,'replace',self.replacement(left,expected_revision=1)))
        detail = self.parts.detail(TECH,DID)
        by_id = {row['id']:row for row in detail['positions']}
        self.assertEqual(by_id[left]['next_due_on'],'2027-02-15')
        self.assertEqual(by_id[right]['next_due_on'],'2026-12-10')
        self.assertEqual(len(detail['history']),1)

    def test_concurrent_requests_have_one_commit(self):
        pos = self.position(self.item())
        def write(ref):
            try:
                return self.parts.mutate(TECH,'replace',self.replacement(pos,source_ref=ref))['revision']
            except Error as err:
                return err.status
        with ThreadPoolExecutor(max_workers=2) as workers:
            self.assertEqual(sorted(workers.map(write,['TEST-1','TEST-2'])),[1,409])

    def test_overdue_missing_stock_and_arrival_after_original_need(self):
        part = self.item()
        self.position(part)
        unknown = self.preview(part)
        self.assertEqual(unknown['demand_total'],1)
        self.assertEqual(unknown['rows'][0]['needs'][0]['original_due_on'],'2026-12-10')
        self.assertEqual(unknown['rows'][0]['need_on'],'2027-01-15')
        self.assertIsNone(unknown['rows'][0]['shortage'])
        stock = {'as_of':'2027-01-15','source_ref':'TEST-STOCK','available':0,'reserve':0,
                 'arrivals':[{'source_ref':'TEST-PO-1','ready_on':'2027-01-16','quantity':1}]}
        confirmed = self.preview(part,stock)
        self.assertEqual(confirmed['rows'][0]['shortage'],1)
        self.assertEqual(confirmed['rows'][0]['suggested_purchase'],0)
        stock['arrivals'].append(stock['arrivals'][0])
        self.assert_status(422,lambda:self.preview(part,stock))

    def test_draft_pack_carries_to_next_day_and_no_duplicate_order(self):
        dates = [(date(2027,2,1),[{}]*5),(date(2027,2,2),[{}]*3)]
        stock = {'available':0,'reserve':0,'arrivals':[]}
        rows = balance(dates,TODAY,stock,4,4,0)
        self.assertEqual([row['suggested_purchase'] for row in rows],[8,0])
        self.assertEqual([row['shortage'] for row in rows],[5,8])
        late_rows = balance(dates,date(2027,1,31),stock,4,4,0)
        self.assertEqual([row['suggested_purchase'] for row in late_rows],[8,0])
        self.assertTrue(late_rows[0]['late'])

    def test_device_scope_and_document_changed_after_snapshot(self):
        part = self.item()
        self.position(part)
        self.assert_status(403,lambda:self.parts.detail('SIM-BAO-CS2',DID))
        original = self.parts.fresh_actor
        def unlink(conn,actor,observed):
            with connect(self.db) as c:
                c.execute("DELETE FROM document_asset_links WHERE device_id=?",(DID,))
            return original(conn,actor,observed)
        with patch.object(self.parts,'fresh_actor',side_effect=unlink):
            self.assert_status(409,lambda:self.parts.detail(TECH,DID))
        detail = self.parts.detail(TECH,DID)
        self.assertFalse(detail['positions'][0]['verified'])
        self.assertNotIn('document_id',detail['positions'][0])
        self.assertEqual(self.preview(part)['demand_total'],0)

    def test_shared_evidence_requires_file_access_to_every_linked_device(self):
        self.position(self.item())
        other = 'QA-SECOND-DEVICE'
        with connect(self.db) as conn:
            device = json.loads(conn.execute('SELECT data_json FROM registry_devices WHERE device_id=?',(DID,)).fetchone()[0])
            linked = {**device,'site':'CS2','using_department_id':'DEP-QA-CS2'}
            conn.execute("INSERT INTO registry_devices VALUES(?,NULL,?,1,'CONFIRMED',?,'{}',?)",
                         (other,'qr-test-second-device',js(linked),now()))
            conn.execute("INSERT INTO document_asset_links VALUES('TEST-DOC',?,1,'{}')",(other,))
        allowed = self.parts.detail(ADMIN,DID)['positions'][0]
        self.assertEqual(allowed['document_id'],'TEST-DOC')

        with connect(self.db) as conn:
            conn.execute('UPDATE department_grants SET department_id=? WHERE actor_id=?',('DEP-QA-CS1',ADMIN))
            conn.execute("INSERT INTO department_grants VALUES('QA-SECOND-READ',?,?,?,?,NULL,0)",
                         (ADMIN,'DEP-QA-CS2',js(['read']),'2000-01-01T00:00:00+00:00'))
        restricted = self.parts.detail(ADMIN,DID)['positions'][0]
        self.assertTrue(restricted['verified'])
        self.assertEqual(restricted['next_due_on'],allowed['next_due_on'])
        self.assertNotIn('document_id',restricted)

        with connect(self.db) as conn:
            conn.execute("UPDATE department_grants SET revoked=1 WHERE id='QA-SECOND-READ'")
        self.assertNotIn('document_id',self.parts.detail(ADMIN,DID)['positions'][0])

    def test_shared_evidence_rechecks_linked_device_scope_after_snapshot(self):
        self.position(self.item())
        other = 'QA-SECOND-DEVICE'
        with connect(self.db) as conn:
            device = json.loads(conn.execute('SELECT data_json FROM registry_devices WHERE device_id=?',(DID,)).fetchone()[0])
            conn.execute("INSERT INTO registry_devices VALUES(?,NULL,?,1,'CONFIRMED',?,'{}',?)",
                         (other,'qr-test-second-device',js(device),now()))
            conn.execute("INSERT INTO document_asset_links VALUES('TEST-DOC',?,1,'{}')",(other,))
            conn.execute('UPDATE department_grants SET department_id=? WHERE actor_id=?',('DEP-QA-CS1',ADMIN))

        self.assertEqual(self.parts.detail(ADMIN,DID)['positions'][0]['document_id'],'TEST-DOC')
        original = self.parts.fresh_actor

        def move_linked_device(conn, actor, observed):
            with connect(self.db) as change:
                outside = {**device,'site':'CS2','using_department_id':'DEP-QA-CS2'}
                change.execute('UPDATE registry_devices SET data_json=? WHERE device_id=?',(js(outside),other))
            return original(conn,actor,observed)

        with patch.object(self.parts,'fresh_actor',side_effect=move_linked_device):
            self.assert_status(403,lambda:self.parts.detail(ADMIN,DID))
        self.assertNotIn('document_id',self.parts.detail(ADMIN,DID)['positions'][0])

    def test_lifecycle_blocks_demand_but_preserves_history(self):
        part = self.item()
        pos = self.position(part)
        self.parts.mutate(TECH,'replace',self.replacement(pos))
        reason = 'Kho chờ thanh lý'
        with patch.object(self.parts,'conditions',return_value={DID:reason}), patch('cmms.parts.operational_blocker',return_value=reason):
            self.assertEqual(self.preview(part)['demand_total'],0)
            self.assertEqual(len(self.parts.detail(TECH,DID)['history']),1)
            self.assert_status(409,lambda:self.parts.mutate(TECH,'replace',self.replacement(pos,expected_revision=1)))

    def test_preview_rechecks_revoked_facility_grant(self):
        part = self.item()
        self.position(part)
        original = self.parts.fresh_actor
        def revoke(conn,actor,observed):
            with connect(self.db) as c:
                c.execute('UPDATE department_grants SET revoked=1 WHERE actor_id=?',(ADMIN,))
            return original(conn,actor,observed)
        with patch.object(self.parts,'fresh_actor',side_effect=revoke):
            self.assert_status(403,lambda:self.preview(part))

    def test_preview_detects_device_edit_while_calculating(self):
        part = self.item()
        self.position(part)
        with connect(self.db) as conn:
            original, revision = conn.execute('SELECT data_json,revision FROM registry_devices WHERE device_id=?', (DID,)).fetchone()
        for journal in ('DELETE', 'WAL'):
            with self.subTest(journal=journal):
                with connect(self.db) as conn:
                    self.assertEqual(conn.execute('PRAGMA journal_mode=' + journal).fetchone()[0], journal.lower())
                    conn.execute('UPDATE registry_devices SET data_json=? WHERE device_id=?', (original, DID))

                def change_equipment(positions, end, today, **options):
                    with connect(self.db) as writer:
                        updated = {**json.loads(original), 'serial_number': 'QA-CHANGED'}
                        writer.execute('UPDATE registry_devices SET data_json=? WHERE device_id=?', (js(updated), DID))
                    return demand(positions, end, today, **options)

                with patch('cmms.parts.demand', side_effect=change_equipment):
                    self.assert_status(409, lambda: self.preview(part))
                self.assertEqual(self.preview(part)['pending'], 1)
                with connect(self.db) as conn:
                    self.assertEqual(conn.execute('SELECT revision FROM registry_devices WHERE device_id=?', (DID,)).fetchone()[0], revision)

    def test_missing_or_truncated_evidence_cannot_confirm_or_supply_a_preview(self):
        initialize_storage(self.db)
        storage = Storage(self.db,scanner=FixtureScanner(),root=self.db.parent/'parts-files')
        self.parts.r.storage = storage
        upload(self.parts.r,DID)
        storage.run_one()
        with connect(self.db) as c:
            doc,version,key = c.execute('''SELECT v.document_id,v.id,b.storage_key FROM document_versions v
                JOIN storage_attachments a ON a.version_id=v.id JOIN storage_blobs b ON b.id=a.blob_id''').fetchone()
        part = self.item()
        def confirm(position):
            return self.parts.mutate(TECH,'confirm',body(device_id=DID,part_id=part,position=position,
                expected_device_revision=1,cycle_months=1,installed_on='2026-11-10',
                evidence={'document_id':doc,'version_id':version,'source_location':'QA'}))
        confirm('QA A')
        before = self.preview(part)
        self.assertEqual(before['positions'],1)
        path = storage.path(key)
        original = path.read_bytes()
        def detach(positions, end, today, **options):
            path.unlink()
            return demand(positions,end,today,**options)
        with patch('cmms.parts.demand',side_effect=detach):
            self.assert_status(409,lambda:self.preview(part))
        self.assertEqual(self.preview(part)['pending'],1)
        self.assert_status(423,lambda:confirm('QA B'))
        path.write_bytes(original[:-1])
        self.assertEqual(self.preview(part)['positions'],0)
        path.write_bytes(original)
        self.assertEqual(self.preview(part),before)

    def test_preview_detects_file_availability_change_without_database_write(self):
        part = self.item()
        self.position(part)
        initialize_storage(self.db)
        self.parts.r.storage = Storage(self.db, scanner=FixtureScanner(), root=self.db.parent/'parts-files')
        available = True

        def make_file_unavailable(positions, end, today, **options):
            nonlocal available
            available = False
            return demand(positions, end, today, **options)

        with patch.object(self.parts,'document_ready',side_effect=lambda *args: available):
            self.assertEqual(self.preview(part)['demand_total'], 1)
            with patch('cmms.parts.demand', side_effect=make_file_unavailable):
                self.assert_status(409, lambda: self.preview(part))
            self.assertEqual(self.preview(part)['pending'], 1)

    def test_future_period_counts_stock_used_before_start_and_standalone_reserve(self):
        positions = [
            {'id':'P-1','device_id':DID,'device_code':'00001','position':'Khay trái','last_on':'2026-12-20',
             'cycle_months':1,'basis_revision':1,'revision':0},
            {'id':'P-2','device_id':DID,'device_code':'00001','position':'Khay phải','last_on':'2027-01-15',
             'cycle_months':1,'basis_revision':1,'revision':0},
        ]
        start,end = date(2027,2,1),date(2027,2,18)
        projected = demand(positions,end,TODAY)
        stock = {'available':1,'reserve':0,'arrivals':[]}
        rows = balance(projected,TODAY,stock,0,1,0,start=start)
        self.assertEqual([(r['need_on'],r['before_period'],r['shortage']) for r in rows],
                         [('2027-01-20',True,0),('2027-02-15',False,1)])
        reserve = balance([],TODAY,{**stock,'reserve':3},1,2,0,start=start)
        self.assertEqual((reserve[0]['quantity'],reserve[0]['shortage'],reserve[0]['suggested_purchase']),(0,2,2))

    def test_preview_trace_page_keeps_counts_and_order(self):
        positions = [{'id':f'P-{i}', 'device_id':DID, 'device_code':'00001', 'position':'Khay',
                      'last_on':('2026-11-15' if i % 2 else '2026-12-15'),
                      'cycle_months':1, 'basis_revision':1, 'revision':0} for i in range(200)]
        end = date(2027,3,15)
        full = dict(demand(positions,end,TODAY))
        for day, offset in ((TODAY,0), (TODAY,169), (end,25), (end,104)):
            with self.subTest(day=day, offset=offset):
                total, page = trace_demand(positions,end,TODAY,day,offset)
                self.assertEqual(total,len(full[day]))
                self.assertEqual(page,full[day][offset:offset+50])
        self.assertEqual(trace_demand(positions,end,TODAY,end+timedelta(days=1),0),(0,[]))

    def test_late_arrival_exposes_gap_even_when_it_avoids_purchase(self):
        stock = {'available':0,'reserve':0,'arrivals':[(TODAY+timedelta(days=1),2)]}
        row = balance([(TODAY,[{},{}])],TODAY,stock,4,1,0)[0]
        self.assertEqual((row['shortage'],row['suggested_purchase'],row['projected_gap_on_need']),(2,0,2))
        self.assertTrue(row['late'])

    def test_void_and_correction_keep_evidence_and_restore_prior_anchor(self):
        pos = self.position(self.item(),installed='2026-11-01')
        self.parts.mutate(TECH,'replace',self.replacement(pos,replaced_on='2026-12-01'))
        self.parts.mutate(TECH,'replace',self.replacement(pos,replaced_on='2027-01-10',
                          source_ref='TEST-WO-2 / dòng 1',expected_revision=1))
        correction = self.replacement(pos,replaced_on='2027-01-05',expected_revision=2,reason='Kiểm lại biên bản')
        result = self.parts.mutate(TECH,'correct',correction)
        self.assertEqual(result,self.parts.mutate(TECH,'correct',correction))
        self.assertEqual(self.parts.detail(TECH,DID)['positions'][0]['last_on'],'2027-01-05')
        self.assert_status(409,lambda:self.parts.mutate(TECH,'void',correction|{'request_key':'wrong'}))
        self.parts.mutate(TECH,'void',self.replacement(pos,expected_revision=3,reason='Bản ghi không có thay'))
        detail = self.parts.detail(TECH,DID)
        self.assertEqual(detail['positions'][0]['last_on'],'2026-12-01')
        self.assertEqual([r['action'] for r in detail['history']],['VOIDED','CORRECTED','REPLACED','REPLACED'])

    def test_new_document_version_requires_reconfirmation_without_resetting_date(self):
        part = self.item()
        pos = self.position(part)
        self.parts.mutate(TECH,'replace',self.replacement(pos))
        with connect(self.db) as c:
            c.execute("UPDATE asset_documents SET revision=2 WHERE id='TEST-DOC'")
            c.execute('''INSERT INTO document_versions
                SELECT 'TEST-VER-2',document_id,2,file_sha256,file_name,metadata_json,actor_id,uploaded_at
                FROM document_versions WHERE id='TEST-VER' ''')
        self.assertEqual(self.preview(part)['pending'],1)
        self.assertFalse(self.parts.detail(TECH,DID)['positions'][0]['verified'])
        self.parts.mutate(TECH,'reconfirm',body(device_id=DID,position_id=pos,expected_basis_revision=1,
            expected_device_revision=1,
            reason='Cập nhật tài liệu',cycle_months=2,
            evidence={'document_id':'TEST-DOC','version_id':'TEST-VER-2','source_location':'Mục 2'}))
        detail = self.parts.detail(TECH,DID)
        self.assertEqual((detail['positions'][0]['last_on'],detail['positions'][0]['next_due_on']),
                         ('2027-01-15','2027-03-15'))
        self.assertEqual(self.preview(part)['pending'],0)
        self.assert_status(409,lambda:self.parts.mutate(TECH,'replace',self.replacement(pos,expected_revision=1)))

    def test_read_without_file_permission_keeps_schedule_but_hides_file_identity(self):
        item = self.item()
        self.position(item)
        with connect(self.db) as c:
            for actor in (ADMIN,'SIM-BAO-CS1'):
                row = c.execute('SELECT permissions_json FROM department_grants WHERE actor_id=?',(actor,)).fetchone()
                permissions = set(json.loads(row[0])) - {'files_read'}
                c.execute('UPDATE department_grants SET permissions_json=? WHERE actor_id=?',(js(sorted(permissions)),actor))
        detail = self.parts.detail('SIM-BAO-CS1',DID)
        self.assertTrue(detail['positions'][0]['verified'])
        self.assertNotIn('document_id',detail['positions'][0])
        self.assertEqual(self.preview(item)['demand_total'],1)

    def test_repeated_schedules_preserve_order_for_trace_and_totals(self):
        positions = [
            {'id':f'POS-{number}','device_id':f'DEV-{number}','device_code':f'M-{number}',
             'position':'Khay','last_on':'2027-01-15','cycle_months':1+number%2,
             'basis_revision':1,'revision':1}
            for number in range(180)
        ]
        end = date(2027,5,15)
        complete = dict(demand(positions,end,TODAY))
        sparse = dict(demand(positions,end,TODAY,sampled=True))
        self.assertEqual(sparse.keys(),complete.keys())
        for day, needs in complete.items():
            self.assertEqual(len(sparse[day]),len(needs))
            self.assertEqual(sparse[day][:8],needs[:8])
        trace_on, offset = date(2027,3,15), 60
        self.assertEqual(trace_demand(positions,end,TODAY,trace_on,offset),
                         (len(complete[trace_on]),complete[trace_on][offset:offset+50]))

    def test_trace_rejects_previous_snapshot_after_replacement(self):
        item = self.item()
        pos = self.position(item)
        plan = self.preview(item)
        trace = {'trace_on':plan['rows'][0]['need_on'],'input_id':plan['input_id'],'trace_offset':0}
        payload = {'site':'CS1','part_id':item,'from_on':TODAY.isoformat(),'to_on':'2027-02-28',
                   'stock':None,'lead_days':3,'pack':1,'minimum':0,**trace}
        with patch('cmms.parts.balance',side_effect=AssertionError('Trace should not recalculate the purchase balance')):
            traced = self.parts.preview(ADMIN,payload)
        self.assertEqual(traced,{'trace':{'need_on':trace['trace_on'],'offset':0,'total':1,
                                         'needs':plan['rows'][0]['needs']}})
        self.assert_status(409,lambda:self.parts.preview(ADMIN,payload | {'input_id':'other'}))
        self.parts.mutate(TECH,'replace',self.replacement(pos))
        self.assert_status(409,lambda:self.parts.preview(ADMIN,payload | {'lead_days':3,'pack':1,'minimum':0}))

    def test_parts_writes_do_not_reconcile_repair_orders(self):
        with patch('cmms.repair_workflow.Workflow.reconcile') as reconcile:
            position = self.position(self.item())
            self.parts.mutate(TECH,'replace',self.replacement(position))
            reconcile.assert_not_called()

    def start_server(self):
        initialize_storage(self.db)
        storage = Storage(self.db,scanner=FixtureScanner(),root=self.db.parent/'parts-files')
        upload(Registry(self.db,storage), DID)
        storage.run_one()
        server = ThreadingHTTPServer(('127.0.0.1',0),make_handler(self.db,storage=storage))
        worker = threading.Thread(target=server.serve_forever,daemon=True)
        worker.start()
        self.addCleanup(server.server_close)
        self.addCleanup(worker.join,0.5)
        self.addCleanup(server.shutdown)
        return server

    def test_end_to_end_http_entry_points(self):
        server = self.start_server()
        client = HTTPConnection('127.0.0.1',server.server_port,timeout=8)
        self.addCleanup(client.close)
        cookie = csrf = ''
        def http(method, url, data=None, expected=200):
            nonlocal cookie,csrf
            headers = {'Cookie':cookie}
            if data is not None:
                headers.update({'X-CSRF-Token':csrf,'Content-Type':'application/json'})
            client.request(method,url,body=json.dumps(data) if data is not None else None,headers=headers)
            response = client.getresponse()
            raw = response.read()
            self.assertEqual(response.status,expected,raw[:800])
            if response.getheader('Set-Cookie'):
                cookie = response.getheader('Set-Cookie').split(';',1)[0]
            if 'application/json' in (response.getheader('Content-Type') or ''):
                result = json.loads(raw)
                csrf = result.get('csrf') or csrf
                return result
            return raw
        homepage=http('GET','/')
        self.assertNotIn(b'data-page="parts"',homepage)
        self.assertNotIn(b'<script src="/parts.js"></script>',homepage)
        self.assertIn(b"loadPageScript('parts.js')",http('GET','/app.js'))
        self.assertIn(b'function partsPage',http('GET','/parts.js'))
        self.assertTrue(http('GET','/api/bootstrap')['parts_enabled'])
        http('POST','/api/parts/preview',{},expected=401)
        http('POST','/api/session',{'actor_id':ADMIN})
        with patch.dict(os.environ,{'CMMS_PARTS_RELEASE_HOLD':'1'}):
            http('POST','/api/parts/preview',{},expected=409)
        created = http('POST','/api/parts/action/catalog',body(code='QA-HTTP',name='Test end to end',
                       kind='PHU_KIEN',unit='chiếc'))
        self.assertEqual(http('GET','/api/parts/equipment')['options'][0]['label'],'Hãng giả lập')
        http('POST','/api/parts/action/catalog-application',self.application(created['part_id']))
        today = date.fromisoformat(http('GET','/api/parts/catalog')['today'])
        http('POST','/api/session',{'actor_id':TECH})
        device = http('GET','/api/parts/device/'+DID)
        evidence = device['documents'][0]
        confirmed = http('POST','/api/parts/action/confirm',body(device_id=DID,part_id=created['part_id'],
                         position='QA',installed_on=(today-timedelta(days=45)).isoformat(),cycle_months=1,
                         expected_device_revision=device['device_revision'],
                         evidence={**evidence,'source_location':'Muc 1'}))
        http('POST','/api/parts/action/replace',self.replacement(confirmed['position_id'],replaced_on=today.isoformat()))
        self.assertEqual(http('GET','/api/parts/device/'+DID)['positions'][0]['next_due_on'],
                         calendar_due(today,1).isoformat())
        http('POST','/api/session',{'actor_id':ADMIN})
        result = http('POST','/api/parts/preview',{'site':'CS1','part_id':created['part_id'],'from_on':today.isoformat(),
                      'to_on':calendar_due(today,1).isoformat(),'lead_days':2,'pack':1,'minimum':0,
                      'stock':{'as_of':today.isoformat(),'source_ref':'QA-STOCK','available':0,'reserve':0,'arrivals':[]}})
        self.assertEqual([result['demand_total'],result['rows'][0]['suggested_purchase']],[1,1])
