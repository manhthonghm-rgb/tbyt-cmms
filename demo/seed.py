"""Fresh, marked, temporary operational-context fixtures; never copied for delivery."""
import io
import json
import secrets
import uuid
from datetime import datetime,timezone
from pathlib import Path

from cmms.auth import Auth,permissions_for
from cmms.clean import create_empty
from cmms.db import connect,js,now
from cmms.registry import Registry
from cmms.registry_schema import fingerprint
from cmms.service import Service,CHECKLIST
from cmms.storage import Storage,StorageConfig
from cmms.contracts import initialize_fixture
from cmms.assignment import initialize as init_assignment
from cmms.inspection_objects import initialize_inspection_objects
from cmms.parts_schema import install as install_parts

PASSWORD=secrets.token_urlsafe(32)
IDS={role:'QA-'+role.upper() for role in ('reporter','dispatcher','technician','inspector','releaser','policy_approver')}

def body(**values):return {'operational_ack':True,'request_key':uuid.uuid4().hex,**values}

def build(root,):
    root=Path(root);db=root/'cmms.sqlite3';create_empty(db,operational=True)
    admin=Auth(db).bootstrap_admin('qa-admin','Quản trị mẫu',PASSWORD)['actor_id']
    with connect(db) as c:
        c.execute("INSERT INTO registry_meta VALUES('test_fixture_only','OPERATIONAL_AUTH_FIXTURE_V1')")
        encoded=c.execute('SELECT password_hash FROM auth_users LIMIT 1').fetchone()[0]
        for role,aid in IDS.items():
            c.execute('INSERT INTO actors VALUES(?,?,?,?,?,1,0)',(aid,'QA TEMP '+role,role,None,None))
            c.execute('INSERT INTO auth_users VALUES(?,?,?,1,NULL,1)',(aid,'qa-'+role,encoded))
            dep='*' if role=='policy_approver' else 'QA-DEP';site=None if role=='policy_approver' else 'CS1'
            c.execute('INSERT INTO department_grants VALUES(?,?,?,?,?,?,0)',('GRANT-'+role,aid,dep,js(permissions_for(role)),now(),None))
            c.execute('INSERT INTO auth_grant_details VALUES(?,?,?,?)',('GRANT-'+role,role,site,'QA TEMP AUTHORITY'))
            c.execute('INSERT INTO actor_identities VALUES(?,?,1)',(aid,'QA-PERSON-'+role))
        c.execute('INSERT INTO catalog_records VALUES(?,?,?,?,?,?,1,1)',('QA-DEP','department','QA-D','Khoa Hồi sức mẫu',None,js({'name':'Khoa Hồi sức mẫu'})))
    storage=Storage(db,StorageConfig(tenant='clean-candidate'),None)
    registry=Registry(db,storage);service=Service(db,storage)
    data={'device_name':'QA Máy điện tim','site':'CS1','asset_code':'000 QA-ASSET ','bhxh_code':' 000 QA-BHXH ','asset_code_verified':True,'bhxh_code_verified':True,'verification_ref':'QA SOURCE ONLY','device_quantity':1,'using_department_id':'QA-DEP','source_ref':'QA ONLY'}
    saved=registry.save(admin,body(data=data,reason='QA fixture only'))
    row=registry.detail(admin,saved['device_id'])
    confirmed=registry.confirm(admin,body(device_id=saved['device_id'],expected_revision=row['revision'],expected_hash=fingerprint(row['data']),reason='QA source confirmation only'))
    with connect(db) as c:
        aid=c.execute('SELECT legacy_asset_id FROM registry_devices WHERE device_id=?',(saved['device_id'],)).fetchone()[0]
    initialize_fixture(db)
    init_assignment(db)
    with connect(db) as c:
        c.execute('BEGIN IMMEDIATE')
        install_parts(c)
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

"""Generated synthetic records for local dashboard acceptance; no hospital data."""
from datetime import datetime, timezone, timedelta
import io
import json
from cmms.db import connect, js
from cmms.lifecycle import SCHEMA as LIFE_SCHEMA
from cmms.certification import Certification
from cmms.maintenance import Maintenance


NAMES=['Máy theo dõi người bệnh','Bơm tiêm điện','Máy thở hồi sức','Máy điện tim','Máy siêu âm','Máy hút dịch','Máy truyền dịch','Máy ly tâm']

def seed(root, count=96):
    f=build(root);policies(f)
    stamp=datetime.now(timezone.utc);day=(stamp+timedelta(hours=7)).date()
    with connect(f['db']) as c:
        p=json.loads(c.execute("SELECT value FROM registry_meta WHERE key='department_policy'").fetchone()[0]);p['timezone']='Asia/Ho_Chi_Minh'
        c.execute("UPDATE registry_meta SET value=? WHERE key='department_policy'",(js(p),))
        c.execute("UPDATE catalog_records SET name='Khoa Hồi sức tích cực (QA)' WHERE id='QA-DEP'")
        for i,name in enumerate(['Khoa Cấp cứu','Khoa Chẩn đoán hình ảnh','Khoa Xét nghiệm'],1):
            c.execute('INSERT INTO catalog_records VALUES(?,?,?,?,?,?,1,1)',('QA-DEP-'+str(i),'department','QA-D'+str(i),name+' (QA)',None,js({'name':name})))
        c.executescript(LIFE_SCHEMA)
        original=dict(c.execute('SELECT * FROM registry_devices WHERE device_id=?',(f['device_id'],)).fetchone())
        asset=dict(c.execute('SELECT * FROM assets WHERE id=?',(f['asset_id'],)).fetchone())
        f['devices']=[]
        for i in range(count):
            did='QA-DASH-'+str(i).zfill(5);aid='QA-ASSET-'+str(i).zfill(5)
            data=json.loads(original['data_json']);data.update(device_name=NAMES[i%len(NAMES)]+' · '+str(i+1).zfill(3)+' (QA)',asset_code='QA-'+str(i+1).zfill(5),model='MODEL-QA',serial_number='SERIAL-QA-'+str(i),using_department_id='QA-DEP' if i<16 else 'QA-DEP-'+str(i%3+1),site='Cơ sở 1 (QA)' if i%5 else 'Cơ sở 2 (QA)')
            if i<16:data.update(using_department_id='QA-DEP',site='CS1')
            a={**asset,'id':aid,'source_code':did,'site':data['site'],'name':data['device_name'],'raw_json':js(data),'pilot':0,'source_ref':'QA:repair'}
            c.execute('INSERT INTO assets('+','.join(a)+') VALUES('+','.join('?' for _ in a)+')',list(a.values()))
            d={**original,'device_id':did,'revision':1,'legacy_asset_id':aid,'qr_token':'QA-QR-'+did,'data_json':js(data),'source_json':js({'origin':'GENERATED_QA_ONLY'})}
            c.execute('INSERT INTO registry_devices('+','.join(d)+') VALUES('+','.join('?' for _ in d)+')',list(d.values()))
            # Registry history for the generated fixture, never backfilled in runtime.
            from cmms.registry_schema import fingerprint
            c.execute('INSERT INTO registry_versions VALUES(?,1,?,?,?,?,?,?)',(did,d['state'],js(data),fingerprint(data),f['admin'],'QA seed',stamp.isoformat()))
            category=['ACTIVE','ACTIVE','ACTIVE','ACTIVE','REPAIR','PENDING','IRREPARABLE','UNKNOWN'][i%8]
            c.execute('INSERT INTO lifecycle_events VALUES(?,1,?,?,?,?)',(did,js({'technical':category if category!='PENDING' else 'UNKNOWN','disposition':'PENDING' if category=='PENDING' else 'MANAGED'}),f['admin'],'Synthetic QA classification',stamp.isoformat()))
            f['devices'].append(did)
        stages=['MOI_BAO','DANG_SUA','CHO','CHO_BAN_GIAO','CHO_KIEM_TRA','CHO_DUYET','CHO_HO_SO','MOI_BAO']
        for i,status in enumerate(stages):
            rid='QA-REQ-'+str(i);aid='QA-ASSET-'+str(i).zfill(5)
            at=(stamp-timedelta(days=8-i)).isoformat()
            c.execute('INSERT INTO requests(id,asset_id,status,reporter_id,unit_label,symptom,impact,occurred_at,created_at) VALUES(?,?,?,?,?,?,?,?,?)',(rid,aid,'MOI_BAO' if status=='MOI_BAO' else 'DANG_XU_LY',IDS['reporter'],'QA-DEP',['Màn hình chập chờn khi khởi động','Cần kiểm tra độ ổn định nguồn','Chờ linh kiện theo phương án đã ghi','Kỹ thuật đã ghi kết quả; chờ khoa tiếp nhận'][i%4]+' (QA)','Chưa xác nhận',at,at))
            if status!='MOI_BAO':
                c.execute('INSERT INTO work_orders(id,request_id,asset_id,status,assigned_to,created_at,wait_json) VALUES(?,?,?,?,?,?,?)',('QA-WO-'+str(i),rid,aid,status,IDS['technician'],at,js({'reason':'Chờ linh kiện (QA)','owner':IDS['dispatcher'],'next_at':(stamp+timedelta(days=2)).isoformat(),'next_step':'Đối chiếu linh kiện (QA)'}) if status=='CHO' else None))
        # Two legitimate issues on one machine; selecting either must keep its request ID.
        c.execute('DROP INDEX IF EXISTS one_open_request')
        c.execute('INSERT INTO requests(id,asset_id,status,reporter_id,unit_label,symptom,impact,occurred_at,created_at) VALUES(?,?,?,?,?,?,?,?,?)',('QA-REQ-SECOND','QA-ASSET-00000','MOI_BAO',IDS['reporter'],'QA-DEP','Vấn đề độc lập thứ hai (QA)','Chưa xác nhận',stamp.isoformat(),stamp.isoformat()))
        for rid,status in [('QA-PRELIM','CHO_XAC_DINH'),('QA-VOID','VOIDED')]:
            c.execute('INSERT INTO requests(id,asset_id,status,reporter_id,unit_label,symptom,impact,occurred_at,created_at) VALUES(?,NULL,?,?,?,?,?,?,?)',(rid,status,IDS['reporter'],'QA-DEP','Phiếu sơ bộ (QA)','Chưa xác nhận',None,stamp.isoformat()))
            c.execute('INSERT INTO department_events VALUES(?,?,?,?,?,?,?,?,?,?,?)',('QA-EVENT-'+rid,None,rid,'QA-DEP',IDS['reporter'],'unidentified',None,stamp.isoformat(),None,None,js({'site':'CS1','description':'QA only'})))
    pm=Maintenance(f['registry'])
    for i,days in enumerate([-9,-3,-1,0,3,6,14,21]):
        did=f['devices'][i%4] # all ACTIVE, scoped to fixture dispatcher
        row=pm.mutate(IDS['dispatcher'],'plan',body(device_id=did,expected_revision=0,confirm_completion=True,fields={'planned_work':['Vệ sinh và kiểm tra bộ lọc','Kiểm tra nguồn và phụ kiện','Bảo dưỡng theo lịch đơn vị'][i%3]+' (QA)','due_on':(day+timedelta(days=days)).isoformat(),'assignee_id':IDS['technician'],'reminder_days':[7,2]}))
        if i==2:
            pm.mutate(IDS['technician'],'complete',body(device_id=did,record_id=row['record_id'],expected_revision=row['revision'],fields={'work_done':'Thực hiện theo lịch (QA)','completed_on':day.isoformat(),'after_result':'Đã ghi nhận kết quả (QA)'}))
    cert=Certification(f['registry'])
    for i,days in enumerate([-5,-2,4,12]):
        did=f['devices'][i];scopes=['Định kỳ','An toàn điện'] if i==0 else ['Định kỳ']
        cert.mutate(IDS['inspector'],'monitor',body(device_id=did,expected_revision=0,mode='YES',scopes=scopes,relationship_verified=True,basis='QA scope only'))

    initialize_inspection_objects(f['db'],operational_trial=True)
    with connect(f['db']) as c:
        c.execute("INSERT INTO department_grants SELECT 'QA-DEMO-INSPECTOR',?,department_id,permissions_json,valid_from,valid_to,0 FROM department_grants WHERE actor_id=?",(f['admin'],IDS['inspector']))
        c.execute("INSERT INTO auth_grant_details VALUES('QA-DEMO-INSPECTOR','inspector','CS1','QA ONLY')")
    for name in ('Máy X quang di động','Máy thở','Máy điện tim','Nồi hấp'):
        f['registry'].save(f['admin'],body(data={'device_name':name,'site':'CS1','using_department_id':'QA-DEP','asset_code':'QA-'+uuid.uuid4().hex[:6],'model':'DEMO','serial_number':'DEMO-'+uuid.uuid4().hex[:6]},reason='QA ONLY',inspection_type=name,inspection_basis='Loại thiết bị minh họa'))
    from cmms.contracts import Contracts
    Contracts(f['registry']).save_contract(f['admin'],body(expected_revision=0,number='DEMO-01',signed_on='2026-10-01',supplier='Nhà cung cấp mẫu',contact='Bộ phận dịch vụ mẫu',common={'starts_on':'2026-10-10','expires_on':'2027-10-09','scope':'Bảo hành toàn máy (minh họa)'},devices=[{'device_id':d,'expected_revision':1} for d in f['devices'][:3]],overrides={}))
    return f
