"""Department view over the existing registry and repair requests. Synthetic only."""
import json
import calendar
import re
from datetime import datetime, timezone
from zoneinfo import ZoneInfo

from .db import audit, connect, js, now
from .service import Error, decode, identifier, new_id, required, timestamp

DIRECT_OBSERVATION_MODEL='department-direct-v1'

SCHEMA = (
    'CREATE TABLE department_grants(id TEXT PRIMARY KEY,actor_id TEXT NOT NULL REFERENCES actors(id),department_id TEXT NOT NULL,permissions_json TEXT NOT NULL,valid_from TEXT NOT NULL,valid_to TEXT,revoked INTEGER NOT NULL DEFAULT 0)',
    'CREATE TABLE department_events(id TEXT PRIMARY KEY,device_id TEXT REFERENCES registry_devices(device_id),request_id TEXT REFERENCES requests(id),department_id TEXT NOT NULL,actor_id TEXT NOT NULL REFERENCES actors(id),kind TEXT NOT NULL,occurred_at TEXT,recorded_at TEXT NOT NULL,predecessor_id TEXT REFERENCES department_events(id),reason TEXT,payload_json TEXT NOT NULL)',
    *tuple("CREATE TRIGGER department_event_no_"+operation.lower()+" BEFORE "+operation+" ON department_events BEGIN SELECT RAISE(ABORT,'department event immutable'); END" for operation in ('UPDATE','DELETE')),
)

def enabled(conn):
    from .auth import _authority_read
    return bool(_authority_read(conn,"SELECT 1 FROM sqlite_master WHERE name='department_grants'"))

def grants(conn,actor_id,at=None):
    if not enabled(conn):return None
    from .auth import operational,active_grants
    if operational(conn):return active_grants(conn,actor_id,at)
    instant=datetime.fromisoformat(at or now())
    return [decode(r) for r in conn.execute('SELECT * FROM department_grants WHERE actor_id=? AND revoked=0',(actor_id,))
            if datetime.fromisoformat(r['valid_from'])<=instant and (not r['valid_to'] or instant<datetime.fromisoformat(r['valid_to']))]

def authorize(conn,actor,department_id,permission='read',site=None):
    from .auth import operational,authorize_device
    if operational(conn):return authorize_device(conn,actor,{'using_department_id':department_id,'site':site},permission)
    active=grants(conn,actor['id'])
    if active is not None and not any(g['department_id'] in ('*',department_id) and permission in g['permissions'] for g in active):
        raise Error('Ngoài phạm vi khoa hoặc quyền đã hết hiệu lực: '+permission,403)

def scope_device(conn,actor,data,permission='read'):
    from .auth import operational,authorize_device
    if operational(conn):return authorize_device(conn,actor,data,permission)
    if enabled(conn):authorize(conn,actor,data.get('using_department_id'),permission)

def scope_devices(conn,actor,records,permission='read'):
    from .auth import operational,authorize_devices
    if operational(conn):return authorize_devices(conn,actor,records,permission)
    for data in records:scope_device(conn,actor,data,permission)

def initialize_department(db):
    """Explicit isolated migration: never callable against the unmarked catalog."""
    with connect(db) as c:
        marker=c.execute("SELECT value FROM registry_meta WHERE key='repair_demo_only'").fetchone()
        if not marker or marker[0]!='SYNTHETIC_REPAIR_V1':raise Error('Chỉ migration DB KIỂM THỬ giả lập',403)
        if c.execute("SELECT COUNT(*) FROM assets WHERE source_ref IS NULL OR source_ref<>'QA:repair'").fetchone()[0]:raise Error('DB có dữ liệu ngoài fixture',403)
        if enabled(c):return
        # Keep all existing identifiers and dependent rows. Null means unknown event time.
        c.execute('PRAGMA foreign_keys=OFF')
        try:
            c.execute('BEGIN IMMEDIATE')
            sql=c.execute("SELECT sql FROM sqlite_master WHERE name='requests'").fetchone()[0]
            sql=sql.replace('CREATE TABLE requests','CREATE TABLE requests_department_migration').replace('occurred_at TEXT NOT NULL','occurred_at TEXT')
            c.execute(sql)
            c.execute('INSERT INTO requests_department_migration SELECT * FROM requests')
            c.execute('DROP TABLE requests')
            c.execute('ALTER TABLE requests_department_migration RENAME TO requests')
            for statement in SCHEMA:c.execute(statement)
            if c.execute('PRAGMA foreign_key_check').fetchall():raise Error('Migration lỗi liên kết',409)
            c.commit()
        except Exception:
            c.rollback();raise
        finally:c.execute('PRAGMA foreign_keys=ON')

def require_department_policy(c):
    """Shared validity gate; callers retain their own scope and workflow checks."""
    row=c.execute("SELECT value FROM registry_meta WHERE key='department_policy'").fetchone()
    from .auth import operational,workflow_settings
    try:
        if operational(c):policy=workflow_settings(c,'department_policy')
        elif not row:raise Error('Chưa cấu hình chính sách KIỂM THỬ; không suy ra quy trình thật',409)
        else:policy=json.loads(row[0])
        ZoneInfo(policy['timezone'])
        return policy
    except (ValueError,KeyError,TypeError,AttributeError):
        raise Error('Chính sách khoa không hợp lệ; cần đối soát cấu hình',409)

class Department:
    GROUPS={'repair':'Đang sửa chữa','problem':'Có phiếu chờ xử lý hoặc có hạn chế sử dụng','normal':'Bình thường hôm nay','missing':'Chưa cập nhật hôm nay','unknown':'Chưa xác định theo chính sách'}
    CATEGORIES={'support','problem','special_check','schedule','master_change','replacement','safety'}

    def __init__(self,registry,clock=None):
        self.r=registry;self.s=registry.cmms;self.clock=clock or (lambda:datetime.now(timezone.utc))

    def read_guard(self,c):
        from .repair_workflow import Workflow
        Workflow(self.s).guard(c)
        if not enabled(c):raise Error('Phân hệ khoa chưa được cấu hình trên DB KIỂM THỬ',409)

    def guard(self,c):
        self.read_guard(c)
        return require_department_policy(c)

    def read_policy(self,c):
        # Policy affects interpretation and writes, never the existing read grant.
        try:
            policy=self.guard(c)
            ZoneInfo(policy['timezone'])
            return policy,None
        except (Error,ValueError,KeyError,TypeError,AttributeError):
            return None,{'code':'policy_unavailable','message':'Chính sách khoa chưa đủ điều kiện áp dụng; chỉ xem dữ kiện, chưa xác định tình trạng theo chính sách.'}

    def day(self,c):
        policy,reason=self.read_policy(c)
        return self.clock().astimezone(ZoneInfo(policy['timezone'])).date().isoformat() if policy else None

    def actions(self,c,actor,data,*,device=None,as_of=None,open_issues=False,snapshot=None):
        policy,policy_reason=snapshot['policy'] if snapshot is not None else self.read_policy(c)
        from .lifecycle import operational_blocker
        lifecycle_reason=(snapshot['lifecycle'].get(device['device_id'],snapshot['default_lifecycle'])['operational_blocker']
            if snapshot is not None else operational_blocker(c,device['device_id'],as_of)) if device else None
        allowed=[];blocked={}
        scope_checks=None
        if snapshot is not None and actor.get('operational') and 'action_grants' in snapshot:
            from .registry import _scope_key
            scope_checks=snapshot.setdefault('action_scope_checks',{}).setdefault(_scope_key(data),{})
        for action in ('normal','report','supplement','feedback','correct','custody','resolve'):
            reasons=[]
            permission='department_receive' if action=='custody' else 'department_resolve' if action=='resolve' else 'department_update'
            if policy_reason:reasons.append(policy_reason)
            if as_of or (device and device['state']=='CANCELLED'):
                reasons.append({'code':'read_only','message':'Hồ sơ lịch sử hoặc đã hủy; chỉ được xem.'})
            if permission not in actor['permissions']:
                reasons.append({'code':'permission_missing','permission':permission,'message':'Tài khoản chưa được cấp quyền '+{'department_update':'ghi nhận và báo vấn đề tại khoa','department_receive':'xác nhận nhận máy để bảo quản','department_resolve':'đối soát liên kết thiết bị'}[permission]+'.'})
            else:
                try:
                    if scope_checks is not None:
                        from .auth import _authorize_device
                        if permission not in scope_checks:
                            try:_authorize_device(actor,data,permission,snapshot['action_grants'])
                            except Error:
                                scope_checks[permission]=(False,None)
                                raise
                            scope_checks[permission]=(True,actor.get('authority_ref'))
                        granted,reference=scope_checks[permission]
                        if not granted:raise Error('Current department/site grant does not permit '+permission,403)
                        actor['authority_ref']=reference
                    else:scope_device(c,actor,data,permission)
                except Error:
                    reasons.append({'code':'scope_permission','message':'Quyền hiện hành không cho phép thao tác này tại khoa/cơ sở của thiết bị.'})
            if lifecycle_reason:reasons.append({'code':'lifecycle_locked','message':lifecycle_reason})
            if action=='normal' and open_issues:
                reasons.append({'code':'open_issues','message':'Còn phiếu, lệnh sửa chữa hoặc hạn chế sử dụng chưa đóng.'})
            if action=='resolve' and device and not device['legacy_asset_id']:
                reasons.append({'code':'draft_missing_link','message':'Hồ sơ chưa có tài sản nghiệp vụ; chờ đối soát liên kết.'})
            if reasons:blocked[action]=reasons
            else:allowed.append(action)
        return {'allowed_actions':allowed,'blocked_reasons':blocked}

    def certification_state(self,c,actor,did,as_of=None,snapshot=None,device=None):
        from .certification import enabled as certification_enabled,Certification
        from .operational import workflow_ready
        if not (snapshot['has_certification'] if snapshot is not None else certification_enabled(c)):return {}
        if snapshot is not None and 'certification_ready' in snapshot:ready=snapshot['certification_ready']
        else:
            try:ready=workflow_ready(c,'certification_policy')
            except (ValueError,KeyError,TypeError,AttributeError):ready=False
            if snapshot is not None:snapshot['certification_ready']=ready
        if not ready:return {'certification_unavailable':'Chưa đủ căn cứ chính sách để xác định tình trạng kiểm định.'}
        if snapshot is not None:
            if 'certification_policy' not in snapshot:snapshot['certification_policy']=Certification(self.r,self.clock).guard(c)
            policy=snapshot['policy'][0]
            day=datetime.fromisoformat(as_of).astimezone(ZoneInfo(policy['timezone'])).date().isoformat() if as_of and policy else snapshot['today']
            context={'device':device,'policy':snapshot['certification_policy'],'today':day,
                'lifecycle':snapshot['lifecycle'].get(did,snapshot['default_lifecycle']),'operational':bool(actor.get('operational')),
                'empty_facts':did not in snapshot['certification_devices'],
                'document_links':snapshot.get('certification_document_links')}
            if context['empty_facts'] and 'empty_certification' in snapshot:
                template=snapshot['empty_certification']
                state={**template,'lifecycle':context['lifecycle'],'alerts':[],'scopes':[],
                       'monitoring':{**template['monitoring'],'scopes':[]}}
            else:
                state=Certification(self.r,self.clock).state(c,actor,did,as_of,snapshot=context)
                if context['empty_facts']:snapshot['empty_certification']=state
            return {'inspection_groups':snapshot['certification_groups'].get(did,[]),'certification':state}
        cert=Certification(self.r,self.clock)
        return {'inspection_groups':cert.grouping(c,did,as_of)['inspection_groups'],'certification':cert.state(c,actor,did,as_of)}

    def request_devices(self,c,rid,as_of=None):
        # Immutable device IDs are authoritative; NULL asset IDs never imply identity.
        return {r[0] for r in c.execute(
            "SELECT DISTINCT device_id FROM department_events WHERE request_id=? AND device_id IS NOT NULL AND kind IN ('problem','feedback','resolved') AND (? IS NULL OR recorded_at<=?)",
            (rid,as_of,as_of))}

    def device_requests(self,c,device,as_of=None,*,claims_by_request=None,rows=None):
        did=device['device_id'];asset=device['legacy_asset_id']
        if rows is None:
            rows=c.execute("SELECT * FROM requests WHERE asset_id=? OR id IN (SELECT request_id FROM department_events WHERE device_id=? AND kind IN ('problem','feedback','resolved')) ORDER BY created_at DESC,rowid DESC",(asset,did)).fetchall()
        result=[]
        for raw in rows:
            req=decode(raw)
            if as_of and req['created_at']>as_of:continue
            claims=(self.request_devices(c,req['id']) if claims_by_request is None
                    else claims_by_request.get(req['id'], set()))
            if len(claims)>1 or (claims and did not in claims):
                raise Error('Liên kết phiếu và thiết bị mâu thuẫn; cần đối soát',409)
            if as_of and claims and did not in self.request_devices(c,req['id'],as_of):continue
            if req['asset_id'] and asset!=req['asset_id']:
                raise Error('Liên kết tài sản của phiếu không khớp thiết bị; cần đối soát',409)
            if as_of and c.execute("SELECT 1 FROM department_events WHERE request_id=? AND kind='resolved' AND recorded_at>?",(req['id'],as_of)).fetchone():
                req['asset_id']=None
            req['device_id']=did
            req['pending_reconciliation']=not bool(req['asset_id'])
            from .preliminary import marker
            void=marker(c,req['id']) if req['status']=='VOIDED' else None
            if req['status']=='VOIDED' and not void:raise Error('Phiếu hủy hiệu lực thiếu sự kiện gốc; cần đối soát',409)
            if void and as_of and void['recorded_at']>as_of:
                req['status']='CHO_XAC_DINH';req['revision']=1
            elif void:
                req['void']=void
            result.append(req)
        return result

    def _batch_request_rows(self,c,linked_devices,claims):
        by_device={device:[] for device,_ in linked_devices}
        by_asset={}
        for device,asset in linked_devices:
            if asset is not None:by_asset.setdefault(asset,set()).add(device)
        linked={}
        for request,devices in claims.items():
            selected=devices.intersection(by_device)
            if selected:linked[request]=selected
        request_ids=set()
        for row in c.execute('''SELECT * FROM requests WHERE asset_id IN (SELECT value FROM json_each(?))
                OR id IN (SELECT value FROM json_each(?)) ORDER BY created_at DESC,rowid DESC''',
                (js(list(by_asset)),js(list(linked)))):
            request_ids.add(row['id'])
            for device in by_asset.get(row['asset_id'],set()) | linked.get(row['id'],set()):
                by_device[device].append(row)
        # Requests with older unassigned events still use the original rowid merge.
        with_unassigned={row[0] for row in c.execute('''SELECT DISTINCT request_id FROM department_events
                WHERE device_id IS NULL AND request_id IN (SELECT value FROM json_each(?))''',
                (js(sorted(request_ids)),))}
        return by_device,with_unassigned

    def state(self,c,actor,device,as_of=None,snapshot=None,group_filter=None,*,audit_history=None,group_only=False,month_events=None):
        did=device['device_id'];asset=device['legacy_asset_id']
        no_request=(snapshot is not None and 'department_events' in snapshot and
            did not in snapshot['request_devices'] and asset not in snapshot['request_assets'])
        claims=snapshot.get('request_claims') if snapshot is not None else None
        batch=snapshot.get('batched_requests') if snapshot is not None else None
        requests=[] if no_request else self.device_requests(c,device,as_of,claims_by_request=claims,
            rows=batch[0].get(did) if batch is not None else None)
        order_rows=()
        if asset:
            if snapshot is not None and 'work_orders' in snapshot:
                order_rows=snapshot['work_orders'].get(asset, ())
            else:
                order_rows=c.execute('SELECT * FROM work_orders WHERE asset_id=? ORDER BY rowid DESC',(asset,))
        orders=[decode(row) for row in order_rows]
        request_ids=[r['id'] for r in requests]
        if no_request or (batch is not None and did in batch[0] and batch[1].isdisjoint(request_ids)):
            events=list(snapshot['department_events'].get(did,[]))
        elif month_events is not None and month_events.get('requests')==request_ids:
            events=month_events['events']
        else:
            placeholders=','.join('?' for _ in request_ids) or 'NULL'
            events=[decode(r) for r in c.execute('SELECT * FROM department_events WHERE device_id=? OR (device_id IS NULL AND request_id IN ('+placeholders+')) ORDER BY recorded_at,rowid',(did,*request_ids))]
            # One device per cache, one read transaction. NULL-device events
            # depend on the exact set of requests visible on the selected day.
            if month_events is not None:
                month_events.update(requests=request_ids,events=events)
        if as_of:
            events=[e for e in events if e['recorded_at']<=as_of]
            requests=[r for r in requests if r['created_at']<=as_of]
            requests=[r for r in requests if not c.execute("SELECT 1 FROM department_events WHERE request_id=? AND kind='unidentified'",(r['id'],)).fetchone() or c.execute("SELECT 1 FROM department_events WHERE request_id=? AND kind='resolved' AND recorded_at<=?",(r['id'],as_of)).fetchone()]
            orders=[w for w in orders if w['created_at']<=as_of]
            entities=[r['id'] for r in requests]+[w['id'] for w in orders]
            if audit_history is None:
                audit_history={}
                if entities:
                    for row in c.execute('SELECT * FROM audit WHERE at<=? AND entity_id IN ('+','.join('?' for _ in entities)+') ORDER BY seq',(as_of,*entities)):
                        audit_history.setdefault(row['entity_id'],[]).append(decode(row))
            def transitions(key):
                return (e for e in audit_history.get(key,()) if e['at']<=as_of)
            # Reconstruct transitions from the immutable audit, never today's mutable row.
            for req in requests:
                req['status']='CHO_XAC_DINH' if req['pending_reconciliation'] else 'MOI_BAO'
                for event in transitions(req['id']):
                    if (event.get('after') or {}).get('status'):req['status']=event['after']['status']
                if req.get('void'):req['status']='VOIDED'
            for wo in orders:
                wo['status']='DANG_SUA' if wo.get('started_at') and wo['started_at']<=as_of else 'DA_GIAO'
                for event in transitions(wo['id']):
                    if (event.get('after') or {}).get('status'):wo['status']=event['after']['status']
                for req in requests:
                    if req['id']==wo['request_id'] and not req.get('void'):req['status']='DONG' if wo['status']=='DONG' else 'DANG_XU_LY'
        # Only effective corrections supersede, leaving original bytes untouched.
        replaced={e['predecessor_id'] for e in events if e['kind']=='correction' and e['payload'].get('effective') is True}
        observations=[e for e in events if e['id'] not in replaced and e['kind'] in ('normal','correction') and e['occurred_at'] and (not as_of or datetime.fromisoformat(e['occurred_at'])<=datetime.fromisoformat(as_of)) and e['payload'].get('result','normal')=='normal' and e['payload'].get('effective',True)]
        latest=max(observations,key=lambda e:(e['occurred_at'],e['recorded_at'],e['id']),default=None)
        last_problem=max((i for i,e in enumerate(events) if e['kind'] in ('problem','feedback','resolved','request_voided')),default=-1)
        if latest and next(i for i,e in enumerate(events) if e['id']==latest['id'])<=last_problem:latest=None
        open_requests=[r for r in requests if r['status'] not in ('DONG','VOIDED')]
        open_orders=[w for w in orders if w['status']!='DONG']
        classified={e['predecessor_id'] for e in events if e['kind']=='fault_classified'}
        pending_safety=any(e['kind']=='fault_pending' and e['id'] not in classified and e['payload'].get('safety') for e in events)
        restrictions=[{'source':'fault_pending','reason':'Dấu hiệu mất an toàn đang chờ kỹ thuật phân loại'}] if pending_safety else [];decisions=[]
        if as_of:
            closed_states=[e for w in orders for e in transitions(w['id'])
                           if (e.get('after') or {}).get('asset_state_at_close')]
            if closed_states:
                last=max(closed_states,key=lambda e:e['seq'])
                hold=last['after']['asset_state_at_close']
                if hold in ('CACH_LY','DUNG_SU_DUNG'):
                    restrictions.append({'source':'historical_close','wo_id':last['entity_id'],'reason':hold})
        open_ids={r['id'] for r in open_requests}
        safety_ids={e['request_id'] for e in events if e['kind'] in ('problem','unidentified','supplement','feedback','fault_classified')
                    and e['request_id'] in open_ids and e['payload'].get('safety')}
        for rid in sorted(safety_ids):
            restrictions.append({'source':'fault_safety','request_id':rid,'reason':'Cảnh báo an toàn theo phiếu '+rid})
        from .repair_workflow import Workflow
        workflow=Workflow(self.s)
        classifications=snapshot.get('repair_classifications') if snapshot is not None else None
        for wo in orders:
            inspection_only=not wo.get('repair_revision') and any(e['kind']=='inspection_receipt' and e['request_id']==wo['request_id'] and e['payload'].get('accepted') for e in events)
            if not as_of and wo['status']=='DONG' and not inspection_only and workflow.two_party(c,wo,classification_rows=classifications):
                try:workflow.two_party_basis(c,actor,wo,received=True)
                except Error as exc:restrictions.append({'wo_id':wo['id'],'source':'two_party','reason':str(exc)})
            cutoff=as_of or now()
            if snapshot is not None and 'repair_releases' in snapshot:
                releases=snapshot['repair_releases'].get(wo['id'],())
                release=next((row for row in releases if isinstance(row['recorded_at'],str) and row['recorded_at']<=cutoff),None)
            else:
                release=c.execute('SELECT * FROM releases WHERE wo_id=? AND recorded_at<=? ORDER BY rowid DESC LIMIT 1',(wo['id'],cutoff)).fetchone()
            if not release:continue
            decision=dict(release);decisions.append(decision)
            if as_of:
                invalid=c.execute('SELECT 1 FROM release_invalidations WHERE release_id=? AND at<=?',(release['id'],as_of)).fetchone()
                if release['decision']!=('CHO_PHEP' if actor.get('operational') else 'CHO_PHEP_MO_PHONG') or invalid:restrictions.append({'wo_id':wo['id'],'decision':release['decision'],'reason':'Quyết định/hạn chế theo lịch sử tại thời điểm xem'})
            else:
                try:workflow.valid_release(c,actor,wo)
                except Error as exc:restrictions.append({'wo_id':wo['id'],'decision':release['decision'],'reason':str(exc)})
        invalid_decision_wo=None
        if not as_of and not open_orders:
            approvals=[e for e in events if e['kind']=='inspection_decision' and e['payload'].get('decision')=='allow']
            if approvals:
                approval=approvals[-1]
                latest_close=c.execute("""SELECT a.entity_id FROM audit a JOIN work_orders w ON w.id=a.entity_id
                    WHERE w.asset_id=? AND json_extract(a.after_json,'$.status')='DONG' ORDER BY a.seq DESC LIMIT 1""",(asset,)).fetchone()
                if latest_close and latest_close[0]==approval['payload']['wo_id']:
                    from .fault_actions import decision_blocker
                    reason=decision_blocker(c,self.s,device['data'],approval)
                    if reason:
                        invalid_decision_wo=latest_close[0]
                        restrictions.append({'source':'inspection_decision','wo_id':invalid_decision_wo,'reason':reason})
        from .lifecycle import projection
        lifecycle=snapshot['lifecycle'].get(did,snapshot['default_lifecycle']) if snapshot is not None else projection(c,did,as_of)
        lifecycle_reason=lifecycle['operational_blocker']
        if lifecycle_reason:restrictions.append({'source':'lifecycle','reason':lifecycle_reason})
        if asset and not as_of:
            if snapshot is not None and 'asset_states' in snapshot:
                sim_state=snapshot['asset_states'].get(asset)
            else:
                row=c.execute('SELECT sim_state FROM assets WHERE id=?',(asset,)).fetchone()
                sim_state=row[0] if row else None
            if not open_requests and not open_orders and (invalid_decision_wo or sim_state in ('CACH_LY','DUNG_SU_DUNG')):
                latest_closure=c.execute("""SELECT w.id FROM audit a JOIN work_orders w ON w.id=a.entity_id OR w.request_id=a.entity_id
                    WHERE w.asset_id=? AND json_extract(a.after_json,'$.status')='DONG' ORDER BY a.seq DESC LIMIT 1""",(asset,)).fetchone()
                for wo in orders:
                    if not latest_closure or wo['id']!=latest_closure[0]:continue
                    seen=[e for e in events if e['request_id']==wo['request_id']]
                    receipts=[e for e in seen if e['kind']=='inspection_receipt']
                    wo['inspection_reopen_available']=bool(not wo.get('repair_revision') and receipts and receipts[-1]['payload'].get('accepted')
                        and (wo['id']==invalid_decision_wo or not any(e['kind']=='inspection_decision' and e['payload'].get('decision')=='allow' for e in seen)))
            if sim_state in ('CACH_LY','DUNG_SU_DUNG'):restrictions.append({'source':'assets.sim_state','reason':sim_state})
        policy,policy_reason=snapshot['policy'] if snapshot is not None else self.read_policy(c)
        target_day=(datetime.fromisoformat(as_of).astimezone(ZoneInfo(policy['timezone'])).date().isoformat() if as_of else
            snapshot['today'] if snapshot is not None else self.clock().astimezone(ZoneInfo(policy['timezone'])).date().isoformat()) if policy else None
        # A completed normal receipt is also the department's factual observation that day.
        if policy and orders and not (open_requests or open_orders or restrictions):
            receipt=c.execute('SELECT h.*,f.payload_json,f.event_seq,f.repair_revision FROM handovers h JOIN repair_forms f ON f.id=h.id WHERE h.wo_id IN ('+','.join('?' for _ in orders)+') AND h.recorded_at<=? ORDER BY f.event_seq DESC LIMIT 1',
                (*[w['id'] for w in orders],as_of or self.clock().isoformat())).fetchone()
            problem=events[last_problem] if last_problem>=0 else None
            problem_seq=c.execute("SELECT seq FROM audit WHERE entity_id=? AND json_extract(after_json,'$.event_id')=? ORDER BY seq DESC LIMIT 1",(did,problem['id'])).fetchone() if problem and receipt else None
            if receipt and (not problem or problem_seq and receipt['event_seq']>problem_seq['seq']) and (as_of or receipt['repair_revision']==next(w['repair_revision'] for w in orders if w['id']==receipt['wo_id'])):
                if not latest or datetime.fromisoformat(receipt['recorded_at'])>=datetime.fromisoformat(latest['occurred_at']):
                    latest={'id':receipt['id'],'kind':'handover','actor_id':receipt['receiver_id'],'occurred_at':receipt['recorded_at'],'recorded_at':receipt['recorded_at'],'payload':{'actor_snapshot':json.loads(receipt['payload_json']).get('actor_snapshot',{})}}
        group='unknown' if not policy else 'repair' if any(w['status']=='DANG_SUA' for w in orders) else 'problem' if open_requests or open_orders or restrictions else 'normal' if latest and datetime.fromisoformat(latest['occurred_at']).astimezone(ZoneInfo(policy['timezone'])).date().isoformat()==target_day else 'missing'
        if group_only:return {'group':group,'lifecycle':lifecycle}
        # The list discards this row; avoid building actions and version tokens for it.
        if group_filter and group_filter!=group:return {'group':group}
        warnings=[{'id':e['id'],'kind':e['kind'],'at':e['recorded_at'],'description':e['payload'].get('description')} for e in events if e['payload'].get('safety') or e['kind']=='feedback']
        voided_safety={r['void']['predecessor_id'] for r in requests if r.get('void',{}).get('entry_error')}
        for warning in warnings:
            if warning['id'] in voided_safety:
                warning['label']='Lịch sử phiếu nhập nhầm đã hủy hiệu lực; chưa xác nhận an toàn'
        revision=device['revision']
        empty_versions=snapshot.setdefault('empty_versions',{}) if snapshot is not None and not (requests or orders or events or restrictions) else None
        token=empty_versions.get(revision) if empty_versions is not None else None
        if token is None:
            version=json.dumps([revision,[(r['id'],r['revision'],r['status']) for r in requests],[(w['id'],w['revision'],w['status']) for w in orders],[e['id'] for e in events],restrictions],sort_keys=True)
            import hashlib
            token=hashlib.sha256(version.encode()).hexdigest()
            if empty_versions is not None:empty_versions[revision]=token
        action_state=self.actions(c,actor,device['data'],device=device,as_of=as_of,open_issues=bool(open_requests or open_orders or restrictions),snapshot=snapshot)
        for req in requests:
            req['can_void_report']=bool('report' in action_state['allowed_actions'] and device['state']=='DRAFT'
                and not asset and req['status']=='CHO_XAC_DINH' and req['revision']==1)
        from .department_enquiries import projection
        enquiry_count=sum(r['status'] in ('NEW','IN_PROGRESS','AWAITING_RECEIPT') for r in projection(events))
        return {**action_state,'enquiry_count':enquiry_count,'lifecycle':lifecycle,'policy_ready':policy is not None,'policy_blocked_reason':policy_reason,'group':group,'group_label':self.GROUPS[group],'observation':latest,'requests':requests,'orders':orders,'decisions':decisions,'restrictions':restrictions,'warnings':warnings,'events':events,'version':token,'can_normal':'normal' in action_state['allowed_actions']}

    def present_people(self,c,state,as_of=None):
        # Resolve only names already referenced by this authorized detail.
        from .presentation import RecordPresenter
        rows=state['events']+state['decisions']+[r['void'] for r in state['requests'] if r.get('void')]
        if state.get('observation') and state['observation']['kind']=='handover':rows.append(state['observation'])
        for req in state['requests']:
            intake=c.execute("SELECT actor_id,at AS recorded_at,after_json AS payload_json FROM audit WHERE ((action='ACCEPT' AND entity_id IN (SELECT id FROM work_orders WHERE request_id=?)) OR (action IN ('F02_BAN_DAU_VA_DANH_GIA','TRIAGE') AND entity_id=?)) AND (? IS NULL OR at<=?) ORDER BY seq LIMIT 1",(req['id'],req['id'],as_of,as_of)).fetchone()
            req['intake']=decode(intake) if intake else None
            if req['intake']:rows.append(req['intake'])
        presenter=RecordPresenter(c,ids=[r.get('actor_id') for r in rows])
        for row in rows:
            row['presentation']={'actor':presenter.actor(row.get('actor_id'),row.get('payload'))}
        for req in state['requests']:
            if req['intake']:req['intake'].pop('payload',None)

    def present_list_people(self,c,rows):
        from .presentation import RecordPresenter
        observations=[r['observation'] for r in rows if r.get('observation')]
        orders=[order for row in rows for order in row['orders'] if order.get('assigned_to')]
        presenter=RecordPresenter(c,ids=[e['actor_id'] for e in observations]+[w['assigned_to'] for w in orders])
        for event in observations:
            event['presentation']={'actor':presenter.actor(event['actor_id'],event.get('payload'))}
        for order in orders:
            order['presentation']={'assignee':presenter.actor(order['assigned_to'])}

    def list(self,actor_id,filters=None,*,read_connection=None):
        from .auth import authority_read_snapshot
        decoded_devices={}
        open_read=read_connection or (lambda:connect(self.r.db_path))
        with open_read() as c, authority_read_snapshot(c):
            observed_grants=grants(c,actor_id)
            result=self._list(c,actor_id,filters or {},decoded_devices=decoded_devices)
        # The preceding transaction is closed before observing committed revocations.
        with open_read() as c, authority_read_snapshot(c):
            actor=self.s.actor(c,actor_id)
            if grants(c,actor_id)!=observed_grants:raise Error('Quyền đã đổi khi đọc danh sách; tải lại',403)
            self._read_scope(c,actor,result,decoded_devices=decoded_devices)
            from .query import page_rows
            page=page_rows(result['rows'],filters)
            self.present_list_people(c,page['rows'])
        choices=[{'device_id':row['device_id'],'version':row['version'],'allowed_actions':['resolve'],'historical_read_only':row.get('historical_read_only',False),'data':{k:row['data'].get(k) for k in ('device_name','asset_code')}} for row in result['rows'] if 'resolve' in row.get('allowed_actions',[])]
        return {**result,**page,'resolve_devices':choices}

    def _read_scope(self,c,actor,result,*,decoded_devices=None,document_links=None):
        ids=sorted({row['device_id'] for row in result['rows']}|
            {req['device_id'] for req in result['unidentified'] if req['device_id']})
        current={}
        for start in range(0,len(ids),500):
            chunk=ids[start:start+500]
            for row in c.execute('SELECT device_id,data_json FROM registry_devices WHERE device_id IN ('+','.join('?' for _ in chunk)+')',chunk):
                did,raw=row['device_id'],row['data_json']
                decoded=decoded_devices.get(did) if decoded_devices is not None else None
                # Even after a move or edit, always use the bytes read in this transaction.
                current[did]=decoded[1] if decoded is not None and decoded[0]==raw else json.loads(raw)
        if set(current)!=set(ids):raise Error('Hồ sơ đã đổi hoặc thiếu khi kiểm phạm vi; tải lại',403)
        if actor['site'] and any(data.get('site')!=actor['site'] for data in current.values()):
            raise Error('Tài sản ngoài phạm vi cơ sở được cấp',403)
        # Historical/snapshot data never authorizes a device moved outside current scope.
        records=[row['data'] for row in result['rows']]+list(current.values())
        if actor.get('operational'):
            from .registry import _scope_key
            records={_scope_key(data):data for data in records}.values()
        scope_devices(c,actor,records)
        for req in result['unidentified']:
            authorize(c,actor,req['department_id'],site=req['site'])
        from .scoped_read import check_references,certificate_references
        cache={'documents':document_links} if document_links is not None else {}
        for row in result['rows']:
            refs=certificate_references(row.get('certification',{}))
            if refs:
                check_references(c,self.r,actor,row['device_id'],refs,cache,decoded_snapshot=decoded_devices)

    @staticmethod
    def matches(data,filters,group=None,source_text=''):
        if filters.get('site') and data.get('site')!=filters['site']:return False
        if filters.get('department_id') and data.get('using_department_id')!=filters['department_id']:return False
        if filters.get('location') and data.get('device_location')!=filters['location']:return False
        if group is not None and filters.get('group') and filters['group']!=group:return False
        query=str(filters.get('q','')).casefold()
        if not query:return True
        text=' '.join(str(data.get(k) or '') for k in ('device_name','asset_code','bhxh_code','model','serial_number'))+' '+source_text
        return query in text.casefold()

    def _attach_request_claims(self,c,snapshot):
        snapshot['request_devices']=set()
        snapshot['request_claims']={}
        for request_id, device_id in c.execute("SELECT DISTINCT request_id,device_id FROM department_events WHERE device_id IS NOT NULL AND request_id IS NOT NULL AND kind IN ('problem','feedback','resolved')"):
            snapshot['request_devices'].add(device_id)
            snapshot['request_claims'].setdefault(request_id, set()).add(device_id)
        snapshot['request_assets']={r[0] for r in c.execute('SELECT DISTINCT asset_id FROM requests WHERE asset_id IS NOT NULL')}

    def _attach_order_rows(self,c,snapshot,pairs,as_of):
        linked_devices=[(did,asset) for did,asset in pairs
                        if did in snapshot['request_devices'] or asset in snapshot['request_assets']]
        if not as_of and len(linked_devices)>1:
            snapshot['batched_requests']=self._batch_request_rows(c,linked_devices,snapshot['request_claims'])
        asset_ids=sorted({asset for _,asset in pairs if asset})
        snapshot['work_orders']={}
        if asset_ids:
            asset_keys=js(asset_ids)
            order_rows=c.execute('SELECT * FROM work_orders WHERE asset_id IN (SELECT value FROM json_each(?)) ORDER BY rowid DESC',(asset_keys,)).fetchall()
            for order in order_rows:
                snapshot['work_orders'].setdefault(order['asset_id'], []).append(order)
            if order_rows:
                order_ids=js([order['id'] for order in order_rows])
                releases={}
                for row in c.execute('SELECT * FROM releases WHERE wo_id IN (SELECT value FROM json_each(?)) ORDER BY rowid DESC',(order_ids,)):
                    releases.setdefault(row['wo_id'],[]).append(row)
                snapshot['repair_releases']=releases
                if not as_of:
                    from .repair_workflow import Workflow
                    snapshot['repair_classifications']=Workflow.return_classification_rows(c,order_rows)
            if not as_of:
                snapshot['asset_states']={row['id']:row['sim_state'] for row in c.execute(
                    'SELECT id,sim_state FROM assets WHERE id IN (SELECT value FROM json_each(?))',(asset_keys,))}

    def page_state_snapshot(self,c,devices):
        """Read the common inputs of the standard list's visible page in its existing transaction."""
        from .lifecycle import enabled as lifecycle_enabled, project, projections
        if not lifecycle_enabled(c):return None
        policy,reason=self.read_policy(c)
        pairs=[(d['device_id'],d['legacy_asset_id']) for d in devices]
        ids=[did for did,_ in pairs]
        snapshot={'policy':(policy,reason),
                'today':self.clock().astimezone(ZoneInfo(policy['timezone'])).date().isoformat() if policy else None,
                'lifecycle':projections(c,device_ids=ids),
                'default_lifecycle':project({'revision':0,'technical':'UNKNOWN','disposition':'MANAGED'},None)}
        self._attach_request_claims(c,snapshot)
        snapshot['department_events']={}
        for event in c.execute('SELECT * FROM department_events WHERE device_id IN (SELECT value FROM json_each(?)) ORDER BY recorded_at,rowid',(js(ids),)):
            snapshot['department_events'].setdefault(event['device_id'],[]).append(decode(event))
        self._attach_order_rows(c,snapshot,pairs,None)
        return snapshot

    def month(self,actor_id,filters,*,export=False):
        month=filters.get('month')
        if not isinstance(month,str) or not re.fullmatch(r'[0-9]{4}-[0-9]{2}',month):raise Error('Chọn tháng theo dạng YYYY-MM')
        try:
            year,number=map(int,month.split('-'));days=calendar.monthrange(year,number)[1];datetime(year,number,1)
        except (ValueError,OverflowError):raise Error('Tháng hoặc năm không hợp lệ')
        department_id=identifier(filters.get('department_id'),'department_id')
        dates=[f'{year:04d}-{number:02d}-{day:02d}' for day in range(1,days+1)]
        selected=filters.get('date');did=filters.get('device_id')
        if selected or did:
            if selected not in dates or not did:raise Error('Chọn đúng thiết bị và ngày trong tháng')
            did=identifier(did,'device_id');dates=[selected]
        codes={'normal':'BT','repair':'SC','problem':'VD','missing':'CC','unknown':'CX'}
        with connect(self.r.db_path) as c:
            c.execute('BEGIN');self.read_guard(c);actor=self.s.actor(c,actor_id)
            active=grants(c,actor_id)
            department=c.execute("SELECT id,name FROM catalog_records WHERE id=? AND kind='department'",(department_id,)).fetchone()
            if not department or not any(g['department_id'] in ('*',department_id) and 'read' in g['permissions'] for g in active):raise Error('Ngoài phạm vi khoa được cấp',403)
            if export and not any(g['department_id'] in ('*',department_id) and 'department_export' in g['permissions'] for g in active):
                raise Error('Ngoài phạm vi xuất Sổ tháng',403)
            policy,reason=self.read_policy(c);instant=self.clock().astimezone(timezone.utc)
            tz=ZoneInfo(policy['timezone']) if policy else None
            today=instant.astimezone(tz).date().isoformat() if tz else None
            versions={}
            for raw in c.execute('SELECT * FROM registry_versions WHERE (? IS NULL OR device_id=?) ORDER BY device_id,revision',(did,did)):
                versions.setdefault(raw['device_id'],[]).append(dict(raw))
            devices=c.execute('SELECT * FROM registry_devices WHERE (? IS NULL OR device_id=?) ORDER BY device_id',(did,did)).fetchall()
            cutoffs={date:datetime.fromisoformat(date+'T23:59:59.999999').replace(tzinfo=tz).astimezone(timezone.utc).isoformat()
                     if tz and date<today else None for date in dates}
            # One transaction, one ordered history per request/order. Each cell
            # still applies its own cutoff, including the last closure of that day.
            audits={};activity=set();asset_activity=set()
            historical=[cutoff for cutoff in cutoffs.values() if cutoff]
            if historical:
                for row in c.execute("""SELECT seq,entity_id,at,after_json FROM audit WHERE at<=?
                        AND entity_id IN (SELECT id FROM requests UNION ALL SELECT id FROM work_orders)
                        ORDER BY seq""",(max(historical),)):
                    audits.setdefault(row['entity_id'],[]).append(decode(row))
                if not selected:
                    from .lifecycle import enabled as lifecycle_enabled
                    activity={r[0] for r in c.execute('SELECT DISTINCT device_id FROM department_events')}
                    if lifecycle_enabled(c):
                        activity.update(r[0] for r in c.execute('SELECT DISTINCT device_id FROM lifecycle_events'))
                    asset_activity={r[0] for r in c.execute('SELECT asset_id FROM requests UNION SELECT asset_id FROM work_orders') if r[0]}
            result=[];can_print='department_export' in actor['permissions'];sites=set()
            from .registry_schema import fingerprint
            from .lifecycle import LABELS,current
            for raw in devices:
                cells=[];data=None;visible=False;current_disposition=None
                previous=None;idle_state=None;printed=None
                month_events={} if not selected else None
                # Only an empty history can share a past group across days.
                idle=not selected and raw['device_id'] not in activity and raw['legacy_asset_id'] not in asset_activity
                for date in dates:
                    cutoff=cutoffs[date];future=bool(today and date>today)
                    version=next((v for v in reversed(versions.get(raw['device_id'],[])) if v['recorded_at']<=cutoff),None) if cutoff else raw
                    if not version:
                        cells.append({'date':date,'code':'','group':None,'label':'Chưa có hồ sơ tại thời điểm này','viewable':False,'as_of':cutoff});continue
                    if version is not previous:
                        previous=version
                        snapshot=json.loads(version['data_json'])
                        if cutoff and version['data_hash']!=fingerprint(snapshot):raise Error('Lịch sử thiết bị không khớp; cần đối soát',409)
                        in_scope=snapshot.get('using_department_id')==department_id and version['state']!='CANCELLED'
                        if actor['site'] and snapshot.get('site')!=actor['site']:in_scope=False
                        if in_scope:
                            try:scope_device(c,actor,snapshot)
                            except Error as exc:
                                if exc.status!=403:raise
                                in_scope=False
                    if not in_scope:
                        cells.append({'date':date,'code':'','group':None,'label':'Ngoài khoảng quản lý hoặc phạm vi được cấp','viewable':False,'as_of':cutoff});continue
                    device={'device_id':raw['device_id'],'legacy_asset_id':raw['legacy_asset_id'],'revision':version['revision'],'state':version['state'],'data':snapshot}
                    state=None
                    if tz and not future:
                        if cutoff and idle and idle_state is not None:
                            state=idle_state
                        else:
                            state=self.state(c,actor,device,cutoff,audit_history=audits,group_only=not selected,month_events=month_events)
                            if cutoff and idle:idle_state=state
                    if state and not cutoff:current_disposition=state['lifecycle']['disposition']
                    if future and current_disposition is None:current_disposition=current(c,raw['device_id'])['disposition']
                    disposition=state['lifecycle']['disposition'] if state else current_disposition
                    if disposition in ('PENDING','DISPOSED'):
                        cells.append({'date':date,'code':'','group':None,'label':LABELS[disposition],'viewable':False,'as_of':cutoff});continue
                    visible=True;data=snapshot;sites.add(snapshot.get('site') or 'Chưa xác nhận')
                    if can_print and printed is not version:
                        printed=version
                        try:scope_device(c,actor,snapshot,'department_export')
                        except Error as exc:
                            if exc.status!=403:raise
                            can_print=False
                    group=state['group'] if state else None if future else 'unknown'
                    cell={'date':date,'group':group,'code':codes.get(group,''),'label':self.GROUPS.get(group,'Chưa đến ngày theo dõi').replace(' hôm nay',''),'as_of':cutoff,'viewable':bool(tz and not future)}
                    if selected and state:
                        self.present_people(c,state,cutoff)
                        cell['detail']={**state,'data':snapshot,'device_id':raw['device_id'],'as_of':cutoff,'historical_read_only':True,'allowed_actions':[],'can_normal':False}
                    cells.append(cell)
                if visible:result.append({'device_id':raw['device_id'],'data':data,'cells':cells})
            if selected and (not result or not result[0]['cells'][0]['viewable']):raise Error('Không có ngày theo dõi được phép xem cho thiết bị này',404)
            if export and not can_print:raise Error('Ngoài phạm vi xuất Sổ tháng',403)
            response={'month':month,'dates':dates,'department':dict(department),'sites':sorted(sites),'rows':result,
                    'today':today,'timezone':policy['timezone'] if policy else None,'generated_at':instant.isoformat(timespec='seconds'),
                    'policy_blocked_reason':reason,'can_print':bool(result) and can_print,
                    'historical_read_only':True,'mode':'OPERATIONAL' if actor.get('operational') else 'KIỂM THỬ',
                    'legend':{codes[k]:v.replace(' hôm nay','') for k,v in self.GROUPS.items()},
                    'basis':'Ngày đã qua: trạng thái và khoa quản lý cuối ngày theo lịch sử đã ghi. Hôm nay: tại thời điểm xem. Ô trống: ngày chưa đến hoặc ngoài khoảng quản lý có hồ sơ.'}

        # Historical cells retain their recorded department; recheck the reader,
        # not the device's current department, before releasing the snapshot.
        with connect(self.r.db_path) as c:
            c.execute('BEGIN');current_actor=self.s.actor(c,actor_id)
            if (grants(c,actor_id)!=active or any(current_actor.get(key)!=actor.get(key)
                    for key in ('site','permissions','department_ids','roles'))):
                raise Error('Phạm vi quyền đã đổi; tải lại Sổ tháng',403)
        return response

    def _list_device_state(self,c,actor,device,as_of,snapshot,group_filter):
        """Reuse only empty histories with identical action inputs in this list snapshot."""
        did,asset=device['device_id'],device['legacy_asset_id']
        lifecycle=snapshot['lifecycle'].get(did,snapshot['default_lifecycle'])
        if (not actor.get('operational') or did in snapshot['department_events']
                or did in snapshot['request_devices'] or asset in snapshot['request_assets']
                or snapshot['work_orders'].get(asset) or lifecycle['operational_blocker']
                or (asset and not as_of and (asset not in snapshot['asset_states']
                    or snapshot['asset_states'][asset] in ('CACH_LY','DUNG_SU_DUNG')))):
            return self.state(c,actor,device,as_of,snapshot=snapshot,group_filter=group_filter)
        from .registry import _scope_key
        scope=_scope_key(device['data'])
        key=(scope,device['revision'],device['state'],bool(asset),as_of,group_filter)
        templates=snapshot.setdefault('empty_device_states',{})
        if key not in templates:
            state=self.state(c,actor,device,as_of,snapshot=snapshot,group_filter=group_filter)
            # Authorization can set the acting grant reference on the caller.
            set_reference=('allowed_actions' in state and
                           any(ok for ok,_ in snapshot.get('action_scope_checks',{}).get(scope,{}).values()))
            templates[key]=(state,set_reference,actor.get('authority_ref'))
        state,set_reference,reference=templates[key]
        if 'lifecycle' not in state:
            return dict(state)
        if set_reference:
            actor['authority_ref']=reference
        # Each row owns its mutable output, including empty lists and blocked reasons.
        out={k:(v.copy() if isinstance(v,list) else v) for k,v in state.items()}
        out['blocked_reasons']={action:[reason.copy() for reason in reasons]
                                for action,reasons in state['blocked_reasons'].items()}
        out['lifecycle']=lifecycle
        return out

    def _list(self,c,actor_id,filters,*,decoded_devices=None):
        self.read_guard(c);actor=self.s.actor(c,actor_id);rows=[]
        policy,policy_reason=self.read_policy(c)
        today=self.clock().astimezone(ZoneInfo(policy['timezone'])).date().isoformat() if policy else None
        as_of=datetime.fromisoformat(timestamp(filters['as_of'])).astimezone(timezone.utc).isoformat(timespec='seconds') if filters.get('as_of') else None
        if as_of and datetime.fromisoformat(as_of)>self.clock():raise Error('Không xem trạng thái tương lai')
        active=grants(c,actor_id)
        department_catalogs={r['id']:r['name'] for r in c.execute("SELECT id,name FROM catalog_records WHERE kind='department'")}
        departments=[{'id':did,'name':name} for did,name in department_catalogs.items() if any(g['department_id'] in ('*',did) and 'read' in g['permissions'] for g in active)]
        from .lifecycle import enabled as lifecycle_enabled,projections,project
        from .certification import enabled as certification_enabled
        # These projections belong only to this caller's BEGIN read snapshot.
        snapshot={'policy':(policy,policy_reason),'today':today,'action_grants':active,
            'lifecycle':projections(c,as_of) if lifecycle_enabled(c) else {},
            'certification_document_links':{} if decoded_devices is not None else None,
            'default_lifecycle':project({'revision':0,'technical':'UNKNOWN','disposition':'MANAGED'},None)}
        where=["state<>'CANCELLED'"];params=[]
        for key,field in (('site','site'),('department_id','using_department_id'),('location','device_location')):
            if filters.get(key):where.append("json_extract(data_json,'$."+field+"')=?");params.append(filters[key])
        # Ordered facts from this BEGIN only. Devices with any request binding
        # retain the full source/claim reconciliation and historical query path.
        snapshot['department_events']={}
        self._attach_request_claims(c,snapshot)
        for event in c.execute('SELECT * FROM department_events WHERE device_id IN (SELECT device_id FROM registry_devices WHERE '+' AND '.join(where)+') ORDER BY recorded_at,rowid',params):
            snapshot['department_events'].setdefault(event['device_id'],[]).append(decode(event))
        has_certification=certification_enabled(c)
        snapshot['has_certification']=has_certification
        if has_certification:
            from .inspection_migration import extensions_enabled
            snapshot['certification_groups']={}
            if extensions_enabled(c) and c.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='certification_group_assignments'").fetchone():
                sql='SELECT device_id,groups_json,ROW_NUMBER() OVER (PARTITION BY device_id ORDER BY revision DESC) AS rank FROM certification_group_assignments'+(' WHERE at<=?' if as_of else '')
                snapshot['certification_groups']={r['device_id']:json.loads(r['groups_json']) for r in c.execute('SELECT * FROM ('+sql+') WHERE rank=1',(as_of,) if as_of else ())}
            # Empty means no facts anywhere in this BEGIN; populated devices retain all source checks.
            snapshot['certification_devices']={r[0] for r in c.execute("SELECT device_id FROM certification_monitoring UNION SELECT device_id FROM certification_records UNION SELECT device_id FROM registry_links WHERE kind='KIEM_DINH'")}
        selected=({raw[0] for raw in c.execute('SELECT device_id FROM registry_devices WHERE '+' AND '.join(where),params)}
                  if params else None)
        decoder=getattr(c,'department_data_decoder',None)
        visible=[(raw,data) for raw,data in self.r._visible_records(c,actor,decoded_snapshot=decoded_devices,decoder=decoder)
                 if raw['state']!='CANCELLED' and snapshot['lifecycle'].get(raw['device_id'],snapshot['default_lifecycle'])['disposition']=='MANAGED']
        sites=sorted({str(data['site']) for _,data in visible if data.get('site') not in (None,'')})
        matched=sorted(((raw,data) for raw,data in visible
                        if raw['state'] is not None and (selected is None or raw['device_id'] in selected)
                        and self.matches(data,filters)),key=lambda item:item[0]['device_id'])
        self._attach_order_rows(c,snapshot,[(raw['device_id'],raw['legacy_asset_id']) for raw,_ in matched],as_of)
        for raw,data in matched:
            d=dict(raw);d.pop('data_json');d['data']=data;d['source']=json.loads(d.pop('source_json'))
            state=self._list_device_state(c,actor,d,as_of,snapshot,filters.get('group'))
            if filters.get('group') and filters['group']!=state['group']:continue
            if filters.get('enquiries')=='open' and not state['enquiry_count']:continue
            if has_certification:state.update(self.certification_state(c,actor,d['device_id'],as_of,snapshot=snapshot,device=d))
            source=state['events'][-1] if state['events'] else None
            rows.append({'device_id':d['device_id'],'record_state':d['state'],'pending_reconciliation':not bool(d['legacy_asset_id']),'using_department_name':department_catalogs.get(data.get('using_department_id')),'record_source':{k:source.get(k) for k in ('id','kind','occurred_at','recorded_at')} if source else None,'data':data,**{k:v for k,v in state.items() if k!='events'}})
        counts={key:sum(r['group']==key for r in rows) for key in self.GROUPS}
        incoming=[]
        for req in c.execute("SELECT * FROM requests WHERE asset_id IS NULL OR (? IS NOT NULL AND id IN (SELECT request_id FROM department_events WHERE kind='resolved' AND recorded_at>?)) ORDER BY rowid DESC",(as_of,as_of)):
            if as_of and req['created_at']>as_of:continue
            if req['status']=='VOIDED':
                from .preliminary import marker
                void=marker(c,req['id'])
                if not as_of or not void or void['recorded_at']<=as_of:continue
            claims=(self.request_devices(c,req['id'],as_of) if as_of
                    else snapshot['request_claims'].get(req['id'], set()))
            if len(claims)>1:continue
            linked=next(iter(claims),None)
            linked_data={}
            if linked:
                try:linked_data=self.r._device(c,actor,linked)['data']
                except Error:continue
            event=c.execute('SELECT department_id,payload_json FROM department_events WHERE request_id=? ORDER BY rowid LIMIT 1',(req['id'],)).fetchone()
            if not event:continue
            site=json.loads(event['payload_json']).get('site')
            try:authorize(c,actor,event['department_id'],site=site)
            except Error:continue
            if not self.matches(linked_data or {'using_department_id':event['department_id'],'site':site},filters,
                'problem' if policy else 'unknown',req['id']+' '+req['symptom']):continue
            incoming.append({**self.actions(c,actor,{'using_department_id':event['department_id'],'site':site},as_of=as_of,snapshot=snapshot),**dict(req),'asset_id':None,'status':'CHO_XAC_DINH' if as_of else req['status'],'department_id':event['department_id'],'site':site,'device_id':linked,'pending_reconciliation':True,'label':'Chờ đối soát liên kết tài sản' if linked else 'Chờ xác định thiết bị'})
        can_report_unidentified=bool(policy and not as_of and any('department_update' in g['permissions'] for g in active))
        result={'can_report_unidentified':can_report_unidentified,'mode':'OPERATIONAL' if actor.get('operational') else 'KIỂM THỬ','today':today,'as_of':as_of,'historical_read_only':bool(as_of),'timezone':policy['timezone'] if policy else None,'policy_ready':policy is not None,'policy_blocked_reason':policy_reason,'rows':rows,'counts':counts,'total':len(rows),'scoped_total':len(visible),'sites':sites,'departments':departments,'unidentified':incoming,'permissions':actor['permissions']}
        current_actor=self.s.actor(c,actor_id)
        if grants(c,actor_id)!=active:raise Error('Quyền đã đổi khi đọc danh sách; tải lại',403)
        self._read_scope(c,current_actor,result,decoded_devices=decoded_devices,
                         document_links=snapshot['certification_document_links'])
        return result

    def detail(self,actor_id,did,as_of=None):
        with connect(self.r.db_path) as c:
            c.execute('BEGIN')
            self.read_guard(c);actor=self.s.actor(c,actor_id);d=self.r._device(c,actor,did);observed=grants(c,actor_id)
            if as_of:
                as_of=datetime.fromisoformat(timestamp(as_of)).astimezone(timezone.utc).isoformat(timespec='seconds')
                if datetime.fromisoformat(as_of)>self.clock():raise Error('Không xem trạng thái tương lai')
            extra=self.certification_state(c,actor,did,as_of)
            state=self.state(c,actor,d,as_of)
            # Detailed eligibility is intentionally bounded to an opened dossier.
            from .preliminary import validate,SPECIAL_POLICY
            for req in state['requests']:
                if req['can_void_report']:
                    try:
                        if c.execute("SELECT 1 FROM registry_versions WHERE device_id=? AND state<>'DRAFT'",(did,)).fetchone():
                            raise Error('Hồ sơ đã từng chốt hoặc hủy; cần đối soát',409)
                        try:validate(c,did,req['id'])
                        except Error:
                            validate(c,did,req['id'],policy=SPECIAL_POLICY)
                            self.s.actor(c,actor_id,'asset_edit');scope_device(c,actor,d['data'],'asset_edit')
                            req['void_policy']=SPECIAL_POLICY
                    except Error as error:req['can_void_report']=False;req['void_blocked_reason']=str(error)
            self.present_people(c,state,as_of)
            if not as_of and 'files_read' in actor['permissions']:
                event_map={e['id']:e for e in state['events'] if e['kind'] in ('problem','fault_pending','supplement')}
                for row in c.execute("""SELECT DISTINCT reference_json FROM registry_links WHERE device_id=? AND kind='SUA_CHUA'
                        AND json_type(reference_json,'$.source_event_id')='text'""",(did,)):
                    ref=json.loads(row[0]);source=event_map.get(ref['source_event_id'])
                    if source and 'photos' not in source and source['department_id']==d['data']['using_department_id'] and source['payload'].get('site')==d['data']['site']:
                        source['photos']=[{'title':file['title'],'version_id':file['version']['id']} for file in self.s.event_files(c,actor,ref['context']) if file['active']]
            from .department_enquiries import detail as enquiry_detail
            result={'device_id':did,'data':d['data'],'record_state':d['state'],'historical_read_only':bool(as_of) or d['state']=='CANCELLED','as_of':as_of,**state,**extra,'device_revision':d['revision'],'enquiries':enquiry_detail(self,c,actor,d,state['events'],as_of),'notes_proposals':self.notes_proposals(c,actor,d,state['events'],as_of),'notes_proposal_allowed':self.notes_proposal_allowed(c,actor,d,as_of)}
        from .scoped_read import recheck,certificate_references
        recheck(self.r,actor,did,observed,certificate_references(extra.get('certification',{})))
        return result

    def notes_proposal_allowed(self,c,actor,device,as_of=None):
        if as_of or device['state']=='CANCELLED' or 'department_update' not in actor['permissions']:return False
        try:scope_device(c,actor,device['data'],'department_update');return True
        except Error:return False

    def notes_proposals(self,c,actor,device,events,as_of=None):
        applied={e['predecessor_id']:e for e in events if e['kind']=='notes_applied'}
        editable=False
        try:
            self.s.actor(c,actor['id'],'asset_edit');scope_device(c,actor,device['data'],'asset_edit');editable=True
        except Error:pass
        rows=[]
        for event in events:
            if event['kind']!='notes_proposal':continue
            p=event['payload'];current=notes_proposal_matches(device,event)
            rows.append({**event,'applied_event_id':applied.get(event['id'],{}).get('id'),
                'can_apply':bool(editable and current and event['id'] not in applied and not as_of and device['state']!='CANCELLED')})
        return rows

    def propose_notes(self,actor_id,payload):
        allowed={'device_id','expected_version','requested_changes','safety','request_key','operational_ack','simulation_ack'}
        if set(payload)-allowed:raise Error('Đề nghị ghi chú chỉ nhận nội dung ghi chú; thay đổi kỹ thuật dùng luồng tương ứng',422)
        changes=payload.get('requested_changes')
        if not isinstance(changes,dict) or set(changes)!={'notes'} or not isinstance(changes['notes'],str) or len(changes['notes'])>10000 or payload.get('safety') is not False:
            raise Error('Chỉ đề nghị sửa ghi chú, tối đa 10000 ký tự, không đánh dấu an toàn hoặc đổi dữ kiện kỹ thuật',422)
        def target(c,actor):
            self.read_guard(c);device=self.r._device(c,actor,payload.get('device_id'));self.r._require_active(device)
            scope_device(c,actor,device['data'],'department_update');return device
        def change(c,actor):
            device=target(c,actor)
            if payload.get('expected_version')!=self.state(c,actor,device)['version']:raise Error('Hồ sơ đã đổi; mở lại ghi chú hiện hành trước khi đề nghị',409)
            if changes['notes']==device['data'].get('notes'):raise Error('Ghi chú chưa thay đổi',422)
            return self.event(c,actor,device['device_id'],None,device['data'].get('using_department_id'),'notes_proposal',
                {'requested_changes':changes,'safety':False,'old_notes':device['data'].get('notes'),'site':device['data'].get('site'),
                 'device_revision':device['revision'],'use_permission_changed':False})
        # Administrative content only: do not run operational lifecycle or repair reconciliation.
        return self.r._write(actor_id,'department_update','NOTES_PROPOSAL',payload,change,lambda c,a:target(c,a))

    def event(self,c,actor,did,rid,department,kind,payload,occurred=None,predecessor=None,reason=None):
        eid=new_id('EV');recorded=now()
        c.execute('INSERT INTO department_events VALUES(?,?,?,?,?,?,?,?,?,?,?)',(eid,did,rid,department,actor['id'],kind,occurred,recorded,predecessor,reason,js(payload)))
        audit(c,actor['id'],'DEPARTMENT_'+kind.upper(),did or rid,None,{'event_id':eid,'device_id':did,'request_id':rid,'department_id':department,'occurred_at':occurred,'recorded_at':recorded,'predecessor_id':predecessor,**payload})
        photo_context=None
        if did and kind in ('problem','fault_pending','supplement'):
            seq=c.execute('SELECT MAX(seq) FROM audit').fetchone()[0]
            photo_context={'device_id':did,'request_id':rid,'wo_id':None,'stage':'report','event_seq':seq}
        if rid and kind in ('supplement','feedback'):
            from .fault_intake import reconsider
            reconsider(c,self.s,actor,rid,payload)
        if did and kind in ('problem','supplement','feedback','fault_pending','fault_classified','resolved'):
            from .fault_intake import preserve_hold
            asset=c.execute('SELECT legacy_asset_id FROM registry_devices WHERE device_id=?',(did,)).fetchone()
            if asset and asset[0]:preserve_hold(c,asset[0])
        if rid and kind in ('problem','unidentified','feedback','resolved'):
            from .assignment import route
            route(c,self.s,rid,actor['id'],department,resolved=kind=='resolved')
        return {'event_id':eid,'device_id':did,'request_id':rid,'recorded_at':recorded,**({'photo_context':photo_context} if photo_context else {})}

    def correction_source(self,c,actor,did,predecessor):
        from .registry_schema import fingerprint
        seen=set()
        while True:
            old=c.execute('SELECT * FROM department_events WHERE id=?',(predecessor,)).fetchone()
            if not old or old['device_id']!=did:raise Error('Không tìm thấy ghi nhận gốc',404)
            if old['kind'] not in ('normal','correction'):raise Error('Chỉ đính chính quan sát; phiếu xử lý dùng quy trình đính chính chung',409)
            if old['id'] in seen:raise Error('Chuỗi đính chính không hợp lệ; cần đối soát',409)
            seen.add(old['id'])
            event=c.execute("SELECT seq FROM audit WHERE entity_id=? AND action=? AND json_extract(after_json,'$.event_id')=?",(did,'DEPARTMENT_'+old['kind'].upper(),old['id'])).fetchone()
            if not event:raise Error('Thiếu lịch sử ghi nhận gốc; cần đối soát',409)
            revisions={r['revision']:r['seq'] for r in c.execute("SELECT seq,json_extract(after_json,'$.revision') AS revision FROM audit WHERE entity_id=? AND action IN ('REGISTRY_SAVE','REGISTRY_CONFIRM')",('REG-'+did,))}
            before=[];uncertain=[]
            for version in c.execute('SELECT * FROM registry_versions WHERE device_id=? ORDER BY revision',(did,)):
                seq=revisions.get(version['revision'])
                if seq is not None:
                    if seq<event['seq'] and version['recorded_at']<=old['recorded_at']:before.append(version)
                elif version['recorded_at']<old['recorded_at']:before.append(version)
                elif version['recorded_at']==old['recorded_at']:uncertain.append(version)
            candidates=([before[-1]] if before else [])+[v for v in uncertain if not before or v['revision']>before[-1]['revision']]
            scopes=set()
            for version in candidates:
                data=json.loads(version['data_json'])
                if fingerprint(data)!=version['data_hash']:raise Error('Lịch sử thiết bị không khớp; cần đối soát',409)
                if data.get('using_department_id')==old['department_id']:scopes.add((data['using_department_id'],data.get('site')))
            # Imported versions can lack audit sequence; never guess between scopes in one second.
            if len(scopes)!=1:raise Error('Chưa xác định được phạm vi ghi nhận gốc; cần đối soát',409)
            department,site=scopes.pop()
            if department!=old['department_id'] or not site:raise Error('Phạm vi ghi nhận gốc không khớp; cần đối soát',409)
            authorize(c,actor,department,'department_update',site)
            if old['kind']=='normal':return
            predecessor=old['predecessor_id']

    def mutate(self,actor_id,action,payload):
        if action=='notes_proposal':return self.propose_notes(actor_id,payload)
        if action=='enquiry_update':
            from .department_enquiries import mutate
            return mutate(self,actor_id,payload)
        if action in ('classify_fault','inspection_result','inspection_receipt','inspection_decision','inspection_reopen','repair_report'):
            from .fault_actions import mutate
            return mutate(self,actor_id,action,payload)
        if action not in ('normal','report','supplement','feedback','correct','custody','resolve','void_report'):raise Error('Thao tác khoa không hợp lệ')
        permission='department_receive' if action=='custody' else 'department_resolve' if action=='resolve' else 'department_update'
        def target(c,actor):
            self.guard(c)
            from .preliminary import requested_policy,SPECIAL_POLICY
            special=action=='void_report' and requested_policy(payload)==SPECIAL_POLICY
            did=payload.get('device_id')
            if did:
                d=self.r._device(c,actor,did);self.r._require_active(d);scope_device(c,actor,d['data'],permission)
                if action=='correct':self.correction_source(c,actor,did,payload.get('predecessor_id'))
                if special:
                    self.s.actor(c,actor_id,'asset_edit');scope_device(c,actor,d['data'],'asset_edit')
                rid=payload.get('request_id')
                if rid:
                    req=c.execute('SELECT * FROM requests WHERE id=?',(rid,)).fetchone()
                    claims=self.request_devices(c,rid)
                    if not req or len(claims)>1 or (claims and claims!={did}) or (req['asset_id'] and req['asset_id']!=d['legacy_asset_id']):raise Error('Phiếu không thuộc thiết bị',409)
                    if action!='resolve' and rid not in {r['id'] for r in self.device_requests(c,d)}:raise Error('Phiếu không thuộc thiết bị',409)
                    if action=='resolve':
                        original=c.execute("SELECT department_id,payload_json FROM department_events WHERE request_id=? AND kind IN ('problem','feedback','unidentified') ORDER BY rowid LIMIT 1",(rid,)).fetchone()
                        if not original:raise Error('Mất hồ sơ báo máy',409)
                        authorize(c,actor,original['department_id'],permission,json.loads(original['payload_json']).get('site'))
                return d,d['data'].get('using_department_id')
            from .auth import operational
            if operational(c):required(payload,'site')
            department=payload.get('department_id');identifier(department,'department_id');authorize(c,actor,department,permission,payload.get('site'));return None,department
        def change(c,actor):
            d,dep=target(c,actor);policy=self.guard(c)
            if d and payload.get('expected_version')!=self.state(c,actor,d)['version'] and not (action=='report' and payload.get('intake')=='fault' and payload.get('category','problem')=='problem' and payload.get('source_department_id')==dep and payload.get('source_site')==d['data'].get('site') and payload.get('device_revision')==d['revision']):raise Error('Máy vừa thay đổi; tải lại. Nội dung chưa gửi được giữ.',409)
            rid=payload.get('request_id')
            req=decode(c.execute('SELECT * FROM requests WHERE id=?',(rid,)).fetchone()) if rid else None
            if rid:
                if not req or not d:raise Error('Cần chọn đúng thiết bị của phiếu',409)
                claims=self.request_devices(c,rid)
                if len(claims)>1 or (claims and claims!={d['device_id']}):raise Error('Phiếu không thuộc thiết bị',409)
                if action!='resolve' and rid not in {r['id'] for r in self.device_requests(c,d)}:raise Error('Phiếu không thuộc thiết bị',409)
                if req['status']=='VOIDED':raise Error('Phiếu đã hủy hiệu lực; chỉ xem lịch sử',409)
            if action=='void_report':
                from .preliminary import requested_policy,SPECIAL_POLICY,validate,void_payload
                from .db import verify_audit
                if not d or not rid or d['state']!='DRAFT' or d['legacy_asset_id']:
                    raise Error('Chỉ hủy báo nhầm sơ bộ của hồ sơ nháp chưa chốt',409)
                if c.execute("SELECT 1 FROM registry_versions WHERE device_id=? AND state<>'DRAFT'",(d['device_id'],)).fetchone():
                    raise Error('Hồ sơ đã từng chốt hoặc hủy; cần đối soát',409)
                if payload.get('confirmed') is not True or not isinstance(payload.get('reason'),str) or not payload['reason'].strip() or len(payload['reason'])>2000:
                    raise Error('Cần xác nhận báo nhầm và ghi lý do tối đa 2000 ký tự')
                if type(payload.get('expected_revision')) is not int or payload['expected_revision']!=req['revision']:
                    raise Error('Phiếu đã đổi; tải lại trước khi hủy hiệu lực',409)
                selected=requested_policy(payload)
                if selected==SPECIAL_POLICY and (payload.get('confirmed_entire_safety_report') is not True
                        or not isinstance(payload.get('authorization_ref'),str) or not payload['authorization_ref'].strip() or len(payload['authorization_ref'])>2000):
                    raise Error('Cần xác nhận toàn bộ phiếu, kể cả dấu an toàn, được nhập nhầm và ghi căn cứ xác nhận')
                before,origin,assignment=validate(c,d['device_id'],rid,policy=selected)
                if origin['department_id']!=dep or origin['payload'].get('site')!=d['data'].get('site'):
                    raise Error('Phạm vi phiếu không khớp hồ sơ; cần đối soát',409)
                try:verify_audit(c)
                except ValueError:raise Error('Lịch sử kiểm toán không toàn vẹn; cần đối soát',409)
                changed=c.execute("UPDATE requests SET status='VOIDED',revision=revision+1 WHERE id=? AND status='CHO_XAC_DINH' AND revision=?",(rid,req['revision']))
                if changed.rowcount!=1:raise Error('Phiếu đã đổi; tải lại',409)
                return self.event(c,actor,d['device_id'],rid,dep,'request_voided',
                    void_payload(before,assignment,payload['reason'],selected,payload.get('authorization_ref')),
                    predecessor=origin['id'],reason=payload['reason'])
            if action=='normal':
                if not d or not self.state(c,actor,d)['can_normal']:raise Error('Máy có vấn đề hoặc hạn chế; chưa ghi nhận bình thường',409)
                observed=timestamp(payload['occurred_at']) if payload.get('occurred_at') else self.clock().isoformat()
                if datetime.fromisoformat(observed)>self.clock():raise Error('Không ghi nhận ở tương lai')
                return self.event(c,actor,d['device_id'],None,dep,'normal',{'result':'normal','effective':True},observed)
            if action=='correct':
                old=decode(c.execute('SELECT * FROM department_events WHERE id=?',(payload.get('predecessor_id'),)).fetchone())
                if not old or not d or old['device_id']!=d['device_id']:raise Error('Không tìm thấy ghi nhận gốc',404)
                required(payload,'reason')
                if old['kind'] not in ('normal','correction'):raise Error('Chỉ đính chính quan sát; phiếu xử lý dùng quy trình đính chính chung',409)
                if any(e['predecessor_id']==old['id'] and e['payload'].get('effective') for e in self.state(c,actor,d)['events']):raise Error('Bản gốc đã có đính chính hiệu lực; chọn bản hiện hành',409)
                observed=timestamp(payload['occurred_at']) if payload.get('occurred_at') else old['occurred_at']
                if observed and datetime.fromisoformat(observed)>self.clock():raise Error('Không đính chính ở tương lai')
                result=payload.get('result','void')
                if result not in ('normal','void'):raise Error('Kết quả đính chính không hợp lệ')
                # New observations follow the agreed direct workflow; old events
                # and their pending/effective flags remain immutable.
                effective=True
                return self.event(c,actor,d['device_id'],None,dep,'correction',{'result':result,'effective':effective,'pending_approval':not effective},observed,old['id'],payload['reason'])
            if action=='custody':
                if not d or not req:raise Error('Cần chọn đúng phiếu của máy')
                required(payload,'description')
                return self.event(c,actor,d['device_id'],rid,dep,'custody',{'description':payload['description'],'use_permission_changed':False},self.clock().isoformat())
            if action=='resolve':
                if not d or not req or req['asset_id'] is not None:raise Error('Chỉ liên kết phiếu chưa xác định máy')
                if not d['legacy_asset_id']:raise Error('Hồ sơ thiết bị chưa sẵn sàng; phiếu chờ đối soát liên kết tài sản',409)
                original=c.execute("SELECT department_id,payload_json FROM department_events WHERE request_id=? AND kind IN ('problem','feedback','unidentified') ORDER BY rowid LIMIT 1",(rid,)).fetchone()
                if not original:raise Error('Mất hồ sơ báo máy',409)
                authorize(c,actor,original['department_id'],permission,json.loads(original['payload_json']).get('site'));required(payload,'reason')
                c.execute("UPDATE requests SET asset_id=?,status='MOI_BAO',revision=revision+1 WHERE id=?",(d['legacy_asset_id'],rid))
                if not c.execute("SELECT 1 FROM repair_forms WHERE id=?",(rid,)).fetchone():
                    scope=json.loads(original['payload_json']).get('composition_scope_snapshot')
                    self.form(c,actor,d,rid,req['symptom'],req['occurred_at'],req['impact'],scope)
                c.execute("UPDATE assets SET sim_state=CASE WHEN sim_state='CACH_LY' THEN sim_state ELSE 'DUNG_SU_DUNG' END,revision=revision+1 WHERE id=?",(d['legacy_asset_id'],))
                return self.event(c,actor,d['device_id'],rid,dep,'resolved',{'reason':payload['reason'],'source_department_id':original[0]})
            required(payload,'description')
            observed=timestamp(payload['occurred_at']) if payload.get('occurred_at') else None
            if observed and datetime.fromisoformat(observed)>self.clock():raise Error('Thời điểm sự việc không được ở tương lai')
            if action in ('supplement','feedback'):
                if not d or not req:raise Error('Cần chọn phiếu để liên kết')
                if action=='feedback' and payload.get('feedback_kind')=='question' and not payload.get('safety'):
                    return self.event(c,actor,d['device_id'],rid,dep,'status_question',{'description':payload['description'],'site':d['data']['site']},observed)
                if req['status']=='DONG':
                    if action=='supplement':raise Error('Phiếu đã đóng; phản hồi tạo yêu cầu liên kết',409)
                    from .fault_intake import route_report
                    diverted=route_report(self,c,actor,d,dep,{'description':payload['description'],'related_request_id':rid,'safety':payload.get('safety') is True,'requires_specialized':payload.get('safety') is True},observed)
                    if diverted:return diverted
                    newrid=self.request(c,actor,d,dep,payload['description'],observed)
                    return self.event(c,actor,d['device_id'],newrid,dep,'feedback',{'description':payload['description'],'related_request_id':rid,'safety':payload.get('safety') is True,'requires_specialized':payload.get('safety') is True,'approval_model':DIRECT_OBSERVATION_MODEL,'site':d['data'].get('site')},observed)
                return self.event(c,actor,d['device_id'],rid,dep,action,{'description':payload['description'],'safety':payload.get('safety') is True,'requires_specialized':payload.get('safety') is True,'site':d['data'].get('site')},observed)
            category=payload.get('category','problem')
            if category not in self.CATEGORIES:raise Error('Loại yêu cầu chưa hỗ trợ')
            safety=payload.get('safety') is True or category=='safety'
            from .department_enquiries import CATEGORIES,create
            if category in CATEGORIES and not safety:
                if not d:raise Error('Chọn đúng thiết bị trước khi gửi đề nghị',422)
                return create(self,c,actor,d,{**payload,'safety':False})
            if payload.get('intake')=='fault':
                from .fault_actions import receive
                return receive(self,c,actor,d,dep,payload,observed)
            if d and any(r['status'] not in ('DONG','VOIDED') for r in self.state(c,actor,d)['requests']) and (actor.get('operational') and d['legacy_asset_id'] or payload.get('mode')!='different'):
                if actor.get('operational') and d['legacy_asset_id']:
                    from .fault_intake import route_report
                    return route_report(self,c,actor,d,dep,{'description':payload['description'],'category':category,'safety':safety,'requires_specialized':safety},observed)
                raise Error('Chọn Bổ sung phiếu hoặc Báo việc khác',409)
            newrid=self.request(c,actor,d,dep,payload['description'],observed)
            return self.event(c,actor,d['device_id'] if d else None,newrid,dep,'problem' if d else 'unidentified',{'description':payload['description'],'category':category,'safety':safety,'required_policy_unconfirmed':category!='problem','workflow_model':'department-requests-v2','requires_specialized':safety,'site':d['data'].get('site') if d else payload.get('site'),'approval_model':DIRECT_OBSERVATION_MODEL},observed)
        administrative=action=='report' and payload.get('category') in ('support','schedule','master_change','replacement','special_check') and payload.get('safety') is not True
        return self.r._write(actor_id,permission,'DEPARTMENT_ENQUIRY' if administrative else 'DEPARTMENT_'+action,payload,change,lambda c,a:target(c,a))

    def form(self,c,actor,d,rid,symptom,occurred,impact=None,scope=None):
        work={'symptom':symptom,'impact':'Chưa xác nhận','occurred_at':occurred,'department_report':True,'device_snapshot':{'device_id':d['device_id'],'revision':d['revision'],'data':d['data'],'state':d['state'],'verified':False},'actor_snapshot':{k:actor[k] for k in ('id','name','role','roles','site','authority_ref')},'source_mapping':{'dictionary':'v1.3','original_F01_F02_templates_available':False}}
        from .fault_intake import hold_provenance
        work.update(hold_provenance(c,d['legacy_asset_id'],rid))
        work['impact']=impact or work['impact']
        work['composition_scope_snapshot']=scope
        audit(c,actor['id'],'F01_BAO_HONG',rid,None,{'asset_id':d['legacy_asset_id'],**work})
        seq=c.execute('SELECT MAX(seq) FROM audit').fetchone()[0]
        c.execute('INSERT INTO repair_forms VALUES(?,?,?,?,?,?,?,?,?,?,?)',(rid,rid,None,'report',None,actor['id'],now(),js(work),seq,None,None))

    def request(self,c,actor,d,dep,description,occurred,*,reporter_id=None,impact=None,scope=None):
        rid=new_id('REQ')
        c.execute('INSERT INTO requests(id,asset_id,status,reporter_id,unit_label,symptom,impact,occurred_at,created_at) VALUES(?,?,?,?,?,?,?,?,?)',(rid,d['legacy_asset_id'] if d else None,'MOI_BAO' if d and d['legacy_asset_id'] else 'CHO_XAC_DINH',reporter_id or actor['id'],dep,description,impact or 'Chưa xác nhận',occurred,now()))
        if d and d['legacy_asset_id']:
            self.form(c,actor,d,rid,description,occurred,impact,scope)
            c.execute("UPDATE assets SET sim_state=CASE WHEN sim_state='CACH_LY' THEN sim_state ELSE 'DUNG_SU_DUNG' END,revision=revision+1 WHERE id=?",(d['legacy_asset_id'],))
        return rid

    def batch(self,actor_id,payload):
        items=payload.get('items')
        if not isinstance(items,list) or not 1<=len(items)<=200:raise Error('Chọn tường minh 1–200 máy')
        ids=[x.get('device_id') for x in items if isinstance(x,dict)]
        if len(ids)!=len(items) or len(set(ids))!=len(ids):raise Error('Nhóm chọn có máy trùng hoặc không hợp lệ')
        identifier(payload.get('request_key'),'request_key')
        from .registry_schema import fingerprint
        digest=fingerprint(['DEPARTMENT_BATCH',payload])
        with connect(self.r.db_path) as c:
            from .auth import check_write
            c.execute('BEGIN IMMEDIATE');self.guard(c);check_write(c,payload);actor=self.s.actor(c,actor_id,'department_update')
            for did in ids:
                device=self.r._device(c,actor,did)
                self.r._require_active(device)
                from .lifecycle import check_operation
                check_operation(c,did,'DEPARTMENT_BATCH')
                scope_device(c,actor,device['data'],'department_update')
            old=c.execute('SELECT * FROM mutation_receipts WHERE actor_id=? AND request_key=?',(actor_id,payload['request_key'])).fetchone()
            if old:
                for did in ids:scope_device(c,actor,self.r._device(c,actor,did)['data'],'department_update')
                if old['request_hash']!=digest:raise Error('Mã nhóm đã dùng cho nội dung khác',409)
                saved=json.loads(old['result_json'])
                if not saved.get('pending'):return saved
            else:c.execute('INSERT INTO mutation_receipts VALUES(?,?,?,?,?)',(actor_id,payload['request_key'],digest,js({'pending':True}),now()))
        results=[]
        for item in items:
            try:
                # Key includes a digest of the stable ID, not position: partial retry is stable.
                import hashlib
                key=item.get('request_key') or payload['request_key']+':'+hashlib.sha256(item['device_id'].encode()).hexdigest()[:16]
                value=self.mutate(actor_id,'normal',{**item,'operational_ack':payload.get('operational_ack'),'simulation_ack':payload.get('simulation_ack'),'request_key':key})
                results.append({'device_id':item['device_id'],'ok':True,**value})
            except Error as exc:results.append({'device_id':item['device_id'],'ok':False,'error':str(exc),'status':exc.status})
        result={'results':results}
        with connect(self.r.db_path) as c:
            c.execute('BEGIN IMMEDIATE');self.s.actor(c,actor_id,'department_update')
            c.execute('UPDATE mutation_receipts SET result_json=? WHERE actor_id=? AND request_key=?',(js(result),actor_id,payload['request_key']))
        return result

    def _export_scope(self,c,actor,result):
        export_grants=[g for g in grants(c,actor['id']) if 'department_export' in g['permissions']]
        result['departments']=[dep for dep in result['departments'] if any(g['department_id'] in ('*',dep['id']) for g in export_grants)]
        scope_devices(c,actor,(raw['data'] for raw in result['rows']),'department_export')
        for req in result['unidentified']:authorize(c,actor,req['department_id'],'department_export',req['site'])

    def export(self,actor_id,filters,format='json'):
        if format not in ('json','xlsx'):raise Error('Định dạng xuất không hợp lệ')
        with connect(self.r.db_path) as c:
            c.execute('BEGIN')
            self.read_guard(c);actor=self.s.actor(c,actor_id,'department_export')
            result=self._list(c,actor_id,filters or {})
            self._export_scope(c,actor,result)
        if format=='xlsx':
            from .department_excel import workbook
            payload=workbook(result)
        else:payload=js(result).encode('utf8')
        # Serialization holds no DB lock; fresh projection rechecks authority and every exported source.
        with connect(self.r.db_path) as c:
            c.execute('BEGIN')
            self.read_guard(c);actor=self.s.actor(c,actor_id,'department_export')
            current=self._list(c,actor_id,filters or {})
            self._export_scope(c,actor,current)
            if current!=result:raise Error('Hồ sơ hoặc nguồn đã đổi khi xuất; tải lại',409)
        return payload



def notes_proposal_matches(device,event):
    p=event.get('payload') or {}
    return bool(event.get('kind')=='notes_proposal' and event.get('request_id') is None and event.get('device_id')==device['device_id']
        and event.get('department_id')==device['data'].get('using_department_id') and p.get('site')==device['data'].get('site')
        and 'old_notes' in p and p['old_notes']==device['data'].get('notes') and p.get('safety') is False
        and isinstance(p.get('requested_changes'),dict) and set(p['requested_changes'])=={'notes'} and isinstance(p['requested_changes']['notes'],str))


def notes_proposal_for_apply(c,device,payload):
    proposal_id=payload.get('notes_proposal_id')
    if proposal_id is None:return None
    identifier(proposal_id,'notes_proposal_id')
    row=c.execute("SELECT * FROM department_events WHERE id=? AND kind='notes_proposal'",(proposal_id,)).fetchone()
    event=decode(row) if row else None
    if not event or not device or not notes_proposal_matches(device,event):raise Error('Đề nghị ghi chú không còn khớp đúng thiết bị/khoa/cơ sở/ghi chú gốc; cần đối chiếu lại',409)
    if c.execute("SELECT 1 FROM department_events WHERE kind='notes_applied' AND predecessor_id=?",(proposal_id,)).fetchone():raise Error('Đề nghị ghi chú đã được áp dụng',409)
    if payload.get('data')!=event['payload']['requested_changes']:raise Error('Chỉ áp dụng đúng ghi chú đã đề nghị; không kèm sửa dữ kiện khác',422)
    return event
