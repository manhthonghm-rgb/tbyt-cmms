"""Local simulated asset dossier, independent raw codes, immutable versions and files."""
import base64
import csv
import hashlib
import io
import json
import re
import threading
import zipfile
from datetime import date
from decimal import Decimal, InvalidOperation
import openpyxl

from .db import audit, connect, js, now
from .registry_schema import fingerprint, internal_id, repair_data_matches
from .service import Error, Service, identifier, required, timestamp
from .quantity import POLICY,canonical_quantity,assess_quantity,quantity_records,quantity_review,record_quantity
from .storage import Storage, safe_name
from . import asset_finance, composition, draft_finance

FIELDS=('asset_code','bhxh_code','asset_code_verified','bhxh_code_verified','verification_ref',
        'device_name','site','model','serial_number','manufacturer','device_unit','device_quantity',
        'commissioned_year','managing_department_id','using_department_id','device_location',
        'responsible_person_id','operating_condition','notes','source_ref','formation_source',
        'country_of_origin','standard_device_name','standard_name_source_ref',
        'record_kind','composition_source_ref','components')
CODE_FIELDS=('asset_code','bhxh_code')
CODE_POLICY='RAW_CODES_ASSET_UNIQUE_BHXH_SHARED_V1'
FILTER_SOURCES={'managing_department_id':'source_managing_department',
                'using_department_id':'source_using_department',
                'responsible_person_id':'source_responsible_person'}
FILTER_FIELDS=(*FILTER_SOURCES,'operating_condition','site')
FILTER_MISSING='__MISSING__'
LINK_KINDS={'HO_SO','TAI_CHINH','QUYET_DINH','BAN_GIAO','BAO_TRI','SUA_CHUA','KIEM_DINH','HIEU_CHUAN'}
HEADERS={'Mã tài sản':'asset_code','Mã BHXH':'bhxh_code','Tên thiết bị':'device_name','Tên cơ sở':'site',
         'Model':'model','Serial':'serial_number','Hãng sản xuất':'manufacturer','Đơn vị tính':'device_unit',
         'Vị trí thiết bị':'device_location','Tình trạng hoạt động ghi nhận':'operating_condition',
         'Nguồn đối chiếu dữ liệu':'source_ref','Ghi chú thiếu hoặc sai khác':'notes','Mã thiết bị cũ':'legacy_device_code',
         'Số lượng':'device_quantity','quantity':'device_quantity',
         'Xuất xứ':'country_of_origin','Tên thiết bị theo định mức':'standard_device_name',
         'Căn cứ tên theo định mức':'standard_name_source_ref','Năm đưa vào sử dụng':'commissioned_year',
         'components_json':'components'}

def optional_text(value,field,limit=10000):
    if value is not None and (not isinstance(value,str) or len(value)>limit):
        raise Error('Trường phải là chuỗi nguyên văn hoặc NULL: '+field)
    return value

def csv_cell(value):
    """Escape spreadsheet formulas at the CSV boundary, never in stored data."""
    if isinstance(value,str) and value.lstrip().startswith(('=','+','-','@')):
        return "'"+value
    return value if value is not None else ''


def optional_date(value,field):
    if value in (None,''):return None
    if not isinstance(value,str):raise Error('Ngày cần chuỗi YYYY-MM-DD: '+field)
    try:
        if date.fromisoformat(value).isoformat()!=value:raise ValueError()
    except ValueError:raise Error('Ngày không hợp lệ: '+field)
    return value

def _scope_key(data):
    site,department=data.get('site'),data.get('using_department_id')
    if (site is None or type(site) is str) and (department is None or type(department) is str):return (site,department)
    return js([site,department])

class Registry:
    READ_QUEUE_SECONDS=5
    def __init__(self,db_path,storage=None):
        self.db_path=db_path;self.cmms=Service(db_path,storage);self.storage=storage
        self._projection_lock=threading.RLock()
        if self.storage is None:
            with connect(db_path) as conn:
                ready=conn.execute("SELECT 1 FROM sqlite_master WHERE name='storage_meta'").fetchone()
            if ready:self.storage=Storage(db_path)
        self.cmms.storage=self.storage

    def _device(self,conn,actor,device_id):
        identifier(device_id,'device_id')
        row=conn.execute('SELECT * FROM registry_devices WHERE device_id=?',(device_id,)).fetchone()
        if not row:raise Error('Không tìm thấy hồ sơ tài sản',404)
        result=dict(row);result['data']=json.loads(result.pop('data_json'));result['source']=json.loads(result.pop('source_json'))
        if actor['site'] and result['data'].get('site')!=actor['site']:
            raise Error('Tài sản ngoài phạm vi cơ sở được cấp',403)
        from .department import scope_device
        scope_device(conn,actor,result['data'])
        return result

    @staticmethod
    def _require_active(device):
        if device['state']=='CANCELLED':
            raise Error('Hồ sơ đã hủy nháp; chỉ được xem lịch sử hoặc khôi phục có xác nhận',409)
        return device

    def _cancellation_blocker(self,conn,device):
        """Fail closed on history gaps and every known/future device-linked table."""
        if device['state'] not in ('DRAFT','CANCELLED'):return 'Chỉ hồ sơ nháp chưa từng chốt mới được hủy'
        if device['legacy_asset_id']:return 'Hồ sơ đã liên kết tài sản nghiệp vụ; không được hủy nháp'
        did=device['device_id']
        if conn.execute('SELECT 1 FROM assets WHERE id=? OR source_code=?',(did,did)).fetchone():
            return 'Đã có tài sản nghiệp vụ liên quan; cần đối soát'
        versions=conn.execute('SELECT * FROM registry_versions WHERE device_id=? ORDER BY revision',(did,)).fetchall()
        if (not versions or [v['revision'] for v in versions]!=list(range(1,device['revision']+1))
            or versions[-1]['state']!=device['state'] or versions[-1]['data_hash']!=fingerprint(device['data'])
            or any(v['data_hash']!=fingerprint(json.loads(v['data_json'])) for v in versions)):
            return 'Lịch sử phiên bản chưa đủ hoặc không khớp; cần đối soát trước'
        if any(v['state'] not in ('DRAFT','CANCELLED') for v in versions):return 'Hồ sơ đã từng chốt; không được hủy nháp'
        if versions[0]['state']!='DRAFT':return 'Không xác minh được hồ sơ nháp gốc'
        for row in conn.execute('SELECT action FROM audit WHERE entity_id=?',('REG-'+did,)):
            if row['action'] not in ('REGISTRY_SAVE','REGISTRY_CANCEL_DRAFT','REGISTRY_RESTORE_DRAFT','REGISTRY_QUANTITY_POLICY'):
                return 'Hồ sơ đã có lịch sử nghiệp vụ; không được hủy nháp'
        allowed={'registry_devices','registry_versions','registry_quantity_sources'}
        financial_sources=conn.execute('SELECT values_json FROM registry_finance_sources WHERE device_id=?',(did,)).fetchall()
        if financial_sources and all(draft_finance.is_draft(json.loads(r[0])) for r in financial_sources):
            allowed.add('registry_finance_sources')
        tables=[r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type='table' AND name NOT LIKE 'sqlite_%'")]
        for table in tables:
            if table in allowed:continue
            quoted='"'+table.replace('"','""')+'"'
            cols={r['name'] for r in conn.execute('PRAGMA table_info('+quoted+')')}
            if 'device_id' in cols and conn.execute('SELECT 1 FROM '+quoted+' WHERE device_id=? LIMIT 1',(did,)).fetchone():
                if table=='department_events':
                    from .preliminary import cancellation_events
                    if cancellation_events(conn,did):continue
                return 'Hồ sơ đã có liên kết hoặc phát sinh nghiệp vụ; giữ nguyên để đối soát'
        return None

    def _cancellation_access(self,conn,actor,device):
        from .department import scope_device
        try:
            self.cmms.actor(conn,actor['id'],'asset_edit')
            scope_device(conn,actor,device['data'],'asset_edit')
        except Error:return {'can_cancel':False,'can_restore':False,'blocked_reason':'Không có quyền sửa hồ sơ trong phạm vi này'}
        reason=self._cancellation_blocker(conn,device)
        if device['state']=='CANCELLED' and not reason and self._conflicts(conn,device['data'],device['device_id']):
            reason='Mã tài sản đang xung đột; cần đối soát trước khi khôi phục'
        return {'can_cancel':not reason and device['state']=='DRAFT','can_restore':not reason and device['state']=='CANCELLED','blocked_reason':reason}

    def _change_draft_state(self,actor_id,payload,restore=False):
        operation='RESTORE_DRAFT' if restore else 'CANCEL_DRAFT'
        def change(conn,actor):
            old=self._device(conn,actor,payload.get('device_id'))
            if type(payload.get('expected_revision')) is not int or payload['expected_revision']!=old['revision']:
                raise Error('Hồ sơ đã đổi; tải lại trước khi hủy hoặc khôi phục',409)
            if payload.get('confirmed') is not True:raise Error('Cần xác nhận rõ thao tác hủy hoặc khôi phục nháp')
            reason=optional_text(payload.get('reason'),'reason',2000)
            if not isinstance(payload.get('reason'),str) or not payload['reason'].strip():raise Error('Cần ghi lý do hủy hoặc khôi phục nháp')
            expected='CANCELLED' if restore else 'DRAFT'
            if old['state']!=expected:raise Error('Trạng thái hồ sơ không phù hợp thao tác; tải lại',409)
            blocked=self._cancellation_blocker(conn,old)
            if blocked:raise Error(blocked,409)
            if restore and self._conflicts(conn,old['data'],old['device_id']):raise Error('Mã tài sản đang xung đột; không khôi phục đè hồ sơ khác',409)
            state='DRAFT' if restore else 'CANCELLED';revision=old['revision']+1;at=now()
            # Do not normalize, rebuild, or reinterpret stored source/accounting data.
            changed=conn.execute('UPDATE registry_devices SET revision=?,state=? WHERE device_id=? AND revision=? AND state=?',
                                 (revision,state,old['device_id'],old['revision'],expected))
            if changed.rowcount!=1:raise Error('Hồ sơ đã đổi; tải lại',409)
            raw=conn.execute('SELECT data_json FROM registry_devices WHERE device_id=?',(old['device_id'],)).fetchone()[0]
            conn.execute('INSERT INTO registry_versions VALUES(?,?,?,?,?,?,?,?)',(old['device_id'],revision,state,raw,fingerprint(old['data']),actor['id'],payload['reason'],at))
            result={'device_id':old['device_id'],'revision':revision,'state':state,'recorded_at':at,'actor_id':actor['id'],'reason':payload['reason']}
            audit(conn,actor['id'],'REGISTRY_'+operation,'REG-'+old['device_id'],{'revision':old['revision'],'state':old['state']},result)
            return result
        return self._write(actor_id,'asset_edit',operation,payload,change)

    def cancel_draft(self,actor_id,payload):return self._change_draft_state(actor_id,payload)

    def restore_draft(self,actor_id,payload):return self._change_draft_state(actor_id,payload,restore=True)

    def _import_current_status(self,conn,actor,result):
        # Preserve the immutable original receipt; report current state separately.
        current=[]
        for item in (result or {}).get('results',[]):
            if item.get('device_id'):
                device=self._device(conn,actor,item['device_id'])
                current.append({'device_id':device['device_id'],'state':device['state'],'revision':device['revision'],
                                'status':'ALREADY_IMPORTED_CANCELLED' if device['state']=='CANCELLED' else 'ALREADY_IMPORTED'})
        return {**result,'current_devices':current} if any(x['state']=='CANCELLED' for x in current) else result

    def _write(self,actor_id,permission,operation,payload,fn,receipt_guard=None,receipt_filter=None,receipt_hydrate=False):
        if not isinstance(payload,dict):
            raise Error('Payload thao tác phải là đối tượng')
        key=identifier(payload.get('request_key'),'request_key')
        for field in ['device_id','id','document_id','batch_id','request_id','entity_id']:
            if field in payload and payload[field] is not None:identifier(payload[field],field)
        digest=fingerprint([operation,payload])
        with connect(self.db_path) as conn:
            conn.execute('BEGIN IMMEDIATE')
            from .auth import check_write
            check_write(conn,payload)
            effective_permission=permission(conn,actor_id) if callable(permission) else permission
            actor=self.cmms.actor(conn,actor_id,effective_permission)
            if payload.get('repair_context') is not None:
                context=self.cmms.file_context(conn,actor,payload['repair_context'])
                if conn.execute("SELECT 1 FROM requests WHERE id=? AND status='VOIDED'",(context['request_id'],)).fetchone():
                    raise Error('Phiếu đã hủy hiệu lực; không thay đổi tệp nghiệp vụ',409)
            from .department import scope_device
            ids=[payload['device_id']] if payload.get('device_id') else []
            ids.extend(item['device_id'] for item in payload.get('devices',[]) if isinstance(item,dict) and item.get('device_id'))
            if payload.get('document_id'):
                ids.extend(r[0] for r in conn.execute('SELECT device_id FROM document_asset_links WHERE document_id=?',(payload['document_id'],)))
            if payload.get('version_id'):
                ids.extend(r[0] for r in conn.execute('SELECT l.device_id FROM document_asset_links l JOIN document_versions v ON l.document_id=v.document_id WHERE v.id=?',(payload['version_id'],)))
            for device_id in ids:
                device=self._device(conn,actor,device_id)
                scope_device(conn,actor,device['data'],effective_permission)
                if operation not in ('RESTORE_DRAFT','CANCEL_DRAFT'):self._require_active(device)
            from .lifecycle import guard_write
            guard_write(conn,operation,payload,actor)
            if operation!='DEPARTMENT_void_report':
                for target in (payload.get('request_id'),payload.get('entity_id')):
                    voided=conn.execute("SELECT id,asset_id FROM requests WHERE (id=? OR id IN (SELECT request_id FROM work_orders WHERE id=?)) AND status='VOIDED'",(target,target)).fetchone() if target else None
                    if voided:
                        devices=conn.execute('SELECT device_id FROM registry_devices WHERE legacy_asset_id=? UNION SELECT device_id FROM department_events WHERE request_id=? AND device_id IS NOT NULL',(voided['asset_id'],voided['id'])).fetchall()
                        if not devices:raise Error('Không xác minh được phạm vi phiếu; cần đối soát',403)
                        for row in devices:
                            device=self._device(conn,actor,row['device_id'])
                            scope_device(conn,actor,device['data'],'report' if effective_permission=='complete_f01' else effective_permission)
                        raise Error('Phiếu đã hủy hiệu lực; chỉ xem lịch sử',409)
            old=conn.execute('SELECT * FROM mutation_receipts WHERE actor_id=? AND request_key=?',(actor_id,key)).fetchone()
            if old:
                guarded=receipt_guard(conn,actor) if receipt_guard else None
                if old['request_hash']!=digest:raise Error('Mã gửi lại đã dùng cho nội dung khác',409)
                result=guarded if receipt_hydrate and guarded is not None else json.loads(old['result_json'])
                if isinstance(result,dict) and result.get('device_id'):
                    device=self._device(conn,actor,result['device_id'])
                    if operation not in ('CANCEL_DRAFT','RESTORE_DRAFT'):self._require_active(device)
                if isinstance(result,dict) and result.get('document_id'):
                    # A replay of unlink may legitimately have no active links. Recheck
                    # current scope against original associations without reopening bytes.
                    for link in conn.execute('SELECT device_id FROM document_asset_links WHERE document_id=?',(result['document_id'],)):self._device(conn,actor,link[0])
                if operation in ('IMPORT_COMMIT','IMPORT_PREVIEW'):
                    if operation=='IMPORT_COMMIT':result=self._import_current_status(conn,actor,result)
                    else:
                        batch=conn.execute('SELECT * FROM registry_imports WHERE id=?',(result.get('batch_id'),)).fetchone()
                        if batch and batch['state']=='COMMITTED':result={**result,'import_state':'COMMITTED','committed':self._import_current_status(conn,actor,json.loads(batch['committed_json']))}
                return result
            result=fn(conn,actor)
            from .repair_workflow import Workflow
            # Parts history is independent of repair closure and clinical release.
            if not operation.startswith('PARTS_') and operation not in ('CANCEL_DRAFT','RESTORE_DRAFT','ASSIGNMENT_ROUTE_EXISTING','NOTES_PROPOSAL','DEPARTMENT_ENQUIRY') and not (operation=='SAVE' and payload.get('notes_proposal_id')):Workflow(self.cmms).reconcile(conn)
            conn.execute('INSERT INTO mutation_receipts VALUES(?,?,?,?,?)',(actor_id,key,digest,js(receipt_filter(result) if receipt_filter else result),now()))
            return result

    def _validate_data(self,conn,data,current=None):
        if not isinstance(data,dict) or set(data)-set(FIELDS):raise Error('Trường hồ sơ không hợp lệ; device_id không được sửa')
        result=dict(current if current is not None else {field:(False if field.endswith('_verified') else 1 if field=='device_quantity' else None) for field in FIELDS if field not in ('record_kind','composition_source_ref','components')})
        for field in FIELDS:
            if field not in data:continue
            value=data[field]
            if field=='components':
                value=composition.validate(value,(current or {}).get('components') or [])
            elif field=='record_kind':
                if value!='SYSTEM':raise Error('Chỉ nhận loại hệ thống có căn cứ; không tự phân loại hồ sơ cũ')
            elif field in ['asset_code_verified','bhxh_code_verified']:
                if not isinstance(value,bool):raise Error('Cờ xác minh phải là boolean: '+field)
            elif field=='device_quantity':
                value=canonical_quantity(value)
            elif field=='commissioned_year':
                if value is not None and (type(value)!=int or not 1000<=value<=9999):raise Error('Năm sử dụng cần năm bốn chữ số hoặc NULL')
            else:optional_text(value,field,256 if field in CODE_FIELDS else 10000)
            result[field]=value
        result['device_quantity']=canonical_quantity(result.get('device_quantity',1))
        required(result,'device_name','site')
        from .auth import operational
        if not operational(conn) and result['site'] not in ['CS1','CS2']:raise Error('Cơ sở cần chọn CS1 hoặc CS2 trong pilot')
        for field,kind in [('managing_department_id','department'),('using_department_id','department'),('responsible_person_id','person')]:
            rid=result.get(field)
            if rid:
                identifier(rid,field)
                row=conn.execute('SELECT * FROM catalog_records WHERE id=? AND kind=?',(rid,kind)).fetchone()
                if not row:raise Error('Liên kết danh mục không hợp lệ: '+field)
                if not row['selectable'] and (current or {}).get(field)!=rid:raise Error('Danh mục đã ngừng chọn mới: '+field,409)
                result[field+'_snapshot']={'id':rid,'name':row['name'],'code':row['code'],'revision':row['revision'],'data':json.loads(row['data_json'])}
            else:result.pop(field+'_snapshot',None)
        # Correcting a code invalidates its old verification; confirmation needs fresh evidence.
        if current:
            for field in CODE_FIELDS:
                if current.get(field)!=result.get(field):result[field+'_verified']=False
        if result.get('components') is not None and result.get('record_kind')!='SYSTEM':raise Error('Cấu thành cần hồ sơ hệ thống')
        return result

    def _conflicts(self,conn,data,device_id=None):
        conflicts=[]
        for row in conn.execute('SELECT device_id,data_json FROM registry_devices WHERE device_id<>?',(device_id or '',)):
            other=json.loads(row['data_json'])
            # BHXH is independent and may be shared by distinct devices.
            field='asset_code'
            if data.get(field) and data[field]==other.get(field):conflicts.append({'field':field,'device_id':row['device_id'],'value':data[field]})
        return conflicts

    def _warnings(self,conn,data,device_id=None,actor=None,counts=None):
        code=data.get('bhxh_code')
        if not isinstance(code,str) or not code.strip():return []
        matches=max(0,counts.get(code,0)-1) if counts is not None else 0
        if counts is None and actor and getattr(conn,'authority_read_facts',None) is not None:
            rows=conn.execute('SELECT data_json FROM registry_devices WHERE device_id<>?',(device_id or '',))
            decoded=((row,json.loads(row['data_json'])) for row in rows)
            duplicates=((row,other) for row,other in decoded if other.get('bhxh_code')==code)
            matches=sum(1 for _ in self._scoped_records(conn,actor,duplicates))
        elif counts is None:
            for row in conn.execute('SELECT data_json FROM registry_devices WHERE device_id<>?',(device_id or '',)):
                other=json.loads(row['data_json'])
                if code!=other.get('bhxh_code'):continue
                if actor:
                    from .department import scope_device
                    try:scope_device(conn,actor,other,'read')
                    except Error:continue
                    if actor['site'] and other.get('site')!=actor['site']:continue
                if code==other.get('bhxh_code'):matches+=1
        return [{'code':'SHARED_BHXH_CODE','field':'bhxh_code','count':matches,
                 'message':f'Mã BHXH dùng chung với {matches} hồ sơ trong phạm vi quyền. Giữ từng thiết bị độc lập; không tự gộp.'}] if matches else []

    def _problems(self,data):
        problems=[]
        for field in CODE_FIELDS:
            if not isinstance(data.get(field),str) or not data[field].strip():problems.append('Thiếu '+field)
            if data.get(field+'_verified') is not True:problems.append('Chưa xác minh '+field)
        if not isinstance(data.get('verification_ref'),str) or not data['verification_ref'].strip():problems.append('Thiếu căn cứ xác minh hai mã')
        if type(data.get('device_quantity')) is not int or data['device_quantity']!=1:problems.append('Số lượng hồ sơ phải là số nguyên 1')
        return problems+composition.problems(data)

    def _persist(self,conn,actor,old,data,state,reason,preserve_confirmation=False):
        from .auth import operational,authorize_device
        real=operational(conn)
        if old:self._require_active(old)
        if preserve_confirmation and (not old or old['state']!='CONFIRMED' or state!='CONFIRMED' or not repair_data_matches(old['data'],data)):
            raise Error('Chỉ giữ trạng thái chốt khi thay ghi chú hành chính')
        if real:authorize_device(conn,actor,data,'asset_confirm' if state=='CONFIRMED' and not preserve_confirmation else 'asset_edit')
        if actor['site'] and data.get('site')!=actor['site']:raise Error('Ngoài phạm vi cơ sở',403)
        if data.get('record_kind')=='SYSTEM':composition.install(conn)
        revision=old['revision']+1 if old else 1;device_id=old['device_id'] if old else internal_id('AST')
        if old:
            conn.execute('UPDATE registry_devices SET revision=?,state=?,data_json=? WHERE device_id=?',(revision,state,js(data),device_id))
        else:
            conn.execute('INSERT INTO registry_devices VALUES(?,?,?,?,?,?,?,?)',(device_id,None,internal_id('QR-LOCAL'),revision,state,js(data),js({'origin':'MANUAL_OPERATIONAL' if real else 'LOCAL_MANUAL_SIMULATION'}),now()))
        conn.execute('INSERT INTO registry_versions VALUES(?,?,?,?,?,?,?,?)',(device_id,revision,state,js(data),fingerprint(data),actor['id'],reason,now()))
        if real:
            legacy=old['legacy_asset_id'] if old else None
            if state=='CONFIRMED' and not legacy:
                legacy=internal_id('DEVICE')
                conn.execute('INSERT INTO assets(id,source_code,site,name,model,serial,source_department,source_ref,flags_json,raw_json,pilot) VALUES(?,?,?,?,?,?,?,?,?,?,0)',(legacy,device_id,data['site'],data['device_name'],data.get('model'),data.get('serial_number'),data.get('using_department_id'),data.get('source_ref'),js([]),js(data)))
                conn.execute('UPDATE registry_devices SET legacy_asset_id=? WHERE device_id=?',(legacy,device_id))
            elif legacy:
                conn.execute('UPDATE assets SET site=?,name=?,model=?,serial=?,source_department=?,raw_json=?,revision=revision+1 WHERE id=?',(data['site'],data['device_name'],data.get('model'),data.get('serial_number'),data.get('using_department_id'),js(data),legacy))
        audit(conn,actor['id'],'REGISTRY_'+('CONFIRM' if state in ('CONFIRMED_SIM','CONFIRMED') and not preserve_confirmation else 'SAVE'),'REG-'+device_id,old['data'] if old else None,{'device_id':device_id,'revision':revision,'state':state,'data':data,'reason':reason,**({'confirmation_preserved':True,'changed_fields':[k for k in data if old['data'].get(k)!=data[k]]} if preserve_confirmation else {})})
        return {'device_id':device_id,'revision':revision,'state':state,'problems':self._problems(data),'warnings':self._warnings(conn,data,device_id,actor)}

    def save(self,actor_id,payload):
        def change(conn,actor):
            old=self._device(conn,actor,payload['device_id']) if payload.get('device_id') else None
            if old and payload.get('expected_revision')!=old['revision']:raise Error('Hồ sơ đã đổi; tải lại trước khi sửa',409)
            required(payload,'reason')
            from .department import notes_proposal_for_apply,Department
            proposal=notes_proposal_for_apply(conn,old,payload)
            data={**old['data'],'notes':proposal['payload']['requested_changes']['notes']} if proposal else self._validate_data(conn,payload.get('data'),old['data'] if old else None)
            if actor['site'] and data['site']!=actor['site']:raise Error('Ngoài phạm vi cơ sở',403)
            if self._conflicts(conn,data,old['device_id'] if old else None):raise Error('Mã tài sản trùng hồ sơ khác; cần đối soát, không gộp',409)
            notes_only=bool(old and old['state']=='CONFIRMED' and repair_data_matches(old['data'],data))
            result=self._persist(conn,actor,old,data,'CONFIRMED' if notes_only else 'DRAFT',payload['reason'],preserve_confirmation=notes_only)
            selection=payload.get('inspection_type')
            if selection:
                from .inspection_migration import require_extensions
                require_extensions(conn)
                if old:raise Error('Loại kiểm định chỉ được chọn khi tạo hồ sơ; dùng chức năng gán nhóm để sửa',409)
                from .inspection_types import DEVICE_TYPES
                if not isinstance(selection,str) or selection not in DEVICE_TYPES or data['device_name'].strip().casefold()!=selection.casefold():raise Error('Tên và loại kiểm định chưa khớp; cần rà soát')
                cert_actor=self.cmms.actor(conn,actor_id,'cert_manage')
                from .department import scope_device
                scope_device(conn,cert_actor,data,'cert_manage')
                if not conn.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='certification_group_assignments'").fetchone():raise Error('Chưa cấu hình nhóm kiểm định',409)
                cert_basis=payload.get('inspection_basis')
                if not isinstance(cert_basis,str) or not cert_basis.strip() or len(cert_basis)>10000:raise Error('Cần căn cứ phân nhóm')
                group=DEVICE_TYPES[selection];group_id=internal_id('CERT-GROUP')
                conn.execute('INSERT INTO certification_group_assignments VALUES(?,?,?,?,?,?,?)',(group_id,result['device_id'],1,js([group]),'Loại đã chọn: '+selection+'; '+cert_basis.strip(),actor_id,now()))
                audit(conn,actor_id,'CERTIFICATION_GROUP','REG-'+result['device_id'],None,{'id':group_id,'device_id':result['device_id'],'groups':[group],'basis':cert_basis.strip(),'source':'explicit_type_selection'})
                result['inspection_groups']=[group]
            if proposal:
                registry_audit_seq=conn.execute('SELECT MAX(seq) FROM audit').fetchone()[0]
                event=Department(self).event(conn,actor,old['device_id'],None,proposal['department_id'],'notes_applied',
                    {'proposal_id':proposal['id'],'requested_changes':proposal['payload']['requested_changes'],'old_notes':proposal['payload']['old_notes'],
                     'registry_revision':result['revision'],'registry_audit_seq':registry_audit_seq,'use_permission_changed':False},predecessor=proposal['id'])
                result.update(notes_proposal_id=proposal['id'],notes_application_event_id=event['event_id'])
            return result
        return self._write(actor_id,'asset_edit','SAVE',payload,change)

    def confirm(self,actor_id,payload):
        def change(conn,actor):
            old=self._device(conn,actor,payload.get('device_id'))
            if payload.get('expected_revision')!=old['revision'] or payload.get('expected_hash')!=fingerprint(old['data']):raise Error('Bản cần chốt đã thay đổi',409)
            required(payload,'reason')
            problems=self._problems(old['data'])
            review=quantity_review(quantity_records(conn,old['device_id']))
            if review.get('requires_reconciliation'):problems.append('Số lượng nguồn chưa đối soát: '+review['status']+'; quy tắc 1 không xác minh hiện vật')
            if problems or self._conflicts(conn,old['data'],old['device_id']):raise Error('Chỉ lưu nháp: '+('; '.join(problems) or 'mã trùng'),409)
            from .auth import operational
            confirmed='CONFIRMED' if operational(conn) else 'CONFIRMED_SIM'
            if old['state']==confirmed:raise Error('Record already confirmed',409)
            return self._persist(conn,actor,old,old['data'],confirmed,payload['reason'])
        return self._write(actor_id,'asset_confirm','CONFIRM',payload,change)

    def _visible_records(self,conn,actor,device_ids=None,grant_snapshot=None,*,decoded_snapshot=None,compact=False,decoder=None):
        return list(self._iter_visible_records(conn,actor,device_ids,grant_snapshot,
                    decoded_snapshot=decoded_snapshot,compact=compact,decoder=decoder))

    def _iter_visible_records(self,conn,actor,device_ids=None,grant_snapshot=None,*,decoded_snapshot=None,compact=False,decoder=None):
        records=self._decoded_records(conn,device_ids,decoded_snapshot=decoded_snapshot,compact=compact,decoder=decoder)
        yield from self._scoped_records(conn,actor,records,grant_snapshot)

    def _decoded_records(self,conn,device_ids,*,decoded_snapshot=None,compact=False,decoder=None):
        if not conn.in_transaction:conn.execute('BEGIN')
        where=' WHERE device_id IN (SELECT value FROM json_each(?))' if device_ids is not None else ''
        columns='device_id,state,data_json' if compact else '*'
        order='' if compact else ' ORDER BY recorded_at,device_id'
        records=conn.execute('SELECT '+columns+' FROM registry_devices'+where+order,
                             (js(list(device_ids)),) if device_ids is not None else ())
        decode = decoder if decoder is not None else json.loads
        for row in records:
            cached=decoded_snapshot.get(row['device_id']) if decoded_snapshot is not None else None
            if cached is not None and row['data_json']==cached[0]:
                data=cached[1]
            else:
                data=decode(row['data_json'])
                if decoded_snapshot is not None:
                    decoded_snapshot[row['device_id']]=(row['data_json'],data)
            yield row,data

    def _scoped_records(self,conn,actor,records,grant_snapshot=None):
        from .department import scope_device
        from .auth import _authorize_device
        # Scope decisions belong to this actor and this read transaction.
        scopes={}
        for row,data in records:
            if actor['site'] and data.get('site')!=actor['site']:continue
            key=_scope_key(data)
            if key not in scopes:
                try:
                    if grant_snapshot is None:scope_device(conn,actor,data)
                    else:_authorize_device(actor,data,'read',grant_snapshot)
                    scopes[key]=True
                except Error:scopes[key]=False
            if scopes[key]:yield row,data

    def _filter_detail(self,data,field,catalogs):
        # Source text is a distinct filter value, never an inferred catalog link.
        value=data.get(field)
        if field=='site' and value not in (None,''):
            return {'value':str(value),'label':str(value),'origin':'recorded'}
        if value not in (None,''):
            if field in FILTER_SOURCES:
                catalog=catalogs.get(value)
                label=(catalog['name']+' · '+str(value)[-8:]) if catalog else str(value)+' · ID chưa có trong danh mục'
                return {'value':str(value),'label':label,'origin':'linked'}
            return {'value':'recorded:'+js(value),'label':str(value),'origin':'recorded'}
        source=data.get(FILTER_SOURCES.get(field))
        if field in FILTER_SOURCES and source not in (None,''):
            label=source if isinstance(source,str) else js(source)
            return {'value':'source:'+js(source),'label':label+' · theo nguồn, chưa liên kết','origin':'source'}
        return {'value':FILTER_MISSING,'label':'Chưa có thông tin','origin':'missing'}

    def filter_options(self,actor_id):
        from .auth import operational,active_grants
        from .department import scope_devices
        with connect(self.db_path) as conn:
            conn.execute('BEGIN');actor=self.cmms.actor(conn,actor_id)
            grants=active_grants(conn,actor_id) if operational(conn) else None
            catalogs={row['id']:dict(row) for row in conn.execute('SELECT id,name FROM catalog_records')}
            choices={field:{} for field in FILTER_FIELDS}
            records=self._visible_records(conn,actor,grant_snapshot=grants)
            for _,data in records:
                for field in FILTER_FIELDS:
                    choice=self._filter_detail(data,field,catalogs)
                    choices[field][choice['value']]=choice
            result={field:sorted(values.values(),key=lambda c:(c['origin']=='missing',c['label'].casefold(),c['value'])) for field,values in choices.items()}
        # Recheck after ending the old snapshot so committed revocations are visible.
        with connect(self.db_path) as conn:
            conn.execute('BEGIN');actor=self.cmms.actor(conn,actor_id);current={}
            ids=[row['device_id'] for row,_ in records]
            for start in range(0,len(ids),500):
                chunk=ids[start:start+500]
                current.update({row['device_id']:json.loads(row['data_json']) for row in conn.execute(
                    'SELECT device_id,data_json FROM registry_devices WHERE device_id IN ('+','.join('?' for _ in chunk)+')',chunk)})
            if len(current)!=len(ids) or actor['site'] and any(data.get('site')!=actor['site'] for data in current.values()):
                raise Error('Phạm vi hồ sơ đã đổi; tải lại',403)
            scopes={_scope_key(data):data for data in [*(data for _,data in records),*current.values()]}
            scope_devices(conn,actor,scopes.values())
        return result

    def page(self,actor_id,filters=None,include_finance=False):
        filters=filters or {}
        def number(name,default,maximum):
            value=filters.get(name,default)
            if not re.fullmatch(r'[0-9]{1,8}',str(value)):raise Error('Thông số phân trang không hợp lệ',400)
            value=int(value)
            if value>maximum or name=='limit' and value<1:raise Error('Thông số phân trang ngoài giới hạn',400)
            return value
        page=(number('limit',50,100),number('offset',0,10000000))
        return self._read_rows(actor_id,filters,include_finance,page)

    def _matches_filter(self,data,filters,catalogs):
        if any(filters.get(k) and self._filter_detail(data,k,catalogs)['value']!=filters[k] for k in FILTER_SOURCES):return False
        if filters.get('operating_condition') and str(data.get('operating_condition') or '')!=filters['operating_condition']:return False
        if filters.get('operating_condition_filter') and self._filter_detail(data,'operating_condition',catalogs)['value']!=filters['operating_condition_filter']:return False
        query=filters.get('q','').casefold()
        return not query or query in (' '.join(str(data.get(k) or '') for k in ['asset_code','bhxh_code','device_name','model','serial_number','device_location','source_ref'])+' '+composition.search_text(data)).casefold()

    def list(self,actor_id,filters=None,include_finance=False,page=None):
        return self._read_rows(actor_id,filters or {},include_finance,page)

    def _read_rows(self,actor_id,filters,include_finance=False,page=None,detailed=True):
        closing=asset_finance.as_of(filters.get('as_of_year'))
        from .department import scope_device,scope_devices
        from .auth import operational,active_grants,_authorize_device
        from .lifecycle import enabled,project
        with connect(self.db_path) as conn:
            conn.execute('BEGIN');actor=self.cmms.actor(conn,actor_id)
            grants=active_grants(conn,actor_id) if operational(conn) else None
            scopes=set();scope_data={}
            for site,department in conn.execute("SELECT DISTINCT json_extract(data_json,'$.site'),json_extract(data_json,'$.using_department_id') FROM registry_devices"):
                if actor['site'] and site!=actor['site']:continue
                data={'site':site,'using_department_id':department}
                try:
                    if grants is None:scope_device(conn,actor,data)
                    else:_authorize_device(actor,data,'read',grants)
                except Error:continue
                scopes.add((site,department))
                scope_data[js([site,department])]={'site':site,'using_department_id':department}
            # One request-local set avoids an OR tree growing with every department/site.
            conn.create_function('registry_scope',2,lambda site,department:int((site,department) in scopes))
            scope="registry_scope(json_extract(d.data_json,'$.site'),json_extract(d.data_json,'$.using_department_id'))=1"
            # Singleton groups cannot produce a shared-code warning; keep them in SQLite.
            bhxh_counts={r[0]:r[1] for r in conn.execute("SELECT json_extract(d.data_json,'$.bhxh_code'),COUNT(*) FROM registry_devices d WHERE "+scope+" AND json_type(d.data_json,'$.bhxh_code')='text' GROUP BY json_extract(d.data_json,'$.bhxh_code') HAVING COUNT(*)>1")} if detailed else {}
            catalogs={r['id']:dict(r) for r in conn.execute('SELECT id,name,kind FROM catalog_records')}
            where=[scope];params=[]
            if filters.get('site'):where.append("json_extract(d.data_json,'$.site')=?");params.append(filters['site'])
            if filters.get('state'):where.append('d.state=?');params.append(filters['state'])
            else:where.append("d.state<>'CANCELLED'")
            lifecycle=enabled(conn)
            category=filters.get('lifecycle_category')
            quantity_join=' LEFT JOIN registry_quantity_sources q ON q.rowid=(SELECT MAX(rowid) FROM registry_quantity_sources WHERE device_id=d.device_id)'
            joins=quantity_join
            columns='d.*,q.rowid quantity_rowid,q.id quantity_id,q.device_revision quantity_revision,q.source_key quantity_key,q.recorded_at quantity_at,q.assessment_json quantity_json'
            if lifecycle and (detailed or filters.get('lifecycle_category')):
                joins+=' LEFT JOIN lifecycle_events e ON e.device_id=d.device_id AND e.revision=(SELECT MAX(revision) FROM lifecycle_events WHERE device_id=d.device_id) LEFT JOIN assets a ON a.id=d.legacy_asset_id'
                columns+=',e.revision lifecycle_revision,e.payload_json lifecycle_json,a.sim_state use_state'
            if category=='MANAGED':
                if lifecycle:where.append("COALESCE(json_extract(e.payload_json,'$.disposition'),'MANAGED')='MANAGED'")
            elif category:
                if lifecycle:
                    where.append("CASE WHEN COALESCE(json_extract(e.payload_json,'$.disposition'),'MANAGED')<>'MANAGED' THEN json_extract(e.payload_json,'$.disposition') ELSE COALESCE(json_extract(e.payload_json,'$.technical'),'UNKNOWN') END=?");params.append(category)
                else:where.append('0')
            if filters.get('tracked_only')=='1':where.append('EXISTS(SELECT 1 FROM assets tracked WHERE tracked.id=d.legacy_asset_id AND tracked.pilot=1)')
            lifecycle_filters=lifecycle and any(filters.get(k) for k in ('lifecycle_category','custody_location','custodian'))
            for field in ('custody_location','custodian'):
                if not filters.get(field):continue
                if not lifecycle:where.append('0');continue
                conn.create_function('custody_contains',2,lambda value,q:int(str(q).casefold() in str(value or '').casefold()))
                where.append("custody_contains(json_extract(e.payload_json,'$."+field+"'),?)=1");params.append(filters[field])
            if filters.get('quantity_review'):
                where.append("CASE WHEN q.rowid IS NULL THEN 'MANUAL_POLICY_ONE' ELSE json_extract(q.assessment_json,'$.status') END=?" if filters['quantity_review']=='MANUAL_POLICY_ONE' else "json_extract(q.assessment_json,'$.status')=?");params.append(filters['quantity_review'])
            filter_joins=quantity_join if filters.get('quantity_review') else ''
            if lifecycle_filters:
                filter_joins+=' LEFT JOIN lifecycle_events e ON e.device_id=d.device_id AND e.revision=(SELECT MAX(revision) FROM lifecycle_events WHERE device_id=d.device_id)'
            source='SELECT d.rowid device_rowid FROM registry_devices d'+filter_joins+' WHERE '+' AND '.join(where)
            if filters.get('quantity_review') and filters['quantity_review']!='MANUAL_POLICY_ONE':
                latest='q.rowid=(SELECT MAX(rowid) FROM registry_quantity_sources WHERE device_id=d.device_id)'
                life_join=' LEFT JOIN lifecycle_events e ON e.device_id=d.device_id AND e.revision=(SELECT MAX(revision) FROM lifecycle_events WHERE device_id=d.device_id)' if lifecycle_filters else ''
                source='SELECT d.rowid device_rowid FROM registry_quantity_sources q CROSS JOIN registry_devices d ON d.device_id=q.device_id'+life_join+' WHERE '+' AND '.join([*where,latest])
            elif lifecycle and category and category not in ('UNKNOWN','MANAGED'):
                latest='e.revision=(SELECT MAX(revision) FROM lifecycle_events WHERE device_id=d.device_id)'
                source='SELECT d.rowid device_rowid FROM lifecycle_events e CROSS JOIN registry_devices d ON d.device_id=e.device_id'+(quantity_join if filters.get('quantity_review') else '')+' WHERE '+' AND '.join([*where,latest])
            advanced=any(filters.get(k) for k in (*FILTER_SOURCES,'operating_condition','operating_condition_filter','q'))
            if advanced:
                conn.create_function('registry_filter_matches',1,lambda raw:int(self._matches_filter(json.loads(raw),filters,catalogs)))
                # Keep only row IDs in the barriers; CROSS JOIN applies Python after native scope/filter checks.
                prefix='WITH native AS MATERIALIZED ('+source+'), matched AS MATERIALIZED (SELECT n.device_rowid FROM native n CROSS JOIN registry_devices f ON f.rowid=n.device_rowid WHERE registry_filter_matches(f.data_json)=1)'
            else:prefix='WITH matched AS MATERIALIZED ('+source+')'
            selected=' CROSS JOIN registry_devices d ON d.rowid=m.device_rowid'
            totals="SELECT COUNT(*) page_total,COALESCE(SUM(json_extract(d.data_json,'$.device_quantity')),0) page_quantity,COALESCE(SUM(CASE WHEN json_extract(q.assessment_json,'$.requires_reconciliation')=1 THEN 1 ELSE 0 END),0) page_reconciliation FROM matched m"+selected+quantity_join
            values=list(params)
            if page:
                # Reuse matched IDs for totals and paging; fetch wide rows only after LIMIT.
                query=prefix+', totals AS ('+totals+'), chosen AS (SELECT m.device_rowid FROM matched m'+selected+' ORDER BY d.recorded_at,d.device_id LIMIT ? OFFSET ?) SELECT '+columns+',t.* FROM chosen m'+selected+joins+' CROSS JOIN totals t ORDER BY d.recorded_at,d.device_id'
                values.extend(page);total=None
            else:query=prefix+' SELECT '+columns+' FROM matched m'+selected+joins+' ORDER BY d.recorded_at,d.device_id'
            result=[]
            for row in conn.execute(query,values):
                if page and total is None:total,quantity_total,reconciliation_total=row['page_total'],row['page_quantity'],row['page_reconciliation']
                data=json.loads(row['data_json'])
                scope_data[js([data.get('site'),data.get('using_department_id')])]=data
                review=quantity_review([{'id':row['quantity_id'],'device_revision':row['quantity_revision'],'source_key':row['quantity_key'],'recorded_at':row['quantity_at'],**json.loads(row['quantity_json'])}]) if row['quantity_rowid'] is not None else quantity_review([])
                if detailed:
                    state={'revision':row['lifecycle_revision'],**json.loads(row['lifecycle_json'])} if lifecycle and row['lifecycle_revision'] else {'revision':0,'technical':'UNKNOWN','disposition':'MANAGED'}
                    result.append(self._list_row(conn,actor,row,data,review,catalogs,bhxh_counts,project(state,row['use_state']) if lifecycle else None,closing,include_finance))
                else:result.append({'device_id':row['device_id'],'revision':row['revision'],'state':row['state'],'qr_token':row['qr_token'],'data':data,'quantity_review':review})
            if page:
                if total is None:total,quantity_total,reconciliation_total=conn.execute(prefix+' '+totals,params).fetchone()
                limit,offset=page
                response={'rows':result,'total':total,'quantity_total':quantity_total,'reconciliation_total':reconciliation_total,
                    'limit':limit,'offset':offset,'next_offset':offset+limit if offset+limit<total else None,'scope':'CURRENT_ROLE_AND_FILTERS','physical_verified':False}
            else:response=result
        # End the snapshot first: a writer waiting to commit must not wait on this recheck.
        with connect(self.db_path) as conn:
            conn.execute('BEGIN');actor=self.cmms.actor(conn,actor_id);current={}
            for offset in range(0,len(result),500):
                ids=[row['device_id'] for row in result[offset:offset+500]]
                current.update({row['device_id']:json.loads(row['data_json']) for row in conn.execute(
                    'SELECT device_id,data_json FROM registry_devices WHERE device_id IN ('+','.join('?' for _ in ids)+')',ids)})
            if len(current)!=len(result) or actor['site'] and any(data.get('site')!=actor['site'] for data in current.values()):
                raise Error('Phạm vi hồ sơ đã đổi; tải lại',403)
            scope_devices(conn,actor,[*scope_data.values(),*current.values()])
            financial=[current[row['device_id']] for row in result if 'finance' in row]
            if financial:
                self.cmms.actor(conn,actor_id,'finance_read')
                scope_devices(conn,actor,financial,'finance_read')
        return response

    def _list_row(self,conn,actor,row,data,review,catalogs,bhxh_counts,lifecycle,closing,include_finance):
        department=catalogs.get(data.get('using_department_id'),{})
        result={'device_id':row['device_id'],'revision':row['revision'],'state':row['state'],'qr_token':row['qr_token'],'legacy_asset_id':row['legacy_asset_id'],'using_department_name':department.get('name') if department.get('kind')=='department' else None,'data':data,'problems':self._problems(data),'warnings':self._warnings(conn,data,row['device_id'],actor,bhxh_counts),'quantity_review':review,'filter_details':{field:self._filter_detail(data,field,catalogs) for field in FILTER_FIELDS}}
        if lifecycle:result['lifecycle']=lifecycle
        finance=asset_finance.project(conn,actor,result,closing) if include_finance else None
        if finance is not None:result['finance']=finance
        return result

    def summary(self,actor_id,filters=None):
        rows=self.list(actor_id,filters)
        return {'policy':POLICY,'dossier_count':len(rows),'quantity_total':sum(r['data']['device_quantity'] for r in rows),
                'quantity_source_status_counts':dict(__import__('collections').Counter(r['quantity_review']['status'] for r in rows)),
                'lifecycle_counts':dict(__import__('collections').Counter(r['lifecycle']['category'] for r in rows if r.get('lifecycle'))),
                'physical_verified':False,'scope':'CURRENT_ROLE_AND_FILTERS; dossier convention, not physical inventory'}

    def detail(self,actor_id,device_id,as_of_year=None,include_finance=False,summary=False,history_only=False):
        if not self._projection_lock.acquire(timeout=self.READ_QUEUE_SECONDS):
            raise Error('Hồ sơ đang bận. Vui lòng thử lại sau.',503)
        try:return self._detail(actor_id,device_id,as_of_year,include_finance,summary,history_only)
        finally:self._projection_lock.release()

    def _detail(self,actor_id,device_id,as_of_year=None,include_finance=False,summary=False,history_only=False):
        from .auth import authority_read_snapshot
        with connect(self.db_path) as conn, authority_read_snapshot(conn):
            actor=self.cmms.actor(conn,actor_id);device=self._device(conn,actor,device_id)
            finance=asset_finance.can_read(conn,actor,device['data'])
            if finance and include_finance:device['finance']=asset_finance.project(conn,actor,device,as_of_year,history=True)
            versions=[] if summary else [{**dict(r),'data':json.loads(r['data_json'])} for r in conn.execute('SELECT * FROM registry_versions WHERE device_id=? ORDER BY revision DESC',(device_id,))]
            for v in versions:v.pop('data_json')
            history=[]
            for row in ([] if summary else conn.execute('SELECT * FROM audit WHERE entity_id=? ORDER BY seq DESC',('REG-'+device_id,))):
                event=dict(row)
                after=json.loads(row['after_json']) if row['after_json'] else {}
                if not finance and after.get('kind')=='TAI_CHINH':continue
                event['before']=json.loads(event.pop('before_json')) if event['before_json'] else None
                event['after']=json.loads(event.pop('after_json')) if event['after_json'] else None
                history.append(event)
            if history:
                from .presentation import RecordPresenter
                presenter=RecordPresenter(conn,ids=[event['actor_id'] for event in history])
                for event in history:event['presentation']={'actor':presenter.actor(event['actor_id'])}
            if history_only:
                conn.rollback()
                self._check_detail_access(actor_id,device_id,finance)
                return {'device_id':device_id,'versions':versions,'history':history}
            links=[{**dict(r),'reference':json.loads(r['reference_json']),'snapshot':json.loads(r['snapshot_json'])} for r in conn.execute('SELECT * FROM registry_links WHERE device_id=? ORDER BY at DESC',(device_id,)) if finance or r['kind']!='TAI_CHINH']
            for link in links:link.pop('reference_json');link.pop('snapshot_json')
            # File relations are visible only through the same per-document ACL
            # used by byte/status/preview routes, including shared-file scope.
            visible=[]
            for link in links:
                ref=link['reference']
                if ref.get('relation') in ('REPAIR_ATTACHMENT','REPAIR_ATTACHMENT_UNLINK'):
                    try:self._document_access(conn,actor,ref['document_id'])
                    except Error:continue
                visible.append(link)
            links=visible
            device.update({'data_hash':fingerprint(device['data']),'problems':self._problems(device['data']),'warnings':self._warnings(conn,device['data'],device_id,actor),'versions':versions,'links':links,'history':history,'finance_sources':None})
            if finance:device['finance_sources']=draft_finance.project(conn,device)
            from .lifecycle import enabled as lifecycle_enabled,projection,Lifecycle
            if lifecycle_enabled(conn):
                device['lifecycle']=projection(conn,device_id)
                device['lifecycle']['allowed_actions']=Lifecycle(self).allowed_actions(conn,actor,device,device['lifecycle'])
            device['cancellation']=self._cancellation_access(conn,actor,device)
            device['documents']=self._documents(conn,actor,device_id,summary=summary)
            from .dossier_documents import project
            device['document_folders']=project(conn,device,device['documents'],links)
            from .certification import enabled as certification_enabled,Certification
            from .operational import workflow_ready
            from .auth import operational
            if certification_enabled(conn) and workflow_ready(conn,'certification_policy'):
                cert=Certification(self)
                device['certification']={**cert.state(conn,actor,device_id),**cert.grouping(conn,device_id),
                    'has_inspection_history':bool(conn.execute("SELECT 1 FROM certification_records WHERE device_id=? UNION ALL SELECT 1 FROM registry_links WHERE device_id=? AND kind='KIEM_DINH' LIMIT 1",(device_id,device_id)).fetchone())}
            elif operational(conn):device['certification']=None
            device['quantity_sources']=quantity_records(conn,device_id)
            device['quantity_review']=quantity_review(device['quantity_sources'])
        if device['legacy_asset_id']:device['cmms']=self.cmms.detail(actor_id,device['legacy_asset_id'],summary=True) if summary else self.cmms.detail(actor_id,device['legacy_asset_id'])
        else:device['cmms']=None
        if summary:
            device.update(versions=[],history=[],history_deferred=True)
            device['links']=[{key:value for key,value in link.items() if key!='snapshot'} for link in device['links'] if link['reference'].get('relation') not in ('REPAIR_ATTACHMENT','REPAIR_ATTACHMENT_UNLINK')]
            if device['cmms']:device['cmms']={'asset':{'sim_state':device['cmms']['asset']['sim_state']},'workflow_blocked_reason':device['cmms']['workflow_blocked_reason']}
        self._check_detail_access(actor_id,device_id,finance,device['documents'])
        return device

    def _check_detail_access(self,actor_id,device_id,finance,documents=()):
        from .auth import authority_read_snapshot
        with connect(self.db_path) as conn, authority_read_snapshot(conn):
            actor=self.cmms.actor(conn,actor_id);current=self._device(conn,actor,device_id)
            if finance and not asset_finance.can_read(conn,actor,current['data']):
                raise Error('Quyền đọc tài chính đã đổi; tải lại',403)
            device_cache={}
            for document in documents:
                _,links=self._document_access(conn,actor,document['id'],device_cache=device_cache)
                if not any(link['device_id']==device_id for link in links):raise Error('Tài liệu không còn gắn với thiết bị; tải lại',403)

    def _catalog_rows(self,conn,current):
        rows=[{**dict(r),'data':json.loads(r['data_json'])} for r in conn.execute('SELECT * FROM catalog_records ORDER BY kind,name,id')]
        from .auth import operational,active_grants
        if operational(conn) and 'catalog_edit' not in current['permissions']:
            departments={g['department_id'] for g in active_grants(conn,current['id']) if 'read' in g['permissions']}
            if '*' not in departments:rows=[r for r in rows if (r['id'] if r['kind']=='department' else r['department_id']) in departments]
        return rows

    def catalogs(self,actor_id):
        with connect(self.db_path) as conn:return self._catalog_rows(conn,self.cmms.actor(conn,actor_id))

    def catalog_page(self,actor_id,filters=None,*,export=False):
        from .query import page_rows,calendar_range,in_calendar_range
        filters=filters or {};effective=calendar_range(filters,'effective_from','effective_to');rows=self.catalogs(actor_id);scoped_total=len(rows)
        names={r['id']:r['name'] for r in rows};q=str(filters.get('q','')).casefold()
        selected=[r for r in rows if (not filters.get('kind') or r['kind']==filters['kind'])
                  and (not filters.get('department_id') or r['kind']=='person' and r['department_id']==filters['department_id'])
                  and (filters.get('selectable') not in ('0','1') or bool(r['selectable'])==(filters['selectable']=='1'))
                  and all(not filters.get(k) or r['data'].get(k)==filters[k] for k in ('unit_type','structure_group'))
                  and in_calendar_range(r['data'].get('effective_at'),effective)
                  and (not q or q in ' '.join(str(v or '') for v in (r['id'],r['code'],r['name'],r['data'].get('title'),names.get(r['department_id']))).casefold())]
        selected.sort(key=lambda r:(r['kind'],r['name'].casefold(),r['id']))
        page=page_rows(selected,filters,None if export else 50)
        current=self.catalogs(actor_id)
        if [(r['id'],r['revision']) for r in current]!=[(r['id'],r['revision']) for r in rows]:raise Error('Danh mục hoặc phạm vi đã đổi; tải lại',409)
        return {**page,'scoped_total':scoped_total,'departments':[{'id':r['id'],'name':r['name']} for r in rows if r['kind']=='department'],'filter_options':{k:sorted({r['data'][k] for r in rows if r['data'].get(k)}) for k in ('unit_type','structure_group')},'scope':'CURRENT_ROLE_AND_FILTERS'}

    def _save_catalog_record(self,conn,actor,payload):
        kind=payload.get('kind')
        if kind not in ['person','department']:raise Error('Loại danh mục không hợp lệ')
        required(payload,'reason');data=payload.get('data')
        if not isinstance(data,dict):raise Error('Nội dung danh mục không hợp lệ')
        if set(data)-{'code','name','title','department_id','group_type','notes','effective_at','operational_status','employment_status','unit_type','structure_group'}:raise Error('Trường danh mục không hợp lệ')
        for k,v in data.items():optional_text(v,k)
        required(data,'name');data=dict(data)
        if 'effective_at' in data:data['effective_at']=optional_date(data['effective_at'],'effective_at')
        old=None
        if payload.get('id'):
            identifier(payload['id']);old=conn.execute('SELECT * FROM catalog_records WHERE id=? AND kind=?',(payload['id'],kind)).fetchone()
            if not old:raise Error('Không tìm thấy danh mục',404)
            if payload.get('expected_revision')!=old['revision']:raise Error('Danh mục đã thay đổi',409)
            data={**json.loads(old['data_json']),**data}
        else:data.setdefault('effective_at',None)
        code=data.get('code') if kind=='department' else None
        if kind=='department':
            if code is None and not old:raise Error('Đơn vị mới cần mã do người nhập; không tự cấp mã')
            if code is not None and not code.strip():raise Error('Mã đơn vị không được rỗng')
            if conn.execute("SELECT 1 FROM catalog_records WHERE kind='department' AND code=? AND id<>?",(code,old['id'] if old else '')).fetchone():raise Error('Trùng mã đơn vị; không thêm hậu tố',409)
        department=data.get('department_id') if kind=='person' else None
        if department is not None:
            identifier(department,'department_id')
            linked=conn.execute("SELECT selectable FROM catalog_records WHERE id=? AND kind='department'",(department,)).fetchone()
            if not linked:raise Error('Đơn vị liên kết không hợp lệ')
            if not linked['selectable'] and (not old or old['department_id']!=department):raise Error('Đơn vị đã ngừng chọn mới',409)
        if kind=='person' and not old and conn.execute("SELECT 1 FROM catalog_records WHERE kind='person' AND name=?",(data['name'],)).fetchone() and payload.get('different_person_ack') is not True:
            raise Error('Tên trùng: chọn người có sẵn hoặc xác nhận đây là cá nhân khác',409)
        rid=old['id'] if old else internal_id('DEP' if kind=='department' else 'PER');revision=old['revision']+1 if old else 1
        selectable=payload.get('selectable',bool(old['selectable']) if old else True)
        if not isinstance(selectable,bool):raise Error('Trạng thái chọn mới cần boolean')
        if old:conn.execute('UPDATE catalog_records SET code=?,name=?,department_id=?,data_json=?,revision=?,selectable=? WHERE id=?',(code,data['name'],department,js(data),revision,int(selectable),rid))
        else:conn.execute('INSERT INTO catalog_records VALUES(?,?,?,?,?,?,?,?)',(rid,kind,code,data['name'],department,js(data),revision,int(selectable)))
        conn.execute('INSERT INTO catalog_versions VALUES(?,?,?,?)',(rid,revision,js(data),now()))
        audit(conn,actor['id'],'REGISTRY_CATALOG',rid,dict(old) if old else None,{'data':data,'revision':revision,'selectable':selectable,'reason':payload['reason'],'accounts_created':0})
        return {'id':rid,'revision':revision}

    def save_catalog(self,actor_id,payload):
        return self._write(actor_id,'catalog_edit','CATALOG',payload,lambda conn,actor:self._save_catalog_record(conn,actor,payload))

    def preview_catalog_import(self,actor_id,payload):
        from .catalog_import import preview_import
        return preview_import(self,actor_id,payload)

    def commit_catalog_import(self,actor_id,payload):
        from .catalog_import import commit_import
        return commit_import(self,actor_id,payload)

    def add_link(self,actor_id,payload):
        def change(conn,actor):
            device=self._device(conn,actor,payload.get('device_id'))
            if payload.get('expected_revision')!=device['revision']:raise Error('Phiên bản thiết bị đã đổi',409)
            kind=payload.get('kind')
            if kind not in LINK_KINDS:raise Error('Loại liên kết không hợp lệ')
            if kind=='TAI_CHINH':self.cmms.actor(conn,actor_id,'finance_read')
            reference=payload.get('reference')
            if not isinstance(reference,dict):raise Error('Tham chiếu không hợp lệ')
            allowed={'source_ref','document_number','document_date','signed_at','decision_revision_id','decision_line_id','handover_at','responsibility_effective_at','release_effective_at','certificate_expiry_date','value','currency','as_of_date','as_of_year','value_scope','notes','component_ids','operation_scope'}
            if set(reference)-allowed:raise Error('Trường tham chiếu không hợp lệ')
            selection=reference.pop('operation_scope',None)
            if selection is not None and 'component_ids' in reference and (not isinstance(selection,dict) or selection.get('component_ids')!=reference['component_ids']):raise Error('Hai phạm vi tham chiếu mâu thuẫn',422)
            composition_snapshot=composition.operation(device['data'],selection,device['revision']) if selection is not None else None
            required(reference,'source_ref')
            for k,v in reference.items():
                if k=='component_ids':
                    composition.scope(device['data'],v)
                    continue
                if k=='as_of_year':
                    if v is not None and (type(v)!=int or not 1000<=v<=9999):raise Error('Năm tài chính cần năm bốn chữ số hoặc NULL')
                else:optional_text(v,k)
                if k.endswith('_date'):optional_date(v,k)
                if k in ['signed_at','handover_at','responsibility_effective_at','release_effective_at'] and v:timestamp(v)
            if reference.get('value') is not None:
                try:
                    value=Decimal(reference['value'])
                    if not value.is_finite() or value<0:raise InvalidOperation()
                except InvalidOperation:raise Error('Giá trị tham chiếu cần số thập phân không âm')
                required(reference,'currency','as_of_date','value_scope')
                if reference['value_scope'] not in ['SOURCE_LINE','PER_DEVICE']:raise Error('Cần phân biệt giá trị theo dòng nguồn hoặc từng thiết bị')
            rid=internal_id('LINK')
            conn.execute('INSERT INTO registry_links VALUES(?,?,?,?,?,?,?,?)',(rid,device['device_id'],device['revision'],kind,js(reference),js({'device_id':device['device_id'],'revision':device['revision'],'data_hash':fingerprint(device['data']),'data':device['data'],'composition_scope_snapshot':composition_snapshot,'reference_only':True}),actor['id'],now()))
            audit(conn,actor['id'],'REGISTRY_LINK','REG-'+device['device_id'],None,{'id':rid,'kind':kind,'reference':reference,'reference_only':True,'does_not_transfer_or_release':True})
            return {'id':rid,'reference_only':True}
        return self._write(actor_id,'asset_edit','LINK',payload,change)

    def _document_access(self,conn,actor,document_id,permission='files_read',*,device_cache=None,decoded_snapshot=None):
        self.cmms.actor(conn,actor['id'],permission)
        identifier(document_id,'document_id')
        doc=conn.execute('SELECT * FROM asset_documents WHERE id=?',(document_id,)).fetchone()
        if not doc:raise Error('Không tìm thấy tài liệu',404)
        from .policy_sources import is_source,require_access
        if is_source(conn,document_id):
            require_access(conn,actor['id'],permission!='files_read')
            if doc['classification']!='DOCUMENT' or conn.execute('SELECT 1 FROM document_asset_links WHERE document_id=?',(document_id,)).fetchone():
                raise Error('Nguồn chính sách chung cần đối soát liên kết',409)
            return dict(doc),[]
        if doc['classification']=='FINANCIAL':self.cmms.actor(conn,actor['id'],'finance_read')
        # A shared file is indivisible; access must cover every linked device.
        if self.storage:
            links=conn.execute('SELECT l.* FROM document_asset_links l WHERE document_id=? AND NOT EXISTS(SELECT 1 FROM document_unlinks u WHERE u.document_id=l.document_id AND u.device_id=l.device_id)',(document_id,)).fetchall()
        else:links=conn.execute('SELECT * FROM document_asset_links WHERE document_id=?',(document_id,)).fetchall()
        if not links:
            from .contracts import is_contract_document,require_contract_file_access
            if is_contract_document(conn,document_id):
                require_contract_file_access(conn,actor['id'],permission!='files_read')
                return dict(doc),[]
            raise Error('Không tìm thấy tài liệu trong hồ sơ hiện tại',404)
        from .department import scope_device
        if (permission == 'files_read' and len(links) > 1 and conn.in_transaction
                and conn.execute('PRAGMA query_only').fetchone()[0]):
            # A read-only projection can check permissions once per site and
            # department while still requiring every active link to be visible.
            visible = self._visible_records(conn,actor,[link['device_id'] for link in links],
                                            compact=True,decoded_snapshot=decoded_snapshot)
            if len(visible) != len(links):
                raise Error('Tài liệu dùng chung có liên kết ngoài phạm vi được cấp',403)
            scopes = {_scope_key(data):data for _,data in visible}
            for data in scopes.values():
                scope_device(conn,actor,data,permission)
        else:
            for link in links:
                # Callers own this cache for one read transaction only.
                key=(actor['id'],link['device_id'])
                device=device_cache.get(key) if device_cache is not None and conn.in_transaction else None
                if device is None:
                    device=self._device(conn,actor,link['device_id'])
                    if device_cache is not None and conn.in_transaction:device_cache[key]=device
                scope_device(conn,actor,device['data'],permission)
        from .contracts import protect_contract_document
        protect_contract_document(conn,actor,doc,links)
        return dict(doc),links

    def upload_result(self,actor_id,key,device_id):
        """Read an actor's exact upload receipt after a lost HTTP response.

        This neither scans bytes nor retries a mutation. Current document ACLs
        and links still apply; a receipt never grants access or marks CLEAN.
        """
        identifier(key,'request_key');identifier(device_id,'device_id')
        with connect(self.db_path) as conn:
            conn.execute('PRAGMA query_only=ON')
            conn.execute('BEGIN')
            actor=self.cmms.actor(conn,actor_id,'files_read')
            self._device(conn,actor,device_id)
            row=conn.execute('SELECT result_json FROM mutation_receipts WHERE actor_id=? AND request_key=?',(actor_id,key)).fetchone()
            if not row:return {'upload':None}
            result=json.loads(row[0])
            if not isinstance(result,dict) or not result.get('document_id') or not result.get('version_id'):
                return {'upload':None}
            _,links=self._document_access(conn,actor,result['document_id'])
            if device_id not in {link['device_id'] for link in links}:raise Error('Tệp không thuộc đúng thiết bị đang nhập',403)
            sql='''SELECT v.document_id,COALESCE(a.source_sha,v.file_sha256) source_sha
                FROM document_versions v LEFT JOIN storage_attachments a ON a.version_id=v.id WHERE v.id=?''' if self.storage else 'SELECT document_id,file_sha256 source_sha FROM document_versions WHERE id=?'
            version=conn.execute(sql,(result['version_id'],)).fetchone()
            if not version or version['document_id']!=result['document_id']:
                raise Error('Không xác minh được phiên bản upload đã nhận',409)
            if result.get('sha256') and result['sha256']!=version['source_sha']:
                raise Error('Mã kiểm tra tệp không khớp phiên bản đã nhận',409)
            response={'upload':{**{key:result[key] for key in ('document_id','version_id','revision') if key in result},'sha256':version['source_sha']}}
        self._recheck_document_link(actor_id,device_id,result['document_id'],missing_status=403)
        return response

    def _recheck_document_link(self,actor_id,device_id,document_id,*,missing_status=404):
        with connect(self.db_path) as conn:
            conn.execute('BEGIN')
            actor=self.cmms.actor(conn,actor_id,'files_read');self._device(conn,actor,device_id)
            _,links=self._document_access(conn,actor,document_id)
            if not any(link['device_id']==device_id for link in links):
                raise Error('Tài liệu không còn gắn với thiết bị trong phạm vi hiện tại',missing_status)

    def document_history(self,actor_id,device_id,document_id):
        with connect(self.db_path) as conn:
            conn.execute('BEGIN')
            actor=self.cmms.actor(conn,actor_id,'files_read');self._device(conn,actor,device_id)
            result=self._documents(conn,actor,device_id,document_id)
            if not result:raise Error('Không tìm thấy tài liệu trong phạm vi quyền hiện tại',404)
        # Close the projection snapshot before rechecking current rights and links.
        self._recheck_document_link(actor_id,device_id,document_id)
        return result[0]

    def _documents(self,conn,actor,device_id,document_id=None,summary=False,*,decoded_snapshot=None):
        result=[]
        device_cache={}
        sql='SELECT document_id FROM document_asset_links WHERE device_id=?';params=[device_id]
        if document_id is not None:sql+=' AND document_id=?';params.append(document_id)
        for row in conn.execute(sql,params):
            try:doc,links=self._document_access(conn,actor,row[0],device_cache=device_cache,decoded_snapshot=decoded_snapshot)
            except Error:continue
            doc['device_ids']=[r['device_id'] for r in links]
            if device_id not in doc['device_ids']:continue
            if self.storage:
                sql='''SELECT v.*,COALESCE(a.source_bytes,f.size_bytes) size_bytes,COALESCE(a.mime,f.mime) mime,
                       COALESCE(a.source_sha,v.file_sha256) source_sha,
                       COALESCE(a.status,'PRESERVED') process_status,COALESCE(a.safety,'UNVERIFIED') safety,
                       COALESCE(a.policy,'PRESERVE_ORIGINAL') storage_policy,
                       COALESCE(a.reason,'LEGACY_REQUIRES_LIVE_SCAN') storage_reason,
                       a.details_json,a.scan_tag,a.source_bytes
                       FROM document_versions v LEFT JOIN file_contents f ON f.sha256=v.file_sha256
                       LEFT JOIN storage_attachments a ON a.version_id=v.id WHERE document_id=? ORDER BY revision DESC'''
            else:
                sql="SELECT v.*,f.size_bytes,f.mime,v.file_sha256 source_sha,'PRESERVED' process_status,'UNVERIFIED' safety,'PRESERVE_ORIGINAL' storage_policy,'LEGACY_REQUIRES_LIVE_SCAN' storage_reason FROM document_versions v JOIN file_contents f ON f.sha256=v.file_sha256 WHERE document_id=? ORDER BY revision DESC"
            doc['versions']=[{**dict(v),'metadata':json.loads(v['metadata_json'])} for v in conn.execute(sql,(doc['id'],))]
            if summary:
                doc['version_count']=len(doc['versions']);doc['history_loaded']=False
                selected=next((v['metadata'] for v in doc['versions'] if v['metadata'].get('dossier_folder')), {})
                doc['folder_selection']={key:selected[key] for key in ('dossier_folder','repair_request_id','repair_group_title') if key in selected}
                doc['versions']=[v for v in doc['versions'] if v['revision']==doc['revision']]
            for v in doc['versions']:
                v.pop('metadata_json')
                if self.storage:
                    effective=self.storage.attachment_status({**v,'status':v['process_status'],'policy':v['storage_policy'],'reason':v['storage_reason'],'elapsed_ms':None},conn)
                    v.update(process_status=effective['status'],safety=effective['safety'],storage_reason=effective['reason'])
                    v.update({key:effective[key] for key in ('usable','validation_policy','content_validation','malware_scan') if key in effective})
                for key in ('details_json','scan_tag','source_bytes'):v.pop(key,None)
            result.append(doc)
        if result:
            from .presentation import RecordPresenter
            versions=[v for doc in result for v in doc['versions']]
            presenter=RecordPresenter(conn,ids=[v['actor_id'] for v in versions])
            for v in versions:v['presentation']={'actor':presenter.actor(v['actor_id'])}
        return result

    def _check_certification_upload(self,conn,actor,payload):
        metadata=payload.get('metadata')
        if not isinstance(metadata,dict) or 'certification_record_id' not in metadata:return
        record_id=identifier(metadata['certification_record_id'],'certification_record_id')
        devices=payload.get('devices')
        if (not isinstance(devices,list) or len(devices)!=1 or not isinstance(devices[0],dict)
                or any(k in payload for k in ('document_id','repair_context','policy_source'))
                or payload.get('classification','DOCUMENT')!='DOCUMENT'):
            raise Error('Tài liệu kiểm định phải gắn một bản ghi của đúng thiết bị')
        from .certification import Certification
        from .department import scope_device
        self.cmms.actor(conn,actor['id'],'cert_write')
        self.cmms.actor(conn,actor['id'],'files_read')
        certification=Certification(self)
        certification.guard(conn)
        device=self._require_active(self._device(conn,actor,devices[0].get('device_id')))
        grouping=certification.grouping(conn,device['device_id'])
        if grouping['inspection_groups_available'] and not grouping['inspection_groups']:
            raise Error('Thiết bị chưa thuộc nhóm kiểm định; chỉ xem lịch sử',409)
        for permission in ('cert_write','files_read','files_write'):
            scope_device(conn,actor,device['data'],permission)
        from .lifecycle import guard_write
        guard_write(conn,'CERTIFICATION_save',{'device_id':device['device_id']},actor)
        if not conn.execute('SELECT 1 FROM certification_records WHERE id=? AND device_id=?',
                            (record_id,device['device_id'])).fetchone():
            raise Error('Tài liệu không thuộc bản ghi kiểm định của thiết bị đang chọn',409)

    def _upload_preflight(self,actor_id,payload):
        if not self.storage:raise Error('Storage chưa được khởi tạo; cần migration trên bản thử riêng',503)
        if not isinstance(payload,dict) or set(payload)-{'operational_ack','simulation_ack','request_key','file_name','classification','metadata','title','document_id','expected_document_revision','devices','repair_context','policy_source'}:
            raise Error('Trường upload không hợp lệ; chính sách lưu do máy chủ quyết định',400)
        safe_name(payload.get('file_name'))
        identifier(payload.get('request_key'),'request_key')
        with connect(self.db_path) as conn:
            from .auth import check_write
            check_write(conn,payload)
            permission='repair_files_write' if 'repair_context' in payload else 'files_write'
            actor=self.cmms.actor(conn,actor_id,permission)
            self._check_certification_upload(conn,actor,payload)
            if 'policy_source' in payload:
                from .policy_sources import validate_upload
                validate_upload(conn,actor_id,payload)
            if 'repair_context' in payload:self._repair_upload_context(conn,actor,payload)
            if payload.get('document_id'):self._document_access(conn,actor,payload['document_id'],'files_read' if 'repair_context' in payload else 'files_write')
            elif 'policy_source' not in payload:
                devices=payload.get('devices')
                if not isinstance(devices,list) or not 1<=len(devices)<=100 or any(not isinstance(x,dict) for x in devices):raise Error('Cần chọn 1–100 thiết bị và phiên bản')
                for item in devices:self._require_active(self._device(conn,actor,item.get('device_id')))
            if payload.get('classification')=='FINANCIAL':self.cmms.actor(conn,actor_id,'finance_read')

    def upload(self,actor_id,payload):
        from .file_limits import MAX_FILE_BYTES,MAX_FILE_BASE64_CHARS
        # Bounded compatibility adapter. UI uses upload_stream and never base64-encodes bytes.
        payload=dict(payload);encoded=payload.pop('base64',None)
        if not isinstance(encoded,str) or len(encoded)>MAX_FILE_BASE64_CHARS:raise Error('JSON upload tối đa 8 MiB mỗi tệp',413)
        self._upload_preflight(actor_id,payload)
        try:content=base64.b64decode(encoded,validate=True)
        except (ValueError,TypeError):raise Error('Base64 không hợp lệ')
        if not 0 < len(content) <= MAX_FILE_BYTES:raise Error('Tệp rỗng hoặc lớn hơn 8 MiB',413)
        return self.upload_stream(actor_id,payload,io.BytesIO(content),len(content))

    def upload_stream(self,actor_id,payload,stream,length):
        self._upload_preflight(actor_id,payload)
        if not self.storage.request_slots.acquire(timeout=5):raise Error('Đang nhận tệp; thử lại sau',429)
        try:return self._upload_stream(actor_id,payload,stream,length)
        finally:self.storage.request_slots.release()

    def _upload_stream(self,actor_id,payload,stream,length):
        _,mime=safe_name(payload['file_name']);name=payload['file_name']
        stage=self.storage.stage(stream,length,name)
        fingerprint_payload={**payload,'server_source_sha':stage['source_sha'],'server_source_bytes':stage['source_bytes']}
        def change(conn,actor):
            self._check_certification_upload(conn,actor,payload)
            if 'repair_context' in payload:self._repair_upload_context(conn,actor,payload)
            if 'policy_source' in payload:
                from .policy_sources import validate_upload
                validate_upload(conn,actor_id,payload)
            classification=payload.get('classification','DOCUMENT')
            if classification not in ['DOCUMENT','PHOTO','FINANCIAL']:raise Error('Phân loại tài liệu không hợp lệ')
            if classification=='PHOTO' and not mime.startswith('image/'):raise Error('Ảnh cần tệp PNG/JPEG')
            if classification=='FINANCIAL':self.cmms.actor(conn,actor_id,'finance_read')
            metadata=dict(payload.get('metadata',{})) if isinstance(payload.get('metadata',{}),dict) else None
            if metadata is None or set(metadata)-{'source_ref','document_date','photo_captured_date','captured_at','description','source_version','original_document_id','dossier_folder','repair_request_id','repair_group_title','certification_record_id'}:raise Error('Metadata tệp không hợp lệ')
            required(metadata,'source_ref')
            for k,v in metadata.items():optional_text(v,k)
            for k in ['document_date','photo_captured_date']:metadata[k]=optional_date(metadata.get(k),k)
            if metadata.get('captured_at'):timestamp(metadata['captured_at'])
            if metadata.get('photo_captured_date') and metadata.get('captured_at') and metadata['photo_captured_date']!=metadata['captured_at'][:10]:raise Error('Ngày và thời điểm chụp không khớp')
            from .dossier_documents import validate_metadata
            target_ids=[r['device_id'] for r in self._document_access(conn,actor,payload['document_id'])[1]] if payload.get('document_id') else [r['device_id'] for r in payload.get('devices',[])]
            for target_id in target_ids:validate_metadata(conn,self._device(conn,actor,target_id),metadata,mime)
            if payload.get('document_id'):
                doc,links=self._document_access(conn,actor,payload['document_id'],'files_read' if 'repair_context' in payload else 'files_write')
                if payload.get('expected_document_revision')!=doc['revision']:raise Error('Tài liệu đã có phiên bản mới',409)
                if classification!=doc['classification']:raise Error('Đổi phân loại cần tài liệu riêng; không gộp quyền',409)
                doc_id=doc['id'];revision=doc['revision']+1
                last=conn.execute('SELECT v.*,COALESCE(a.source_sha,v.file_sha256) source_sha FROM document_versions v LEFT JOIN storage_attachments a ON a.version_id=v.id WHERE document_id=? ORDER BY revision DESC LIMIT 1',(doc_id,)).fetchone()
                if last['source_sha']==stage['source_sha'] and last['file_name']==name and json.loads(last['metadata_json'])==metadata:
                    linked=self._link_repair_file(conn,actor,payload,doc_id,last['id']) if 'repair_context' in payload else {}
                    return {'document_id':doc_id,'version_id':last['id'],'revision':doc['revision'],'same_content_noop':True,**linked}
                conn.execute('UPDATE asset_documents SET revision=? WHERE id=?',(revision,doc_id))
            else:
                required(payload,'title');optional_text(payload['title'],'title',500);devices=[] if payload.get('policy_source') is True else payload['devices']
                if len({x.get('device_id') for x in devices})!=len(devices):raise Error('Danh sách thiết bị trùng hoặc sai định danh')
                selected=[]
                for item in devices:
                    device=self._device(conn,actor,item.get('device_id'))
                    if item.get('expected_revision')!=device['revision']:raise Error('Thiết bị liên kết đã đổi phiên bản',409)
                    selected.append(device)
                doc_id=internal_id('DOC');revision=1
                conn.execute('INSERT INTO asset_documents VALUES(?,?,?,?,?)',(doc_id,payload['title'],classification,revision,now()))
                if payload.get('policy_source') is True:conn.execute('INSERT INTO registry_meta VALUES(?,?)',('policy_source:'+doc_id,'POLICY_SOURCE_V1'))
                for device in selected:conn.execute('INSERT INTO document_asset_links VALUES(?,?,?,?)',(doc_id,device['device_id'],device['revision'],js({'device_id':device['device_id'],'revision':device['revision'],'data_hash':fingerprint(device['data']),'data':device['data']})))
                links=conn.execute('SELECT * FROM document_asset_links WHERE document_id=?',(doc_id,)).fetchall()
            version_id=internal_id('DOCVER')
            conn.execute('INSERT INTO document_versions VALUES(?,?,?,?,?,?,?,?)',(version_id,doc_id,revision,None,name,js(metadata),actor['id'],now()))
            sites=[self._device(conn,actor,l['device_id'])['data']['site'] for l in links]
            self.storage.attach(conn,version_id,stage,mime,self.storage.scope(classification,sites))
            audit(conn,actor_id,'REGISTRY_FILE',doc_id,None,{'version_id':version_id,'revision':revision,'sha256':stage['source_sha'],'bytes':length,'classification':classification,'status':'CHECKING','policy':'PRESERVE_ORIGINAL'})
            linked=self._link_repair_file(conn,actor,payload,doc_id,version_id) if 'repair_context' in payload else {}
            return {'document_id':doc_id,'version_id':version_id,'revision':revision,'sha256':stage['source_sha'],'bytes':length,'process_status':'CHECKING',**linked}
        permission='repair_files_write' if 'repair_context' in payload else 'files_write'
        def replay_guard(conn,actor):
            self._check_certification_upload(conn,actor,payload)
            if 'policy_source' in payload:
                from .policy_sources import validate_upload
                validate_upload(conn,actor_id,payload)
        try:return self._write(actor_id,permission,'FILE',fingerprint_payload,change,replay_guard)
        finally:self.storage.discard_unbound(stage['upload_id'])

    def _repair_upload_context(self,conn,actor,payload):
        context=self.cmms.file_context(conn,actor,payload.get('repair_context'))
        if conn.execute("SELECT 1 FROM requests WHERE id=? AND status='VOIDED'",(context['request_id'],)).fetchone():
            raise Error('Phiếu đã hủy hiệu lực; không bổ sung tệp nghiệp vụ',409)
        if payload.get('classification','DOCUMENT')=='FINANCIAL':raise Error('Tệp tài chính dùng quy trình và quyền riêng; ngoài upload bước sửa',403)
        if payload.get('document_id'):
            refs=[json.loads(r[0]) for r in conn.execute("SELECT reference_json FROM registry_links WHERE device_id=? AND kind='SUA_CHUA'",(context['device_id'],))]
            if not any(r.get('relation')=='REPAIR_ATTACHMENT' and r.get('document_id')==payload['document_id'] and r.get('context')==context for r in refs):
                raise Error('Phiên bản bổ sung phải thuộc đúng tài liệu / bước đã gắn',403)
        else:
            devices=payload.get('devices')
            if not isinstance(devices,list) or len(devices)!=1 or not isinstance(devices[0],dict) or devices[0].get('device_id')!=context['device_id']:
                raise Error('Tệp bước chỉ liên kết đúng một thiết bị của yêu cầu',409)
        return context

    def _link_repair_file(self,conn,actor,payload,document_id,version_id):
        context=self.cmms.file_context(conn,actor,payload['repair_context'])
        for row in conn.execute("SELECT id,reference_json FROM registry_links WHERE device_id=? AND kind='SUA_CHUA'",(context['device_id'],)):
            ref=json.loads(row['reference_json'])
            if ref.get('relation')=='REPAIR_ATTACHMENT' and ref.get('context')==context and ref.get('version_id')==version_id:return {'repair_link_id':row['id']}
        device=self._device(conn,actor,context['device_id']);lid=internal_id('LINK')
        event=conn.execute('SELECT event_hash,after_json FROM audit WHERE seq=?',(context['event_seq'],)).fetchone()
        reference={'relation':'REPAIR_ATTACHMENT','context':context,'document_id':document_id,'version_id':version_id,
            'source_ref':payload['metadata']['source_ref'],'verified':False,'supplement_only':True,'event_hash':event['event_hash']}
        snapshot={'device_id':device['device_id'],'revision':device['revision'],'data':device['data'],
            'event_snapshot':json.loads(event['after_json']),'verified':False}
        source_event=snapshot['event_snapshot'].get('event_id')
        if source_event:reference['source_event_id']=source_event
        conn.execute('INSERT INTO registry_links VALUES(?,?,?,?,?,?,?,?)',(lid,device['device_id'],device['revision'],'SUA_CHUA',js(reference),js(snapshot),actor['id'],now()))
        audit(conn,actor['id'],'REPAIR_FILE_LINKED',context['wo_id'] or context['request_id'] or source_event,None,{'link_id':lid,**reference,'original_retained':True})
        from .repair_workflow import Workflow
        Workflow(self.cmms).evidence_changed(conn,actor,context)
        return {'repair_link_id':lid}

    def unlink_repair_file(self,actor_id,payload):
        def change(conn,actor):
            context=self.cmms.file_context(conn,actor,payload.get('repair_context'))
            identifier(payload.get('link_id'),'link_id');required(payload,'reason')
            row=conn.execute('SELECT * FROM registry_links WHERE id=?',(payload['link_id'],)).fetchone()
            if not row:raise Error('Không tìm thấy liên kết tệp bước',404)
            ref=json.loads(row['reference_json'])
            if ref.get('relation')!='REPAIR_ATTACHMENT' or ref.get('context')!=context or row['actor_id']!=actor['id']:
                raise Error('Liên kết ngoài bước / người đã gắn',403)
            self._document_access(conn,actor,ref['document_id'])
            existing=[json.loads(r[0]) for r in conn.execute("SELECT reference_json FROM registry_links WHERE device_id=? AND kind='SUA_CHUA'",(context['device_id'],))]
            if any(r.get('relation')=='REPAIR_ATTACHMENT_UNLINK' and r.get('link_id')==row['id'] for r in existing):
                return {'link_id':row['id'],'already_unlinked':True,'original_retained':True}
            rid=internal_id('LINK');amendment={'relation':'REPAIR_ATTACHMENT_UNLINK','link_id':row['id'],
                'document_id':ref['document_id'],'version_id':ref['version_id'],'context':context,'reason':payload['reason'],
                'source_ref':('Hiệu chỉnh liên kết' if actor.get('operational') else 'Hiệu chỉnh liên kết mô phỏng'),'verified':False}
            conn.execute('INSERT INTO registry_links VALUES(?,?,?,?,?,?,?,?)',(rid,row['device_id'],row['device_revision'],'SUA_CHUA',js(amendment),row['snapshot_json'],actor['id'],now()))
            audit(conn,actor['id'],'REPAIR_FILE_UNLINKED',context['wo_id'] or context['request_id'] or ref.get('source_event_id'),None,amendment)
            from .repair_workflow import Workflow
            Workflow(self.cmms).evidence_changed(conn,actor,context)
            return {'link_id':row['id'],'amendment_id':rid,'original_retained':True}
        return self._write(actor_id,'repair_files_write','REPAIR_FILE_UNLINK',payload,change)

    def _file_access(self,actor_id,version_id,permission='files_read'):
        identifier(version_id,'version_id')
        with connect(self.db_path) as conn:
            actor=self.cmms.actor(conn,actor_id,permission)
            row=conn.execute('SELECT * FROM document_versions WHERE id=?',(version_id,)).fetchone()
            if not row:raise Error('Không tìm thấy phiên bản tệp',404)
            self._document_access(conn,actor,row['document_id'],permission)
            return dict(row)

    def open_file(self,actor_id,version_id,preview=None):
        row=self._file_access(actor_id,version_id)
        if not self.storage:raise Error('Tệp cũ chưa có kiểm tra an toàn khả dụng',423)
        content=self.storage.open_preview(row,preview) if preview else self.storage.open_original(row)
        try:self._file_access(actor_id,version_id)
        except BaseException:
            content.close()
            raise
        return content

    def download_file(self,actor_id,version_id):
        # Internal compatibility only; the HTTP route uses bounded Content.chunks directly.
        with self.open_file(actor_id,version_id) as file:return file.name,b''.join(file.chunks()),file.mime

    def file_status(self,actor_id,version_id):
        self._file_access(actor_id,version_id)
        with connect(self.db_path) as conn:
            row=conn.execute('SELECT * FROM storage_attachments WHERE version_id=?',(version_id,)).fetchone() if self.storage else None
            if row is None and self.storage and self.storage.content_only:
                row={'version_id':version_id,'status':'CHECKING','safety':'UNVERIFIED','reason':'LEGACY_CONTENT_VALIDATION_PENDING','policy':'PRESERVE_ORIGINAL','elapsed_ms':None,'details_json':None}
        result=self.storage.attachment_status(row) if self.storage else {'status':'PRESERVED','safety':'UNVERIFIED','reason':'LEGACY_REQUIRES_LIVE_SCAN','policy':'PRESERVE_ORIGINAL'}
        self._file_access(actor_id,version_id)
        return result

    def retry_file(self,actor_id,payload):
        def change(conn,actor):
            identifier(payload.get('version_id'),'version_id')
            row=conn.execute('SELECT document_id FROM document_versions WHERE id=?',(payload['version_id'],)).fetchone()
            if not row:raise Error('Không tìm thấy phiên bản',404)
            self._document_access(conn,actor,row[0],'files_write')
            job=conn.execute('SELECT j.*,u.temp_key FROM storage_jobs j JOIN storage_attachments a USING(version_id) JOIN storage_uploads u ON u.id=a.upload_id WHERE j.version_id=?',(payload['version_id'],)).fetchone()
            if not job:raise Error('Không tìm thấy job tệp',404)
            if job['state']=='RUNNING':raise Error('Tệp đang được xử lý',409)
            self.storage.restage_retained(conn,payload['version_id'])
            conn.execute("UPDATE storage_jobs SET state='QUEUED',attempts=0,lease_until=0 WHERE version_id=?",(payload['version_id'],))
            if self.storage.content_only:conn.execute("UPDATE storage_attachments SET status='CHECKING',reason='ADMIN_RETRY' WHERE version_id=?",(payload['version_id'],))
            else:conn.execute("UPDATE storage_attachments SET status='CHECKING',safety='UNVERIFIED',reason='ADMIN_RETRY' WHERE version_id=?",(payload['version_id'],))
            audit(conn,actor_id,'FILE_RETRY',payload['version_id'],None,{'status':'CHECKING'})
            return {'version_id':payload['version_id'],'status':'CHECKING'}
        return self._write(actor_id,'files_write','FILE_RETRY',payload,change)

    def unlink_document(self,actor_id,payload):
        def change(conn,actor):
            doc,links=self._document_access(conn,actor,payload.get('document_id'),'files_write')
            device_id=identifier(payload.get('device_id'),'device_id');required(payload,'reason')
            if device_id not in [l['device_id'] for l in links]:raise Error('Liên kết không còn tồn tại',404)
            conn.execute('INSERT INTO document_unlinks VALUES(?,?,?,?,?)',(doc['id'],device_id,actor_id,now(),payload['reason']))
            audit(conn,actor_id,'DOCUMENT_UNLINK',doc['id'],None,{'device_id':device_id,'reason':payload['reason'],'original_retained':True})
            return {'document_id':doc['id'],'device_id':device_id,'original_retained':True}
        return self._write(actor_id,'files_write','DOCUMENT_UNLINK',payload,change)

    def storage_metrics(self,actor_id):
        with connect(self.db_path) as conn:
            actor=self.cmms.actor(conn,actor_id,'files_write');versions=set()
            global_access=actor['site'] is None
            if actor.get('operational'):
                from .auth import has_global_permission
                global_access=has_global_permission(conn,actor_id,'files_write') and has_global_permission(conn,actor_id,'finance_read')
            for row in conn.execute('SELECT a.version_id,v.document_id FROM storage_attachments a JOIN document_versions v ON v.id=a.version_id'):
                if not global_access:
                    try:self._document_access(conn,actor,row['document_id'])
                    except Error:continue
                versions.add(row['version_id'])
        return self.storage.metrics(versions,global_access)

    def _import_access(self,conn,actor,preview,write=False,selected=None,committed=None):
        """Authorize stored destination and current device again, including replays."""
        from .department import scope_device
        if write:self.cmms.actor(conn,actor['id'],'asset_edit')
        applied={r['row']:r.get('device_id') for r in (committed or {}).get('results',[])}
        for row in preview['rows']:
            if selected is not None and row['row'] not in selected:continue
            data=row['data'];did=row.get('device_id') or applied.get(row['row'])
            scopes=[data]
            if did:scopes.append(self._device(conn,actor,did)['data'])
            for scope in scopes:
                scope_device(conn,actor,scope,'registry_import')
                if actor['site'] and scope.get('site')!=actor['site']:raise Error('OUTSIDE_ACTOR_SITE',403)
                if write:scope_device(conn,actor,scope,'asset_edit')
                if row.get('draft_finance') is not None:
                    self.cmms.actor(conn,actor['id'],'finance_read')
                    scope_device(conn,actor,scope,'finance_read')

    def _import_batch(self,conn,actor,batch_id):
        batch=conn.execute('SELECT * FROM registry_imports WHERE id=?',(batch_id,)).fetchone()
        if not batch:raise Error('IMPORT_BATCH_NOT_FOUND',404)
        if batch['actor_id']!=actor['id']:raise Error('IMPORT_BATCH_OWNER_REQUIRED',403)
        return batch

    def preview_import(self,actor_id,payload):
        # Refuse before decoding or parsing an attacker-controlled workbook.
        with connect(self.db_path) as conn:self.cmms.actor(conn,actor_id,'registry_import')
        name=payload.get('file_name');optional_text(name,'file_name',180)
        if not name or not name.lower().endswith('.xlsx') or re.search(r'[\\/:*?"<>|\x00-\x1f]',name):raise Error('Tên workbook không hợp lệ')
        try:content=base64.b64decode(payload.get('base64',''),validate=True)
        except (ValueError,TypeError):raise Error('Nội dung Excel không hợp lệ')
        if not content or len(content)>8*1024*1024:raise Error('Workbook tối đa 8 MiB',413)
        try:
            with zipfile.ZipFile(io.BytesIO(content)) as archive:
                if sum(i.file_size for i in archive.infolist())>80*1024*1024 or any('vbaProject' in n for n in archive.namelist()):raise ValueError()
            formula=openpyxl.load_workbook(io.BytesIO(content),data_only=False)
            cache=openpyxl.load_workbook(io.BytesIO(content),data_only=True)
        except (ValueError,zipfile.BadZipFile,KeyError):raise Error('Workbook không đọc được hoặc vượt phạm vi an toàn')
        sha=hashlib.sha256(content).hexdigest()
        def preview(conn,actor):
            previous=conn.execute('SELECT * FROM registry_imports WHERE sha256=?',(sha,)).fetchone()
            if previous and previous['actor_id']!=actor_id:raise Error('Batch xem trước thuộc tài khoản/vai trò khác; không chia sẻ phiên/quyền nhập',403)
            if previous and (previous['state']=='COMMITTED' or json.loads(previous['preview_json']).get('composition_policy')=='SYSTEM_COMPONENTS_V1' and json.loads(previous['preview_json']).get('code_policy')==CODE_POLICY and json.loads(previous['preview_json']).get('finance_policy')==draft_finance.POLICY):
                out=json.loads(previous['preview_json'])
                self._import_access(conn,actor,out,committed=json.loads(previous['committed_json']) if previous['committed_json'] else None)
                for row in out['rows']:
                    row.setdefault('quantity_source',assess_quantity(row['raw'].get('device_quantity'),'device_quantity' in row['raw'],{'origin':'PRESERVED_PREVIEW','sheet':out['sheet'],'row':row['row']}))
                    row['data']['device_quantity']=1
                return {**out,'batch_id':previous['id'],'import_state':previous['state'],'committed':self._import_current_status(conn,actor,json.loads(previous['committed_json'])) if previous['committed_json'] else None,'quantity_policy':POLICY}
            sheet_name='Nhap_thiet_bi' if 'Nhap_thiet_bi' in cache.sheetnames else 'Thiet_bi' if 'Thiet_bi' in cache.sheetnames else 'devices' if 'devices' in cache.sheetnames else None
            if not sheet_name:raise Error('Cần sheet Nhap_thiet_bi, Thiet_bi hoặc devices; không nhập định mức thành tài sản')
            sheet=cache[sheet_name];fs=formula[sheet_name];header_row=7 if sheet_name=='Nhap_thiet_bi' else 1
            component_rows=composition.workbook_rows(formula,fs,header_row)
            header=[draft_finance.header(HEADERS.get(c.value,c.value)) for c in sheet[header_row]]
            if any(isinstance(h,str) and (h.startswith(('finance_','accounting_')) or h in ('status','confirmed','source_cache_used')) for h in header):
                raise Error('FINANCE_CONFIRMATION_FIELDS_FORBIDDEN',422)
            if len(set(h for h in header if h))!=len([h for h in header if h]):raise Error('Tiêu đề cột trùng')
            if not {'asset_code','bhxh_code','device_name','site'}<=set(header):raise Error('Thiếu cột Mã tài sản, Mã BHXH, Tên thiết bị hoặc Cơ sở')
            if sheet.max_row>10000 or sheet.max_column>100:raise Error('Vượt giới hạn workbook thử nghiệm')
            finance_xml=draft_finance.workbook_values(content,sheet_name) if set(header)&set(draft_finance.FIELDS) else {}
            original_batch=conn.execute('SELECT id FROM import_batches WHERE sha256=?',(sha,)).fetchone()
            source_ids={r['source_row']:r['id'] for r in conn.execute('SELECT * FROM assets WHERE batch_id=?',(original_batch['id'],))} if original_batch else {}
            rows=[]
            for cells in sheet.iter_rows(min_row=header_row+1):
                values=[c.value for c in cells]
                raw={k:v for k,v in zip(header,values) if k not in draft_finance.FIELDS}
                if not any(raw.get(k) is not None and raw.get(k)!='' for k in ['asset_code','bhxh_code','device_name']):continue
                data={k:raw[k] for k in FIELDS if k in raw}
                if 'components' in data:
                    if data['components'] is None:data.pop('components')
                    else:
                        try:data['components']=json.loads(data['components'])
                        except (TypeError,ValueError):raise Error('Cấu thành JSON trong bản thử không hợp lệ',422)
                if data.get('record_kind') is None:data.pop('record_kind',None)
                row_number=cells[0].row;errors=[];flags=[]
                if row_number in component_rows:
                    if data.get('components') is not None:errors.append('Hai nguồn thành phần trong cùng workbook; cần đối soát')
                    data['components']=component_rows[row_number]
                    if 'Serial_thanh_phan' not in formula.sheetnames:flags.append('Thiếu bảng serial thành phần; giữ serial đã lưu, không tự suy diễn')
                site=data.get('site')
                if site not in ['CS1','CS2'] and isinstance(site,str):
                    data['site']='CS1' if 'cơ sở 1' in site.casefold() else 'CS2' if 'cơ sở 2' in site.casefold() else site
                legacy=raw.get('legacy_device_code') or raw.get('device_code')
                if legacy is not None and legacy!=data.get('asset_code'):errors.append('LEGACY_DEVICE_CODE_CONFLICT_OR_REQUIRES_REVIEW')
                if legacy is not None:flags.append('Legacy device_code retained; never interpreted as BHXH')
                for k in CODE_FIELDS:
                    if data.get(k) is not None and not isinstance(data[k],str):errors.append('CODE_NOT_TEXT:'+k)
                    data.setdefault(k,None);data.setdefault(k+'_verified',False)
                provenance={c.column_letter:draft_finance.metadata(c) for c in fs[row_number]
                    if header[c.column-1] not in draft_finance.FIELDS and (c.value is not None or c.comment or c.hyperlink)}
                financial=draft_finance.parse(fs,sheet,row_number,header,sha,name,finance_xml) if set(header)&set(draft_finance.FIELDS) else None
                qty_position=header.index('device_quantity') if 'device_quantity' in header else None
                qty_provenance={'origin':'EXCEL_SOURCE','sha256':sha,'file_name':name,'sheet':sheet_name,'row':row_number,'field':'device_quantity' if qty_position is not None else None,
                                'cell':fs.cell(row_number,qty_position+1).coordinate if qty_position is not None else None,
                                'cell_metadata':provenance.get(fs.cell(row_number,qty_position+1).column_letter) if qty_position is not None else None}
                quantity_source=assess_quantity(raw.get('device_quantity'),qty_position is not None,qty_provenance)
                declared=raw.get('quantity_source_json')
                if declared not in (None,''):
                    try:
                        declared=json.loads(declared)
                        if not isinstance(declared,dict) or type(declared.get('raw_present')) is not bool or 'raw_value' not in declared:raise ValueError()
                        declared_source=assess_quantity(declared['raw_value'],declared['raw_present'],
                            {**qty_provenance,'origin':'DECLARED_EXPORT_SOURCE_UNVERIFIED','declared_provenance':declared.get('provenance'),'previous_record_quantity':declared.get('previous_record_quantity')})
                        if quantity_source['requires_ack']:
                            quantity_source['declared_export_quantity']=declared_source
                        else:
                            declared_source['incoming_quantity_source']=quantity_source
                            quantity_source=declared_source
                    except (ValueError,TypeError):errors.append('QUANTITY_SOURCE_METADATA_INVALID')
                data['device_quantity']=1
                if quantity_source['requires_reconciliation']:flags.append(quantity_source['status'])
                for position,key in enumerate(header):
                    if key in CODE_FIELDS and fs.cell(row_number,position+1).data_type=='f':flags.append('CODE_FORMULA_UNVERIFIED:'+key);data[key+'_verified']=False
                device_id=raw.get('device_id') if raw.get('device_id') is not None else source_ids.get(row_number)
                expected_revision=raw.get('expected_revision')
                status='READY_DRAFT'
                if original_batch and row_number in source_ids:
                    status='NO_OP_SOURCE_ALREADY_IMPORTED';device_id=source_ids[row_number]
                else:
                    try:
                        current=self._device(conn,actor,device_id) if device_id else None
                        if current:self._require_active(current)
                        if current and (type(expected_revision)!=int or expected_revision!=current['revision']):errors.append('STALE_OR_MISSING_EXPECTED_REVISION')
                        data=self._validate_data(conn,data,current['data'] if current else None)
                        if current and current['data'].get('commissioned_year')!=data.get('commissioned_year'):
                            flags.append('COMMISSIONED_YEAR_CHANGED: phép tính tài chính hiện hành sẽ dùng năm mới; nguyên giá lịch sử giữ nguyên')
                        if actor['site'] and data.get('site')!=actor['site']:errors.append('OUTSIDE_ACTOR_SITE')
                        if self._conflicts(conn,data,device_id):errors.append('DUPLICATE_CODE_WITH_CATALOG')
                        flags.extend('SHARED_BHXH_CODE: '+w['message'] for w in self._warnings(conn,data,device_id,actor))
                    except Error as error:errors.append(str(error))
                if financial is not None:
                    financial['commissioned_year']=data.get('commissioned_year')
                    financial['reconciliation']=draft_finance.reconcile(financial,data.get('commissioned_year'))
                    flags.append('FINANCE_UNCONFIRMED: nguồn/cache và phép tính đối chiếu chưa xác nhận kế toán')
                rows.append({'row':row_number,'device_id':device_id,'expected_revision':expected_revision,'data':data,'raw':raw,'cells':provenance,'quantity_source':quantity_source,'errors':errors,'flags':flags,'status':status,**({'draft_finance':financial} if financial is not None else {})})
            if set(component_rows)-{r['row'] for r in rows}:raise Error('Thành phần liên kết dòng hệ thống rỗng; không tự tạo tài sản',422)
            for field in CODE_FIELDS:
                counts=__import__('collections').Counter(r['data'].get(field) for r in rows if isinstance(r['data'].get(field),str) and r['data'][field])
                for row in rows:
                    value=row['data'].get(field)
                    if isinstance(value,str) and value and counts[value]>1:
                        if field=='asset_code':row['errors'].append('DUPLICATE_IN_BATCH:'+field)
                        else:row['flags'].append('SHARED_BHXH_CODE: Mã BHXH dùng chung trong tệp; giữ từng thiết bị độc lập, không tự gộp.')
            for row in rows:
                if row['errors']:row['status']='CONFLICT'
                elif row['status']!='NO_OP_SOURCE_ALREADY_IMPORTED' and row['quantity_source']['requires_ack']:row['status']='READY_DRAFT_QUANTITY_REVIEW'
                row['problems']=self._problems(row['data']) if not row['errors'] else row['errors']
                if row['quantity_source']['requires_reconciliation']:row['problems'].append('Số lượng nguồn: '+row['quantity_source']['status']+'; giữ raw, hồ sơ = 1, không tách máy/tính lại tiền')
            batch_id=previous['id'] if previous else internal_id('RIMP');out={'batch_id':batch_id,'file_name':name,'sha256':sha,'bytes':len(content),'sheet':sheet_name,'rows':rows,'counts':dict(__import__('collections').Counter(r['status'] for r in rows)),'source_only':True,'code_policy':CODE_POLICY,'import_state':'PREVIEWED'}
            out['quantity_policy']=POLICY
            out['composition_policy']='SYSTEM_COMPONENTS_V1'
            out['finance_policy']=draft_finance.POLICY
            self._import_access(conn,actor,out)
            if previous:
                # Re-evaluate uncommitted staging under the new code policy only on
                # an explicit preview request; source bytes and committed batches stay intact.
                conn.execute('UPDATE registry_imports SET preview_json=? WHERE id=?',(js(out),batch_id))
            else:conn.execute('INSERT INTO registry_imports VALUES(?,?,?,?,?,?,?,?,?)',(batch_id,sha,name,content,js(out),'PREVIEWED',None,actor_id,now()))
            audit(conn,actor_id,'REGISTRY_IMPORT_PREVIEW',batch_id,None,{'sha256':sha,'rows':len(rows),'counts':out['counts']})
            return out
        # Hydration goes through the same ACL/policy checks on every replay. Generic
        # receipts retain identifiers only, never the financial preview or metadata.
        try:return self._write(actor_id,'registry_import','IMPORT_PREVIEW',payload,preview,
                               receipt_guard=preview,receipt_filter=lambda out:{'batch_id':out['batch_id']},receipt_hydrate=True)
        finally:formula.close();cache.close()

    def commit_import(self,actor_id,payload):
        def guard(conn,actor):
            batch=self._import_batch(conn,actor,payload.get('batch_id'))
            committed=json.loads(batch['committed_json']) if batch['committed_json'] else None
            preview=json.loads(batch['preview_json'])
            selected=[r['row'] for r in committed['results']] if committed else payload.get('selected_rows')
            if not isinstance(selected,list) or not selected or any(type(n)!=int for n in selected) or len(set(selected))!=len(selected):raise Error('INVALID_SELECTED_ROWS',422)
            self._import_access(conn,actor,preview,write=True,selected=selected,committed=committed)
        def commit(conn,actor):
            identifier(payload.get('batch_id'),'batch_id')
            batch=conn.execute('SELECT * FROM registry_imports WHERE id=?',(payload['batch_id'],)).fetchone()
            if not batch:raise Error('Không tìm thấy batch',404)
            if batch['actor_id']!=actor_id:raise Error('Batch thuộc tài khoản/vai trò khác',403)
            guard(conn,actor)
            if batch['state']=='COMMITTED':return self._import_current_status(conn,actor,json.loads(batch['committed_json']))
            preview=json.loads(batch['preview_json']);selected=payload.get('selected_rows')
            if preview.get('finance_policy')!=draft_finance.POLICY:raise Error('FINANCE_POLICY_CHANGED_REPREVIEW_REQUIRED',409)
            if not isinstance(selected,list) or not selected or any(type(n)!=int for n in selected) or len(set(selected))!=len(selected):raise Error('Cần chọn từng dòng hợp lệ trong bản xem trước')
            by_row={r['row']:r for r in preview['rows']};results=[]
            for number in selected:
                row=by_row.get(number)
                if not row or row['status']=='CONFLICT':raise Error('Dòng xung đột không được nhập: '+str(number),409)
                if row['status']=='NO_OP_SOURCE_ALREADY_IMPORTED':results.append({'row':number,'device_id':row['device_id'],'no_op':True});continue
                quantity_source=row.get('quantity_source') or assess_quantity(row['raw'].get('device_quantity'),'device_quantity' in row['raw'],{'origin':'PRESERVED_PREVIEW','sheet':preview['sheet'],'row':number})
                if quantity_source['requires_ack'] and payload.get('quantity_reconciliation_ack') is not True:raise Error('Cần xác nhận đưa số lượng nguồn không hợp lệ/khác 1 vào đối soát; không tách máy hoặc tính lại tiền',409)
                old=self._device(conn,actor,row['device_id']) if row['device_id'] else None
                if old:
                    from .department import scope_device
                    scope_device(conn,actor,old['data'],'asset_edit')
                if old and old['revision']!=row['expected_revision']:raise Error('Hồ sơ đổi sau xem trước; nhập bị chặn',409)
                incoming={**{k:v for k,v in row['data'].items() if k in FIELDS},'device_quantity':1}
                if 'components' in incoming:
                    existing={c['component_id'] for c in (old['data'].get('components',[]) if old else [])}
                    incoming['components']=[c if c.get('component_id') in existing else {k:v for k,v in c.items() if k!='component_id'} for c in incoming['components']]
                data=self._validate_data(conn,incoming,old['data'] if old else None)
                if self._conflicts(conn,data,row['device_id']):raise Error('Mã trùng phát sinh sau xem trước',409)
                result=self._persist(conn,actor,old,data,'DRAFT',f'Import {batch["sha256"]} · {preview["sheet"]}!{number}')
                if not old:conn.execute('UPDATE registry_devices SET source_json=? WHERE device_id=?',(js({'batch_id':batch['id'],'sha256':batch['sha256'],'file_name':batch['file_name'],'sheet':preview['sheet'],'row':number,'raw':row['raw'],'cells':row['cells']}),result['device_id']))
                record_quantity(conn,result['device_id'],result['revision'],f'IMPORT:{batch["sha256"]}:{number}',quantity_source)
                if row.get('draft_finance') is not None:
                    draft_finance.persist(conn,result['device_id'],result['revision'],batch['id'],number,row['draft_finance'])
                results.append({'row':number,**result})
            out={'batch_id':batch['id'],'results':results,'applied':sum(not r.get('no_op') for r in results),'no_op':sum(bool(r.get('no_op')) for r in results),'state':'COMMITTED'}
            conn.execute("UPDATE registry_imports SET state='COMMITTED',committed_json=? WHERE id=?",(js(out),batch['id']))
            audit(conn,actor_id,'REGISTRY_IMPORT_COMMIT',batch['id'],None,{'sha256':batch['sha256'],'device_ids':[r['device_id'] for r in results],'applied':out['applied'],'no_op':out['no_op']})
            return out
        return self._write(actor_id,'registry_import','IMPORT_COMMIT',payload,commit,receipt_guard=guard)

    def lookup(self,actor_id,token):
        identifier(token,'qr_token')
        with connect(self.db_path) as conn:
            actor=self.cmms.actor(conn,actor_id)
            row=conn.execute('SELECT device_id FROM registry_devices WHERE qr_token=?',(token,)).fetchone()
            if not row:raise Error('Không tìm thấy mã tra cứu local',404)
            device=self._device(conn,actor,row[0])
            return {'device_id':device['device_id'],'qr_token':token,'scope':'LOCAL_SIMULATION_LOOKUP; no production QR issued'}

    def save_finance(self,actor_id,payload):
        return asset_finance.save(self,actor_id,payload)

    def _export_current_rows(self,conn,actor,rows):
        from .department import scope_device
        scopes=set()
        for offset in range(0,len(rows),500):
            batch=rows[offset:offset+500]
            ids=[row['device_id'] for row in batch]
            current={row['device_id']:row for row in conn.execute(
                'SELECT * FROM registry_devices WHERE device_id IN ('+','.join('?' for _ in ids)+')',ids)}
            for row in batch:
                device=current.get(row['device_id'])
                if device is None:raise Error('Không tìm thấy hồ sơ tài sản',404)
                device={**dict(device),'data':json.loads(device['data_json'])}
                data=device['data']
                if actor['site'] and data.get('site')!=actor['site']:raise Error('Tài sản ngoài phạm vi cơ sở được cấp',403)
                key=(data.get('site'),data.get('using_department_id'))
                if key not in scopes:
                    scope_device(conn,actor,data)
                    scope_device(conn,actor,data,'registry_export')
                    scopes.add(key)
                if device['revision']!=row['revision']:raise Error('Hồ sơ đã đổi khi xuất; tải lại',409)
                yield row,device

    def _checked_export(self,actor_id,rows,closing,result,catalogs=None):
        # Serialization can outlast grants or receive a concurrent edit; check again before returning bytes.
        with connect(self.db_path) as conn:
            conn.execute('BEGIN')
            actor=self.cmms.actor(conn,actor_id,'registry_export')
            self.cmms.actor(conn,actor_id)
            for row,current in self._export_current_rows(conn,actor,rows):
                if 'finance' not in row:continue
                projection=asset_finance.project(conn,actor,current,closing)
                if projection is None:raise Error('Quyền đọc tài chính đã đổi khi xuất; tải lại',403)
                if (projection['revision'],projection['schema_status'])!=(row['finance']['revision'],row['finance']['schema_status']):
                    raise Error('Dữ liệu tài chính đã đổi khi xuất; tải lại',409)
            if catalogs is not None:
                # A second connection can wait on a writer whose COMMIT is blocked by this snapshot.
                visible={row['id']:row for row in self._catalog_rows(conn,actor)}
                for row in catalogs:
                    current=visible.get(row['id'])
                    if current is None:raise Error('Quyền đọc danh mục đã đổi khi xuất; tải lại',403)
                    if current!=row:raise Error('Danh mục đã đổi khi xuất; tải lại',409)
        return result

    def export(self,actor_id,filters=None,format='json'):
        with connect(self.db_path) as conn:self.cmms.actor(conn,actor_id,'registry_export')
        rows=self._read_rows(actor_id,filters or {},detailed=False);catalogs=self.catalogs(actor_id)
        closing=(filters or {}).get('as_of_year')
        with connect(self.db_path) as conn:
            conn.execute('BEGIN')
            actor=self.cmms.actor(conn,actor_id,'registry_export')
            self.cmms.actor(conn,actor_id)
            for row,current in self._export_current_rows(conn,actor,rows):
                projection=asset_finance.project(conn,actor,current,closing)
                row.pop('finance',None)
                if projection is not None:row['finance']=projection
        keys=['device_id','expected_revision','record_state','qr_token',*(k if k!='components' else 'components_json' for k in FIELDS),'quantity_source_json']
        values=[{'device_id':r['device_id'],'expected_revision':r['revision'],'record_state':r['state'],'qr_token':r['qr_token'],**r['data'],
                 'quantity_source_json':js(r['quantity_review']) if r['quantity_review']['status']!='MANUAL_POLICY_ONE' else None} for r in rows]
        financial=[{'device_id':r['device_id'],**asset_finance.export_values(r['finance'])} for r in rows if 'finance' in r]
        if format=='json':
            for row,item in zip(rows,values):
                if 'finance' in row:item['finance']=row['finance']
        if format=='json':return self._checked_export(actor_id,rows,closing,(js({'scope':'LOCAL_SIMULATION_NOT_OFFICIAL','devices':values,'catalogs':catalogs,'exported_at':now()}).encode(),'application/json; charset=utf-8','tai-san-mo-phong.json'),catalogs)
        for item in values:
            item['components_json']=js(item['components']) if 'components' in item else None
        if format=='csv':
            if financial:
                keys+=list(asset_finance.EXPORT_FIELDS)
                by_id={r['device_id']:r for r in financial}
                for item in values:item.update(by_id.get(item['device_id'],{}))
            buffer=io.StringIO(newline='');writer=csv.writer(buffer);writer.writerow(keys)
            for r in values:
                writer.writerow([csv_cell(r.get(k)) for k in keys])
            return self._checked_export(actor_id,rows,closing,(('\ufeff'+buffer.getvalue()).encode('utf-8'),'text/csv; charset=utf-8','tai-san-nguyen-chuoi.csv'))
        if format!='xlsx':raise Error('Định dạng xuất không hợp lệ')
        keys=[k for k in keys if k!='components_json']
        # Refuse lossy values before opening any write-only worksheet temporary files.
        composition.check_excel_rows(len(values));composition.check_excel_rows(len(catalogs));composition.check_excel_rows(len(financial))
        for row in values:composition.check_excel_row([row.get(k) for k in keys])
        for cells,serials in composition.excel_component_rows(values):
            for serial in serials:composition.check_excel_row([serial])
        catalog_values=[[c['id'],c['kind'],c['code'],c['name'],c['revision'],c['selectable'],js(c['data'])] for c in catalogs]
        for cells in catalog_values:composition.check_excel_row(cells)
        finance_keys=['device_id',*asset_finance.EXPORT_FIELDS]
        for item in financial:composition.check_excel_row([item.get(k) for k in finance_keys])
        book=openpyxl.Workbook(write_only=True);sheet=book.create_sheet('Thiet_bi')
        sheet.freeze_panes='A2'
        for index in range(1,len(keys)+1):sheet.column_dimensions[openpyxl.utils.get_column_letter(index)].width=24
        sheet.append(keys)
        for row in values:
            composition.append_text_row(sheet,[row.get(k) for k in keys])
        sheet.auto_filter.ref=f'A1:{openpyxl.utils.get_column_letter(len(keys))}{len(values)+1}'
        composition.export_workbook(book,values)
        master=book.create_sheet('Danh_muc');master.freeze_panes='A2';master.append(['id','kind','code','name','revision','selectable','data_json'])
        for cells in catalog_values:composition.append_text_row(master,cells)
        master.auto_filter.ref=f'A1:G{len(catalogs)+1}'
        if financial:
            finance_sheet=book.create_sheet('Tai_chinh_tinh')
            finance_sheet.freeze_panes='A2'
            finance_sheet.append(finance_keys)
            for item in financial:
                composition.append_text_row(finance_sheet,[item.get(k) for k in finance_keys])
            finance_sheet.auto_filter.ref=f'A1:{openpyxl.utils.get_column_letter(len(finance_keys))}{len(financial)+1}'
        buffer=io.BytesIO();book.save(buffer);book.close()
        return self._checked_export(actor_id,rows,closing,(buffer.getvalue(),'application/vnd.openxmlformats-officedocument.spreadsheetml.sheet','tai-san-hai-ma.xlsx'),catalogs)
