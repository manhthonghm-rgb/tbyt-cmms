"""Minimal actual-work records and sourced exceptions, synthetic data only."""
import json
import unittest
from cmms.db import connect, verify_audit
from cmms.service import Error
from tests import test_maintenance as fixture
from tests.test_maintenance import DISPATCH, TECH, CHECK
from tests.repair_fixtures import body


class SimpleMaintenanceTests(unittest.TestCase):
    setUp=fixture.MaintenanceTests.setUp
    tearDown=fixture.MaintenanceTests.tearDown
    plan=fixture.MaintenanceTests.plan
    mutate=fixture.MaintenanceTests.mutate
    record=fixture.MaintenanceTests.record
    file=fixture.MaintenanceTests.file

    def minimal(self,row,**extra):
        return self.mutate(row,'complete',{'completed_on':'2028-02-29','work_done':'Thay lọc theo hồ sơ công việc','after_result':'Không đạt',**extra})

    def test_schedule_confirmed_in_one_revision_and_retry_once(self):
        p=body(device_id=self.did,expected_revision=0,confirm_completion=True,fields={'planned_work':'Kiểm tra và vệ sinh theo lịch đơn vị','due_on':'2028-03-07','assignee_id':TECH})
        r=self.pm.mutate(DISPATCH,'plan',p)
        self.assertEqual(r,self.pm.mutate(DISPATCH,'plan',p))
        item=self.record(r)
        self.assertTrue(r['schedule_confirmed']);self.assertEqual(len(item['revisions']),1)
        self.assertTrue(item['payload']['schedule_source'].startswith('USER_ENTERED:'+DISPATCH+'@'))
        self.assertEqual(item['payload']['schedule_confirmation']['actor_id'],DISPATCH)
        self.assertEqual(self.pm.list(TECH)['total'],1)

    def test_incomplete_schedule_saved_as_draft_and_shared_history_readable(self):
        r=self.pm.mutate(DISPATCH,'plan',body(device_id=self.did,expected_revision=0,confirm_completion=True,fields={}))
        item=self.record(r);self.assertFalse(r['schedule_confirmed']);self.assertIsNone(item['payload']['assignee_id'])
        self.assertEqual(item['state']['completion']['state'],'unscheduled')
        self.assertEqual(self.pm.list(TECH)['total'],1)
        self.assertFalse(self.pm.reminders(TECH)['items'])
        from cmms.logbook import Logbook
        from app import ROOT
        self.assertIsNotNone(Logbook(self.db,ROOT,self.r).detail(TECH,self.did,'http://127.0.0.1:9999'))
        with self.assertRaises(Error):self.minimal(r)
        r=self.mutate(r,'edit',{'kind':'MAINTENANCE','due_on':'2028-03-01','assignee_id':TECH},actor=DISPATCH,confirm_completion=True)
        self.assertTrue(r['schedule_confirmed'])

    def test_routine_completion_three_actual_fields_no_invented_dates_or_release(self):
        r=self.plan(release_required=None,procedure_ref=None,performer_unit=None)
        r=self.minimal(r);p=self.record(r)['payload']
        self.assertEqual(p['status'],'COMPLETED');self.assertIsNone(p['started_on']);self.assertIsNone(p['before_condition'])
        self.assertIsNone(p['release_required']);self.assertIsNone(p['release']);self.assertIsNone(p['check'])
        self.assertEqual(p['after_result'],'Không đạt');self.assertEqual(p['entered_by'],[TECH]);self.assertEqual(p['performed_by'],[])
        self.assertFalse(p['next_schedule']['confirmed']);self.assertEqual(self.record(r)['state']['requirements'],'UNCONFIRMED')
        for key in ('completed_on','work_done','after_result'):
            with self.subTest(key=key),self.assertRaises(Error):self.minimal(self.plan(),**{key:None})

    def test_result_draft_keeps_date_without_completing_and_retry_rechecks_permission(self):
        r=self.plan();p=body(device_id=self.did,record_id=r['record_id'],expected_revision=r['revision'],fields={'completed_on':'2028-02-29','work_done':'Đang ghi nhận'})
        r=self.pm.mutate(TECH,'update',p);self.assertEqual(r,self.pm.mutate(TECH,'update',p))
        self.assertEqual(r['status'],'PLANNED');self.assertEqual(self.record(r)['payload']['completed_on'],'2028-02-29')
        with connect(self.db) as c:c.execute('UPDATE department_grants SET revoked=1 WHERE actor_id=?',(TECH,))
        with self.assertRaises(Error):self.pm.mutate(TECH,'update',p)

    def test_external_performer_separate_from_entry_author(self):
        r=self.plan(execution_mode='EXTERNAL',performer_unit=None)
        with self.assertRaises(Error):self.minimal(r)
        r=self.minimal(r,performer_unit='Công ty dịch vụ QA',performer_name='Kỹ sư ngoài QA')
        p=self.record(r)['payload'];self.assertEqual(p['performer_name'],'Kỹ sư ngoài QA')
        self.assertEqual(p['entered_by'],[TECH]);self.assertNotIn(TECH,p['performed_by'])
        with self.assertRaises(Error):self.mutate(r,'check',{'result':'PASSED','notes':'QA'},actor=TECH)

    def test_sourced_special_requirements_enforced_and_missing_source_rejected(self):
        for req in ({'source_ref':'','fields':['procedure_ref']},{'source_ref':'QA','fields':['invented']},{'source_ref':'QA','fields':'parts'}):
            with self.subTest(req=req),self.assertRaises(Error):self.plan(completion_requirements=req)
        req={'source_ref':'QA service manual / trang 4 / phiên bản 1','fields':['procedure_ref','before_condition','attachments','measurement_ref','independent_check','release']}
        r=self.plan(completion_requirements=req,procedure_ref=None)
        with self.assertRaises(Error):self.minimal(r)
        r=self.minimal(r,procedure_ref='QA service manual trang 4',before_condition='QA trước khi làm',attachments=[self.file()],measurement_ref='QA biên bản đo / trang 2')
        item=self.record(r);self.assertEqual(item['state']['release'],'PENDING');self.assertEqual(item['state']['check'],'PENDING')
        self.assertIsNone(item['payload']['release']);self.assertIsNone(item['payload']['check'])
        with self.assertRaises(Error):self.mutate(r,'correct',{'completion_requirements':None},reason='Cannot bypass')

    def test_source_can_explicitly_record_no_extra_checks_but_unknown_stays_unknown(self):
        unknown=self.record(self.minimal(self.plan(release_required=None)))
        explicit=self.record(self.minimal(self.plan(release_required=False,check_required=False,completion_requirements={'source_ref':'QA scope attested by planner','fields':[]})))
        self.assertEqual(unknown['state']['check'],'UNCONFIRMED');self.assertEqual(unknown['state']['requirements'],'UNCONFIRMED');self.assertEqual(unknown['state']['release'],'UNCONFIRMED')
        self.assertEqual(explicit['state']['requirements'],'RECORDED');self.assertEqual(explicit['state']['check'],'NOT_REQUIRED')
        self.assertEqual(explicit['state']['release'],'NOT_REQUIRED')

    def test_sourced_release_cannot_be_switched_off_and_rule_changes_have_reason(self):
        r=self.plan(completion_requirements={'source_ref':'QA contract scope','fields':['release']})
        with self.assertRaises(Error):self.mutate(r,'edit',{'release_required':False},actor=DISPATCH)
        with self.assertRaises(Error):self.mutate(r,'edit',{'completion_requirements':None},actor=DISPATCH)
        r=self.mutate(r,'edit',{'completion_requirements':None},actor=DISPATCH,reason='QA change with source review')
        self.assertEqual(self.record(r)['revisions'][1]['payload']['completion_requirements']['fields'],['release'])

    def test_findings_and_legacy_payload_preserved_no_certificate_changes(self):
        r=self.plan(open_findings=[{'text':'QA còn rung'}])
        before=self.record(r)['payload']
        from unittest.mock import patch
        with patch('cmms.certification.Certification.state',side_effect=AssertionError('No certificate coupling')):
            r=self.minimal(r)
        item=self.record(r);self.assertEqual(item['revisions'][1]['payload'],before)
        self.assertEqual(item['payload']['open_findings'][0]['text'],'QA còn rung')
        self.assertEqual(self.pm.reminders(TECH)['items'][0]['type'],'finding')
        with connect(self.db) as c:self.assertTrue(verify_audit(c)['valid']);self.assertFalse(c.execute('PRAGMA foreign_key_check').fetchall())

    def test_schedule_edit_is_explicit_and_does_not_create_next_period(self):
        r=self.plan();r=self.mutate(r,'edit',{'due_on':'2028-03-09'},actor=DISPATCH,confirm_completion=True)
        self.assertEqual(self.record(r)['payload']['due_on'],'2028-03-09')
        r=self.minimal(r);self.assertFalse(self.record(r)['state']['next'])
        with self.assertRaises(Error):self.mutate(r,'edit',{'due_on':'2028-04-09'},actor=DISPATCH,reason='No rescheduling completed work')

    def test_partial_evidence_source_does_not_determine_independent_check(self):
        r=self.minimal(self.plan(release_required=None,completion_requirements={'source_ref':'QA procedure evidence only','fields':['procedure_ref']}))
        item=self.record(r)
        self.assertEqual(item['state']['requirements'],'RECORDED')
        self.assertEqual(item['state']['check'],'UNCONFIRMED')
        self.assertEqual(item['state']['release'],'UNCONFIRMED')

    def test_check_classification_is_explicit_sourced_and_changes_are_reasoned(self):
        for value in (True,False):
            with self.subTest(value=value),self.assertRaises(Error):self.plan(check_required=value)
        with self.assertRaises(Error):self.plan(check_required='no',completion_requirements={'source_ref':'QA','fields':[]})
        with self.assertRaises(Error):self.plan(check_required=False,completion_requirements={'source_ref':'QA conflicting scope','fields':[]})
        r=self.plan(release_required=None,check_required=False,completion_requirements={'source_ref':'QA explicit check scope','fields':[]})
        self.assertEqual(self.record(r)['state']['check'],'NOT_REQUIRED')
        with self.assertRaises(Error):self.mutate(r,'edit',{'check_required':True},actor=DISPATCH)
        r=self.mutate(r,'edit',{'check_required':True},actor=DISPATCH,reason='QA source review requires check')
        self.assertEqual(self.record(r)['state']['check'],'PENDING')
        self.assertFalse(self.record(r)['revisions'][1]['payload']['check_required'])

    def test_new_nullable_group_record_backup_restores_with_history_and_source(self):
        from pathlib import Path
        from cmms.backup import backup_database,restore_database
        from cmms.registry import Registry
        from cmms.storage import Storage
        from cmms.maintenance import Maintenance
        r=self.pm.mutate(DISPATCH,'plan',body(device_id=self.did,expected_revision=0,confirm_completion=True,fields={'planned_work':'QA source-backed free work','due_on':'2028-03-01','assignee_id':TECH}))
        r=self.minimal(r);original=self.record(r)
        folder=Path(self.tmp.name)/'backups';manifest=backup_database(self.db,folder)
        restored=Path(self.tmp.name)/'restored.sqlite3';restore_database(folder/manifest['file'],restored,current_db=self.db)
        pm=Maintenance(Registry(restored,Storage(restored,self.storage.config)),lambda:self.instant)
        self.assertEqual(pm.record(TECH,r['record_id']),original)
        self.assertIsNone(original['payload']['kind']);self.assertEqual(len(original['revisions']),2)

if __name__=='__main__':unittest.main()
