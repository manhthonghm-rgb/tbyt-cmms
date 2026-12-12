"""The four-stage repair rules. Uses Registry transactions and existing storage."""
import gzip
import hashlib
import json
from datetime import datetime,timezone

from .db import audit, connect, js, now, verify_audit
from .repair_schema import enabled
from .service import CHECKLIST, Error, decode, identifier, new_id, required, timestamp

from .service import ACTION_LABELS as LABELS, ACTION_STATES as STATES
STATES={**STATES,'finish':[*STATES['finish'],'CHO_KIEM_TRA'],'plan':[*STATES['plan'],'CHO_BAN_GIAO']}

def department_specialized_required(conn,request_id):
    if not conn.execute("SELECT 1 FROM sqlite_master WHERE name='department_events'").fetchone():return False
    return bool(conn.execute("SELECT 1 FROM department_events WHERE request_id=? AND json_extract(payload_json,'$.requires_specialized')=1 LIMIT 1",(request_id,)).fetchone())

class Workflow:
    def __init__(self, service):
        self.s = service

    def permission(self, conn, actor_id, action, entity):
        if action=='plan':return 'wait'
        if action=='accept':
            from .assignment import can_work
            if can_work(conn,self.s,actor_id,entity,False):return 'finish'
        return action

    def correction_source(self,conn,actor,asset,req,predecessor):
        prior=conn.execute('SELECT * FROM repair_forms WHERE id=? AND request_id=?',(predecessor,req['id'])).fetchone()
        if not prior:raise Error('Không tìm thấy bản nguồn cần đính chính',404)
        if prior['stage'] not in ('report','accept','check'):raise Error('Chỉ đính chính báo hỏng / tiếp nhận / kiểm tra; công việc khác ghi sự kiện mới')
        permission=self.permission(conn,actor['id'],prior['stage'],req['id'])
        source_actor=self.s.actor(conn,actor['id'],permission)
        self.s.asset(conn,source_actor,asset['id'],True,permission)
        return prior

    def policy_guard(self, conn, action):
        from .auth import operational,workflow_settings
        if operational(conn) and action in ('accept','plan','start','finish','check','release','handover','correct','complete_f01'):
            policy=workflow_settings(conn,'repair_policy')
            if action=='check' and not policy.get('checklist'):raise Error('Hồ sơ chưa xác định kiểm tra sau sửa; cần quy trình kỹ thuật có căn cứ, không dùng xác minh hồ sơ để ghi Đạt',409)
            if action=='release' and not policy.get('release_authority_source'):raise Error('Approved release process required',409)

    def guard(self, conn):
        from .auth import operational,guard
        if operational(conn):
            guard(conn)
            if not enabled(conn):raise Error('Operational repair schema unavailable',409)
            return
        if not enabled(conn):
            raise Error('Quy trình bốn chặng chỉ được cấu hình trên DB kiểm thử riêng',409)
        marker=conn.execute("SELECT value FROM registry_meta WHERE key='repair_demo_only'").fetchone()
        if not marker or marker[0]!='SYNTHETIC_REPAIR_V1':
            raise Error('Chỉ tác động hồ sơ KIỂM THỬ giả lập',403)

    def target(self, conn, actor, action, entity):
        identifier(entity)
        voided=conn.execute("SELECT asset_id FROM requests WHERE id=? AND status='VOIDED'",(entity,)).fetchone()
        if voided:
            from .department import scope_device
            devices=conn.execute('SELECT data_json FROM registry_devices WHERE legacy_asset_id=? OR device_id IN (SELECT device_id FROM department_events WHERE request_id=?)',(voided['asset_id'],entity)).fetchall()
            if not devices:raise Error('Không xác minh được phạm vi phiếu; cần đối soát',403)
            for row in devices:
                data=json.loads(row['data_json'])
                if actor['site'] and data.get('site')!=actor['site']:raise Error('Phiếu ngoài phạm vi cơ sở',403)
                scope_device(conn,actor,data)
            raise Error('Phiếu đã hủy hiệu lực; chỉ xem lịch sử',409)
        if action=='complete_f01':
            from .forms import enabled as forms_enabled
            if not forms_enabled(conn):raise Error('Chưa bật mẫu đề xuất trong KIỂM THỬ',409)
            req=decode(conn.execute('SELECT * FROM requests WHERE id=?',(entity,)).fetchone())
            if not req:raise Error('Không tìm thấy báo ban đầu',404)
            return self.s.asset(conn,actor,req['asset_id'],True,'report'),req,None
        if action=='report':
            asset=self.s.asset(conn,actor,entity,True,action)
            return asset, None, None
        if action=='accept':
            req=decode(conn.execute('SELECT * FROM requests WHERE id=?',(entity,)).fetchone())
            if not req:raise Error('Không tìm thấy báo hỏng',404)
            if not req['asset_id']:raise Error('Phiếu chờ đối soát liên kết tài sản; chưa được mở xử lý',409)
            from .department import enabled as department_enabled
            if department_enabled(conn):
                event=conn.execute("SELECT payload_json FROM department_events WHERE request_id=? AND kind IN ('problem','unidentified') ORDER BY rowid LIMIT 1",(req['id'],)).fetchone()
                if not event:
                    for feedback in conn.execute("SELECT payload_json FROM department_events WHERE request_id=? AND kind='feedback' ORDER BY rowid",(req['id'],)):
                        if json.loads(feedback[0]).get('related_request_id'):
                            event=feedback;break
                # A department-origin request must use the same valid policy as
                # department writes, including draft saves and receipt replays.
                # Keep the existing legacy repair branch's requirements unchanged.
                if event:
                    from .department import require_department_policy
                    policy=require_department_policy(conn)
                else:
                    from .auth import operational,workflow_settings
                    row=conn.execute("SELECT value FROM registry_meta WHERE key='department_policy'").fetchone()
                    policy=json.loads(row[0]) if row else workflow_settings(conn,'department_policy') if operational(conn) else None
                from .department import DIRECT_OBSERVATION_MODEL
                direct=bool(event and json.loads(event[0]).get('approval_model')==DIRECT_OBSERVATION_MODEL)
                if not event:
                    report=conn.execute("SELECT payload_json FROM repair_forms WHERE request_id=? AND stage='report' ORDER BY rowid DESC LIMIT 1",(req['id'],)).fetchone()
                    direct=bool(report and json.loads(report[0]).get('content_model')=='work-content-v1')
                if not policy or not direct and policy.get('ordinary_report_approval') is not False:
                    raise Error('Chưa xác nhận quy trình duyệt áp dụng; chỉ tiếp nhận thông tin, chưa mở xử lý',409)
                if event and json.loads(event[0]).get('required_policy_unconfirmed') and json.loads(event[0]).get('workflow_model')!='department-requests-v2':
                    raise Error('Đã tiếp nhận thông tin; loại nghiệp vụ này còn chờ quy trình/biểu mẫu và quyền xác nhận',409)
            from .assignment import task,config
            assigned=task(conn,req['id'])
            if config(conn).get('enabled') and assigned and not assigned['acknowledged_at']:
                from .assignment import can_work
                if not can_work(conn,self.s,actor['id'],req['id'],False):raise Error('Chờ kỹ thuật viên được phân công nhận việc',409)
            return self.s.asset(conn,actor,req['asset_id'],True,self.permission(conn,actor['id'],action,entity)),req,None
        if action=='correct':
            req=decode(conn.execute('SELECT * FROM requests WHERE id=?',(entity,)).fetchone())
            if req:
                row=conn.execute('SELECT * FROM work_orders WHERE request_id=?',(entity,)).fetchone()
                if row:raise Error('Hồ sơ đã có WO; dùng mã WO để đính chính đúng lượt xử lý',409)
                return self.s.asset(conn,actor,req['asset_id'],True,action),req,None
        wo=self.s.wo(conn,actor,entity,action in ('start','finish','wait','resume') and 'finish' in actor['permissions'])
        req=decode(conn.execute('SELECT * FROM requests WHERE id=?',(wo['request_id'],)).fetchone())
        if req['status']=='VOIDED':raise Error('Phiếu đã hủy hiệu lực; chỉ xem lịch sử',409)
        from .assignment import task,config
        assigned=task(conn,req['id'])
        if config(conn).get('enabled') and assigned and action in ('start','finish','wait','resume') and not assigned['acknowledged_at']:raise Error('Xác nhận nhận việc tại Việc nhóm trước khi xử lý',409)
        if action=='plan':
            from .assignment import can_work
            dispatcher=False
            if 'assign' in actor['permissions']:
                try:self.s.asset(conn,actor,wo['asset_id'],True,'assign');dispatcher=True
                except Error:pass
            if not dispatcher and (not self.person(conn,actor['id']) or (wo['assigned_to']!=actor['id'] and not can_work(conn,self.s,actor['id'],req['id']))):raise Error('Cập nhật phương án cần người xử lý hoặc điều phối đúng phạm vi',403)
            if config(conn).get('enabled') and assigned and not assigned['acknowledged_at']:raise Error('Nhận việc trước khi cập nhật phương án',409)
            if wo['status']=='CHO_BAN_GIAO':
                self.specialist_actor(conn,actor['id'],wo)
        return self.s.asset(conn,actor,wo['asset_id'],True,self.permission(conn,actor['id'],action,entity)),req,wo

    def options(self, conn, actor, asset, requests, orders):
        current=next((r for r in requests if r['status']!='DONG'),requests[0] if requests else None)
        wo=next((w for w in orders if current and w['request_id']==current['id']),None)
        from .assignment import can_work,task,config
        from .lifecycle import operational_blocker
        assigned=task(conn,current['id']) if current else None
        awaiting_ack=assigned and not assigned['acknowledged_at'] and config(conn).get('enabled')
        configured=enabled(conn)
        device=conn.execute('SELECT device_id FROM registry_devices WHERE legacy_asset_id=?',(asset['id'],)).fetchone()
        lifecycle_reason=operational_blocker(conn,device[0]) if device else None
        options=[]
        for action,label in LABELS.items():
            if action=='complete_f01':
                if actor.get('operational'):continue
                from .forms import enabled as forms_enabled
                if not forms_enabled(conn):continue
            entity=asset if action=='report' else current if action in ('accept','complete_f01') or (action=='correct' and not wo) else wo
            reason=None
            permission=self.permission(conn,actor['id'],action,entity['id']) if entity else action
            if ('report' if action=='complete_f01' else permission) not in actor['permissions']:reason='Quyền hiện hành chưa cho phép công việc này.' if actor.get('operational') else 'Thiếu quyền KIỂM THỬ cho công việc này.'
            elif not configured:reason='Phân hệ sửa chữa chưa được cấu hình.' if actor.get('operational') else 'Chưa cấu hình DB kiểm thử bốn chặng.'
            elif not actor.get('operational') and not asset['pilot']:reason='Thiết bị ngoài tập kiểm thử.'
            elif not entity:reason='Cần hoàn thành công việc trước.'
            elif action=='report' and not actor.get('operational') and any(r['status']!='DONG' for r in requests):reason='Tiếp tục hồ sơ đang mở.'
            elif action in STATES and entity['status'] not in STATES[action]:reason='Chưa đến công việc này: '+entity['status']
            elif action in ('start','finish','plan','wait','resume') and awaiting_ack:reason='Xác nhận nhận việc trước.'
            elif action in ('start','finish') and wo['assigned_to']!=actor['id'] and not can_work(conn,self.s,actor['id'],wo['request_id']):reason='Chưa được giao WO này.'
            elif action=='start' and wo.get('started_at'):reason='Đã ghi nhận bắt đầu sửa.'
            elif action in ('check','release') and not self.independent(conn,actor['id'],self.participants(conn,wo)|(self.check_people(conn,self.latest_check(conn,wo)) if action=='release' else set())):reason='Người kiểm tra và quyết định phải độc lập với sửa chữa; người kiểm tra không tự quyết định.'
            elif action=='handover' and not actor.get('operational') and actor['site']!=asset['site']:reason='Chỉ khoa kiểm thử đúng cơ sở xác nhận nhận.'
            if lifecycle_reason:reason=lifecycle_reason
            if reason is None and actor.get('operational'):
                try:self.s.asset(conn,actor,asset['id'],True,'report' if action=='complete_f01' else permission)
                except Error as exc:reason='Quyền hiện hành không cho phép công việc này tại khoa/cơ sở của thiết bị.' if exc.status==403 else str(exc)
            if reason is None:
                try:self.policy_guard(conn,action)
                except Error as exc:reason=str(exc)
            if action=='finish' and wo and wo['status']=='CHO_KIEM_TRA':
                label='Xác nhận kỹ thuật mới và phân loại'
                if reason is None:reason=self.legacy_transition_reason(conn,wo)
            if action=='plan' and wo and wo['status']=='CHO_BAN_GIAO':
                label='Yêu cầu kiểm tra chuyên biệt'
                if reason is None and not self.two_party(conn,wo):reason='Sau hoàn tất chỉ bổ sung yêu cầu chuyên biệt cho phiếu hai bên; không sửa phương án đã xác nhận'
            if reason is None and action in ('accept','plan','handover'):
                try:
                    self.target(conn,actor,action,entity['id'])
                    if action=='handover' and not self.independent(conn,actor['id'],self.participants(conn,wo)):raise Error('Khoa tiếp nhận phải là người khác người tham gia sửa chữa',403)
                except Error as exc:reason=str(exc)
            receive=bool(action=='accept' and assigned and not assigned['acknowledged_at'] and can_work(conn,self.s,actor['id'],current['id'],False))
            begin=bool(action=='accept' and current and 'start' in actor['permissions'] and 'finish' in actor['permissions'] and (can_work(conn,self.s,actor['id'],current['id'],False) or not assigned))
            if receive:label='Nhận việc và kiểm tra ban đầu'
            if action=='release' and actor.get('operational'):label='Quyết định sử dụng lại'
            if action=='handover':label='Xác nhận bàn giao sau sửa'
            options.append({'action':action,'label':label,'entity_id':entity['id'] if entity else None,
                             'revision':entity['revision'] if entity else None,'enabled':reason is None,'reason':reason,
                             'receive_now':receive,'begin_now':begin,
                             **({'authority_ref':actor['authority_ref']} if action=='release' and reason is None else {}),
                             'blockers':self.technical_blockers(conn,actor,wo) if action=='release' and wo else []})
        return options

    def handling(self,conn,wo):
        if not wo:return None
        for row in conn.execute("SELECT payload_json FROM repair_forms WHERE request_id=? AND stage IN ('accept','plan') ORDER BY rowid DESC",(wo['request_id'],)):
            payload=json.loads(row[0])
            if 'handling' in payload:return payload['handling']
        return None

    @staticmethod
    def validate_handling(data):
        if not isinstance(data,dict) or set(data)!={'route','needs','stage','local_ready'}:raise Error('Phương án xử lý chưa đủ hoặc có trường không hợp lệ')
        needs=data['needs']
        if not isinstance(needs,list) or any(not isinstance(n,str) for n in needs) or len(set(needs))!=len(needs) or not set(needs)<={'SUPPLIER','PURCHASE','ASSESSMENT'}:raise Error('Nhu cầu hỗ trợ không hợp lệ')
        if data['route'] not in ('QUICK','COMPLEX') or type(data['local_ready']) is not bool or data['stage'] not in ('ASSESSMENT','SUPPLIER_REQUEST','SUPPLIER_CHECK','PARTS','PURCHASE','REPAIR'):raise Error('Luồng / công việc hiện tại chưa xác định')
        if data['route']=='QUICK' and (needs or not data['local_ready'] or data['stage']!='REPAIR'):raise Error('Luồng nhanh cần xác nhận sửa nội bộ, đủ vật tư, không mua mới / hãng và không đổi cấu hình')

    def handling_evidence(self,data,handling,refs):
        selected={}
        if handling['route']=='COMPLEX' and (handling['stage']!='REPAIR' or 'ASSESSMENT' in handling['needs']):raise Error('Cập nhật kết luận và phương án sẵn sàng sửa trước khi ghi hoàn tất',409)
        for need,key,label in (('SUPPLIER','supplier_report_version_id','Kết luận / báo cáo hãng'),('PURCHASE','purchase_source_version_id','Nguồn mua sắm và nhận đúng vật tư')):
            if need not in handling['needs']:continue
            if not isinstance(data.get(key),str) or not data[key].strip():raise Error('Thiếu '+label,409)
            ref=next((r for r in refs if r['version_id']==data[key]),None)
            if not ref:raise Error('Cần chọn và liên kết phiên bản nguồn đã lưu: '+label,409)
            selected[key]={'document_id':ref['document_id'],'version_id':ref['version_id'],'source_ref':ref.get('source_ref')}
        if 'SUPPLIER' in handling['needs']:required(data,'vendor_engineers')
        if handling['route']=='COMPLEX' and data.get('handling_ready') is not True:raise Error('Cần xác nhận đã đối chiếu kết luận, vật tư và điều kiện thực hiện theo nguồn',409)
        return selected

    def participants(self, conn, wo):
        if not wo:return set()
        from .assignment import contributors
        result=contributors(conn,wo['request_id'])
        for row in conn.execute("SELECT actor_id,payload_json FROM repair_forms WHERE wo_id=? AND stage IN ('start','finish')",(wo['id'],)):
            payload=json.loads(row['payload_json']);result.add(row['actor_id']);result.update(payload.get('participants',[]))
            person=(payload.get('actor_snapshot') or {}).get('person_id')
            if person:result.add('PERSON:'+person)
            result.update('PERSON:'+p for p in payload.get('participant_person_ids',[]) if p)
        return result

    def person(self,conn,actor_id):
        from .auth import operational,reconciliation_issues
        if operational(conn) and reconciliation_issues(conn,'identities').get(actor_id):return None
        if actor_id.startswith('PERSON:'):return actor_id[7:]
        if not conn.execute("SELECT 1 FROM sqlite_master WHERE name='actor_identities'").fetchone():return actor_id
        row=conn.execute('SELECT person_id,verified FROM actor_identities WHERE actor_id=?',(actor_id,)).fetchone()
        if row and row['verified']:return row['person_id']
        if operational(conn):
            from .auth import basic_record_authorized
            if basic_record_authorized(conn,actor_id):
                self.s.actor(conn,actor_id,'read')
                return row['person_id'] if row else 'ACCOUNT:'+actor_id
        return None

    def specialist_actor(self,conn,actor_id,wo):
        actor=self.s.actor(conn,actor_id,'finish')
        self.s.asset(conn,actor,wo['asset_id'],True,'finish')
        if not self.person(conn,actor_id):raise Error('Cần danh tính kỹ thuật hiện hành để ghi yêu cầu chuyên biệt',403)

    def independent(self,conn,actor_id,others):
        person=self.person(conn,actor_id);people={self.person(conn,a) for a in others}
        return bool(person and None not in people and person not in people)

    def draft(self, actor_id, payload):
        from .registry import Registry
        action=payload.get('action');entity=payload.get('entity_id')
        if action not in LABELS:raise Error('Công việc lưu nháp không hợp lệ')
        fields=payload.get('fields')
        if not isinstance(fields,dict) or len(js(fields))>100000:raise Error('Nội dung nháp không hợp lệ')
        # Identity, state, signatures and upload metadata are server-owned.
        from .forms import OWNED
        if set(fields)&(OWNED|{'status','event_seq','actor_id','request_key','entity_id','draft_id'}):
            raise Error('Bản nháp chứa trường do máy chủ quản lý')
        def change(conn,actor):
            self.guard(conn);asset,req,wo=self.target(conn,actor,action,entity)
            self.policy_guard(conn,action)
            if action=='correct' and fields.get('predecessor_id'):self.correction_source(conn,actor,asset,req,fields['predecessor_id'])
            from .forms import reference_access
            reference_access(self.s,conn,actor,fields)
            old=conn.execute('SELECT * FROM repair_drafts WHERE actor_id=? AND action=? AND entity_id=? AND confirmed=0',(actor_id,action,entity)).fetchone()
            if old and payload.get('expected_revision')!=old['revision']:raise Error('Bản nháp đã đổi; tải lại trước khi lưu',409)
            if not old and payload.get('expected_revision') not in (None,0):raise Error('Phiên bản nháp không hợp lệ',409)
            did=old['id'] if old else new_id('NHAP');revision=old['revision']+1 if old else 1
            audit(conn,actor_id,'REPAIR_DRAFT',did,None,{'stage':action,'asset_id':asset['id'],
                'request_id':req['id'] if req else did,'wo_id':wo['id'] if wo else None,'revision':revision,'fields':fields})
            seq=conn.execute('SELECT MAX(seq) FROM audit').fetchone()[0]
            if old:
                conn.execute('UPDATE repair_drafts SET payload_json=?,revision=?,event_seq=? WHERE id=?',(js(fields),revision,seq,did))
            else:
                conn.execute('INSERT INTO repair_drafts VALUES(?,?,?,?,?,?,?,?,0)',(did,actor_id,action,entity,asset['id'],js(fields),revision,seq))
            return {'id':did,'revision':revision,**self.s.event_context(conn,actor,seq),'saved':True,'state_changed':False}
        return Registry(self.s.db_path,self.s.storage)._write(actor_id,lambda c,a:self.permission(c,a,action,entity),'REPAIR_DRAFT',payload,change,
            lambda conn,actor:self.replay_guard(conn,actor,action,entity,payload,draft=True))

    def get_draft(self, actor_id, action, entity):
        with connect(self.s.db_path) as conn:
            self.guard(conn);actor=self.s.actor(conn,actor_id,self.permission(conn,actor_id,action,entity));asset,req,wo=self.target(conn,actor,action,entity)
            row=decode(conn.execute('SELECT * FROM repair_drafts WHERE actor_id=? AND action=? AND entity_id=? AND confirmed=0',(actor_id,action,entity)).fetchone())
            if row:
                if action=='correct' and row['payload'].get('predecessor_id'):self.correction_source(conn,actor,asset,req,row['payload']['predecessor_id'])
                from .forms import reference_access
                reference_access(self.s,conn,actor,row['payload'])
                context=self.s.event_context(conn,actor,row['event_seq'])
                row['context']=context
                # Include uploads from earlier autosave revisions of this same draft.
                events=conn.execute("SELECT seq FROM audit WHERE entity_id=? AND action='REPAIR_DRAFT' ORDER BY seq",(row['id'],))
                row['files']=[f for e in events for f in self.s.event_files(conn,actor,self.s.event_context(conn,actor,e[0])) if f['active']]
            return row

    def replay_guard(self,conn,actor,action,entity,payload,draft=False):
        asset,req,wo=self.target(conn,actor,action,entity)
        if action=='correct':
            fields=payload.get('fields',{}) if draft else payload
            if fields.get('predecessor_id'):self.correction_source(conn,actor,asset,req,fields['predecessor_id'])
        if action=='plan' and payload.get('post_repair_path')=='SPECIALIZED':
            self.specialist_actor(conn,actor['id'],self.s.wo(conn,actor,entity))
        from .forms import reference_access
        reference_access(self.s,conn,actor,payload.get('fields',{}))
        receipt=conn.execute('SELECT result_json FROM mutation_receipts WHERE actor_id=? AND request_key=?',(actor['id'],payload.get('request_key'))).fetchone()
        result=json.loads(receipt[0]) if receipt else {}
        if result.get('form_id'):
            form=conn.execute('SELECT payload_json FROM repair_forms WHERE id=?',(result['form_id'],)).fetchone()
            if form:reference_access(self.s,conn,actor,json.loads(form[0]))
            from .registry import Registry
            for file in conn.execute('SELECT document_id FROM repair_form_files WHERE form_id=?',(result['form_id'],)):
                Registry(self.s.db_path,self.s.storage)._document_access(conn,actor,file['document_id'])

    def selected_files(self,conn,actor,action,entity,data):
        ids=data.get('evidence_links',[])
        if not isinstance(ids,list) or len(ids)>50 or len(ids)!=len(set(ids)):raise Error('Danh sách bằng chứng trùng hoặc không hợp lệ')
        draft=conn.execute('SELECT * FROM repair_drafts WHERE id=?',(data.get('draft_id'),)).fetchone()
        if ids or data.get('draft_id'):
            if not draft or draft['actor_id']!=actor['id'] or draft['action']!=action or draft['entity_id']!=entity or draft['confirmed']:
                raise Error('Bằng chứng / bản nháp không thuộc đúng người, công việc và hồ sơ',403)
            if data.get('draft_revision')!=draft['revision']:raise Error('Bản nháp đã thay đổi trước xác nhận',409)
        refs=[]
        for lid in ids:
            identifier(lid,'evidence_link')
            row=conn.execute('SELECT * FROM registry_links WHERE id=?',(lid,)).fetchone()
            ref=json.loads(row['reference_json']) if row else {}
            ctx=ref.get('context',{})
            e=conn.execute('SELECT entity_id,actor_id,action FROM audit WHERE seq=?',(ctx.get('event_seq'),)).fetchone()
            if ref.get('relation')!='REPAIR_ATTACHMENT' or not e or e['entity_id']!=draft['id'] or e['actor_id']!=actor['id'] or e['action']!='REPAIR_DRAFT':
                raise Error('Bằng chứng chưa lưu hoặc liên kết sai biểu mẫu / lần xử lý',409)
            self.file_ready(conn,actor,ref,lid)
            refs.append(ref)
        existing=data.get('existing_evidence_links',[])
        if not isinstance(existing,list) or len(existing)>50 or len(set(existing))!=len(existing):raise Error('Danh sách tệp đã có không hợp lệ')
        asset,req,wo=self.target(conn,actor,action,entity)
        did=conn.execute('SELECT device_id FROM registry_devices WHERE legacy_asset_id=?',(asset['id'],)).fetchone()[0]
        for lid in existing:
            identifier(lid,'existing_evidence_link')
            row=conn.execute('SELECT device_id,reference_json FROM registry_links WHERE id=?',(lid,)).fetchone()
            ref=json.loads(row['reference_json']) if row else {};ctx=ref.get('context',{})
            if not row or row['device_id']!=did or ref.get('relation')!='REPAIR_ATTACHMENT':raise Error('Tệp không thuộc thiết bị/phạm vi',403)
            if not req or ctx.get('request_id')!=req['id'] or ctx.get('wo_id') not in (None,wo['id'] if wo else None):raise Error('Tệp không thuộc phiếu/công việc hiện tại',409)
            self.file_ready(conn,actor,ref,lid)
            if not any(r['version_id']==ref['version_id'] for r in refs):refs.append(ref)
        return refs

    def file_ready(self,conn,actor,ref,lid,check_access=True):
        from .registry import Registry
        # Reading evidence must not replace the authority for the workflow action being recorded.
        if check_access:Registry(self.s.db_path,self.s.storage)._document_access(conn,actor.copy(),ref['document_id'])
        unlinks=[json.loads(r[0]) for r in conn.execute("SELECT reference_json FROM registry_links WHERE kind='SUA_CHUA'")]
        if any(r.get('relation')=='REPAIR_ATTACHMENT_UNLINK' and r.get('link_id')==lid for r in unlinks):raise Error('Bằng chứng đã gỡ liên kết',409)
        row=conn.execute('SELECT * FROM storage_attachments WHERE version_id=?',(ref['version_id'],)).fetchone()
        if not self.s.storage or not self.s.storage.evidence_ready(row,conn):
            raise Error('Bằng chứng chưa lưu an toàn / còn xử lý hoặc cách ly: '+ref['version_id'],423)
        version=conn.execute('SELECT * FROM document_versions WHERE id=? AND document_id=?',(ref['version_id'],ref['document_id'])).fetchone()
        if not version:raise Error('Mất phiên bản bằng chứng',409)
        # Verify the worker-attested bytes without opening a second write transaction
        # for the download scratch lease while this confirmation owns BEGIN IMMEDIATE.
        from .storage import hash_file
        blob=conn.execute('SELECT * FROM storage_blobs WHERE id=?',(row['blob_id'],)).fetchone()
        if not blob:raise Error('Mất nội dung bằng chứng',409)
        path=self.s.storage.path(blob['storage_key'])
        try:
            if hash_file(path)!=(blob['stored_sha'],blob['stored_bytes']):raise Error('Nội dung bằng chứng không toàn vẹn',409)
            opener=gzip.open if blob['encoding']=='gzip' else open
            digest=hashlib.sha256();size=0
            with opener(path,'rb') as stream:
                for block in iter(lambda:stream.read(65536),b''):
                    size+=len(block)
                    if size>row['source_bytes']:raise Error('Kích thước bằng chứng không toàn vẹn',409)
                    digest.update(block)
            if size!=row['source_bytes'] or digest.hexdigest()!=row['source_sha']:raise Error('Bản gốc bằng chứng không toàn vẹn',409)
        except OSError:raise Error('Không đọc được nội dung bằng chứng',409)

    def form_file_blockers(self,conn,actor,form):
        errors=[]
        files=conn.execute('SELECT * FROM repair_form_files WHERE form_id=?',(form['id'],)).fetchall()
        payload=json.loads(form['payload_json'])
        optional=(form['stage']=='finish' and payload.get('content_model')=='work-content-v1'
                  and payload.get('attachment_requirement')=='OPTIONAL')
        if form['stage'] in ('finish','check') and not files and not optional:errors.append('Thiếu bằng chứng đã lưu cho '+form['id'])
        for f in files:
            try:
                row=conn.execute('SELECT reference_json FROM registry_links WHERE id=?',(f['link_id'],)).fetchone()
                if not row:raise Error('Mất liên kết bằng chứng '+f['version_id'],409)
                ref=json.loads(row[0])
                if ref.get('document_id')!=f['document_id'] or ref.get('version_id')!=f['version_id'] or ref.get('context',{}).get('event_seq')!=form['event_seq']:
                    raise Error('Liên kết bằng chứng sai phiên bản / biểu mẫu',409)
                self.file_ready(conn,actor,ref,f['link_id'])
            except (Error,OSError) as exc:errors.append(str(exc))
        bound={f['link_id'] for f in files}
        for row in conn.execute("SELECT id,reference_json FROM registry_links WHERE kind='SUA_CHUA'"):
            ref=json.loads(row['reference_json'])
            if ref.get('relation')=='REPAIR_ATTACHMENT' and ref.get('context',{}).get('event_seq')==form['event_seq'] and row['id'] not in bound:
                try:self.file_ready(conn,actor,ref,row['id'])
                except Error as exc:errors.append(str(exc))
        return errors

    def latest_check(self,conn,wo):
        return conn.execute("SELECT * FROM inspections WHERE wo_id=? AND purpose='SAU_SUA' ORDER BY rowid DESC LIMIT 1",(wo['id'],)).fetchone()

    def two_party_available(self,conn):
        from .auth import operational,workflow_settings
        policy=workflow_settings(conn,'repair_policy') if operational(conn) else {}
        return policy.get('return_to_service_rule')=='TECHNICAL_CONFIRMATION_AND_DEPARTMENT_RECEIPT' and policy.get('mode') in ('BASIC_MANAGEMENT','OPERATIONAL')

    def two_party(self,conn,wo,*,classification_rows=None):
        if not wo:return False
        if classification_rows is None:
            if not enabled(conn):return False
            row=self.return_classification(conn,wo)
        else:
            transitions,initial=classification_rows
            row=self._transition_classification(transitions.get(wo['id'],())) or initial.get(wo['request_id'])
        return bool(row and json.loads(row[0]).get('two_party_rule')=='TECHNICAL_CONFIRMATION_AND_DEPARTMENT_RECEIPT')

    @staticmethod
    def _transition_classification(rows):
        # Keep append-only legacy classification and explicit specialist escalation;
        # ordinary notes or later repair confirmations cannot lower either basis.
        return next((row for row in rows if json.loads(row[0]).get('transition_snapshot')),None)

    def return_classification(self,conn,wo):
        transition=self._transition_classification(conn.execute(
            "SELECT payload_json,id FROM repair_forms WHERE wo_id=? AND stage IN ('finish','plan') ORDER BY rowid DESC",(wo['id'],)))
        if transition:return transition
        return conn.execute("SELECT f.payload_json,f.id FROM repair_forms f JOIN requests r ON r.initial_check_id=f.id WHERE r.id=? AND f.stage='accept'",(wo['request_id'],)).fetchone()

    @staticmethod
    def return_classification_rows(conn,order_rows):
        """Load classification inputs for the caller's existing list transaction."""
        if not order_rows or not enabled(conn):return {},{}
        transitions={}
        order_ids=js([row['id'] for row in order_rows])
        request_ids=js([row['request_id'] for row in order_rows])
        for row in conn.execute("""SELECT payload_json,id,wo_id FROM repair_forms
                WHERE wo_id IN (SELECT value FROM json_each(?)) AND stage IN ('finish','plan') ORDER BY rowid DESC""",(order_ids,)):
            transitions.setdefault(row['wo_id'],[]).append(row)
        initial={row['request_id']:row for row in conn.execute("""SELECT f.payload_json,f.id,r.id AS request_id
                FROM repair_forms f JOIN requests r ON r.initial_check_id=f.id
                WHERE r.id IN (SELECT value FROM json_each(?)) AND f.stage='accept'""",(request_ids,))}
        return transitions,initial

    def legacy_transition_reason(self,conn,wo):
        if not wo or wo['status']!='CHO_KIEM_TRA':return 'Chỉ chuyển tiếp WO cũ đang chờ kiểm tra'
        try:
            if not self.two_party_available(conn):return 'Quy trình hiện hành yêu cầu kiểm tra chuyên biệt hoặc cần đối soát'
        except Error as exc:return str(exc)
        classified=self.return_classification(conn,wo)
        data=json.loads(classified[0]) if classified else {}
        if data.get('transition_snapshot') or data.get('post_repair_path') in ('TWO_PARTY','SPECIALIZED') or data.get('two_party_rule'):
            return 'Hồ sơ đã phân loại; tiếp tục đúng luồng đã xác nhận'
        for historic in conn.execute("SELECT payload_json FROM repair_forms WHERE request_id=? AND stage='accept'",(wo['request_id'],)):
            prior=json.loads(historic[0])
            if prior.get('post_repair_path') in ('TWO_PARTY','SPECIALIZED') or prior.get('two_party_rule'):return 'Lịch sử đã có phân loại; không dùng chuyển tiếp để bỏ yêu cầu trước đó'
        req=conn.execute('SELECT * FROM requests WHERE id=?',(wo['request_id'],)).fetchone()
        if not req or req['status']!='DANG_XU_LY' or not req['initial_check_id'] or not conn.execute("SELECT 1 FROM repair_forms f JOIN inspections i ON i.id=f.id WHERE f.id=? AND f.request_id=? AND f.stage='accept' AND i.purpose='BAN_DAU'",(req['initial_check_id'],req['id'])).fetchone() or not conn.execute("SELECT 1 FROM repair_forms WHERE id=? AND stage='report'",(req['id'],)).fetchone():
            return 'Thiếu hồ sơ ban đầu đúng phiếu; cần đối soát trước chuyển tiếp'
        finish=self.latest_finish(conn,wo)
        if not finish or finish['repair_revision']!=wo['repair_revision']:return 'Thiếu bản hoàn tất đúng lần sửa cần chuyển tiếp'
        if wo.get('requirements'):return 'Còn yêu cầu chưa xử lý; phải xử lý trước xác nhận mới'
        if conn.execute("SELECT 1 FROM inspections WHERE wo_id=? AND purpose='SAU_SUA'",(wo['id'],)).fetchone():return 'Đã có kiểm tra sau sửa; giữ quy trình kiểm tra độc lập'
        return None

    def latest_finish(self,conn,wo):
        return conn.execute("SELECT * FROM repair_forms WHERE wo_id=? AND stage='finish' ORDER BY rowid DESC LIMIT 1",(wo['id'],)).fetchone() if wo else None

    def two_party_basis(self,conn,actor,wo,received=False):
        from .fault_intake import unresolved_safety
        if unresolved_safety(conn,wo['asset_id']):raise Error('Có cảnh báo an toàn chưa phân loại',409)
        if department_specialized_required(conn,wo['request_id']):raise Error('Có báo an toàn cần kiểm tra chuyên biệt; chưa đủ điều kiện dùng luồng hai bên',409)
        if not self.two_party(conn,wo) or not self.two_party_available(conn):raise Error('Luồng hai bên chưa có căn cứ hiện hành; cần đối soát',409)
        req=conn.execute('SELECT * FROM requests WHERE id=?',(wo['request_id'],)).fetchone()
        initial=conn.execute("SELECT f.payload_json FROM repair_forms f JOIN inspections i ON i.id=f.id WHERE f.id=? AND f.request_id=? AND f.stage='accept' AND i.purpose='BAN_DAU'",(req['initial_check_id'],req['id'])).fetchone()
        if not initial or not conn.execute("SELECT 1 FROM repair_forms WHERE id=? AND stage='report'",(req['id'],)).fetchone():raise Error('Thiếu hồ sơ ban đầu đúng phiếu',409)
        initial=json.loads(initial[0])
        classification=self.return_classification(conn,wo)
        classification=json.loads(classification[0]) if classification else {}
        transition=classification.get('transition_snapshot')
        if transition and transition.get('initial_form_id')!=req['initial_check_id']:raise Error('Căn cứ ban đầu đã đổi sau chuyển tiếp; cần đối soát',409)
        if classification.get('two_party_rule')!='TECHNICAL_CONFIRMATION_AND_DEPARTMENT_RECEIPT' or initial.get('risk') not in ('THAP','TRUNG_BINH') or not classification.get('post_repair_basis'):raise Error('Phân loại kiểm tra sau sửa chưa đủ căn cứ; giữ kiểm tra chuyên biệt',409)
        handling=self.handling(conn,wo)
        if not handling or handling['stage']!='REPAIR' or 'ASSESSMENT' in handling['needs']:raise Error('Phương án chưa sẵn sàng hoặc còn yêu cầu đánh giá chuyên sâu',409)
        finish=self.latest_finish(conn,wo)
        if not finish or finish['repair_revision']!=wo['repair_revision']:raise Error('Thiếu xác nhận kỹ thuật đúng lần sửa',409)
        data=json.loads(finish['payload_json'])
        if data.get('technical_ready') is not True or not data.get('safety_basis'):raise Error('Kỹ thuật chưa xác nhận kết quả thực tế và điều kiện an toàn',409)
        signer=self.s.actor(conn,finish['actor_id'],'finish');self.s.asset(conn,signer,wo['asset_id'],True,'finish')
        if not self.person(conn,signer['id']) or self.person(conn,signer['id'])!=data.get('actor_snapshot',{}).get('person_id'):raise Error('Danh tính kỹ thuật cần đối soát',403)
        blockers=self.form_file_blockers(conn,actor,finish)
        if blockers:raise Error('; '.join(blockers),409)
        device=conn.execute('SELECT device_id,revision,data_json,state FROM registry_devices WHERE legacy_asset_id=?',(wo['asset_id'],)).fetchone()
        from .composition import current_scope
        from .registry_schema import repair_snapshot_current
        if not device or not repair_snapshot_current(conn,device,data.get('device_snapshot')) or not current_scope(json.loads(device['data_json']),data.get('composition_scope_snapshot')):raise Error('Thiết bị/khoa/cấu thành đã đổi; cần kỹ thuật xác nhận lại',409)
        # Certification tracks contracted certificates and reminders separately;
        # it does not determine completion or receipt of repair work.
        if wo.get('requirements'):raise Error('Còn điều kiện chưa đáp ứng: '+'; '.join(wo['requirements']),409)
        if conn.execute("SELECT 1 FROM requests WHERE asset_id=? AND id<>? AND status NOT IN ('DONG','VOIDED')",(wo['asset_id'],wo['request_id'])).fetchone():raise Error('Thiết bị còn phiếu khác đang xử lý',409)
        if received:
            receipt=conn.execute("SELECT * FROM repair_forms WHERE wo_id=? AND stage='handover' ORDER BY rowid DESC LIMIT 1",(wo['id'],)).fetchone()
            p=json.loads(receipt['payload_json']) if receipt else {}
            if not receipt or receipt['repair_revision']!=wo['repair_revision'] or p.get('receipt_status')!='NORMAL' or p.get('technical_confirmation_id')!=finish['id']:raise Error('Khoa chưa tiếp nhận theo xác nhận kỹ thuật hiện hành',409)
            receiver=self.s.actor(conn,receipt['actor_id'],'handover');self.s.asset(conn,receiver,wo['asset_id'],True,'handover')
            if not self.independent(conn,receiver['id'],self.participants(conn,wo)) or self.person(conn,receiver['id'])!=p.get('actor_snapshot',{}).get('person_id'):raise Error('Khoa và kỹ thuật phải xác nhận bằng hai người thực tế',403)
            if not conn.execute('SELECT 1 FROM handovers WHERE id=? AND wo_id=? AND release_id IS NULL',(receipt['id'],wo['id'])).fetchone():raise Error('Thiếu bản tiếp nhận hai bên',409)
        return finish

    def check_people(self,conn,check):
        if not check:return set()
        result={check['checker_id']}
        form=conn.execute('SELECT payload_json FROM repair_forms WHERE id=?',(check['id'],)).fetchone()
        payload=json.loads(form[0]) if form else {}
        person=payload.get('actor_snapshot',{}).get('person_id')
        result.update(payload.get('inspection_people',[]))
        result.update('PERSON:'+p['person_id'] for p in payload.get('people_snapshot',[]) if p.get('role')=='Nguoi_kiem_tra')
        if person:result.add('PERSON:'+person)
        return result

    def technical_blockers(self,conn,actor,wo):
        from .fault_intake import unresolved_safety
        result=[];check=self.latest_check(conn,wo)
        if unresolved_safety(conn,wo['asset_id']):result.append('Có cảnh báo an toàn chưa phân loại')
        request=conn.execute('SELECT initial_check_id FROM requests WHERE id=?',(wo['request_id'],)).fetchone()
        if not request or not request[0] or not conn.execute("SELECT 1 FROM repair_forms f JOIN inspections i ON i.id=f.id WHERE f.id=? AND f.request_id=? AND f.stage='accept' AND i.purpose='BAN_DAU'",(request[0],wo['request_id'])).fetchone():result.append('Thiếu kết quả kiểm tra ban đầu đã xác nhận cho phiếu này')
        from .composition import current_scope
        device=conn.execute('SELECT data_json FROM registry_devices WHERE legacy_asset_id=?',(wo['asset_id'],)).fetchone()
        from .composition import request_scope
        if device and not current_scope(json.loads(device[0]),request_scope(conn,wo['request_id'])):result.append('Cấu thành / phạm vi phiếu cần đối soát trước quyết định mới')
        if not check or check['result']!='DAT' or check['repair_revision']!=wo['repair_revision']:
            result.append('Cần kết quả kiểm tra sau sửa đạt cho lần sửa chữa hiện tại')
        for stage in ('finish','check'):
            form=conn.execute('SELECT * FROM repair_forms WHERE wo_id=? AND stage=? ORDER BY rowid DESC LIMIT 1',(wo['id'],stage)).fetchone()
            if not form:result.append('Thiếu bản xác nhận '+stage)
            else:result.extend(self.form_file_blockers(conn,actor,form))
        if wo.get('requirements'):result.append('Còn yêu cầu cần xử lý: '+'; '.join(wo['requirements']))
        return result

    def valid_release(self,conn,actor,wo):
        release=conn.execute('SELECT * FROM releases WHERE wo_id=? ORDER BY rowid DESC LIMIT 1',(wo['id'],)).fetchone()
        check=self.latest_check(conn,wo)
        if not release or release['decision']!=('CHO_PHEP' if actor.get('operational') else 'CHO_PHEP_MO_PHONG') or conn.execute('SELECT 1 FROM release_invalidations WHERE release_id=?',(release['id'],)).fetchone():
            raise Error('Chưa có quyết định cho phép sử dụng lại còn hiệu lực' if actor.get('operational') else 'Chưa có quyết định KIỂM THỬ còn hiệu lực',409)
        if not check or release['inspection_id']!=check['id']:raise Error('Quyết định chưa liên kết với kết quả kiểm tra sau sửa hiện hành',409)
        if not self.independent(conn,release['actor_id'],self.participants(conn,wo)|self.check_people(conn,check)):raise Error('Danh tính người quyết định không độc lập với sửa / kiểm tra',403)
        signer=self.s.actor(conn,release['actor_id'],'release')
        self.s.asset(conn,signer,wo['asset_id'],True,'release')
        if not signer['authority_ref'] or signer['authority_ref']!=release['authority_ref']:raise Error('Căn cứ ủy quyền của người quyết định sử dụng lại không còn hiệu lực' if actor.get('operational') else 'Quyền quyết định KIỂM THỬ không còn hiệu lực',403)
        blockers=self.technical_blockers(conn,actor,wo)
        if blockers:raise Error('; '.join(blockers),409)
        return release

    def invalidate(self,conn,wo,actor,reason):
        for r in conn.execute('SELECT id FROM releases WHERE wo_id=?',(wo['id'],)).fetchall():
            if not conn.execute('SELECT 1 FROM release_invalidations WHERE release_id=?',(r[0],)).fetchone():
                conn.execute('INSERT INTO release_invalidations VALUES(?,?,?,?)',(r[0],actor['id'],reason,now()))
                audit(conn,actor['id'],'QUYET_DINH_KHONG_CON_AP_DUNG',wo['id'],None,{'release_id':r[0],'reason':reason})

    def evidence_changed(self,conn,actor,context):
        if conn.execute("SELECT 1 FROM requests WHERE id=? AND status='VOIDED'",(context['request_id'],)).fetchone():
            raise Error('Phiếu đã hủy hiệu lực; không thay đổi bằng chứng hoặc trạng thái',409)
        if not enabled(conn) or context['stage'] not in ('finish','check') or not context['wo_id']:return
        # Draft uploads and historical archival supplements do not alter signed bases.
        current=conn.execute('SELECT event_seq FROM repair_forms WHERE wo_id=? AND stage=? ORDER BY rowid DESC LIMIT 1',(context['wo_id'],context['stage'])).fetchone()
        if not current or current[0]!=context['event_seq']:return
        wo=decode(conn.execute('SELECT * FROM work_orders WHERE id=?',(context['wo_id'],)).fetchone())
        if self.two_party(conn,wo):
            # The confirmation links its evidence atomically before its receipt exists.
            if not conn.execute("SELECT 1 FROM mutation_receipts WHERE json_extract(result_json,'$.event_seq')=?",(context['event_seq'],)).fetchone():return
            self.invalidate(conn,wo,actor,'Bằng chứng kỹ thuật thay đổi')
            conn.execute("UPDATE work_orders SET status='DANG_SUA',revision=revision+1 WHERE id=?",(wo['id'],))
            conn.execute("UPDATE requests SET status='DANG_XU_LY',revision=revision+1 WHERE id=?",(wo['request_id'],))
            conn.execute("UPDATE assets SET sim_state='DUNG_SU_DUNG' WHERE id=?",(wo['asset_id'],))
            audit(conn,actor['id'],'TWO_PARTY_BASIS_CHANGED',wo['id'],{'status':wo['status']},{'status':'DANG_SUA','reason':'Bằng chứng kỹ thuật thay đổi','basis_event_seq':context['event_seq']})
            return
        active=conn.execute('SELECT r.id FROM releases r LEFT JOIN release_invalidations i ON i.release_id=r.id WHERE r.wo_id=? AND r.decision=? AND i.release_id IS NULL',(context['wo_id'],'CHO_PHEP' if actor.get('operational') else 'CHO_PHEP_MO_PHONG')).fetchone()
        if not active:return
        wo=decode(conn.execute('SELECT * FROM work_orders WHERE id=?',(context['wo_id'],)).fetchone())
        self.invalidate(conn,wo,actor,'Bằng chứng của căn cứ kỹ thuật hiện hành được bổ sung / gỡ')
        conn.execute("UPDATE work_orders SET status='CHO_KIEM_TRA',revision=revision+1 WHERE id=?",(wo['id'],))
        conn.execute("UPDATE requests SET status='DANG_XU_LY',revision=revision+1 WHERE id=?",(wo['request_id'],))
        conn.execute("UPDATE assets SET sim_state='CHO_KIEM_TRA' WHERE id=?",(wo['asset_id'],))

    def closure_blockers(self,conn,actor,wo):
        from .fault_intake import pending_for_request
        if pending_for_request(conn,wo['asset_id'],wo['request_id']):
            return ['Còn lượt báo chờ phân loại liên quan đến phiếu này']
        blockers=[]
        if self.two_party(conn,wo):
            try:self.two_party_basis(conn,actor,wo,received=True);verify_audit(conn)
            except (Error,ValueError) as exc:return [str(exc)]
            return []
        try:release=self.valid_release(conn,actor,wo)
        except Error as exc:return [str(exc)]
        req=conn.execute('SELECT * FROM requests WHERE id=?',(wo['request_id'],)).fetchone()
        if not req or not req['initial_check_id']:blockers.append('Thiếu báo hỏng / tiếp nhận kỹ thuật ban đầu')
        forms=conn.execute('SELECT * FROM repair_forms WHERE request_id=? ORDER BY rowid',(wo['request_id'],)).fetchall()
        ids={f['id'] for f in forms}
        if wo['request_id'] not in ids:blockers.append('Thiếu nội dung báo hỏng đã lưu')
        if req and req['initial_check_id'] not in ids:blockers.append('Thiếu nội dung tiếp nhận kỹ thuật đã lưu')
        for check in conn.execute('SELECT id FROM inspections WHERE request_id=?',(wo['request_id'],)):
            if check[0] not in ids:blockers.append('Thiếu bản kiểm tra kỹ thuật đã xác nhận: '+check[0])
        for form in forms:
            if not conn.execute('SELECT 1 FROM audit WHERE seq=?',(form['event_seq'],)).fetchone():blockers.append('Thiếu nhật ký '+form['id'])
            blockers.extend(self.form_file_blockers(conn,actor,form))
        if not any(f['stage']=='finish' for f in forms):blockers.append('Thiếu nhật ký WO')
        receipt=conn.execute('SELECT 1 FROM handovers WHERE wo_id=? AND release_id=?',(wo['id'],release['id'])).fetchone()
        if not receipt:blockers.append('Khoa kiểm thử chưa xác nhận nhận máy theo quyết định hiện hành')
        try:verify_audit(conn)
        except ValueError:blockers.append('Lịch sử không toàn vẹn')
        return list(dict.fromkeys(blockers))

    def reconcile(self,conn):
        if not enabled(conn):return
        for row in conn.execute("SELECT * FROM work_orders WHERE status='CHO_HO_SO'").fetchall():
            wo=decode(row)
            if conn.execute("SELECT 1 FROM requests WHERE id=? AND status='VOIDED'",(wo['request_id'],)).fetchone():continue
            r=conn.execute('SELECT receiver_id FROM handovers WHERE wo_id=? ORDER BY rowid DESC LIMIT 1',(wo['id'],)).fetchone()
            try:
                actor=self.s.actor(conn,r[0],'handover') if r else None
                if not actor or self.closure_blockers(conn,actor,wo):continue
            except Error:continue
            self.close(conn,actor,wo)

    def close(self,conn,actor,wo):
        from .fault_intake import pending_for_request
        if conn.execute("SELECT 1 FROM requests WHERE id=? AND status='VOIDED'",(wo['request_id'],)).fetchone():
            raise Error('Phiếu đã hủy hiệu lực; không đóng hoặc kích hoạt lại',409)
        if pending_for_request(conn,wo['asset_id'],wo['request_id']):raise Error('Phân loại lượt báo còn chờ trước khi đóng phiếu.',409)
        conn.execute("UPDATE work_orders SET status='DONG',revision=revision+1 WHERE id=?",(wo['id'],))
        conn.execute("UPDATE requests SET status='DONG',revision=revision+1 WHERE id=?",(wo['request_id'],))
        remaining=conn.execute("SELECT 1 FROM requests WHERE asset_id=? AND id<>? AND status NOT IN ('DONG','VOIDED')",(wo['asset_id'],wo['request_id'])).fetchone()
        conn.execute('UPDATE assets SET sim_state=? WHERE id=?',('DUNG_SU_DUNG' if remaining else ('DUOC_SU_DUNG' if actor.get('operational') else 'SAN_SANG_MO_PHONG'),wo['asset_id']))
        from .fault_intake import preserve_hold
        preserve_hold(conn,wo['asset_id'])
        reason='Đủ xác nhận kỹ thuật, khoa tiếp nhận và điều kiện sử dụng hiện hành' if self.two_party(conn,wo) else 'Đủ hồ sơ, bằng chứng, quyết định và xác nhận nhận KIỂM THỬ'
        asset_state=conn.execute('SELECT sim_state FROM assets WHERE id=?',(wo['asset_id'],)).fetchone()[0]
        audit(conn,actor['id'],'WO_TU_DONG_DONG',wo['id'],{'status':wo['status']},{'status':'DONG','reason':reason,'asset_state_at_close':asset_state})

    def mutate(self,actor_id,action,entity,data):
        from .registry import Registry
        if action not in LABELS:raise Error('Dùng nút nghiệp vụ bốn chặng; endpoint cũ không chuyển bước',409)
        from .forms import OWNED
        if set(data)&OWNED:raise Error('Không được tự ghi nguồn snapshot, trạng thái hoàn thiện hoặc chữ ký')
        if len(js(data))>150000:raise Error('Nội dung xác nhận quá dài',413)
        if 'transition_from_form_id' in data and action!='finish':raise Error('Chuyển tiếp cần bản xác nhận kỹ thuật mới',422)
        if action not in ('accept','plan') and {'post_repair_path','post_repair_basis'}&set(data) and not (action=='finish' and 'transition_from_form_id' in data):raise Error('Phân loại sau sửa chỉ ghi khi tiếp nhận, bổ sung yêu cầu chuyên biệt hoặc chuyển tiếp có xác nhận kỹ thuật mới',422)
        if action=='finish' and 'transition_from_form_id' in data and set(data)-{'request_key','operational_ack','simulation_ack','entity_id','revision','draft_id','draft_revision','evidence_links','existing_evidence_links','diagnosis','work_done','result','evidence','materials_reason','completed_at','participants','baseline_unchanged','technical_ready','safety_basis','post_repair_path','post_repair_basis','transition_from_form_id','handling_ready','supplier_report_version_id','purchase_source_version_id','vendor_engineers'}:
            raise Error('Chuyển tiếp chỉ ghi phân loại và kết quả kỹ thuật thực tế mới; không ghi thay F02 hoặc chữ ký',422)
        if action=='handover' and set(data)-{'request_key','operational_ack','simulation_ack','entity_id','revision','draft_id','draft_revision','evidence_links','existing_evidence_links','notes','technical_fault','receipt_status','technical_form_id'}:
            raise Error('Khoa chỉ ghi tình trạng máy và tiếp nhận; không ghi kết quả kiểm tra hoặc xác nhận thay kỹ thuật')
        payload={**data,'entity_id':entity}
        def change(conn,actor):
            self.guard(conn)
            if action=='accept' and data.get('receive_now') is True:
                from .assignment import task,acknowledge
                assigned=task(conn,entity)
                if not assigned:raise Error('Phân công đã thay đổi; tải lại hồ sơ',409)
                if type(data.get('assignment_revision')) is not int:raise Error('Thiếu phiên bản phân công đã đối chiếu',409)
                acknowledge(conn,self.s,actor,assigned,{'revision':data['assignment_revision'],'reason':data.get('receipt_reason')})
            asset,req,wo=self.target(conn,actor,action,entity)
            from .auth import operational
            self.policy_guard(conn,action)
            if action=='report':
                if not operational(conn) and conn.execute("SELECT 1 FROM requests WHERE asset_id=? AND status<>'DONG'",(asset['id'],)).fetchone():raise Error('Tiếp tục hồ sơ đang mở',409)
                if data.get('revision')!=asset['revision']:raise Error('Thiết bị đã thay đổi; tải lại trước xác nhận',409)
            elif action=='complete_f01':self.s.expect(req,data,['MOI_BAO','DANG_XU_LY'])
            elif action in STATES:self.s.expect(req if action=='accept' or (action=='correct' and not wo) else wo,data,STATES[action])
            refs=self.selected_files(conn,actor,action,entity,data)
            if action=='correct':
                prior=self.correction_source(conn,actor,asset,req,data.get('predecessor_id'))
                if prior:
                    original=json.loads(prior['payload_json'])
                    if original.get('content_model')=='work-content-v1' and prior['stage'] in ('accept','check'):
                        from .forms import inspection_participants
                        inspection_participants(self,conn,actor_id,data,asset,wo,original,
                            'BAN_DAU' if prior['stage']=='accept' else 'SAU_SUA',req['id'])
                    if json.loads(prior['payload_json']).get('content_model')=='work-content-v1' and set(data)-{'request_key','operational_ack','simulation_ack','entity_id','revision','draft_id','draft_revision','evidence_links','existing_evidence_links','predecessor_id','correction_reason','corrected_content'}:
                        raise Error('Đính chính nội dung giữ dữ kiện nguồn; thay đổi yêu cầu kỹ thuật cần xác nhận xử lý mới',422)
                    for file in conn.execute('SELECT * FROM repair_form_files WHERE form_id=?',(prior['id'],)):
                        row=conn.execute('SELECT reference_json FROM registry_links WHERE id=?',(file['link_id'],)).fetchone()
                        if not row:raise Error('Mất liên kết của bản cần đính chính',409)
                        ref=json.loads(row[0]);self.file_ready(conn,actor,ref,file['link_id'])
                        if not any(r['version_id']==ref['version_id'] for r in refs):refs.append(ref)
            snapshot=conn.execute('SELECT device_id,revision,data_json,state FROM registry_devices WHERE legacy_asset_id=?',(asset['id'],)).fetchone()
            if not snapshot:raise Error('Mất hồ sơ thiết bị dùng chung',409)
            work={k:v for k,v in data.items() if k not in ('request_key','operational_ack','simulation_ack','entity_id','draft_id','draft_revision','evidence_links','revision')}
            if any(k in work for k in ('receive_now','begin_now')):
                if action!='accept' or any(type(work[k]) is not bool for k in ('receive_now','begin_now') if k in work):raise Error('Nhận việc / bắt đầu chỉ được xác nhận tại kiểm tra ban đầu')
            if 'handling' in work:
                if action not in ('accept','plan'):raise Error('Đổi phương án bằng cập nhật có lịch sử')
                self.validate_handling(work['handling'])
            work['device_snapshot']={'device_id':snapshot['device_id'],'revision':snapshot['revision'],'data':json.loads(snapshot['data_json']),'state':snapshot['state'],'verified':False}
            from .composition import operation,current_scope,request_scope
            selection=work.pop('operation_scope',None)
            if action=='report':
                from .fault_intake import hold_provenance
                work.pop('hold_from_requests',None)
                work.update(hold_provenance(conn,asset['id']))
                work['composition_scope_snapshot']=operation(work['device_snapshot']['data'],selection,snapshot['revision'])
            else:
                scope=request_scope(conn,req['id']) if req else None
                if selection is not None:
                    if action!='accept' or scope is not None:raise Error('Phạm vi đã chốt theo phiếu.',422)
                    scope=operation(work['device_snapshot']['data'],selection,snapshot['revision'])
                work['composition_scope_snapshot']=scope
                if action in ('release','handover') and not current_scope(work['device_snapshot']['data'],work['composition_scope_snapshot']):raise Error('Cấu thành thay đổi hoặc phạm vi phiếu cũ chưa rõ; cần đối soát trước sử dụng lại / bàn giao',409)
            work['actor_snapshot']={k:actor[k] for k in ('id','name','role','roles','site','authority_ref')}
            work['actor_snapshot']['person_id']=self.person(conn,actor_id)
            if action=='finish':work['participant_person_ids']=[self.person(conn,a) for a in work.get('participants',[]) if isinstance(a,str)]
            work['source_mapping']={'dictionary':'v1.3','original_F01_F02_templates_available':False}
            from .forms import CONTENT_MODEL
            if operational(conn) and (action not in ('correct','complete_f01') or action=='correct' and prior and json.loads(prior['payload_json']).get('content_model')==CONTENT_MODEL):
                work['content_model']=CONTENT_MODEL
                work['source_mapping']={'content_model':CONTENT_MODEL,'template_required':False}
            if action in ('accept','check'):work['inspection_purpose']='BAN_DAU' if action=='accept' else 'SAU_SUA'
            self.validate_source_fields(work)
            for key in ('inspection_started_at','inspection_ended_at'):
                if key in data:work[key]=data[key]
            from .forms import enabled as forms_enabled,prepare,freeze
            if work.get('content_model')==CONTENT_MODEL and action=='accept':
                from .forms import inspection_participants
                inspection_participants(self,conn,actor_id,work,asset,wo,purpose=work['inspection_purpose'],request_id=req['id'])
            if work.get('content_model')!=CONTENT_MODEL and forms_enabled(conn):prepare(self,conn,actor,action,work,asset,req,wo,refs)
            if action=='report' and actor.get('operational'):
                from .department import Department
                from .fault_intake import route_report
                dept=Department(Registry(self.s.db_path,self.s.storage))
                device=dept.r._device(conn,actor,snapshot['device_id'])
                required(work,'symptom','impact')
                safety=work.get('safety') is True or work.get('category')=='safety'
                if safety:work['safety']=True
                info={'description':work['symptom'],'impact':work['impact'],'safety':safety,'site':device['data'].get('site'),
                      'requires_specialized':safety,'composition_scope_snapshot':work.get('composition_scope_snapshot')}
                observed=timestamp(work['occurred_at']) if work.get('occurred_at') else None
                if observed and datetime.fromisoformat(observed)>dept.clock():
                    raise Error('Thời điểm sự việc không được ở tương lai')
                diverted=route_report(dept,conn,actor,device,device['data']['using_department_id'],info,observed)
                if diverted:
                    if refs:raise Error('Đã có phiếu mở. Bổ sung tệp trên đúng phiếu; bản nháp vẫn được giữ.',409)
                    if data.get('draft_id'):conn.execute('UPDATE repair_drafts SET confirmed=1 WHERE id=?',(data['draft_id'],))
                    return {**diverted,'id':diverted['event_id'],'asset_id':asset['id'],'status':'CHO_PHAN_LOAI'}
            result=self.apply(conn,actor,action,entity,work,asset,req,wo,refs)
            from .presentation import freeze_work_labels
            work['presentation_snapshot']=freeze_work_labels(conn,work,actor_id,wo['assigned_to'] if action=='handover' and wo else None)
            if result.get('form_id'):freeze(work,result['form_id'],req['id'] if req else result['id'],wo['id'] if wo else result.get('id') if action=='accept' else None,result.get('repair_revision'))
            # Commit content, confirmation, links and state together through Registry._write.
            audit(conn,actor_id,{'report':'F01_BAO_HONG','accept':'ACCEPT'}.get(action,action.upper()),result.get('event_entity',entity),wo or req,{**work,**result,'asset_id':asset['id']})
            seq=conn.execute('SELECT MAX(seq) FROM audit').fetchone()[0]
            context=self.s.event_context(conn,actor,seq)
            form_id=result.get('form_id')
            if form_id:
                conn.execute('INSERT INTO repair_forms VALUES(?,?,?,?,?,?,?,?,?,?,?)',(form_id,context['request_id'],context['wo_id'],result.get('form_stage',action),result.get('repair_revision'),actor_id,now(),js(work),seq,result.get('predecessor_id'),work.get('correction_reason')))
            for ref in refs:
                link=Registry(self.s.db_path,self.s.storage)._link_repair_file(conn,actor,{'repair_context':context,'metadata':{'source_ref':ref['source_ref']}},ref['document_id'],ref['version_id'])
                if form_id:conn.execute('INSERT INTO repair_form_files VALUES(?,?,?,?)',(form_id,link['repair_link_id'],ref['document_id'],ref['version_id']))
            if action=='accept' and work.get('begin_now') is True:
                starter=self.s.actor(conn,actor_id,'start');self.s.asset(conn,starter,asset['id'],True,'start')
                current=decode(conn.execute('SELECT * FROM work_orders WHERE id=?',(result['id'],)).fetchone())
                started={k:work[k] for k in ('safety_notes','method_ref','safe_confirmed','actor_snapshot','device_snapshot','composition_scope_snapshot','source_mapping')}
                if work.get('content_model')==CONTENT_MODEL:started['content_model']=CONTENT_MODEL
                started['started_at']=now()
                start_result=self.apply(conn,starter,'start',current['id'],started,asset,req,current,[])
                audit(conn,actor_id,'START',current['id'],current,{**started,**start_result,'asset_id':asset['id']})
                start_seq=conn.execute('SELECT MAX(seq) FROM audit').fetchone()[0]
                conn.execute('INSERT INTO repair_forms VALUES(?,?,?,?,?,?,?,?,?,?,?)',(start_result['form_id'],req['id'],current['id'],'start',current['repair_revision'],actor_id,now(),js(started),start_seq,None,None))
                from .assignment import task
                if task(conn,req['id']):conn.execute('INSERT INTO assignment_updates(request_id,actor_id,person_id,at,kind,content,next_action) VALUES(?,?,?,?,?,?,?)',(req['id'],actor_id,self.person(conn,actor_id),now(),'work',LABELS['start'],started['safety_notes']))
                result.update(status=start_result['status'],started_at=started['started_at'],start_event_seq=start_seq)
            if data.get('draft_id'):conn.execute('UPDATE repair_drafts SET confirmed=1 WHERE id=?',(data['draft_id'],))
            if action=='handover' and result.get('handover_id'):
                current=decode(conn.execute('SELECT * FROM work_orders WHERE id=?',(wo['id'],)).fetchone())
                blockers=self.closure_blockers(conn,actor,current)
                if not blockers:self.close(conn,actor,current);result['status']='DONG'
                else:result['closure_blockers']=blockers
            if action=='report':
                from .assignment import route
                route(conn,self.s,result['id'],actor_id)
                if actor.get('operational') and safety:
                    dept.event(conn,actor,device['device_id'],result['id'],device['data']['using_department_id'],'problem',info,work.get('occurred_at'))
            from .fault_intake import preserve_hold
            preserve_hold(conn,asset['id'])
            if action in ('start','finish'):
                from .assignment import task
                if task(conn,req['id']):conn.execute('INSERT INTO assignment_updates(request_id,actor_id,person_id,at,kind,content,next_action) VALUES(?,?,?,?,?,?,?)',(req['id'],actor_id,self.person(conn,actor_id),now(),'work',LABELS[action],work.get('work_done') or work.get('safety_notes') or LABELS[action]))
            return {**result,**context,'asset_id':asset['id']}
        return Registry(self.s.db_path,self.s.storage)._write(actor_id,lambda c,a:self.permission(c,a,action,entity),'REPAIR_'+action,payload,change,
            lambda conn,actor:self.replay_guard(conn,actor,action,entity,payload))

    @staticmethod
    def validate_source_fields(data):
        from .form_rules import f01
        data.update(f01(data))
        for key in ('page_count','attachment_count','copy_count'):
            if key in data:
                value=data[key]
                if isinstance(value,str) and value.isdigit():value=int(value)
                if type(value)!=int or value<0:raise Error('Trường số phải là số nguyên không âm: '+key)
                data[key]=value
        for key in ('inspection_started_at','inspection_ended_at','checked_at'):
            if data.get(key):data[key]=timestamp(data[key])
        if data.get('inspection_started_at') and data.get('inspection_ended_at') and datetime.fromisoformat(data['inspection_started_at'])>datetime.fromisoformat(data['inspection_ended_at']):
            raise Error('Thời điểm kết thúc kiểm tra phải sau thời điểm bắt đầu')

    def apply(self,conn,actor,action,entity,data,asset,req,wo,refs):
        aid=actor['id'];result={'id':entity}
        if action=='complete_f01':
            previous=conn.execute("SELECT id FROM repair_forms WHERE request_id=? AND stage='report' ORDER BY rowid DESC LIMIT 1",(req['id'],)).fetchone()
            if not previous:raise Error('Thiếu báo ban đầu để hoàn thiện',409)
            source=conn.execute('SELECT payload_json FROM repair_forms WHERE id=?',(previous[0],)).fetchone()
            if json.loads(source[0]).get('form_complete'):raise Error('F01 đã xác nhận; dùng Đính chính với lý do để giữ bản gốc',409)
            data['correction_reason']='Hoàn thiện thông tin từ báo ban đầu, không sửa bản gốc'
            conn.execute('UPDATE requests SET reporter_id=?,unit_label=?,revision=revision+1 WHERE id=?',(data['reporter_id'],data['requesting_department'],req['id']))
            return {'id':req['id'],'event_entity':req['id'],'form_id':new_id('F01'),'form_stage':'report','predecessor_id':previous[0],'status':req['status']}
        if action=='report':
            required(data,'symptom','impact')
            observed=timestamp(data['occurred_at']) if data.get('occurred_at') else None
            if observed is None and next(r for r in conn.execute('PRAGMA table_info(requests)') if r['name']=='occurred_at')['notnull']:raise Error('Báo thiếu giờ cần DB tại khoa đã cấu hình nhận báo ban đầu',409)
            rid=new_id('REQ');unit='Khoa kiểm thử '+str(actor['site'])+' · KIỂM THỬ'
            if actor.get('operational'):
                department_id=(data.get('device_snapshot') or {}).get('data',{}).get('using_department_id')
                department=conn.execute("SELECT name FROM catalog_records WHERE id=? AND kind='department'",(department_id,)).fetchone()
                unit=department['name'] if department else department_id
            conn.execute('INSERT INTO requests(id,asset_id,status,reporter_id,unit_label,symptom,impact,occurred_at,created_at) VALUES(?,?,?,?,?,?,?,?,?)',(rid,asset['id'],'MOI_BAO',aid,unit,data['symptom'],data['impact'],observed,now()))
            conn.execute("UPDATE assets SET sim_state=CASE WHEN sim_state='CACH_LY' THEN sim_state ELSE 'DUNG_SU_DUNG' END,revision=revision+1 WHERE id=?",(asset['id'],))
            return {'id':rid,'event_entity':rid,'form_id':rid,'status':'MOI_BAO'}
        if action=='accept':
            required(data,'risk','containment','initial_notes','warranty','priority','assigned_to','plan','safety_notes','method_ref')
            if department_specialized_required(conn,req['id']) and data.get('post_repair_path')!='SPECIALIZED':raise Error('Báo có dấu hiệu mất an toàn cần luồng kiểm tra chuyên biệt; không hạ thành luồng hai bên',409)
            priorities=('THUONG','KHAN') if actor.get('operational') else ('THUONG_MO_PHONG','KHAN_MO_PHONG')
            if data['risk'] not in ('THAP','TRUNG_BINH','CAO') or data['priority'] not in priorities:raise Error('Risk / priority invalid')
            if data.get('safe_confirmed') is not True:raise Error('Thiếu điều kiện an toàn đã xác nhận')
            path=data.get('post_repair_path','UNCONFIRMED')
            if path not in ('UNCONFIRMED','SPECIALIZED','TWO_PARTY'):raise Error('Phân loại kiểm tra sau sửa không hợp lệ')
            if path=='TWO_PARTY':
                required(data,'post_repair_basis')
                if not self.two_party_available(conn) or data['risk'] not in ('THAP','TRUNG_BINH') or not data.get('handling') or 'ASSESSMENT' in data['handling']['needs']:raise Error('Chưa đủ căn cứ cho luồng hai bên; giữ kiểm tra chuyên biệt',409)
                data['two_party_rule']='TECHNICAL_CONFIRMATION_AND_DEPARTMENT_RECEIPT'
            if data['risk']=='CAO' and data.get('isolated') is not True:raise Error('Nguy cơ cao cần cách ly')
            if not conn.execute("SELECT 1 FROM repair_forms WHERE id=? AND stage='report'",(req['id'],)).fetchone():raise Error('Thiếu nội dung báo hỏng đã lưu',409)
            from .assignment import task,config
            assigned=task(conn,req['id'])
            if config(conn).get('enabled') and assigned and not assigned['acknowledged_at']:raise Error('Cần xác nhận nhận việc trước hoặc cùng kiểm tra ban đầu',409)
            if config(conn).get('enabled') and assigned and assigned['lead_id']!=data['assigned_to']:raise Error('Chọn đúng người chủ trì; thay người tại Việc nhóm để giữ lịch sử bàn giao',409)
            if data.get('handling',{}).get('route')=='QUICK' and data['risk']=='CAO':raise Error('Nguy cơ cao cần phương án phức tạp và kiểm soát phù hợp',409)
            technician=self.s.actor(conn,data['assigned_to'],'finish');self.s.asset(conn,technician,asset['id'],True,'finish')
            iid=new_id('TECH-ACCEPT' if data.get('content_model')=='work-content-v1' else 'F02-BD');wid=new_id('WO')
            conn.execute('INSERT INTO inspections(id,request_id,purpose,result,checker_id,checklist_json,evidence,recorded_at) VALUES(?,?,?,?,?,?,?,?)',(iid,req['id'],'BAN_DAU',data.get('result','CAN_SUA'),aid,js(data),data['initial_notes'],now()))
            conn.execute('INSERT INTO work_orders(id,request_id,asset_id,status,assigned_to,created_at) VALUES(?,?,?,?,?,?)',(wid,req['id'],asset['id'],'DA_GIAO',technician['id'],now()))
            conn.execute("UPDATE requests SET status='DANG_XU_LY',triage_json=?,initial_check_id=?,revision=revision+1 WHERE id=?",(js(data),iid,req['id']))
            conn.execute("UPDATE assets SET sim_state=? WHERE id=?",('CACH_LY' if data['risk']=='CAO' else 'DUNG_SU_DUNG',asset['id']))
            return {'id':wid,'event_entity':wid,'form_id':iid,'inspection_id':iid,'status':'DA_GIAO'}
        if action=='plan':
            required(data,'reason','notes')
            escalating=bool({'post_repair_path','post_repair_basis'}&set(data))
            old=self.handling(conn,wo)
            if escalating:
                if data.get('post_repair_path')!='SPECIALIZED':raise Error('Cập nhật phương án chỉ được chuyển sang kiểm tra chuyên biệt; không hạ yêu cầu đã lưu',409)
                self.specialist_actor(conn,aid,wo)
                previous=self.return_classification(conn,wo)
                if not self.two_party(conn,wo):raise Error('Chỉ chuyển phiếu đã xác định hai bên; hồ sơ chưa rõ hoặc chuyên biệt giữ nguyên yêu cầu',409)
                if 'handling' not in data and old:
                    data['handling']=old;self.validate_handling(data['handling'])
                data['post_repair_basis']=data.get('post_repair_basis') or data['notes']
                required(data,'post_repair_basis')
                data['transition_snapshot']={'kind':'SPECIALIZED_ESCALATION','from_path':'TWO_PARTY','path':'SPECIALIZED','prior_form_id':previous['id'],'initial_form_id':req['initial_check_id'],'basis':data['post_repair_basis']}
                self.invalidate(conn,wo,actor,'Kỹ thuật ghi yêu cầu kiểm tra chuyên biệt mới')
            if wo['status']=='CHO_BAN_GIAO':
                finish=self.latest_finish(conn,wo)
                if not escalating or data.get('handling')!=old or not finish or finish['repair_revision']!=wo['repair_revision']:
                    raise Error('Sau hoàn tất chỉ ghi yêu cầu chuyên biệt mới, giữ nguyên phương án và kết quả sửa đã xác nhận',409)
            if 'handling' not in data:raise Error('Cần phương án và công việc hiện tại')
            if data['handling']['route']=='QUICK' and (req.get('triage') or {}).get('risk')=='CAO':raise Error('Đánh giá ban đầu nguy cơ cao cần giữ phương án phức tạp',409)
            if old and (old['route']=='COMPLEX' and data['handling']['route']=='QUICK' or not (set(old['needs'])&{'SUPPLIER','PURCHASE'})<=set(data['handling']['needs'])):
                dispatcher=self.s.actor(conn,aid,'assign');self.s.asset(conn,dispatcher,asset['id'],True,'assign')
                if not refs:raise Error('Giảm nhu cầu hỗ trợ / mua sắm cần bằng chứng đã lưu',409)
            result.update(form_id=new_id('WO-PLAN'),repair_revision=wo['repair_revision']);status='CHO_KIEM_TRA' if wo['status']=='CHO_BAN_GIAO' else wo['status']
        elif action=='start':
            required(data,'safety_notes','method_ref','started_at')
            from .assignment import can_work
            if wo['assigned_to']!=aid and not can_work(conn,self.s,aid,wo['request_id']):raise Error('Chưa được giao WO này',403)
            if data.get('safe_confirmed') is not True:raise Error('Thiếu xác nhận điều kiện bắt đầu an toàn')
            started=timestamp(data['started_at'])
            if datetime.fromisoformat(started)>datetime.now(timezone.utc) or datetime.fromisoformat(started)<datetime.fromisoformat(wo['created_at']):raise Error('Giờ bắt đầu phải từ khi giao việc đến hiện tại')
            if 'started_at' in wo:
                if wo['started_at']:raise Error('Đã bắt đầu sửa; tải lại',409)
                conn.execute('UPDATE work_orders SET started_at=? WHERE id=?',(started,entity))
            result.update(form_id=new_id('WO-START'),repair_revision=wo['repair_revision']);status='DANG_SUA'
        elif action=='finish':
            if department_specialized_required(conn,req['id']) and self.two_party(conn,wo):raise Error('Có báo an toàn mới; chuyển phương án sang kiểm tra chuyên biệt trước khi hoàn tất',409)
            transitioning=wo['status']=='CHO_KIEM_TRA'
            if transitioning:
                reason=self.legacy_transition_reason(conn,wo)
                if reason:raise Error(reason,409)
                previous=self.latest_finish(conn,wo)
                if data.get('transition_from_form_id')!=previous['id']:raise Error('Bản hoàn tất cũ đã đổi; tải lại trước khi chuyển tiếp',409)
                required(data,'post_repair_basis','safety_basis')
                path=data.get('post_repair_path')
                if path not in ('TWO_PARTY','SPECIALIZED'):raise Error('Phải xác định rõ yêu cầu kiểm tra sau sửa; chưa rõ thì chưa chuyển tiếp',409)
                from .composition import current_scope
                if not current_scope(data['device_snapshot']['data'],data.get('composition_scope_snapshot')):raise Error('Phạm vi thiết bị/hồ sơ cũ đã đổi hoặc chưa rõ; cần đối soát',409)
                initial=conn.execute('SELECT payload_json FROM repair_forms WHERE id=?',(req['initial_check_id'],)).fetchone()
                initial=json.loads(initial[0]);handling=self.handling(conn,wo)
                if path=='TWO_PARTY':
                    if initial.get('risk') not in ('THAP','TRUNG_BINH') or not handling or handling['stage']!='REPAIR' or 'ASSESSMENT' in handling['needs']:raise Error('Chưa đủ căn cứ bỏ kiểm tra chuyên biệt; không tự phân loại cơ bản',409)
                    data['two_party_rule']='TECHNICAL_CONFIRMATION_AND_DEPARTMENT_RECEIPT'
                data['transition_snapshot']={'prior_form_id':previous['id'],'prior_repair_revision':previous['repair_revision'],'initial_form_id':req['initial_check_id'],'path':path,'basis':data['post_repair_basis']}
                if data.get('technical_ready') is not True:raise Error('Chuyển tiếp cần kỹ thuật xác nhận kết quả thực tế mới trong phạm vi sửa chữa',409)
            elif 'transition_from_form_id' in data:raise Error('Chỉ chuyển tiếp hồ sơ cũ đang chờ kiểm tra, chưa phân loại',409)
            is_two_party=self.two_party(conn,wo) or data.get('two_party_rule')=='TECHNICAL_CONFIRMATION_AND_DEPARTMENT_RECEIPT'
            handling=self.handling(conn,wo)
            optional_files=is_two_party and data.get('content_model')=='work-content-v1' and handling and not set(handling['needs'])&{'SUPPLIER','PURCHASE','ASSESSMENT'}
            data['attachment_requirement']='OPTIONAL' if optional_files else 'REQUIRED'
            required(data,'diagnosis','work_done','result','materials_reason','completed_at');timestamp(data['completed_at'])
            if not optional_files:required(data,'evidence')
            if datetime.fromisoformat(timestamp(data['completed_at']))>datetime.now(timezone.utc):raise Error('Thời điểm hoàn tất không được nằm trong tương lai')
            start=wo.get('started_at')
            if 'started_at' in wo and not start:raise Error('Chưa ghi nhận nhận / bắt đầu sửa',409)
            if start and datetime.fromisoformat(timestamp(data['completed_at']))<datetime.fromisoformat(start):raise Error('Giờ hoàn tất không trước giờ bắt đầu')
            if data.get('baseline_unchanged') is not True:raise Error('Thay baseline cần quy trình thay đổi riêng')
            people=data.get('participants')
            if not isinstance(people,list) or not people or len(people)!=len(set(people)) or aid not in people:raise Error('Cần đầy đủ người tham gia sửa, gồm người ghi hoàn tất')
            for person in people:self.s.asset(conn,self.s.actor(conn,person,'finish' if actor.get('operational') else 'read'),asset['id'],True,'finish' if actor.get('operational') else 'read')
            if any(not self.person(conn,p) for p in people):raise Error('Chưa xác minh danh tính mọi người tham gia sửa',409)
            if not refs and not optional_files:raise Error('Thiếu bằng chứng sửa chữa đã lưu và liên kết theo yêu cầu chuyên biệt',409)
            if handling:
                data['handling_snapshot']=handling
                data['handling_evidence']=self.handling_evidence(data,handling,refs)
            if is_two_party:
                required(data,'safety_basis')
                if data.get('technical_ready') is not True:raise Error('Kỹ thuật cần xác nhận máy hoạt động và đủ điều kiện bàn giao; còn vấn đề thì tiếp tục xử lý',409)
                if not self.two_party_available(conn):raise Error('Căn cứ luồng hai bên đã đổi; cần đối soát',409)
            self.invalidate(conn,wo,actor,'Căn cứ sửa chữa được ghi lại')
            revision=wo['repair_revision']+1
            conn.execute("UPDATE work_orders SET repair_json=?,repair_actor=?,repair_revision=?,requirements_json='[]' WHERE id=?",(js(data),aid,revision,entity))
            result.update(form_id=new_id('F04'),repair_revision=revision);status='CHO_BAN_GIAO' if is_two_party else 'CHO_KIEM_TRA'
        elif action=='check':
            if self.two_party(conn,wo):raise Error('Luồng hai bên không sinh F02 sau sửa thay cho kết quả kỹ thuật thực tế',409)
            required(data,'evidence','result')
            if not data.get('source_template_version') or data['result']=='DAT':required(data,'checklist_ref')
            if not self.independent(conn,aid,self.participants(conn,wo)):raise Error('Danh tính người kiểm tra đã tham gia sửa chữa hoặc chưa được xác minh',403)
            if data.get('content_model')=='work-content-v1':
                from .forms import inspection_participants
                inspection_participants(self,conn,aid,data,asset,wo,request_id=req['id'])
            from .auth import checklist
            approved_checklist=checklist(conn)
            items=data.get('checklist')
            if not isinstance(items,list) or len(items)!=len(approved_checklist) or {i.get('key') for i in items if isinstance(i,dict)}!={i['key'] for i in approved_checklist}:raise Error('Thiếu hạng mục kiểm tra')
            for item in items:
                required(item,'notes')
                if item.get('result') not in ('DAT','KHONG_DAT','CHUA_KIEM_TRA'):raise Error('Kết quả kiểm tra không hợp lệ')
            expected=data['result'] if data.get('source_template_version') else 'DAT' if all(i['result']=='DAT' for i in items) else 'KHONG_DAT'
            if data['result']!=expected:raise Error('Kết luận phải khớp từng kết quả thực tế')
            if not refs and (not data.get('source_template_version') or expected=='DAT'):raise Error('Thiếu bằng chứng kiểm tra sau sửa đã lưu',409)
            repair=conn.execute("SELECT * FROM repair_forms WHERE wo_id=? AND stage='finish' ORDER BY rowid DESC LIMIT 1",(entity,)).fetchone()
            blockers=self.form_file_blockers(conn,actor,repair) if repair else ['Thiếu nhật ký sửa']
            if blockers and expected=='DAT':raise Error('; '.join(blockers),423 if any('chưa lưu an toàn' in b for b in blockers) else 409)
            self.invalidate(conn,wo,actor,'Có F02 sau sửa mới')
            iid=new_id('TECH-CHECK' if data.get('content_model')=='work-content-v1' else 'F02-SS')
            from .auth import workflow_settings
            scope='BASIC_MANAGEMENT_RECORD' if actor.get('operational') and workflow_settings(conn,'repair_policy')['mode']=='BASIC_MANAGEMENT' else 'OPERATIONAL_APPROVED_POLICY' if actor.get('operational') else 'KIEM_THU_CHUA_XAC_MINH'
            conn.execute('INSERT INTO inspections(id,wo_id,request_id,purpose,repair_revision,result,checker_id,checklist_json,evidence,recorded_at) VALUES(?,?,?,?,?,?,?,?,?,?)',(iid,entity,wo['request_id'],'SAU_SUA',wo['repair_revision'],expected,aid,js({'ref':data['checklist_ref'],'scope':scope,'items':items}),data['evidence'],now()))
            conn.execute("UPDATE work_orders SET requirements_json='[]' WHERE id=?",(entity,))
            result.update(form_id=iid,inspection_id=iid,repair_revision=wo['repair_revision']);status='CHO_DUYET' if expected=='DAT' else 'DANG_SUA'
        elif action=='release':
            if self.two_party(conn,wo):raise Error('Luồng hai bên không sinh quyết định sử dụng hoặc chữ ký thay',409)
            required(data,'decision','rationale','authority_ref')
            if not actor['authority_ref'] or actor['authority_ref']!=data['authority_ref']:raise Error('Căn cứ ủy quyền không khớp với quyền quyết định sử dụng lại tại khoa và cơ sở này' if actor.get('operational') else 'Thiếu căn cứ quyền quyết định KIỂM THỬ',403)
            check=self.latest_check(conn,wo)
            if not self.independent(conn,aid,self.participants(conn,wo)|self.check_people(conn,check)):raise Error('Danh tính người sửa / kiểm tra không tự quyết định',403)
            if data['decision'] not in (('CHO_PHEP' if actor.get('operational') else 'CHO_PHEP_MO_PHONG'),'TU_CHOI'):raise Error('Quyết định không hợp lệ')
            blockers=self.technical_blockers(conn,actor,wo)
            if data['decision']==('CHO_PHEP' if actor.get('operational') else 'CHO_PHEP_MO_PHONG') and blockers:raise Error('; '.join(blockers),423 if any('chưa lưu an toàn' in b for b in blockers) else 409)
            if not check or check['repair_revision']!=wo['repair_revision']:raise Error('Thiếu kiểm tra sau sửa hiện hành',409)
            if data['decision']=='TU_CHOI':
                required(data,'required_work','owner','next_at');self.s.actor(conn,data['owner']);timestamp(data['next_at'],True)
                if data.get('return_to') not in ('repair','check','documents'):raise Error('Chọn việc cần bổ sung / kiểm tra / sửa lại')
            rid=new_id('REL')
            conn.execute('INSERT INTO releases VALUES(?,?,?,?,?,?,?,?,?)',(rid,entity,check['id'],data['decision'],aid,actor['authority_ref'],data['rationale'],now(),0 if actor.get('operational') else 1))
            result.update(release_id=rid,form_id=rid,repair_revision=wo['repair_revision'])
            status='CHO_BAN_GIAO'
            if data['decision']=='TU_CHOI':
                status={'repair':'DANG_SUA','check':'CHO_KIEM_TRA','documents':'CHO_DUYET'}[data['return_to']]
                conn.execute('UPDATE work_orders SET requirements_json=? WHERE id=?',(js([data['required_work']]),entity))
        elif action=='handover':
            # Legacy clients retain their recorded notes; the new UI sends a factual receipt choice.
            receipt=data.get('receipt_status');explicit_receipt=receipt is not None
            if receipt is None and not self.two_party(conn,wo):
                required(data,'notes');receipt='PROBLEM' if data.get('technical_fault') else 'NORMAL'
            if receipt not in ('NORMAL','PROBLEM'):raise Error('Chọn máy hoạt động bình thường hoặc còn vấn đề')
            data['receipt_status']=receipt
            if not self.independent(conn,aid,self.participants(conn,wo)):raise Error('Khoa và kỹ thuật phải xác nhận bằng hai người thực tế',403)
            if not actor.get('operational') and actor['site']!=asset['site']:raise Error('Khoa nhận phải đúng cơ sở kiểm thử',403)
            finish=self.latest_finish(conn,wo)
            if (explicit_receipt or data.get('technical_form_id') is not None) and (not finish or data.get('technical_form_id')!=finish['id']):raise Error('Xác nhận kỹ thuật đã đổi; tải lại trước khi tiếp nhận',409)
            if self.two_party(conn,wo) and (not finish or data.get('technical_form_id')!=finish['id']):raise Error('Cần đối chiếu đúng xác nhận kỹ thuật hiện hành',409)
            data['technical_confirmation_id']=finish['id'] if finish else None
            hid=new_id('BG');result.update(form_id=hid,repair_revision=wo['repair_revision'])
            if receipt=='PROBLEM':
                required(data,'technical_fault');self.invalidate(conn,wo,actor,data['technical_fault'])
                conn.execute('UPDATE work_orders SET requirements_json=? WHERE id=?',(js([data['technical_fault']]),entity))
                status='DANG_SUA';result['handover_stopped']=True
            else:
                if data.get('technical_fault'):raise Error('Còn vấn đề phải chọn chưa tiếp nhận')
                release_id=None
                if self.two_party(conn,wo):self.two_party_basis(conn,actor,wo)
                else:release_id=self.valid_release(conn,actor,wo)['id']
                data['notes']=data.get('notes') or 'Máy hoạt động bình thường; khoa đồng ý tiếp nhận'
                conn.execute('INSERT INTO handovers VALUES(?,?,?,?,?,?,?)',(hid,entity,release_id,aid,asset['source_department'] if actor.get('operational') else 'Khoa kiểm thử '+actor['site'],data['notes'],now()))
                result.update(handover_id=hid,form_id=hid,repair_revision=wo['repair_revision']);status='CHO_HO_SO'
        elif action=='wait':
            required(data,'reason','owner','next_step');self.s.actor(conn,data['owner'])
            if data.get('next_at_unconfirmed') is True:
                if data.get('next_at'):raise Error('Mốc chờ chưa xác nhận phải để trống')
            else:required(data,'next_at');timestamp(data['next_at'],True)
            if data.get('waiting_for') is not None and data['waiting_for'] not in ('INFORMATION','ASSIGNMENT','SUPPLIER','CONCLUSION','APPROVAL','PURCHASE','PARTS','REPAIR','CHECK','OTHER'):raise Error('Loại chờ không hợp lệ')
            conn.execute('UPDATE work_orders SET wait_json=?,previous_status=? WHERE id=?',(js({**data,'active':True}),wo['status'],entity));status='CHO'
        elif action=='resume':
            required(data,'reason');status=wo['previous_status']
            if status not in ('DA_GIAO','DANG_SUA','CHO_KIEM_TRA'):raise Error('Không có công việc chờ hợp lệ',409)
            conn.execute('UPDATE work_orders SET wait_json=? WHERE id=?',(js({**wo['wait'],'active':False,'resume_reason':data['reason']}),entity))
        elif action=='reopen':
            required(data,'reason')
            other=conn.execute("SELECT id FROM requests WHERE asset_id=? AND status<>'DONG' AND id<>?",(asset['id'],req['id'])).fetchone()
            if other:raise Error('Có hồ sơ khác đang mở',409)
            self.invalidate(conn,wo,actor,data['reason']);status='DA_GIAO' if self.two_party(conn,wo) else 'CHO_KIEM_TRA' if data.get('return_to')=='check' else 'DANG_SUA'
            if 'started_at' in wo and status in ('DA_GIAO','DANG_SUA'):conn.execute('UPDATE work_orders SET started_at=NULL WHERE id=?',(entity,))
            conn.execute("UPDATE requests SET status='DANG_XU_LY',revision=revision+1 WHERE id=?",(req['id'],))
        elif action=='supplement':
            required(data,'notes')
            if data.get('technical_change') is True:
                self.invalidate(conn,wo,actor,'Bổ sung làm thay đổi căn cứ kỹ thuật: '+data['notes']);status='DANG_SUA' if self.two_party(conn,wo) else 'CHO_KIEM_TRA'
            else:
                status=wo['status'];conn.execute("UPDATE work_orders SET requirements_json='[]' WHERE id=?",(entity,))
        elif action=='correct':
            is_two_party=self.two_party(conn,wo)
            required(data,'predecessor_id','correction_reason')
            prior=self.correction_source(conn,actor,asset,req,data['predecessor_id'])
            other=conn.execute("SELECT 1 FROM requests WHERE asset_id=? AND status<>'DONG' AND id<>?",(asset['id'],req['id'])).fetchone()
            if other:raise Error('Có hồ sơ khác đang mở; cần đối soát trước đính chính',409)
            required(data,'corrected_content')
            original=json.loads(prior['payload_json'])
            if original.get('content_model')=='work-content-v1':
                for key,value in original.items():data.setdefault(key,value)
            from .forms import amend
            if original.get('source_template_version'):amend(self,conn,actor,data,original,asset,wo,refs)
            data['original_snapshot']=original
            if wo:self.invalidate(conn,wo,actor,'Đính chính căn cứ: '+data['correction_reason'])
            fid=new_id('DINH-CHINH')
            if prior['stage'] in ('accept','check'):
                source=conn.execute('SELECT * FROM inspections WHERE id=?',(prior['id'],)).fetchone()
                if not source:raise Error('Mất bản kiểm tra nguồn cần đính chính',409)
                content=data if original.get('source_template_version') else {'original':json.loads(source['checklist_json']),'correction':data['corrected_content'],'reason':data['correction_reason']}
                conn.execute('INSERT INTO inspections(id,wo_id,request_id,purpose,repair_revision,result,checker_id,checklist_json,evidence,recorded_at) VALUES(?,?,?,?,?,?,?,?,?,?)',(fid,source['wo_id'],source['request_id'],source['purpose'],source['repair_revision'],data.get('result',source['result']),aid,js(content),source['evidence'],now()))
                if prior['stage']=='accept':conn.execute('UPDATE requests SET initial_check_id=?,revision=revision+1 WHERE id=?',(fid,req['id']))
            result.update(form_id=fid,form_stage=prior['stage'],predecessor_id=prior['id'],repair_revision=source['repair_revision'] if prior['stage'] in ('accept','check') else None)
            if not wo:
                return {**result,'status':req['status'],'event_entity':req['id'],'request_id':req['id'],'wo_id':None}
            conn.execute("UPDATE requests SET status='DANG_XU_LY',revision=revision+1 WHERE id=?",(req['id'],))
            status='DANG_SUA' if is_two_party else 'CHO_KIEM_TRA'
        else:raise Error('Công việc không hợp lệ')
        conn.execute('UPDATE work_orders SET status=?,revision=revision+1 WHERE id=?',(status,entity))
        sim={'CHO_KIEM_TRA':'CHO_KIEM_TRA','CHO_DUYET':'CHO_QUYET_DINH','CHO_BAN_GIAO':'CHO_NHAN','CHO_HO_SO':'CHO_HO_SO'}.get(status,'DUNG_SU_DUNG')
        conn.execute('UPDATE assets SET sim_state=? WHERE id=?',(sim,asset['id']))
        return {**result,'status':status}
