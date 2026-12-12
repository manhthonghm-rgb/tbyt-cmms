"""One intake decision for department reports, support escalations and repair requests."""

import json

from .db import audit
from .service import Error, decode, required


def pending(c, device_id=None):
    # Resolve the set once, not once per report. A missing predecessor must never
    # hide unrelated pending reports (SQL NOT IN with NULL).
    return [decode(row) for row in c.execute("""
        SELECT e.* FROM department_events e WHERE e.kind='fault_pending'
        AND (? IS NULL OR e.device_id=?)
        AND (e.id IS NULL OR e.id NOT IN (
            SELECT predecessor_id FROM department_events
            WHERE kind='fault_classified' AND predecessor_id IS NOT NULL))
        ORDER BY e.rowid""", (device_id, device_id))]


def unresolved_safety(c, asset):
    if not c.execute("SELECT 1 FROM sqlite_master WHERE name='department_events'").fetchone():
        return False
    return bool(c.execute("""
        SELECT 1 FROM department_events e JOIN registry_devices d ON d.device_id=e.device_id
        WHERE d.legacy_asset_id=? AND e.kind='fault_pending'
        AND json_extract(e.payload_json,'$.safety')=1 AND NOT EXISTS
        (SELECT 1 FROM department_events done WHERE done.kind='fault_classified' AND done.predecessor_id=e.id)
        LIMIT 1""", (asset,)).fetchone())


def hold_provenance(c,asset_id,current_request=None):
    if not asset_id:
        return {}
    state=c.execute('SELECT sim_state FROM assets WHERE id=?',(asset_id,)).fetchone()[0]
    result={'asset_state_before_report':state}
    if state=='DUNG_SU_DUNG':
        rows=c.execute("""SELECT r.id,json_extract(f.payload_json,'$.asset_state_before_report') prior,
            json_extract(f.payload_json,'$.hold_from_requests') inherited FROM requests r
            LEFT JOIN repair_forms f ON f.id=r.id AND f.stage='report'
            WHERE r.asset_id=? AND r.id<>COALESCE(?,'') AND r.status NOT IN ('DONG','VOIDED')""",(asset_id,current_request)).fetchall()
        if rows and all(r['prior'] in ('CHUA_DANH_GIA','DUOC_SU_DUNG','SAN_SANG_MO_PHONG') or r['inherited'] for r in rows):
            result['hold_from_requests']=[r['id'] for r in rows]
    return result


def route_report(dept,c,actor,device,department,info,occurred=None,*,target=None,new=False):
    """Called inside the caller's write transaction. None means create the first/new REQ."""
    if not device:
        return None
    did=device['device_id']
    open_ids={r['id'] for r in dept.device_requests(c,device) if r['status'] not in ('VOIDED','DONG')}
    info={**info,'site':device['data'].get('site')}
    if target:
        if target not in open_ids:
            raise Error('Phiếu đã đổi hoặc không thuộc máy. Mở lại hồ sơ để bổ sung.',409)
        return dept.event(c,actor,did,target,department,'supplement',info,occurred)
    if not open_ids or new:
        return None
    return dept.event(c,actor,did,None,department,'fault_pending',
                      {**info,'candidate_request_ids':sorted(open_ids)},occurred)


def pending_for_request(c,asset,rid):
    if not c.execute("SELECT 1 FROM sqlite_master WHERE name='department_events'").fetchone():
        return False
    device=c.execute("SELECT device_id FROM registry_devices WHERE legacy_asset_id=?",(asset,)).fetchone()
    if not device:return False
    return any(rid in row['payload'].get('candidate_request_ids',[rid]) for row in pending(c,device[0]))


def classify(dept,c,actor,device,department,payload):
    from .department import authorize
    row=next((r for r in pending(c,device['device_id']) if r['id']==payload.get('event_id')),None)
    if not row:
        raise Error('Lượt báo đã phân loại hoặc không còn trong hàng chờ.',409)
    info=row['payload']
    authorize(c,actor,row['department_id'],'assign',info.get('site'))
    required(payload,'reason')
    rid=payload.get('target_request_id')
    if not rid and payload.get('separate') is not True:
        raise Error('Chọn phiếu cùng sự việc hoặc xác nhận sự cố riêng.',422)
    details={**info,'source_event_id':row['id'],'source_received_at':row['recorded_at'],'original_reporter_id':row['actor_id']}
    if rid and payload.get('separate') is True:
        raise Error('Chọn một phương án phân loại.',422)
    if rid:
        target=next((r for r in dept.device_requests(c,device) if r['id']==rid),None)
        if target and target['status']=='DONG':
            # Legacy queues have no candidate snapshot. Verify the original report and
            # closure bracket the source event in the immutable device history.
            source_seq=c.execute("SELECT seq FROM audit WHERE entity_id=? AND json_extract(after_json,'$.event_id')=?",(device['device_id'],row['id'])).fetchone()
            form=c.execute("SELECT event_seq,payload_json FROM repair_forms WHERE id=? AND stage='report'",(rid,)).fetchone()
            close_seq=c.execute("""SELECT max(seq) FROM audit WHERE json_extract(after_json,'$.status')='DONG'
                AND (entity_id=? OR entity_id IN (SELECT id FROM work_orders WHERE request_id=?))""",(rid,rid)).fetchone()[0]
            origin=json.loads(form['payload_json']).get('device_snapshot',{}).get('data',{}) if form else {}
            prior_state=c.execute("""SELECT json_extract(after_json,'$.status') FROM audit
                WHERE seq<? AND (entity_id=? OR entity_id IN (SELECT id FROM work_orders WHERE request_id=?))
                AND json_extract(after_json,'$.status') IS NOT NULL ORDER BY seq DESC LIMIT 1""",(source_seq[0],rid,rid)).fetchone() if source_seq else None
            if (info.get('safety') or info.get('requires_specialized') or not source_seq or not form or not close_seq
                    or (prior_state and prior_state[0] in ('DONG','VOIDED'))
                    or not form['event_seq']<source_seq[0]<close_seq or rid not in info.get('candidate_request_ids',[rid])
                    or (origin.get('using_department_id'),origin.get('site'))!=(row['department_id'],info.get('site'))):
                raise Error('Phiếu đã đóng. Cần chuyển lượt báo sang phiếu đang xử lý hoặc lập phiếu để kiểm tra hiện tại.',409)
            details['historical_link']=True
        else:
            route_report(dept,c,actor,device,department,details,row['occurred_at'],target=rid)
    else:
        rid=dept.request(c,actor,device,department,info['description'],row['occurred_at'],
                         reporter_id=row['actor_id'],impact=info.get('impact'),scope=info.get('composition_scope_snapshot'))
        dept.event(c,actor,device['device_id'],rid,department,'problem',details,row['occurred_at'])
    return dept.event(c,actor,device['device_id'],rid,department,'fault_classified',details,
                      predecessor=row['id'],reason=payload['reason'])


def reconsider(c,service,actor,rid,info):
    """A new technical/safety fact cannot be covered by an older receipt."""
    from .repair_workflow import Workflow
    wo=c.execute("SELECT * FROM work_orders WHERE request_id=? AND status<>'DONG'",(rid,)).fetchone()
    if not wo:return
    if wo['status'] in ('CHO_XAC_NHAN_KET_QUA','CHO_QUYET_DINH_KIEM_TRA'):
        status='DA_GIAO'
    elif info.get('requires_specialized') and wo['status'] in ('CHO_DUYET','CHO_BAN_GIAO','CHO_HO_SO'):
        flow=Workflow(service)
        flow.invalidate(c,decode(wo),actor,'Có dấu hiệu an toàn mới, cần đánh giá lại')
        status='CHO_BAN_GIAO' if flow.two_party(c,decode(wo)) else 'CHO_KIEM_TRA'
    else:return
    c.execute('UPDATE work_orders SET status=?,revision=revision+1 WHERE id=?',(status,wo['id']))
    audit(c,actor['id'],'REVIEW_NEW_FAULT',wo['id'],{'status':wo['status']},{'status':status,'request_id':rid})


def other_fault_hold(c,asset_id,exclude=None):
    return c.execute("""
        SELECT 1 FROM requests r
        WHERE r.asset_id=? AND r.id<>COALESCE(?,'') AND r.status NOT IN ('DONG','VOIDED')
        AND (json_extract(r.triage_json,'$.risk')='CAO' OR EXISTS (
            SELECT 1 FROM department_events e WHERE e.request_id=r.id
            AND e.kind IN ('problem','unidentified','supplement','feedback','fault_classified')
            AND json_extract(e.payload_json,'$.safety')=1))
        LIMIT 1""",(asset_id,exclude)).fetchone() is not None


def preserve_hold(c,asset_id):
    """Restore the strongest remaining fault restriction after a single workflow changes."""
    if not c.execute("SELECT 1 FROM sqlite_master WHERE name='department_events'").fetchone():return
    requests=c.execute("SELECT 1 FROM requests WHERE asset_id=? AND status NOT IN ('DONG','VOIDED') LIMIT 1",(asset_id,)).fetchone()
    if other_fault_hold(c,asset_id) or unresolved_safety(c,asset_id):
        c.execute("UPDATE assets SET sim_state='CACH_LY' WHERE id=?",(asset_id,))
    elif requests:
        c.execute("UPDATE assets SET sim_state='DUNG_SU_DUNG' WHERE id=? AND sim_state IN ('DUOC_SU_DUNG','SAN_SANG_MO_PHONG')",(asset_id,))
