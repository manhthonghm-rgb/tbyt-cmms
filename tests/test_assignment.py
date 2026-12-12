"""Synthetic acceptance of primary routing, team work and independent release."""
import json
import tempfile
import unittest
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
from pathlib import Path

from cmms.assignment import Assignment, ROSTER, can_work, config, initialize, route, task
from cmms.auth import permissions_for
from cmms.db import connect, js, now, verify_audit
from cmms.department import Department
from cmms.repair_workflow import Workflow
from cmms.service import Error
from tests.operational_fixtures import IDS, body, build, policies, step, values


class AssignmentTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(prefix='CMMS_OP_FIXTURE_')
        self.f = build(Path(self.tmp.name), mock=True)
        policies(self.f)
        self.db = self.f['db'];initialize(self.db)
        self.a = Assignment(self.f['registry'])
        self.members = {m['key']: IDS['technician'] if i == 0 else 'QA-TEAM-' + str(i) for i, m in enumerate(ROSTER['members'])}
        self.deps = {code: 'QA-DEP' if code == 'UNIT01' else 'QA-D-' + str(i) for i, code in enumerate(code for m in ROSTER['members'] for code, _ in m['departments'])}
        with connect(self.db) as c:
            encoded = c.execute('SELECT password_hash FROM auth_users LIMIT 1').fetchone()[0]
            for i, m in enumerate(ROSTER['members']):
                aid=self.members[m['key']]
                if i:
                    c.execute('INSERT INTO actors VALUES(?,?,?,?,?,1,0)', (aid, m['name'], 'technician', None, None))
                    c.execute('INSERT INTO auth_users VALUES(?,?,?,1,NULL,1)', (aid, 'qa-team-' + str(i), encoded))
                    c.execute('INSERT INTO actor_identities VALUES(?,?,1)', (aid, 'QA-PERSON-TEAM-' + str(i)))
                c.execute('INSERT INTO department_grants VALUES(?,?,?,?,?,?,0)', ('QA-TEAM-GRANT-' + str(i), aid, '*', js(permissions_for('technician')), now(), None))
                c.execute('INSERT INTO auth_grant_details VALUES(?,?,?,?)', ('QA-TEAM-GRANT-' + str(i), 'technician', 'QA-SITE', 'QA ONLY'))
            for code, did in self.deps.items():
                if did != 'QA-DEP':
                    c.execute('INSERT INTO catalog_records VALUES(?,?,?,?,?,?,1,1)', (did, 'department', code, 'QA ONLY ' + code, None, js({'name': code})))
        self.a.save_settings(self.f['admin'], body(revision=0, enabled=True, members=self.members, departments=self.deps, reason='QA fixture only'))

    def tearDown(self):
        self.tmp.cleanup()

    def report(self):
        return step(self.f, 'report')['id']

    def row(self, rid):
        with connect(self.db) as c:return task(c, rid)

    def act(self, rid, action, aid=None, **extra):
        return self.a.mutate(aid or IDS['technician'], action, body(request_id=rid, revision=self.row(rid)['revision'], **extra))

    def test_roster_preserves_8_people_38_unique_departments(self):
        self.assertEqual(len(ROSTER['members']), 8)
        self.assertEqual(len(self.deps), 38)
        self.assertEqual([sum(len(m['departments']) for m in ROSTER['members'] if m['group']==g) for g in '1234'], [10,12,12,4])
        self.assertIn(['UNIT04','Khoa mẫu 04'],next(m['departments'] for m in ROSTER['members'] if m['key']=='tech_01'))
        self.assertEqual(next(m['name'] for m in ROSTER['members'] if m['key']=='tech_08'), 'Kỹ thuật viên mẫu 08')

    def test_all_38_departments_route_to_exact_primary(self):
        with connect(self.db) as c:
            c.execute('BEGIN IMMEDIATE')
            for member in ROSTER['members']:
                for code, _ in member['departments']:
                    rid='QA-REQ-'+code
                    c.execute('INSERT INTO requests(id,status,reporter_id,unit_label,symptom,impact,created_at) VALUES(?,?,?,?,?,?,?)', (rid,'CHO_XAC_DINH',IDS['reporter'],self.deps[code],'QA','QA',now()))
                    route(c,self.f['service'],rid,IDS['reporter'],self.deps[code])
                    row=task(c,rid)
                    self.assertEqual(row['lead_id'],self.members[member['key']])
                    self.assertEqual(row['group_id'],member['group'])
                    self.assertIsNone(row['acknowledged_at'])

    def test_report_assigns_before_technical_acceptance(self):
        rid=self.report();row=self.row(rid)
        self.assertEqual(row['lead_id'],IDS['technician'])
        self.assertIsNone(row['exception'])
        with connect(self.db) as c:self.assertFalse(c.execute('SELECT 1 FROM work_orders').fetchone())
        card=self.a.list(IDS['technician'])['rows'][0]
        self.assertEqual(card['request_id'],rid)
        self.assertEqual(card['device_name'],'QA TEMP DEVICE')
        self.assertEqual(card['department_name'],'QA TEMP DEPARTMENT')

    def test_department_report_is_also_routed_once(self):
        dep=Department(self.f['registry'])
        detail=dep.detail(IDS['reporter'],self.f['device_id'])
        payload=body(device_id=self.f['device_id'], expected_version=detail['version'],description='QA department problem')
        first=dep.mutate(IDS['reporter'],'report',payload)
        second=dep.mutate(IDS['reporter'],'report',payload)
        self.assertEqual(first,second)
        self.assertEqual(self.row(first['request_id'])['lead_id'],IDS['technician'])
        with connect(self.db) as c:self.assertEqual(c.execute('SELECT COUNT(*) FROM assignment_tasks').fetchone()[0],1)

    def test_ack_is_separate_from_start_and_replay_is_idempotent(self):
        rid=self.report();p=body(request_id=rid,revision=1)
        first=self.a.mutate(IDS['technician'],'ack',p)
        self.assertEqual(first,self.a.mutate(IDS['technician'],'ack',p))
        self.assertIsNotNone(first['acknowledged_at'])
        with connect(self.db) as c:self.assertFalse(c.execute('SELECT 1 FROM work_orders').fetchone())

    def test_peer_ack_requires_reason_and_keeps_primary(self):
        rid=self.report();peer=self.members['tech_02']
        with self.assertRaises(Error):self.act(rid,'ack',peer)
        row=self.act(rid,'ack',peer,reason='QA phối hợp')
        self.assertEqual(row['lead_id'],IDS['technician'])
        self.assertEqual(row['acknowledged_by'],peer)

    def test_cross_group_requires_directive(self):
        rid=self.report();other=self.members['tech_04']
        with self.assertRaises(Error):self.act(rid,'ack',other,reason='QA')
        self.assertEqual(self.a.list(other)['rows'],[])
        self.act(rid,'support',IDS['dispatcher'],target_id=other,reason='QA leadership directive')
        row=self.act(rid,'ack',other,reason='QA supporting')
        self.assertEqual(row['acknowledged_by'],other)

    def test_peer_can_record_and_start_existing_work_order(self):
        rid=self.report();self.act(rid,'ack')
        accepted=step(self.f,'accept',actor_id=IDS['technician'])
        peer=self.members['tech_02']
        started=step(self.f,'start',actor_id=peer)
        self.assertEqual(started['id'],accepted['id'])
        self.act(rid,'update',peer,kind='work',content='QA diagnosis',next_action='QA next check')
        with connect(self.db) as c:
            wo=dict(c.execute('SELECT * FROM work_orders').fetchone())
            self.assertEqual(wo['assigned_to'],IDS['technician'])
            self.assertIn(peer,Workflow(self.f['service']).participants(c,wo))
            self.assertTrue(verify_audit(c)['valid'])

    def test_ack_required_before_accept_and_peer_work(self):
        rid=self.report()
        with self.assertRaises(Error):step(self.f,'accept')
        with self.assertRaises(Error):self.act(rid,'update',kind='work',content='QA',next_action='QA')

    def test_handoff_updates_existing_wo_and_requires_recipient_ack(self):
        rid=self.report();self.act(rid,'ack');step(self.f,'accept',actor_id=IDS['technician'])
        peer=self.members['tech_02']
        handed=self.act(rid,'handoff',target_id=peer,reason='QA leave')
        self.assertIsNone(handed['acknowledged_at'])
        with connect(self.db) as c:self.assertEqual(c.execute('SELECT assigned_to FROM work_orders').fetchone()[0],peer)
        with self.assertRaises(Error):step(self.f,'start',actor_id=peer)
        self.act(rid,'ack',peer);step(self.f,'start',actor_id=peer)

    def test_revoked_account_cannot_update_or_replay_ack(self):
        rid=self.report();p=body(request_id=rid,revision=1)
        self.a.mutate(IDS['technician'],'ack',p)
        with connect(self.db) as c:c.execute('UPDATE auth_users SET active=0 WHERE actor_id=?',(IDS['technician'],))
        with self.assertRaises(Error):self.a.mutate(IDS['technician'],'ack',p)

    def test_two_simultaneous_receipts_do_not_overwrite(self):
        rid=self.report()
        def accept(aid):
            try:return self.a.mutate(aid,'ack',body(request_id=rid,revision=1,reason='QA'))
            except Error as e:return e.status
        with ThreadPoolExecutor(max_workers=2) as executor:results=list(executor.map(accept,[IDS['technician'],self.members['tech_02']]))
        self.assertEqual(sum(isinstance(r,dict) for r in results),1)
        self.assertIn(409,results)

    def test_timers_remain_off_and_cannot_be_enabled_in_payload(self):
        rid=self.report()
        info=self.a.list(IDS['technician'])
        self.assertFalse(info['timers_enabled'])
        self.assertEqual((info['normal_minutes'],info['urgent_minutes']),(120,30))
        self.assertNotIn('overdue',info['rows'][0])

    def test_existing_assignment_is_not_rebalanced(self):
        rid=self.report();original=self.row(rid)
        with connect(self.db) as c:route(c,self.f['service'],rid,IDS['reporter'],'QA-OTHER')
        self.assertEqual(self.row(rid),original)

    def test_same_group_still_needs_department_and_site_permission(self):
        rid=self.report();peer=self.members['tech_02']
        with connect(self.db) as c:c.execute('UPDATE department_grants SET revoked=1 WHERE actor_id=?',(peer,))
        with self.assertRaises(Error):self.act(rid,'ack',peer,reason='QA')

    def test_signed_history_is_append_only(self):
        rid=self.report();self.act(rid,'ack');self.act(rid,'update',kind='work',content='QA',next_action='QA')
        import sqlite3
        with connect(self.db) as c:
            with self.assertRaises(sqlite3.IntegrityError):c.execute("UPDATE assignment_updates SET content='changed'")

    def test_identity_required_and_duplicate_person_rejected(self):
        with connect(self.db) as c:
            c.execute('UPDATE actor_identities SET person_id=? WHERE actor_id=?',('QA-PERSON-technician',self.members['tech_02']))
        with self.assertRaises(Error):self.a.save_settings(self.f['admin'],body(revision=1,enabled=True,members=self.members,departments=self.deps,reason='QA'))
        rid=self.report()
        with connect(self.db) as c:c.execute('UPDATE actor_identities SET verified=0 WHERE actor_id=?',(IDS['technician'],))
        with self.assertRaises(Error):self.act(rid,'ack')

    def test_department_change_blocks_work_until_dispatcher_reconciles(self):
        rid=self.report()
        with connect(self.db) as c:
            c.execute("UPDATE department_grants SET department_id='*' WHERE actor_id=?",(IDS['dispatcher'],))
            data=json.loads(c.execute('SELECT data_json FROM registry_devices WHERE device_id=?',(self.f['device_id'],)).fetchone()[0])
            data['using_department_id']=self.deps['UNIT05']
            c.execute('UPDATE registry_devices SET data_json=? WHERE device_id=?',(js(data),self.f['device_id']))
        with self.assertRaises(Error):self.act(rid,'ack')
        corrected=self.act(rid,'retry',IDS['dispatcher'],reason='QA reconcile canonical department')
        self.assertEqual(corrected['lead_id'],self.members['tech_02'])
        self.assertIsNone(corrected['exception'])
        self.act(rid,'ack',self.members['tech_02'])

    def test_team_finish_then_independent_check_release_and_handover(self):
        rid=self.report();self.act(rid,'ack');step(self.f,'accept',actor_id=IDS['technician'])
        peer=self.members['tech_02']
        step(self.f,'start',actor_id=peer)
        step(self.f,'finish',actor_id=peer,with_files=True,participants=[peer,IDS['technician']])
        with self.assertRaises(Error):self.act(rid,'update',peer,kind='work',content='QA too late',next_action='QA')
        checked=step(self.f,'check',with_files=True)
        step(self.f,'release',with_files=True)
        step(self.f,'handover',with_files=True)
        with connect(self.db) as c:
            self.assertEqual(c.execute('SELECT count(*) FROM work_orders').fetchone()[0],1)
            self.assertEqual(c.execute('SELECT status FROM requests WHERE id=?',(rid,)).fetchone()[0],'DONG')
            self.assertTrue(verify_audit(c)['valid'])

    def test_work_contribution_keeps_original_identity_for_independence(self):
        rid=self.report();self.act(rid,'ack')
        peer=self.members['tech_02']
        self.act(rid,'update',peer,kind='work',content='QA diagnosis',next_action='QA next')
        with connect(self.db) as c:
            c.execute('UPDATE actor_identities SET person_id=? WHERE actor_id=?',('QA-PERSON-TEAM-1',IDS['inspector']))
            c.execute('UPDATE actor_identities SET person_id=? WHERE actor_id=?',('QA-CHANGED-PERSON',peer))
            from cmms.assignment import contributors
            self.assertFalse(Workflow(self.f['service']).independent(c,IDS['inspector'],contributors(c,rid)))

    def test_unmapped_department_stays_exception(self):
        rid='QA-UNMAPPED'
        with connect(self.db) as c:
            c.execute('INSERT INTO requests(id,status,reporter_id,unit_label,symptom,impact,created_at) VALUES(?,?,?,?,?,?,?)',(rid,'CHO_XAC_DINH',IDS['reporter'],'QA-UNKNOWN','QA','QA',now()))
            route(c,self.f['service'],rid,IDS['reporter'],'QA-UNKNOWN')
        self.assertIsNone(self.row(rid)['lead_id'])
        self.assertIn('ánh xạ',self.row(rid)['exception'])

    def test_icu_mapping_and_retry_preserve_request_and_require_existing_scope(self):
        rid=self.report();dep=self.deps['UNIT04']
        with connect(self.db) as c:
            data=json.loads(c.execute('SELECT data_json FROM registry_devices WHERE device_id=?',(self.f['device_id'],)).fetchone()[0])
            data['using_department_id']=dep
            c.execute('UPDATE registry_devices SET data_json=? WHERE device_id=?',(js(data),self.f['device_id']))
            old=config(c);old['departments'].pop('UNIT04')
            c.execute("UPDATE registry_meta SET value=? WHERE key='assignment_config'",(js(old),))
            c.execute('UPDATE assignment_tasks SET department_id=?,group_id=NULL,primary_id=NULL,lead_id=NULL,exception=? WHERE request_id=?',(dep,'Chưa có ánh xạ khoa phụ trách',rid))
            c.execute("UPDATE department_grants SET department_id='*' WHERE actor_id=?",(IDS['dispatcher'],))
            before_request=dict(c.execute('SELECT * FROM requests WHERE id=?',(rid,)).fetchone())
            before_task=task(c,rid)
        with self.assertRaises(Error):self.act(rid,'retry',IDS['dispatcher'],reason='QA missing mapping')
        self.a.save_settings(self.f['admin'],body(revision=old['revision'],enabled=True,members=self.members,departments=self.deps,reason='QA approved UNIT04 mapping'))
        self.assertEqual(self.row(rid),before_task)
        with connect(self.db) as c:c.execute("UPDATE department_grants SET revoked=1 WHERE id='QA-TEAM-GRANT-0'")
        with self.assertRaises(Error):self.act(rid,'retry',IDS['dispatcher'],reason='QA no center permission')
        self.assertEqual(self.row(rid),before_task)
        with connect(self.db) as c:
            self.assertTrue(c.execute("SELECT revoked FROM department_grants WHERE id='QA-TEAM-GRANT-0'").fetchone()[0])
            c.execute("UPDATE department_grants SET revoked=0 WHERE id='QA-TEAM-GRANT-0'")
        corrected=self.act(rid,'retry',IDS['dispatcher'],reason='QA reconcile approved mapping')
        self.assertEqual((corrected['department_id'],corrected['group_id'],corrected['primary_id'],corrected['lead_id']),(dep,'1',self.members['tech_01'],self.members['tech_01']))
        self.assertIsNone(corrected['exception']);self.assertIsNone(corrected['acknowledged_at']);self.assertIsNone(corrected['acknowledged_by'])
        with connect(self.db) as c:
            self.assertEqual(dict(c.execute('SELECT * FROM requests WHERE id=?',(rid,)).fetchone()),before_request)
            self.assertEqual(c.execute('SELECT count(*) FROM assignment_tasks WHERE request_id=?',(rid,)).fetchone()[0],1)
            self.assertEqual(c.execute('SELECT count(*) FROM work_orders WHERE request_id=?',(rid,)).fetchone()[0],0)
            self.assertTrue(verify_audit(c)['valid'])

    def test_group_four_has_no_automatic_cross_group_substitution(self):
        group_lead=self.members['tech_08']
        with connect(self.db) as c:
            c.execute('UPDATE auth_users SET active=0 WHERE actor_id=?',(group_lead,))
            c.execute('INSERT INTO requests(id,status,reporter_id,unit_label,symptom,impact,created_at) VALUES(?,?,?,?,?,?,?)',('QA-G4','CHO_XAC_DINH',IDS['reporter'],self.deps['UNIT35'],'QA','QA',now()))
            route(c,self.f['service'],'QA-G4',IDS['reporter'],self.deps['UNIT35'])
        self.assertEqual(self.row('QA-G4')['lead_id'],group_lead)
        self.assertIsNotNone(self.row('QA-G4')['exception'])


if __name__=='__main__':unittest.main()
