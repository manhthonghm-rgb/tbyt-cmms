"""Device-scoped parts catalogue, evidence, replacement history and purchase preview."""
from collections import defaultdict
import json
import sqlite3
import stat
from datetime import date, datetime, timezone
from functools import lru_cache
from types import MappingProxyType
from unicodedata import normalize

from .auth import has_global_permission, operational
from .db import audit, connect, js, now
from .department import Department, grants, scope_device
from .lifecycle import enabled as lifecycle_enabled, operational_blocker, projections
from .parts_plan import NEED_SAMPLE_SIZE, balance, calendar_due, demand, trace_demand
from .parts_schema import require_available
from .registry_schema import fingerprint
from .scoped_read import check_references
from .service import Error, identifier, new_id


CATALOG_FIELDS = 'a.id,a.code,a.name,a.kind,a.unit,a.manufacturer,a.part_number,a.cycle_months,a.deleted_at'


def text_field(value, label, *, optional=False, limit=250):
    if optional and (value is None or isinstance(value, str) and not value.strip()):
        return None
    if not isinstance(value, str) or not value.strip() or len(value.strip()) > limit:
        raise Error('Kiểm tra ' + label, 422)
    return value.strip()


def day_field(value, label):
    try:
        parsed = date.fromisoformat(value)
        if value == parsed.isoformat():
            return parsed
    except (TypeError, ValueError):
        pass
    raise Error('Kiểm tra ngày ' + label, 422)


def whole(value, label, minimum=0, maximum=1000000):
    if type(value) is not int or not minimum <= value <= maximum:
        raise Error('Kiểm tra số ' + label, 422)
    return value


def normalized_key(value):
    return normalize('NFC',' '.join(value.split())).casefold()


def equipment_key(data):
    return fingerprint([data.get(key) for key in ('manufacturer','model','serial_number','components')])


def equipment_labels(data):
    return tuple(value.strip() if isinstance(value,str) else '' for value in (data.get('manufacturer'),data.get('model')))


def equipment_code(data):
    for key in ('internal_code','equipment_code','asset_code'):
        code = data.get(key)
        if isinstance(code,str) and code.strip():
            return code
    return None


def _preview_projection(data):
    return MappingProxyType({'site':data.get('site'),
                             'using_department_id':data.get('using_department_id'),
                             'equipment_digest':equipment_key(data),
                             'device_code':equipment_code(data)})


@lru_cache(maxsize=8192)
def _cached_preview_identity(raw):
    # A raw-content projection has no actor, scope decision, state or file status.
    # Retain only immutable values. Unusual scope values are decoded per request.
    data = json.loads(raw)
    if any(value is not None and type(value) is not str
           for value in (data.get('site'),data.get('using_department_id'))):
        return None
    try:
        return _preview_projection(data)
    except (UnicodeError, RecursionError):
        # Preserve the original order: only eligible positions evaluate a
        # problematic equipment identity after scope, lifecycle and file checks.
        return None


def _preview_identity(raw):
    # Bound retained input length as well as entry count. Large records stay on
    # the uncached path; freshness still comes from the current database row.
    if len(raw) <= 2048:
        projection = _cached_preview_identity(raw)
        if projection is not None:
            return projection
    return json.loads(raw)


def device_code(device):
    return equipment_code(device['data']) or device['device_id']


class Parts:
    def __init__(self, registry, clock=None):
        self.r = registry
        self.s = registry.cmms
        self.clock = clock or (lambda: datetime.now(timezone.utc))
        self.preview_connection = lambda: connect(self.r.db_path)

    def today(self, conn):
        day = Department(self.r,self.clock).day(conn)
        if day is None:
            raise Error('Cần xác nhận ngày nghiệp vụ trước khi tính hạn linh kiện', 409)
        return date.fromisoformat(day)

    def manage_catalog(self, conn, actor):
        if operational(conn):
            return has_global_permission(conn, actor['id'], 'catalog_edit')
        return 'catalog_edit' in actor['permissions']

    def catalog(self, actor_id):
        with connect(self.r.db_path) as conn:
            conn.execute('BEGIN')
            actor = self.s.actor(conn, actor_id)
            manager = self.manage_catalog(conn, actor)
            sites = []
            if 'catalog_edit' in actor['permissions']:
                for site in ('CS1','CS2'):
                    try:
                        self.scope_for_preview(conn,actor,site)
                    except Error:
                        continue
                    sites.append(site)
            applications = defaultdict(list)
            for row in conn.execute('SELECT part_id,manufacturer,model FROM part_applications ORDER BY manufacturer_key,model_key'):
                applications[row['part_id']].append({'manufacturer':row['manufacturer'],'model':row['model']})
            items,deleted_items = [],[]
            for row in conn.execute(f'''SELECT {CATALOG_FIELDS} FROM parts_catalog a
                                        WHERE a.deleted_at IS NULL OR ? ORDER BY a.code,a.id''',(manager,)):
                item = {**dict(row),'applications':applications.get(row['id'],[])}
                (deleted_items if row['deleted_at'] else items).append(item)
            return {'items':items,'deleted_items':deleted_items,
                    'can_manage': manager, 'can_preview': bool(sites), 'preview_sites': sites,
                    'today': Department(self.r,self.clock).day(conn)}

    def equipment_options(self, actor_id, filters):
        manufacturer = text_field(filters.get('manufacturer'),'hãng máy',optional=True,limit=10000)
        model = text_field(filters.get('model'),'model máy',optional=True,limit=10000)
        if model and not manufacturer:
            raise Error('Chọn hãng máy trước khi chọn model',422)
        keys = tuple(normalized_key(value) for value in (manufacturer,model) if value)

        def select(conn, actor):
            conn.create_function('parts_key',1,lambda value:normalized_key(value) if isinstance(value,str) else '')
            where = "state<>'CANCELLED'"
            for field in ('manufacturer','model')[:len(keys)]:
                where += f" AND parts_key(json_extract(data_json,'$.{field}'))=?"
            ids = [row[0] for row in conn.execute('SELECT device_id FROM registry_devices WHERE '+where,keys)]
            choices = {}
            for row,data in self.r._visible_records(conn,actor,ids):
                maker,label = equipment_labels(data)
                code = equipment_code(data)
                if not maker or not label or not code:
                    continue
                if model:
                    choices[row['device_id']] = ' · '.join(str(value) for value in (code,data.get('device_name'),data.get('site')) if value)
                else:
                    text = label if manufacturer else maker
                    choices.setdefault(normalized_key(text),text)
            return [{'value':value,'label':label} for value,label in
                    sorted(choices.items(),key=lambda choice:(choice[1].casefold(),choice[0]))]

        with connect(self.r.db_path) as conn:
            conn.execute('BEGIN')
            actor = self.s.actor(conn,actor_id)
            observed = grants(conn,actor_id)
            options = select(conn,actor)
        with connect(self.r.db_path) as conn:
            conn.execute('BEGIN')
            current = self.fresh_actor(conn,actor,observed)
            if select(conn,current)!=options:
                raise Error('Danh sách máy vừa thay đổi. Vui lòng tải lại.',409)
        return {'options':options}

    def applicable_parts(self, conn, data):
        maker,model = map(normalized_key,equipment_labels(data))
        return [row[0] for row in conn.execute('''SELECT p.part_id FROM part_applications p
            JOIN parts_catalog a ON a.id=p.part_id
            WHERE p.manufacturer_key=? AND p.model_key=? AND a.deleted_at IS NULL
            ORDER BY p.part_id''',(maker,model))]

    def scope_for_preview(self, conn, actor, site):
        if actor.get('site') and actor['site'] != site:
            raise Error('Ngoài cơ sở được cấp', 403)
        # A preview allocates a shared supply pool, so require facility-wide read.
        scope_device(conn, actor, {'site':site,'using_department_id':None})
        scope_device(conn, actor, {'site':site,'using_department_id':None}, 'catalog_edit')

    _attachment_files = '''SELECT a.*,b.storage_key,b.stored_bytes FROM storage_attachments a
                           LEFT JOIN storage_blobs b ON b.id=a.blob_id AND b.tenant=a.tenant'''

    def document_ready(self, conn, version_id, attachments=None):
        if not self.r.storage:
            return True
        storage = self.r.storage
        attachment = attachments.get(version_id) if attachments is not None else conn.execute(
            self._attachment_files+' WHERE a.version_id=?',(version_id,)).fetchone()
        if not storage.evidence_ready(attachment,conn) or attachment['tenant']!=storage.config.tenant:
            return False
        try:
            stored = storage.path(attachment['storage_key']).stat()
        except (OSError, ValueError, RuntimeError):
            return False
        return stat.S_ISREG(stored.st_mode) and stored.st_size==attachment['stored_bytes']

    def verify_document(self, conn, actor, device_id, row, cache=None, *, decoded_snapshot=None):
        version = conn.execute('''SELECT d.classification FROM document_versions v
                                JOIN asset_documents d ON d.id=v.document_id
                                WHERE d.id=? AND v.id=? AND d.revision=v.revision''',
                               (row['document_id'],row['version_id'])).fetchone()
        if not version or version['classification'] != 'DOCUMENT':
            raise Error('Cần chọn phiên bản tài liệu kỹ thuật trong hồ sơ máy',422)
        check_references(conn,self.r,actor,device_id,[row],cache,decoded_snapshot=decoded_snapshot)
        if not self.document_ready(conn,row['version_id']):
            raise Error('Tài liệu kỹ thuật chưa sẵn sàng để xác nhận',423)

    def document_states(self, conn, versions):
        if self.r.storage and versions:
            attachments = {row['version_id']:row for row in conn.execute(
                self._attachment_files+' WHERE a.version_id IN (SELECT value FROM json_each(?))',
                (js(sorted(versions)),))}
            return {version:self.document_ready(conn,version,attachments) for version in versions}
        return dict.fromkeys(versions, True)

    def valid_positions(self, conn, devices, rows, document_checks=None):
        candidates = [row for row in rows if row['device_id'] in devices
                      and row['evidence_linked'] and row['evidence_current']]
        ready = self.document_states(conn,{row['version_id'] for row in candidates})
        if document_checks is not None:
            document_checks.update(ready)
        keys = {}
        valid = set()
        for row in candidates:
            if not ready[row['version_id']]:
                continue
            did = row['device_id']
            data = devices[did]
            if isinstance(data,MappingProxyType):
                key = data['equipment_digest']
            else:
                if did not in keys:
                    keys[did] = equipment_key(data)
                key = keys[did]
            if row['equipment_json'] == key:
                valid.add(row['id'])
        return valid

    def records(self, conn, where, args, *, preview=False):
        unlink = ''' AND NOT EXISTS(SELECT 1 FROM document_unlinks u
                       WHERE u.document_id=p.document_id AND u.device_id=p.device_id)''' if self.r.storage else ''
        columns = ('p.id,p.device_id,p.position,p.cycle_months,p.basis_revision,p.version_id,p.equipment_json'
                   if preview else 'p.*,a.code,a.name,a.unit,a.part_number,a.deleted_at catalog_deleted_at')
        catalog = '' if preview else 'JOIN parts_catalog a ON a.id=p.part_id'
        rows = conn.execute('''
            SELECT '''+columns+''',
                   COALESCE(r.replaced_on,p.installed_on) last_on,
                   COALESCE((SELECT MAX(x.revision) FROM part_replacements x WHERE x.position_id=p.id),0) revision,
                   r.revision effective_revision,
                   EXISTS(SELECT 1 FROM document_asset_links l
                          WHERE l.document_id=p.document_id AND l.device_id=p.device_id'''+unlink+''') evidence_linked,
                   (d.classification='DOCUMENT' AND d.revision=v.revision) evidence_current
            FROM part_positions p '''+catalog+'''
            JOIN asset_documents d ON d.id=p.document_id
            JOIN document_versions v ON v.id=p.version_id AND v.document_id=p.document_id
            LEFT JOIN part_replacements r ON r.position_id=p.id AND r.revision=(
                SELECT x.revision FROM part_replacements x WHERE x.position_id=p.id
                AND x.action<>'VOIDED' AND NOT EXISTS(SELECT 1 FROM part_replacements later
                    WHERE later.position_id=x.position_id AND later.event_revision=x.event_revision AND later.revision>x.revision)
                ORDER BY x.event_revision DESC LIMIT 1)
            WHERE '''+where+' ORDER BY p.device_id,p.position_key',args)
        return list(rows) if preview else [dict(row) for row in rows]

    def detail(self, actor_id, device_id):
        with connect(self.r.db_path) as conn:
            conn.execute('PRAGMA query_only=ON')
            conn.execute('BEGIN')
            actor = self.s.actor(conn, actor_id)
            observed = grants(conn, actor_id)
            device = self.r._device(conn,actor,device_id)
            lifecycle_reason = operational_blocker(conn,device_id)
            blocked = lifecycle_reason or ('Hồ sơ đã hủy' if device['state']=='CANCELLED' else None)
            records = self.records(conn,'p.device_id=?',(device_id,))
            valid_ids = self.valid_positions(conn,{device_id:device['data']},records)
            access_cache = {}
            decoded_snapshot = {}
            verified_refs = []
            positions = []
            for row in records:
                entry = {key:row[key] for key in ('id','part_id','code','name','unit','part_number','position',
                         'cycle_months','installed_on','last_on','basis_revision','revision','effective_revision',
                         'catalog_deleted_at')}
                entry['verified'] = row['id'] in valid_ids
                due = None
                if entry['verified'] and not (blocked or row['catalog_deleted_at']):
                    due = calendar_due(date.fromisoformat(row['last_on']),row['cycle_months'])
                entry['next_due_on'] = due.isoformat() if due else None
                if entry['verified'] and 'files_read' in actor['permissions']:
                    try:
                        check_references(conn,self.r,actor,device_id,[row],access_cache,
                                         decoded_snapshot=decoded_snapshot)
                    except Error:
                        pass
                    else:
                        entry.update({key:row[key] for key in ('document_id','version_id','source_location')})
                        verified_refs.append(row)
                positions.append(entry)
            history = [dict(row) for row in conn.execute('''
                SELECT p.position,p.part_id,p.id position_id,r.revision,r.event_revision,r.action,
                       r.replaced_on,r.source_ref,r.reason,r.recorded_at
                FROM part_replacements r JOIN part_positions p ON p.id=r.position_id
                WHERE p.device_id=? ORDER BY r.recorded_at DESC,r.position_id,r.revision DESC''',(device_id,))]
            can_write = False
            if not blocked:
                try:
                    self.s.actor(conn, actor_id, 'finish')
                    scope_device(conn,actor,device['data'],'finish')
                    can_write = True
                except Error:
                    pass
            evidence = []
            if can_write:
                for doc in self.r._documents(conn,actor,device_id,summary=True,decoded_snapshot=decoded_snapshot):
                    if doc['classification'] != 'DOCUMENT':
                        continue
                    for version in doc['versions']:
                        if self.document_ready(conn,version['id']):
                            evidence.append({'document_id':doc['id'],'version_id':version['id'],'title':doc['title'],
                                             'revision':version['revision'],
                                             'technical':version['metadata'].get('dossier_folder')=='TECHNICAL'})
            maker,model = equipment_labels(device['data'])
            applicable = self.applicable_parts(conn,device['data'])
            response = {'device_id':device_id,'device_code':device_code(device),'device_name':device['data'].get('device_name'),
                        'device_revision':device['revision'],'manufacturer':maker,'model':model,'applicable_part_ids':applicable,
                        'site':device['data'].get('site'),'positions':positions,'history':history,
                        'blocked':blocked,'can_write':can_write,'documents':evidence,
                        'today':Department(self.r,self.clock).day(conn),'missing_equipment':self.missing_equipment(device)}
        with connect(self.r.db_path) as conn:
            conn.execute('PRAGMA query_only=ON')
            conn.execute('BEGIN')
            current = self.fresh_actor(conn,actor,observed)
            reloaded = self.r._device(conn,current,device_id)
            if reloaded['revision'] != device['revision'] or reloaded['state'] != device['state'] or reloaded['data'] != device['data'] or operational_blocker(conn,device_id) != lifecycle_reason:
                raise Error('Hồ sơ hoặc vòng đời máy đã thay đổi; tải lại',409)
            after = self.records(conn,'p.device_id=?',(device_id,))
            if after != records or self.valid_positions(conn,{device_id:reloaded['data']},after) != valid_ids:
                raise Error('Lịch sử hoặc căn cứ linh kiện đã thay đổi; tải lại',409)
            if self.applicable_parts(conn,reloaded['data'])!=applicable:
                raise Error('Danh mục áp dụng cho model đã thay đổi. Vui lòng tải lại.',409)
            refs = {row['version_id']:row for row in [*verified_refs,*evidence]}
            cache = {}
            for row in refs.values():
                self.verify_document(conn,current,device_id,row,cache,decoded_snapshot=decoded_snapshot)
        return response

    def fresh_actor(self, conn, actor, observed):
        current = self.s.actor(conn,actor['id'])
        if grants(conn,actor['id']) != observed or any(current.get(k)!=actor.get(k) for k in ('site','permissions','roles','department_ids')):
            raise Error('Phạm vi quyền đã thay đổi; tải lại',403)
        return current

    def mutate(self, actor_id, action, payload):
        if not isinstance(payload,dict):
            raise Error('Nội dung thao tác phải là đối tượng',422)
        catalog_actions = {'catalog':self.create,'catalog-cycle':self.change_catalog_cycle,
                           'catalog-application':self.add_application,
                           'catalog-delete':lambda c,a,p:self.set_catalog_deleted(c,a,p,deleted=True),
                           'catalog-restore':lambda c,a,p:self.set_catalog_deleted(c,a,p,deleted=False)}
        operation = 'PARTS_'+action.replace('-','_').upper()
        if action in catalog_actions:
            def catalog_change(conn, actor):
                self.require_manager(conn,actor)
                return catalog_actions[action](conn,actor,payload)
            return self.r._write(actor_id,'catalog_edit',operation,payload,catalog_change,
                                 receipt_guard=lambda c,a:self.require_manager(c,a))
        if action not in ('confirm','reconfirm','replace','correct','void'):
            raise Error('Không tìm thấy thao tác linh kiện',404)
        did = identifier(payload.get('device_id'),'device_id')
        def guard(conn,actor):
            return self.write_device(conn,actor,did)
        def change(conn,actor):
            device = guard(conn,actor)
            if action in ('confirm','reconfirm'):
                return self.confirm(conn,actor,device,payload,reconfirm=action=='reconfirm')
            return self.replace(conn,actor,device,payload,action=action)
        return self.r._write(actor_id,'finish',operation,payload,change,
                             receipt_guard=guard)

    def require_manager(self, conn, actor):
        if not self.manage_catalog(conn, actor):
            raise Error('Cần quyền quản lý danh mục dùng chung',403)

    def write_device(self, conn, actor, device_id):
        device = self.r._require_active(self.r._device(conn,actor,device_id))
        scope_device(conn,actor,device['data'],'finish')
        reason = operational_blocker(conn,device_id)
        if reason:
            raise Error(reason,409)
        return device

    def create(self, conn, actor, payload):
        code = text_field(payload.get('code'),'mã hạng mục',limit=80)
        kind = payload.get('kind')
        if kind not in ('LINH_KIEN','PHU_KIEN'):
            raise Error('Chọn loại linh kiện hoặc phụ kiện',422)
        pid = new_id('PART')
        maker = text_field(payload.get('manufacturer'),'hãng hạng mục',optional=True)
        part_number = text_field(payload.get('part_number'),'mã phụ tùng',optional=True)
        cycle = payload.get('cycle_months')
        if cycle is not None:
            cycle = whole(cycle,'chu kỳ tháng',1,1200)
        product_key = js([normalized_key(maker),normalized_key(part_number)]) if maker and part_number else None
        try:
            conn.execute('''INSERT INTO parts_catalog
                         (id,code,name,kind,unit,manufacturer,part_number,code_key,product_key,cycle_months)
                         VALUES(?,?,?,?,?,?,?,?,?,?)''',
                         (pid,code,text_field(payload.get('name'),'tên hạng mục'),kind,
                          text_field(payload.get('unit'),'đơn vị tính',limit=50),maker,part_number,
                          normalized_key(code),product_key,cycle))
        except sqlite3.IntegrityError as err:
            raise Error('Mã hạng mục hoặc cặp hãng và P/N đã tồn tại',409) from err
        audit(conn,actor['id'],'PARTS_CATALOG',pid,None,
              {'code':code,'manufacturer':maker,'part_number':part_number,'cycle_months':cycle})
        return {'part_id':pid,'code':code}

    def catalog_item(self, conn, part_id, *, active=True):
        row = conn.execute(f'SELECT {CATALOG_FIELDS} FROM parts_catalog a WHERE a.id=?',(part_id,)).fetchone()
        if not row:
            raise Error('Không tìm thấy hạng mục',404)
        if active and row['deleted_at']:
            raise Error('Hạng mục đã xóa. Cần khôi phục để tiếp tục sử dụng.',409)
        return dict(row)

    def set_catalog_deleted(self, conn, actor, payload, *, deleted):
        part_id = identifier(payload.get('part_id'),'part_id')
        before = self.catalog_item(conn,part_id,active=False)
        if bool(before['deleted_at'])==deleted:
            raise Error('Hạng mục đã xóa' if deleted else 'Hạng mục đang sử dụng',409)
        deleted_at = now() if deleted else None
        conn.execute('UPDATE parts_catalog SET deleted_at=? WHERE id=?',(deleted_at,part_id))
        event = 'PARTS_CATALOG_DELETE' if deleted else 'PARTS_CATALOG_RESTORE'
        audit(conn,actor['id'],event,part_id,before,{**before,'deleted_at':deleted_at})
        return {'part_id':part_id,'code':before['code'],'deleted_at':deleted_at}

    def change_catalog_cycle(self, conn, actor, payload):
        pid = identifier(payload.get('part_id'),'part_id')
        row = self.catalog_item(conn,pid)
        old = payload.get('expected_cycle_months')
        cycle = payload.get('cycle_months')
        if old is not None:
            old = whole(old,'chu kỳ gốc',1,1200)
        if cycle is not None:
            cycle = whole(cycle,'chu kỳ tháng',1,1200)
        if old != row['cycle_months']:
            raise Error('Chu kỳ danh mục đã thay đổi. Tải lại trước khi sửa.',409)
        if cycle != old:
            conn.execute('UPDATE parts_catalog SET cycle_months=? WHERE id=?',(cycle,pid))
            audit(conn,actor['id'],'PARTS_CATALOG_CYCLE',pid,{'cycle_months':old},{'cycle_months':cycle})
        return {'part_id':pid,'cycle_months':cycle}

    def add_application(self, conn, actor, payload):
        pid = identifier(payload.get('part_id'),'part_id')
        self.catalog_item(conn,pid)
        did = identifier(payload.get('reference_device_id'),'reference_device_id')
        device = self.r._require_active(self.r._device(conn,actor,did))
        maker,model = equipment_labels(device['data'])
        if not maker or not model or not equipment_code(device['data']):
            raise Error('Máy chưa có đủ hãng sản xuất, model và mã máy',422)
        selected = tuple(normalized_key(text_field(payload.get(name),label,limit=10000))
                         for name,label in (('manufacturer','hãng máy'),('model','model máy')))
        if selected != (normalized_key(maker),normalized_key(model)):
            raise Error('Mã máy đã chọn không thuộc hãng và model này',422)
        created = conn.execute('''INSERT INTO part_applications VALUES(?,?,?,?,?)
            ON CONFLICT(part_id,manufacturer_key,model_key) DO NOTHING''',(pid,*selected,maker,model))
        result = {'part_id':pid,'manufacturer':maker,'model':model}
        if created.rowcount:
            audit(conn,actor['id'],'PARTS_CATALOG_APPLICATION',pid,None,{**result,'reference_device_id':did})
        return result

    def missing_equipment(self, device):
        data = device['data']
        maker,model = equipment_labels(data)
        serial = data.get('serial_number')
        return [label for label,value in (('hãng',maker),('model',model),('mã máy',equipment_code(data)),
                                         ('serial',isinstance(serial,str) and serial.strip())) if not value]

    def confirm(self, conn, actor, device, payload, *, reconfirm):
        did = device['device_id']
        if whole(payload.get('expected_device_revision'),'phiên bản hồ sơ máy',1)!=device['revision']:
            raise Error('Hồ sơ máy vừa thay đổi. Mở lại để đối chiếu hãng, model và mã máy.',409)
        missing = self.missing_equipment(device)
        if missing:
            raise Error('Thiếu '+', '.join(missing)+' để xác nhận áp dụng theo máy',422)
        evidence = payload.get('evidence')
        if not isinstance(evidence,dict):
            raise Error('Chọn căn cứ kỹ thuật',422)
        reference = {'document_id':identifier(evidence.get('document_id'),'document_id'),
                     'version_id':identifier(evidence.get('version_id'),'version_id')}
        self.verify_document(conn,actor,did,reference)
        location = text_field(evidence.get('source_location'),'trang hoặc mục của tài liệu')
        months = whole(payload.get('cycle_months'),'tháng',1,1200)
        snapshot = equipment_key(device['data'])
        basis = {**reference,'source_location':location,'cycle_months':months,'equipment_json':snapshot}
        if reconfirm:
            row = self.position(conn,did,payload)
            self.catalog_item(conn,row['part_id'])
            if row['equipment_json'] != snapshot and row['part_id'] not in self.applicable_parts(conn,device['data']):
                raise Error('Hồ sơ máy đã đổi. Khai báo model áp dụng trước khi xác minh lại.',422)
            revision = whole(payload.get('expected_basis_revision'),'phiên bản căn cứ',1)
            if revision != row['basis_revision']:
                raise Error('Căn cứ đã thay đổi; tải lại',409)
            reason = text_field(payload.get('reason'),'lý do xác minh lại')
            conn.execute('''UPDATE part_positions SET cycle_months=?,equipment_json=?,document_id=?,version_id=?,
                         source_location=?,basis_revision=?,actor_id=? WHERE id=?''',
                         (months,snapshot,reference['document_id'],reference['version_id'],location,revision+1,
                          actor['id'],row['id']))
            audit(conn,actor['id'],'PARTS_RECONFIRM',row['id'],{k:row[k] for k in (*basis,'basis_revision')},
                  {**basis,'basis_revision':revision+1,'reason':reason})
            return {'device_id':did,'position_id':row['id'],'basis_revision':revision+1}
        part_id = identifier(payload.get('part_id'),'part_id')
        self.catalog_item(conn,part_id)
        if part_id not in self.applicable_parts(conn,device['data']):
            raise Error('Hạng mục chưa được khai báo cho hãng và model của máy này',422)
        position = text_field(payload.get('position'),'vị trí lắp',limit=100)
        installed = day_field(payload.get('installed_on'),'lắp')
        if installed>self.today(conn):
            raise Error('Ngày lắp thực tế nằm trong tương lai',422)
        position_id = new_id('POS')
        try:
            conn.execute('INSERT INTO part_positions VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,1)',
                         (position_id,did,part_id,position,normalized_key(position),months,installed.isoformat(),
                          snapshot,reference['document_id'],reference['version_id'],
                          location,actor['id'],now()))
        except sqlite3.IntegrityError as err:
            raise Error('Thiết bị đã có hạng mục được xác nhận tại vị trí này',409) from err
        audit(conn,actor['id'],'PARTS_CONFIRM',position_id,None,{**basis,'basis_revision':1,
              'device_id':did,'part_id':part_id,'position':position,'installed_on':installed.isoformat()})
        return {'device_id':did,'position_id':position_id,'revision':0}

    def position(self, conn, did, payload):
        pid = identifier(payload.get('position_id'),'position_id')
        row = next(iter(self.records(conn,'p.id=? AND p.device_id=?',(pid,did))),None)
        if not row:
            raise Error('Không tìm thấy vị trí của thiết bị',404)
        return row

    def replace(self, conn, actor, device, payload, *, action):
        did = device['device_id']
        row = self.position(conn,did,payload)
        pid = row['id']
        revision = whole(payload.get('expected_revision'),'phiên bản')
        if revision != row['revision']:
            raise Error('Lịch sử thay đã đổi; tải lại',409)
        event_revision = revision+1
        reason = None
        if action=='replace':
            self.catalog_item(conn,row['part_id'])
            if whole(payload.get('expected_basis_revision'),'phiên bản căn cứ',1) != row['basis_revision']:
                raise Error('Căn cứ đã thay đổi; tải lại',409)
            if row['id'] not in self.valid_positions(conn,{did:device['data']},[row]):
                raise Error('Vị trí cần xác minh lại căn cứ tương thích',409)
            self.verify_document(conn,actor,did,row)
            source = text_field(payload.get('source_ref'),'chứng từ và dòng thực hiện')
            source_key = normalized_key(source)
            earliest = row['last_on']
            status = 'REPLACED'
        else:
            current = conn.execute('SELECT * FROM part_replacements WHERE position_id=? AND revision=?',
                                   (pid,row['effective_revision'])).fetchone()
            if not current:
                raise Error('Vị trí chưa có lần thay đang có hiệu lực để đính chính',409)
            event_revision = current['event_revision']
            source, source_key = current['source_ref'], current['source_key']
            reason = text_field(payload.get('reason'),'lý do đính chính hoặc hủy')
            previous = conn.execute('''SELECT x.replaced_on FROM part_replacements x WHERE x.position_id=?
                AND x.event_revision<? AND x.action<>'VOIDED' AND NOT EXISTS(SELECT 1 FROM part_replacements later
                    WHERE later.position_id=x.position_id AND later.event_revision=x.event_revision AND later.revision>x.revision)
                ORDER BY x.event_revision DESC LIMIT 1''',(pid,event_revision)).fetchone()
            earliest = previous['replaced_on'] if previous else row['installed_on']
            status = 'CORRECTED' if action=='correct' else 'VOIDED'
        replaced = day_field(row['last_on'] if status=='VOIDED' else payload.get('replaced_on'),'thay')
        if not date.fromisoformat(earliest) <= replaced <= self.today(conn):
            raise Error('Ngày thay phải từ mốc có hiệu lực trước đó đến ngày nghiệp vụ',422)
        try:
            conn.execute('INSERT INTO part_replacements VALUES(?,?,?,?,?,?,?,?,?,?)',
                         (pid,revision+1,event_revision,status,replaced.isoformat(),source,source_key,reason,actor['id'],now()))
        except sqlite3.IntegrityError as err:
            raise Error('Chứng từ và dòng thực hiện đã được ghi cho vị trí này',409) from err
        result = {'device_id':did,'position_id':pid,'revision':revision+1,'action':status,
                  'event_revision':event_revision,'replaced_on':replaced.isoformat()}
        audit(conn,actor['id'],'PARTS_'+action.upper(),did,{'revision':revision},{**result,'reason':reason})
        return result

    def preview(self, actor_id, payload):
        with self.preview_connection() as conn:
            # data_version compares commits by other connections on this handle.
            conn.execute('PRAGMA query_only=ON')
            version = conn.execute('PRAGMA main.data_version').fetchone()[0]
            conn.execute('BEGIN')
            require_available(conn)
            if not isinstance(payload,dict):
                raise Error('Nội dung dự trù phải là đối tượng',422)
            part_id = identifier(payload.get('part_id'),'part_id')
            site = text_field(payload.get('site'),'cơ sở',limit=50).upper()
            if site not in ('CS1','CS2'):
                raise Error('Chọn CS1 hoặc CS2',422)
            trace_on = day_field(payload['trace_on'],'truy vết') if payload.get('trace_on') else None
            trace_offset = whole(payload.get('trace_offset',0),'vị trí trang')
            if trace_offset and not trace_on:
                raise Error('Chọn ngày trước khi phân trang truy vết',422)
            actor = self.s.actor(conn,actor_id,'catalog_edit')
            self.scope_for_preview(conn,actor,site)
            observed = grants(conn,actor_id)
            today = self.today(conn)
            start = day_field(payload.get('from_on'),'bắt đầu kỳ')
            end = day_field(payload.get('to_on'),'kết thúc kỳ')
            if start < today or end < start or (end-today).days > 366:
                raise Error('Chọn kỳ trong 366 ngày kể từ ngày nghiệp vụ',422)
            self.catalog_item(conn,part_id)
            document_checks = {}
            positions, pending = self.preview_positions(conn,actor,part_id,site,document_checks)
            stock,lead,pack,minimum = self.source(payload,today)
            conn.commit()

            inputs = [[row['id'],row['device_id'],row['device_code'],row['position'],row['last_on'],
                       row['cycle_months'],row['basis_revision'],row['revision']] for row in positions]
            input_id = fingerprint([part_id,site,today.isoformat(),start.isoformat(),end.isoformat(),
                                    inputs,pending,payload.get('stock'),lead,pack,minimum])
            if trace_on is not None and payload.get('input_id') != input_id:
                raise Error('Dữ liệu dự trù đã thay đổi; tính lại trước khi mở truy vết',409)
            if trace_on is not None:
                total, entries = trace_demand(positions,end,today,trace_on,trace_offset)
                if not total and not (stock and stock['reserve'] and trace_on == start):
                    raise Error('Ngày truy vết không có trong lần tính này',404)
                trace = {'need_on':trace_on.isoformat(),'offset':trace_offset,'total':total,'needs':entries}
            else:
                by_day = demand(positions,end,today,sampled=True)
                result = balance(by_day,today,stock,lead,pack,minimum,start=start)
                for row in result:
                    row['needs'] = row['needs'][:NEED_SAMPLE_SIZE]

            conn.execute('BEGIN')
            current = self.fresh_actor(conn,actor,observed)
            require_available(conn)
            self.scope_for_preview(conn,current,site)
            item = self.catalog_item(conn,part_id)
            # File availability can change independently of the database.
            same_data = conn.execute('PRAGMA main.data_version').fetchone()[0] == version
            if not same_data or self.document_states(conn,document_checks.keys()) != document_checks:
                if self.preview_positions(conn,current,part_id,site) != (positions,pending):
                    raise Error('Phạm vi, lịch sử hoặc căn cứ máy đã thay đổi; chạy lại dự trù',409)
        if trace_on is not None:
            return {'trace':trace}
        ready = stock is not None and None not in (lead,pack,minimum)
        return {'part':dict(item),'site':site,'as_of':today.isoformat(),'input_id':input_id,
                'source_ref':payload['stock']['source_ref'].strip() if stock is not None else None,
                'positions':len(positions),'devices':len({row['device_id'] for row in positions}),'pending':len(pending),
                'demand_total':sum(n['quantity'] for n in result if not n['before_period']),
                'previous_demand':sum(n['quantity'] for n in result if n['before_period']),
                'purchase_total':sum(n['suggested_purchase'] for n in result) if ready else None,
                'rows':result,'trace':None,'sources_confirmed':stock is not None,
                'proposal_ready':ready and not pending}

    def _preview_devices(self, conn, part_id, version, rows):
        ids = sorted({row['device_id'] for row in rows})
        retained = defaultdict(dict) if hasattr(conn,'parts_snapshot') and len(rows)<=8192 else None
        for row,data in self.r._decoded_records(conn,ids,compact=True,decoder=_preview_identity):
            if retained is not None:
                if isinstance(data,MappingProxyType):
                    if row['state']!='CANCELLED':
                        retained[data['site'],data['using_department_id']][row['device_id']] = data
                else:
                    # Unusual or oversized records stay on the streaming path.
                    retained = None
            yield row,data
        if retained is not None:
            conn.parts_snapshot = (version,part_id,rows,retained)

    def preview_positions(self, conn, actor, part_id, site, document_checks=None):
        # Only database rows are reusable. File readiness, scope and lifecycle
        # are evaluated for the current actor on every pass.
        snapshot = getattr(conn,'parts_snapshot',None)
        version = conn.execute('PRAGMA main.data_version').fetchone()[0]
        if snapshot is not None and snapshot[:2] == (version,part_id):
            rows,groups = snapshot[2:]
            # Each group has identical authorization inputs, but the actor's
            # decision belongs to this request and is never stored in the cache.
            visible = {}
            for (group_site,_), devices in groups.items():
                if group_site!=site:
                    continue
                sample = next(iter(devices.values()))
                if next(self.r._scoped_records(conn,actor,((None,sample),)),None) is not None:
                    visible.update(devices)
        else:
            rows = self.records(conn,'p.part_id=?',(part_id,),preview=True)
            if hasattr(conn,'parts_snapshot'):
                conn.parts_snapshot = None
            devices = self._preview_devices(conn,part_id,version,rows)
            visible = {raw['device_id']:data
                       for raw,data in self.r._scoped_records(conn,actor,devices)
                       if data.get('site')==site and raw['state']!='CANCELLED'}
        blocked = self.conditions(conn,visible)
        candidates = visible if blocked is None else {
            did:dev for did,dev in visible.items() if not blocked[did]}
        valid = self.valid_positions(conn,candidates,rows,document_checks)
        positions, pending = [], []
        for row in rows:
            if row['id'] in valid:
                data = candidates[row['device_id']]
                code = (data['device_code'] if isinstance(data,MappingProxyType)
                        else equipment_code(data))
                positions.append({'id':row['id'],'device_id':row['device_id'],
                                  'position':row['position'],'last_on':row['last_on'],
                                  'cycle_months':row['cycle_months'],'basis_revision':row['basis_revision'],
                                  'revision':row['revision'],'version_id':row['version_id'],
                                  'device_code':code or row['device_id']})
            elif row['device_id'] in candidates:
                pending.append(row['id'])
        return positions,pending

    def conditions(self, conn, devices):
        if not devices or not lifecycle_enabled(conn):
            return None
        return {did:row['operational_blocker'] for did,row in projections(conn,device_ids=devices).items()}

    def source(self, payload, today):
        stock = payload.get('stock')
        if stock is not None:
            if not isinstance(stock,dict):
                raise Error('Kiểm tra số chốt nguồn hàng',422)
            if day_field(stock.get('as_of'),'nguồn hàng') != today:
                raise Error('Nguồn hàng cần chốt theo ngày nghiệp vụ của lần tính',422)
            text_field(stock.get('source_ref'),'căn cứ số chốt')
            incoming = stock.get('arrivals')
            if not isinstance(incoming,list) or len(incoming)>50 or any(not isinstance(row,dict) for row in incoming):
                raise Error('Kiểm tra danh sách hàng về đã xác nhận',422)
            keys = [normalized_key(text_field(r.get('source_ref'),'mã dòng hàng về')) for r in incoming]
            if len(keys)!=len(set(keys)):
                raise Error('Nguồn hàng về có dòng trùng',422)
            arrivals = [(day_field(r.get('ready_on'),'hàng sẵn sàng'),
                         whole(r.get('quantity'),'lượng hàng về',1)) for r in incoming]
            if any(day<today for day,_ in arrivals):
                raise Error('Hàng đã về trước ngày chốt cần phản ánh trong tồn khả dụng',422)
            stock = {'available':whole(stock.get('available'),'tồn khả dụng'),
                     'reserve':whole(stock.get('reserve'),'dự phòng'),'arrivals':arrivals}
        values = tuple(whole(payload[k],label,min_value,max_value) if payload.get(k) is not None else None
                       for k,label,min_value,max_value in (
                           ('lead_days','ngày cung ứng',0,730),('pack','quy cách',1,1000000),
                           ('minimum','lượng đặt tối thiểu',0,1000000)))
        return stock,*values
