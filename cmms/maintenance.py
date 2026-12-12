"""Maintenance occurrences over the shared registry; immutable revisions, explicit dates."""
import json
import math
from datetime import date, datetime, timezone
from decimal import Decimal, InvalidOperation

from .db import audit, connect, js
from .department import Department, scope_device
from .registry import optional_date, optional_text
from .service import Error, identifier, new_id, required, timestamp
from .repair_workflow import Workflow

SCHEMA = '''
CREATE TABLE IF NOT EXISTS maintenance_revisions (
 record_id TEXT NOT NULL, revision INTEGER NOT NULL CHECK(revision>0),
 device_id TEXT NOT NULL REFERENCES registry_devices(device_id), payload_json TEXT NOT NULL,
 device_snapshot_json TEXT NOT NULL, actor_id TEXT NOT NULL REFERENCES actors(id),
 at TEXT NOT NULL, action TEXT NOT NULL, reason TEXT,
 PRIMARY KEY(record_id,revision)
);
CREATE INDEX IF NOT EXISTS maintenance_device ON maintenance_revisions(device_id,record_id,revision);
CREATE TABLE IF NOT EXISTS maintenance_readings (
 device_id TEXT NOT NULL REFERENCES registry_devices(device_id), kind TEXT NOT NULL CHECK(kind IN ('HOURS','CYCLES')),
 revision INTEGER NOT NULL CHECK(revision>0), value REAL NOT NULL CHECK(value>=0),
 observed_at TEXT NOT NULL, source_ref TEXT NOT NULL, actor_id TEXT NOT NULL REFERENCES actors(id), at TEXT NOT NULL,
 PRIMARY KEY(device_id,kind,revision)
);
'''

PLAN_FIELDS = {'kind','anticipated_on','due_on','schedule_source','assignee_id','performer_unit',
               'procedure_ref','release_required','next_schedule','reminder_days','follows_record_id',
               'planned_work','execution_mode','completion_requirements','performer_name','check_required'}
EXEC_FIELDS = {'completed_on','started_on','work_done','procedure_ref','before_condition','after_result',
               'performer_unit','performer_name','execution_mode','measurement_ref','open_findings','parts','cost_amount','cost_currency','attachments','next_schedule'}
PERMISSION = {'plan':'assign','edit':'assign','confirm_schedule':'assign','update':'finish',
              'complete':'finish','correct':'finish','resolve_finding':'finish','meter':'finish',
              'check':'check','release':'release'}


def enabled(c):
    return bool(c.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='maintenance_revisions'").fetchone())


def initialize_maintenance(db):
    from .service import Service
    with connect(db) as c:
        Workflow(Service(db)).guard(c)
        if c.execute("SELECT COUNT(*) FROM assets WHERE source_ref IS NULL OR source_ref<>'QA:repair'").fetchone()[0]:
            raise Error('Chỉ cấu hình bảo trì trên dữ liệu KIỂM THỬ giả lập',403)
        if c.execute("SELECT COUNT(*) FROM actors WHERE simulation<>1 OR id NOT LIKE 'SIM-%'").fetchone()[0]:
            raise Error('DB kiểm thử có tài khoản ngoài phạm vi mô phỏng',403)
        triggers=''.join(f"CREATE TRIGGER IF NOT EXISTS {table}_no_{op.lower()} BEFORE {op} ON {table} BEGIN SELECT RAISE(ABORT,'maintenance history is append only'); END;"
            for table in ('maintenance_revisions','maintenance_readings') for op in ('UPDATE','DELETE'))
        c.executescript('BEGIN IMMEDIATE;'+SCHEMA+triggers+'COMMIT;')


def number(value, field, integer=False):
    if value is None:return None
    try:valid=type(value) in (int,float) and math.isfinite(value) and value>=0 and (not integer or value==int(value))
    except (OverflowError,ValueError):valid=False
    if not valid:
        raise Error('Giá trị không âm'+(' nguyên' if integer else '')+' không hợp lệ: '+field)
    return int(value) if integer else value


def thresholds(value, field, integer=False):
    if not isinstance(value,list) or len(value)>50:raise Error('Mốc nhắc cần danh sách rõ ràng: '+field)
    values=[number(v,field,integer) for v in value]
    if None in values or len(set(values))!=len(values):raise Error('Mốc nhắc trùng hoặc thiếu: '+field)
    return sorted(values,reverse=True)


class Maintenance:
    def __init__(self,registry,clock=None):
        self.r=registry;self.s=registry.cmms
        self.clock=clock or (lambda:datetime.now(timezone.utc))

    def guard(self,c):
        Workflow(self.s).guard(c)
        if not enabled(c):raise Error('Chưa cấu hình bảo trì trên DB KIỂM THỬ',409)

        from .auth import operational,workflow_settings
        if operational(c):workflow_settings(c,'maintenance_policy')

    def day(self,c):return Department(self.r,self.clock).day(c)

    def instant(self):return self.clock().astimezone(timezone.utc).isoformat()

    def head(self,c,rid,did=None):
        identifier(rid,'record_id')
        row=c.execute('SELECT * FROM maintenance_revisions WHERE record_id=? ORDER BY revision DESC LIMIT 1',(rid,)).fetchone()
        if not row or (did and row['device_id']!=did):raise Error('Không tìm thấy đúng lần bảo trì của thiết bị',404)
        return self.decode(row)

    @staticmethod
    def decode(row):
        r=dict(row);r['payload']=json.loads(r.pop('payload_json'));r['device_snapshot']=json.loads(r.pop('device_snapshot_json'))
        return r

    def heads(self,c,did=None,*,device_ids=None):
        params=[did] if did else [];scope=' AND r.device_id=?' if did else ''
        if device_ids is not None:
            scope+=' AND r.device_id IN (SELECT value FROM json_each(?))'
            params.append(js(list(device_ids)))
        return [self.decode(r) for r in c.execute('''SELECT r.* FROM maintenance_revisions r
            WHERE NOT EXISTS(SELECT 1 FROM maintenance_revisions n WHERE n.record_id=r.record_id AND n.revision>r.revision)'''
            +scope+' ORDER BY r.at DESC,r.rowid DESC',params)]

    def meters(self,c,did):
        result={}
        for kind in ('HOURS','CYCLES'):
            row=c.execute('SELECT * FROM maintenance_readings WHERE device_id=? AND kind=? ORDER BY revision DESC LIMIT 1',(did,kind)).fetchone()
            result[kind]=dict(row) if row else None
        return result

    def assignees(self,c,actor,device=None):
        result=[]
        for row in c.execute('SELECT id,name FROM actors WHERE active=1 ORDER BY name'):
            try:
                a=self.s.actor(c,row['id'],'finish')
                if device:
                    self.r._device(c,a,device['device_id']);scope_device(c,a,device['data'],'finish')
                result.append({'id':row['id'],'name':row['name']})
            except Error:continue
        return result

    def files(self,c,actor,refs,did,ready=False):
        if not isinstance(refs,list) or len(refs)>50:raise Error('Danh sách tệp không hợp lệ')
        seen=set()
        for ref in refs:
            if not isinstance(ref,dict) or set(ref)!={'document_id','version_id'}:raise Error('Tệp cần đúng mã tài liệu và phiên bản')
            identifier(ref['document_id'],'document_id');identifier(ref['version_id'],'version_id')
            if ref['version_id'] in seen:raise Error('Phiên bản tệp bị lặp')
            seen.add(ref['version_id']);_,links=self.r._document_access(c,actor,ref['document_id'])
            if did not in {r['device_id'] for r in links}:raise Error('Tệp chưa liên kết đúng thiết bị',403)
            if not c.execute('SELECT 1 FROM document_versions WHERE id=? AND document_id=?',(ref['version_id'],ref['document_id'])).fetchone():raise Error('Sai phiên bản tệp',409)
            if ready:Workflow(self.s).file_ready(c,actor,ref,None)

    def normalize(self,c,actor,d,p,fields,allowed):
        if not isinstance(fields,dict) or set(fields)-allowed:raise Error('Trường không hợp lệ hoặc do máy chủ quản lý')
        old=json.loads(js(p));p={'kind':None,'assignee_id':None,**p,**fields}
        if p.get('kind') not in (None,'MAINTENANCE','SERVICING','BOTH'):raise Error('Chọn loại công việc theo hồ sơ')
        for k in ('anticipated_on','started_on','due_on','completed_on'):p[k]=optional_date(p.get(k),k)
        for k in ('schedule_source','performer_unit','work_done','procedure_ref','before_condition','after_result','cost_currency','planned_work','performer_name','measurement_ref'):
            p[k]=optional_text(p.get(k),k)
        if p.get('execution_mode') not in (None,'','INTERNAL','EXTERNAL'):raise Error('Chọn cách thực hiện hợp lệ: execution_mode')
        if 'completion_requirements' in fields:
            req=p['completion_requirements']
            if req is not None:
                if not isinstance(req,dict) or set(req)!={'source_ref','fields'}:raise Error('Yêu cầu riêng cần nguồn và danh sách trường: completion_requirements')
                required(req,'source_ref')
                choices={'before_condition','procedure_ref','parts','attachments','measurement_ref','independent_check','release'}
                if not isinstance(req['fields'],list) or any(not isinstance(k,str) or k not in choices for k in req['fields']) or len(set(req['fields']))!=len(req['fields']):raise Error('Yêu cầu riêng không hợp lệ: completion_requirements')
                if 'independent_check' in req['fields']:
                    if fields.get('check_required') is False:raise Error('Yêu cầu kiểm tra riêng mâu thuẫn với nguồn: check_required')
                    p['check_required']=True
                if 'release' in req['fields']:
                    if fields.get('release_required') is False:raise Error('Yêu cầu quyết định riêng mâu thuẫn với nguồn: release_required')
                    p['release_required']=True
        if p.get('check_required') is not None:
            if type(p['check_required']) is not bool:raise Error('Chọn có/không/chưa xác định kiểm tra riêng: check_required')
            if not (p.get('completion_requirements') or {}).get('source_ref'):raise Error('Cần nguồn xác định kiểm tra riêng: requirements_source')
        if p.get('check_required') is False and p.get('release_required') is True:raise Error('Quyết định sử dụng lại yêu cầu kiểm tra độc lập: check_required')
        if p.get('check_required') is False and 'independent_check' in (p.get('completion_requirements') or {}).get('fields',[]):raise Error('Nguồn yêu cầu kiểm tra riêng vẫn áp dụng: check_required')
        if 'release' in (p.get('completion_requirements') or {}).get('fields',[]) and p.get('release_required') is not True:raise Error('Nguồn yêu cầu quyết định riêng vẫn áp dụng: release_required')
        if p.get('release_required') is not None and type(p['release_required'])!=bool:raise Error('Yêu cầu sử dụng lại phải được xác định rõ')
        for k in ('started_on','completed_on'):
            if p[k] and p[k]>self.day(c):raise Error('Ngày thực tế không nằm trong tương lai: '+k)
        if p['started_on'] and p['completed_on'] and p['completed_on']<p['started_on']:raise Error('Ngày hoàn thành trước ngày bắt đầu')
        if p['anticipated_on'] and p['due_on'] and p['due_on']<p['anticipated_on']:raise Error('Hạn hoàn thành trước ngày dự kiến')
        if p.get('assignee_id') is not None and ('assignee_id' in fields or not old.get('assignee_id')):
            identifier(p.get('assignee_id'),'assignee_id');a=self.s.actor(c,p['assignee_id'],'finish')
            self.r._device(c,a,d['device_id']);scope_device(c,a,d['data'],'finish')
        p['reminder_days']=thresholds(p.get('reminder_days',[]),'reminder_days',True)
        amount=p.get('cost_amount')
        if amount is not None:
            if not isinstance(amount,str) or len(amount)>64:raise Error('Chi phí cần chuỗi số thập phân nguyên văn hoặc NULL')
            try:valid=Decimal(amount).is_finite() and Decimal(amount)>=0
            except InvalidOperation:valid=False
            if not valid:raise Error('Chi phí không hợp lệ')
            required(p,'cost_currency')
        if 'parts' in fields or 'parts' not in p:
            parts=p.get('parts',[])
            if not isinstance(parts,list) or len(parts)>100:raise Error('Vật tư không hợp lệ')
            for part in parts:
                if not isinstance(part,dict) or set(part)-{'name','quantity','unit'}:raise Error('Trường vật tư không hợp lệ')
                required(part,'name');optional_text(part.get('unit'),'unit');number(part.get('quantity'),'quantity')
            p['parts']=parts
        if 'open_findings' in fields or 'open_findings' not in p:
            findings=p.get('open_findings',[]);previous={f['id']:f for f in old.get('open_findings',[])};result=[];seen=set()
            if not isinstance(findings,list) or len(findings)>100:raise Error('Danh sách tồn tại không hợp lệ')
            for f in findings:
                if not isinstance(f,dict) or set(f)-{'id','text','status','resolution','resolved_by','resolved_at'}:raise Error('Trường tồn tại không hợp lệ')
                required(f,'text');fid=f.get('id') if f.get('id') is not None else new_id('PM-F');identifier(fid,'finding_id')
                if fid in seen:raise Error('Tồn tại bị trùng')
                seen.add(fid);prior=previous.get(fid)
                if any(k in f and f[k]!=(prior or {}).get(k) for k in ('status','resolution','resolved_by','resolved_at')):raise Error('Trạng thái tồn tại do máy chủ quản lý')
                if prior and prior['status']=='RESOLVED' and f['text']!=prior['text']:raise Error('Không sửa nội dung tồn tại đã xử lý')
                result.append({**(prior or {'id':fid,'status':'OPEN'}),'text':f['text']})
            if set(previous)-seen:raise Error('Không xóa tồn tại; ghi nhận xử lý bằng hành động riêng')
            p['open_findings']=result
        if 'attachments' in fields or 'attachments' not in p:self.files(c,actor,p.get('attachments',[]),d['device_id']);p['attachments']=p.get('attachments',[])
        if 'next_schedule' in fields or 'next_schedule' not in p:
            n=p.get('next_schedule')
            if n is None:n={}
            if not isinstance(n,dict) or set(n)-{'due_on','due_hours','due_cycles','source_ref','reminder_days','reminder_hours','reminder_cycles'}:raise Error('Trường lịch tiếp theo không hợp lệ')
            n={**n,'due_on':optional_date(n.get('due_on'),'next_schedule.due_on'),
               'due_hours':number(n.get('due_hours'),'due_hours'),'due_cycles':number(n.get('due_cycles'),'due_cycles',True),
               'source_ref':optional_text(n.get('source_ref'),'next_schedule.source_ref')}
            for k in ('reminder_days','reminder_hours','reminder_cycles'):n[k]=thresholds(n.get(k,[]),k,k!='reminder_hours')
            old_n={k:v for k,v in old.get('next_schedule',{}).items() if k not in ('confirmed','confirmed_by','confirmed_at')}
            if old_n==n:n={**old.get('next_schedule',{}),**n}
            else:n['confirmed']=False
            p['next_schedule']=n
        if any(p.get(k)!=old.get(k) for k in ('kind','planned_work','anticipated_on','due_on','schedule_source','reminder_days','assignee_id')):
            p['schedule_confirmed']=False;p.pop('schedule_confirmation',None)
        if 'assignee_id' in fields and fields['assignee_id']!=old.get('assignee_id'):
            p['next_schedule']={**p['next_schedule'],'confirmed':False};p['next_schedule'].pop('confirmed_by',None);p['next_schedule'].pop('confirmed_at',None)
        return p

    def authorize(self,c,actor,action,d,row=None):
        scope_device(c,actor,d['data'],PERMISSION[action])
        if row and action in ('update','complete','correct','resolve_finding') and row['payload']['assignee_id']!=actor['id']:
            raise Error('Chưa được giao lần bảo trì này',403)
        if action in ('check','release'):
            p=row['payload'];others={p.get('assignee_id'),*p.get('performed_by',[]),*p.get('entered_by',[])}-{None}
            if action=='release' and p.get('check'):others.add(p['check']['actor_id'])
            if not Workflow(self.s).independent(c,actor['id'],others):raise Error('Người kiểm tra / cho phép sử dụng lại phải độc lập theo danh tính',403)
        if action=='release' and not actor.get('authority_ref'):raise Error('Thiếu căn cứ thẩm quyền sử dụng lại',403)

    def check_blocker(self,c,row):
        p=row['payload'];check=p.get('check')
        if not check or check['result']!='PASSED':return 'Chưa có kết quả kiểm tra đạt'
        try:
            actor=self.s.actor(c,check['actor_id'],'check');d=self.r._device(c,actor,row['device_id'])
            from .composition import current_scope
            if not current_scope(d['data'],p.get('composition_scope_snapshot')):raise Error('Cấu thành / phạm vi kiểm tra cần đối soát phiên bản mới',409)
            self.authorize(c,actor,'check',d,row);self.files(c,actor,p['attachments'],row['device_id'],True)
        except Error as exc:return str(exc)
        return None

    def release_blocker(self,c,row):
        p=row['payload'];release=p.get('release')
        if not release:return 'Chưa có quyết định sử dụng lại'
        try:
            actor=self.s.actor(c,release['actor_id'],'release');d=self.r._device(c,actor,row['device_id'])
            self.authorize(c,actor,'release',d,row)
            if actor.get('authority_ref')!=release['authority_ref']:raise Error('Căn cứ thẩm quyền quyết định đã thay đổi',403)
            self.files(c,actor,p['attachments'],row['device_id'],True)
            if release['decision']=='ALLOWED':
                blocker=self.check_blocker(c,row)
                if blocker:raise Error(blocker,409)
                if any(f['status']=='OPEN' for f in p['open_findings']):raise Error('Còn tồn tại chưa xử lý',409)
        except Error as exc:return str(exc)
        return None

    def confirm_completion(self,c,p,actor_id,did,at):
        required(p,'assignee_id','due_on')
        if not p.get('kind'):required(p,'planned_work')
        assignee=self.s.actor(c,p['assignee_id'],'finish')
        d=self.r._device(c,assignee,did);scope_device(c,assignee,d['data'],'finish')
        # The signed-in planner is the source of a new, explicitly entered date.
        # Existing unconfirmed/legacy dates still require their original source.
        required(p,'schedule_source')
        p['schedule_confirmed']=True
        p['schedule_confirmation']={'actor_id':actor_id,'at':at,'source_ref':p['schedule_source']}

    def mutate(self,actor_id,action,payload):
        if action not in PERMISSION:raise Error('Thao tác bảo trì không hợp lệ')
        permission=PERMISSION[action]
        def target(c,actor):
            self.guard(c);d=self.r._device(c,actor,payload.get('device_id'));self.r._require_active(d)
            row=self.head(c,payload.get('record_id'),d['device_id']) if action not in ('plan','meter') else None
            self.authorize(c,actor,action,d,row)
            refs=payload.get('fields',{}).get('attachments',[]) if isinstance(payload.get('fields',{}),dict) else []
            self.files(c,actor,refs,d['device_id'])
            if row:self.files(c,actor,row['payload'].get('attachments',[]),d['device_id'])
            return d,row
        def change(c,actor):
            d,row=target(c,actor);fields=payload.get('fields',{});did=d['device_id'];at=self.instant()
            if not isinstance(fields,dict):raise Error('Trường dữ liệu cần đối tượng')
            if action=='meter':return self.add_meter(c,actor,d,fields,payload)
            revision=row['revision'] if row else 0
            if type(payload.get('expected_revision'))!=int or payload['expected_revision']!=revision:raise Error('Bản ghi vừa thay đổi; tải lại trước khi lưu',409)
            p=json.loads(js(row['payload'])) if row else {'status':'PLANNED','schedule_confirmed':False,'check':None,'release':None,'performed_by':[]}
            reason=optional_text(payload.get('reason'),'reason')
            if row and (p.get('schedule_confirmed') or p.get('next_schedule',{}).get('confirmed') or p['status']=='COMPLETED') and action in ('edit','correct'):
                required(payload,'reason')
            if 'confirm_completion' in payload and (action not in ('plan','edit') or type(payload['confirm_completion'])!=bool):raise Error('Chọn thao tác lưu lịch hợp lệ')
            if row and p.get('completion_requirements') is not None and action=='edit' and 'completion_requirements' in fields and fields['completion_requirements']!=p.get('completion_requirements'):required(payload,'reason')
            if row and action=='edit' and p.get('check_required') is not None and 'check_required' in fields and fields['check_required']!=p['check_required']:required(payload,'reason')
            if action=='plan':
                from .composition import operation
                fields=dict(fields)
                selection=fields.pop('operation_scope',None)
                p=self.normalize(c,actor,d,p,fields,PLAN_FIELDS|EXEC_FIELDS)
                p['composition_scope_snapshot']=operation(d['data'],selection,d['revision'])
                if p.get('follows_record_id'):
                    prev=self.head(c,p['follows_record_id'],did)
                    if prev['payload']['status']!='COMPLETED' or not prev['payload'].get('next_schedule',{}).get('confirmed'):raise Error('Kỳ trước chưa hoàn thành hoặc chưa xác nhận lịch tiếp',409)
                    if any(r['payload'].get('follows_record_id')==prev['record_id'] for r in self.heads(c,did)):raise Error('Kỳ này đã có lần thực hiện kế tiếp; mở bản ghi hiện có',409)
                    p['follows_revision']=prev['revision']
                p['status']='IN_PROGRESS' if p.get('started_on') else 'PLANNED'
            elif action=='edit':
                if 'follows_record_id' in fields and fields['follows_record_id']!=p.get('follows_record_id'):raise Error('Không đổi liên kết kỳ gốc sau tạo')
                if p['status']=='COMPLETED' and set(fields)-{'next_schedule','reminder_days','schedule_source'}:raise Error('Chỉ đính chính lịch trên lần đã hoàn thành; nội dung dùng bản đính chính',409)
                p=self.normalize(c,actor,d,p,fields,PLAN_FIELDS)
            elif action in ('update','complete','correct'):
                if action=='correct':
                    if p['status']!='COMPLETED':raise Error('Dùng cập nhật cho công việc đang mở',409)
                    required(payload,'reason')
                elif p['status']=='COMPLETED':raise Error('Đã hoàn thành; dùng đính chính có lý do',409)
                p=self.normalize(c,actor,d,p,fields,EXEC_FIELDS|({'completed_on'} if action in ('complete','correct') else set()))
                p['entered_by']=sorted(set(p.get('entered_by',[]))|{actor_id})
                if action in ('complete','correct'):
                    required(p,'completed_on','work_done','after_result')
                    if p.get('execution_mode')=='EXTERNAL':required(p,'performer_unit')
                    for key in (p.get('completion_requirements') or {}).get('fields',[]):
                        if key in ('independent_check','release'):continue
                        if key in ('parts','attachments'):
                            if not p.get(key):raise Error('Thiếu hồ sơ theo yêu cầu riêng: '+key)
                        else:required(p,key)
                    self.files(c,actor,p['attachments'],did,True);p['status']='COMPLETED'
                    if p['next_schedule'].get('confirmed') and p['next_schedule'].get('due_on') and p['next_schedule']['due_on']<p['completed_on']:
                        p['next_schedule']['confirmed']=False;p['next_schedule'].pop('confirmed_by',None);p['next_schedule'].pop('confirmed_at',None)
                else:p['status']='IN_PROGRESS' if p.get('started_on') else 'PLANNED'
                p['check']=None;p['release']=None
            elif action=='confirm_schedule':
                if set(fields)-{'completion','next'} or any(type(v)!=bool for v in fields.values()) or not any(fields.values()):raise Error('Chọn lịch cần xác nhận')
                assignee=self.s.actor(c,p['assignee_id'],'finish');self.r._device(c,assignee,did);scope_device(c,assignee,d['data'],'finish')
                if fields.get('completion'):
                    self.confirm_completion(c,p,actor_id,did,at)
                if fields.get('next'):
                    n=p['next_schedule'];required(n,'source_ref')
                    if not any(n.get(k) is not None for k in ('due_on','due_hours','due_cycles')):raise Error('Lịch tiếp theo chưa có ngày hoặc mốc sử dụng')
                    if n.get('due_on') and p.get('completed_on') and n['due_on']<p['completed_on']:raise Error('Lịch tiếp theo trước lần hoàn thành')
                    n.update(confirmed=True,confirmed_by=actor_id,confirmed_at=at)
            elif action=='resolve_finding':
                if set(fields)!={'finding_id','resolution'}:raise Error('Cần mã tồn tại và nội dung xử lý')
                required(fields,'resolution');f=next((f for f in p['open_findings'] if f['id']==fields['finding_id']),None)
                if not f or f['status']!='OPEN':raise Error('Tồn tại không còn mở',409)
                f.update(status='RESOLVED',resolution=fields['resolution'],resolved_by=actor_id,resolved_at=at)
                p['check']=None;p['release']=None
            elif action=='check':
                if set(fields)!={'result','notes'} or fields.get('result') not in ('PASSED','FAILED'):raise Error('Chọn kết quả kiểm tra')
                required(fields,'notes')
                if p['status']!='COMPLETED':raise Error('Chưa hoàn thành công việc',409)
                self.files(c,actor,p['attachments'],did,True)
                p['check']={**fields,'actor_id':actor_id,'at':at};p['release']=None
            elif action=='release':
                from .composition import current_scope
                if not current_scope(d['data'],p.get('composition_scope_snapshot')):raise Error('Cấu thành thay đổi hoặc phạm vi cũ chưa rõ; cần đối soát trước sử dụng lại',409)
                if set(fields)!={'decision','notes','authority_ref'} or fields.get('decision') not in ('ALLOWED','REFUSED'):raise Error('Chọn quyết định sử dụng lại')
                required(fields,'notes','authority_ref')
                if fields['authority_ref']!=actor['authority_ref']:raise Error('Căn cứ thẩm quyền không khớp phân công',403)
                if p['status']!='COMPLETED' or p.get('release_required') is not True:raise Error('Chưa có yêu cầu và công việc hoàn thành cho sử dụng lại',409)
                if fields['decision']=='ALLOWED' and (not p.get('check') or p['check']['result']!='PASSED' or any(f['status']=='OPEN' for f in p['open_findings'])):raise Error('Cần kiểm tra đạt và xử lý tồn tại trước sử dụng lại',409)
                if fields['decision']=='ALLOWED':
                    blocker=self.check_blocker(c,row)
                    if blocker:raise Error('Kiểm tra không còn đủ điều kiện: '+blocker,409)
                self.files(c,actor,p['attachments'],did,True);p['release']={**fields,'actor_id':actor_id,'at':at}
            if payload.get('confirm_completion'):
                # No extra confirmation request: either commit a confirmed schedule
                # once, or keep an incomplete plan as a draft with no reminders.
                if p.get('assignee_id') and p.get('due_on') and (p.get('planned_work') or p.get('kind')):
                    if not p.get('schedule_source') and 'due_on' in fields:
                        p['schedule_source']='USER_ENTERED:'+actor_id+'@'+at
                    self.confirm_completion(c,p,actor_id,did,at)
            successors=[r for r in self.heads(c,did) if row and r['payload'].get('follows_record_id')==row['record_id']]
            if successors and p['next_schedule']!=row['payload']['next_schedule']:
                raise Error('Kỳ đã liên kết lần thực hiện tiếp; giữ lịch kỳ gốc và chỉnh lịch trên công việc kế tiếp',409)
            if p['status']=='COMPLETED':
                if p.get('follows_record_id') and p['completed_on']<self.head(c,p['follows_record_id'],did)['payload']['completed_on']:
                    raise Error('Hoàn thành kỳ tiếp theo không trước kỳ gốc')
                if any(s['payload']['status']=='COMPLETED' and s['payload']['completed_on']<p['completed_on'] for s in successors):
                    raise Error('Đính chính ngày kỳ gốc vượt qua ngày hoàn thành kỳ kế tiếp')
            rid=row['record_id'] if row else new_id('PM');rev=revision+1
            # Snapshot captured once; later catalog edits never rewrite the original identity.
            snapshot=row['device_snapshot'] if row else {'device_id':did,'revision':d['revision'],'data':d['data']}
            from .presentation import freeze_work_labels
            p['presentation_snapshot']=freeze_work_labels(c,{**p,'device_snapshot':snapshot},actor_id)
            c.execute('INSERT INTO maintenance_revisions VALUES(?,?,?,?,?,?,?,?,?)',(rid,rev,did,js(p),js(snapshot),actor_id,at,action,reason))
            result={'record_id':rid,'device_id':did,'revision':rev,'status':p['status'],'schedule_confirmed':bool(p.get('schedule_confirmed'))}
            audit(c,actor_id,'MAINTENANCE_'+action.upper(),rid,{'revision':revision}, {**result,'simulation':not actor.get('operational',False)})
            return result
        return self.r._write(actor_id,permission,'MAINTENANCE_'+action,payload,change,target)

    def add_meter(self,c,actor,d,f,payload):
        if set(f)!={'kind','value','observed_at','source_ref'} or f.get('kind') not in ('HOURS','CYCLES'):raise Error('Trường số đo sử dụng không hợp lệ')
        value=number(f.get('value'),'value',f['kind']=='CYCLES')
        if value is None:raise Error('Chưa ghi nhận số đo thực tế')
        required(f,'source_ref');observed=datetime.fromisoformat(timestamp(f.get('observed_at'))).astimezone(timezone.utc)
        if observed>self.clock().astimezone(timezone.utc):raise Error('Số đo thực tế không nằm trong tương lai')
        old=self.meters(c,d['device_id'])[f['kind']];revision=old['revision'] if old else 0
        if type(payload.get('expected_revision'))!=int or payload['expected_revision']!=revision:raise Error('Số đo vừa thay đổi; tải lại',409)
        if old and (value<old['value'] or observed<=datetime.fromisoformat(old['observed_at'])):raise Error('Số đo phải không giảm và thời điểm phải sau số đo trước')
        c.execute('INSERT INTO maintenance_readings VALUES(?,?,?,?,?,?,?,?)',(d['device_id'],f['kind'],revision+1,value,observed.isoformat(),f['source_ref'],actor['id'],self.instant()))
        result={'device_id':d['device_id'],'kind':f['kind'],'revision':revision+1,'value':value}
        audit(c,actor['id'],'MAINTENANCE_METER',d['device_id'],None,result);return result

    @staticmethod
    def deadline(remaining,milestones):
        if remaining is None:return 'unknown',None
        if remaining<0:return 'overdue',min(milestones) if milestones else None
        if remaining==0:return 'due',min(milestones) if milestones else None
        crossed=[v for v in milestones if remaining<=v]
        return ('soon',min(crossed)) if crossed else ('later',None)

    def evaluated(self,c,row,rows=None,*,snapshot=None):
        p=row['payload'];today=snapshot['today'] if snapshot is not None else self.day(c);n=p['next_schedule'];meters=snapshot['meters'] if snapshot is not None else self.meters(c,row['device_id']);items=[]
        completed=p['status']=='COMPLETED'
        remaining=(date.fromisoformat(p['due_on'])-date.fromisoformat(today)).days if p.get('due_on') else None
        status,threshold=self.deadline(remaining,p['reminder_days'])
        if completed:status='completed'
        elif not p.get('due_on'):status='unscheduled'
        elif not p.get('schedule_confirmed'):status='unconfirmed'
        completion={'state':status,'remaining_days':remaining,'threshold':threshold}
        if p['reminder_days'] and status in ('soon','due','overdue'):items.append({'type':'completion','dimension':'date','state':status,'remaining':remaining,'threshold':threshold,'message':'Hạn hoàn thành bảo trì, bảo dưỡng'})
        fulfilled=row['record_id'] in snapshot['fulfilled'] if snapshot is not None else any(r['payload'].get('follows_record_id')==row['record_id'] and r['payload']['status']=='COMPLETED' for r in (rows if rows is not None else self.heads(c,row['device_id'])))
        next_states=[]
        for dim,key,unit,kind in (('date','due_on','days',None),('hours','due_hours','hours','HOURS'),('cycles','due_cycles','cycles','CYCLES')):
            if n.get(key) is None:continue
            reading=meters[kind] if kind else None
            remain=(date.fromisoformat(n[key])-date.fromisoformat(today)).days if dim=='date' else (n[key]-reading['value'] if reading else None)
            state,mark=self.deadline(remain,n['reminder_'+unit])
            if fulfilled:state='fulfilled'
            elif not n.get('confirmed'):state='unconfirmed'
            elif not completed:state='pending_completion'
            next_states.append({'dimension':dim,'state':state,'remaining':remain,'threshold':mark,'target':n[key],'observed_at':reading['observed_at'] if reading else None})
            if n['reminder_'+unit] and state in ('soon','due','overdue'):items.append({'type':'next','dimension':dim,'state':state,'remaining':remain,'threshold':mark,'message':'Kỳ bảo trì, bảo dưỡng tiếp theo'})
        for f in p['open_findings']:
            if f['status']=='OPEN':items.append({'type':'finding','finding_id':f['id'],'state':'open','message':f['text']})
        for i in items:
            i.update(record_id=row['record_id'],device_id=row['device_id'],assignee_id=p['assignee_id'])
            i['key']=':'.join((row['record_id'],i['type'],i.get('dimension',i.get('finding_id',''))))
        requirements=p.get('completion_requirements')
        check_required=p.get('check_required') is True or p.get('release_required') is True or bool(requirements and {'independent_check','release'}&set(requirements['fields']))
        check_state=p['check']['result'] if p.get('check') else 'PENDING' if check_required else 'NOT_REQUIRED' if p.get('check_required') is False and requirements else 'UNCONFIRMED'
        state={'requirements':'RECORDED' if requirements else 'UNCONFIRMED','work_status':p['status'],'completion':completion,'next':next_states,'check':check_state,
               'release':p['release']['decision'] if p.get('release') else 'NOT_REQUIRED' if p.get('release_required') is False else 'PENDING' if p.get('release_required') is True else 'UNCONFIRMED'}
        if p.get('check') and p['check']['result']=='PASSED':
            blocker=self.check_blocker(c,row)
            if blocker:state.update(check='PENDING',check_invalid_reason=blocker)
        if p.get('release'):
            blocker=self.release_blocker(c,row)
            if blocker:state.update(release='UNCONFIRMED',release_invalid_reason=blocker)
        return state,items

    def visible(self,c,actor,row,with_state=True,device=None,*,evaluation=None):
        item=json.loads(js(row));p=item['payload']
        d=device or self.r._device(c,actor,row['device_id'])
        from .asset_finance import can_read
        if not can_read(c,actor,d['data']):p['cost_amount']=None;p['cost_currency']=None;p['cost_redacted']=True
        refs=[]
        for ref in p['attachments']:
            try:
                _,links=self.r._document_access(c,actor,ref['document_id'])
                if any(link['device_id']==row['device_id'] for link in links):refs.append(ref)
            except Error:pass
        p['attachments']=refs
        if with_state:
            item['state'],items=self.evaluated(c,row) if evaluation is None else evaluation
            item['reminders']=items if actor['id']==p['assignee_id'] else []
            item['allowed_actions']=[]
            actions=[action for action in ('edit','confirm_schedule','update','complete','correct','resolve_finding','check','release')
                     if PERMISSION[action] in actor['permissions']]
            if actions:
                from .lifecycle import operational_blocker
                if operational_blocker(c,row['device_id']):actions=[]
            for action in actions:
                try:self.authorize(c,actor,action,d,row)
                except Error:continue
                if action in ('update','complete') and p['status']=='COMPLETED':continue
                if action in ('check','correct','release') and p['status']!='COMPLETED':continue
                if action=='resolve_finding' and not any(f['status']=='OPEN' for f in p['open_findings']):continue
                if action=='release' and p.get('release_required') is not True:continue
                item['allowed_actions'].append(action)
        return item

    def summary(self,c,actor,device_id):
        self.guard(c);self.r._device(c,actor,device_id);rows=self.heads(c,device_id)
        completed=[r for r in rows if r['payload']['status']=='COMPLETED']
        latest=max(completed,key=lambda r:(r['payload']['completed_on'],r['at'],r['record_id']),default=None)
        schedules=[];findings=[];counts={'PLANNED':0,'IN_PROGRESS':0,'COMPLETED':0}
        for r in rows:
            p=r['payload'];counts[p['status']]+=1;state,_=self.evaluated(c,r,rows)
            if p['status']=='COMPLETED' and p['next_schedule'].get('confirmed') and any(s['state']!='fulfilled' for s in state['next']):
                schedules.append({'record_id':r['record_id'],'schedule':p['next_schedule'],'state':state['next'],'assignee_id':p['assignee_id']})
            findings.extend({'record_id':r['record_id'],'assignee_id':p['assignee_id'],**f} for f in p['open_findings'] if f['status']=='OPEN')
        return {'latest_completed':self.visible(c,actor,latest) if latest else None,'next_schedules':schedules,'open_findings':findings,'counts':counts,'today':self.day(c),'mode':'KIỂM THỬ'}

    def record(self,actor_id,record_id):
        from .department import grants
        with connect(self.r.db_path) as c:
            c.execute('BEGIN');self.guard(c);a=self.s.actor(c,actor_id);row=self.head(c,record_id);d=self.r._device(c,a,row['device_id']);observed=grants(c,actor_id)
            out=self.visible(c,a,row,device=d)
            out['revisions']=[self.visible(c,a,self.decode(r),False,device=d) for r in c.execute('SELECT * FROM maintenance_revisions WHERE record_id=? ORDER BY revision DESC',(record_id,))]
            from .presentation import present_maintenance
            present_maintenance(c,[out,*out['revisions']])
            out['permissions']=a['permissions']
        refs=[ref for item in [out,*out['revisions']] for ref in item['payload'].get('attachments',[])]
        from .scoped_read import recheck
        recheck(self.r,a,row['device_id'],observed,refs)
        return out

    def detail(self,actor_id,device_id):
        from .department import grants
        with connect(self.r.db_path) as c:
            c.execute('BEGIN');self.guard(c);a=self.s.actor(c,actor_id);d=self.r._device(c,a,device_id);observed=grants(c,actor_id)
            from .lifecycle import projection
            from .presentation import department_reference
            result={'device_id':device_id,'using_department_name':department_reference(c,d['data'])['label'],'data':d['data'],'lifecycle':projection(c,device_id),'records':[self.visible(c,a,r,device=d) for r in self.heads(c,device_id)],
                    'summary':self.summary(c,a,device_id),'meters':self.meters(c,device_id),'record_state':d['state'],'read_only':d['state']=='CANCELLED','permissions':[] if d['state']=='CANCELLED' else a['permissions'],'assignees':self.assignees(c,a,d),'today':self.day(c)}
            from .presentation import present_maintenance
            present_maintenance(c,result['records'])
        items=list(result['records'])
        if result['summary']['latest_completed']:items.append(result['summary']['latest_completed'])
        refs=[ref for item in items for ref in item['payload'].get('attachments',[])]
        from .scoped_read import recheck
        recheck(self.r,a,device_id,observed,refs)
        return result

    def list(self,actor_id,filters=None):
        from .query import page_rows,calendar_range,in_calendar_range
        filters=filters or {};due=calendar_range(filters,'due_from','due_to');completed=calendar_range(filters,'completed_from','completed_to')
        with connect(self.r.db_path) as c:
            from .department import grants
            c.execute('BEGIN');self.guard(c);a=self.s.actor(c,actor_id);observed_grants=grants(c,actor_id);devices=[];allowed={};decoded_snapshot={};rows=[];scoped_total=0
            from .lifecycle import enabled as lifecycle_enabled,projections,project
            lifecycle=projections(c) if lifecycle_enabled(c) else {}
            default_lifecycle=project({'revision':0,'technical':'UNKNOWN','disposition':'MANAGED'},None)
            for raw,data in sorted(self.r._visible_records(c,a),key=lambda item:item[0]['device_id']):
                if raw['state']=='CANCELLED':continue
                did=raw['device_id'];devices.append({'device_id':did,'data':data,'lifecycle':dict(lifecycle.get(did,default_lifecycle))});allowed[did]=data
                decoded_snapshot[did]=(raw['data_json'],data)
            people=set();departments={};sites=set()
            state_filters=any(filters.get(key) for key in ('deadline','completion_state','next_state'))
            head_rows=self.heads(c,device_ids=allowed);today=self.day(c)
            for r in head_rows:
                scoped_total+=1;p=r['payload'];data=allowed[r['device_id']];people.add(p.get('assignee_id'));sites.add(data.get('site'))
                dep=data.get('using_department_id')
                if dep and dep not in departments:
                    name=c.execute("SELECT name FROM catalog_records WHERE id=? AND kind='department'",(dep,)).fetchone();departments[dep]={'id':dep,'name':name[0] if name else dep}
                if any(filters.get(k) and filters[k]!=value for k,value in [('device_id',r['device_id']),('status',p['status']),('assignee_id',p['assignee_id']),('kind',p['kind']),('department_id',data.get('using_department_id')),('site',data.get('site'))]):continue
                if not in_calendar_range(p.get('due_on'),due) or not in_calendar_range(p.get('completed_on'),completed):continue
                if filters.get('q') and filters['q'].casefold() not in js([r['record_id'],r['device_snapshot']['data'],p.get('work_done'),p.get('planned_work')]).casefold():continue
                rows.append(r)
            page=None if state_filters else page_rows(rows,filters)
            to_evaluate=rows if state_filters else page['rows']
            snapshots={did:{'today':today,'meters':{'HOURS':None,'CYCLES':None},'fulfilled':set()}
                       for did in {r['device_id'] for r in to_evaluate}}
            for r in head_rows:
                if r['device_id'] in snapshots and r['payload']['status']=='COMPLETED':
                    snapshots[r['device_id']]['fulfilled'].add(r['payload'].get('follows_record_id'))
            if snapshots:
                # Two indexed seeks per device keep old counter revisions out of this read.
                for reading in c.execute('''SELECT r.* FROM json_each(?) device JOIN maintenance_readings r ON r.rowid IN (
                    (SELECT rowid FROM maintenance_readings WHERE device_id=device.value AND kind='HOURS' ORDER BY revision DESC LIMIT 1),
                    (SELECT rowid FROM maintenance_readings WHERE device_id=device.value AND kind='CYCLES' ORDER BY revision DESC LIMIT 1))''',(js(list(snapshots)),)):
                    snapshots[reading['device_id']]['meters'][reading['kind']]=dict(reading)
            matches=[]
            for r in to_evaluate:
                evaluation=self.evaluated(c,r,snapshot=snapshots[r['device_id']])
                if state_filters:
                    state=evaluation[0];next_states={s['state'] for s in state['next']}
                    if filters.get('deadline') and filters['deadline']!=state['completion']['state'] and filters['deadline'] not in next_states:continue
                    if filters.get('completion_state') and filters['completion_state']!=state['completion']['state']:continue
                    if filters.get('next_state') and filters['next_state'] not in next_states:continue
                matches.append((r,evaluation))
            if state_filters:page=page_rows(matches,filters)
            else:page['rows']=matches
            page['rows']=[self.visible(c,a,r,evaluation=evaluation) for r,evaluation in page['rows']]
            from .presentation import present_maintenance
            present_maintenance(c,page['rows'])
            self.s.actor(c,actor_id)
            names={r['id']:r['name'] for r in c.execute('SELECT id,name FROM actors')}
            filter_options={'assignees':[{'id':x,'name':names.get(x,x)} for x in sorted(x for x in people if x)],'departments':sorted(departments.values(),key=lambda d:(d['name'],d['id'])),'sites':sorted(x for x in sites if x)}
            result={**page,'filter_options':filter_options,'scoped_total':scoped_total,'today':today,'permissions':a['permissions'],'assignees':self.assignees(c,a),'devices':devices,'mode':'KIỂM THỬ','scope':'CURRENT_ROLE_AND_FILTERS'}
        with connect(self.r.db_path) as c:
            c.execute('BEGIN');current=self.s.actor(c,actor_id)
            if grants(c,actor_id)!=observed_grants or any(current.get(k)!=a.get(k) for k in ('site','permissions','department_ids','roles')):raise Error('Phạm vi quyền đã đổi; tải lại',403)
            ids={d['device_id'] for d in devices}
            if {raw['device_id'] for raw,_ in self.r._visible_records(c,current,ids,decoded_snapshot=decoded_snapshot)}!=ids:
                raise Error('Phạm vi hồ sơ đã đổi; tải lại',403)
            from .scoped_read import check_references
            reference_cache={}
            for row in result['rows']:
                check_references(c,self.r,current,row['device_id'],row['payload']['attachments'],reference_cache)
        return result

    def reminders(self,actor_id):
        with connect(self.r.db_path) as c:
            self.guard(c);a=self.s.actor(c,actor_id);items=[]
            for r in self.heads(c):
                if r['payload']['assignee_id']!=actor_id:continue
                try:d=self.r._device(c,a,r['device_id']);scope_device(c,a,d['data'],'finish')
                except Error:continue
                items.extend(self.evaluated(c,r)[1])
            return {'items':items,'total':len(items),'today':self.day(c)}
