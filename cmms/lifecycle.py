"""Shared lifecycle records; writes require a verified trial or production context."""
import json

from .db import audit, connect, js, now
from .service import Error, required

MODE = 'SYNTHETIC_LIFECYCLE_V1'
LABELS = {'ACTIVE':'Hoạt động', 'REPAIR':'Hỏng đang sửa', 'IRREPARABLE':'Hỏng không sửa được',
          'PENDING':'Kho chờ thanh lý', 'DISPOSED':'Đã thanh lý', 'UNKNOWN':'Chưa đủ căn cứ phân loại'}
OPERATIONS = ('REPAIR_', 'DEPARTMENT_', 'MAINTENANCE_', 'CERTIFICATION_', 'ASSIGNMENT_')
SCHEMA = '''
CREATE TABLE lifecycle_events (
 device_id TEXT NOT NULL REFERENCES registry_devices(device_id), revision INTEGER NOT NULL,
 payload_json TEXT NOT NULL, actor_id TEXT NOT NULL REFERENCES actors(id),
 reason TEXT NOT NULL, recorded_at TEXT NOT NULL, PRIMARY KEY(device_id,revision));
CREATE TRIGGER lifecycle_no_update BEFORE UPDATE ON lifecycle_events BEGIN SELECT RAISE(ABORT,'lifecycle is append only'); END;
CREATE TRIGGER lifecycle_no_delete BEFORE DELETE ON lifecycle_events BEGIN SELECT RAISE(ABORT,'lifecycle is append only'); END;
'''

def enabled(c):
    return bool(c.execute("SELECT 1 FROM sqlite_master WHERE name='lifecycle_events'").fetchone())

def _trial_context(c):
    return c.execute("SELECT 1 FROM registry_meta WHERE key IN ('test_fixture_only','lifecycle_staging_scope','lifecycle_trial','repair_demo_only')").fetchone()

def pending_transfer_authority(c,actor_id):
    """Return the effective hospital-wide attestation bound to the named admin account."""
    from .auth import active_grants
    # active_grants validates the owner binding, including username, scope and audit proof.
    return next((g['authority_ref'] for g in active_grants(c,actor_id) if g['role']=='owner_admin'),None)

def require_context(c,actor):
    if actor.get('operational'):
        from .lifecycle_migration import require_staging,require_production,verify_schema
        from .auth import require_policy
        if _trial_context(c):require_staging(c);verify_schema(c)
        else:require_production(c)
        return require_policy(c,'lifecycle_policy')
    marker=c.execute("SELECT value FROM registry_meta WHERE key='lifecycle_trial'").fetchone()
    if not marker or marker[0]!=MODE or not actor['simulation']:
        raise Error('Thử nghiệm này chưa được phép áp dụng vận hành',403)
    return None

def initialize_trial(path):
    with connect(path) as c:
        if not c.execute("SELECT 1 FROM registry_meta WHERE key='repair_demo_only' AND value='SYNTHETIC_REPAIR_V1'").fetchone():
            raise Error('Chỉ cài trên DB kiểm thử giả lập riêng',403)
        if c.execute('SELECT 1 FROM actors WHERE simulation<>1').fetchone():
            raise Error('Từ chối DB có tài khoản vận hành',403)
        if c.execute("SELECT 1 FROM assets WHERE source_ref IS NULL OR source_ref<>'QA:repair'").fetchone():
            raise Error('Từ chối DB có dữ liệu ngoài fixture kiểm thử',403)
        if not enabled(c):c.executescript(SCHEMA)
        c.execute('CREATE INDEX IF NOT EXISTS registry_list_order ON registry_devices(recorded_at,device_id)')
        c.execute("CREATE INDEX IF NOT EXISTS registry_scope_codes ON registry_devices(json_extract(data_json,'$.site'),json_extract(data_json,'$.using_department_id'),json_extract(data_json,'$.bhxh_code'),json_type(data_json,'$.bhxh_code'))")
        c.execute('INSERT OR IGNORE INTO registry_meta VALUES(?,?)',('lifecycle_trial',MODE))

def current(c,did,as_of=None):
    row=c.execute('SELECT revision,payload_json FROM lifecycle_events WHERE device_id=? AND (? IS NULL OR recorded_at<=?) ORDER BY revision DESC LIMIT 1',(did,as_of,as_of)).fetchone() if enabled(c) else None
    return {'revision':row['revision'],**json.loads(row['payload_json'])} if row else {'revision':0,'technical':'UNKNOWN','disposition':'MANAGED'}

def state_blocker(state):
    if state['disposition'] in ('PENDING','DISPOSED'):
        return LABELS[state['disposition']]+'; chặn nghiệp vụ vận hành, chỉ tra cứu và xử lý hồ sơ theo quyền'
    if state['technical']=='IRREPARABLE':
        return 'Đã xác nhận không sửa được; cần đánh giá lại có căn cứ trước nghiệp vụ vận hành'
    return None

def operational_blocker(c,did,as_of=None):return state_blocker(current(c,did,as_of))

def check_operation(c,did,operation):
    reason=operational_blocker(c,did)
    if reason:raise Error(reason,409)

def guard_write(c,operation,payload,actor):
    if not enabled(c) or not operation.startswith(OPERATIONS):return
    ids=set()
    if payload.get('device_id'):ids.add(payload['device_id'])
    targets=[payload[k] for k in ('entity_id','request_id') if payload.get(k)]
    for target in targets:
        ids.update(r[0] for r in c.execute('''SELECT device_id FROM registry_devices WHERE device_id=? OR legacy_asset_id=?
            OR legacy_asset_id IN (SELECT asset_id FROM requests WHERE id=?)
            OR legacy_asset_id IN (SELECT asset_id FROM work_orders WHERE id=?)''',(target,target,target,target)))
        if c.execute("SELECT 1 FROM sqlite_master WHERE name='department_events'").fetchone():
            ids.update(r[0] for r in c.execute('SELECT device_id FROM department_events WHERE request_id=? AND device_id IS NOT NULL',(target,)))
    from .department import scope_device
    for did in ids:
        row=c.execute('SELECT data_json FROM registry_devices WHERE device_id=?',(did,)).fetchone()
        data=json.loads(row[0])
        if actor['site'] and data.get('site')!=actor['site']:raise Error('Thiết bị ngoài phạm vi cơ sở',403)
        scope_device(c,actor,data)
        check_operation(c,did,operation)

def project(state,use_state):
    category=state['disposition'] if state['disposition']!='MANAGED' else state['technical']
    # Lifecycle never grants use; the existing independent release/handover remains authoritative.
    use_candidate=state['technical']=='ACTIVE' and state['disposition']=='MANAGED' and use_state in ('DUOC_SU_DUNG','SAN_SANG_MO_PHONG')
    return {**state,'category':category,'label':LABELS[category],'operational_blocker':state_blocker(state),
            'use_candidate':bool(use_candidate),'use_authorized':False,
            'use_note':'Cần kiểm tra quyết định cho phép dùng hiện hành, các hạn chế, kiểm định và cấu hình liên quan'}

def projection(c,did,as_of=None):
    asset=c.execute('SELECT a.sim_state FROM assets a JOIN registry_devices d ON d.legacy_asset_id=a.id WHERE d.device_id=?',(did,)).fetchone() if not as_of else None
    return project(current(c,did,as_of),asset[0] if asset else None)

def projections(c,as_of=None,*,device_ids=None):
    params=[as_of,as_of];scope=''
    if device_ids is not None:
        scope=' WHERE d.device_id IN (SELECT value FROM json_each(?))'
        params.append(js(list(device_ids)))
    return {r['device_id']:project({'revision':r['revision'],**json.loads(r['payload_json'])} if r['revision'] else {'revision':0,'technical':'UNKNOWN','disposition':'MANAGED'},None if as_of else r['sim_state']) for r in c.execute('''
        SELECT d.device_id,a.sim_state,e.revision,e.payload_json FROM registry_devices d
        LEFT JOIN assets a ON a.id=d.legacy_asset_id
        LEFT JOIN lifecycle_events e ON e.device_id=d.device_id AND e.revision=(SELECT MAX(revision) FROM lifecycle_events WHERE device_id=d.device_id AND (? IS NULL OR recorded_at<=?))'''+scope,params)}

class Lifecycle:
    PERMISSIONS={'classify':'lifecycle_classify','irreparable':'lifecycle_confirm','reassess':'lifecycle_confirm',
                 'pending':'lifecycle_disposition','withdraw':'lifecycle_disposition','dispose':'lifecycle_disposition'}

    def __init__(self,registry):self.r=registry

    def _action_permission(self,c,actor_id,action):
        from .auth import operational
        if action=='pending' and operational(c) and not _trial_context(c):
            authority=pending_transfer_authority(c,actor_id)
            if not authority:
                raise Error('Chỉ tài khoản admin có quyền chủ quản hiện hành được chuyển kho chờ thanh lý',403)
            return 'asset_edit',authority
        return self.PERMISSIONS[action],None

    def _authorize_action(self,c,actor,device,action):
        from .department import scope_device
        permission,authority=self._action_permission(c,actor['id'],action)
        if permission not in actor['permissions']:
            raise Error('Tài khoản chưa có quyền thực hiện thao tác vòng đời',403)
        scope_device(c,actor,device['data'],permission)
        if authority:
            actor['authority_ref']=authority
        if not actor.get('authority_ref'):
            raise Error('Thiếu căn cứ ủy quyền hiện hành',403)

    def allowed_actions(self,c,actor,device,state):
        if device['state']=='CANCELLED':return []
        try:require_context(c,actor)
        except Error:return []
        possible={'pending','classify','irreparable'} if state['disposition']=='MANAGED' and state['technical']!='IRREPARABLE' else {'pending','reassess'} if state['disposition']=='MANAGED' else {'withdraw','dispose'} if state['disposition']=='PENDING' else set()
        allowed=[]
        for action in self.PERMISSIONS:
            if action not in possible:continue
            try:self._authorize_action(c,actor.copy(),device,action)
            except Error:continue
            allowed.append(action)
        return allowed

    def detail(self,actor_id,did):
        from .department import grants
        with connect(self.r.db_path) as c:
            c.execute('BEGIN');actor=self.r.cmms.actor(c,actor_id);device=self.r._device(c,actor,did);observed=grants(c,actor_id)
            result=projection(c,did)
            result['history']=[{**dict(row),'payload':json.loads(row['payload_json'])} for row in c.execute('SELECT * FROM lifecycle_events WHERE device_id=? ORDER BY revision',(did,))] if enabled(c) else []
            result['allowed_actions']=self.allowed_actions(c,actor,device,result)
        from .scoped_read import recheck
        recheck(self.r,actor,did,observed)
        return result

    def mutate(self,actor_id,action,payload):
        if action not in self.PERMISSIONS:raise Error('Thao tác vòng đời không hợp lệ')
        def write_permission(c,aid):
            return self._action_permission(c,aid,action)[0]
        def access(c,actor):
            require_context(c,actor)
            d=self.r._device(c,actor,payload.get('device_id'))
            self._authorize_action(c,actor,d,action)
            return d
        def change(c,actor):
            d=access(c,actor);did=d['device_id'];old=current(c,did)
            if type(payload.get('expected_lifecycle_revision'))!=int or payload['expected_lifecycle_revision']!=old['revision']:
                raise Error('Trạng thái vừa thay đổi; tải lại',409)
            if type(payload.get('expected_revision'))!=int or payload['expected_revision']!=d['revision']:
                raise Error('Hồ sơ thiết bị vừa thay đổi; tải lại',409)
            fields=payload.get('fields')
            if not isinstance(fields,dict) or set(fields)-{'technical','basis','evidence','custody_location','custodian','decision_ref','handover_ref','accounting_ref'}:
                raise Error('Trường vòng đời không hợp lệ')
            required(payload,'reason');required(fields,'basis')
            refs=fields.get('evidence')
            if not isinstance(refs,list) or not 1<=len(refs)<=10:raise Error('Cần tài liệu nguồn đã kiểm tra và gắn đúng thiết bị')
            from .maintenance import Maintenance
            Maintenance(self.r).files(c,actor,refs,did,ready=True)
            for key,value in fields.items():
                if key not in ('evidence',) and (not isinstance(value,str) or not value.strip() or len(value)>10000):raise Error('Trường văn bản không hợp lệ: '+key)
            new={k:v for k,v in old.items() if k!='revision'}
            if action=='classify':
                if old['disposition']!='MANAGED' or old['technical']=='IRREPARABLE':raise Error('Không phân loại để vượt khóa thanh lý hoặc kết luận kỹ thuật',409)
                if fields.get('technical') not in ('UNKNOWN','ACTIVE','REPAIR'):raise Error('Không tự kết luận không sửa được')
                new['technical']=fields['technical']
            elif action=='irreparable':
                if old['disposition']!='MANAGED':raise Error('Hồ sơ đang xử lý thanh lý; không thay kết luận qua thao tác này',409)
                from .repair_workflow import Workflow
                flow=Workflow(self.r.cmms)
                wo=c.execute('SELECT * FROM work_orders WHERE asset_id=? ORDER BY rowid DESC LIMIT 1',(d['legacy_asset_id'],)).fetchone()
                if not flow.independent(c,actor_id,flow.participants(c,wo)):
                    raise Error('Người tham gia sửa không tự xác nhận kết luận',403)
                new['technical']='IRREPARABLE'
            elif action=='reassess':
                if old['technical']!='IRREPARABLE' or old['disposition']!='MANAGED':raise Error('Chỉ đánh giá lại kết luận hiện hành sau khi rút chờ thanh lý',409)
                new['technical']='UNKNOWN'
            elif action=='pending':
                if old['disposition']!='MANAGED':raise Error('Thiết bị đã trong luồng thanh lý',409)
                required(fields,'custody_location','custodian','decision_ref');new['disposition']='PENDING'
            elif action=='withdraw':
                if old['disposition']!='PENDING':raise Error('Chỉ rút trạng thái chờ thanh lý',409)
                required(fields,'decision_ref');new['disposition']='MANAGED'
            else:
                if old['disposition']!='PENDING':raise Error('Chưa ở trạng thái chờ thanh lý',409)
                required(fields,'decision_ref','handover_ref','accounting_ref');new['disposition']='DISPOSED'
            new.update({k:v for k,v in fields.items() if k!='technical'})
            if actor.get('operational'):
                policy=require_context(c,actor)
                new['policy_source']={k:policy.get(k) for k in ('revision','source_ref','source_document_id','source_version_id','authority_ref')}
            new['authority_ref']=actor['authority_ref'];revision=old['revision']+1
            c.execute('INSERT INTO lifecycle_events VALUES(?,?,?,?,?,?)',(did,revision,js(new),actor_id,payload['reason'],now()))
            before=None
            if d['legacy_asset_id'] and (action!='classify' or new['technical']!='ACTIVE'):
                from .repair_workflow import Workflow
                flow=Workflow(self.r.cmms)
                for wo in c.execute('SELECT * FROM work_orders WHERE asset_id=?',(d['legacy_asset_id'],)).fetchall():
                    flow.invalidate(c,wo,actor,'Thay đổi vòng đời thiết bị: '+action)
                before=c.execute('SELECT sim_state FROM assets WHERE id=?',(d['legacy_asset_id'],)).fetchone()[0]
                c.execute("UPDATE assets SET sim_state='DUNG_SU_DUNG',revision=revision+1 WHERE id=?",(d['legacy_asset_id'],))
            audit(c,actor_id,'LIFECYCLE_'+action.upper(),'REG-'+did,old,{**new,'revision':revision,'previous_use_state':before,'use_authorized':False})
            return {'device_id':did,'lifecycle_revision':revision,'technical':new['technical'],'disposition':new['disposition'],'use_authorized':False}
        return self.r._write(actor_id,write_permission,'LIFECYCLE_'+action,payload,change,access)
