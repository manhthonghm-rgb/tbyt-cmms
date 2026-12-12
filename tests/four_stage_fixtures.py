"""Synthetic four-stage confirmations with real SQLite and attachment storage."""
import uuid
from datetime import datetime, timezone

from tests.repair_fixtures import body, fields, upload_step

ACTORS={'report':'SIM-BAO-CS1','accept':'SIM-DIEU-PHOI','start':'SIM-KTV-01','finish':'SIM-KTV-01',
        'check':'SIM-KIEM-TRA','release':'SIM-DUYET','handover':'SIM-BAO-CS1',
        'reopen':'SIM-DIEU-PHOI','supplement':'SIM-DIEU-PHOI','wait':'SIM-DIEU-PHOI',
        'resume':'SIM-DIEU-PHOI','correct':'SIM-DIEU-PHOI'}

def values(action,fail=False):
    if action=='accept':return {**fields('triage'),**fields('assign'),**fields('start')}
    if action=='start':return {**fields('start'),'started_at':datetime.now(timezone.utc).isoformat()}
    if action=='finish':return {**fields('finish'),'participants':['SIM-KTV-01','SIM-KTV-02'],'completed_at':datetime.now(timezone.utc).isoformat()}
    if action=='release':return {**fields('release',fail),**({'return_to':'repair','required_work':'Công việc bổ sung GIẢ LẬP',**fields('wait')} if fail else {})}
    if action=='supplement':return {'notes':'Bổ sung hồ sơ GIẢ LẬP','technical_change':False}
    if action=='correct':return {'predecessor_id':'SELECT_SOURCE_FORM','correction_reason':'Đính chính giả lập','corrected_content':'Ghi đính chính giả lập; giữ nguyên bản nguồn'}
    return fields(action,fail)

def prepared(s,r,storage,asset,action,actor=None,fail=False,files=None,**extra):
    actor=actor or ACTORS[action]
    # v1.1 assignment is not start. Setup the newly required independent confirmation.
    if action=='finish':
        current=s.detail(actor,asset);wo=next((w for w in current['orders'] if w['status']!='DONG'),None)
        if wo and (wo['status']=='DA_GIAO' or ('started_at' in wo and not wo['started_at'])):step(s,r,storage,asset,'start',actor=actor)
    d=s.detail(actor,asset);option=next(a for a in d['actions'] if a['action']==action)
    v={**values(action,fail),**extra}
    old=s.draft(actor,action,option['entity_id'])
    draft=s.save_draft(actor,body(action=action,entity_id=option['entity_id'],expected_revision=old['revision'] if old else 0,fields=v))
    selected=[]
    if files is None:files=action in ('finish','check')
    if files:
        file,_=upload_step(r,draft,b'SYNTHETIC REPAIR EVIDENCE\n'*200,actor=actor)
        storage.drain();selected=[file['repair_link_id']]
    payload=body(revision=option['revision'],draft_id=draft['id'],draft_revision=draft['revision'],evidence_links=selected,**v)
    return actor,option['entity_id'],payload,draft

def step(s,r,storage,asset,action,**kwargs):
    actor,entity,payload,_=prepared(s,r,storage,asset,action,**kwargs)
    return s.mutate(actor,action,entity,payload)
