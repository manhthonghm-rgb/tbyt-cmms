"""Integrated operational-context acceptance, invented records and authorities only.

All business transitions use authenticated public HTTP handlers. SQL is limited
 to fixture policy/identity/scope fault injection and independent assertions.
A fixture scanner validates storage wiring, not real malware-scanner readiness.
"""
import concurrent.futures
import http.client
import io
import json
import tempfile
import threading
import unittest
from unittest.mock import patch
from http.server import ThreadingHTTPServer
from pathlib import Path
from urllib.parse import quote

from PIL import Image
from app import ROOT, make_handler
from cmms.db import connect, js, verify_audit
from cmms.registry_schema import fingerprint
from tests.operational_fixtures import PASSWORD, IDS, body, build, policies, values

ROLES = {'accept':'dispatcher', 'start':'technician', 'finish':'technician',
         'check':'inspector', 'release':'releaser', 'handover':'reporter'}
EVIDENCE = b'QA STEP3 INVENTED EVIDENCE; NOT CLINICAL PROOF\n' * 80


class DepartmentE2EHTTPTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(prefix='CMMS_OP_FIXTURE_STEP3_')
        self.addCleanup(self.temp.cleanup)
        self.f = build(Path(self.temp.name), mock=True)
        policies(self.f)
        self.did, self.aid = self.f['device_id'], self.f['asset_id']
        self.server = ThreadingHTTPServer(('127.0.0.1', 0), make_handler(self.f['db'], ROOT, self.f['storage']))
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.thread.start()
        self.addCleanup(self.close)
        self.sessions = {}
        self.evidence = []

    def close(self):
        self.server.shutdown(); self.server.server_close(); self.thread.join(2)

    def request(self, path, data=None, role='reporter', headers=None):
        headers = dict(headers or {})
        if role:
            if role not in self.sessions:
                status, raw, response = self.request('/api/bootstrap', role=None)
                self.assertEqual(status, 200)
                cookie, csrf = response['Set-Cookie'].split(';')[0], json.loads(raw)['csrf']
                status, raw, response = self.request('/api/session', {'username':'qa-'+role, 'password':PASSWORD}, role=None,
                    headers={'Cookie':cookie, 'X-CSRF-Token':csrf})
                self.assertEqual(status, 200, raw)
                self.sessions[role] = response['Set-Cookie'].split(';')[0], json.loads(raw)['csrf']
            headers['Cookie'], headers['X-CSRF-Token'] = self.sessions[role]
        if data is not None and not isinstance(data, bytes):
            data = json.dumps(data).encode(); headers['Content-Type'] = 'application/json'
        conn = http.client.HTTPConnection('127.0.0.1', self.server.server_port, timeout=15)
        conn.request('POST' if data is not None else 'GET', path, data, headers)
        response = conn.getresponse()
        result = response.status, response.read(), dict(response.getheaders())
        conn.close()
        return result

    def call(self, path, data=None, role='reporter', status=200, headers=None):
        actual, raw, _ = self.request(path, data, role, headers)
        self.assertEqual(actual, status, (path, raw))
        return json.loads(raw)

    def department(self):
        return self.call('/api/department/device/'+self.did)

    def dp(self, **extra):
        return body(device_id=self.did, expected_version=self.department()['version'], **extra)

    def report(self, **extra):
        return self.call('/api/department/action/report', self.dp(description='QA STEP3 invented fault', **extra))['request_id']

    def repair(self, rid, role='dispatcher'):
        return self.call('/api/asset/'+self.aid+'?request_id='+rid, role=role)

    def prepare(self, rid, action):
        role = ROLES[action]
        detail = self.repair(rid, role)
        option = next(o for o in detail['actions'] if o['action']==action)
        fields = values(action)
        old = self.call('/api/repair/draft?action='+action+'&entity_id='+option['entity_id'], role=role)
        draft = self.call('/api/repair/draft', body(action=action, entity_id=option['entity_id'],
            expected_revision=old['revision'] if old else 0, fields=fields), role=role)
        links = []
        if action in ('finish', 'check'):
            context = {k:draft[k] for k in ('device_id','request_id','wo_id','stage','event_seq')}
            row = self.call('/api/registry/device/'+self.did, role=role)
            meta = body(file_name='qa-step3-'+action+'.txt', title='QA STEP3 ONLY', classification='DOCUMENT',
                metadata={'source_ref':'HYPOTHETICAL TEST ONLY'}, repair_context=context,
                devices=[{'device_id':self.did, 'expected_revision':row['revision']}])
            upload = self.call('/api/registry/upload-stream', EVIDENCE, role=role, status=202,
                headers={'Content-Type':'application/octet-stream', 'X-Attachment-Metadata':quote(json.dumps(meta))})
            self.f['storage'].drain()
            links = [upload['repair_link_id']]
            self.evidence.append(upload)
        return body(entity_id=option['entity_id'], revision=option['revision'], draft_id=draft['id'],
                    draft_revision=draft['revision'], evidence_links=links, **fields)

    def step(self, rid, action, replay=True):
        payload = self.prepare(rid, action)
        result = self.call('/api/action/'+action, payload, role=ROLES[action])
        if replay:
            self.assertEqual(result, self.call('/api/action/'+action, payload, role=ROLES[action]))
        return result

    def flow(self, rid, actions=('accept','start','finish','check','release','handover')):
        for action in actions:
            result = self.step(rid, action)
        return result

    def assert_views(self, rid, status):
        department = self.department()
        listing = self.call('/api/department/devices')
        exported = self.call('/api/department/export')
        for row in (department, next(r for r in listing['rows'] if r['device_id']==self.did),
                    next(r for r in exported['rows'] if r['device_id']==self.did)):
            request = next(r for r in row['requests'] if r['id']==rid)
            self.assertEqual(request['asset_id'], self.aid)
            self.assertEqual(request['status'], status)
        repair = self.repair(rid, 'reporter')
        book = self.call('/api/logbook/device/'+self.did)
        self.assertEqual(book['flow']['orders'], repair['orders'])
        self.assertEqual(book['repair_events'], repair['repair_events'])
        for event in repair['repair_events']:
            self.assertEqual(event['context']['device_id'], self.did)
        self.assertIn(rid, {e['context']['request_id'] for e in repair['repair_events']})
        return book

    def test_full_department_f01_f02_wo_release_handover_closure_and_evidence(self):
        initial = self.call('/api/registry/device/'+self.did)
        book_before = self.call('/api/logbook/device/'+self.did)
        code, png, _ = self.request('/api/logbook/qr/'+self.did)
        self.assertEqual(code, 200)
        import zxingcpp
        decoded = zxingcpp.read_barcode(Image.open(io.BytesIO(png)))
        self.assertEqual(decoded.text, book_before['qr_url'])
        self.assertEqual(self.call('/api/registry/lookup/'+initial['qr_token'])['device_id'], self.did)
        self.assertEqual(self.request('/so-ly-lich/'+self.did)[0], 200)
        rid = self.report()
        self.assert_views(rid, 'MOI_BAO')
        f01 = self.call('/api/repair/form/'+rid+'?format=json')
        self.assertEqual(f01['request_id'], rid)
        accepted = self.step(rid, 'accept')
        detail = self.repair(rid)
        self.assertEqual(detail['orders'][0]['status'], 'DA_GIAO')
        self.assertFalse(detail['orders'][0]['started_at'])
        self.assertEqual(detail['orders'][0]['assigned_to'], IDS['technician'])
        self.assertEqual(len(detail['inspections']), 1)
        self.assertEqual(detail['inspections'][0]['purpose'], 'BAN_DAU')
        self.assert_views(rid, 'DANG_XU_LY')
        self.step(rid, 'start'); self.step(rid, 'finish')
        self.assertEqual(self.repair(rid)['releases'], [])
        self.call('/api/department/action/custody', self.dp(request_id=rid, description='QA custody only'))
        self.assertEqual(self.repair(rid)['releases'], [])
        self.assertEqual(self.repair(rid)['handovers'], [])
        self.assertFalse(self.department()['can_normal'])
        self.call('/api/department/action/normal', self.dp(), status=409)
        self.step(rid, 'check')
        self.assertEqual(self.repair(rid)['releases'], [])
        self.assertEqual(self.repair(rid)['orders'][0]['status'], 'CHO_DUYET')
        self.step(rid, 'release')
        self.assertEqual(self.repair(rid)['asset']['sim_state'], 'CHO_NHAN')
        self.assertFalse(self.department()['can_normal'])
        self.assertEqual(self.step(rid, 'handover')['status'], 'DONG')
        book = self.assert_views(rid, 'DONG')
        detail = self.repair(rid)
        self.assertEqual(detail['asset']['sim_state'], 'DUOC_SU_DUNG')
        self.assertEqual(len(detail['orders']), 1)
        self.assertEqual(len(detail['releases']), 1)
        self.assertEqual(len(detail['handovers']), 1)
        self.assertEqual(detail['releases'][0]['decision'], 'CHO_PHEP')
        post = next(i for i in detail['inspections'] if i['purpose']=='SAU_SUA')
        self.assertEqual(detail['releases'][0]['inspection_id'], post['id'])
        self.assertEqual(detail['handovers'][0]['release_id'], detail['releases'][0]['id'])
        self.assertEqual(book['qr_url'], book_before['qr_url'])
        self.assertEqual(self.call('/api/registry/device/'+self.did)['qr_token'], initial['qr_token'])
        evidence_ids = {f['version']['id'] for e in book['repair_events'] for f in e['attachments']}
        self.assertEqual(evidence_ids, {e['version_id'] for e in self.evidence})
        for uploaded in self.evidence:
            status, raw, _ = self.request('/api/registry/file/'+uploaded['version_id'])
            self.assertEqual(status, 200); self.assertEqual(raw, EVIDENCE)
        for form in detail['forms']:
            exported = self.call('/api/repair/form/'+form['id']+'?format=json')
            self.assertEqual(exported['request_id'], rid)
        self.assertEqual(self.department()['group'], 'normal')
        self.assertEqual(self.department()['observation']['kind'], 'handover')
        self.call('/api/department/action/normal', self.dp())
        self.assertEqual(self.department()['group'], 'normal')
        with connect(self.f['db']) as c:
            self.assertTrue(verify_audit(c)['valid'])
            self.assertEqual(c.execute('PRAGMA foreign_key_check').fetchall(), [])
            self.assertEqual(c.execute('SELECT count(*) FROM requests').fetchone()[0], 1)
            self.assertEqual(c.execute('SELECT count(*) FROM registry_devices').fetchone()[0], 1)

    def test_two_open_reports_closing_one_does_not_release_device_or_mark_normal(self):
        a = self.report()
        pending = self.call('/api/department/action/report', self.dp(
            description='QA distinct second fault', intake='fault'))
        self.assertFalse(pending.get('request_id'))
        self.assertEqual([r['id'] for r in self.department()['requests']], [a])
        classified = self.call('/api/department/action/classify_fault', self.dp(
            event_id=pending['event_id'], separate=True, reason='QA confirmed independent fault'), role='dispatcher')
        b = classified['request_id']
        self.assertNotEqual(a, b)
        self.flow(a)
        self.assert_views(a, 'DONG'); self.assert_views(b, 'MOI_BAO')
        self.assertEqual(self.repair(a)['asset']['sim_state'], 'DUNG_SU_DUNG')
        self.assertFalse(self.department()['can_normal'])
        self.assertEqual(self.department()['group'], 'problem')
        self.call('/api/department/action/normal', self.dp(), status=409)
        self.flow(b)
        self.assertEqual(self.repair(b)['asset']['sim_state'], 'DUOC_SU_DUNG')
        self.assert_views(b, 'DONG')
        self.call('/api/department/action/normal', self.dp())
        with connect(self.f['db']) as c:
            self.assertEqual(c.execute('SELECT count(*) FROM work_orders WHERE status="DONG"').fetchone()[0], 2)

    def test_draft_pending_resolution_preserves_report_identity_then_full_flow(self):
        data = {'device_name':'QA STEP3 DRAFT', 'site':'QA-SITE', 'using_department_id':'QA-DEP',
                'asset_code':'QA-DRAFT', 'bhxh_code':'QA-DRAFT-BHXH', 'asset_code_verified':True,
                'bhxh_code_verified':True, 'verification_ref':'QA ONLY', 'device_quantity':1, 'source_ref':'QA ONLY'}
        self.did = self.call('/api/registry/save', body(data=data, reason='QA ONLY'), role='admin')['device_id']
        before = self.call('/api/registry/device/'+self.did)
        rid = self.report()
        request = self.department()['requests'][0]
        self.assertEqual(request['id'], rid); self.assertTrue(request['pending_reconciliation'])
        self.assertIsNone(request['asset_id'])
        with connect(self.f['db']) as c:
            event = tuple(c.execute('SELECT * FROM department_events WHERE request_id=?', (rid,)).fetchone())
        self.call('/api/action/accept', body(entity_id=rid, revision=1), role='dispatcher', status=409)
        self.call('/api/department/action/resolve', self.dp(request_id=rid, reason='QA ONLY'), role='dispatcher', status=409)
        row = self.call('/api/registry/device/'+self.did, role='admin')
        self.call('/api/registry/confirm', body(device_id=self.did, expected_revision=row['revision'],
            expected_hash=fingerprint(row['data']), reason='QA SOURCE CONFIRM ONLY'), role='admin')
        self.assertTrue(self.department()['requests'][0]['pending_reconciliation'])
        self.assertEqual(self.department()['requests'][0]['id'], rid)
        payload = self.dp(request_id=rid, reason='QA explicit resolution')
        resolved = self.call('/api/department/action/resolve', payload, role='dispatcher')
        self.assertEqual(resolved, self.call('/api/department/action/resolve', payload, role='dispatcher'))
        request = self.department()['requests'][0]
        self.aid = request['asset_id']
        self.assertFalse(request['pending_reconciliation'])
        self.assertEqual(request['id'], rid)
        self.assertEqual(self.call('/api/registry/device/'+self.did)['qr_token'], before['qr_token'])
        self.assertEqual(self.repair(rid)['orders'], [])
        self.flow(rid)
        self.assert_views(rid, 'DONG')
        with connect(self.f['db']) as c:
            self.assertEqual(tuple(c.execute('SELECT * FROM department_events WHERE id=?', (event[0],)).fetchone()), event)
            self.assertEqual(c.execute('SELECT count(*) FROM requests WHERE id=?', (rid,)).fetchone()[0], 1)
            self.assertEqual(c.execute('SELECT count(*) FROM repair_forms WHERE request_id=? AND stage="report"', (rid,)).fetchone()[0], 1)

    def test_same_person_different_accounts_cannot_inspect_or_authorize_release(self):
        rid = self.report(); self.flow(rid, ('accept','start','finish'))
        payload = self.prepare(rid, 'check')
        with connect(self.f['db']) as c:
            c.execute('UPDATE actor_identities SET person_id=? WHERE actor_id=?', ('QA-PERSON-technician', IDS['inspector']))
        self.call('/api/action/check', payload, role='inspector', status=403)
        self.assertEqual(len(self.repair(rid)['inspections']), 1)
        with connect(self.f['db']) as c:
            c.execute('UPDATE actor_identities SET person_id=? WHERE actor_id=?', ('QA-PERSON-inspector', IDS['inspector']))
        self.call('/api/action/check', payload, role='inspector')
        payload = self.prepare(rid, 'release')
        for person in ('QA-PERSON-technician', 'QA-PERSON-inspector'):
            with connect(self.f['db']) as c:
                c.execute('UPDATE actor_identities SET person_id=? WHERE actor_id=?', (person, IDS['releaser']))
            self.call('/api/action/release', payload, role='releaser', status=403)
            self.assertEqual(self.repair(rid)['releases'], [])
        with connect(self.f['db']) as c:
            c.execute('UPDATE actor_identities SET person_id=? WHERE actor_id=?', ('QA-PERSON-releaser', IDS['releaser']))
        self.call('/api/action/release', payload, role='releaser')
        self.step(rid, 'handover')

    def test_concurrent_replay_stale_version_changed_payload_and_department_scope(self):
        stale = self.dp()
        self.call('/api/department/action/normal', self.dp())
        self.assertTrue(self.department()['can_normal'])
        events = len(self.department()['events'])
        self.call('/api/department/action/normal', stale, status=409)
        self.assertEqual(len(self.department()['events']), events)
        payload = self.dp(description='QA concurrent report')
        self.call('/api/bootstrap')  # Establish the shared session before threads.
        with concurrent.futures.ThreadPoolExecutor(max_workers=2) as pool:
            replies = list(pool.map(lambda _:self.request('/api/department/action/report', payload), range(2)))
        self.assertEqual([r[0] for r in replies], [200,200])
        self.assertEqual(json.loads(replies[0][1]), json.loads(replies[1][1]))
        rid = json.loads(replies[0][1])['request_id']
        self.call('/api/department/action/report', {**payload, 'description':'changed'}, status=409)
        self.call('/api/department/action/normal', {**payload, 'request_key':'QA-STALE'}, status=409)
        self.assertEqual(len(self.department()['requests']), 1)
        accepted = self.prepare(rid, 'accept')
        self.call('/api/action/accept', accepted, role='dispatcher')
        self.call('/api/action/accept', {**accepted, 'request_key':'QA-STALE-ACCEPT'}, role='dispatcher', status=409)
        token = self.call('/api/registry/device/'+self.did)['qr_token']
        with connect(self.f['db']) as c:
            c.execute('UPDATE department_grants SET department_id=? WHERE actor_id=?', ('QA-OTHER', IDS['reporter']))
        for path in ('/api/department/device/'+self.did, '/api/registry/device/'+self.did,
                     '/api/registry/lookup/'+token, '/api/logbook/device/'+self.did, '/api/repair/form/'+rid):
            self.call(path, status=403)
        self.call('/api/department/action/report', payload, status=403)
        self.assertEqual(self.call('/api/department/devices')['rows'], [])
        self.assertEqual(self.call('/api/department/export')['rows'], [])

    def snapshot(self):
        with connect(self.f['db']) as c:
            return {r[0]: [tuple(row) for row in c.execute('SELECT * FROM "'+r[0]+'"')]
                    for r in c.execute("SELECT name FROM sqlite_master WHERE type='table' AND name NOT LIKE 'sqlite_%' AND name NOT IN ('auth_sessions','auth_attempts')")}

    def invalid_department_policies(self):
        with connect(self.f['db']) as c:
            original = json.loads(c.execute("SELECT value FROM registry_meta WHERE key='department_policy'").fetchone()[0])
        return original, {
            'withdrawn':js({**original,'approved':False}),
            'source_missing':js({**original,'source_ref':None}),
            'wrong_mode':js({**original,'mode':'SYNTHETIC'}),
            'malformed':'{', 'null':'null', 'array':'[]',
            'invalid_timezone':js({**original,'timezone':'not/a/timezone'}),
            'restore_review':js(original),
        }

    def set_test_policy(self, raw, restored=False):
        with connect(self.f['db']) as c:
            c.execute("DELETE FROM registry_meta WHERE key IN ('department_policy','restore_reconciliation')")
            if raw is not None:
                c.execute("INSERT INTO registry_meta VALUES('department_policy',?)", (raw,))
            if restored:
                c.execute("INSERT INTO registry_meta VALUES('restore_reconciliation',?)", (js({'policies':{'department_policy':'QA source review required'}}),))

    def test_department_policy_invalidity_blocks_draft_accept_and_replay_without_writes(self):
        rid = self.report()
        draft_payload = body(action='accept', entity_id=rid, expected_revision=0, fields=values('accept'))
        draft = self.call('/api/repair/draft', draft_payload, role='dispatcher')
        payload = body(entity_id=rid, revision=self.repair(rid)['requests'][0]['revision'],
                       draft_id=draft['id'], draft_revision=draft['revision'], **values('accept'))
        original, variants = self.invalid_department_policies()
        for name, raw in variants.items():
            with self.subTest(stage='before_accept', policy=name):
                self.set_test_policy(raw, name=='restore_review')
                self.assertFalse(self.department()['policy_ready'])
                before = self.snapshot()
                self.call('/api/repair/draft?action=accept&entity_id='+rid, role='dispatcher', status=409)
                self.call('/api/repair/draft', draft_payload, role='dispatcher', status=409)
                self.call('/api/repair/draft', {**draft_payload,'request_key':'QA-FRESH-'+name,'expected_revision':draft['revision']}, role='dispatcher', status=409)
                self.call('/api/action/accept', payload, role='dispatcher', status=409)
                self.assertEqual(self.snapshot(), before)
        self.set_test_policy(js(original))
        self.call('/api/action/accept', payload, role='dispatcher')
        for name, raw in variants.items():
            with self.subTest(stage='accepted_replay', policy=name):
                self.set_test_policy(raw, name=='restore_review')
                before = self.snapshot()
                self.call('/api/action/accept', payload, role='dispatcher', status=409)
                self.call('/api/repair/draft', draft_payload, role='dispatcher', status=409)
                self.assertEqual(self.snapshot(), before)
        self.set_test_policy(js(original))
        self.assertEqual(len(self.repair(rid)['orders']), 1)

    def test_department_feedback_new_request_retains_policy_gate(self):
        rid = self.report(); self.flow(rid)
        feedback = self.call('/api/department/action/feedback', self.dp(request_id=rid, description='QA fault persists'))
        new_rid = feedback['request_id']
        self.assertNotEqual(new_rid, rid)
        original, _ = self.invalid_department_policies()
        self.set_test_policy(js({**original,'approved':False}))
        before = self.snapshot()
        self.call('/api/repair/draft', body(action='accept',entity_id=new_rid,expected_revision=0,fields=values('accept')),role='dispatcher',status=409)
        self.call('/api/action/accept', body(entity_id=new_rid,revision=1,**values('accept')),role='dispatcher',status=409)
        self.assertEqual(self.snapshot(), before)

    def test_legacy_repair_report_does_not_acquire_new_department_policy_requirement(self):
        # Existing raw ordinary_report_approval=false restriction remains; no new
        # department-source validity requirement for a direct repair-module F01.
        with connect(self.f['db']) as c:
            revision = c.execute('SELECT revision FROM assets WHERE id=?', (self.aid,)).fetchone()[0]
        result = self.call('/api/action/report', body(entity_id=self.aid, revision=revision, **values('report')))
        rid = result['id']
        # Supplementary feedback is not the source of this direct-repair F01.
        feedback = self.call('/api/department/action/feedback', self.dp(request_id=rid,description='QA same-request feedback'))
        self.assertEqual(feedback['request_id'], rid)
        original, _ = self.invalid_department_policies()
        self.set_test_policy(js({**original,'approved':False}))
        self.step(rid, 'accept')
        self.assertEqual(len(self.repair(rid)['orders']), 1)
        with connect(self.f['db']) as c:
            events = c.execute('SELECT kind,payload_json FROM department_events WHERE request_id=?',(rid,)).fetchall()
            self.assertEqual(len(events), 1)
            self.assertEqual(events[0]['kind'], 'feedback')
            self.assertNotIn('related_request_id', json.loads(events[0]['payload_json']))

    def test_approval_required_policy_records_report_but_does_not_invent_approval_workflow(self):
        with connect(self.f['db']) as c:
            policy = json.loads(c.execute("SELECT value FROM registry_meta WHERE key='department_policy'").fetchone()[0])
            policy['ordinary_report_approval'] = True
            c.execute("UPDATE registry_meta SET value=? WHERE key='department_policy'", (js(policy),))
        with patch('cmms.department.DIRECT_OBSERVATION_MODEL','QA-HISTORICAL-MODEL'):
            rid = self.report()
        self.call('/api/repair/draft', body(action='accept', entity_id=rid, expected_revision=0, fields=values('accept')),
                  role='dispatcher', status=409)
        self.call('/api/action/accept', body(entity_id=rid, revision=1, **values('accept')), role='dispatcher', status=409)
        self.assertEqual(self.repair(rid)['orders'], [])
        self.assertFalse(self.department()['can_normal'])
        with connect(self.f['db']) as c:
            current = json.loads(c.execute("SELECT value FROM registry_meta WHERE key='department_policy'").fetchone()[0])
            self.assertIs(current['ordinary_report_approval'], True)
            self.assertEqual(c.execute('SELECT count(*) FROM releases').fetchone()[0], 0)

    def test_new_ordinary_report_is_direct_despite_saved_old_approval_flag(self):
        with connect(self.f['db']) as c:
            policy=json.loads(c.execute("SELECT value FROM registry_meta WHERE key='department_policy'").fetchone()[0])
            policy['ordinary_report_approval']=True
            c.execute("UPDATE registry_meta SET value=? WHERE key='department_policy'",(js(policy),))
        rid=self.report();self.step(rid,'accept')
        self.assertEqual(len(self.repair(rid)['orders']),1)
        self.assertFalse(self.department()['can_normal'])
        with connect(self.f['db']) as c:
            self.assertEqual(json.loads(c.execute("SELECT value FROM registry_meta WHERE key='department_policy'").fetchone()[0]),policy)
            self.assertEqual(c.execute('SELECT count(*) FROM releases').fetchone()[0],0)
            self.assertTrue(verify_audit(c)['valid'])


if __name__ == '__main__':
    unittest.main()
