"""Department/repair actions sharing the registry's atomic, scoped write receipts."""
from datetime import datetime

from .db import audit, connect
from .department import scope_device
from .fault_intake import classify, pending, pending_for_request, preserve_hold, route_report, unresolved_safety
from .service import Error, decode, required, timestamp


def decision_blocker(c,service,device,approval):
    """Recheck the current source of authority without changing past decisions."""
    from .repair_workflow import Workflow
    info=approval['payload']
    try:
        Workflow(service).policy_guard(c,'release')
        signer=service.actor(c,approval['actor_id'],'release')
        scope_device(c,signer,device,'release')
        if (signer.get('authority_ref')!=info.get('authority_ref') or
                (approval['department_id'],info.get('site'))!=(device['using_department_id'],device['site'])):
            return 'Cần đối soát thẩm quyền quyết định sử dụng theo khoa và cơ sở hiện tại'
    except Error:
        return 'Quyền quyết định sử dụng đã thay đổi, cần đối soát'
    return None


def receive(dept,c,actor,device,department,payload,observed):
    description=payload.get('description')
    if not isinstance(description,str) or not description.strip() or len(description)>10000:
        raise Error('Cần mô tả hiện tượng, tối đa 10000 ký tự.',422)
    safety=payload.get('safety') is True or payload.get('category')=='safety'
    info={'description':description.strip(),'safety':safety,'requires_specialized':safety,
          'site':device['data'].get('site') if device else payload.get('site'),
          'category':'safety' if payload.get('category')=='safety' else 'problem',
          'impact':payload.get('impact') or 'Chưa xác nhận','workflow_model':'department-requests-v2'}
    from .composition import operation
    scope=None
    if device and payload.get('operation_scope') is not None:
        scope=operation(device['data'],payload['operation_scope'],device['revision'])
    if scope:info['composition_scope_snapshot']=scope
    routed=route_report(dept,c,actor,device,department,info,observed,target=payload.get('target_request_id'))
    if routed:return routed
    rid=dept.request(c,actor,device,department,info['description'],observed,impact=info['impact'],scope=scope)
    return dept.event(c,actor,device['device_id'] if device else None,rid,department,
                      'problem' if device else 'unidentified',info,observed)


def inspection(dept,c,actor,d,action,p):
    from .assignment import can_work
    from .repair_workflow import Workflow, department_specialized_required
    from .lifecycle import operational_blocker
    from .composition import current_scope
    from .db import verify_audit
    import json
    wf=Workflow(dept.s)
    wo=dept.s.wo(c,actor,p.get('wo_id'))
    req=decode(c.execute('SELECT * FROM requests WHERE id=?',(wo['request_id'],)).fetchone())
    if wo['asset_id']!=d['legacy_asset_id'] or (req['status']!='DANG_XU_LY' and not (action=='inspection_reopen' and req['status']=='DONG')):
        raise Error('Phiếu không thuộc máy hoặc đã đổi trạng thái.',409)
    if type(p.get('revision')) is not int or p['revision']!=wo['revision']:raise Error('Lệnh đã đổi, tải lại.',409)
    wid,rid=wo['id'],req['id']
    prior=c.execute("SELECT * FROM department_events WHERE request_id=? AND kind='inspection_result' ORDER BY rowid DESC LIMIT 1",(rid,)).fetchone()
    source=decode(prior) if prior else None
    wf.policy_guard(c,'finish')
    if action=='inspection_reopen':
        receipt=c.execute("SELECT * FROM department_events WHERE request_id=? AND kind='inspection_receipt' ORDER BY rowid DESC LIMIT 1",(rid,)).fetchone()
        dept.s.asset(c,actor,wo['asset_id'],True,'assign')
        eligible=any(w['id']==wid and w.get('inspection_reopen_available') for w in dept.state(c,actor,d)['orders'])
        if not eligible or not source or not receipt or decode(receipt)['payload'].get('result_id')!=source['id']:
            raise Error('Chỉ đối soát phiếu kiểm tra cũ đã đóng khi máy còn hạn chế và chưa có phiếu đang xử lý.',409)
        required(p,'description')
        from .department import authorize
        authorize(c,actor,source['department_id'],'assign',source['payload'].get('site'))
        c.execute("UPDATE assets SET sim_state='DUNG_SU_DUNG',revision=revision+1 WHERE id=? AND sim_state IN ('DUOC_SU_DUNG','SAN_SANG_MO_PHONG')",(wo['asset_id'],))
        c.execute("UPDATE requests SET status='DANG_XU_LY',revision=revision+1 WHERE id=?",(rid,))
        audit(c,actor['id'],'REOPEN_INSPECTION',rid,{'status':'DONG'},{'status':'DANG_XU_LY','reason':p['description']})
        info={'description':p['description'],'wo_id':wid,'prior_result_id':source['id']}
        status,kind='DA_GIAO','inspection_reopen'
    elif action=='inspection_decision':
        receipt=c.execute("SELECT * FROM department_events WHERE request_id=? AND kind='inspection_receipt' ORDER BY rowid DESC LIMIT 1",(rid,)).fetchone()
        if (not receipt or not source or source['payload'].get('outcome')!='NO_REPAIR' or wo.get('started_at') or wo.get('repair_revision')
                or wo['status']!='CHO_QUYET_DINH_KIEM_TRA'):
            raise Error('Chưa đủ kết quả kiểm tra và xác nhận của khoa.',409)
        receipt=decode(receipt)
        if not receipt['payload'].get('accepted') or receipt['payload']['result_id']!=source['id'] or receipt['id']!=p.get('receipt_id'):
            raise Error('Căn cứ quyết định đã thay đổi.',409)
        wf.policy_guard(c,'release')
        dept.s.asset(c,actor,wo['asset_id'],True,'release')
        authority=actor.get('authority_ref')
        if not authority or not wf.independent(c,actor['id'],wf.participants(c,wo)|{source['actor_id']}):
            raise Error('Cần người có thẩm quyền tại khoa/cơ sở, độc lập với người kiểm tra kỹ thuật.',403)
        if (source['department_id'],source['payload'].get('site'))!=(d['data']['using_department_id'],d['data']['site']):
            raise Error('Khoa hoặc cơ sở đã thay đổi, cần đối soát.',409)
        required(p,'description')
        decision=p.get('decision')
        if decision not in ('allow','return'):raise Error('Chọn cho phép sử dụng hoặc trả kỹ thuật.',422)
        info={'wo_id':wid,'description':p['description'],'decision':decision,'authority_ref':authority,'receipt_id':receipt['id'],'result_id':source['id']}
        status,kind=('DONG' if decision=='allow' else 'DA_GIAO'),'inspection_decision'
    elif action=='inspection_result':
        if wo['assigned_to']!=actor['id'] and not can_work(c,dept.s,actor['id'],rid):
            raise Error('Chỉ kỹ thuật viên đã nhận việc được ghi kết quả.',403)
        wf.specialist_actor(c,actor['id'],wo)
        if wo['status'] not in ('DA_GIAO','CHO_THEO_DOI') or wo.get('started_at') or wo['repair_revision']:
            raise Error('Chỉ ghi kết quả kiểm tra trước khi bắt đầu sửa.',409)
        required(p,'description')
        outcome=p.get('outcome')
        if outcome not in ('NO_REPAIR','FOLLOW_UP','REPAIR'):raise Error('Chọn kết quả kiểm tra.',422)
        info={'description':p['description'],'outcome':outcome,'wo_id':wid,'owner_id':actor['id']}
        if outcome=='FOLLOW_UP':
            required(p,'next_at');info['next_at']=timestamp(p['next_at'],True)
            if datetime.fromisoformat(info['next_at'])<=dept.clock():raise Error('Chọn mốc kiểm tra tiếp theo trong tương lai.',422)
        kind='inspection_result'
        status={'NO_REPAIR':'CHO_XAC_NHAN_KET_QUA','FOLLOW_UP':'CHO_THEO_DOI','REPAIR':'DA_GIAO'}[outcome]
    else:
        if wo['status']!='CHO_XAC_NHAN_KET_QUA' or not source or source['id']!=p.get('result_id'):
            raise Error('Kết quả kiểm tra đã thay đổi.',409)
        if not wf.independent(c,actor['id'],wf.participants(c,wo)|{source['actor_id']}):raise Error('Khoa và kỹ thuật phải là hai người khác nhau.',403)
        if source['department_id']!=d['data']['using_department_id'] or source['payload'].get('site')!=d['data']['site']:
            raise Error('Khoa/cơ sở đã đổi, cần đối soát trách nhiệm.',409)
        required(p,'description')
        if type(p.get('accepted')) is not bool:raise Error('Chọn xác nhận hoặc trả lại.',422)
        info={'description':p['description'],'accepted':p['accepted'],'wo_id':wid,'result_id':source['id']}
        other=c.execute("SELECT 1 FROM requests WHERE asset_id=? AND id<>? AND status NOT IN ('DONG','VOIDED')",(wo['asset_id'],rid)).fetchone()
        status=('DONG' if other else 'CHO_QUYET_DINH_KIEM_TRA') if p['accepted'] else 'DA_GIAO'
        kind='inspection_receipt'
    if status in ('DONG','CHO_QUYET_DINH_KIEM_TRA') and pending_for_request(c,wo['asset_id'],rid):
        raise Error('Còn lượt báo chờ phân loại liên quan đến phiếu này.',409)
    if status in ('DONG','CHO_XAC_NHAN_KET_QUA','CHO_QUYET_DINH_KIEM_TRA'):
        if (req.get('triage') or {}).get('risk')!='THAP' or not wf.two_party(c,wo) or not wf.two_party_available(c):
            raise Error('Chỉ kết thúc không cần sửa với hồ sơ nguy cơ thấp đã phân loại hai bên.',409)
        if department_specialized_required(c,rid) or operational_blocker(c,d['device_id']):
            raise Error('Còn yêu cầu an toàn hoặc hạn chế cần người có thẩm quyền xử lý.',409)
        from .composition import request_scope
        if not current_scope(d['data'],request_scope(c,rid)):
            raise Error('Cần đối soát phạm vi kỹ thuật.',409)
        sim=c.execute('SELECT sim_state FROM assets WHERE id=?',(wo['asset_id'],)).fetchone()[0]
        from .fault_intake import other_fault_hold
        if sim=='CACH_LY' and not (other_fault_hold(c,wo['asset_id'],rid) or unresolved_safety(c,wo['asset_id'])):raise Error('Máy còn cách ly; cần đối soát trước khi kết thúc.',409)
        if status=='DONG':
            verify_audit(c)
            if action=='inspection_decision':
                original=c.execute("SELECT payload_json FROM repair_forms WHERE id=? AND stage='report'",(rid,)).fetchone()
                baseline=json.loads(original[0]) if original else {}
                before=baseline.get('asset_state_before_report')
                if before is None and p.get('prior_hold_verified') is not True:
                    raise Error('Hồ sơ cũ thiếu hiện trạng trước báo. Cần đối soát nguồn hạn chế và xác nhận căn cứ.',409)
                if before is None:info['prior_hold_verified']=True
                inherited=before=='DUNG_SU_DUNG' and bool(baseline.get('hold_from_requests'))
                state=dept.state(c,actor,d)
                if (sim!='DUNG_SU_DUNG' or (before not in (None,'CHUA_DANH_GIA','DUOC_SU_DUNG','SAN_SANG_MO_PHONG') and not inherited)
                        or any(r['id']!=rid and r['status'] not in ('DONG','VOIDED') for r in state['requests'])
                        or any(w['id']!=wid and w['status']!='DONG' for w in state['orders'])
                        or pending(c,d['device_id']) or any(r.get('source')!='assets.sim_state' for r in state['restrictions'])
                        or wo.get('requirements')):
                    raise Error('Còn hạn chế sử dụng độc lập. Trả kỹ thuật để đối soát căn cứ.',409)
                sim='DUOC_SU_DUNG' if actor.get('operational') else 'SAN_SANG_MO_PHONG'
                c.execute('UPDATE assets SET sim_state=?,revision=revision+1 WHERE id=?',(sim,wo['asset_id']))
            info['asset_state_at_close']=sim
    info['site']=d['data']['site']
    result=dept.event(c,actor,d['device_id'],rid,d['data']['using_department_id'],kind,info)
    c.execute('UPDATE work_orders SET status=?,revision=revision+1 WHERE id=?',(status,wid))
    audit(c,actor['id'],kind.upper(),wid,{'status':wo['status']},{'status':status,'event_id':result['event_id'],**({'asset_state_at_close':sim} if status=='DONG' else {})})
    if status=='DONG':
        c.execute("UPDATE requests SET status='DONG',revision=revision+1 WHERE id=?",(rid,))
        audit(c,actor['id'],'CLOSE_INSPECTION',rid,{'status':req['status']},{'status':'DONG','outcome':'NO_REPAIR'})
    preserve_hold(c,wo['asset_id'])
    return {**result,'status':status}


def mutate(dept,actor_id,action,p):
    permission={'repair_report':'report','classify_fault':'assign','inspection_result':'finish','inspection_receipt':'department_receive','inspection_reopen':'assign','inspection_decision':'release'}[action]
    def target(c,actor):
        dept.guard(c)
        d=dept.r._device(c,actor,p.get('device_id'));dept.r._require_active(d)
        scope_device(c,actor,d['data'],permission)
        if action=='repair_report' and d['legacy_asset_id']:
            dept.s.asset(c,actor,d['legacy_asset_id'],True,'report')
        return d
    def change(c,actor):
        d=target(c,actor);dep=d['data']['using_department_id']
        if action=='classify_fault':return classify(dept,c,actor,d,dep,p)
        if action=='repair_report':
            if (p.get('source_department_id'),p.get('source_site'),p.get('device_revision'))!=(dep,d['data']['site'],d['revision']):
                raise Error('Thông tin thiết bị đã thay đổi, mở lại hồ sơ.',409)
            observed=timestamp(p['occurred_at']) if p.get('occurred_at') else None
            if observed and datetime.fromisoformat(observed)>dept.clock():raise Error('Không báo thời điểm tương lai.')
            return receive(dept,c,actor,d,dep,p,observed)
        return inspection(dept,c,actor,d,action,p)
    return dept.r._write(actor_id,permission,'FAULT_'+action,p,change,lambda c,a:target(c,a))


def queue(dept,actor_id):
    from .department import grants
    with connect(dept.r.db_path) as c:
        c.execute('BEGIN');dept.read_guard(c);actor=dept.s.actor(c,actor_id);before=grants(c,actor_id)
        rows=[];devices={};sources=set()
        for e in pending(c):
            try:
                # _device checks current site/department. The original event may
                # have a different scope, so validate that pair independently.
                did=e['device_id']
                if did not in devices:devices[did]=dept.r._device(c,actor,did)
                device=devices[did]
                source=(e['department_id'],e['payload'].get('site'))
                if source not in sources:
                    scope_device(c,actor,{'using_department_id':source[0],'site':source[1]})
                    sources.add(source)
            except Error as err:
                if err.status in (403,404):continue
                raise
            rows.append({'id':e['id'],'device_id':e['device_id'],'name':device['data']['device_name'],
                         'description':e['payload']['description'],'recorded_at':e['recorded_at'],'safety':e['payload'].get('safety')})
    with connect(dept.r.db_path) as c:
        c.execute('BEGIN');current=dept.s.actor(c,actor_id)
        if current['site']!=actor['site'] or grants(c,actor_id)!=before:raise Error('Quyền đã đổi.',403)
        for did in dict.fromkeys(row['device_id'] for row in rows):
            dept.r._device(c,current,did)
        if grants(c,actor_id)!=before:raise Error('Quyền đã đổi.',403)
    return {'rows':rows}
