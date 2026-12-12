"""Invented repair records only. No clinical authority or real-data input."""
import hashlib
import io
import shutil
import uuid
from pathlib import Path
from datetime import datetime,timezone,timedelta

from cmms.db import initialize,connect
from cmms.importer import import_workbook
from cmms.registry_schema import initialize_registry
from cmms.logbook import initialize_logbook,TEMPLATE_SHA,Logbook
from cmms.registry import Registry
from cmms.service import Service,CHECKLIST
from cmms.storage import initialize_storage,Storage,StorageConfig
from tests.code_fixtures import legacy
from tests.storage_fixtures import FixtureScanner,picture

ACTORS={'accept':'SIM-DIEU-PHOI','supplement':'SIM-DIEU-PHOI','correct':'SIM-DIEU-PHOI','report':'SIM-BAO-CS1','triage':'SIM-DIEU-PHOI','assign':'SIM-DIEU-PHOI',
    'start':'SIM-KTV-01','wait':'SIM-KTV-01','resume':'SIM-KTV-01','finish':'SIM-KTV-01',
    'check':'SIM-KIEM-TRA','release':'SIM-DUYET','handover':'SIM-BAO-CS1','reopen':'SIM-DIEU-PHOI'}

def body(**values):return {'simulation_ack':True,'request_key':str(uuid.uuid4()),**values}

def seed(folder):
    folder=Path(folder);folder.mkdir(parents=True,exist_ok=True)
    db=folder/'synthetic-repair.sqlite3'
    source=legacy(folder,[' 000%03d-REPAIR-CS%d '%(i,i%2+1) for i in range(30)],'repair')
    initialize(db);report=import_workbook(db,source);initialize_registry(db,None);initialize_logbook(db);initialize_storage(db)
    with connect(db) as c:c.execute("INSERT INTO registry_meta VALUES('repair_demo_only','SYNTHETIC_REPAIR_V1')")
    from cmms.repair_schema import initialize_repair
    initialize_repair(db)
    return db,report

def services(db,scanner=None):
    scanner=scanner or FixtureScanner();storage=Storage(db,StorageConfig(),scanner)
    reg=Registry(db,storage);service=Service(db,storage)
    return service,reg,storage,scanner

def fields(action,fail=False):
    values={
      'report':{'symptom':'Hiện tượng GIẢ LẬP · không thử trên máy thật','impact':'Kịch bản kiểm thử local','occurred_at':datetime.now(timezone.utc).isoformat()},
      'triage':{'risk':'THAP','priority':'THUONG_MO_PHONG','containment':'Kiểm soát nguy cơ giả lập','initial_notes':'F02 ban đầu giả lập','warranty':'Chưa xác định; dữ liệu thử'},
      'assign':{'assigned_to':'SIM-KTV-01','plan':'Phạm vi giao việc GIẢ LẬP'},
      'start':{'safety_notes':'Điều kiện kịch bản thử','method_ref':'KỊCH BẢN MÔ PHỎNG, KHÔNG LÀ SERVICE MANUAL','safe_confirmed':True},
      'wait':{'reason':'Chờ trong kịch bản thử','owner':'SIM-DIEU-PHOI','next_at':(datetime.now(timezone.utc)+timedelta(days=1)).isoformat(),'next_step':'Rà soát kịch bản'},
      'resume':{'reason':'Đã đủ dữ kiện giả lập để tiếp tục'},
      'finish':{'diagnosis':'Chẩn đoán giả lập','work_done':'CÔNG VIỆC GIẢ LẬP ĐÃ GHI NHẬN','result':'Hoàn tất phạm vi giả lập, chưa cho phép dùng','evidence':'Mô tả bằng chứng kiểm thử','materials_reason':'Không dùng vật tư: kịch bản thử','baseline_unchanged':True},
      'check':{'evidence':'Bằng chứng F02 sau sửa giả lập','checklist_ref':'CHECKLIST MÔ PHỎNG CHƯA XÁC NHẬN KỸ THUẬT',
        'checklist':[{'key':c['key'],'result':'KHONG_DAT' if fail and i==0 else 'DAT','notes':'Ghi nhận giả lập '+str(i)} for i,c in enumerate(CHECKLIST)],'result':'KHONG_DAT' if fail else 'DAT'},
      'release':{'decision':'TU_CHOI' if fail else 'CHO_PHEP_MO_PHONG','rationale':'Quyết định chỉ trong kiểm thử','authority_ref':'PILOT-QUYEN-MO-PHONG-v1'},
      'handover':{'notes':'Khoa kiểm thử nhận · không bàn giao thật'},
      'reopen':{'reason':'Mở lại kiểm thử; giữ lịch sử cũ'}}
    return values[action]

def step(service,asset,action,actor=None,fail=False,**extra):
    d=service.detail(actor or ACTORS[action],asset)
    option=next(x for x in d['actions'] if x['action']==action)
    return service.mutate(actor or ACTORS[action],action,option['entity_id'],body(revision=option['revision'],**fields(action,fail),**extra))

def upload_step(reg,result,data=b'SYNTHETIC REPAIR EVIDENCE\n',name='synthetic-repair.txt',key=None,actor=None,document=None):
    actor=actor or ACTORS[result['stage']]
    context={k:result[k] for k in ('device_id','request_id','wo_id','stage','event_seq')}
    d=reg.detail(actor,result['device_id'])
    p=body(file_name=name,title='TỆP GIẢ LẬP '+name,classification='PHOTO' if name.endswith(('.png','.jpg')) else 'DOCUMENT',
        metadata={'source_ref':'DỮ LIỆU GIẢ LẬP · KHÔNG LÀ BẰNG CHỨNG VẬN HÀNH'},repair_context=context)
    if key:p['request_key']=key
    if document:p.update(document_id=document['id'],expected_document_revision=document['revision'])
    else:p['devices']=[{'device_id':result['device_id'],'expected_revision':d['revision']}]
    return reg.upload_stream(actor,p,io.BytesIO(data),len(data)),p

def install_template(path,root):
    content=Path(path).read_bytes()
    if hashlib.sha256(content).hexdigest()!=TEMPLATE_SHA:raise ValueError('Expected unchanged blank v1.3 template')
    dest=Path(root)/'sources/logbook-template-v1.3.docx';dest.parent.mkdir(parents=True,exist_ok=True)
    if dest.exists() and dest.read_bytes()!=content:raise ValueError('Refuse overwrite existing template')
    if not dest.exists():dest.write_bytes(content)
    return dest
