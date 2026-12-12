"""Electronic machine logbook, source-derived DOCX and loopback trial QR.

The template and legacy records remain immutable. QR is a public identifier,
never a credential; all data/file/export routes still enforce actor permissions.
"""
import base64
import copy
import hashlib
import html
import io
import json
import re
import zipfile
from contextlib import contextmanager
from functools import lru_cache
from pathlib import Path
from urllib.parse import quote, urlparse
from lxml import etree as E
from PIL import Image, ImageDraw
from reportlab.graphics.barcode.qrencoder import QRCode, QRErrorCorrectLevel
from .db import audit, connect, js, now
from .registry import Registry, optional_text
from .registry_schema import fingerprint, internal_id
from .service import Error, PERMISSIONS, required

TEMPLATE_SHA='ad5c992a1a4560af9e879fcea0637b82bb2b1b02d65ad13a61abe49acaf2e694'
SUPPLEMENT_FIELDS={
 'origin':'Xuất xứ','manufacture_year':'Năm sản xuất',
 'commissioned_at':'Thời gian đưa vào sử dụng','warranty_expires_at':'Thời gian hết bảo hành',
 'accessories':'Các thiết bị/phụ kiện kèm theo','temperature':'Điều kiện nhiệt độ cho phép',
 'humidity':'Điều kiện độ ẩm cho phép','input_power':'Nguồn điện đầu vào',
 'power_consumption':'Công suất sử dụng điện','continuous_runtime':'Thời gian sử dụng liên tục cho phép',
 'maintenance_interval':'Thời gian bảo dưỡng định kỳ theo quy định','other_parameters':'Thông số kỹ thuật khác',
 'usage_cautions':'Những lưu ý khi sử dụng','department_head':'Trưởng Khoa/Phòng',
 'manager_qualification':'Trình độ chuyên môn người quản lý trực tiếp',
 'manager_position':'Chức vụ người quản lý trực tiếp','department_received_at':'Ngày khoa/phòng tiếp nhận',
 'department_notes':'Các nội dung khác của bộ phận sử dụng'}
DOCUMENT_TYPES={
 'QUICK_GUIDE':'Tài liệu hướng dẫn sử dụng nhanh','CO':'Chứng chỉ xuất xứ (CO)',
 'MANUAL_VI':'Hướng dẫn sử dụng chi tiết tiếng Việt','CQ':'Chứng chỉ chất lượng (CQ)',
 'MANUAL_EN':'Hướng dẫn sử dụng chi tiết tiếng Anh','PERMIT':'Số lưu hành hoặc giấy phép nhập khẩu',
 'HANDOVER_DECISION':'Quyết định giao thiết bị','OTHER':'Tài liệu khác'}
HISTORY_COLUMNS={
 'MAINTENANCE':[('time','Thời gian thực hiện'),('type','Loại bảo dưỡng'),('parts','Linh kiện thay thế'),('before','Tình trạng trước'),('after','Tình trạng sau'),('unit','Đơn vị bảo dưỡng'),('performer','Người bảo dưỡng'),('user','Người sử dụng'),('value','Giá trị bảo dưỡng')],
 'REPAIR':[('time','Thời gian'),('symptom','Dấu hiệu bất thường'),('proposal','Đề xuất hướng xử lý'),('reporter','Người thông báo'),('recipient','Người nhận thông báo'),('unit','Đơn vị sửa chữa'),('performer','Người sửa chữa'),('parts','Linh kiện thay thế'),('result','Kết quả sửa chữa'),('value','Giá trị sửa chữa')],
 'HANDOVER':[('time','Giờ xác nhận bàn giao'),('sender','Người bàn giao'),('receiver','Người nhận bàn giao'),('condition','Tình trạng khi bàn giao'),('reason','Lý do bàn giao')]}
SCHEMA='''
CREATE TABLE IF NOT EXISTS logbook_meta(key TEXT PRIMARY KEY,value TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS logbook_supplements(device_id TEXT PRIMARY KEY REFERENCES registry_devices(device_id),revision INTEGER NOT NULL,data_json TEXT NOT NULL,document_map_json TEXT NOT NULL,source_ref TEXT NOT NULL,actor_id TEXT NOT NULL,at TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS logbook_versions(device_id TEXT REFERENCES registry_devices(device_id),revision INTEGER NOT NULL,data_json TEXT NOT NULL,document_map_json TEXT NOT NULL,source_ref TEXT NOT NULL,actor_id TEXT NOT NULL,reason TEXT NOT NULL,at TEXT NOT NULL,PRIMARY KEY(device_id,revision));
CREATE TABLE IF NOT EXISTS logbook_entries(id TEXT PRIMARY KEY,device_id TEXT REFERENCES registry_devices(device_id),device_revision INTEGER NOT NULL,kind TEXT NOT NULL,data_json TEXT NOT NULL,snapshot_json TEXT NOT NULL,source_ref TEXT NOT NULL,actor_id TEXT NOT NULL,at TEXT NOT NULL);
CREATE TRIGGER IF NOT EXISTS logbook_version_no_update BEFORE UPDATE ON logbook_versions BEGIN SELECT RAISE(ABORT,'logbook versions immutable'); END;
CREATE TRIGGER IF NOT EXISTS logbook_version_no_delete BEFORE DELETE ON logbook_versions BEGIN SELECT RAISE(ABORT,'logbook versions immutable'); END;
CREATE TRIGGER IF NOT EXISTS logbook_entry_no_update BEFORE UPDATE ON logbook_entries BEGIN SELECT RAISE(ABORT,'logbook entries immutable'); END;
CREATE TRIGGER IF NOT EXISTS logbook_entry_no_delete BEFORE DELETE ON logbook_entries BEGIN SELECT RAISE(ABORT,'logbook entries immutable'); END;
CREATE TRIGGER IF NOT EXISTS registry_identity_immutable BEFORE UPDATE OF device_id,qr_token ON registry_devices WHEN NEW.device_id<>OLD.device_id OR NEW.qr_token<>OLD.qr_token BEGIN SELECT RAISE(ABORT,'stable device identity immutable'); END;
'''

def initialize_logbook(db_path):
    with connect(db_path) as c:c.executescript(SCHEMA)
    with connect(db_path) as c:
        c.execute('BEGIN IMMEDIATE')
        if not c.execute("SELECT 1 FROM logbook_meta WHERE key='schema'").fetchone():
            c.execute('INSERT INTO logbook_meta VALUES(?,?)',('schema','1'))
            audit(c,'SIM-QUAN-TRI','LOGBOOK_MODULE_ADDED','LOGBOOK',None,{'module_schema':1,'asset_mutations':0,'qr_mode':'LOCAL_TRIAL','template_sha256':TEMPLATE_SHA})

def trial_base(base):
    p=urlparse(base)
    if p.scheme!='http' or p.hostname not in ('127.0.0.1','localhost') or not p.port or p.path not in ('','/kiem-thu') or p.query or p.fragment or p.username or p.password:
        raise Error('Bản thử chỉ tạo QR cho địa chỉ loopback local',422)
    return f'http://127.0.0.1:{p.port}'+p.path

def device_qr_url(device_id,base,live):
    # base is approved server configuration, never a request-supplied origin.
    if live and base.startswith('https://'):
        p=urlparse(base)
        if not p.hostname or p.path or p.query or p.fragment or p.username or p.password or base.endswith('/'):
            raise Error('Địa chỉ QR cần đúng nguồn HTTPS đã cấu hình',422)
    else:base=trial_base(base)
    return base+'/so-ly-lich/'+quote(device_id,safe='')

# Only the public QR image is reusable. Label data and access checks stay request-local.
@lru_cache(maxsize=128)
def qr_png(url):
    q=QRCode(None,QRErrorCorrectLevel.M);q.addData(url);q.make()
    n=q.getModuleCount();border=4;scale=8
    im=Image.new('RGB',((n+border*2)*scale,)*2,'white');draw=ImageDraw.Draw(im)
    for r in range(n):
        for c in range(n):
            if q.isDark(r,c):draw.rectangle(((c+border)*scale,(r+border)*scale,(c+border+1)*scale-1,(r+border+1)*scale-1),fill='black')
    buf=io.BytesIO();im.save(buf,format='PNG');return buf.getvalue()

class Logbook:
    READ_QUEUE_SECONDS=5
    def __init__(self,db_path,root,registry=None):
        self.db_path=db_path;self.root=Path(root);self.registry=registry or Registry(db_path)
        # Dossier and logbook projections share one reentrant admission per Registry.
        self._read_lock=self.registry._projection_lock
    @contextmanager
    def _read_slot(self):
        if not self._read_lock.acquire(timeout=self.READ_QUEUE_SECONDS):
            raise Error('Sổ đang bận. Vui lòng thử lại sau.',503)
        try:yield
        finally:self._read_lock.release()
    def _guard(self,actor_id,device_id,permission='read'):
        with connect(self.db_path) as c:
            actor=self.registry.cmms.actor(c,actor_id,permission)
            device=self.registry._device(c,actor,device_id)
            from .department import scope_device
            scope_device(c,actor,device['data'],permission)
            return actor,device

    @staticmethod
    def _projection_documents(data):
        documents={doc['id'] for doc in data['registry']['documents']}
        maintenance=data.get('maintenance')
        if maintenance:
            items=list(maintenance['records'])
            if maintenance['summary']['latest_completed']:items.append(maintenance['summary']['latest_completed'])
            documents.update(ref['document_id'] for item in items for ref in item['payload'].get('attachments',[]))
        documents.update(row['values']['document_id'] for row in data['histories'].get('INSPECTION',[])
                         if row.get('origin')=='CERTIFICATION_SHARED_KIEM_THU' and row['values'].get('document_id'))
        return documents

    def _recheck_projection(self,actor_id,device_id,data):
        documents=self._projection_documents(data)
        self.registry._check_detail_access(actor_id,device_id,data['finance_visible'],[{'id':did} for did in documents])
        registry=data['registry']
        if registry.get('legacy_asset_id') and registry.get('cmms'):
            self.registry.cmms._recheck_detail_access(actor_id,registry['legacy_asset_id'],registry['cmms'])
    def _url(self,device_id,base):
        from .auth import operational
        with connect(self.db_path) as c:live=operational(c)
        return device_qr_url(device_id,base,live)
    def qr(self,actor_id,device_id,base):
        self._guard(actor_id,device_id)
        return qr_png(self._url(device_id,base))
    def save(self,actor_id,payload):
        def change(c,actor):
            device=self.registry._device(c,actor,payload.get('device_id'));self.registry._require_active(device)
            if payload.get('expected_device_revision')!=device['revision']:raise Error('Hồ sơ tài sản đã đổi phiên bản',409)
            if not actor.get('operational') and device['state']=='CONFIRMED_SIM':raise Error('Hồ sơ đã chốt; tạo phiên bản nháp tài sản trước khi bổ sung Sổ',409)
            old=c.execute('SELECT * FROM logbook_supplements WHERE device_id=?',(device['device_id'],)).fetchone()
            rev=old['revision'] if old else 0
            if payload.get('expected_revision')!=rev:raise Error('Sổ đã đổi phiên bản; tải lại trước khi lưu',409)
            required(payload,'source_ref','reason')
            fields=payload.get('fields')
            if not isinstance(fields,dict) or set(fields)-set(SUPPLEMENT_FIELDS):raise Error('Trường bổ sung không hợp lệ')
            data=json.loads(old['data_json']) if old else {}
            for k,v in fields.items():data[k]=optional_text(v,k,10000)
            docmap=payload.get('document_map',json.loads(old['document_map_json']) if old else {})
            if not isinstance(docmap,dict) or set(docmap)-set(DOCUMENT_TYPES):raise Error('Loại tài liệu không hợp lệ')
            readable={x['id'] for x in self.registry._documents(c,actor,device['device_id'])}
            for k,v in docmap.items():
                if v is not None and (not isinstance(v,str) or v not in readable):raise Error('Tài liệu cần thuộc đúng thiết bị và phạm vi được phép',403)
            rev+=1;at=now()
            c.execute('INSERT INTO logbook_supplements VALUES(?,?,?,?,?,?,?) ON CONFLICT(device_id) DO UPDATE SET revision=excluded.revision,data_json=excluded.data_json,document_map_json=excluded.document_map_json,source_ref=excluded.source_ref,actor_id=excluded.actor_id,at=excluded.at',
                (device['device_id'],rev,js(data),js(docmap),payload['source_ref'],actor['id'],at))
            c.execute('INSERT INTO logbook_versions VALUES(?,?,?,?,?,?,?,?)',(device['device_id'],rev,js(data),js(docmap),payload['source_ref'],actor['id'],payload['reason'],at))
            audit(c,actor['id'],'LOGBOOK_FIELDS_SAVED','BOOK-'+device['device_id'],dict(old) if old else None,{'revision':rev,'fields':data,'source_ref':payload['source_ref'],'verified':False})
            return {'device_id':device['device_id'],'revision':rev,'verified':False}
        return self.registry._write(actor_id,'asset_edit','LOGBOOK_SAVE',payload,change)
    def add_entry(self,actor_id,payload):
        def change(c,actor):
            d=self.registry._device(c,actor,payload.get('device_id'));self.registry._require_active(d)
            if payload.get('expected_device_revision')!=d['revision']:raise Error('Hồ sơ đã đổi phiên bản',409)
            if not actor.get('operational') and d['state']=='CONFIRMED_SIM':raise Error('Hồ sơ đã chốt; cần tạo phiên bản nháp trước khi nhập lịch sử bổ sung',409)
            kind=payload.get('kind')
            from .maintenance import enabled as maintenance_enabled
            if kind=='MAINTENANCE' and maintenance_enabled(c):raise Error('Tạo lần thực hiện tại mục Bảo trì, bảo dưỡng; Sổ tự liên thông',409)
            if kind not in HISTORY_COLUMNS:raise Error('Loại lịch sử không hợp lệ')
            required(payload,'source_ref');values=payload.get('values')
            if not isinstance(values,dict) or set(values)-{k for k,_ in HISTORY_COLUMNS[kind]}:raise Error('Cột lịch sử không hợp lệ')
            if not any(isinstance(v,str) and v.strip() for v in values.values()):raise Error('Cần ít nhất một nội dung lịch sử')
            for k,v in values.items():optional_text(v,k,10000)
            rid=internal_id('BOOK-EVT');at=now()
            c.execute('INSERT INTO logbook_entries VALUES(?,?,?,?,?,?,?,?,?)',(rid,d['device_id'],d['revision'],kind,js(values),js(d['data']),payload['source_ref'],actor['id'],at))
            audit(c,actor['id'],'LOGBOOK_ENTRY_ADDED','BOOK-'+d['device_id'],None,{'id':rid,'kind':kind,'source_ref':payload['source_ref'],'verified':False})
            return {'id':rid,'device_id':d['device_id'],'verified':False}
        return self.registry._write(actor_id,'asset_edit','LOGBOOK_ADD_ENTRY',payload,change)
    def detail(self,actor_id,device_id,base):
        with self._read_slot():return self._detail(actor_id,device_id,base)

    def _detail(self,actor_id,device_id,base):
        actor,_=self._guard(actor_id,device_id)
        d=self.registry.detail(actor_id,device_id);x=d['data'];raw=d['source'].get('raw',{})
        with connect(self.db_path) as c:
            from .registry_schema import current_using_department
            from .asset_finance import can_read
            department=current_using_department(c,x)
            finance=can_read(c,actor,x)
            s=c.execute('SELECT * FROM logbook_supplements WHERE device_id=?',(device_id,)).fetchone()
            version_rows=c.execute('SELECT * FROM logbook_versions WHERE device_id=? ORDER BY revision',(device_id,)).fetchall()
            entries=c.execute('SELECT * FROM logbook_entries WHERE device_id=? ORDER BY rowid',(device_id,)).fetchall()
        extra=json.loads(s['data_json']) if s else {};docmap=json.loads(s['document_map_json']) if s else {}
        source_ref=s['source_ref'] if s else None
        fields=[]
        def add(key,label,value,origin):
            fields.append({'key':key,'label':label,'value':value,'source':origin,'status':'CHUA_XAC_MINH' if value not in (None,'') else 'CHUA_CO_DU_LIEU'})
        def opt(key,fallback=None,origin=None):
            if key in extra:return extra[key],source_ref
            return fallback,origin
        for key,label in [('device_name','Tên thiết bị'),('model','Model'),('serial_number','Số máy/Serial Number'),('manufacturer','Hãng sản xuất')]:add(key,label,x.get(key),x.get('source_ref') or 'Hồ sơ tài sản local')
        legacy_origin=raw.get('Xuất xứ',raw.get('Nước sản xuất'))
        canonical_origin=x.get('country_of_origin')
        for key,label in SUPPLEMENT_FIELDS.items():
            fallback={'origin':canonical_origin if canonical_origin not in (None,'') else legacy_origin,'manufacture_year':raw.get('Năm sản xuất'),'commissioned_at':str(x['commissioned_year']) if x.get('commissioned_year') is not None else None,'manager_position':raw.get('Chức vụ người phụ trách')}.get(key)
            value,origin=opt(key,fallback,x.get('source_ref'))
            add(key,label,value,origin)
            if key=='origin':
                sources=[]
                if canonical_origin not in (None,''):
                    sources.append({'kind':'REGISTRY','value':canonical_origin,'source_ref':x.get('source_ref'),'revision':d['revision']})
                if key in extra:
                    sources.append({'kind':'SUPPLEMENT','value':extra[key],'source_ref':source_ref,'revision':s['revision']})
                if legacy_origin not in (None,''):
                    sources.append({'kind':'SOURCE_RAW','value':legacy_origin,'source_ref':'Dữ liệu nguồn gốc của hồ sơ'})
                fields[-1].update(source_values=sources,source_conflict=len({js(item['value']) for item in sources})>1)
        manager=x.get('responsible_person_id_snapshot',{}).get('name') or x.get('source_responsible_person')
        add('using_department','Đơn vị sử dụng',department,'Liên kết đơn vị sử dụng hiện hành trong danh mục chung')
        add('direct_manager','Người quản lý trực tiếp',manager,'Snapshot danh mục/nguồn; không cấp quyền ứng dụng')
        documents=[];visible_docs={z['id']:z for z in d['documents']}
        for key,label in DOCUMENT_TYPES.items():
            ref=docmap.get(key);document=visible_docs.get(ref)
            documents.append({'key':key,'label':label,'document_id':ref if document else None,'document':document,'status':'CO_TAI_LIEU_CHUA_XAC_MINH' if document else 'CHUA_XAC_NHAN'})
        from .presentation import display_time
        histories={k:[] for k in HISTORY_COLUMNS}
        for row in entries:
            item=dict(row);values=json.loads(item.pop('data_json'));snapshot=json.loads(item.pop('snapshot_json'))
            if not finance:values.pop('value',None)
            source_values=copy.deepcopy(values)
            if 'time' in values:values['time']=display_time(values['time'])
            histories[row['kind']].append({**item,'values':values,'source_values':source_values,'snapshot':snapshot,'origin':'BO_SUNG_MO_PHONG_CHUA_XAC_MINH','verified':False})
        flow=d.get('cmms') or {'requests':[],'orders':[],'inspections':[],'releases':[],'handovers':[],'history':[]}
        from .certification import enabled as certification_enabled,Certification
        with connect(self.db_path) as c:
            from .operational import workflow_ready
            if certification_enabled(c) and workflow_ready(c,'certification_policy'):
                certification=Certification(self.registry).detail(actor_id,device_id)
                histories['INSPECTION']=[]
                for cert in certification['history']:
                    p=cert['payload'];confirmation=next((x for x in certification['confirmations'] if x['record_id']==cert['id']),None)
                    histories['INSPECTION'].append({'id':cert['id'],'origin':'CERTIFICATION_SHARED_KIEM_THU','verified':False,'source_ref':p.get('source_ref'),'predecessor_id':cert['predecessor_id'],'reason':cert['reason'],'values':{'time':p.get('performed_on'),'issued_on':p.get('issued_on'),'unit':p.get('organization'),'result':p.get('result'),'expiry':p.get('expires_on'),'certificate_number':p.get('number'),'scope':cert['scope'],'document_id':p.get('document_id'),'version_id':p.get('version_id'),'confirmation':confirmation}})
        from .maintenance import enabled as maintenance_enabled,Maintenance
        maintenance=None
        with connect(self.db_path) as c:
            from .operational import workflow_ready
            if maintenance_enabled(c) and workflow_ready(c,'maintenance_policy'):maintenance=Maintenance(self.registry).detail(actor_id,device_id)
        if maintenance:
            labels={'MAINTENANCE':'Bảo trì','SERVICING':'Bảo dưỡng','BOTH':'Bảo trì và bảo dưỡng'}
            statuses={'PLANNED':'Đã lập kế hoạch','IN_PROGRESS':'Đang thực hiện','COMPLETED':'Đã hoàn thành'}
            for record in maintenance['records']:
                p=record['payload']
                histories['MAINTENANCE'].append({'id':record['record_id'],'revision':record['revision'],
                    'origin':'MAINTENANCE_SHARED_KIEM_THU','verified':False,'source_ref':p.get('procedure_ref'),
                    'snapshot':record['device_snapshot']['data'],
                    'values':{'time':display_time(p.get('completed_on') or p.get('started_on')),
                        'type':(p.get('planned_work') or labels.get(p.get('kind'),'Công việc chưa xác định'))+' · '+statuses[p['status']],'parts':'; '.join(' '.join(str(v) for v in (x['name'],x.get('quantity'),x.get('unit')) if v is not None) for x in p['parts']),
                        'before':p.get('before_condition'),'after':p.get('after_result'),'unit':p.get('performer_unit'),
                        'performer':p.get('performer_name') or (record.get('presentation',{}).get('fields',{}).get('performed_by') or None),'user':None,
                        'value':(' '.join((p['cost_amount'],p.get('cost_currency') or '')) if p.get('cost_amount') is not None else None)}})
        requests={r['id']:r for r in flow['requests']};orders={o['id']:o for o in flow['orders']}
        initial_checks={i['id']:i['checker_id'] for i in flow['inspections'] if i['purpose']=='BAN_DAU'}
        repairs=[]
        for event in flow['history']:
            if event['action']!='FINISH':continue
            o=orders.get(event['entity_id']);r=requests.get(o['request_id']) if o else None
            if not o or not r:continue
            a=event.get('after') or {};before=event.get('before') or {}
            # F02 corrections replace initial_check_id, not the original notification recipient.
            recipient=next((e['actor_id'] for e in flow['history'] if
                (e['action']=='ACCEPT' and e['entity_id']==o['id']) or
                (e['action'] in ('F02_BAN_DAU_VA_DANH_GIA','TRIAGE') and e['entity_id']==r['id'])),None) or initial_checks.get(r.get('initial_check_id'))
            participants=list(dict.fromkeys(a.get('participants') or [event['actor_id']]))
            repairs.append((event,o,r,a,before,recipient,participants))
        from .account_metadata import actor_labels
        with connect(self.db_path) as c:
            names=actor_labels(c,[aid for _,_,r,_,_,recipient,participants in repairs for aid in [r['reporter_id'],recipient,*participants]])
        from .presentation import RecordPresenter
        presenter=RecordPresenter(None,names=names)
        for event,o,r,a,before,recipient,participants in repairs:
            report=next((f.get('payload',{}) for f in flow.get('forms',[]) if f['request_id']==r['id'] and f['stage']=='report'),{})
            accepted=next((e.get('after') or {} for e in flow['history'] if e['actor_id']==recipient and
                (e['action']=='ACCEPT' and e['entity_id']==o['id'] or e['action'] in ('F02_BAN_DAU_VA_DANH_GIA','TRIAGE') and e['entity_id']==r['id'])),{})
            refs={'reporter':presenter.actor(r['reporter_id'],report),'recipient':presenter.actor(recipient,accepted),
                  'performer':[presenter.actor(p,a) for p in participants],
                  'current_names':{aid:names[aid] for aid in {r['reporter_id'],recipient,*participants} if aid in names}}
            plan=next((e.get('after',{}).get('plan') for e in flow['history'] if e['entity_id']==o['id'] and e.get('after',{}).get('plan')),None)
            # No repair organization is recorded here; a device/person department is not that source.
            histories['REPAIR'].append({'id':'AUDIT-'+str(event['seq']),'origin':'CMMS_MO_PHONG','verified':False,'source_ref':o['id']+' / '+r['id'],'repair_revision':before.get('repair_revision',0)+1,
                'actor_ids':{'reporter':r['reporter_id'],'recipient':recipient,'performer':participants},'presentation':refs,
                'values':{'time':display_time(event['at']),'symptom':r['symptom'],'proposal':plan,'reporter':refs['reporter']['label'],'recipient':refs['recipient']['label'] if recipient else None,'unit':None,'performer':', '.join(p['label'] for p in refs['performer']),'parts':a.get('materials_reason'),'result':a.get('result'),'value':None}})
        from .presentation import present_records
        if any('presentation' not in h for h in flow['handovers']):
            with connect(self.db_path) as c:present_records(c,flow.get('forms',[]),flow.get('repair_events',[]),flow['handovers'],flow['history'])
        for h in flow['handovers']:
            view=h['presentation']
            form=next((f for f in flow.get('forms',[]) if f['id']==h['id'] and f['stage']=='handover'),None)
            technical_id=(form.get('payload') or {}).get('technical_confirmation_id') if form else None
            basis=h['release_id'] or technical_id or h['id']
            reason=('Nhận máy sau quy trình mô phỏng; '+h['release_id'] if h['release_id'] else
                    'Khoa tiếp nhận theo xác nhận kỹ thuật '+technical_id if technical_id else
                    'Tiếp nhận theo bản bàn giao '+h['id'])
            histories['HANDOVER'].append({'id':h['id'],'origin':'CMMS_TWO_PARTY' if technical_id and not h['release_id'] else 'CMMS_MO_PHONG',
                'verified':False,'source_ref':h['wo_id']+' / '+basis,'technical_confirmation_id':technical_id,'release_id':h['release_id'],
                'actor_ids':{'sender':view['sender']['id'],'receiver':h['receiver_id']},'recorded_at':h['recorded_at'],'presentation':view,
                'values':{'time':view['recorded_at'],'sender':view['sender']['label'],'receiver':view['receiver']['label'],'condition':h['notes'],'reason':reason}})
        support=[]
        with connect(self.db_path) as c:
            from .department import enabled
            if enabled(c):
                from .department_enquiries import projection
                from .service import decode
                events=[decode(r) for r in c.execute("SELECT * FROM department_events WHERE device_id=? AND kind IN ('enquiry','enquiry_update') ORDER BY rowid",(device_id,))]
                presenter=RecordPresenter(c,ids=[e['actor_id'] for e in events])
                for e in events:e['presentation']={'actor':presenter.actor(e['actor_id'],e.get('payload'))}
                support=projection(events)
        result={'device_id':device_id,'registry_revision':d['revision'],'supplement_revision':s['revision'] if s else 0,
            'mode':'LOCAL_TRIAL','verified':False,'template_sha256':TEMPLATE_SHA,'template_version':'v1.3',
            'qr_url':self._url(device_id,base) if actor.get('operational') or base.startswith(('http://127.0.0.1:','http://localhost:')) else None,'qr_is_authentication':False,'phone_scan_status':'AWAITING_PHONE_TEST' if actor.get('operational') else 'NOT_RUN_NO_APPROVED_INTERNAL_URL',
            'fields':fields,'supplement_fields':extra,'document_map':docmap,'documents':documents,'histories':histories,
            'support_requests':support,'repair_events':flow.get('repair_events',[]),'auto_updated_from':'CMMS_SHARED_RECORDS_AND_APPEND_ONLY_AUDIT',
            'history_columns':HISTORY_COLUMNS,'supplement_versions':[dict(r) for r in version_rows],
            'source':d['source'],'registry':d,'flow':flow,'maintenance':maintenance,'certification':d.get('certification'),'finance_visible':finance,'permissions':sorted(actor['permissions'])}
        self._recheck_projection(actor_id,device_id,result)
        return result
    def labels(self,actor_id,ids,base):
        """Legacy callers share the exact PDF used for preview and printing."""
        return self.labels_pdf(actor_id,ids,base)
    def labels_pdf(self,actor_id,ids,base,paper_width_mm=104,gap_mm=2):
        from .device_labels import label_pdf,validate_ids
        from .auth import operational
        from .presentation import department_reference
        from .department import scope_device
        validate_ids(ids)
        def current_rows():
            with connect(self.db_path) as c:
                c.execute('BEGIN')
                actor=self.registry.cmms.actor(c,actor_id,'registry_export')
                live=operational(c)
                rows=[]
                for did in ids:
                    d=self.registry._device(c,actor,did)
                    scope_device(c,actor,d['data'],'registry_export')
                    rows.append({**d['data'],'revision':d['revision'],
                        'department':department_reference(c,d['data'])['label'],
                        'qr_url':device_qr_url(did,base,live)})
                return rows
        with self._read_slot():
            rows=current_rows()
            result=label_pdf(rows,paper_width_mm,gap_mm)
            if current_rows()!=rows:raise Error('Dữ liệu tem đã thay đổi; tải lại PDF trước khi in',409)
            return result

    def export(self,actor_id,device_id,base,fmt):
        with self._read_slot():return self._export(actor_id,device_id,base,fmt)

    def _export(self,actor_id,device_id,base,fmt):
        self._guard(actor_id,device_id,'registry_export')
        data=self.detail(actor_id,device_id,base)
        if fmt=='json':payload=json.dumps(data,ensure_ascii=False,indent=2).encode();ctype='application/json; charset=utf-8'
        elif fmt=='docx':payload=export_docx(self.root/'sources/logbook-template-v1.3.docx',data);ctype='application/vnd.openxmlformats-officedocument.wordprocessingml.document'
        else:raise Error('Định dạng Sổ cần docx hoặc json')
        self._recheck_projection(actor_id,device_id,data)
        with connect(self.db_path) as c:
            c.execute('BEGIN IMMEDIATE');actor=self.registry.cmms.actor(c,actor_id,'registry_export')
            device=self.registry._device(c,actor,device_id)
            from .department import scope_device
            scope_device(c,actor,device['data'],'registry_export')
            from .asset_finance import can_read
            if data['finance_visible'] and not can_read(c,actor,device['data']):
                raise Error('Quyền đọc tài chính đã đổi; tải lại',403)
            from .scoped_read import check_references
            check_references(c,self.registry,actor,device_id,[{'document_id':did} for did in self._projection_documents(data)])
            audit(c,actor_id,'LOGBOOK_EXPORT','BOOK-'+device_id,None,{'format':fmt,'registry_revision':data['registry_revision'],'supplement_revision':data['supplement_revision'],'mode':'LOCAL_TRIAL','template_sha256':TEMPLATE_SHA})
        return payload,ctype,'so-ly-lich-'+device_id+'.'+fmt

NS={'w':'http://schemas.openxmlformats.org/wordprocessingml/2006/main','a':'http://schemas.openxmlformats.org/drawingml/2006/main'}
W='{'+NS['w']+'}'
def text_of(node):return ''.join(node.xpath('.//w:t/text()',namespaces=NS))
def set_text(p,text):
    # Preserve paragraph/run properties, drawings and bookmarks. Change text only.
    texts=p.xpath('./w:r/w:t',namespaces=NS)
    if texts:
        texts[0].text=str(text);texts[0].set('{http://www.w3.org/XML/1998/namespace}space','preserve')
        for t in texts[1:]:t.text=''
    else:
        r=E.SubElement(p,W+'r');t=E.SubElement(r,W+'t');t.text=str(text)
    for r in p.findall(W+'r'):
        for br in r.findall(W+'br'):r.remove(br)
def cover_value(value,section,limit=44,label=''):
    """Keep the fixed cover legible; the complete value is printed in I or II."""
    v='' if value is None else str(value)
    width=sum(1.0 if c in 'MW@' else .3 if c in 'ilI.,:; !|' else .75 if c.isupper() else .55 for c in label+v)*14
    return v if len(v)<=limit and width<=405 and not any(c in v for c in '\r\n\t') else 'Xem mục '+section

def hyperlink(p,label,relationship_id):
    # Text remains clickable in Word and in the supported PDF conversion.
    set_text(p,'')
    link=E.SubElement(p,W+'hyperlink')
    link.set('{http://schemas.openxmlformats.org/officeDocument/2006/relationships}id',relationship_id)
    run=E.SubElement(link,W+'r');props=E.SubElement(run,W+'rPr')
    E.SubElement(props,W+'rFonts',{W+'ascii':'Times New Roman',W+'hAnsi':'Times New Roman'})
    E.SubElement(props,W+'sz',{W+'val':'20'});E.SubElement(props,W+'color',{W+'val':'000000'})
    E.SubElement(props,W+'u',{W+'val':'single'});E.SubElement(run,W+'t').text=label

def document_checkbox(cell,present):
    # A filled square means a linked file exists, never that its contents are verified.
    for sym in cell.findall('.//w:sym',NS):
        run=sym.getparent();run.remove(sym)
        props=run.find(W+'rPr')
        if props is None:props=E.SubElement(run,W+'rPr')
        fonts=props.find(W+'rFonts')
        if fonts is None:fonts=E.SubElement(props,W+'rFonts')
        for attr in ('ascii','hAnsi','eastAsia','cs'):fonts.set(W+attr,'DejaVu Sans')
        E.SubElement(run,W+'t').text='■' if present else '□'

def plain_run(run,size=26):
    props=run.find(W+'rPr')
    if props is None:props=E.Element(W+'rPr');run.insert(0,props)
    else:run.remove(props);run.insert(0,props)
    for tag in ('rFonts','b','bCs','i','iCs','color','sz','szCs'):
        for child in props.findall(W+tag):props.remove(child)
    E.SubElement(props,W+'rFonts',{W+'ascii':'Times New Roman',W+'hAnsi':'Times New Roman',W+'eastAsia':'Times New Roman'})
    E.SubElement(props,W+'color',{W+'val':'000000'})
    E.SubElement(props,W+'sz',{W+'val':str(size)});E.SubElement(props,W+'szCs',{W+'val':str(size)})
    # Explicitly override any inherited bold/italic style.
    for tag in ('b','bCs','i','iCs'):E.SubElement(props,W+tag,{W+'val':'0'})

def set_field(p,label,value):
    set_text(p,label.rstrip())
    if value is not None:
        run=E.SubElement(p,W+'r');plain_run(run,28)
        E.SubElement(run,W+'t',{'{http://www.w3.org/XML/1998/namespace}space':'preserve'}).text=' '+str(value)

def export_docx(template,data):
    source=template.read_bytes()
    if hashlib.sha256(source).hexdigest()!=TEMPLATE_SHA:raise Error('Mẫu v1.3 không khớp SHA; chặn xuất để giữ nguồn',409)
    values={f['key']:f['value'] for f in data['fields']};x=data['registry']['data']
    origin=next((f for f in data['fields'] if f['key']=='origin'),None)
    if origin and origin.get('source_conflict'):
        labels={'REGISTRY':'Danh mục tài sản','SUPPLEMENT':'Sổ bổ sung','SOURCE_RAW':'Nguồn gốc'}
        alternatives='; '.join(labels.get(s['kind'],s['kind'])+': '+('Chưa xác nhận' if s['value'] in (None,'') else str(s['value'])) for s in origin['source_values'])
        values['origin']=('Chưa xác nhận' if origin['value'] in (None,'') else str(origin['value']))+' — Có sai khác nguồn. '+alternatives
    qr_url=data.get('qr_url');live=bool(qr_url and urlparse(qr_url).scheme=='https')
    with zipfile.ZipFile(io.BytesIO(source)) as z:
        tree=E.fromstring(z.read('word/document.xml'));body=tree.find(W+'body');paras=body.findall(W+'p')
        rels=E.fromstring(z.read('word/_rels/document.xml.rels'))
        from .branding import organization
        for label in tree.iter(W+'t'):
            if label.text=='[CMMS_ORG]':label.text=organization()
        relation_id='rIdLogbookDevice'
        if qr_url:
            E.SubElement(rels,'{http://schemas.openxmlformats.org/package/2006/relationships}Relationship',
                Id=relation_id,Type='http://schemas.openxmlformats.org/officeDocument/2006/relationships/hyperlink',
                Target=qr_url,TargetMode='External')
        # Both Word modern drawing and compatibility textbox receive identical content.
        cover_map={'Tên thiết bị: ':('device_name','I'),'Model: ':('model','I'),
            'Hãng sản xuất: ':('manufacturer','I'),'Số máy/Serial Number: ':('serial_number','I'),
            'Khoa/Phòng: ':('using_department','II'),'Người phụ trách: ':('direct_manager','II')}
        for box in tree.findall('.//w:txbxContent',NS):
            for p in box.findall('.//w:p',NS):
                original=text_of(p)
                if original in cover_map:
                    key,section=cover_map[original];set_text(p,original+cover_value(values.get(key),section,label=original))
                elif original.startswith('Mã tài sản:'):set_text(p,'Mã tài sản: '+cover_value(x.get('asset_code'),'I',60,'Mã tài sản: '))
                elif original=='QR MINH HỌA CHƯA GẮN THIẾT BỊ':
                    set_text(p,'QR HỒ SƠ THIẾT BỊ' if live else 'QR THỬ LOCAL' if qr_url else 'CHƯA GẮN THIẾT BỊ')
                elif original=='Phần mềm thay bằng QR của thiết bị khi xuất sổ.':
                    if qr_url:hyperlink(p,'Mở Sổ thiết bị · Đăng nhập theo quyền' if live else 'Mở Sổ thử · Chỉ dùng trên máy kiểm thử',relation_id)
                    else:set_text(p,'QR được tạo khi xuất Sổ của thiết bị.')
        if x.get('record_kind')=='SYSTEM':
            extra=E.Element(W+'p');set_text(extra,'CẤU THÀNH HỆ THỐNG · '+str(x.get('composition_source_ref') or 'Chưa xác nhận'));body.insert(len(body)-1,extra)
            for component in x.get('components',[]):
                labels={'name':'Tên thành phần','model':'Model','manufacturer':'Hãng','country_of_origin':'Xuất xứ','unit':'Đơn vị tính','quantity':'Số lượng đã đối soát','quantity_raw':'Số lượng nguồn','source_ref':'Nguồn thành phần','quantity_reconciliation_ref':'Căn cứ xử lý sai khác','change_reason':'Lý do thay đổi / ngừng'}
                for key,label in labels.items():
                    extra=E.Element(W+'p');set_text(extra,label+': '+str(component.get(key) if component.get(key) is not None else 'Chưa xác nhận'));body.insert(len(body)-1,extra)
                extra=E.Element(W+'p');set_text(extra,'Serial: '+ '\n'.join(component['serials'])+'\n'+('Hiện hành' if component['active'] else 'Đã ngừng')+' · '+('Đã đối soát' if component['verification_status']=='VERIFIED' else 'Cần đối soát'));body.insert(len(body)-1,extra)
        field_positions={15:'device_name',16:'model',17:'serial_number',18:'manufacturer',19:'origin',20:'manufacture_year',21:'commissioned_at',22:'warranty_expires_at',23:'accessories',27:'temperature',28:'humidity',29:'input_power',30:'power_consumption',31:'continuous_runtime',32:'maintenance_interval',33:'other_parameters',34:'usage_cautions',36:'using_department',37:'department_head',38:'direct_manager',39:'manager_qualification',40:'manager_position',41:'department_received_at',42:'department_notes'}
        for pos,key in field_positions.items():
            p=paras[pos-1];label=text_of(p);v=values.get(key)
            if 36<=pos<=42:label=re.sub(r'^\d+\.',str(pos-35)+'.',label)
            set_field(p,label,v)
        # Asset code has no numbered source field. Provide its full printed occurrence
        # directly in section I whenever it cannot fit on the cover.
        asset_code=x.get('asset_code')
        if asset_code is not None and cover_value(asset_code,'I',60,'Mã tài sản: ')!=str(asset_code):
            p=copy.deepcopy(paras[14]);set_field(p,'Mã tài sản:',asset_code)
            body.insert(body.index(paras[14]),p)
        tables=body.findall(W+'tbl')
        visible_documents={d['key']:d for d in data['documents']}
        for cell,key in zip(tables[0].xpath('./w:tr/w:tc',namespaces=NS),DOCUMENT_TYPES):
            document_checkbox(cell,bool(visible_documents.get(key,{}).get('document')))
        # Explain filled marks only when used; the empty reusable form makes no claim.
        if any(d.get('document') for d in data['documents']):
            p=copy.deepcopy(paras[23]);set_text(p,'■ Có tệp liên kết, chưa xác minh nội dung; □ Chưa xác nhận.')
            body.insert(body.index(tables[0])+1,p)
        for table,kind in zip(tables[1:],['MAINTENANCE','REPAIR','HANDOVER']):
            rows=table.findall(W+'tr');header=rows[0];blank_row=copy.deepcopy(rows[1])
            hp=header.find(W+'trPr')
            if hp is None:hp=E.Element(W+'trPr');header.insert(0,hp)
            if hp.find(W+'tblHeader') is None:E.SubElement(hp,W+'tblHeader')
            if kind=='HANDOVER':
                cell=header.findall(W+'tc')[1];set_text(cell.findall(W+'p')[0],'Giờ xác nhận bàn giao')
            records=data['histories'][kind]
            for i,record in enumerate(records):
                if i+1>=len(rows):row=copy.deepcopy(blank_row);table.append(row);rows.append(row)
                row=rows[i+1]
                for h in row.findall('./w:trPr/w:trHeight',NS):h.set(W+'hRule','atLeast')
                # Keep ordinary records together; allow unusually tall rows to flow
                # across pages rather than clipping or forcing tiny type.
                row_values=[str(i+1)]+[record['values'].get(k) for k,_ in HISTORY_COLUMNS[kind]]
                for cell,val in zip(row.findall(W+'tc'),row_values):
                    for no_wrap in cell.findall('./w:tcPr/w:noWrap',NS):no_wrap.getparent().remove(no_wrap)
                    ps=cell.findall(W+'p');set_text(ps[0],'' if val is None else str(val))
                    for p in ps[1:]:set_text(p,'')
                    for run in cell.findall('.//w:r',NS):plain_run(run)
                widths=[int(c.find('./w:tcPr/w:tcW',NS).get(W+'w','1000'))/20 for c in row.findall(W+'tc')]
                estimated=max((sum(max(1,(len(line)*9+max(w-10,20)-1)//max(w-10,20)) for line in str(v or '').split('\n')) for v,w in zip(row_values,widths)),default=0)
                rp=row.find(W+'trPr')
                if rp is None:rp=E.Element(W+'trPr');row.insert(0,rp)
                for keep in rp.findall(W+'cantSplit'):rp.remove(keep)
                if estimated<=20:E.SubElement(rp,W+'cantSplit')
            if records:
                if len(rows)<len(records)+2:
                    row=copy.deepcopy(blank_row);table.append(row);rows.append(row)
                for row in rows[len(records)+2:]:table.remove(row)
                # A standalone page-break paragraph may spill onto an otherwise empty
                # page after a long table. Put the break on the next heading instead.
                next_heading={'MAINTENANCE':paras[45],'REPAIR':paras[49]}.get(kind)
                if next_heading is not None:
                    between=list(body)[body.index(table)+1:body.index(next_heading)]
                    for p in between:
                        if p.tag==W+'p' and not text_of(p) and not p.findall('.//w:sectPr',NS):body.remove(p)
                    pp=next_heading.find(W+'pPr')
                    if pp is None:pp=E.Element(W+'pPr');next_heading.insert(0,pp)
                    if pp.find(W+'pageBreakBefore') is None:pp.insert(0,E.Element(W+'pageBreakBefore'))
        # Standard output ends after the source sections. Provenance, versions, raw
        # finance, attachments and workflow history stay in permission-filtered JSON/detail.
        xml=E.tostring(tree,encoding='UTF-8',xml_declaration=True,standalone=True)
        relxml=E.tostring(rels,encoding='UTF-8',xml_declaration=True,standalone=True)
        if qr_url:qr=qr_png(qr_url)
        else:
            blank=io.BytesIO();Image.new('RGB',(32,32),'white').save(blank,format='PNG');qr=blank.getvalue()
        out=io.BytesIO()
        with zipfile.ZipFile(out,'w',zipfile.ZIP_DEFLATED) as dest:
            replacements={'word/document.xml':xml,'word/_rels/document.xml.rels':relxml,'word/media/image2.png':qr}
            for entry in z.infolist():dest.writestr(entry,replacements.get(entry.filename,z.read(entry.filename)))
        return out.getvalue()
