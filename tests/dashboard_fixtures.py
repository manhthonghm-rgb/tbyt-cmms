"""Generated synthetic records for local dashboard acceptance; no hospital data."""
from datetime import datetime, timezone, timedelta
import io
import json
from cmms.db import connect, js
from cmms.lifecycle import SCHEMA as LIFE_SCHEMA
from cmms.certification import Certification
from cmms.maintenance import Maintenance
from tests.operational_fixtures import build, policies, body, IDS

NAMES=['Máy theo dõi người bệnh','Bơm tiêm điện','Máy thở hồi sức','Máy điện tim','Máy siêu âm','Máy hút dịch','Máy truyền dịch','Máy ly tâm']

def seed(root, count=96):
    f=build(root,mock=True);policies(f)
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
            if i<16:data.update(using_department_id='QA-DEP',site='QA-SITE')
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
            c.execute('INSERT INTO department_events VALUES(?,?,?,?,?,?,?,?,?,?,?)',('QA-EVENT-'+rid,None,rid,'QA-DEP',IDS['reporter'],'unidentified',None,stamp.isoformat(),None,None,js({'site':'QA-SITE','description':'QA only'})))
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
        content=b'SYNTHETIC CERTIFICATE ONLY\n'
        up=f['registry'].upload_stream(f['admin'],body(file_name='qa-certificate.txt',title='Chứng nhận giả lập QA',classification='DOCUMENT',metadata={'source_ref':'QA ONLY'},devices=[{'device_id':did,'expected_revision':1}]),io.BytesIO(content),len(content));f['storage'].drain()
        r=cert.mutate(IDS['inspector'],'save',body(device_id=did,fields={'scope':'Định kỳ','result':'PASSED','issued_on':(day-timedelta(days=300)).isoformat(),'expires_on':(day+timedelta(days=days)).isoformat(),'number':'QA-CERT-'+str(i),'organization':'Đơn vị kiểm định giả lập','source_ref':'QA ONLY','source_checked':True,'document_id':up['document_id'],'version_id':up['version_id']}))
        cert.mutate(IDS['inspector'],'confirm',body(device_id=did,record_id=r['id'],record_revision=1,current_id=None,current_revision=0,effective_at=stamp.isoformat()))
        if i==0:cert.mutate(IDS['inspector'],'save',body(device_id=did,fields={'scope':'An toàn điện','result':'FAILED','performed_on':day.isoformat(),'source_ref':'QA ONLY','source_checked':True}))
    f['instant']=datetime.now(timezone.utc)
    return f
