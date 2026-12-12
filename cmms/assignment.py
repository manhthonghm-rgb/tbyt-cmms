"""Department-first receipt and team collaboration on the existing request."""
import json
from pathlib import Path

from .db import audit, connect, js, now
from .service import Error, Service, identifier, required

ROSTER = json.loads((Path(__file__).resolve().parents[1] / 'config/assignment-roster.json').read_text('utf-8'))
SCHEMA = '''
CREATE TABLE IF NOT EXISTS assignment_tasks (
 request_id TEXT PRIMARY KEY REFERENCES requests(id), department_id TEXT,
 group_id TEXT, primary_id TEXT, lead_id TEXT, assigned_at TEXT NOT NULL,
 acknowledged_at TEXT, acknowledged_by TEXT, exception TEXT,
 support_json TEXT NOT NULL DEFAULT '[]', revision INTEGER NOT NULL DEFAULT 1
);
CREATE TABLE IF NOT EXISTS assignment_updates (
 id INTEGER PRIMARY KEY AUTOINCREMENT, request_id TEXT NOT NULL REFERENCES requests(id),
 actor_id TEXT NOT NULL REFERENCES actors(id), person_id TEXT, at TEXT NOT NULL,
 kind TEXT NOT NULL, content TEXT NOT NULL, next_action TEXT NOT NULL
);
CREATE TRIGGER IF NOT EXISTS assignment_updates_no_update BEFORE UPDATE ON assignment_updates
 BEGIN SELECT RAISE(ABORT,'assignment updates are append only'); END;
CREATE TRIGGER IF NOT EXISTS assignment_updates_no_delete BEFORE DELETE ON assignment_updates
 BEGIN SELECT RAISE(ABORT,'assignment updates are append only'); END;
'''


def initialize(db):
    with connect(db) as c:
        c.executescript(SCHEMA)


def config(c):
    if not c.execute("SELECT 1 FROM sqlite_master WHERE name='assignment_tasks'").fetchone():
        return {'enabled': False, 'revision': 0}
    row = c.execute("SELECT value FROM registry_meta WHERE key='assignment_config'").fetchone()
    return json.loads(row[0]) if row else {'enabled': False, 'revision': 0, 'members': {}, 'departments': {}}


def task(c, request_id):
    if not c.execute("SELECT 1 FROM sqlite_master WHERE name='assignment_tasks'").fetchone():
        return None
    row = c.execute('SELECT * FROM assignment_tasks WHERE request_id=?', (request_id,)).fetchone()
    return dict(row) if row else None


def group_for(settings, actor_id):
    return next((m['group'] for m in ROSTER['members'] if settings.get('members', {}).get(m['key']) == actor_id), None)


def scope(c, service, actor, row, permission='read'):
    req = c.execute('SELECT * FROM requests WHERE id=?', (row['request_id'],)).fetchone()
    if not req:
        raise Error('Không tìm thấy phiếu', 404)
    if req['asset_id']:
        service.asset(c, actor, req['asset_id'], permission != 'read', permission)
    else:
        from .department import authorize
        event = c.execute('SELECT payload_json FROM department_events WHERE request_id=? ORDER BY rowid LIMIT 1', (row['request_id'],)).fetchone()
        site = json.loads(event[0]).get('site') if event else None
        authorize(c, actor, row['department_id'], permission, site)
    return req


def can_work(c, service, actor_id, request_id, require_ack=True):
    settings = config(c)
    row = task(c, request_id)
    if not settings.get('enabled') or not row or not row['group_id']:
        return False
    member = group_for(settings, actor_id) == row['group_id']
    if not member and actor_id not in json.loads(row['support_json']):
        return False
    if require_ack and not row['acknowledged_at']:
        return False
    device = c.execute('''SELECT d.data_json FROM requests r JOIN registry_devices d ON d.legacy_asset_id=r.asset_id
                          WHERE r.id=?''', (request_id,)).fetchone()
    if not device or json.loads(device[0]).get('using_department_id') != row['department_id']:
        return False
    try:
        actor = service.actor(c, actor_id, 'finish')
        from .repair_workflow import Workflow
        if not Workflow(service).person(c, actor_id):
            return False
        scope(c, service, actor, row, 'finish')
    except Error:
        return False
    return True


def contributors(c, request_id):
    if not task(c, request_id):
        return set()
    result = set()
    for row in c.execute("SELECT DISTINCT actor_id,person_id FROM assignment_updates WHERE request_id=? AND kind='work'", (request_id,)):
        result.add(row['actor_id'])
        if row['person_id']:result.add('PERSON:' + row['person_id'])
    return result


def acknowledge(c, service, actor, row, payload):
    req = scope(c, service, actor, row, 'finish')
    if req['status'] in ('DONG','VOIDED') or not config(c).get('enabled'):
        raise Error('Phiếu đã đóng hoặc phân công chưa bật', 409)
    if payload.get('revision') != row['revision']:
        raise Error('Phân công đã thay đổi; tải lại trước khi nhận', 409)
    if not can_work(c, service, actor['id'], row['request_id'], False):
        raise Error('Xác nhận nhận việc cần kỹ thuật viên được phân công', 403)
    if row['acknowledged_at']:
        raise Error('Phiếu đã được xác nhận nhận', 409)
    if actor['id'] != row['lead_id']:
        required(payload, 'reason')
    c.execute('UPDATE assignment_tasks SET acknowledged_at=?,acknowledged_by=?,revision=revision+1 WHERE request_id=?',
              (now(), actor['id'], row['request_id']))
    updated = task(c, row['request_id'])
    audit(c, actor['id'], 'ASSIGNMENT_ACK', row['request_id'], row, {**updated, 'reason': payload.get('reason')})
    return updated


def route(c, service, request_id, actor_id, department_id=None, *, resolved=False):
    settings = config(c)
    previous=task(c,request_id)
    if not settings.get('enabled') or previous and not (resolved and previous['exception'] and not previous['acknowledged_at']):
        return
    req = c.execute('SELECT * FROM requests WHERE id=?', (request_id,)).fetchone()
    if not req or req['status'] in ('DONG','VOIDED'):
        return
    device = c.execute('SELECT data_json FROM registry_devices WHERE legacy_asset_id=?', (req['asset_id'],)).fetchone()
    data = json.loads(device[0]) if device else {}
    canonical = data.get('using_department_id')
    reason = None
    if department_id and canonical and department_id != canonical:
        reason = 'Khoa trên phiếu không khớp hồ sơ thiết bị'
    dep = department_id or canonical
    member = next((m for m in ROSTER['members'] if any(settings.get('departments', {}).get(code) == dep for code, _ in m['departments']) and dep), None)
    primary = settings.get('members', {}).get(member['key']) if member else None
    if not member:
        reason = reason or 'Chưa có ánh xạ khoa phụ trách'
    elif not primary:
        reason = reason or 'Chưa khớp tài khoản người phụ trách'
    elif not reason:
        try:
            recipient = service.actor(c, primary, 'finish')
            scope(c, service, recipient, {'request_id': request_id, 'department_id': dep}, 'finish')
        except Error:
            reason = 'Người phụ trách chưa có tài khoản/quyền phù hợp'
    if not req['asset_id']:
        reason = reason or 'Chờ xác định thiết bị'
    if previous:
        c.execute('''UPDATE assignment_tasks SET department_id=?,group_id=?,primary_id=?,lead_id=?,exception=?,revision=revision+1
                     WHERE request_id=?''',(dep,member['group'] if member else None,primary,primary,reason,request_id))
        audit(c,actor_id,'ASSIGNMENT_RECHECK',request_id,previous,task(c,request_id))
        return
    c.execute('''INSERT INTO assignment_tasks(request_id,department_id,group_id,primary_id,lead_id,assigned_at,exception)
                 VALUES(?,?,?,?,?,?,?)''', (request_id, dep, member['group'] if member else None, primary, primary, now(), reason))
    audit(c, actor_id, 'ASSIGNMENT_ROUTE', request_id, None, task(c, request_id))


class Assignment:
    def __init__(self, registry):
        self.r = registry
        self.s = registry.cmms

    def settings(self, actor_id):
        with connect(self.r.db_path) as c:
            self.s.actor(c, actor_id, 'auth_manage')
            from .auth import has_global_permission
            if not has_global_permission(c, actor_id, 'auth_manage'):
                raise Error('Cấu hình chung cần quyền quản trị toàn hệ thống', 403)
            actors = []
            for row in c.execute('SELECT id,name FROM actors WHERE active=1 ORDER BY name'):
                try:
                    self.s.actor(c, row['id'], 'finish')
                except Error:
                    continue
                actors.append(dict(row))
            departments = [dict(r) for r in c.execute("SELECT id,code,name FROM catalog_records WHERE kind='department' AND selectable=1 ORDER BY name")]
            return {'config': config(c), 'roster': ROSTER, 'actors': actors, 'departments': departments, 'timers_enabled': False}

    def save_settings(self, actor_id, payload):
        def change(c, actor):
            from .auth import has_global_permission
            if not has_global_permission(c, actor_id, 'auth_manage'):
                raise Error('Cấu hình chung cần quyền quản trị toàn hệ thống', 403)
            old = config(c)
            if payload.get('revision') != old['revision']:
                raise Error('Cấu hình đã đổi; tải lại', 409)
            required(payload, 'reason')
            members, departments = payload.get('members'), payload.get('departments')
            keys = {m['key'] for m in ROSTER['members']}
            codes = {code for m in ROSTER['members'] for code, _ in m['departments']}
            if not isinstance(members, dict) or set(members) != keys or not isinstance(departments, dict) or set(departments) != codes:
                raise Error('Cần ánh xạ đúng 8 kỹ thuật viên và 38 đơn vị')
            if type(payload.get('enabled')) is not bool:
                raise Error('Trạng thái tự giao không hợp lệ')
            for label, mapping in [('Tài khoản', members), ('Đơn vị', departments)]:
                values = [v for v in mapping.values() if v]
                if any(not isinstance(v, str) for v in values) or len(values) != len(set(values)):
                    raise Error(label + ' bị trùng hoặc không hợp lệ')
                if payload['enabled'] and len(values) != len(mapping):
                    raise Error('Chưa khớp đủ ' + label.lower())
            people = set()
            for aid in members.values():
                if aid:
                    self.s.actor(c, aid, 'finish')
                    from .repair_workflow import Workflow
                    person = Workflow(self.s).person(c, aid)
                    if not person:
                        raise Error('Cần liên kết danh tính đã xác minh cho từng kỹ thuật viên', 409)
                    if person in people:
                        raise Error('Một người không được ánh xạ thành hai kỹ thuật viên', 409)
                    people.add(person)
            for did in departments.values():
                if did and not c.execute("SELECT 1 FROM catalog_records WHERE id=? AND kind='department' AND selectable=1", (did,)).fetchone():
                    raise Error('Đơn vị không còn hiệu lực')
            saved = {'enabled': payload['enabled'], 'revision': old['revision'] + 1,
                     'members': members, 'departments': departments, 'source_ref': payload['reason'],
                     'normal_minutes': 120, 'urgent_minutes': 30, 'timers_enabled': False}
            c.execute("INSERT OR REPLACE INTO registry_meta VALUES('assignment_config',?)", (js(saved),))
            audit(c, actor_id, 'ASSIGNMENT_CONFIG', 'assignment_config', old, saved)
            return saved
        return self.r._write(actor_id, 'auth_manage', 'ASSIGNMENT_CONFIG', payload, change)

    def list(self, actor_id, filters=None, *, pending_count=False, summary=False):
        with connect(self.r.db_path) as c:
            from .department import grants
            c.execute('BEGIN');actor = self.s.actor(c, actor_id);observed_grants=grants(c,actor_id)
            settings = config(c)
            rows = []
            has_tasks=bool(c.execute("SELECT 1 FROM sqlite_master WHERE name='assignment_tasks'").fetchone())
            names = {} if pending_count else {r['id']: r['name'] for r in c.execute('SELECT id,name FROM actors')}
            for raw in (c.execute('''SELECT t.*,r.asset_id,r.status request_status,r.symptom,
                                    w.id wo_id,w.status wo_status,a.name device_name,d.name department_name FROM assignment_tasks t
                                    JOIN requests r ON r.id=t.request_id
                                    LEFT JOIN assets a ON a.id=r.asset_id
                                    LEFT JOIN catalog_records d ON d.id=t.department_id
                                    LEFT JOIN work_orders w ON w.request_id=r.id ORDER BY t.assigned_at DESC''') if has_tasks else ()):
                row = dict(raw)
                try:
                    scope(c, self.s, actor, row)
                except Error:
                    continue
                member = can_work(c, self.s, actor_id, row['request_id'], False)
                dispatcher = False
                if 'assign' in actor['permissions']:
                    try:
                        scope(c, self.s, actor, row, 'assign')
                        dispatcher = True
                    except Error:
                        pass
                if not member and not dispatcher and actor_id != c.execute('SELECT reporter_id FROM requests WHERE id=?', (row['request_id'],)).fetchone()[0]:
                    continue
                if pending_count:
                    row['can_update'] = member and row['request_status'] not in ('DONG','VOIDED')
                    rows.append(row)
                    continue
                if row['lead_id'] and not can_work(c, self.s, row['lead_id'], row['request_id'], False) and row['request_status'] not in ('DONG','VOIDED'):
                    row['exception'] = row['exception'] or 'Người chủ trì không còn quyền/khả năng tiếp nhận trong cấu hình'
                row['lead_name'] = names.get(row['lead_id'], 'Chưa phân công')
                row['acknowledged_name'] = names.get(row['acknowledged_by'])
                row['can_update'] = member and row['request_status'] not in ('DONG','VOIDED')
                row['can_dispatch'] = dispatcher and row['request_status'] not in ('DONG','VOIDED')
                rows.append(row)
            from .department_enquiries import queue as support_queue
            support=support_queue(self.r,c,actor,filters)
            base=rows
            if pending_count:
                result={'enabled':settings.get('enabled',False),'pending_count':sum(
                    r['request_status'] not in ('DONG','VOIDED') and not r['acknowledged_at']
                    and (r['lead_id']==actor_id or r['can_update']) for r in rows)}
            else:
                from .query import page_rows
                filters=filters or {};base=rows;scoped_total=len(rows);view=filters.get('view','all');q=filters.get('q','').casefold()
                rows=[r for r in rows if (view!='mine' or r['lead_id']==actor_id)
                      and (view!='pending' or not r['acknowledged_at'] and r['request_status'] not in ('DONG','VOIDED'))
                      and (view!='exceptions' or r['exception'] and r['request_status']!='VOIDED')
                      and (view!='voided' or r['request_status']=='VOIDED')
                      and (not filters.get('department_id') or r['department_id']==filters['department_id'])
                      and (not filters.get('lead_id') or r['lead_id']==filters['lead_id'])
                      and (not q or q in ' '.join(str(r.get(k) or '') for k in ('request_id','wo_id','device_name','department_name','symptom','lead_name')).casefold())]
                rows.sort(key=lambda r:(r['assigned_at'],r['request_id']),reverse=True)
                page=page_rows(rows,filters)
                for row in ([] if summary else page['rows']):
                    if row['request_status']=='VOIDED':
                        from .preliminary import marker
                        row['void']=marker(c,row['request_id'])
                        if row['void']:
                            from .presentation import RecordPresenter
                            row['void']['presentation']={'actor':RecordPresenter(c,names=names).actor(row['void']['actor_id'])}
                    row['updates'] = [dict(u) for u in c.execute('SELECT * FROM assignment_updates WHERE request_id=? ORDER BY id', (row['request_id'],))]
                    for update in row['updates']:
                        update['actor_name'] = names.get(update['actor_id'], update['actor_id'])
                    row['history'] = [{'at': r['at'], 'actor_name': names.get(r['actor_id'], r['actor_id']), 'action': r['action'], 'detail': json.loads(r['after_json'])} for r in c.execute("SELECT at,actor_id,action,after_json FROM audit WHERE entity_id=? AND action LIKE 'ASSIGNMENT_%' ORDER BY seq", (row['request_id'],))]
                result={'enabled': settings.get('enabled', False), **page,'scoped_total':scoped_total, 'can_configure': 'auth_manage' in actor['permissions'],
                        'filter_options':{'departments':[{'id':key,'name':value} for key,value in sorted({r['department_id']:r.get('department_name') or r['department_id'] for r in base if r.get('department_id')}.items())],'leads':[{'id':key,'name':value} for key,value in sorted({r['lead_id']:r['lead_name'] for r in base if r['lead_id']}.items())]},
                        'timers_enabled': False, 'normal_minutes': 120, 'urgent_minutes': 30,
                        'members': [{'id': aid, 'name': names.get(aid, aid)} for aid in settings.get('members', {}).values() if aid]}
            result['support_pending_count']=sum(r['status']=='NEW' and r['can_process'] or r['status']=='IN_PROGRESS' and r['owner_id']==actor_id or r['can_receive'] for r in support)
            if not pending_count:result['support_requests']={'total':len(support),'rows':support if summary else support[:50]}
        with connect(self.r.db_path) as c:
            current=self.s.actor(c,actor_id)
            if grants(c,actor_id)!=observed_grants or any(current.get(k)!=actor.get(k) for k in ('site','permissions','department_ids','roles')):raise Error('Phạm vi quyền đã đổi; tải lại',403)
            for row in base:scope(c,self.s,current,row)
            for row in support:self.r._device(c,current,row['device_id'])
        return result

    def check_unidentified_export_scope(self, actor_id, rows):
        unidentified=[row for row in rows if not row['asset_id']]
        if not unidentified:return
        with connect(self.r.db_path) as c:
            c.execute('BEGIN')
            actor=self.s.actor(c,actor_id,'registry_export')
            for row in unidentified:
                current=task(c,row['request_id'])
                if not current or current['department_id']!=row['department_id']:
                    raise Error('Phạm vi phiếu đã đổi; tải lại',409)
                request=scope(c,self.s,actor,row)
                if request['asset_id']:raise Error('Phiếu đã được liên kết thiết bị; tải lại',409)
                scope(c,self.s,actor,row,'registry_export')

    def _route_existing_access(self, c, actor, request_id):
        from .auth import has_global_permission, operational
        if not operational(c) or not has_global_permission(c, actor['id'], 'auth_manage'):
            raise Error('Bổ sung phân công phiếu cũ cần quản trị toàn hệ thống', 403)
        req = c.execute('SELECT * FROM requests WHERE id=?', (request_id,)).fetchone()
        if not req:
            raise Error('Không tìm thấy phiếu', 404)
        if not req['asset_id']:
            raise Error('Phiếu chưa xác định thiết bị; chưa bổ sung phân công', 409)
        self.s.asset(c, actor, req['asset_id'], True, 'assign')
        return req

    def _route_existing_state(self, c, actor, request_id):
        req = self._route_existing_access(c, actor, request_id)
        settings = config(c)
        if not settings.get('enabled'):
            raise Error('Chưa bật cấu hình phân việc', 409)
        if req['status'] == 'DONG':
            raise Error('Phiếu đã đóng; không bổ sung phân công', 409)
        if task(c, request_id):
            raise Error('Phiếu đã có task; dùng quy trình đang có', 409)
        if c.execute('SELECT 1 FROM work_orders WHERE request_id=?', (request_id,)).fetchone():
            raise Error('Phiếu đã có WO; không bổ sung task hồi tố', 409)
        device = c.execute('SELECT device_id,revision,state,data_json FROM registry_devices WHERE legacy_asset_id=?', (req['asset_id'],)).fetchone()
        if not device or device['state'] != 'CONFIRMED':
            raise Error('Thiết bị chưa có hồ sơ đã chốt', 409)
        data = json.loads(device['data_json'])
        department_id = data.get('using_department_id')
        member = next((m for m in ROSTER['members'] if department_id and any(settings.get('departments', {}).get(code) == department_id for code, _ in m['departments'])), None)
        primary = settings.get('members', {}).get(member['key']) if member else None
        if not member or not primary:
            raise Error('Chưa có ánh xạ người phụ trách khoa', 409)
        recipient = self.s.actor(c, primary, 'finish')
        self.s.asset(c, recipient, req['asset_id'], True, 'finish')
        expected = {'request_id': request_id, 'request_revision': req['revision'], 'request_status': req['status'],
                    'asset_id': req['asset_id'], 'device_id': device['device_id'], 'device_revision': device['revision'],
                    'department_id': department_id, 'site': data.get('site'), 'config_revision': settings['revision'],
                    'primary_id': primary, 'group_id': member['group']}
        return {'ready': True, 'expected': expected, 'member_key': member['key'], 'primary_name': recipient['name'],
                'task_exists': False, 'work_order_exists': False, 'acknowledged': False,
                'effect': 'Create only the assignment task; preserve request, asset and work orders'}

    def route_existing_plan(self, actor_id, request_id):
        request_id = identifier(request_id, 'request_id')
        with connect(self.r.db_path) as c:
            c.execute('BEGIN')
            actor = self.s.actor(c, actor_id, 'assign')
            return self._route_existing_state(c, actor, request_id)

    def route_existing(self, actor_id, payload):
        if not isinstance(payload, dict):
            raise Error('Payload thao tác phải là đối tượng')
        allowed = {'request_id', 'expected', 'reason', 'request_key', 'operational_ack'}
        if set(payload) != allowed:
            raise Error('Bổ sung phân công chỉ nhận một phiếu, trạng thái đã đối chiếu và lý do')
        request_id = identifier(payload.get('request_id'), 'request_id')
        required(payload, 'reason')
        expected = payload.get('expected')
        fields = {'request_id','request_revision','request_status','asset_id','device_id','device_revision',
                  'department_id','site','config_revision','primary_id','group_id'}
        if not isinstance(expected, dict) or set(expected) != fields or expected.get('request_id') != request_id:
            raise Error('Cần trạng thái kiểm tra chỉ đọc của đúng phiếu')
        if any(type(expected[k]) is not int for k in ('request_revision','device_revision','config_revision')):
            raise Error('Phiên bản đối chiếu không hợp lệ')

        def replay_guard(c, actor):
            self._route_existing_access(c, actor, request_id)
            row = task(c, request_id)
            if not row:
                raise Error('Receipt có nhưng task không còn; cần đối soát', 409)
            return {'status': 'ALREADY_APPLIED', 'task': row}

        def change(c, actor):
            current = self._route_existing_state(c, actor, request_id)
            if current['expected'] != expected:
                raise Error('Phiếu, thiết bị, cấu hình hoặc người phụ trách đã đổi; kiểm tra lại', 409)
            route(c, self.s, request_id, actor_id)
            row = task(c, request_id)
            if not row or row['exception'] or any(row[field] != expected[value] for field, value in
                (('department_id','department_id'),('group_id','group_id'),('primary_id','primary_id'),('lead_id','primary_id'))):
                raise Error('Chưa tạo được task đúng trạng thái đã đối chiếu', 409)
            if row['acknowledged_at'] or row['acknowledged_by']:
                raise Error('Task phải ở trạng thái chưa nhận việc', 409)
            audit(c, actor_id, 'ASSIGNMENT_ROUTE_EXISTING', request_id, None,
                  {'task': row, 'reason': payload['reason'], 'expected': expected, 'request_key': payload['request_key']})
            return {'status': 'APPLIED', 'task': row}
        return self.r._write(actor_id, 'assign', 'ASSIGNMENT_ROUTE_EXISTING', payload, change,
                             replay_guard, receipt_hydrate=True)

    def mutate(self, actor_id, action, payload):
        if action == 'route-existing':
            return self.route_existing(actor_id, payload)
        if action not in ('ack', 'update', 'handoff', 'support', 'retry'):
            raise Error('Thao tác giao việc không hợp lệ')
        rid = identifier(payload.get('request_id'), 'request_id')
        permission = 'assign' if action in ('support', 'retry') else 'read'

        def access(c, actor):
            row = task(c, rid)
            if not config(c).get('enabled') or not row:
                raise Error('Chưa bật giao việc hoặc không tìm thấy phiếu', 409)
            req = scope(c, self.s, actor, row)
            member = can_work(c, self.s, actor_id, rid, False)
            dispatcher = False
            if 'assign' in actor['permissions']:
                try:
                    scope(c, self.s, actor, row, 'assign')
                    dispatcher = True
                except Error:
                    pass
            if (action in ('support', 'retry') and not dispatcher) or (action not in ('support', 'retry') and not member and not dispatcher):
                raise Error('Chỉ nhóm phụ trách hoặc người điều phối có quyền thao tác', 403)
            return row, req, dispatcher

        def change(c, actor):
            row, req, dispatcher = access(c, actor)
            if req['status'] in ('DONG','VOIDED'):
                raise Error('Phiếu đã đóng; chỉ đọc lịch sử', 409)
            if payload.get('revision') != row['revision']:
                raise Error('Phiếu đã có người cập nhật; tải lại', 409)
            if action == 'ack':
                return acknowledge(c, self.s, actor, row, payload)
            elif action == 'update':
                if not row['acknowledged_at']:
                    raise Error('Xác nhận nhận việc trước khi cập nhật', 409)
                required(payload, 'content', 'next_action')
                if payload.get('kind') not in ('work', 'waiting', 'blocked'):
                    raise Error('Loại cập nhật không hợp lệ')
                if not can_work(c, self.s, actor_id, rid):
                    raise Error('Cập nhật kỹ thuật cần thành viên được phân công', 403)
                wo = c.execute('SELECT status FROM work_orders WHERE request_id=?', (rid,)).fetchone()
                if payload['kind'] == 'work' and wo and wo[0] not in ('DA_GIAO', 'DANG_SUA', 'CHO'):
                    raise Error('Hồ sơ đã chuyển kiểm tra hoặc quyết định; mở lại bước sửa trước khi ghi công việc kỹ thuật', 409)
                from .repair_workflow import Workflow
                c.execute('INSERT INTO assignment_updates(request_id,actor_id,person_id,at,kind,content,next_action) VALUES(?,?,?,?,?,?,?)', (rid, actor_id, Workflow(self.s).person(c, actor_id), now(), payload['kind'], payload['content'], payload['next_action']))
                c.execute('UPDATE assignment_tasks SET exception=? WHERE request_id=?', (payload['content'] if payload['kind'] == 'blocked' else None, rid))
            elif action in ('handoff', 'support'):
                required(payload, 'reason', 'target_id')
                target = payload['target_id']
                settings = config(c)
                target_actor = self.s.actor(c, target, 'finish')
                scope(c, self.s, target_actor, row, 'finish')
                same = group_for(settings, target) == row['group_id']
                if action == 'handoff' and not dispatcher and (not same or actor_id not in (row['lead_id'], target)):
                    raise Error('Bàn giao trong nhóm do người chủ trì giao hoặc người nhận tiếp nhận; liên nhóm cần lãnh đạo', 403)
                if not group_for(settings, target):
                    raise Error('Người nhận chưa thuộc danh sách kỹ thuật viên')
                support = json.loads(row['support_json'])
                if not same and target not in support:
                    support.append(target)
                if action == 'support':
                    c.execute('UPDATE assignment_tasks SET support_json=? WHERE request_id=?', (js(support), rid))
                else:
                    if target == row['lead_id']:
                        raise Error('Người này đang chủ trì')
                    c.execute('''UPDATE assignment_tasks SET lead_id=?,support_json=?,acknowledged_at=?,acknowledged_by=?,exception=NULL
                                 WHERE request_id=?''', (target, js(support), now() if target == actor_id else None, target if target == actor_id else None, rid))
                    c.execute("UPDATE work_orders SET assigned_to=?,revision=revision+1 WHERE request_id=? AND status<>'DONG'", (target, rid))
            else:
                required(payload, 'reason')
                if row['acknowledged_at'] or c.execute('SELECT 1 FROM work_orders WHERE request_id=?', (rid,)).fetchone():
                    raise Error('Đã tiếp nhận; dùng bàn giao có lý do', 409)
                if not req['asset_id']:
                    raise Error('Chưa xác định thiết bị', 409)
                device = c.execute('SELECT data_json FROM registry_devices WHERE legacy_asset_id=?', (req['asset_id'],)).fetchone()
                dep = json.loads(device[0]).get('using_department_id') if device else None
                settings = config(c)
                member = next((m for m in ROSTER['members'] if any(settings['departments'].get(code) == dep for code, _ in m['departments']) and dep), None)
                if not member:
                    raise Error('Khoa chưa có trong danh sách phân công', 409)
                primary = settings['members'].get(member['key'])
                c.execute('UPDATE assignment_tasks SET department_id=?,group_id=?,primary_id=?,lead_id=? WHERE request_id=?', (dep, member['group'], primary, primary, rid))
                if not can_work(c, self.s, primary, rid, False):
                    raise Error('Cần khớp tài khoản hoặc quyền trước khi xác nhận lại', 409)
                c.execute('UPDATE assignment_tasks SET exception=NULL WHERE request_id=?', (rid,))
            c.execute('UPDATE assignment_tasks SET revision=revision+1 WHERE request_id=?', (rid,))
            updated = task(c, rid)
            audit(c, actor_id, 'ASSIGNMENT_' + action.upper(), rid, row, {**updated, 'reason': payload.get('reason'), 'content': payload.get('content'), 'next_action': payload.get('next_action'), 'target_id': payload.get('target_id')})
            return updated
        return self.r._write(actor_id, permission, 'ASSIGNMENT_' + action, payload, change, lambda c, a: access(c, a))
