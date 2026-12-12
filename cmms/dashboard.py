"""Read-only overview. Counts and bounded drilldowns share the exact same sets."""
from collections import Counter, defaultdict
from datetime import datetime, timezone, date, timedelta
import json
import re

from .db import connect, js
from .service import Error
from .department import Department, grants, scope_devices, authorize
from .maintenance import Maintenance
from .certification import Certification
from .inspection_migration import extensions_enabled
from .lifecycle import projections, LABELS, enabled as lifecycle_enabled


QUEUE = {'CHO_XAC_DINH':'Chờ xác định / đối soát', 'MOI_BAO':'Chờ tiếp nhận',
         'DA_TIEP_NHAN':'Đã tiếp nhận', 'DA_GIAO':'Đã giao việc', 'DANG_XU_LY':'Đang xử lý',
         'DANG_SUA':'Đang xử lý', 'CHO':'Đang chờ', 'CHO_KIEM_TRA':'Chờ kiểm tra',
         'CHO_THEO_DOI':'Chờ kiểm tra lại', 'CHO_XAC_NHAN_KET_QUA':'Chờ khoa nhận kết quả kiểm tra',
         'CHO_QUYET_DINH_KIEM_TRA':'Chờ quyết định sử dụng sau kiểm tra',
         'CHO_DUYET':'Chờ quyết định riêng', 'CHO_BAN_GIAO':'Chờ khoa nhận máy',
         'CHO_HO_SO':'Chờ hoàn thiện hồ sơ'}
DEFINITIONS = {
    'dossiers':('Hồ sơ đang theo dõi','hồ sơ','Hồ sơ chưa hủy nháp trong phạm vi; gồm nháp và đã chốt, không phải số máy kiểm kê.'),
    'requests':('Phiếu sự cố chưa kết thúc','phiếu','Mỗi phiếu sự cố một lần, gồm phiếu sơ bộ được phép xem; loại đã đóng và đã hủy. Đề nghị hỗ trợ theo dõi riêng, không tính là máy hỏng.'),
    'pm_overdue':('Bảo dưỡng quá hạn','lần thực hiện','Lần chưa hoàn thành có lịch xác nhận và đã qua hạn hoàn thành; không gồm kỳ tiếp theo.'),
    'cert_expired':('Kiểm định quá hạn','thiết bị','Mỗi thiết bị một lần nếu có ít nhất một phạm vi kiểm định quá hạn; không suy từ thiếu hồ sơ.')}


class Dashboard:
    def __init__(self, registry, clock=None, *, inspection_groups_enabled=True):
        self.r=registry
        self.clock=clock or (lambda:datetime.now(timezone.utc))
        self.inspection_groups_enabled=inspection_groups_enabled

    @staticmethod
    def _number(filters,key,default,maximum):
        value=str(filters.get(key,default))
        if not re.fullmatch(r'[0-9]{1,8}',value) or int(value)>maximum:
            raise Error('Bộ lọc Tổng quan không hợp lệ',400)
        return int(value)

    def read(self, actor_id, filters=None, *, export=False):
        filters=filters or {}
        window=self._number(filters,'days',30,90)
        if window not in (7,30,90):raise Error('Chọn cửa sổ 7, 30 hoặc 90 ngày',400)
        offset=self._number(filters,'offset',0,10000000)
        view=filters.get('view','')
        if view and view not in (*DEFINITIONS,'pm_upcoming','cert_upcoming','cert_unknown') and not (
                view.startswith('queue:') and view[6:] in QUEUE or
                view.startswith('lifecycle:') and view[10:] in LABELS):
            raise Error('Danh sách Tổng quan không hợp lệ',400)
        instant=self.clock().astimezone(timezone.utc)
        clock=lambda:instant
        with connect(self.r.db_path) as c:
            c.execute('PRAGMA query_only=ON');c.execute('BEGIN')
            actor=self.r.cmms.actor(c,actor_id);observed=grants(c,actor_id)
            visible=self.r._visible_records(c,actor)
            active={row['device_id']:{**dict(row),'data':data} for row,data in visible if row['state']!='CANCELLED'}
            all_scope={row['device_id']:(data.get('site'),data.get('using_department_id')) for row,data in visible}
            catalogs={r['id']:r['name'] for r in c.execute("SELECT id,name FROM catalog_records WHERE kind='department'")}
            scopes={(js(d['data'].get('site')),js(d['data'].get('using_department_id'))) for d in active.values()}
            event_scopes=[]
            request_scopes={}
            def matches(data):
                return (not filters.get('site') or data.get('site')==filters['site']) and (
                    not filters.get('department_id') or (data.get('using_department_id') or '__MISSING__')==filters['department_id'])
            selected={k:d for k,d in active.items() if matches(d['data'])}
            device_rows={}
            def device_row(did):
                if did in device_rows:return device_rows[did]
                d=selected[did];data=d['data']
                row={'device_id':did,'asset_id':d['legacy_asset_id'],'name':data.get('device_name') or 'Chưa ghi tên thiết bị',
                        'code':data.get('asset_code'),'site':data.get('site'),
                        'department':catalogs.get(data.get('using_department_id')) or data.get('source_using_department') or 'Chưa liên kết khoa'}
                device_rows[did]=row
                return row
            collections={k:[] for k in (*DEFINITIONS,'pm_upcoming','cert_upcoming','cert_unknown')}
            if view == 'dossiers':
                collections[view] = [
                    {**device_row(did), 'kind': 'registry',
                     'status': 'Đã chốt hồ sơ' if d['state'] in ('CONFIRMED', 'CONFIRMED_SIM') else 'Nháp · chưa chốt'}
                    for did, d in selected.items()
                ]
            lifecycle=projections(c,device_ids=selected) if lifecycle_enabled(c) else {}
            categories = {did: lifecycle.get(did, {}).get('category', 'UNKNOWN') for did in selected}
            life_counts = Counter(categories.values())
            if view.startswith('lifecycle:'):
                category = view.removeprefix('lifecycle:')
                collections[view] = [
                    {**device_row(did), 'kind': 'registry', 'status': LABELS[category]}
                    for did, value in categories.items() if value == category
                ]
            # Resolve immutable bindings once; do not infer device identity from names or serials.
            bindings=defaultdict(set);first={};followups={}
            has_events=c.execute("SELECT 1 FROM sqlite_master WHERE name='department_events'").fetchone()
            if has_events:
                # Only open requests can contribute to this snapshot. Retain
                # event order and every potential binding for those requests.
                for event in c.execute("""
                    SELECT request_id, device_id, department_id, payload_json, kind
                    FROM department_events
                    WHERE request_id IN (SELECT id FROM requests WHERE status NOT IN ('DONG', 'VOIDED'))
                    ORDER BY rowid
                """):
                    rid=event['request_id']
                    if rid not in first or event['kind']=='inspection_result':
                        payload=json.loads(event['payload_json'])
                        if rid not in first:
                            first[rid]=(event['department_id'],payload.get('site'))
                        if event['kind']=='inspection_result':
                            # A newer inspection supersedes the previous appointment.
                            followups[rid]=payload.get('next_at') if payload.get('outcome')=='FOLLOW_UP' else None
                    if event['device_id'] and event['kind'] in ('problem','feedback','resolved'):bindings[rid].add(event['device_id'])
            bridge={d['legacy_asset_id']:did for did,d in active.items() if d['legacy_asset_id']}
            for row in c.execute("SELECT r.id,r.asset_id,r.status,r.created_at,r.symptom,w.status wo_status,w.wait_json FROM requests r LEFT JOIN work_orders w ON w.request_id=r.id WHERE r.status NOT IN ('DONG','VOIDED') ORDER BY r.created_at,r.id"):
                source=None
                if not row['asset_id']:
                    if row['id'] not in first:continue
                    dep,site=first[row['id']]
                    if actor['site'] and actor['site']!=site:continue
                    try:authorize(c,actor,dep,site=site)
                    except Error:continue
                    # Never choose one of contradictory claims by set iteration order.
                    claims=bindings[row['id']]
                    if len(claims)>1:
                        if claims & active.keys():raise Error('Liên kết phiếu và thiết bị mâu thuẫn; cần đối soát',409)
                        continue
                    source={'site':site,'using_department_id':dep}
                did=bridge.get(row['asset_id']) if row['asset_id'] else next(iter(bindings[row['id']]),None)
                if row['asset_id'] and not did:continue
                if did and did not in active:continue
                if did and (len(bindings[row['id']])>1 or bindings[row['id']] and did not in bindings[row['id']]):
                    raise Error('Liên kết phiếu và thiết bị mâu thuẫn; cần đối soát',409)
                if source is not None:
                    event_scopes.append(source)
                    if export:request_scopes[row['id']]=source
                    scopes.add((js(site),js(dep)))
                    if not matches(source):continue
                if did and did not in selected:continue
                item=device_row(did) if did else {'name':'Chưa xác định thiết bị','site':site,'department':catalogs.get(dep,'Chưa liên kết khoa'),'device_id':None,'asset_id':None,'code':None}
                status=row['wo_status'] or row['status']
                followup_at=followups.get(row['id']) if status=='CHO_THEO_DOI' else None
                if status=='CHO' and row['wait_json']:
                    followup_at=json.loads(row['wait_json']).get('next_at')
                collections['requests'].append({**item,'kind':'repair' if row['asset_id'] else 'department','request_id':row['id'],
                    'status':QUEUE.get(status,status),'stage':status,'created_at':row['created_at'],
                    'description':row['symptom'][:240],'followup_at':followup_at})
            queue_counts = Counter(r['stage'] for r in collections['requests'])
            if view.startswith('queue:'):
                stage = view.removeprefix('queue:')
                collections[view] = [r for r in collections['requests'] if r['stage'] == stage]
            modules={}
            department=Department(self.r,clock);policy,_=department.read_policy(c)
            today=department.day(c) if policy else None
            end=(date.fromisoformat(today)+timedelta(days=window)).isoformat() if today else None
            pm=Maintenance(self.r,clock)
            try:
                pm.guard(c)
                if not today:raise Error('Chưa xác định ngày nghiệp vụ để tính thời hạn',409)
                modules['maintenance']={'available':True}
            except Error:
                modules['maintenance']={'available':False,'reason':'Chưa đủ cấu hình hoặc căn cứ để tính hạn bảo dưỡng.'}
            if modules['maintenance']['available']:
                rows=pm.heads(c,device_ids=selected)
                by_device=defaultdict(list)
                for r in rows:by_device[r['device_id']].append(r)
                meters={did:{'HOURS':None,'CYCLES':None} for did in by_device}
                for reading in c.execute('''SELECT r.* FROM maintenance_readings r
                    WHERE r.device_id IN (SELECT value FROM json_each(?))
                    AND NOT EXISTS(SELECT 1 FROM maintenance_readings n WHERE n.device_id=r.device_id AND n.kind=r.kind AND n.revision>r.revision)''',(js(list(meters)),)):
                    meters[reading['device_id']][reading['kind']]=dict(reading)
                fulfilled={r['payload'].get('follows_record_id') for r in rows if r['payload']['status']=='COMPLETED'}
                for r in rows:
                    p=r['payload'];did=r['device_id']
                    state,_=pm.evaluated(c,r,by_device[did],snapshot={'today':today,'meters':meters[did],'fulfilled':fulfilled})
                    item={**device_row(did),'kind':'maintenance','record_id':r['record_id'],'status':'Quá hạn hoàn thành',
                          'description':(p.get('planned_work') or 'Bảo trì, bảo dưỡng')[:240],'due_on':p.get('due_on')}
                    if state['completion']['state']=='overdue':collections['pm_overdue'].append(item)
                    if p.get('due_on') and today<=p['due_on']<=end and state['completion']['state'] in ('due','soon','later'):
                        collections['pm_upcoming'].append({**item,'status':'Hạn hoàn thành','deadline_type':'completion'})
                    for n in state['next']:
                        if n['dimension']=='date' and n['state'] in ('due','soon','later') and today<=n['target']<=end:
                            collections['pm_upcoming'].append({**item,'due_on':n['target'],'status':'Kỳ tiếp theo','deadline_type':'next'})
            cert=Certification(self.r,clock)
            try:
                cert_policy=cert.guard(c)
                if not today:raise Error('Chưa xác định ngày nghiệp vụ để tính thời hạn',409)
                modules['certification']={'available':True}
            except Error:
                modules['certification']={'available':False,'reason':'Chưa đủ cấu hình hoặc căn cứ để tính hạn kiểm định.'}
            groups_available=(modules['certification']['available'] and self.inspection_groups_enabled and extensions_enabled(c) and
                bool(c.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='certification_group_assignments'").fetchone()))
            if modules['certification']['available']:
                facts={r[0] for r in c.execute("SELECT device_id FROM certification_monitoring UNION SELECT device_id FROM certification_records UNION SELECT device_id FROM registry_links WHERE kind='KIEM_DINH'")}
                grouped=set()
                if groups_available:
                    assignments=c.execute('SELECT device_id,groups_json FROM (SELECT device_id,groups_json,ROW_NUMBER() OVER (PARTITION BY device_id ORDER BY revision DESC) AS rank FROM certification_group_assignments) WHERE rank=1')
                    grouped={r['device_id'] for r in assignments if json.loads(r['groups_json'])}
                for did in (facts | grouped) & selected.keys():
                    state=cert.state(c,actor,did,snapshot={'device':selected[did],'policy':cert_policy,'today':today,'lifecycle':lifecycle.get(did),'operational':bool(actor.get('operational')),'empty_facts':did not in facts},include_documents=False)
                    if did in grouped and state['label']=='unknown':
                        collections['cert_unknown'].append({**device_row(did),'kind':'certification','status':cert.LABELS['unknown']})
                    expired=[s for s in state['scopes'] if s['label']=='expired']
                    if expired:collections['cert_expired'].append({**device_row(did),'kind':'certification','status':'Có phạm vi quá hạn',
                        'description':', '.join(str(s['scope'] or 'Chưa rõ phạm vi') for s in expired),
                        'due_on':min(s['current']['payload']['expires_on'] for s in expired)})
                    for s in state['scopes']:
                        if s['label'] in ('today','soon','valid') and s['complete']:
                            due=s['current']['payload']['expires_on']
                            if today<=due<=end:collections['cert_upcoming'].append({**device_row(did),'kind':'certification','status':'Hết hạn chứng nhận','scope':s['scope'],'description':s['scope'] or 'Chưa rõ phạm vi','due_on':due})
            for key in ('pm_overdue','cert_expired','pm_upcoming','cert_upcoming'):
                collections[key].sort(key=lambda x:(x.get('due_on') or '9999',x.get('record_id') or x['device_id']))
            collections['cert_unknown'].sort(key=lambda x:(str(x['name']),str(x.get('code') or ''),x['device_id']))
            unavailable={'pm_overdue':not modules['maintenance']['available'],'pm_upcoming':not modules['maintenance']['available'],
                         'cert_expired':not modules['certification']['available'],'cert_upcoming':not modules['certification']['available'],
                         'cert_unknown':not groups_available}
            totals = {key: len(collections[key]) for key in DEFINITIONS}
            totals['dossiers'] = len(selected)
            cards = [
                {'key': key, 'label': label, 'unit': unit, 'definition': definition,
                 'value': None if unavailable.get(key) else totals[key]}
                for key, (label, unit, definition) in DEFINITIONS.items()
            ]
            detail=collections.get(view,[])
            result={'generated_at':instant.isoformat(),'today':today,'timezone':policy.get('timezone') if policy else None,
                'filters':{k:filters.get(k,'') for k in ('site','department_id')},'days':window,'cards':cards,'modules':modules,
                'cert_unknown':{'available':groups_available,'total':len(collections['cert_unknown']) if groups_available else None,
                    'reason':None if groups_available else 'Chưa đủ dữ liệu hoặc chưa kích hoạt nhóm kiểm định.'},
                'options':{'sites':sorted({json.loads(s) for s,d in scopes if isinstance(json.loads(s),str)}),
                           'departments':[{'id':d,'name':catalogs.get(d,'Chưa liên kết khoa') if d else 'Chưa liên kết khoa'} for d in sorted({json.loads(d) for s,d in scopes},key=lambda x:str(x))]},
                'queue':{'total':len(collections['requests']),'rows':collections['requests'][:6],
                         'groups':[{'key':'queue:'+k,'label':v,'count':queue_counts[k]} for k,v in QUEUE.items() if queue_counts[k]]},
                'upcoming':{k:{'total':None if unavailable[k] else len(collections[k]),'rows':collections[k][:5]} for k in ('pm_upcoming','cert_upcoming')},
                'lifecycle':[{'key':'lifecycle:'+key,'label':label,'count':life_counts[key]} for key,label in LABELS.items()],
                'detail':{'view':view,'total':None if unavailable.get(view) else len(detail),'rows':detail if export else detail[offset:offset+50],'offset':offset,'limit':50}}
            from .department_enquiries import queue as support_queue
            support=support_queue(self.r,c,actor,filters)
            result['support_requests']={'total':len(support),'rows':support[:6]}
            if export:
                result['export_scopes']=([request_scopes[row['request_id']] for row in detail if row.get('request_id') in request_scopes]
                                         +[selected[row['device_id']]['data'] for row in detail if row.get('device_id')])
        self._recheck(actor_id,observed,all_scope,event_scopes)
        return result

    def _recheck(self,actor_id,observed,all_scope,event_scopes,raw_snapshot=None):
        # Fresh connection observes committed revocations and device transfers.
        with connect(self.r.db_path) as c:
            actor=self.r.cmms.actor(c,actor_id)
            if grants(c,actor_id)!=observed:raise Error('Quyền đã đổi; tải lại Tổng quan',403)
            scope_devices(c,actor,event_scopes)
            ids=list(all_scope);checked={}
            for start in range(0,len(ids),500):
                chunk=ids[start:start+500]
                rows=c.execute('SELECT device_id,data_json FROM registry_devices WHERE device_id IN ('+','.join('?' for _ in chunk)+')',chunk).fetchall()
                if len(rows)!=len(chunk):raise Error('Phạm vi hồ sơ đã đổi; tải lại Tổng quan',403)
                current={}
                for row in rows:
                    device_id=row['device_id'];raw=row['data_json']
                    if raw_snapshot is not None and raw_snapshot.get(device_id)==raw:
                        pair=all_scope[device_id]
                        data={'site':pair[0],'using_department_id':pair[1]}
                    else:
                        data=json.loads(raw);pair=(data.get('site'),data.get('using_department_id'))
                    if pair!=all_scope[device_id]:raise Error('Phạm vi hồ sơ đã đổi; tải lại Tổng quan',403)
                    current[js(pair)]=data
                    checked[row['device_id']]=(row['data_json'],pair)
                scope_devices(c,actor,current.values())
            # One SELECT observes every scope at one SQLite read point. A device
            # checked in an early batch must not move while later batches run.
            facts=c.execute("""SELECT device_id,data_json
                FROM registry_devices WHERE device_id IN (SELECT value FROM json_each(?))""",(js(ids),)).fetchall()
            live={}
            for row in facts:
                raw,pair=checked[row['device_id']]
                # Match the decoder used for authorization, including duplicate
                # or escaped keys; reuse only when the full raw text is unchanged.
                if row['data_json']!=raw:
                    data=json.loads(row['data_json']);pair=(data.get('site'),data.get('using_department_id'))
                live[row['device_id']]=pair
            if live!=all_scope:raise Error('Phạm vi hồ sơ đã đổi; tải lại Tổng quan',403)
            # A grant checked in an earlier batch may have been revoked while
            # later batches were inspected. Revalidate the account and the full
            # grant set immediately before releasing the snapshot.
            self.r.cmms.actor(c,actor_id)
            if grants(c,actor_id)!=observed:raise Error('Quyền đã đổi; tải lại Tổng quan',403)
