"""Isolated trial records for survey areas and instruments outside the registry."""
import json

from .db import audit, connect, js, now
from .department import scope_device
from .service import Error, identifier, new_id
from .registry_schema import internal_id
from .storage import safe_name
from . import inspection_object_profiles as profiles
from . import inspection_object_lifecycle as lifecycle

SCHEMA = '''
CREATE TABLE IF NOT EXISTS inspection_objects (
 id TEXT PRIMARY KEY, kind TEXT NOT NULL CHECK(kind IN ('ROOM','INSTRUMENT')),
 name TEXT NOT NULL, site TEXT NOT NULL, department_id TEXT NOT NULL,
 group_id TEXT NOT NULL, actor_id TEXT NOT NULL, at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS inspection_object_events (
 id TEXT PRIMARY KEY, object_id TEXT NOT NULL REFERENCES inspection_objects(id),
 revision INTEGER NOT NULL, kind TEXT NOT NULL CHECK(kind IN ('DEVICE','DOCUMENT')),
 payload_json TEXT NOT NULL, actor_id TEXT NOT NULL, at TEXT NOT NULL,
 UNIQUE(object_id,revision)
);
'''


def initialize_inspection_objects(path, *, operational_trial=False):
    """Explicitly marked trial databases only; never initialize an operational source."""
    with connect(path) as c:
        if operational_trial:
            from .auth import guard
            guard(c)
            marker=c.execute("SELECT value FROM registry_meta WHERE key='test_fixture_only'").fetchone()
            if not marker or marker[0]!='OPERATIONAL_AUTH_FIXTURE_V1':raise Error('Cần bản sao kiểm thử tài khoản vận hành được đánh dấu',403)
        else:
            marker = c.execute("SELECT value FROM registry_meta WHERE key='repair_demo_only'").fetchone()
            if not marker or marker[0] != 'SYNTHETIC_REPAIR_V1':
                raise Error('Chỉ cấu hình hồ sơ khu vực trên DB kiểm thử giả lập', 403)
            if c.execute("SELECT 1 FROM assets WHERE source_ref IS NULL OR source_ref<>'QA:repair'").fetchone() or c.execute("SELECT 1 FROM actors WHERE simulation<>1 OR id NOT LIKE 'SIM-%'").fetchone():
                raise Error('Không phải cơ sở dữ liệu giả lập',403)
        from .certification import GROUP_SCHEMA
        c.executescript(SCHEMA+GROUP_SCHEMA)
        columns={r[1] for r in c.execute('PRAGMA table_info(inspection_objects)')}
        for name in ('code','code_key','model','serial','inspection_type'):
            if name not in columns:c.execute(f'ALTER TABLE inspection_objects ADD COLUMN {name} TEXT')
        c.execute('CREATE UNIQUE INDEX IF NOT EXISTS inspection_objects_code_key ON inspection_objects(code_key) WHERE code_key IS NOT NULL')
        for table in ('inspection_objects', 'inspection_object_events', 'certification_group_assignments'):
            message='certification history is append only' if table=='certification_group_assignments' else 'inspection objects are append only'
            for op in ('UPDATE', 'DELETE'):
                c.execute(f"CREATE TRIGGER IF NOT EXISTS {table}_no_{op.lower()} BEFORE {op} ON {table} BEGIN SELECT RAISE(ABORT,'{message}'); END")
        profiles.install(c)
        lifecycle.install(c)


class InspectionObjects:
    def __init__(self, registry):
        self.r = registry
        self.s = registry.cmms

    def _scope(self, c, actor, obj, permission):
        scope_device(c, actor, {'site': obj['site'], 'using_department_id': obj['department_id']}, permission)

    def _ready(self,c):
        from .inspection_migration import require_extensions
        require_extensions(c)
        if not c.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='inspection_objects'").fetchone():
            raise Error('Chưa cấu hình hồ sơ phòng và dụng cụ kiểm thử',409)

    def _get(self, c, actor, object_id, permission='read'):
        self._ready(c)
        identifier(object_id, 'object_id')
        row = c.execute('SELECT * FROM inspection_objects WHERE id=?', (object_id,)).fetchone()
        if not row:
            raise Error('Không tìm thấy đối tượng theo dõi', 404)
        obj = profiles.project(c, dict(row))
        self._scope(c, actor, obj, permission)
        return obj

    def _validate_profile(self, c, actor, data, kind):
        group = data.get('group_id')
        site, department = data.get('site'), data.get('department_id')
        name = data.get('name')
        if kind not in ('ROOM','INSTRUMENT') or (kind == 'ROOM' and group != 'rooms') or (kind == 'INSTRUMENT' and group not in ('measuring','safety')):
            raise Error('Loại đối tượng / nhóm không hợp lệ')
        from .inspection_types import DEVICE_TYPES
        choice=data.get('inspection_type')
        if kind=='INSTRUMENT' and (not isinstance(choice,str) or DEVICE_TYPES.get(choice)!=group):
            raise Error('Cần chọn loại dụng cụ phù hợp danh mục đã chốt')
        if kind=='ROOM' and choice not in (None,''):raise Error('Phòng không nhận loại dụng cụ')
        if site not in ('CS1','CS2') or not isinstance(name,str) or not name.strip() or len(name)>200:
            raise Error('Cần tên và cơ sở hợp lệ')
        code=data.get('code')
        if code is not None and (not isinstance(code,str) or len(code)>100):raise Error('Mã theo dõi không hợp lệ')
        if kind=='INSTRUMENT' and (not isinstance(code,str) or not code.strip()):raise Error('Dụng cụ cần mã theo dõi')
        for key in ('model','serial'):
            value=data.get(key)
            if value is not None and (not isinstance(value,str) or len(value)>120):raise Error('Thông tin '+key+' không hợp lệ')
        identifier(department, 'department_id')
        catalog=c.execute("SELECT data_json FROM catalog_records WHERE id=? AND kind='department' AND selectable=1", (department,)).fetchone()
        if not catalog:
            raise Error('Khoa không hợp lệ')
        declared_site=json.loads(catalog['data_json']).get('site')
        if declared_site and declared_site!=site:raise Error('Khoa không thuộc cơ sở đã chọn')
        self._scope(c, actor, {'site':site,'department_id':department}, 'cert_manage')

    def _unique_profile(self, c, data, kind, exclude=None):
        code=data.get('code')
        if code:
            for row in c.execute('SELECT id,code FROM inspection_objects'):
                if row['id']!=exclude and row['code'] and row['code'].casefold()==code.casefold():
                    raise Error('Mã theo dõi đã tồn tại; cần đối chiếu',409)
            if profiles.available(c):
                for row in c.execute('SELECT object_id,data_json FROM inspection_object_revisions'):
                    value=json.loads(row['data_json']).get('code')
                    if row['object_id']!=exclude and value and value.casefold()==code.casefold():
                        raise Error('Mã theo dõi đã được lưu trong lịch sử; cần đối chiếu',409)
        if kind=='ROOM':
            for row in c.execute("SELECT * FROM inspection_objects WHERE kind='ROOM'"):
                obj=profiles.project(c,dict(row))
                if (obj['id']!=exclude and obj['site']==data['site'] and obj['department_id']==data['department_id']
                    and obj['name'].strip().casefold()==data['name'].strip().casefold()):
                    raise Error('Tên phòng đã có tại khoa và cơ sở; cần đối chiếu',409)

    def create(self, actor_id, payload):
        def authorize(c, actor):
            self._ready(c)
            self._validate_profile(c,actor,payload,payload.get('kind'))
            previous=c.execute('SELECT result_json FROM mutation_receipts WHERE actor_id=? AND request_key=?',(actor_id,payload.get('request_key'))).fetchone()
            result=json.loads(previous[0]) if previous else {}
            if isinstance(result,dict) and result.get('object_id'):self._get(c,actor,result['object_id'],'cert_manage')
        def change(c, actor):
            authorize(c, actor)
            code=(payload.get('code') or '').strip() or None
            self._unique_profile(c,{**payload,'code':code},payload['kind'])
            oid = new_id('CERT-OBJ')
            c.execute('INSERT INTO inspection_objects(id,kind,name,site,department_id,group_id,actor_id,at,code,code_key,model,serial,inspection_type) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?)', (oid,payload['kind'],payload['name'].strip(),payload['site'],payload['department_id'],payload['group_id'],actor_id,now(),code,code.casefold() if code else None,(payload.get('model') or '').strip() or None,(payload.get('serial') or '').strip() or None,payload.get('inspection_type') or None))
            audit(c,actor_id,'INSPECTION_OBJECT_CREATE',oid,None,{'kind':payload['kind'],'group_id':payload['group_id']})
            return {'object_id':oid,'revision':0}
        return self.r._write(actor_id,'cert_manage','INSPECTION_OBJECT_CREATE',payload,change,authorize)

    def amend(self, actor_id, payload):
        allowed={'object_id','expected_profile_revision','reason','changes','request_key','operational_ack','simulation_ack'}
        if not isinstance(payload,dict) or set(payload)-allowed:raise Error('Trường đính chính hồ sơ không hợp lệ')
        changes=payload.get('changes');expected=payload.get('expected_profile_revision');reason=payload.get('reason')
        if not isinstance(changes,dict) or not changes or set(changes)-set(profiles.FIELDS):raise Error('Cần nội dung đính chính hợp lệ')
        if type(expected) is not int or not 0<=expected<2**63-1:raise Error('Cần phiên bản thông tin hiện tại')
        if not isinstance(reason,str) or not reason.strip() or len(reason)>2000:raise Error('Cần lý do đính chính')
        def authorize(c, actor):
            current=self._get(c,actor,payload.get('object_id'),'cert_manage')
            if not current['profile_edit_available']:raise Error('Chưa nâng cấu trúc đính chính hồ sơ',409)
            if current['kind']=='ROOM' and set(changes)&{'model','serial','inspection_type'}:raise Error('Phòng không nhận thông tin dụng cụ')
            baseline=dict(c.execute('SELECT * FROM inspection_objects WHERE id=?',(current['id'],)).fetchone())
            if expected:
                row=c.execute('SELECT data_json FROM inspection_object_revisions WHERE object_id=? AND revision=?',(current['id'],expected)).fetchone()
                if not row:raise Error('Phiên bản thông tin không còn phù hợp; tải lại',409)
                baseline.update(json.loads(row[0]))
            self._scope(c,actor,baseline,'cert_manage')
            target={**profiles.data(baseline),**changes}
            self._validate_profile(c,actor,target,current['kind'])
            for field in ('name','code','model','serial','inspection_type'):
                if isinstance(target[field],str):target[field]=target[field].strip() or None
            return current,target
        def change(c, actor):
            current,target=authorize(c,actor)
            if current['profile_revision']!=expected:raise Error('Thông tin hồ sơ vừa thay đổi; tải lại',409)
            if target==profiles.data(current):raise Error('Nội dung đính chính không có thay đổi')
            self._unique_profile(c,target,current['kind'],current['id'])
            revision=expected+1;at=now()
            c.execute('INSERT INTO inspection_object_revisions VALUES(?,?,?,?,?,?)',(current['id'],revision,js(target),reason.strip(),actor_id,at))
            audit(c,actor_id,'INSPECTION_OBJECT_AMEND',current['id'],{'profile_revision':expected,'data':profiles.data(current)},
                  {'profile_revision':revision,'data':target,'reason':reason.strip()})
            return {'object_id':current['id'],'profile_revision':revision,'group_id':target['group_id']}
        return self.r._write(actor_id,'cert_manage','INSPECTION_OBJECT_AMEND',payload,change,authorize)

    def attach(self, actor_id, payload):
        kind=payload.get('kind')
        if kind not in ('DEVICE','DOCUMENT'):raise Error('Loại liên kết không hợp lệ')
        permission='cert_manage' if kind=='DEVICE' else 'cert_write'
        def authorize(c, actor):
            obj=self._get(c,actor,payload.get('object_id'),permission)
            if kind=='DEVICE':
                if obj['kind']!='ROOM':raise Error('Chỉ liên kết máy bức xạ với phòng / khu vực')
                did=identifier(payload.get('related_device_id'),'related_device_id')
                dev=self.r._device(c,actor,did)
                scope_device(c,actor,dev['data'],permission)
                self.r._require_active(dev)
                from .certification import Certification
                if 'radiation' not in Certification(self.r).grouping(c,did)['inspection_groups']:raise Error('Chỉ liên kết thiết bị đã được gán nhóm bức xạ',409)
            else:
                doc=identifier(payload.get('ref_document_id'),'ref_document_id')
                version=identifier(payload.get('ref_version_id'),'ref_version_id')
                self.r._document_access(c,actor,doc)
                from .repair_workflow import Workflow
                Workflow(self.s).file_ready(c,actor,{'document_id':doc,'version_id':version},None)
            return obj
        def change(c,actor):
            obj=authorize(c,actor)
            rev=c.execute('SELECT COALESCE(MAX(revision),0) FROM inspection_object_events WHERE object_id=?',(obj['id'],)).fetchone()[0]
            if type(payload.get('expected_revision')) is not int or rev!=payload['expected_revision']:
                raise Error('Hồ sơ vừa thay đổi; tải lại',409)
            basis=payload.get('basis')
            if not isinstance(basis,str) or not basis.strip() or len(basis)>2000:raise Error('Cần căn cứ liên kết')
            ref=({'related_device_id':payload['related_device_id']} if kind=='DEVICE' else {'document_id':payload['ref_document_id'],'version_id':payload['ref_version_id']})
            ref['basis']=basis.strip()
            ended=lifecycle.ended(c) if kind=='DEVICE' else set()
            for row in c.execute('SELECT id,payload_json FROM inspection_object_events WHERE object_id=? AND kind=?',(obj['id'],kind)):
                if row['id'] in ended:continue
                old=json.loads(row['payload_json'])
                key='related_device_id' if kind=='DEVICE' else 'version_id'
                if old.get(key)==ref[key]:raise Error('Liên kết đã tồn tại; cần đối chiếu hồ sơ',409)
            eid=new_id('CERT-OBJ-EVENT')
            c.execute('INSERT INTO inspection_object_events VALUES(?,?,?,?,?,?,?)',(eid,obj['id'],rev+1,kind,js(ref),actor_id,now()))
            audit(c,actor_id,'INSPECTION_OBJECT_LINK',obj['id'],None,{'event_id':eid,'kind':kind})
            return {'object_id':obj['id'],'revision':rev+1,'event_id':eid}
        return self.r._write(actor_id,permission,'INSPECTION_OBJECT_ATTACH',payload,change,authorize)

    def _lifecycle(self, actor_id, payload, kind):
        allowed={'object_id','event_id','expected_revision','expected_lifecycle_revision','reason','request_key','operational_ack','simulation_ack'}
        allowed.add('ended_on' if kind=='END_LINK' else 'replacement_event_id')
        if not isinstance(payload,dict) or set(payload)-allowed:raise Error('Trường thay thế / kết thúc liên kết không hợp lệ')
        reason=payload.get('reason')
        if not isinstance(reason,str) or not reason.strip() or len(reason)>2000:raise Error('Cần lý do thay thế / kết thúc liên kết')
        for field in ('expected_revision','expected_lifecycle_revision'):
            if type(payload.get(field)) is not int or not 0<=payload[field]<2**63-1:raise Error('Cần phiên bản hồ sơ hiện tại')
        permission='cert_manage' if kind=='END_LINK' else 'cert_write'
        def authorize(c,actor):
            obj=self._get(c,actor,payload.get('object_id'),permission)
            if not lifecycle.available(c):raise Error('Chưa nâng cấu trúc thay thế / kết thúc liên kết',409)
            event_id=identifier(payload.get('event_id'),'event_id')
            event=c.execute('SELECT * FROM inspection_object_events WHERE id=? AND object_id=?',(event_id,obj['id'])).fetchone()
            expected_kind='DEVICE' if kind=='END_LINK' else 'DOCUMENT'
            if not event or event['kind']!=expected_kind:raise Error('Liên kết không thuộc loại hồ sơ đã chọn',409)
            ref=json.loads(event['payload_json'])
            if kind=='END_LINK':
                if obj['kind']!='ROOM':raise Error('Chỉ kết thúc liên kết máy với phòng / khu vực')
                dev=self.r._device(c,actor,ref['related_device_id'])
                scope_device(c,actor,dev['data'],permission)
                from .certification import Certification,calendar_day
                ended_on=payload.get('ended_on');calendar_day(ended_on,'ended_on')
                certification=Certification(self.r)
                linked_on,today=certification.day(c,event['at']),certification.day(c,now())
                if not linked_on or not today:raise Error('Chưa xác định ngày theo múi giờ đã cấu hình; cần đối soát chính sách',409)
                if not ended_on or not linked_on<=ended_on<=today:raise Error('Ngày kết thúc phải từ ngày liên kết đến hôm nay')
                return obj,event,None
            self.s.actor(c,actor_id,'files_read');self._scope(c,actor,obj,'files_read')
            if not ref.get('object_owned'):self.r._document_access(c,actor,ref['document_id'])
            replacement_id=identifier(payload.get('replacement_event_id'),'replacement_event_id')
            replacement=c.execute("SELECT * FROM inspection_object_events WHERE id=? AND object_id=? AND kind='DOCUMENT'",(replacement_id,obj['id'])).fetchone()
            if not replacement or replacement['revision']<=event['revision']:raise Error('Cần chứng chỉ mới hơn thuộc cùng hồ sơ',409)
            replacement_ref=json.loads(replacement['payload_json'])
            if not replacement_ref.get('object_owned'):self.r._document_access(c,actor,replacement_ref['document_id'])
            from .repair_workflow import Workflow
            Workflow(self.s).file_ready(c,actor,replacement_ref,None,check_access=False)
            return obj,event,replacement
        def change(c,actor):
            obj,event,replacement=authorize(c,actor)
            current=c.execute('SELECT COALESCE(MAX(revision),0) FROM inspection_object_events WHERE object_id=?',(obj['id'],)).fetchone()[0]
            revision=lifecycle.revision(c,obj['id'])
            if current!=payload['expected_revision'] or revision!=payload['expected_lifecycle_revision']:raise Error('Hồ sơ vừa thay đổi; tải lại',409)
            if c.execute('SELECT 1 FROM inspection_object_lifecycle WHERE event_id=?',(event['id'],)).fetchone():raise Error('Liên kết đã được kết thúc / thay thế; tải lại',409)
            if replacement and c.execute('SELECT 1 FROM inspection_object_lifecycle WHERE event_id=? OR replacement_event_id=?',(replacement['id'],replacement['id'])).fetchone():raise Error('Chứng chỉ mới đã thuộc chuỗi thay thế khác',409)
            lid=new_id('CERT-OBJ-LIFECYCLE');at=now()
            values=(lid,obj['id'],revision+1,kind,event['id'],replacement['id'] if replacement else None,reason.strip(),payload.get('ended_on'),actor_id,at)
            c.execute('INSERT INTO inspection_object_lifecycle VALUES(?,?,?,?,?,?,?,?,?,?)',values)
            audit(c,actor_id,'INSPECTION_OBJECT_'+kind,obj['id'],None,{'lifecycle_id':lid,'event_id':event['id'],'replacement_event_id':values[5],'reason':reason.strip(),'ended_on':values[7]})
            return {'object_id':obj['id'],'revision':current,'lifecycle_revision':revision+1,'lifecycle_id':lid}
        return self.r._write(actor_id,permission,'INSPECTION_OBJECT_'+kind,payload,change,authorize)

    def end_link(self, actor_id, payload):
        return self._lifecycle(actor_id,payload,'END_LINK')

    def replace_document(self, actor_id, payload):
        return self._lifecycle(actor_id,payload,'REPLACE_DOCUMENT')

    def upload_stream(self, actor_id, payload, stream, length):
        if not self.r.storage:raise Error('Storage chưa sẵn sàng',503)
        if not isinstance(payload,dict) or set(payload)-{'object_id','expected_revision','request_key','simulation_ack','operational_ack','file_name','title','basis','source_ref','certificate'}:
            raise Error('Thông tin tệp không hợp lệ')
        identifier(payload.get('request_key'),'request_key')
        _,mime=safe_name(payload.get('file_name'))
        for field in ('title','basis','source_ref'):
            value=payload.get(field)
            if not isinstance(value,str) or not value.strip() or len(value)>500:raise Error('Thiếu hoặc sai '+field)
        certificate=payload.get('certificate',{})
        if not isinstance(certificate,dict) or set(certificate)-{'number','performed_on','issued_on','expires_on','result','organization'}:raise Error('Thông tin chứng chỉ không hợp lệ')
        from .certification import calendar_day
        for key in ('performed_on','issued_on','expires_on'):calendar_day(certificate.get(key),key)
        for key in ('number','organization'):
            value=certificate.get(key)
            if value not in (None,'') and (not isinstance(value,str) or len(value)>500):raise Error('Thông tin '+key+' không hợp lệ')
        if certificate.get('result') not in (None,'','PASSED','FAILED','UNKNOWN'):raise Error('Kết quả chứng chỉ không hợp lệ')
        expiry=certificate.get('expires_on')
        date_order_warning=bool(expiry and any(certificate.get(key) and expiry<certificate[key] for key in ('performed_on','issued_on')))
        def authorize(c,actor):
            self._get(c,actor,payload.get('object_id'),'cert_write')
            self.s.actor(c,actor_id,'files_read')
            self._scope(c,actor,self._get(c,actor,payload['object_id']),'files_read')
            self.s.actor(c,actor_id,'files_write')
            self._scope(c,actor,self._get(c,actor,payload['object_id']),'files_write')
        with connect(self.r.db_path) as c:
            from .auth import check_write
            check_write(c,payload);authorize(c,self.s.actor(c,actor_id,'cert_write'))
        if not self.r.storage.request_slots.acquire(timeout=5):raise Error('Đang nhận tệp; thử lại sau',429)
        try:
            stage=self.r.storage.stage(stream,length,payload['file_name'])
            try:
                fingerprint={**payload,'server_source_sha':stage['source_sha'],'server_source_bytes':stage['source_bytes']}
                def change(c,actor):
                    authorize(c,actor);obj=self._get(c,actor,payload['object_id'],'cert_write')
                    rev=c.execute('SELECT COALESCE(MAX(revision),0) FROM inspection_object_events WHERE object_id=?',(obj['id'],)).fetchone()[0]
                    if type(payload.get('expected_revision')) is not int or rev!=payload['expected_revision']:raise Error('Hồ sơ vừa thay đổi; tải lại',409)
                    doc,ver=internal_id('DOC'),internal_id('DOCVER');eid=new_id('CERT-OBJ-EVENT')
                    c.execute('INSERT INTO asset_documents VALUES(?,?,?,?,?)',(doc,payload['title'].strip(),'DOCUMENT',1,now()))
                    c.execute('INSERT INTO document_versions VALUES(?,?,?,?,?,?,?,?)',(ver,doc,1,None,payload['file_name'],js({'source_ref':payload['source_ref'].strip()}),actor_id,now()))
                    self.r.storage.attach(c,ver,stage,mime,self.r.storage.scope('DOCUMENT',[obj['site']]))
                    ref={'document_id':doc,'version_id':ver,'basis':payload['basis'].strip(),'source_ref':payload['source_ref'].strip(),'certificate':certificate,'date_order_warning':date_order_warning,'object_owned':True}
                    c.execute('INSERT INTO inspection_object_events VALUES(?,?,?,?,?,?,?)',(eid,obj['id'],rev+1,'DOCUMENT',js(ref),actor_id,now()))
                    audit(c,actor_id,'INSPECTION_OBJECT_UPLOAD',obj['id'],None,{'event_id':eid,'sha256':stage['source_sha'],'bytes':length})
                    return {'object_id':obj['id'],'revision':rev+1,'event_id':eid,'ref_document_id':doc,'ref_version_id':ver,'process_status':'CHECKING'}
                return self.r._write(actor_id,'cert_write','INSPECTION_OBJECT_UPLOAD',fingerprint,change,authorize)
            finally:self.r.storage.discard_unbound(stage['upload_id'])
        finally:self.r.storage.request_slots.release()

    def _file_access(self, actor_id, version_id):
        identifier(version_id,'version_id')
        with connect(self.r.db_path) as c:
            actor=self.s.actor(c,actor_id,'files_read')
            row=c.execute('SELECT v.* FROM document_versions v JOIN inspection_object_events e ON json_extract(e.payload_json,\'$.version_id\')=v.id WHERE v.id=? AND e.kind=\'DOCUMENT\' AND json_extract(e.payload_json,\'$.object_owned\')=1',(version_id,)).fetchone()
            if not row:raise Error('Không tìm thấy phiên bản tài liệu',404)
            events=c.execute('SELECT object_id FROM inspection_object_events WHERE kind=\'DOCUMENT\' AND json_extract(payload_json,\'$.version_id\')=? AND json_extract(payload_json,\'$.object_owned\')=1',(version_id,)).fetchall()
            if len(events)!=1:raise Error('Liên kết tài liệu cần đối soát',409)
            self._scope(c,actor,self._get(c,actor,events[0]['object_id']),'files_read')
            return dict(row)

    def open_file(self,actor_id,version_id):
        row=self._file_access(actor_id,version_id)
        content=self.r.storage.open_original(row)
        try:self._file_access(actor_id,version_id)
        except BaseException:
            content.close();raise
        return content

    def list(self, actor_id, kind):
        if kind not in ('ROOM','INSTRUMENT'):raise Error('Loại đối tượng không hợp lệ')
        with connect(self.r.db_path) as c:
            c.execute('BEGIN')
            self._ready(c)
            actor=self.s.actor(c,actor_id,'read');items=[]
            for row in c.execute('SELECT * FROM inspection_objects WHERE kind=? ORDER BY name,id',(kind,)):
                obj=profiles.project(c,dict(row))
                try:self._scope(c,actor,obj,'read')
                except Error:continue
                items.append(obj)
        with connect(self.r.db_path) as c:
            self._ready(c);actor=self.s.actor(c,actor_id,'read')
            for obj in items:
                if self._get(c,actor,obj['id'])['profile_revision']!=obj['profile_revision']:raise Error('Thông tin hồ sơ vừa thay đổi; tải lại',409)
        return sorted(items,key=lambda x:(x['name'].casefold(),x['id']))

    def check_export_scope(self, actor_id, objects):
        with connect(self.r.db_path) as c:
            c.execute('BEGIN')
            actor=self.s.actor(c,actor_id,'registry_export')
            for obj in objects:
                current=self._get(c,actor,obj['id'],'registry_export')
                if current['profile_revision']!=obj['profile_revision']:
                    raise Error('Thông tin hồ sơ vừa thay đổi; tải lại',409)

    def radiation_overview(self, actor_id):
        """Read the room–device graph without merging their certification dossiers."""
        from .certification import Certification
        devices=[];rooms=[]
        with connect(self.r.db_path) as c:
            c.execute('BEGIN');self._ready(c)
            actor=self.s.actor(c,actor_id,'read')
            certification=Certification(self.r)
            certification.guard(c)
            if not c.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='certification_group_assignments'").fetchone():
                raise Error('Chưa cấu hình nhóm kiểm định; cần đối soát hồ sơ trước',409)
            groups={r['device_id']:json.loads(r['groups_json']) for r in c.execute('''SELECT device_id,groups_json FROM (
                SELECT device_id,groups_json,ROW_NUMBER() OVER(PARTITION BY device_id ORDER BY revision DESC) AS rank
                FROM certification_group_assignments) WHERE rank=1''')}
            recorded_links={}
            lifecycle_available=lifecycle.available(c);ended=lifecycle.ended(c)
            for row in c.execute("SELECT id,object_id,payload_json FROM inspection_object_events WHERE kind='DEVICE'"):
                if row['id'] in ended:continue
                recorded_links.setdefault(row['object_id'],set()).add(json.loads(row['payload_json']).get('related_device_id'))
            for raw,data in self.r._visible_records(c,actor):
                if raw['state']=='CANCELLED' or 'radiation' not in groups.get(raw['device_id'],[]):continue
                devices.append({'device_id':raw['device_id'],'name':data.get('device_name'),'code':data.get('asset_code'),'model':data.get('model'),'serial':data.get('serial_number'),'site':data.get('site')})
            visible={d['device_id'] for d in devices}
            for row in c.execute("SELECT * FROM inspection_objects WHERE kind='ROOM' ORDER BY name,id"):
                obj=profiles.project(c,dict(row))
                try:self._scope(c,actor,obj,'read')
                except Error:continue
                linked=recorded_links.get(obj['id'],set()) & visible
                rooms.append({'id':obj['id'],'name':obj['name'],'code':obj.get('code'),'site':obj['site'],'profile_revision':obj['profile_revision'],'lifecycle_revision':lifecycle.revision(c,obj['id']),'device_ids':sorted(linked)})
        # Recheck access after the snapshot so a revoked grant cannot expose the graph.
        with connect(self.r.db_path) as c:
            actor=self.s.actor(c,actor_id,'read')
            for d in devices:self.r._device(c,actor,d['device_id'])
            for room in rooms:
                if self._get(c,actor,room['id'])['profile_revision']!=room['profile_revision']:raise Error('Thông tin hồ sơ vừa thay đổi; tải lại',409)
                if lifecycle.revision(c,room['id'])!=room['lifecycle_revision']:raise Error('Liên kết hồ sơ vừa thay đổi; tải lại',409)
        # Reuse dossier access/file/lifecycle checks; return dates and labels only.
        for device in devices:
            detail=certification.detail(actor_id,device['device_id'])
            device['certification']={key:detail[key] for key in ('scopes','monitoring','nearest_expiry','label')}
            if 'recorded_expiry' in detail:device['certification']['recorded_expiry']=detail['recorded_expiry']
            for scope in device['certification']['scopes']:
                if scope['current']:
                    scope['current']={'payload':{key:scope['current']['payload'].get(key) for key in ('issued_on','performed_on','expires_on','result')}}
            device['record_dates']=[{'scope':scope['scope'],'payload':scope['current']['payload'],'confirmed':True} for scope in detail['scopes'] if scope['current']]
            for record in detail['history']:
                if not any(row['scope']==record['scope'] for row in device['record_dates']):
                    device['record_dates'].append({'scope':record['scope'],'payload':{key:record['payload'].get(key) for key in ('issued_on','performed_on')},'confirmed':False})
        for room in rooms:
            detail=self.detail(actor_id,room['id'])
            if detail['profile_revision']!=room['profile_revision'] or detail['lifecycle_revision']!=room['lifecycle_revision']:raise Error('Hồ sơ vừa thay đổi; tải lại',409)
            room['certificates']=[{'certificate':event['reference'].get('certificate',{}),'file_ready':event.get('file_ready',False),'date_order_warning':event['reference'].get('date_order_warning',False)} for event in detail['events'] if event['kind']=='DOCUMENT' and event['reference'].get('access')!='DENIED' and event.get('lifecycle',{}).get('status','ACTIVE')=='ACTIVE']
        with connect(self.r.db_path) as c:
            today=certification.day(c)
        return {'devices':sorted(devices,key=lambda x:(x['name'] or '',x['device_id'])),'rooms':rooms,'today':today,'relationship_scope':'RECORDED_LINKS','active_only':True,'lifecycle_edit_available':lifecycle_available,'combined_certification':False}

    def detail(self, actor_id, object_id):
        with connect(self.r.db_path) as c:
            c.execute('BEGIN')
            actor=self.s.actor(c,actor_id,'read'); obj=self._get(c,actor,object_id)
            events=[]
            for row in c.execute('SELECT * FROM inspection_object_events WHERE object_id=? ORDER BY revision',(object_id,)):
                item=dict(row);ref=json.loads(item.pop('payload_json'))
                try:
                    if item['kind']=='DOCUMENT':
                        if ref.get('object_owned'):
                            self.s.actor(c,actor_id,'files_read');self._scope(c,actor,obj,'files_read')
                        else:self.r._document_access(c,actor,ref['document_id'])
                        version=c.execute('SELECT file_name FROM document_versions WHERE id=? AND document_id=?',(ref['version_id'],ref['document_id'])).fetchone()
                        if version:item['file_name']=version[0]
                        attachment=c.execute('SELECT * FROM storage_attachments WHERE version_id=?',(ref['version_id'],)).fetchone()
                        item['file_ready']=bool(self.r.storage and self.r.storage.evidence_ready(attachment,c))
                    else:
                        dev=self.r._device(c,actor,ref['related_device_id'])
                        scope_device(c,actor,dev['data'])
                        item['device']={'name':dev['data'].get('device_name'),'code':dev['data'].get('asset_code')}
                    item['reference']=ref
                except Error:
                    item['reference']={'access':'DENIED'}
                events.append(item)
            histories=lifecycle.history(c,object_id)
            by_id={event['id']:event for event in events}
            for event in events:
                if event['reference'].get('access')!='DENIED':event['lifecycle']={'status':'ACTIVE'}
            visible_history=[]
            for entry in histories:
                target=by_id.get(entry['event_id']);replacement=by_id.get(entry['replacement_event_id'])
                if not target or target['reference'].get('access')=='DENIED':
                    visible_history.append({'revision':entry['revision'],'kind':entry['kind'],'access':'DENIED'});continue
                public={**entry,'actor_name':entry['actor_name'] or entry['actor_id']}
                target['lifecycle'].update(status='ENDED' if entry['kind']=='END_LINK' else 'REPLACED',reason=entry['reason'],at=entry['at'],actor_name=public['actor_name'],ended_on=entry['ended_on'])
                if replacement and replacement['reference'].get('access')!='DENIED':
                    target['lifecycle']['replacement_event_id']=replacement['id']
                    replacement['lifecycle']['replaces_event_id']=target['id']
                elif replacement:public.pop('replacement_event_id',None)
                visible_history.append(public)
            baseline=dict(c.execute('SELECT * FROM inspection_objects WHERE id=?',(object_id,)).fetchone())
            result={**obj,'revision':events[-1]['revision'] if events else 0,'events':events,'profile_history':profiles.history(c,baseline),
                    'lifecycle_edit_available':lifecycle.available(c),'lifecycle_revision':histories[-1]['revision'] if histories else 0,'lifecycle_history':visible_history}
        # End the old snapshot before checking current object and reference grants.
        with connect(self.r.db_path) as c:
            actor=self.s.actor(c,actor_id,'read');current=self._get(c,actor,object_id)
            if current['profile_revision']!=obj['profile_revision']:raise Error('Thông tin hồ sơ vừa thay đổi; tải lại',409)
            if lifecycle.revision(c,object_id)!=result['lifecycle_revision']:raise Error('Liên kết hồ sơ vừa thay đổi; tải lại',409)
            for item in events:
                ref=item['reference']
                if ref.get('access')=='DENIED':continue
                if item['kind']=='DEVICE':self.r._device(c,actor,ref['related_device_id'])
                elif ref.get('object_owned'):
                    self.s.actor(c,actor_id,'files_read');self._scope(c,actor,current,'files_read')
                else:self.r._document_access(c,actor,ref['document_id'])
        return result
