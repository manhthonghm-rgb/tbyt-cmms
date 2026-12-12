"""Fresh, marked, temporary operational-context fixtures; never copied for delivery."""
import io
import json
import secrets
import uuid
from datetime import datetime,timezone
from pathlib import Path

from cmms.auth import Auth,hash_password,permissions_for
from cmms.clean import create_empty
from cmms.db import connect,js,now
from cmms.registry import Registry
from cmms.registry_schema import fingerprint
from cmms.service import Service,CHECKLIST
from cmms.storage import Storage,StorageConfig
from tests.repair_fixtures import FixtureScanner,fields

PASSWORD=secrets.token_urlsafe(32)
IDS={role:'QA-'+role.upper() for role in ('reporter','dispatcher','technician','inspector','releaser','policy_approver')}

def body(**values):return {'operational_ack':True,'request_key':uuid.uuid4().hex,**values}

def build(root,mock=False):
    root=Path(root);db=root/'cmms.sqlite3';create_empty(db,operational=True)
    admin=Auth(db).bootstrap_admin('qa-admin','QA TEMP ADMIN',PASSWORD)['actor_id']
    with connect(db) as c:
        c.execute("INSERT INTO registry_meta VALUES('test_fixture_only','OPERATIONAL_AUTH_FIXTURE_V1')")
        encoded=c.execute('SELECT password_hash FROM auth_users LIMIT 1').fetchone()[0]
        for role,aid in IDS.items():
            c.execute('INSERT INTO actors VALUES(?,?,?,?,?,1,0)',(aid,'QA TEMP '+role,role,None,None))
            c.execute('INSERT INTO auth_users VALUES(?,?,?,1,NULL,1)',(aid,'qa-'+role,encoded))
            dep='*' if role=='policy_approver' else 'QA-DEP';site=None if role=='policy_approver' else 'QA-SITE'
            c.execute('INSERT INTO department_grants VALUES(?,?,?,?,?,?,0)',('GRANT-'+role,aid,dep,js(permissions_for(role)),now(),None))
            c.execute('INSERT INTO auth_grant_details VALUES(?,?,?,?)',('GRANT-'+role,role,site,'QA TEMP AUTHORITY'))
            c.execute('INSERT INTO actor_identities VALUES(?,?,1)',(aid,'QA-PERSON-'+role))
        c.execute('INSERT INTO catalog_records VALUES(?,?,?,?,?,?,1,1)',('QA-DEP','department','QA-D','QA TEMP DEPARTMENT',None,js({'name':'QA TEMP DEPARTMENT'})))
    storage=Storage(db,StorageConfig(tenant='clean-candidate'),FixtureScanner() if mock else None)
    # Mock use is guarded by path ownership, brand-new fixture marker and no non-QA assets.
    if mock:
        if not root.name.startswith(('CMMS_OP_FIXTURE_','CMMS_UI_FIXTURE_')):raise ValueError('Mock outside named isolated temporary fixture refused')
        with connect(db) as c:
            if c.execute("SELECT value FROM registry_meta WHERE key='test_fixture_only'").fetchone()[0]!='OPERATIONAL_AUTH_FIXTURE_V1':raise ValueError('Fixture isolation marker absent')
            if c.execute('SELECT 1 FROM assets').fetchone():raise ValueError('Fixture must start empty')
    registry=Registry(db,storage);service=Service(db,storage)
    data={'device_name':'QA TEMP DEVICE','site':'QA-SITE','asset_code':'000 QA-ASSET ','bhxh_code':' 000 QA-BHXH ','asset_code_verified':True,'bhxh_code_verified':True,'verification_ref':'QA SOURCE ONLY','device_quantity':1,'using_department_id':'QA-DEP','source_ref':'QA ONLY'}
    saved=registry.save(admin,body(data=data,reason='QA fixture only'))
    row=registry.detail(admin,saved['device_id'])
    confirmed=registry.confirm(admin,body(device_id=saved['device_id'],expected_revision=row['revision'],expected_hash=fingerprint(row['data']),reason='QA source confirmation only'))
    with connect(db) as c:
        aid=c.execute('SELECT legacy_asset_id FROM registry_devices WHERE device_id=?',(saved['device_id'],)).fetchone()[0]
    return {'db':db,'admin':admin,'registry':registry,'service':service,'storage':storage,'device_id':saved['device_id'],'asset_id':aid}

def policies(fixture):
    values={
        'department_policy':{'timezone':'Etc/UTC','ordinary_report_approval':False},
        'repair_policy':{'checklist':[{**x,'label':'QA TECHNICAL CHECK','source_ref':'QA ONLY'} for x in CHECKLIST],'release_authority_source':'QA ONLY'},
        'certification_policy':{'thresholds':[30,7],'expiry_inclusive':True},
        'maintenance_policy':{'procedure_source':'QA ONLY'},
    }
    with connect(fixture['db']) as c:
        for key,value in values.items():
            value.update({'mode':'OPERATIONAL','approved':True,'source_ref':'QA TEMP POLICY ONLY','revision':1,'approved_by':IDS['policy_approver'],'authority_ref':'QA TEMP AUTHORITY','fixture_only':True})
            c.execute('INSERT INTO registry_meta VALUES(?,?)',(key,js(value)))

def values(action):
    from tests.four_stage_fixtures import values as old
    value=old(action)
    if 'priority' in value:value['priority']=value['priority'].replace('_MO_PHONG','')
    for k in ('assigned_to','owner'):
        if k in value:value[k]=IDS['technician'] if k=='assigned_to' else IDS['dispatcher']
    if action=='finish':value['participants']=[IDS['technician']]
    if action=='release':value.update(decision='CHO_PHEP',authority_ref='QA TEMP AUTHORITY')
    return value

def step(fixture,action,with_files=False,actor_id=None,prepare_only=False,**extra):
    service=fixture['service'];registry=fixture['registry'];storage=fixture['storage'];asset=fixture['asset_id']
    role={'report':'reporter','accept':'dispatcher','start':'technician','finish':'technician','check':'inspector','release':'releaser','handover':'reporter','correct':'dispatcher'}[action]
    actor_id=actor_id or IDS[role]
    detail=service.detail(actor_id,asset);option=next(a for a in detail['actions'] if a['action']==action)
    fields={**values(action),**extra}
    draft=service.save_draft(actor_id,body(action=action,entity_id=option['entity_id'],expected_revision=0,fields=fields))
    links=[]
    if with_files:
        raw=b'QA TEMP EVIDENCE ONLY\n'*80
        context={k:draft[k] for k in ('device_id','request_id','wo_id','stage','event_seq')}
        uploaded=registry.upload_stream(actor_id,body(file_name='qa-temp-evidence.txt',title='QA TEMP EVIDENCE ONLY',classification='DOCUMENT',metadata={'source_ref':'QA TEMP ONLY'},repair_context=context,devices=[{'device_id':fixture['device_id'],'expected_revision':registry.detail(actor_id,fixture['device_id'])['revision']}]),io.BytesIO(raw),len(raw))
        storage.drain();links=[uploaded['repair_link_id']]
    payload=body(revision=option['revision'],draft_id=draft['id'],draft_revision=draft['revision'],evidence_links=links,**fields)
    if prepare_only:return {'actor_id':actor_id,'entity_id':option['entity_id'],'payload':payload,'context':{k:draft[k] for k in ('device_id','request_id','wo_id','stage','event_seq')},'links':links}
    return service.mutate(actor_id,action,option['entity_id'],payload)
