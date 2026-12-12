"""Support requests: receive, perform, department receipt; no implicit use release."""
import json
from datetime import date, datetime

from .service import Error, decode, identifier, timestamp
from .department import scope_device, authorize

CATEGORIES={'support','schedule','master_change','replacement','special_check'}
PERMISSIONS={'support':'assign','schedule':'assign','master_change':'asset_edit','replacement':'assign','special_check':'check','other':'assign'}
FIELDS={'model','serial_number','manufacturer','country_of_origin','commissioned_year','asset_code','bhxh_code','device_location'}
OPEN={'NEW','IN_PROGRESS','AWAITING_RECEIPT'}

def text(value,label,limit=2000):
    if not isinstance(value,str) or not value.strip() or len(value)>limit:raise Error('Cần '+label+' (tối đa '+str(limit)+' ký tự)',422)
    return value.strip()

def calendar_date(value,label):
    try:
        if not isinstance(value,str) or date.fromisoformat(value).isoformat()!=value:raise ValueError()
    except (TypeError,ValueError):raise Error('Ngày không hợp lệ: '+label,422)
    return value

def work_details(category,payload,device):
    p={'work_kind':category}
    if category=='schedule':
        if payload.get('work_type') not in ('maintenance','inspection','calibration'):raise Error('Chọn bảo trì, kiểm định hoặc hiệu chuẩn',422)
        p['work_type']=payload['work_type']
    elif category=='master_change':
        field=payload.get('change_field')
        if field not in FIELDS:raise Error('Trường dữ liệu đề nghị chưa hỗ trợ',422)
        text(payload.get('proposed_value'),'giá trị đề nghị',500)
        value=payload['proposed_value']
        if value==str(device['data'].get(field) or ''):raise Error('Giá trị đề nghị chưa thay đổi',422)
        p.update(change_field=field,old_value=device['data'].get(field),proposed_value=value,
                 source_ref=text(payload.get('proposal_source'),'căn cứ thay đổi'),device_revision=device['revision'])
    return p

def create(dept,c,actor,device,payload):
    category=payload['category']
    if category not in CATEGORIES or payload.get('safety') is not False:raise Error('Đề nghị không được dùng để bỏ qua dấu hiệu mất an toàn',422)
    p={'category':category,'status':'NEW','description':text(payload.get('description'),'nội dung đề nghị',10000),
       'site':device['data'].get('site'),'device_revision':device['revision'],'use_permission_changed':False}
    # Older clients retain their explicit subtype; the new form only sends support.
    if category!='support':p.update(work_details(category,payload,device))
    observed=timestamp(payload['occurred_at']) if payload.get('occurred_at') else None
    if observed and datetime.fromisoformat(observed)>dept.clock():raise Error('Thời điểm sự việc không được ở tương lai',422)
    return dept.event(c,actor,device['device_id'],None,device['data'].get('using_department_id'),'enquiry',p,observed)

def projection(events):
    updates={}
    for e in events:
        if e['kind']=='enquiry_update':updates.setdefault(e['predecessor_id'],[]).append(e)
    rows=[]
    for e in events:
        if e['kind']!='enquiry':continue
        history=updates.get(e['id'],[]);work=dict(e['payload']);owner=None
        for u in history:
            work.update(u['payload'].get('work',{}))
            if 'owner_id' in u['payload']:owner=u['payload']['owner_id']
        rows.append({**e,'status':history[-1]['payload']['status'] if history else 'NEW',
                     'revision':len(history),'updates':history,'owner_id':owner,'work':work})
    return rows

def allowed(dept,c,actor,device,permission):
    try:
        dept.s.actor(c,actor['id'],permission);scope_device(c,actor,device['data'],permission)
        return True
    except Error:return False

def work_permission(dept,c,actor,device,kind):
    candidates=('assign','finish') if kind=='other' else (PERMISSIONS[kind],)
    for p in candidates:
        if allowed(dept,c,actor,device,p):return p
    raise Error('Chưa có quyền nhận công việc này tại khoa/cơ sở của thiết bị',403)

def replacement_device(dept,c,actor,code):
    text(code,'mã tài sản máy thay thế',120)
    rows=c.execute("SELECT device_id FROM registry_devices WHERE json_extract(data_json,'$.asset_code')=? AND state<>'CANCELLED'",(code,)).fetchall()
    if len(rows)!=1:raise Error('Mã tài sản máy thay thế chưa khớp duy nhất; cần đối soát',409)
    d=dept.r._device(c,actor,rows[0][0]);scope_device(c,actor,d['data'],'assign')
    return d

def replacement_ready(dept,c,actor,d):
    from .lifecycle import operational_blocker
    if d['state']!='CONFIRMED' or operational_blocker(c,d['device_id']) or dept.state(c,actor,d)['group'] in ('repair','problem','unknown'):
        raise Error('Máy thay thế còn phiếu hỏng/hạn chế hoặc chưa đủ trạng thái hồ sơ để bố trí',409)

def detail(dept,c,actor,device,events,as_of=None,*,open_only=False):
    rows=projection(events);active=not as_of and device['state']!='CANCELLED';choices_by_kind={}
    if open_only:rows=[r for r in rows if r['status'] in OPEN]
    for r in rows:
        kind=r['work'].get('work_kind','support')
        if kind not in choices_by_kind:
            choices_by_kind[kind]=[]
            for k in (PERMISSIONS if kind=='support' else [kind]):
                if k=='support':continue
                try:work_permission(dept,c,actor,device,k);choices_by_kind[kind].append(k)
                except Error:pass
        r['work_choices']=list(choices_by_kind[kind])
        r['can_process']=bool(active and r['work_choices'])
        performers={u['actor_id'] for u in r['updates'] if u['payload'].get('status')=='AWAITING_RECEIPT'}
        from .repair_workflow import Workflow
        r['can_receive']=bool(active and r['status']=='AWAITING_RECEIPT' and Workflow(dept.s).independent(c,actor['id'],performers) and allowed(dept,c,actor,device,'department_receive'))
    return rows

def queue(registry,c,actor,filters=None):
    """Separate scoped queue; never count support as repair or downtime."""
    from .department import Department, enabled
    if not enabled(c):return []
    filters=filters or {};dept=Department(registry);events={}
    for raw in c.execute("SELECT * FROM department_events WHERE kind IN ('enquiry','enquiry_update') ORDER BY rowid"):
        events.setdefault(raw['device_id'],[]).append(decode(raw))
    if not events:return []
    rows=[]
    for raw,data in registry._visible_records(c,actor,device_ids=events):
        if raw['state']=='CANCELLED' or raw['device_id'] not in events:continue
        if any(filters.get(k) and filters[k]!=data.get(f) for k,f in (('site','site'),('department_id','using_department_id'))):continue
        d={**dict(raw),'data':data}
        for r in detail(dept,c,actor,d,events[raw['device_id']],open_only=True):
            if r['department_id']!=data.get('using_department_id') or r['payload'].get('site')!=data.get('site'):continue
            view=filters.get('view')
            if view=='mine' and r['owner_id']!=actor['id']:continue
            if view=='pending' and not (r['status']=='NEW' and r['can_process'] or r['can_receive']):continue
            if view in ('exceptions','voided'):continue
            if filters.get('lead_id') and filters['lead_id']!=r['owner_id']:continue
            item={'id':r['id'],'device_id':d['device_id'],'device_name':data.get('device_name'),'asset_code':data.get('asset_code'),
                  'department_id':r['department_id'],'site':data.get('site'),'status':r['status'],'description':r['payload']['description'],
                  'owner_id':r['owner_id'],'recorded_at':r['recorded_at'],'can_process':r['can_process'],'can_receive':r['can_receive']}
            if filters.get('q') and filters['q'].casefold() not in ' '.join(str(v or '') for v in item.values()).casefold():continue
            rows.append(item)
    return sorted(rows,key=lambda r:(r['recorded_at'],r['id']),reverse=True)

def mutate(dept,actor_id,payload):
    def current(c):
        identifier(payload.get('enquiry_id'),'enquiry_id')
        if not isinstance(payload.get('status'),str):raise Error('Bước xử lý đề nghị không hợp lệ',422)
        e=decode(c.execute("SELECT * FROM department_events WHERE id=? AND kind='enquiry'",(payload.get('enquiry_id'),)).fetchone())
        if not e:raise Error('Không tìm thấy đề nghị',404)
        history=[decode(x) for x in c.execute("SELECT * FROM department_events WHERE predecessor_id=? AND kind='enquiry_update' ORDER BY rowid",(e['id'],))]
        return projection([e,*history])[0]
    def permission(c,aid):
        row=current(c)
        if payload.get('status') in ('CONFIRMED','RETURNED') or payload.get('department_receipt') is True:return 'department_receive'
        kind=row['work'].get('work_kind') or payload.get('work_kind')
        if not isinstance(kind,str) or kind not in PERMISSIONS or kind=='support':raise Error('Chọn công việc cần thực hiện khi nhận đề nghị',422)
        actor=dept.s.actor(c,aid);device=dept.r._device(c,actor,payload.get('device_id'))
        return work_permission(dept,c,actor,device,kind)
    def target(c,actor):
        dept.read_guard(c)
        d=dept.r._device(c,actor,payload.get('device_id'));dept.r._require_active(d);row=current(c)
        if row['device_id']!=d['device_id']:raise Error('Đề nghị không thuộc thiết bị này',404)
        p=permission(c,actor_id)
        dept.s.actor(c,actor_id,p);scope_device(c,actor,d['data'],p)
        authorize(c,actor,row['department_id'],p,row['payload'].get('site'))
        if row['department_id']!=d['data'].get('using_department_id') or row['payload'].get('site')!=d['data'].get('site'):raise Error('Thiết bị đã đổi khoa/cơ sở; cần đối soát đề nghị',409)
        if payload.get('replacement_asset_code'):replacement_device(dept,c,actor,payload['replacement_asset_code'])
        return d,row
    def change(c,actor):
        d,row=target(c,actor);previous=row['status'];status=payload.get('status')
        if type(payload.get('revision')) is not int or payload['revision']!=row['revision']:raise Error('Đề nghị đã đổi; mở lại trước khi xử lý',409)
        transitions={'NEW':{'IN_PROGRESS'},'IN_PROGRESS':{'IN_PROGRESS','COMPLETED','REJECTED','ESCALATED'},'AWAITING_RECEIPT':{'CONFIRMED','RETURNED','ESCALATED'}}
        if status not in transitions.get(previous,set()):raise Error('Bước xử lý đề nghị không phù hợp',409)
        if status=='ESCALATED' and (payload.get('department_receipt') is True)!=(previous=='AWAITING_RECEIPT'):raise Error('Chọn đúng bước chuyển sự cố của người xử lý hoặc khoa',409)
        if previous=='IN_PROGRESS' and status!='IN_PROGRESS' and row['owner_id']!=actor_id:raise Error('Nhận lại xử lý và ghi lý do trước khi cập nhật kết quả của người khác',403)
        result={'status':status,'description':text(payload.get('description'),'nội dung xử lý',10000),'use_permission_changed':False,'owner_id':row['owner_id']}
        work=row['work'];kind=work.get('work_kind')
        if status=='IN_PROGRESS':
            if not kind:
                kind=payload.get('work_kind');result['work']=work_details(kind,payload,d)
            result['owner_id']=actor_id
        if previous=='AWAITING_RECEIPT':
            performers={u['actor_id'] for u in row['updates'] if u['payload']['status']=='AWAITING_RECEIPT'}
            from .repair_workflow import Workflow
            if not Workflow(dept.s).independent(c,actor_id,performers):raise Error('Khoa và người thực hiện phải là hai người đã xác minh danh tính khác nhau',403)
            result['execution_event_id']=row['updates'][-1]['id']
            if status=='RETURNED':result['status']='IN_PROGRESS'
            elif status=='CONFIRMED':
                if payload.get('department_confirmed') is not True:raise Error('Cần khoa xác nhận kết quả',422)
                execution=row['updates'][-1]['payload']
                if execution.get('registry_revision') and execution['registry_revision']!=d['revision']:raise Error('Danh mục đã đổi sau khi ghi kết quả; khoa trả lại để đối chiếu bản hiện hành',409)
                if execution.get('replacement_device_id'):
                    replacement=dept.r._device(c,actor,execution['replacement_device_id']);replacement_ready(dept,c,actor,replacement)
                result.update(status='COMPLETED',department_confirmed=True)
                if payload.get('normal_confirmed') is True:
                    dept.guard(c)
                    if not dept.state(c,actor,d)['can_normal']:raise Error('Còn phiếu hỏng/hạn chế hoặc chưa đủ quyền; không ghi máy bình thường',409)
                    dept.event(c,actor,d['device_id'],None,row['department_id'],'normal',{'result':'normal','effective':True,'enquiry_id':row['id']},dept.clock().isoformat())
                    result['normal_confirmed']=True
        if status=='ESCALATED':
            dept.guard(c)
            from .fault_intake import route_report
            info={'description':result['description'],'category':'safety','safety':True,'requires_specialized':True,'source_enquiry_id':row['id']}
            routed=route_report(dept,c,actor,d,row['department_id'],info,target=payload.get('target_request_id'))
            if routed:
                result.update(request_id=routed['request_id'],fault_event_id=routed['event_id'],use_permission_changed=True)
                return dept.event(c,actor,d['device_id'],None,row['department_id'],'enquiry_update',result,predecessor=row['id'])
            rid=dept.request(c,actor,d,row['department_id'],result['description'],None)
            dept.event(c,actor,d['device_id'],rid,row['department_id'],'problem',
                       {'description':result['description'],'category':'safety','safety':True,'workflow_model':'department-requests-v2',
                        'required_policy_unconfirmed':False,'requires_specialized':True,'source_enquiry_id':row['id'],
                        'approval_model':'department-direct-v1','site':d['data'].get('site')})
            result.update(request_id=rid,use_permission_changed=True)
        if status=='COMPLETED':
            result['result_ref']=text(payload.get('result_ref'),'căn cứ kết quả')
            if kind=='schedule':result['scheduled_on']=calendar_date(payload.get('scheduled_on'),'lịch đã thống nhất')
            elif kind=='master_change':
                revision=payload.get('registry_revision')
                if type(revision) is not int or revision<=work['device_revision']:raise Error('Cần phiên bản danh mục mới đã thực hiện sửa dữ liệu',409)
                version=c.execute('SELECT data_json FROM registry_versions WHERE device_id=? AND revision=?',(d['device_id'],revision)).fetchone()
                if not version or revision!=d['revision'] or str(json.loads(version[0]).get(work['change_field']) or '')!=work['proposed_value']:raise Error('Phiên bản danh mục hiện hành chưa khớp đúng giá trị đề nghị',409)
                result['registry_revision']=revision
            elif kind=='replacement':
                replacement=replacement_device(dept,c,actor,payload.get('replacement_asset_code'));dept.r._require_active(replacement)
                if replacement['device_id']==d['device_id']:raise Error('Máy thay thế phải là máy khác',422)
                replacement_ready(dept,c,actor,replacement)
                if payload.get('replacement_verified') is not True:raise Error('Cần xác nhận đã đối soát máy thay thế và căn cứ bàn giao',422)
                result.update(replacement_device_id=replacement['device_id'],replacement_asset_code=replacement['data']['asset_code'],replacement_verified=True)
            elif kind=='special_check':
                if payload.get('check_result')!='PASSED':raise Error('Kiểm tra chưa đạt: tiếp tục đánh giá hoặc chuyển báo hỏng/an toàn',409)
                from .repair_workflow import Workflow
                if not Workflow(dept.s).independent(c,actor_id,[row['actor_id']]):raise Error('Người kiểm tra phải độc lập với người đề nghị',403)
                result['check_result']='PASSED'
            result['status']='AWAITING_RECEIPT'
        elif status=='REJECTED':result.update(status='AWAITING_RECEIPT',outcome='NOT_IMPLEMENTED')
        return dept.event(c,actor,d['device_id'],None,row['department_id'],'enquiry_update',result,predecessor=row['id'])
    return dept.r._write(actor_id,permission,'DEPARTMENT_ENQUIRY',payload,change,lambda c,a:target(c,a))
