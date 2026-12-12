import html
import json
import sqlite3
import uuid
from collections import Counter
from datetime import datetime, timezone

from .db import audit, connect, js, now, verify_audit

CHECKLIST = [
 {'key':'DOI_CHIEU_HO_SO','label':'Đối chiếu đúng thiết bị và phiên bản hồ sơ (mô phỏng)'},
 {'key':'BANG_CHUNG_SUA','label':'Có ghi nhận và bằng chứng sửa chữa (mô phỏng)'},
 {'key':'THU_MO_PHONG','label':'Ghi nhận kết quả thử trong tình huống kiểm thử (mô phỏng)'},
]
PERMISSIONS = {
  'reporter':{'read','report','handover','export','files_read','registry_export'},
  'dispatcher':{'read','triage','assign','wait','resume','reopen','export','files_read','registry_export'},
  'technician':{'read','start','wait','resume','finish','export','files_read','registry_export'},
  'inspector':{'read','check','export','files_read','registry_export'},
  'releaser':{'read','release','export','files_read','registry_export'},
  'admin':{'read','import','backup','audit','export','asset_edit','asset_confirm','catalog_edit','files_read','files_write','finance_read','registry_import','registry_export'},
 'viewer':{'read'},
}
# Only simulated workflow roles may supplement the steps they performed. This
# grants no general registry editing or authority to any real person.
for _role in ('reporter','dispatcher','technician','inspector','releaser'):
    PERMISSIONS[_role].add('repair_files_write')

LEGACY_PERMISSIONS={role:set(permissions) for role,permissions in PERMISSIONS.items()}

ACTION_STATES = {'accept':['MOI_BAO'], 'start':['DA_GIAO','DANG_SUA'], 'finish':['DANG_SUA'], 'check':['CHO_KIEM_TRA'],
    'release':['CHO_DUYET'], 'handover':['CHO_BAN_GIAO'], 'wait':['DA_GIAO','DANG_SUA','CHO_KIEM_TRA'],
    'plan':['DA_GIAO','DANG_SUA','CHO'],
    'resume':['CHO'], 'reopen':['CHO_KIEM_TRA','CHO_DUYET','CHO_BAN_GIAO','CHO_HO_SO','DONG'],
    'supplement':['CHO_HO_SO','CHO_DUYET','DANG_SUA'],
    'correct':['MOI_BAO','DANG_SUA','CHO_KIEM_TRA','CHO_DUYET','CHO_BAN_GIAO','CHO_HO_SO','DONG']}
ACTION_LABELS = {'report':'Gửi báo hỏng', 'accept':'Tiếp nhận và giao việc', 'start':'Nhận và bắt đầu sửa',
    'plan':'Cập nhật phương án / tiến độ',
    'complete_f01':'Hoàn thiện F01 theo mẫu đề xuất',
    'finish':'Ghi hoàn tất công việc sửa', 'check':'Xác nhận kết quả kiểm tra',
    'release':'Xác nhận quyết định KIỂM THỬ', 'handover':'Xác nhận bàn giao sau sửa',
    'wait':'Ghi lý do chờ', 'resume':'Tiếp tục xử lý', 'reopen':'Sửa / kiểm tra lại',
    'supplement':'Bổ sung hồ sơ', 'correct':'Đính chính bằng bản mới'}
EVENT_ACTIONS = {'F01_BAO_HONG':'report', 'F02_BAN_DAU_VA_DANH_GIA':'triage',
    'WO_GIAO_VIEC':'assign', **{k.upper():k for k in ACTION_LABELS},
    'START':'start','TRIAGE':'triage','ASSIGN':'assign'}
PERMISSIONS['dispatcher'].update({'accept','supplement','correct'})
PERMISSIONS['reporter'].add('correct')
PERMISSIONS['inspector'].add('correct')


class Error(Exception):
    def __init__(self, message, status=422):
        super().__init__(message)
        self.status=status

CONFIRMED_RECORD_REQUIRED = 'Hồ sơ thiết bị chưa được chốt nên chưa thể thực hiện nghiệp vụ. Vẫn có thể xem lịch sử và hoàn thiện thông tin tại Danh mục tài sản; chốt hồ sơ không cấp quyền sử dụng thiết bị.'

def required(data, *fields):
    for field in fields:
        if not isinstance(data.get(field), str) or not data[field].strip():
            raise Error('Thiếu trường bắt buộc: '+field)
        if len(data[field])>10000:
            raise Error('Nội dung quá dài: '+field)

def identifier(value, field='entity_id'):
    if not isinstance(value,str) or not value.strip() or len(value)>128:
        raise Error('Định danh phải là chuỗi không rỗng, tối đa 128 ký tự: '+field)
    return value

def timestamp(value, future=False):
    try:
        d=datetime.fromisoformat(value.replace('Z','+00:00'))
        if not d.tzinfo:
            raise ValueError()
        if future and d<=datetime.now(timezone.utc):
            raise ValueError()
        return d.isoformat()
    except (ValueError,TypeError,AttributeError):
        raise Error('Mốc thời gian cần có múi giờ'+(' và nằm trong tương lai' if future else ''))

def decode(row):
    if row is None:return None
    out=dict(row)
    for key in list(out):
        if key.endswith('_json'):
            value=out.pop(key)
            out[key[:-5]]=json.loads(value) if value else None
    return out

def new_id(prefix):
    return prefix+'-'+uuid.uuid4().hex[:16].upper()

class Service:
    def __init__(self, db_path, storage=None):
        self.db_path=db_path;self.storage=storage

    def actor(self, conn, actor_id, permission='read'):
        if permission=='complete_f01':permission='report'
        identifier(actor_id,'actor_id')
        from .auth import operational,actor as authenticated_actor
        if operational(conn):return authenticated_actor(conn,actor_id,permission)
        row=conn.execute('SELECT * FROM actors WHERE id=?',(actor_id,)).fetchone()
        if not row or not row['active'] or not row['simulation']:
            raise Error('Vai trò mô phỏng không hợp lệ hoặc đã thu hồi',403)
        actor=dict(row)
        from .repair_schema import enabled
        roles={actor['role']}
        repair_enabled=enabled(conn) and conn.execute("SELECT 1 FROM registry_meta WHERE key='repair_demo_only' AND value='SYNTHETIC_REPAIR_V1'").fetchone()
        if repair_enabled:roles.update(r[0] for r in conn.execute('SELECT role FROM repair_actor_roles WHERE actor_id=?',(actor_id,)))
        actor['roles']=sorted(roles)
        permissions=PERMISSIONS if repair_enabled else LEGACY_PERMISSIONS
        actor['permissions']=sorted(set().union(*(permissions.get(role,set()) for role in roles)))
        from .department import grants
        department_grants=grants(conn,actor_id)
        if department_grants is not None:
            actor['permissions']=sorted(set().union(*(set(g['permissions']) for g in department_grants)))
            actor['department_ids']=sorted({g['department_id'] for g in department_grants})
        if permission not in actor['permissions']:
            raise Error('Vai trò mô phỏng thiếu quyền: '+permission,403)
        return actor

    def asset(self,conn,actor,asset_id, require_pilot=False,permission='read'):
        if permission=='complete_f01':permission='report'
        identifier(asset_id)
        row=conn.execute('SELECT * FROM assets WHERE id=?',(asset_id,)).fetchone()
        if not row:raise Error('Không tìm thấy thiết bị',404)
        if actor['site'] and actor['site']!=row['site']:
            raise Error('Thiết bị ngoài phạm vi cơ sở của vai trò mô phỏng',403)
        if (require_pilot or permission not in ('read','export','files_read','registry_export')) and conn.execute("SELECT 1 FROM sqlite_master WHERE name='registry_devices'").fetchone():
            device=conn.execute("SELECT state FROM registry_devices WHERE state='CANCELLED' AND (legacy_asset_id=? OR device_id=?)",(asset_id,asset_id)).fetchone()
            if device and device['state']=='CANCELLED':raise Error('Hồ sơ đã hủy nháp; chỉ được xem hoặc khôi phục',409)
        from .department import enabled,scope_device
        if enabled(conn):
            registry=conn.execute('SELECT data_json FROM registry_devices WHERE legacy_asset_id=?',(asset_id,)).fetchone()
            if not registry:raise Error('Thiết bị chưa có hồ sơ dùng chung',409)
            scope_device(conn,actor,json.loads(registry[0]),permission)
        from .lifecycle import check_operation
        if permission not in ('read','export','files_read','registry_export','finance_read'):
            linked=conn.execute('SELECT device_id FROM registry_devices WHERE legacy_asset_id=?',(asset_id,)).fetchone() if conn.execute("SELECT 1 FROM sqlite_master WHERE name='registry_devices'").fetchone() else None
            if linked:check_operation(conn,linked[0],permission)
        from .auth import operational
        if require_pilot and operational(conn):
            device=conn.execute('SELECT state,data_json FROM registry_devices WHERE legacy_asset_id=?',(asset_id,)).fetchone()
            if not device or device['state']!='CONFIRMED':raise Error(CONFIRMED_RECORD_REQUIRED,409)
        elif require_pilot and not row['pilot']:
            raise Error('Thiết bị chưa thuộc tập 24 máy kiểm thử',409)
        return decode(row)

    def wo(self,conn,actor,wo_id,assigned=False):
        identifier(wo_id)
        row=conn.execute('SELECT * FROM work_orders WHERE id=?',(wo_id,)).fetchone()
        if not row:raise Error('Không tìm thấy lệnh',404)
        self.asset(conn,actor,row['asset_id'],True)
        from .assignment import can_work
        if assigned and row['assigned_to']!=actor['id'] and not can_work(conn,self,actor['id'],row['request_id']):
            raise Error('Kỹ thuật viên chưa được giao lệnh này',403)
        return decode(row)

    @staticmethod
    def expect(row,data,states):
        if data.get('revision')!=row['revision']:
            raise Error('Hồ sơ đã thay đổi. Tải lại trước khi thao tác.',409)
        if row['status'] not in states:
            raise Error('Trạng thái chưa cho phép thao tác: '+row['status'],409)

    def bootstrap(self,actor_id=None):
        with connect(self.db_path) as conn:
            current=self.actor(conn,actor_id) if actor_id else None
            from .auth import operational,roster_grants
            real=operational(conn)
            actors=[] if real else [dict(r) for r in conn.execute('SELECT id,name,role,site,active FROM actors WHERE active=1')]
            if real:
                if current:
                    grants=roster_grants(conn);own=grants.get(actor_id,[])
                    for row in conn.execute('SELECT id,name,role,site,active FROM actors WHERE active=1 AND simulation=0'):
                        other=grants.get(row['id'],[])
                        if row['id']==actor_id or any(a['department_id'] in ('*',b['department_id']) and (not a['site'] or a['site']==b['site']) for a in own for b in other):
                            visible=dict(row);visible['roles']=sorted({g['role'] for g in other})
                            visible['permissions']=sorted({p for g in other for p in g['permissions']})
                            visible['role']='technician' if 'technician' in visible['roles'] else visible['roles'][0] if visible['roles'] else 'viewer'
                            actors.append(visible)
            from pathlib import Path
            form_fields={'fields':[],'common':[]} if real else json.loads((Path(__file__).resolve().parent.parent/'config/repair-form-fields.json').read_text('utf-8'))
            from .storage import MIMES,StorageConfig
            config=self.storage.config if self.storage else StorageConfig()
            from .forms import enabled as forms_enabled
            from .maintenance import enabled as maintenance_enabled
            checklist=CHECKLIST
            if real:
                from .auth import workflow_settings
                try:checklist=workflow_settings(conn,'repair_policy')['checklist']
                except Error:checklist=[]
            return {'maintenance_enabled':maintenance_enabled(conn),'actors':actors,'current':current,'checklist':checklist,'form_fields':form_fields,'forms_proposal_enabled':not real and forms_enabled(conn),
                    'repair_files':{'max_upload_bytes':config.max_upload_bytes,'extensions':list(MIMES),
                        'scanner_available':bool(self.storage and self.storage.scanner.available),
                        'content_validation_only':bool(self.storage and self.storage.content_only),
                        'scanner_mode':getattr(self.storage.scanner,'tag','RUNTIME_REAL_OR_UNAVAILABLE') if self.storage else 'UNAVAILABLE'},
                    'permissions':current['permissions'] if current else []}

    def overview(self,actor_id):
        with connect(self.db_path) as conn:
            actor=self.actor(conn,actor_id)
            scope='WHERE site=?' if actor['site'] else ''
            params=(actor['site'],) if actor['site'] else ()
            assets=[]
            for row in conn.execute('SELECT * FROM assets '+scope,params):
                try:self.asset(conn,actor,row['id'])
                except Error:continue
                assets.append(row)
            ids={r['id'] for r in assets}
            requests=[dict(r) for r in conn.execute('SELECT id,asset_id,status,created_at FROM requests ORDER BY created_at DESC') if r['asset_id'] in ids]
            orders=[decode(r) for r in conn.execute('SELECT * FROM work_orders ORDER BY created_at DESC') if r['asset_id'] in ids]
            quality=Counter()
            for r in assets:quality.update(json.loads(r['flags_json']))
            batch=conn.execute('SELECT report_json FROM import_batches ORDER BY rowid DESC LIMIT 1').fetchone()
            report=json.loads(batch[0]) if batch else {}
            return {'catalog_count':len(assets),'pilot_count':sum(r['pilot'] for r in assets),
                    'open_requests':sum(r['status']!='DONG' for r in requests),'waiting':sum(r['status']=='CHO' for r in orders),
                    'release_pending':sum(r['status']=='CHO_DUYET' for r in orders),'requests':requests,'orders':orders,
                    'quality_counts':dict(quality),'source_person_rows':report.get('source_person_rows',report.get('source_people_count',0)),
                    'final_person_rows':report.get('final_reference',{}).get('people',0) if report.get('final_reference') else 0}

    @staticmethod
    def _asset_display_snapshot(conn):
        """Batch display labels inside the caller's transaction, never permissions."""
        tables={r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type='table' AND name IN ('registry_devices','catalog_records')")}
        departments={r['id']:r['name'] for r in conn.execute("SELECT id,name FROM catalog_records WHERE kind='department'")} if 'catalog_records' in tables else {}
        return {'has_registry':'registry_devices' in tables,'departments':departments}

    @staticmethod
    def asset_display(conn,asset,*,snapshot=None,registry_record=None):
        """Add current read-only labels; never replace bridge IDs or source snapshots."""
        registry=registry_record
        has_registry=snapshot['has_registry'] if snapshot is not None else conn.execute("SELECT 1 FROM sqlite_master WHERE name='registry_devices'").fetchone()
        if has_registry and registry is None:
            registry=conn.execute('SELECT device_id,state,data_json FROM registry_devices WHERE legacy_asset_id=?',(asset['id'],)).fetchone()
        department_labels=snapshot['departments'] if snapshot is not None else None
        data=json.loads(registry['data_json']) if registry else {}
        raw=asset.get('raw') if isinstance(asset.get('raw'),dict) else {}

        def first(source,*keys):
            # Empty/whitespace strings are recorded values, not an absent field.
            return next((source[key] for key in keys if source.get(key) is not None),None)

        def value(key,*source_keys):
            # A present NULL is an explicit current value, never a stale-source fallback.
            return data[key] if key in data else first(raw,key,*source_keys)

        def department(kind):
            key=kind+'_department_id';department_id=value(key)
            from .presentation import department_name
            # Non-string legacy IDs retain SQLite's original binding/affinity rules.
            name=department_labels.get(department_id) if department_labels is not None and isinstance(department_id,str) and department_id else department_name(conn,department_id)
            if name is not None:return department_id,name
            source_key='source_'+kind+'_department'
            vietnamese='Chọn đơn vị sử dụng' if kind=='using' else 'Tên đơn vị quản lý'
            names=(kind+'_department_name',source_key,vietnamese)
            # Clearing/changing a canonical assignment must not revive an old raw name.
            sources=(data,) if key in data or any(k in data for k in names) else (data,raw)
            for source in sources:
                snapshot=source.get(key+'_snapshot')
                if not isinstance(snapshot,dict):snapshot={}
                if department_id and snapshot.get('id')==department_id and snapshot.get('name') is not None:
                    return department_id,snapshot['name']
                name=first(source,*names)
                if name is not None:return department_id,name
            return department_id,None

        using_id,using_name=department('using')
        managing_id,managing_name=department('managing')
        return {**asset,'device_id':registry['device_id'] if registry else None,
            'asset_code':value('asset_code','Mã tài sản'),'bhxh_code':value('bhxh_code','Mã BHXH'),
            'using_department_id':using_id,'managing_department_id':managing_id,
            'using_department_name':using_name,'managing_department_name':managing_name,
            'operating_condition':value('operating_condition','Tình trạng hoạt động ghi nhận','Điều kiện vận hành'),
            'record_state':registry['state'] if registry else None}

    def assets(self,actor_id,query='',pilot=True,legacy_only=False):
        with connect(self.db_path) as conn:
            actor=self.actor(conn,actor_id)
            rows=[]
            q=query.casefold()
            where=' WHERE NOT EXISTS(SELECT 1 FROM registry_devices d WHERE d.legacy_asset_id=assets.id)' if legacy_only and conn.execute("SELECT 1 FROM sqlite_master WHERE name='registry_devices'").fetchone() else ''
            for row in conn.execute('SELECT * FROM assets'+where+' ORDER BY site,source_row'):
                if actor['site'] and actor['site']!=row['site']:continue
                try:asset=self.asset(conn,actor,row['id'])
                except Error:continue
                if pilot and not row['pilot']:continue
                display=self.asset_display(conn,asset)
                if display.get('record_state')=='CANCELLED':continue
                if q and q not in ' '.join(str(display.get(k) or '') for k in ['name','source_code','model','serial','source_department','asset_code','bhxh_code','using_department_name','managing_department_name','operating_condition']).casefold():continue
                rows.append(display)
            return rows

    def detail(self,actor_id,asset_id,request_id=None,summary=False):
        with connect(self.db_path) as conn:
            conn.execute('BEGIN')
            actor=self.actor(conn,actor_id)
            asset=self.asset(conn,actor,asset_id)
            requests=[decode(r) for r in conn.execute('SELECT * FROM requests WHERE asset_id=? ORDER BY created_at DESC',(asset_id,))]
            if request_id and not any(r['id']==request_id for r in requests):raise Error('Phiếu không thuộc thiết bị hoặc phạm vi hiện tại',404)
            orders=[decode(r) for r in conn.execute('SELECT * FROM work_orders WHERE asset_id=? ORDER BY created_at DESC',(asset_id,))]
            request_ids={r['id'] for r in requests}
            wo_ids={r['id'] for r in orders}
            request_keys=js(sorted(request_ids));order_keys=js(sorted(wo_ids))
            checks=[decode(r) for r in conn.execute(
                'SELECT * FROM inspections WHERE request_id IN (SELECT value FROM json_each(?)) ORDER BY rowid',(request_keys,))]
            from .repair_schema import enabled
            releases=[dict(r) for r in conn.execute(
                'SELECT * FROM releases WHERE wo_id IN (SELECT value FROM json_each(?)) ORDER BY rowid',(order_keys,))]
            forms=[];closure={}
            if enabled(conn):
                from .repair_workflow import Workflow
                flow=Workflow(self)
                forms=[decode(r) for r in conn.execute(
                    'SELECT * FROM repair_forms WHERE request_id IN (SELECT value FROM json_each(?)) ORDER BY rowid',(request_keys,))]
                for release in releases:
                    invalid=conn.execute('SELECT reason,at FROM release_invalidations WHERE release_id=?',(release['id'],)).fetchone()
                    release['no_longer_applies']=bool(invalid);release['invalidation']=dict(invalid) if invalid else None
                closure={w['id']:flow.closure_blockers(conn,actor,w) for w in orders if w['status']=='CHO_HO_SO'}
            handovers=[dict(r) for r in conn.execute(
                'SELECT * FROM handovers WHERE wo_id IN (SELECT value FROM json_each(?)) ORDER BY rowid',(order_keys,))]
            relevant_ids={asset_id}|request_ids|wo_ids|{c['id'] for c in checks}|{r['id'] for r in releases}|{h['id'] for h in handovers}
            history=[] if summary else [decode(r) for r in conn.execute(
                'SELECT * FROM audit WHERE entity_id IN (SELECT value FROM json_each(?)) ORDER BY seq',(js(sorted(relevant_ids)),))]
            from .registry import Registry
            visible_history=[]
            for e in history:
                if e['action'] in ('REPAIR_FILE_LINKED','REPAIR_FILE_UNLINKED'):
                    try:Registry(self.db_path,self.storage)._document_access(conn,actor,(e.get('after') or {}).get('document_id'))
                    except Error:continue
                visible_history.append(e)
            from .forms import readable
            for row,key in [(r,'triage') for r in requests]+[(w,'repair') for w in orders]+[(i,'checklist') for i in checks]:
                if not readable(self,conn,actor,row.get(key)):row[key]={'redacted':True,'reason':'Không còn quyền đọc tham chiếu tài liệu'}
            for event in visible_history:
                if not readable(self,conn,actor,event.get('after')):event['after']={'redacted':True,'reason':'Quyền tài liệu hiện tại không cho đọc nguồn snapshot'}
                if not readable(self,conn,actor,event.get('before')):event['before']={'redacted':True,'reason':'Quyền tài liệu hiện tại không cho đọc nguồn snapshot'}
            history=visible_history
            device=conn.execute('SELECT device_id,state,data_json FROM registry_devices WHERE legacy_asset_id=?',(asset_id,)).fetchone()
            blocked_reason=CONFIRMED_RECORD_REQUIRED if actor.get('operational') and (not device or device['state']!='CONFIRMED') else None
            events=[]
            for event in history:
                if event['action'] not in EVENT_ACTIONS:continue
                context=self.read_event_context(conn,actor,event['seq'])
                can_upload=True;upload_reason=None
                try:self.file_context(conn,actor,context)
                except Error as error:can_upload=False;upload_reason=str(error)
                attachments=self.event_files(conn,actor,context)
                for attachment in attachments:attachment['can_unlink']=attachment['can_unlink'] and can_upload
                events.append({**event,'stage':context['stage'],'label':ACTION_LABELS.get(context['stage'],context['stage']),
                    'context':context,'verification':'MO_PHONG_CHUA_XAC_MINH',
                    'can_upload':can_upload,'upload_disabled_reason':upload_reason,
                    'attachments':attachments})
            from .forms import postrepair_reference
            for form in forms:
                if form['stage']=='finish':form['postrepair_reference']=postrepair_reference(conn,form)
                if not readable(self,conn,actor,form['payload']):form['payload']={'redacted':True,'reason':'Quyền tài liệu hiện tại không cho đọc nguồn snapshot'}
            from .presentation import present_records,RecordPresenter
            present_records(conn,forms,events,handovers,history)
            waiting=[w for w in orders if w['status']=='CHO' and isinstance(w.get('wait'),dict)]
            if waiting:
                presenter=RecordPresenter(conn,ids=[w['wait'].get('owner') for w in waiting])
                for w in waiting:w['wait_presentation']={'owner':presenter.actor(w['wait'].get('owner'))}
            from .assignment import task
            selected=request_id or next((r['id'] for r in requests if r['status']!='DONG'),requests[0]['id'] if requests else None)
            assignment=task(conn,selected) if selected else None
            actions=self.action_options(conn,actor,asset,[r for r in requests if r['id']==request_id] if request_id else requests,[w for w in orders if w['request_id']==request_id] if request_id else orders)
            if blocked_reason:
                for option in actions:option.update(enabled=False,reason=blocked_reason)
            selected_wo=next((w for w in orders if w['request_id']==selected),None)
            handling=flow.handling(conn,selected_wo) if enabled(conn) and selected_wo else None
            two_party=bool(enabled(conn) and flow.two_party(conn,selected_wo));return_blockers=[]
            try:two_party_available=bool(enabled(conn) and flow.two_party_available(conn))
            except Error:two_party_available=False
            transition_reason=flow.legacy_transition_reason(conn,selected_wo) if enabled(conn) and selected_wo else 'Không có WO cần chuyển tiếp'
            prior_finish=flow.latest_finish(conn,selected_wo) if enabled(conn) and selected_wo else None
            inspection_only=bool(selected_wo and not selected_wo.get('repair_revision') and selected_wo['status']=='DONG' and conn.execute("SELECT 1 FROM sqlite_master WHERE name='department_events'").fetchone() and conn.execute("SELECT 1 FROM department_events WHERE request_id=? AND kind='inspection_receipt' AND json_extract(payload_json,'$.accepted')=1",(selected,)).fetchone())
            if inspection_only:
                selected_wo['inspection_only']=True
                current=conn.execute("""SELECT * FROM department_events WHERE request_id=? AND kind='inspection_decision'
                    AND json_extract(payload_json,'$.decision')='allow' ORDER BY rowid DESC LIMIT 1""",(selected,)).fetchone()
                if current and device:
                    from .fault_actions import decision_blocker
                    reason=decision_blocker(conn,self,json.loads(device['data_json']),decode(current))
                    if reason:return_blockers=[reason]
                    else:selected_wo['inspection_use_decided']=True
            if not inspection_only and two_party and selected_wo['status'] in ('CHO_BAN_GIAO','CHO_HO_SO','DONG'):
                try:flow.two_party_basis(conn,actor,selected_wo,received=selected_wo['status'] in ('CHO_HO_SO','DONG'))
                except Error as exc:return_blockers=[str(exc)]
            display_asset=self.asset_display(conn,asset)
            if two_party and return_blockers and selected_wo['status']=='DONG':
                display_asset['recorded_sim_state']=display_asset['sim_state']
                if display_asset['sim_state']!='CACH_LY':display_asset['sim_state']='DUNG_SU_DUNG'
            repair_ready=bool(not inspection_only and two_party and selected_wo['status']=='DONG' and asset['sim_state']=='DUOC_SU_DUNG' and not return_blockers)
            if summary:response={'asset':display_asset,'workflow_blocked_reason':blocked_reason}
            else:response={'two_party':two_party,'two_party_available':two_party_available,'return_blockers':return_blockers,
                'legacy_transition':{'available':transition_reason is None,'reason':transition_reason,'prior_form_id':prior_finish['id'] if prior_finish else None},
                'repair_ready':repair_ready,'use_allowed_scope':'REPAIR_WORKFLOW_ONLY',
                # Compatibility alias for existing repair clients, never a certificate or clinical-use decision.
                'use_allowed':repair_ready,
                'registry_data':json.loads(device['data_json']) if device else {},'assignment':assignment,'handling':{k:handling[k] for k in ('route','needs','stage','local_ready')} if handling else None,'asset':display_asset,'device_id':device[0] if device else None,'requests':requests,'orders':orders,
                'inspections':checks,'releases':releases,'handovers':handovers,'history':history,
                'repair_events':events,'forms':forms,'closure_blockers':closure,'selected_request_id':request_id,'actions':actions,'workflow_blocked_reason':blocked_reason}
        self._recheck_detail_access(actor_id,asset_id,response)
        return response

    def _recheck_detail_access(self,actor_id,asset_id,response):
        """Recheck only data being returned, after the initial read connection closes."""
        with connect(self.db_path) as conn:
            conn.execute('BEGIN')
            actor=self.actor(conn,actor_id)
            self.asset(conn,actor,asset_id)
            if 'repair_events' not in response:return
            from .registry import Registry
            from .forms import reference_access
            registry=Registry(self.db_path,self.storage)
            document_ids={f['document_id'] for e in response['repair_events'] for f in e['attachments']}
            try:
                for document_id in document_ids:
                    _,links=registry._document_access(conn,actor,document_id)
                    if not any(link['device_id']==response['device_id'] for link in links):
                        raise Error('Tệp không còn gắn với thiết bị',403)
                for event in response['history']:
                    if (event['action'] in ('REPAIR_FILE_LINKED','REPAIR_FILE_UNLINKED') and
                            not (event.get('after') or {}).get('redacted')):
                        registry._document_access(conn,actor,(event.get('after') or {}).get('document_id'))
                payloads=[r.get('triage') for r in response['requests']]
                payloads += [w.get('repair') for w in response['orders']]
                payloads += [i.get('checklist') for i in response['inspections']]
                payloads += [f.get('payload') for f in response['forms']]
                payloads += [e.get(side) for e in response['history'] for side in ('before','after')]
                reference_access(self,conn,actor,payloads)
            except Error:
                raise Error('Quyền hồ sơ hoặc tệp đã thay đổi; tải lại',403)
            if document_ids:
                links={};removed=set()
                for row in conn.execute("SELECT id,reference_json FROM registry_links WHERE device_id=? AND kind='SUA_CHUA'",(response['device_id'],)):
                    ref=json.loads(row['reference_json'])
                    if ref.get('relation')=='REPAIR_ATTACHMENT':links[row['id']]=ref
                    if ref.get('relation')=='REPAIR_ATTACHMENT_UNLINK':removed.add(ref.get('link_id'))
                for event in response['repair_events']:
                    for item in event['attachments']:
                        ref=links.get(item['link_id']) or {}
                        if (ref.get('document_id')!=item['document_id'] or
                                ref.get('version_id')!=item['version']['id'] or
                                ref.get('context')!=event['context'] or
                                item['active']!=(item['link_id'] not in removed)):
                            raise Error('Liên kết tệp sửa chữa đã thay đổi; tải lại',409)

    def event_context(self,conn,actor,seq):
        # Mutation, draft and file-write callers retain the confirmation guard.
        return self._event_context(conn,actor,seq,require_confirmed=True)

    def read_event_context(self,conn,actor,seq):
        # History remains readable after an edit creates a new device draft.
        # Asset/device scope and document ACLs are still checked on the read path.
        return self._event_context(conn,actor,seq,require_confirmed=False)

    def _event_context(self,conn,actor,seq,require_confirmed):
        if type(seq)!=int or seq<1:raise Error('Sự kiện bước không hợp lệ')
        event=decode(conn.execute('SELECT * FROM audit WHERE seq=?',(seq,)).fetchone())
        if event and event['action'] in ('DEPARTMENT_PROBLEM','DEPARTMENT_FAULT_PENDING','DEPARTMENT_SUPPLEMENT'):
            from .department import scope_device
            source=event['after']
            device=conn.execute('SELECT legacy_asset_id,data_json FROM registry_devices WHERE device_id=?',(source['device_id'],)).fetchone()
            if not device or not device[0]:raise Error('Cần xác định thiết bị trước khi gắn ảnh.',409)
            data=json.loads(device[1])
            scope_device(conn,actor,data)
            if source['department_id']!=data.get('using_department_id') or source.get('site')!=data.get('site'):
                raise Error('Khoa hoặc cơ sở nguồn đã thay đổi.',409)
            self.asset(conn,actor,device[0],require_confirmed)
            return {'device_id':source['device_id'],'request_id':source['request_id'],'wo_id':None,'stage':'report','event_seq':seq}
        if event and event['action']=='REPAIR_DRAFT':
            draft=event['after'];self.asset(conn,actor,draft['asset_id'],require_confirmed)
            device=conn.execute('SELECT device_id FROM registry_devices WHERE legacy_asset_id=?',(draft['asset_id'],)).fetchone()
            if not device:raise Error('Mất liên kết thiết bị',409)
            return {'device_id':device[0],'request_id':draft['request_id'],'wo_id':draft['wo_id'],'stage':draft['stage'],'event_seq':seq}
        if not event or event['action'] not in EVENT_ACTIONS:raise Error('Không tìm thấy sự kiện sửa chữa',404)
        stage=EVENT_ACTIONS[event['action']]
        if stage in ('report','triage','complete_f01') or (stage=='correct' and 'wo_id' in event['after'] and event['after']['wo_id'] is None):
            request=conn.execute('SELECT * FROM requests WHERE id=?',(event['entity_id'],)).fetchone();wo_id=None
        else:
            wo=conn.execute('SELECT * FROM work_orders WHERE id=?',(event['entity_id'],)).fetchone()
            request=conn.execute('SELECT * FROM requests WHERE id=?',(wo['request_id'],)).fetchone() if wo else None
            wo_id=wo['id'] if wo else None
        if not request:raise Error('Sự kiện mất liên kết yêu cầu',409)
        self.asset(conn,actor,request['asset_id'],require_confirmed)
        device=conn.execute('SELECT device_id,revision FROM registry_devices WHERE legacy_asset_id=?',(request['asset_id'],)).fetchone()
        if not device:raise Error('Thiết bị chưa có hồ sơ dùng chung',409)
        return {'device_id':device['device_id'],'request_id':request['id'],'wo_id':wo_id,
            'stage':stage,'event_seq':seq}

    def file_context(self,conn,actor,context):
        if not isinstance(context,dict) or set(context)!={'device_id','request_id','wo_id','stage','event_seq'}:
            raise Error('Cần đúng thiết bị / yêu cầu / WO / bước / sự kiện')
        actual=self.event_context(conn,actor,context['event_seq'])
        if actual!=context:raise Error('Tệp không khớp bước hoặc hồ sơ',409)
        from .repair_workflow import Workflow
        permission=Workflow(self).permission(conn,actor['id'],actual['stage'],actual['request_id'])
        current=self.actor(conn,actor['id'],permission)
        device=conn.execute('SELECT legacy_asset_id FROM registry_devices WHERE device_id=?',(actual['device_id'],)).fetchone()
        self.asset(conn,current,device['legacy_asset_id'],True,permission=permission)
        self.asset(conn,current,device['legacy_asset_id'],True,permission='repair_files_write')
        event=conn.execute('SELECT actor_id FROM audit WHERE seq=?',(actual['event_seq'],)).fetchone()
        if event['actor_id']!=actor['id']:raise Error('Chỉ người đã thực hiện bước được bổ sung tệp',403)
        if actual['wo_id'] and actual['stage']=='finish':self.wo(conn,actor,actual['wo_id'],True)
        return actual

    def event_files(self,conn,actor,context):
        from .registry import Registry
        reg=Registry(self.db_path,self.storage)
        docs={d['id']:d for d in reg._documents(conn,actor,context['device_id'])}
        links=[decode(r) for r in conn.execute("SELECT * FROM registry_links WHERE device_id=? AND kind='SUA_CHUA' ORDER BY rowid",(context['device_id'],))]
        removed={r['reference'].get('link_id') for r in links if r['reference'].get('relation')=='REPAIR_ATTACHMENT_UNLINK'}
        result=[]
        for link in links:
            ref=link['reference']
            if ref.get('relation')!='REPAIR_ATTACHMENT' or ref.get('context')!=context:continue
            doc=docs.get(ref['document_id'])
            version=next((v for v in doc['versions'] if v['id']==ref['version_id']),None) if doc else None
            if not version:continue
            result.append({'link_id':link['id'],'document_id':doc['id'],'title':doc['title'],
                'document_revision':doc['revision'],
                'version':version,'active':link['id'] not in removed,'actor_id':link['actor_id'],'at':link['at'],
                'verified':False,'supplement_only':True,'can_unlink':link['actor_id']==actor['id'] and 'repair_files_write' in actor['permissions']})
        return result

    def evidence_blockers(self,conn,actor,wo):
        from .repair_workflow import Workflow
        from .repair_schema import enabled
        return Workflow(self).technical_blockers(conn,actor,wo) if enabled(conn) else ['Quy trình cần DB kiểm thử bốn chặng']

    def action_options(self,conn,actor,asset,requests,orders):
        from .repair_workflow import Workflow
        return Workflow(self).options(conn,actor,asset,requests,orders)

    def save_draft(self,actor_id,data):
        from .repair_workflow import Workflow
        return Workflow(self).draft(actor_id,data)

    def draft(self,actor_id,action,entity):
        from .repair_workflow import Workflow
        return Workflow(self).get_draft(actor_id,action,entity)

    def reconcile_pending(self):
        from .repair_workflow import Workflow
        from .repair_schema import enabled
        with connect(self.db_path) as conn:
            if not enabled(conn):return
            conn.execute('BEGIN IMMEDIATE')
            Workflow(self).reconcile(conn)

    def import_report(self,actor_id):
        with connect(self.db_path) as conn:
            actor=self.actor(conn,actor_id)
            if actor.get('operational'):
                from .auth import has_global_permission
                if not has_global_permission(conn,actor_id,'import'):
                    raise Error('Global source reconciliation requires an explicit current global import grant',403)
            elif actor['role'] not in ('admin','dispatcher'):
                raise Error('Đối soát toàn bộ nguồn dành cho quản trị/điều phối mô phỏng',403)
            row=conn.execute('SELECT report_json FROM import_batches ORDER BY rowid DESC LIMIT 1').fetchone()
            return json.loads(row[0]) if row else None

    def mutate(self,actor_id,action,entity_id,data):
        from .repair_workflow import Workflow
        from .auth import check_write
        with connect(self.db_path) as c:check_write(c,data)
        identifier(entity_id)
        return Workflow(self).mutate(actor_id,action,entity_id,data)

    def export(self,actor_id,asset_id):
        with connect(self.db_path) as conn:
            actor=self.actor(conn,actor_id,'export')
            self.asset(conn,actor,asset_id,permission='export')
        data=self.detail(actor_id,asset_id)
        data['export_scope']='Bản tổng hợp nội dung công việc từ hồ sơ hệ thống; không tự sinh chữ ký.' if actor.get('operational') else 'BẢN KIỂM THỬ LOCAL. Mọi kiểm tra, quyết định và bàn giao là mô phỏng. Không có giá trị cho phép sử dụng lâm sàng.'
        data['exported_at']=now()
        with connect(self.db_path) as conn:
            self.asset(conn,self.actor(conn,actor_id,'export'),asset_id,permission='export')
            audit(conn,actor_id,'XUAT_HO_SO',asset_id,None,{'scope':'MO_PHONG','at':data['exported_at']})
        return data

    def export_form(self,actor_id,form_id,require_ready=False):
        from .repair_schema import enabled
        with connect(self.db_path) as conn:
            actor=self.actor(conn,actor_id,'export');identifier(form_id)
            if not enabled(conn):raise Error('Biểu mẫu chỉ có trong bản kiểm thử bốn chặng',409)
            form=decode(conn.execute('SELECT * FROM repair_forms WHERE id=?',(form_id,)).fetchone())
            if not form:raise Error('Không tìm thấy bản đã chốt',404)
            req=conn.execute('SELECT * FROM requests WHERE id=?',(form['request_id'],)).fetchone()
            if not req:raise Error('Mất liên kết F01',409)
            self.asset(conn,actor,req['asset_id'],True,'export')
            from .forms import reference_access
            reference_access(self,conn,actor,form['payload'])
            if require_ready:
                from .repair_workflow import Workflow
                flow=Workflow(self)
                for file in conn.execute('SELECT * FROM repair_form_files WHERE form_id=?',(form_id,)):
                    link=conn.execute('SELECT reference_json FROM registry_links WHERE id=?',(file['link_id'],)).fetchone()
                    if not link:raise Error('Mất liên kết bằng chứng',409)
                    flow.file_ready(conn,actor,json.loads(link[0]),file['link_id'])
            context=self.event_context(conn,actor,form['event_seq'])
            from .forms import postrepair_reference
            from .presentation import RecordPresenter
            return {**form,'presentation':RecordPresenter(conn,[form['payload']],[form['actor_id']]).work(form),'files':self.event_files(conn,actor,context),'postrepair_reference':postrepair_reference(conn,form),
                'export_scope':'Nội dung công việc đã ghi nhận; giờ hệ thống là giờ xác nhận. Không tự sinh chữ ký.' if form['payload'].get('content_model')=='work-content-v1' else 'KIỂM THỬ — Mẫu đề xuất do người dùng cung cấp; chưa xác nhận Bệnh viện ban hành. Chưa có bằng chứng chữ ký/ngày ký hợp lệ để điền.'}

    def blank_form(self,actor_id,kind):
        from .forms import enabled,configuration,template_bytes
        with connect(self.db_path) as c:
            self.actor(c,actor_id,'export')
            if not enabled(c):raise Error('Mẫu đề xuất chỉ mở trong KIỂM THỬ',403)
            if kind not in ('F01','F02'):raise Error('Không tìm thấy mẫu',404)
            return template_bytes(configuration()['templates'][kind])


    def repair_page(self,actor_id,filters=None,*,export=False):
        from .query import page_rows,vietnam_day_bounds
        filters=filters or {};first,last=vietnam_day_bounds(filters)
        with connect(self.db_path) as conn:
            from .department import grants
            conn.execute('BEGIN');actor=self.actor(conn,actor_id);observed_grants=grants(conn,actor_id);assets={}
            display_snapshot=self._asset_display_snapshot(conn)
            if actor.get('operational'):
                from .auth import _authorize_device
                # Read-only projection in this transaction; the existing fresh
                # account, grant and per-asset checks below still gate the result.
                aliases={'_read_device_id','_read_state','_read_data_json','_read_legacy_asset_id'}
                records=conn.execute('SELECT a.*,r.legacy_asset_id AS _read_legacy_asset_id,r.device_id AS _read_device_id,r.state AS _read_state,r.data_json AS _read_data_json FROM assets a LEFT JOIN registry_devices r ON r.legacy_asset_id=a.id ORDER BY a.id')
                for raw in records:
                    try:
                        identifier(raw['id'])
                        if actor['site'] and actor['site']!=raw['site']:continue
                        if raw['_read_legacy_asset_id'] is None:continue
                        _authorize_device(actor,json.loads(raw['_read_data_json']),'read',observed_grants)
                    except Error:continue
                    asset=decode({k:raw[k] for k in raw.keys() if k not in aliases})
                    record={'device_id':raw['_read_device_id'],'state':raw['_read_state'],'data_json':raw['_read_data_json']}
                    assets[raw['id']]=self.asset_display(conn,asset,snapshot=display_snapshot,registry_record=record)
            else:
                for raw in conn.execute('SELECT * FROM assets ORDER BY id'):
                    try:asset=self.asset(conn,actor,raw['id'])
                    except Error:continue
                    assets[raw['id']]=self.asset_display(conn,asset,snapshot=display_snapshot)
            del display_snapshot
            names={r['id']:r['name'] for r in conn.execute('SELECT id,name FROM actors')}
            from .assignment import config as assignment_config
            tasks={t['request_id']:dict(t) for t in conn.execute('SELECT * FROM assignment_tasks')} if assignment_config(conn).get('enabled') else {}
            orders={r['request_id']:decode(r) for r in conn.execute('SELECT * FROM work_orders ORDER BY created_at,id')};rows=[];base=[]
            assigned={}
            for raw in conn.execute('SELECT id,asset_id,status,created_at,occurred_at,symptom FROM requests ORDER BY created_at DESC,id DESC'):
                if raw['asset_id'] not in assets:continue
                request=dict(raw);asset=assets[raw['asset_id']];order=orders.get(raw['id'])
                task=tasks.get(request['id'])
                assignee=None;phase='Chờ tiếp nhận'
                if order:
                    assignee=order['assigned_to'];phase='Đã tiếp nhận kỹ thuật'
                elif task:
                    if task['acknowledged_at']:
                        assignee=task['acknowledged_by'];phase='Đã nhận việc'
                    elif task['exception']:
                        phase='Chờ điều phối'
                    else:
                        assignee=task['lead_id'];phase='Được phân công'
                if assignee:
                    assigned[assignee]=names.get(assignee,assignee)
                    phase+=' · '+assigned[assignee]
                item={'request':request,'asset':asset,'order':order,'assignee_label':phase}
                base.append(item)
                if any(filters.get(k) and filters[k]!=value for k,value in [('request_status',request['status']),('order_status',(order or {}).get('status')),('department_id',asset.get('using_department_id')),('site',asset['site']),('assignee_id',assignee)]):continue
                at=datetime.fromisoformat(request['created_at']).astimezone(timezone.utc).isoformat()
                if first and at<first or last and at>=last:continue
                text=' '.join(str(v or '') for v in (request['id'],request['symptom'],(order or {}).get('id'),asset.get('name'),asset.get('asset_code'),asset.get('bhxh_code'),asset.get('model'),asset.get('serial'))).casefold()
                if filters.get('q') and filters['q'].casefold() not in text:continue
                rows.append(item)
            page=page_rows(rows,filters,None if export else 50)
            departments={a['using_department_id']:a.get('using_department_name') or a['using_department_id'] for a in assets.values() if a.get('using_department_id')}
            options={'departments':[{'value':k,'label':v} for k,v in sorted(departments.items(),key=lambda x:(x[1],x[0]))],'assignees':[{'value':k,'label':v} for k,v in sorted(assigned.items(),key=lambda x:(x[1],x[0]))],'sites':sorted({a['site'] for a in assets.values()}),'request_statuses':sorted({r['request']['status'] for r in base}),'order_statuses':sorted({r['order']['status'] for r in base if r['order']})}
        with connect(self.db_path) as conn:
            current=self.actor(conn,actor_id)
            if grants(conn,actor_id)!=observed_grants or any(current.get(k)!=actor.get(k) for k in ('site','permissions','department_ids','roles')):raise Error('Phạm vi quyền đã đổi; tải lại',403)
            if current.get('operational') and actor.get('operational'):
                # Check every asset contributing rows or filter options at one fresh read point.
                # Join on the legacy key: a linked registry row can have a NULL device_id.
                live=conn.execute('''SELECT a.id,a.site,r.legacy_asset_id,r.data_json
                    FROM json_each(?) ids LEFT JOIN assets a ON a.id=ids.value
                    LEFT JOIN registry_devices r ON r.legacy_asset_id=a.id
                    ORDER BY ids.key''',(js(list(assets)),)).fetchall()
                for row in live:
                    if row['id'] is None:raise Error('Không tìm thấy thiết bị',404)
                    if current['site'] and current['site']!=row['site']:
                        raise Error('Thiết bị ngoài phạm vi cơ sở của vai trò mô phỏng',403)
                    if row['legacy_asset_id'] is None:raise Error('Thiết bị chưa có hồ sơ dùng chung',409)
                    _authorize_device(current,json.loads(row['data_json']),'read',observed_grants)
                # The SELECT has completed. Observe grant expiry or revocation before release.
                self.actor(conn,actor_id)
                if grants(conn,actor_id)!=observed_grants:raise Error('Phạm vi quyền đã đổi; tải lại',403)
            else:
                for aid in assets:self.asset(conn,current,aid)
        return {**page,'scoped_total':len(base),'filter_options':options,'scope':'CURRENT_ROLE_AND_FILTERS','date_basis':'REQUEST_CREATED_AT_UTC_PLUS_7'}

    def audit_log(self,actor_id,filters=None,*,export=False):
        from .query import page_rows,vietnam_day_bounds,utc_microseconds
        filters=filters or {};first,last=vietnam_day_bounds(filters)
        with connect(self.db_path) as conn:
            conn.execute('BEGIN');self.actor(conn,actor_id,'audit')
            where=[];params=[]
            for key in ('actor_id','action'):
                if filters.get(key):where.append('a.'+key+'=?');params.append(filters[key])
            if filters.get('q'):
                conn.create_function('audit_search',2,lambda value,q:int(str(q).casefold() in str(value or '').casefold()))
                where.append("audit_search(a.entity_id||' '||a.action||' '||a.actor_id||' '||COALESCE(p.name,''),?)=1");params.append(filters['q'])
            # SQLite date functions can round a microsecond before midnight into
            # the next day. Both count and page use the same exact integer key.
            if first or last:conn.create_function('audit_instant_us',1,utc_microseconds,deterministic=True)
            if first:where.append('audit_instant_us(a.at)>=?');params.append(utc_microseconds(first))
            if last:where.append('audit_instant_us(a.at)<?');params.append(utc_microseconds(last))
            sql=' FROM audit a LEFT JOIN actors p ON p.id=a.actor_id'+(' WHERE '+' AND '.join(where) if where else '')
            total=conn.execute('SELECT COUNT(*)'+sql,params).fetchone()[0]
            if export:
                from .composition import check_excel_rows
                check_excel_rows(total)
                return {'events':[dict(r) for r in conn.execute(
                    'SELECT a.seq,a.at,a.actor_id,a.action,a.entity_id'+sql+' ORDER BY a.seq DESC',params)]}
            page=page_rows(range(total),filters,250,250);page.pop('rows')
            events=[decode(r) for r in conn.execute('SELECT a.*'+sql+' ORDER BY a.seq DESC LIMIT ? OFFSET ?',[*params,page['limit'],page['offset']])]
            actors=[{'id':r[0],'label':(r[1] or r[0])+' · '+r[0]} for r in conn.execute('SELECT DISTINCT a.actor_id,p.name FROM audit a LEFT JOIN actors p ON p.id=a.actor_id ORDER BY p.name,a.actor_id')]
            actions=[r[0] for r in conn.execute('SELECT DISTINCT action FROM audit ORDER BY action')]
            response={'verification':verify_audit(conn),'events':events,**page,'scope_total':conn.execute('SELECT COUNT(*) FROM audit').fetchone()[0],'filter_options':{'actors':actors,'actions':actions},'scope':'AUDIT_PERMISSION_AND_FILTERS'}
        # A read grant does not substitute for the privileged audit permission.
        with connect(self.db_path) as conn:
            conn.execute('BEGIN');self.actor(conn,actor_id,'audit')
        return response

def export_html(data):
    asset=data['asset']
    title=html.escape(asset['source_code']+' · '+asset['name'])
    from .presentation import display_data,display_time
    payload=html.escape(json.dumps(display_data(data),ensure_ascii=False,indent=2))
    return f'''<!doctype html><html lang="vi"><meta charset="utf-8"><title>Hồ sơ kiểm thử {title}</title>
<style>body{{font:14px system-ui;margin:30px;color:#152f3b}}h1{{font-size:24px}}.notice{{padding:18px;background:#fff2cf;border:1px solid #e5c564}}pre{{white-space:pre-wrap;word-break:break-word;line-height:1.5}}@media print{{body{{margin:10mm}}}}</style>
<h1>Hồ sơ thiết bị {title}</h1><p class="notice">{html.escape(data['export_scope'])}</p>
<p>Asset_ID: {html.escape(asset['id'])} · Xuất lúc {html.escape(display_time(data['exported_at']))}</p>
<p>F01 → F02 Ban đầu → WO/F04 → F02 Sau sửa → Quyết định mô phỏng → Bàn giao → Lịch sử</p>
<pre>{payload}</pre></html>'''

def export_form_html(data):
    if data['payload'].get('content_model')=='work-content-v1':
        from .forms import content_rows,CONTENT_STAGES
        rows=''.join('<tr><th>'+html.escape(label)+'</th><td><pre>'+html.escape(value)+'</pre></td></tr>' for label,value in content_rows(data))
        return '<!doctype html><html lang="vi"><meta charset="utf-8"><title>'+html.escape(data['id'])+'</title><body><main><h1>'+html.escape(CONTENT_STAGES.get(data['stage'],'Nội dung công việc'))+'</h1><p>'+html.escape(data['export_scope'])+'</p><table>'+rows+'</table></main></body></html>'
    from pathlib import Path
    schema=json.loads((Path(__file__).resolve().parent.parent/'config/repair-form-fields.json').read_text('utf-8'))
    labels={x['key']:x['label'] for x in schema['fields']+schema['common']}
    from .presentation import display_data,display_time
    fields=(data.get('presentation') or {}).get('fields') or {}
    data=display_data(data)
    data['payload']={k:fields.get(k,v) for k,v in data['payload'].items()}
    rows=''.join('<tr><th>'+html.escape(labels.get(k,k))+'</th><td><pre>'+html.escape(js(v) if isinstance(v,(dict,list)) else str(v))+'</pre></td></tr>' for k,v in data['payload'].items())
    return '<!doctype html><html lang="vi"><meta charset="utf-8"><title>'+html.escape(data['id'])+'</title><link rel="stylesheet" href="/style.css"><body><main><h1>'+html.escape(data['id'])+'</h1><p class="warning-box">'+html.escape(data['export_scope'])+'</p><p>'+html.escape(((data.get('presentation') or {}).get('actor') or {}).get('label','Chưa có tên người xác nhận')+' · '+data['at'])+'</p><table>'+rows+'</table><pre>'+html.escape(js(data['files']))+'</pre></main></body></html>'
