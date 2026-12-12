"""Proposed F01/F02: frozen sources and Word export using the existing registry."""
import copy
import hashlib
import io
import json
from pathlib import Path
from zipfile import ZipFile, ZIP_DEFLATED
from lxml import etree as E
from .db import js
from .service import Error, CHECKLIST, required
from .auth import operational,checklist,require_policy
from .form_rules import f01, f02

ROOT=Path(__file__).resolve().parent.parent
CONTENT_MODEL='work-content-v1'
OWNED={'presentation_snapshot','composition_scope_snapshot','device_snapshot','actor_snapshot','people_snapshot','using_department_snapshot','document_id','document_snapshot_id','source_template_version','source_mapping','form_complete','signature_status','signature_evidence','signed_at','evidence_versions','institution_name','linked_f01','postrepair_inspection_id','repair_revision','missing_completion_fields','handling_snapshot','handling_evidence'}
W='http://schemas.openxmlformats.org/wordprocessingml/2006/main'
OWNED.update({'two_party_rule','technical_confirmation_id','transition_snapshot'})
OWNED.add('content_model')
OWNED.add('attachment_requirement')
NS={'w':W}
def tag(name):return '{'+W+'}'+name

def enabled(c):
    if operational(c):
        from .operational import policy_ready
        if not policy_ready(c,'repair_policy'):return False
        row=c.execute("SELECT value FROM registry_meta WHERE key='repair_policy'").fetchone()
        policy=json.loads(row[0]) if row else {}
        return bool(policy.get('approved') and policy.get('forms_adopted') is True and policy.get('forms_source_ref'))
    return bool(c.execute("SELECT 1 FROM registry_meta WHERE key='forms_proposal_mode' AND value='F01_F02_PROPOSAL_TEST_V1'").fetchone())

def reference_access(service,c,actor,payload):
    """Snapshot ownership never bypasses current document access, even in history."""
    from .registry import Registry
    registry=Registry(service.db_path,service.storage)
    def visit(value):
        if isinstance(value,dict):
            if value.get('document_id') and value.get('version_id'):
                registry._document_access(c,actor,value['document_id'])
                if not c.execute('SELECT 1 FROM document_versions WHERE id=? AND document_id=?',(value['version_id'],value['document_id'])).fetchone():raise Error('Mất phiên bản tài liệu trong snapshot',409)
            for item in value.values():visit(item)
        elif isinstance(value,list):
            for item in value:visit(item)
    visit(payload)

def readable(service,c,actor,payload):
    try:reference_access(service,c,actor,payload);return True
    except Error:return False

def configuration():
    cfg=json.loads((ROOT/'config/f01-f02-templates.json').read_text('utf8'))
    if cfg.get('issuance')!='UNCONFIRMED':raise Error('Phạm vi mẫu đề xuất chưa được xác nhận',409)
    return cfg

def template_bytes(source):
    path=(ROOT/source['path']).resolve()
    if not path.is_relative_to(ROOT/'templates'):raise Error('Nguồn mẫu không hợp lệ',409)
    try:raw=path.read_bytes()
    except OSError:raise Error('Thiếu phiên bản mẫu đã chốt',409)
    if hashlib.sha256(raw).hexdigest()!=source['sha256']:raise Error('Phiên bản mẫu đã thay đổi',409)
    return raw

def person(flow,c,actor,asset,role):
    actual=flow.s.actor(c,actor)
    flow.s.asset(c,actual,asset['id'],True)
    pid=flow.person(c,actor)
    if not pid:raise Error('Chưa xác minh người thực tế: '+role,409)
    row=c.execute("SELECT value FROM registry_meta WHERE key='forms_person_profiles'").fetchone()
    profile=json.loads(row[0]).get(pid) if row else None
    if not profile:raise Error('Thiếu nguồn đơn vị của người thực tế: '+role,409)
    if actual.get('operational') and profile.get('identity_source'):
        flow.file_ready(c,actual,profile['identity_source'],'IDENTITY-'+profile['identity_source']['version_id'])
    return {'actor_id':actor,'person_id':pid,'name':actual['name'],'role':role,
        'organization':profile['organization'],'department_id':profile['department_id'],
        'contact':profile.get('contact'),'source':profile['source'],'signature_status':'UNSIGNED','signed_at':None}

def inspection_participants(flow,c,actor_id,data,asset,wo,original=None,purpose='SAU_SUA',request_id=None):
    """Actual inspection authority is independent of template/profile adoption."""
    source=original if original is not None else data
    if purpose=='BAN_DAU' and 'inspection_people' not in source:return
    recorded_actor=(source.get('actor_snapshot') or {}).get('id',actor_id)
    ids=source.get('inspection_people',[recorded_actor])
    if not isinstance(ids,list) or not ids or any(not isinstance(a,str) or not a for a in ids) or len(set(ids))!=len(ids):
        raise Error('Người kiểm tra thực tế cần danh sách không trùng')
    people=[];repair_people=flow.participants(c,wo)
    for aid in ids:
        permissions=['check'] if purpose=='SAU_SUA' else [flow.permission(c,aid,'accept',request_id),'check']
        for permission in dict.fromkeys(permissions):
            try:
                current=flow.s.actor(c,aid,permission)
                flow.s.asset(c,current,asset['id'],True,permission=permission)
                break
            except Error as exc:
                if exc.status!=403:raise
        else:raise Error('Người kiểm tra không có quyền kỹ thuật hiện hành tại khoa/cơ sở của thiết bị',403)
        pid=flow.person(c,aid)
        if not pid:raise Error('Chưa xác minh danh tính người kiểm tra thực tế',409)
        if purpose=='SAU_SUA' and not flow.independent(c,aid,repair_people):raise Error('Mọi người kiểm tra sau sửa phải độc lập với người sửa',403)
        people.append({'actor_id':aid,'person_id':pid,'name':current['name'],'role':'Nguoi_kiem_tra',
            'signature_status':'UNSIGNED','signed_at':None})
    if len({p['person_id'] for p in people})!=len(people):raise Error('Hai tài khoản đang trỏ cùng người kiểm tra',409)
    if original is not None:
        snapshots=[p for p in original.get('people_snapshot',[]) if p.get('role')=='Nguoi_kiem_tra']
        if not snapshots:
            # Older native records may only prove the submitting person's identity.
            primary=original.get('actor_snapshot') or {}
            snapshots=[{'actor_id':primary.get('id'),'person_id':primary.get('person_id')}]
        if len(snapshots)!=len(people) or {p.get('actor_id') for p in snapshots}!=set(ids):
            raise Error('Thiếu danh tính người kiểm tra nguồn; cần lần kiểm tra mới',409)
        recorded={p['actor_id']:p.get('person_id') for p in snapshots}
        if any(recorded[p['actor_id']]!=p['person_id'] for p in people):raise Error('Danh tính đã thay đổi; cần lần kiểm tra mới',409)
    else:
        data['inspection_people']=list(ids)
        data['people_snapshot']=people

def prepare(flow,c,actor,action,data,asset,req,wo,refs):
    """Recheck current people, scope, source and conditional rules inside the write."""
    if data.get('content_model')==CONTENT_MODEL:return
    if action not in ('report','complete_f01','accept','check','correct'):return
    if action=='report':
        data['form_complete']=False
        data['missing_completion_fields']=[k for k in ('document_date','reported_symptoms','reported_device_state','clinical_impact_reason','priority_requested','reporter_id') if not data.get(k)]
        return
    if action=='correct':return  # handled against the immutable predecessor below
    cfg=configuration()
    if operational(c):
        policy=require_policy(c,'repair_policy')
        if not policy.get('forms_adopted') or not policy.get('forms_source_ref'):raise Error('F01/F02 template adoption source required',409)
        if not policy.get('institution_name'):raise Error('Institution from the approved template policy required',409)
        cfg={**cfg,'institution_name':policy['institution_name']}
    kind='F01' if action=='complete_f01' else 'F02'
    source=cfg['templates'][kind];template_bytes(source)
    device=data['device_snapshot']['data']
    if not device.get('device_name') or not device.get('using_department_id'):raise Error('Thiếu tên thiết bị hoặc khoa sử dụng có nguồn',409)
    # This closes a formal device link, never an early notice. Preserve exact strings.
    if not device.get('asset_code'):raise Error('Chưa có mã tài sản để chốt liên kết hồ sơ chính thức',409)
    dep=c.execute('SELECT name,revision FROM catalog_records WHERE id=? AND kind=?',(device['using_department_id'],'department')).fetchone()
    if not dep:raise Error('Thiếu nguồn khoa sử dụng',409)
    data['using_department_snapshot']={'id':device['using_department_id'],'name':dep['name'],'revision':dep['revision']}
    data['institution_name']=cfg['institution_name']
    data['source_template_version']=copy.deepcopy(source)
    data['source_mapping']={'dictionary':'v1.3','mapping':cfg['mapping'],'templates_available':True,'issued_by_hospital':False}
    if action=='complete_f01':
        known_risk=(req.get('triage') or {}).get('risk')=='CAO' or asset.get('sim_state')=='CACH_LY'
        data.update(f01(data,complete=True,safety=known_risk or data.get('safety_action_required') is True))
        reporter=person(flow,c,data['reporter_id'],asset,'Nguoi_de_nghi')
        data['people_snapshot']=[reporter]
        data['requesting_department']=reporter['organization']
        policy=json.loads(c.execute("SELECT value FROM registry_meta WHERE key='department_policy'").fetchone()[0])
        if policy.get('ordinary_report_approval') is not False:raise Error('Chưa chốt quy trình xác nhận F01; không bỏ cổng lãnh đạo khoa',409)
        if data.get('department_leader_id'):data['people_snapshot'].append(person(flow,c,data['department_leader_id'],asset,'Lanh_dao_khoa'))
    else:
        if action=='accept':
            complete=c.execute("SELECT payload_json FROM repair_forms WHERE request_id=? AND stage='report' ORDER BY rowid DESC LIMIT 1",(req['id'],)).fetchone()
            if not complete or not json.loads(complete[0]).get('form_complete'):raise Error('F01 mới tiếp nhận thông tin; cần hoàn thiện trước bước F02/giao việc',409)
            if data.get('risk')=='CAO':f01(json.loads(complete[0]),complete=True,safety=True)
        purpose='BAN_DAU' if action=='accept' else 'SAU_SUA'
        data.update(f02(data,purpose,[x['key'] for x in checklist(c)] if action=='check' else ()))
        people=[person(flow,c,p,asset,'Nguoi_kiem_tra') for p in data['inspection_people']]
        if action=='check':
            for p in people:
                current=flow.s.actor(c,p['actor_id'],'check')
                flow.s.asset(c,current,asset['id'],True,permission='check')
        if len({p['person_id'] for p in people})!=len(people):raise Error('Hai tài khoản đang trỏ cùng người kiểm tra',409)
        if action=='check' and any(not flow.independent(c,p['actor_id'],flow.participants(c,wo)) for p in people):raise Error('Mọi người kiểm tra sau sửa phải độc lập với người sửa',403)
        data['people_snapshot']=people
        if data.get('department_representative_id'):data['people_snapshot'].append(person(flow,c,data['department_representative_id'],asset,'Dai_dien_khoa'))
        data['checklist']=[{'key':i['key'],'result':i['check_assessment'],'notes':i['check_actual_result']} for i in data['check_items'] if i.get('key') in {x['key'] for x in checklist(c)}]
        data['checklist_ref']='; '.join(dict.fromkeys(i['check_acceptance_source']['source'] for i in data['check_items'] if i.get('check_acceptance_source')))
        data['evidence']=data.get('evidence') or 'Tham chiếu bằng chứng phiên bản đã liên kết'
        data['initial_notes']=data['inspection_conclusion']
        for item in data['check_items']:
            for ref in ([item.get('check_evidence')] if item.get('check_evidence') else [])+([item.get('check_acceptance_source')] if (item.get('check_acceptance_source') or {}).get('document_id') else []):
                if not isinstance(ref,dict) or not ref.get('document_id') or not ref.get('version_id'):raise Error('Bằng chứng cần tham chiếu tài liệu và phiên bản đúng kiểu')
                if not any(r['document_id']==ref['document_id'] and r['version_id']==ref['version_id'] for r in refs):raise Error('Tham chiếu hạng mục chưa liên kết đúng phiên bản/phạm vi',409)
            if item.get('evidence_required') is True and not item.get('check_evidence'):raise Error('Thiếu bằng chứng bắt buộc của hạng mục',409)
        sourceform=c.execute("SELECT id,payload_json FROM repair_forms WHERE request_id=? AND stage='report' ORDER BY rowid DESC LIMIT 1",(req['id'],)).fetchone()
        data['linked_f01']={'document_id':sourceform['id'],'document_number':json.loads(sourceform['payload_json']).get('document_number')}
    # No signatures are fabricated from account names or a workflow click.
    data['form_complete']=True
    data['document_number']=data.get('document_number') or None
    if data['document_number'] and not c.execute("SELECT 1 FROM registry_meta WHERE key='forms_numbering_approved' AND value='YES'").fetchone():raise Error('Chưa có quy tắc cấp số được phê duyệt; không phát hành số hồ sơ',409)
    data['evidence_versions']=copy.deepcopy(refs)

def freeze(data,form_id,request_id,wo_id,repair_revision):
    if not data.get('source_template_version'):return
    data['document_id']=form_id
    data['request_id']=request_id;data['wo_id']=wo_id;data['repair_revision']=repair_revision
    data['document_snapshot_id']='SNAP-'+hashlib.sha256(js(data).encode('utf8')).hexdigest()

def amend(flow,c,actor,data,original,asset,wo,refs):
    changes=data.get('amended_fields')
    allowed={'document_date','reported_symptoms','reported_error_codes','occurrence_context','reported_device_state','reported_state_other','clinical_impact_reason','priority_requested','initial_actions','initial_actions_other','request_content','detected_at','requested_at','inspection_started_at','inspection_ended_at','event_location','check_items','inspection_conclusion'}
    if not isinstance(changes,dict) or not changes or set(changes)-allowed:raise Error('Đính chính cần trường nguồn có cấu trúc; không sửa ID, nguồn người/khoa, mẫu hoặc chữ ký')
    merged={**copy.deepcopy(original),**changes}
    is_f02=bool(original.get('inspection_purpose'))
    f02_fields={'document_date','inspection_started_at','inspection_ended_at','event_location','check_items','inspection_conclusion'}
    if any((k not in f02_fields if is_f02 else k in f02_fields-{'document_date'}) for k in changes):raise Error('Trường đính chính không thuộc loại biểu mẫu nguồn')
    for key in ('document_id','document_snapshot_id','original_snapshot'):merged.pop(key,None)
    if merged.get('inspection_purpose'):
        merged.update(f02(merged,merged['inspection_purpose'],[x['key'] for x in checklist(c)] if merged['inspection_purpose']=='SAU_SUA' else ()))
        for p in merged.get('people_snapshot',[]):
            current=flow.s.actor(c,p['actor_id']);flow.s.asset(c,current,asset['id'],True)
            if flow.person(c,p['actor_id'])!=p['person_id']:raise Error('Danh tính đã thay đổi; cần lần kiểm tra mới',409)
            if p['role']=='Nguoi_kiem_tra' and merged['inspection_purpose']=='SAU_SUA':
                current=flow.s.actor(c,p['actor_id'],'check')
                flow.s.asset(c,current,asset['id'],True,permission='check')
            if p['role']=='Nguoi_kiem_tra' and wo and merged['inspection_purpose']=='SAU_SUA' and not flow.independent(c,p['actor_id'],flow.participants(c,wo)):raise Error('Người kiểm tra đính chính không độc lập',403)
        for item in merged['check_items']:
            for ref in (item.get('check_evidence'),item.get('check_acceptance_source')):
                if ref and ref.get('document_id') and not any(r['document_id']==ref['document_id'] and r['version_id']==ref.get('version_id') for r in refs):raise Error('Bằng chứng/căn cứ đính chính chưa có phiên bản liên kết',409)
            if item.get('evidence_required') is True and not item.get('check_evidence'):raise Error('Thiếu bằng chứng bắt buộc',409)
    else:merged.update(f01(merged,complete=True,safety=merged.get('safety_action_required') is True))
    for key in ('predecessor_id','correction_reason','corrected_content','amended_fields'):merged[key]=data.get(key)
    merged['actor_snapshot']=copy.deepcopy(data['actor_snapshot'])
    merged['evidence_versions']=copy.deepcopy(refs)
    data.clear();data.update(merged)

def postrepair_reference(c,form):
    if form['stage']!='finish':return None
    check=c.execute("SELECT f.id,f.payload_json,i.result FROM inspections i JOIN repair_forms f ON f.id=i.id WHERE i.wo_id=? AND i.repair_revision=? AND i.purpose='SAU_SUA' ORDER BY i.rowid DESC LIMIT 1",(form['wo_id'],form['repair_revision'])).fetchone()
    if not check:return None
    payload=json.loads(check['payload_json'])
    return {'postrepair_inspection_id':check['id'],'document_snapshot_id':payload.get('document_snapshot_id'),'result':check['result'],'repair_revision':form['repair_revision'],'read_through':True}

def export_word(form):
    from .presentation import display_data
    p=display_data(form['payload']);source=p.get('source_template_version')
    if p.get('content_model')==CONTENT_MODEL:return export_content_word(form)
    if not source or not p.get('form_complete'):raise Error('Chưa hoàn thiện bản theo mẫu đề xuất; giữ báo ban đầu/nguồn cũ',409)
    raw=template_bytes(source);kind='F01' if form['stage']=='report' else 'F02'
    with ZipFile(io.BytesIO(raw)) as z:
        tree=E.fromstring(z.read('word/document.xml'));body=tree.find('w:body',NS);nodes=list(body)
        def put(node,value):
            # Preserve paragraph/cell formatting but remove old fields/placeholder text.
            paras=node.findall('w:p',NS) if node.tag==tag('tc') else [node]
            first=paras[0];props=copy.deepcopy(first.find('w:pPr',NS))
            for child in list(first):first.remove(child)
            if props is not None:first.append(props)
            run=E.SubElement(first,tag('r'))
            for i,line in enumerate(str(value or '').split('\n')):
                if i:E.SubElement(run,tag('br'))
                text=E.SubElement(run,tag('t'));text.set('{http://www.w3.org/XML/1998/namespace}space','preserve');text.text=line
            for paragraph in paras[1:]:node.remove(paragraph)
        def cell(table,row,col,value):put(table.findall('w:tr',NS)[row].findall('w:tc',NS)[col],value)
        def paragraph(i,value):put(nodes[i],value)
        device=p['device_snapshot']['data'];dept=p['using_department_snapshot']['name']
        cell(nodes[0],0,0,p['institution_name'].upper())
        table=nodes[6 if kind=='F01' else 8]
        values=[('Tên thiết bị*: '+str(device.get('device_name') or ''),'Mã tài sản**: '+str(device.get('asset_code') or '')),
                ('Model: '+str(device.get('model') or ''),'Số máy (Serial): '+str(device.get('serial_number') or '')),
                ('Khoa/phòng sử dụng*: '+dept,'Vị trí: '+str(device.get('device_location') or ''))]
        for r,pair in enumerate(values):
            for col,value in enumerate(pair):cell(table,r,col,value)
        cell(nodes[2],0,0,'Số hồ sơ**: '+str(p.get('document_number') or ''));cell(nodes[2],0,1,'Ngày lập*: '+p['document_date'])
        people=p.get('people_snapshot',[])
        def personblock(person,label):
            return label+'\n(Ký, ghi rõ họ tên)\nHọ tên: '+str(person.get('name') or '')+'\n\nChữ ký: ____________________\nNgày ký: ____________________\nĐơn vị: '+str(person.get('organization') or '')+('\nLiên hệ: '+person['contact'] if person.get('contact') else '')
        if kind=='F01':
            paragraph(9,'Thời điểm phát hiện (nếu biết): '+str(p.get('detected_at') or ''))
            paragraph(11,'\n'.join(str(p[k]) for k in ('reported_symptoms','reported_error_codes','occurrence_context') if p.get(k)));paragraph(12,'')
            paragraph(13,'Tình trạng*: '+p['reported_device_state']+(' — '+p['reported_state_other'] if p.get('reported_state_other') else ''))
            paragraph(15,p['clinical_impact_reason']);paragraph(16,'')
            paragraph(17,'Mức ưu tiên đề nghị*: '+p['priority_requested'])
            paragraph(20,'; '.join(p.get('initial_actions') or [])+(' — '+p['initial_actions_other'] if p.get('initial_actions_other') else ''))
            paragraph(23,'Yêu cầu bổ sung (nếu có): '+str(p.get('request_content') or ''))
            paragraph(24,'Tài liệu kèm theo: '+'; '.join(r['document_id']+' / '+r['version_id'] for r in p.get('evidence_versions',[])))
            cell(nodes[25],0,0,personblock(people[0],'NGƯỜI BÁO HỎNG*'))
            leader=next((x for x in people if x['role']=='Lanh_dao_khoa'),{})
            cell(nodes[25],0,1,personblock(leader,'LÃNH ĐẠO KHOA/PHÒNG**'))
        else:
            paragraph(4,'Mục đích*: '+('Ban đầu / hiện trạng hư hỏng' if p['inspection_purpose']=='BAN_DAU' else 'Sau sửa chữa'))
            cell(nodes[5],0,0,'F01 liên quan**: '+str(p.get('linked_f01',{}).get('document_number') or '')+'\nID nội bộ: '+str(p.get('linked_f01',{}).get('document_id') or ''))
            cell(nodes[5],0,1,'Mã công việc (WO)**: '+str(p.get('wo_id') or ''))
            paragraph(10,'Địa điểm kiểm tra: '+p['event_location'])
            cell(nodes[11],0,0,'Bắt đầu*: '+p['inspection_started_at']);cell(nodes[11],0,1,'Kết thúc*: '+p['inspection_ended_at'])
            table=nodes[14];rows=table.findall('w:tr',NS);prototype=rows[1]
            for row in rows[1:]:table.remove(row)
            prop=rows[0].find('w:trPr',NS)
            if prop is None:prop=E.SubElement(rows[0],tag('trPr'))
            E.SubElement(prop,tag('tblHeader'))
            labels={'DAT':'Đạt','KHONG_DAT':'Không đạt','CHUA_KIEM_TRA':'Chưa kiểm tra','KHONG_AP_DUNG':'Không áp dụng'}
            for item in p['check_items']:
                row=copy.deepcopy(prototype);table.append(row)
                criteria=item.get('check_acceptance_source') or {}
                proof=item.get('check_evidence') or {}
                contents=[item['check_item'],'\n'.join(criteria.get(k,'') for k in ('source','version','section','criterion')),
                    item['check_actual_result']+('\nBằng chứng: '+proof['document_id']+' / '+proof['version_id'] if proof else ''),
                    labels[item['check_assessment']]+('\nLý do: '+item['not_applicable_reason'] if item.get('not_applicable_reason') else '')]
                for col,value in enumerate(contents):put(row.findall('w:tc',NS)[col],value)
            paragraph(20,p['inspection_conclusion']);paragraph(21,'');paragraph(22,'')
            representative=next((x for x in people if x['role']=='Dai_dien_khoa'),{})
            cell(nodes[23],0,0,personblock(representative,'ĐẠI DIỆN KHOA/PHÒNG**'))
            inspectors=[x for x in people if x['role']=='Nguoi_kiem_tra']
            cell(nodes[23],0,1,personblock(inspectors[0],'NGƯỜI KIỂM TRA*'))
            # Separate blocks permit page breaks between actual inspectors.
            for inspector in inspectors[1:]:
                extra=copy.deepcopy(nodes[23]);cell(extra,0,0,'');cell(extra,0,1,personblock(inspector,'NGƯỜI KIỂM TRA*'));body.insert(list(body).index(nodes[24]),extra)
        for height in tree.findall('.//w:trHeight',NS):height.getparent().remove(height)
        for prop in tree.findall('.//w:trPr',NS):
            for split in prop.findall('w:cantSplit',NS):prop.remove(split)
        # Keep each signature block together, but allow long content to paginate.
        signature_tables=[nodes[25 if kind=='F01' else 23]]
        if kind=='F02':signature_tables.extend([x for x in list(body) if x.tag==tag('tbl') and x not in nodes])
        for table in signature_tables:
            row=table.find('w:tr',NS);prop=row.find('w:trPr',NS)
            if prop is None:prop=E.SubElement(row,tag('trPr'))
            E.SubElement(prop,tag('cantSplit'))
        notice=E.Element(tag('p'));put(notice,'KIỂM THỬ — Mẫu đề xuất, chưa xác nhận ban hành. Chưa ký. ID nội bộ: '+form['id'])
        body.insert(2,notice)
        out=io.BytesIO()
        with ZipFile(out,'w',ZIP_DEFLATED) as result:
            for name in z.namelist():
                content=z.read(name)
                if name=='word/document.xml':content=E.tostring(tree,xml_declaration=True,encoding='UTF-8',standalone=True)
                if name.startswith('word/footer') and name.endswith('.xml'):
                    footer=E.fromstring(content)
                    for t in footer.findall('.//w:t',NS):
                        if t.text and 'Trang 1/1' in t.text:
                            t.text=t.text.replace('Trang 1/1','Trang ')
                            run=t.getparent();parent=run.getparent()
                            for instruction in ('PAGE','NUMPAGES'):
                                field=E.SubElement(parent,tag('fldSimple'));field.set(tag('instr'),instruction)
                                rr=E.SubElement(field,tag('r'));E.SubElement(rr,tag('t')).text='1'
                                if instruction=='PAGE':rr=E.SubElement(parent,tag('r'));E.SubElement(rr,tag('t')).text=' / '
                    content=E.tostring(footer,xml_declaration=True,encoding='UTF-8',standalone=True)
                result.writestr(z.getinfo(name),content)
        return out.getvalue()


CONTENT_LABELS={
    'symptom':'Hiện tượng báo hỏng','impact':'Ảnh hưởng / biện pháp tạm thời','occurred_at':'Thời điểm xảy ra do người báo ghi',
    'risk':'Mức nguy cơ','containment':'Biện pháp kiểm soát nguy cơ','initial_notes':'Nhận định kỹ thuật ban đầu',
    'warranty':'Bảo hành ghi nhận','assigned_to':'Người được giao xử lý','plan':'Phạm vi xử lý','handling':'Phương án / tiến độ',
    'safety_notes':'Điều kiện an toàn thực hiện','method_ref':'Phương pháp / căn cứ kỹ thuật',
    'post_repair_path':'Yêu cầu sau sửa','post_repair_basis':'Căn cứ phân loại sau sửa','started_at':'Thời điểm bắt đầu do kỹ thuật ghi',
    'diagnosis':'Chẩn đoán kỹ thuật','work_done':'Công việc đã thực hiện','result':'Kết quả thực tế','materials_reason':'Vật tư / linh kiện',
    'participants':'Người tham gia sửa chữa','completed_at':'Thời điểm hoàn tất do kỹ thuật ghi','safety_basis':'Kết quả thử / căn cứ an toàn',
    'checklist_ref':'Căn cứ tiêu chí kiểm tra chuyên biệt','checklist':'Kết quả từng hạng mục kỹ thuật','evidence':'Bằng chứng / tham chiếu',
    'receipt_status':'Khoa tiếp nhận','technical_confirmation_id':'Bản xác nhận kỹ thuật liên quan','technical_fault':'Vấn đề khoa phản hồi',
    'corrected_content':'Nội dung đính chính','correction_reason':'Lý do đính chính','predecessor_id':'Bản ghi trước đính chính',
    'notes':'Nội dung ghi nhận','reason':'Lý do','next_step':'Việc tiếp theo','next_at':'Mốc theo dõi','waiting_for':'Nội dung đang chờ',
    'decision':'Quyết định theo thẩm quyền','rationale':'Căn cứ quyết định','authority_ref':'Căn cứ thẩm quyền',
}
CONTENT_STAGES={'report':'Báo hỏng','accept':'Tiếp nhận kỹ thuật','start':'Bắt đầu xử lý','plan':'Phương án / tiến độ',
    'finish':'Kết quả sửa chữa','check':'Kiểm tra chuyên biệt sau sửa','release':'Quyết định sử dụng lại',
    'handover':'Xác nhận bàn giao sau sửa','wait':'Ghi nhận chờ','resume':'Tiếp tục xử lý','reopen':'Xử lý lại','supplement':'Bổ sung nội dung'}


def content_rows(form):
    """Print recorded business content only; keep account confirmation separate from actual work time."""
    p=form['payload'];device=(p.get('device_snapshot') or {}).get('data') or {};actor=p.get('actor_snapshot') or {}
    from .presentation import display_time
    view=form.get('presentation') or {};fields=view.get('fields') or {}
    rows=[('Thiết bị',device.get('device_name')),('Mã tài sản',device.get('asset_code')),
        ('Khoa sử dụng',(view.get('department') or {}).get('label') or (p.get('using_department_snapshot') or {}).get('name') or 'Chưa có tên đơn vị'),
        ('Người xác nhận',(view.get('actor') or {}).get('label') or actor.get('name') or 'Chưa có tên tài khoản'),('Giờ xác nhận trên hệ thống',view.get('recorded_at') or display_time(form.get('at')))]
    rows.extend((label,fields.get(key,p[key] if key not in ('assigned_to','participants','owner') else 'Chưa có tên người liên quan')) for key,label in CONTENT_LABELS.items() if p.get(key) not in (None,''))
    return [(label,js(value) if isinstance(value,(dict,list)) else str(value)) for label,value in rows if value not in (None,'')]


def export_content_word(form):
    """Small standalone OOXML document, using the existing lxml/zip writer only."""
    document=E.Element(tag('document'),nsmap={'w':W});body=E.SubElement(document,tag('body'))
    def paragraph(text,bold=False):
        p=E.SubElement(body,tag('p'));run=E.SubElement(p,tag('r'))
        if bold:E.SubElement(E.SubElement(run,tag('rPr')),tag('b'))
        for i,line in enumerate(str(text).split('\n')):
            if i:E.SubElement(run,tag('br'))
            t=E.SubElement(run,tag('t'));t.set('{http://www.w3.org/XML/1998/namespace}space','preserve');t.text=line
    paragraph(CONTENT_STAGES.get(form['stage'],'Nội dung công việc'),True)
    paragraph('Bản ghi: '+form['id'])
    for label,value in content_rows(form):paragraph(label,True);paragraph(value)
    paragraph('Giờ hệ thống là giờ xác nhận nội dung; các thời điểm thực hiện chỉ được ghi khi người thực hiện cung cấp. Bản tổng hợp không tự sinh chữ ký.')
    out=io.BytesIO()
    with ZipFile(out,'w') as dest:
        dest.writestr('[Content_Types].xml','<?xml version="1.0" encoding="UTF-8"?><Types xmlns="http://schemas.openxmlformats.org/package/2006/content-types"><Default Extension="rels" ContentType="application/vnd.openxmlformats-package.relationships+xml"/><Default Extension="xml" ContentType="application/xml"/><Override PartName="/word/document.xml" ContentType="application/vnd.openxmlformats-officedocument.wordprocessingml.document.main+xml"/></Types>')
        dest.writestr('_rels/.rels','<?xml version="1.0" encoding="UTF-8"?><Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships"><Relationship Id="rId1" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/officeDocument" Target="word/document.xml"/></Relationships>')
        dest.writestr('word/document.xml',E.tostring(document,xml_declaration=True,encoding='UTF-8',standalone=True))
    return out.getvalue()
