"""Rules from the supplied F01/F02 mapping; no new clinical authority or registry."""
import re
from datetime import date,datetime
from .service import Error,required

STATES=('Ngừng hoạt động','Hoạt động bất thường','Khác')
PRIORITIES=('Khẩn','Ưu tiên','Thông thường')
INITIAL_ACTIONS=('Ngừng sử dụng','Dán cảnh báo','Khác')
ASSESSMENTS=('DAT','KHONG_DAT','CHUA_KIEM_TRA','KHONG_AP_DUNG')

def source_time(value,field,full=False):
    """Validate without filling missing clock precision or rewriting the source."""
    if value in (None,''):return None
    if not isinstance(value,str):raise Error('Mốc thời gian nguồn phải là chuỗi: '+field)
    if re.fullmatch(r'\d{4}-\d{2}-\d{2}',value):
        try:date.fromisoformat(value)
        except ValueError:raise Error('Ngày nguồn không hợp lệ: '+field)
        if full:raise Error('Thiếu giờ thực tế và múi giờ để hoàn tất: '+field)
        return value
    if not re.fullmatch(r'\d{4}-\d{2}-\d{2}T\d{2}:\d{2}(?::\d{2}(?:\.\d{1,6})?)?(?:Z|[+-]\d{2}:\d{2})',value):raise Error('Mốc nguồn cần đúng độ chính xác và múi giờ: '+field)
    try:datetime.fromisoformat(value.replace('Z','+00:00'))
    except ValueError:raise Error('Mốc thời gian nguồn không hợp lệ: '+field)
    return value

def text(value,field):
    if value is not None and (not isinstance(value,str) or len(value)>50000):raise Error('Trường cần văn bản nguyên nguồn hoặc NULL: '+field)
    return value

def f01(data,complete=False,safety=False):
    """Receiving an early notice does not certify an incomplete document."""
    out=dict(data)
    for key in ('reported_symptoms','reported_error_codes','occurrence_context','reported_state_other','clinical_impact_reason','initial_actions_other','request_content','document_number'):
        if key in out:text(out[key],key)
    for key,choices in (('reported_device_state',STATES),('priority_requested',PRIORITIES)):
        if out.get(key) is not None and out[key] not in choices:raise Error('Lựa chọn không có trong nguồn F01: '+key)
    if 'initial_actions' in out and out['initial_actions'] is not None:
        values=out['initial_actions']
        if not isinstance(values,list) or any(v not in INITIAL_ACTIONS for v in values) or len(set(values))!=len(values):raise Error('Biện pháp ban đầu cần danh sách enum nguyên nguồn')
    if out.get('detected_at'):out['detected_at']=source_time(out['detected_at'],'detected_at')
    if out.get('requested_at'):out['requested_at']=source_time(out['requested_at'],'requested_at')
    if complete:
        required(out,'document_date','reported_symptoms','reported_device_state','clinical_impact_reason','priority_requested','reporter_id')
        source_time(out['document_date'],'document_date')
        if len(out['document_date'])!=10:raise Error('Ngày lập cần đúng ngày nguồn')
        if out['reported_device_state']=='Khác':required(out,'reported_state_other')
        if 'Khác' in (out.get('initial_actions') or []):required(out,'initial_actions_other')
        if safety and not out.get('initial_actions') and not out.get('initial_actions_other'):raise Error('Nguy cơ cần biện pháp đã làm hoặc ghi rõ Chưa thực hiện')
    return out

def f02(data,purpose,mandatory=()):
    if purpose not in ('BAN_DAU','SAU_SUA'):raise Error('Mục đích không thuộc mẫu F02 này')
    required(data,'document_date','inspection_started_at','inspection_ended_at','event_location','inspection_conclusion')
    source_time(data['document_date'],'document_date')
    if len(data['document_date'])!=10:raise Error('Ngày lập cần ngày nguồn')
    start=source_time(data['inspection_started_at'],'inspection_started_at',True);end=source_time(data['inspection_ended_at'],'inspection_ended_at',True)
    if datetime.fromisoformat(end.replace('Z','+00:00'))<datetime.fromisoformat(start.replace('Z','+00:00')):raise Error('Kết thúc kiểm tra không trước bắt đầu')
    people=data.get('inspection_people')
    if not isinstance(people,list) or not people or not all(isinstance(p,str) and p for p in people) or len(set(people))!=len(people):raise Error('Chọn đủ người kiểm tra thực tế, không trùng')
    raw=data.get('check_items')
    if not isinstance(raw,list) or len(raw)>200:raise Error('Hạng mục kiểm tra cần danh sách tối đa 200 dòng')
    items=[];keys=[]
    for item in raw:
        if not isinstance(item,dict):raise Error('Dòng kiểm tra không hợp lệ')
        if not any(v for v in item.values()):continue
        required(item,'check_item','check_actual_result','check_assessment')
        for k in ('check_item','check_actual_result','not_applicable_reason'):text(item.get(k),k)
        assessment=item['check_assessment']
        if assessment not in ASSESSMENTS:raise Error('Đánh giá cần lựa chọn tường minh từ F02')
        if 'evidence_required' in item and type(item['evidence_required']) is not bool:raise Error('Yêu cầu bằng chứng phải là giá trị boolean')
        if item.get('check_evidence') is not None:
            evidence=item['check_evidence']
            if not isinstance(evidence,dict):raise Error('Bằng chứng cần tham chiếu có cấu trúc')
            required(evidence,'document_id','version_id')
        source=item.get('check_acceptance_source')
        if source is not None:
            if not isinstance(source,dict):raise Error('Căn cứ cần tham chiếu có cấu trúc')
            if bool(source.get('document_id'))!=bool(source.get('version_id')):raise Error('Tham chiếu căn cứ cần đúng tài liệu và phiên bản')
        key=item.get('key')
        if key is not None and not isinstance(key,str):raise Error('Khóa hạng mục cần chuỗi hoặc NULL')
        keys.append(key)
        if assessment=='KHONG_AP_DUNG':
            required(item,'not_applicable_reason')
            if key in mandatory:raise Error('Không áp dụng không bỏ được hạng mục bắt buộc')
        if assessment in ('DAT','KHONG_DAT'):
            source=item.get('check_acceptance_source')
            if not isinstance(source,dict):raise Error('Căn cứ cần nguồn, phiên bản, mục và tiêu chí; không dùng mô tả làm ID')
            required(source,'source','version','section','criterion')
            for k in ('source','version','section','criterion'):text(source[k],k)
            if bool(source.get('document_id'))!=bool(source.get('version_id')):raise Error('Tham chiếu căn cứ cần đúng tài liệu và phiên bản')
        items.append(dict(item))
    if not items:raise Error('Cần ít nhất một hạng mục đã ghi nhận')
    if len([k for k in keys if k])!=len(set(k for k in keys if k)):raise Error('Hạng mục có khóa trùng')
    if not set(mandatory)<=set(keys):raise Error('Thiếu hạng mục bắt buộc hiện hành')
    result='KHONG_DAT' if any(i['check_assessment']=='KHONG_DAT' for i in items) else 'CHUA_KIEM_TRA' if any(i['check_assessment']=='CHUA_KIEM_TRA' for i in items) or all(i['check_assessment']=='KHONG_AP_DUNG' for i in items) else 'DAT'
    return {**data,'inspection_purpose':purpose,'check_items':items,'result':result}
