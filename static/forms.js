'use strict';
// Compact proposed forms use the existing draft/dialog and attachment workflow.
const assessmentChoices=[['DAT','Đạt'],['KHONG_DAT','Không đạt'],['CHUA_KIEM_TRA','Chưa kiểm tra'],['KHONG_AP_DUNG','Không áp dụng']];
const optionalField=(name,label)=>`<label class="field">${esc(label)}<textarea name="${name}"></textarea></label>`;
function proposalFields(action){
  if(action==='correct')return `<p class="mini-info">Đính chính bản theo mẫu đề xuất phải sửa trường nguồn có cấu trúc. Bản cũ, người/khoa và phiên bản mẫu giữ nguyên.</p><label class="field">Trường cần đính chính<select name="amend_key"><option value="">Chọn trường</option>${['document_date','reported_symptoms','reported_error_codes','occurrence_context','reported_device_state','reported_state_other','clinical_impact_reason','priority_requested','initial_actions_other','request_content','detected_at','requested_at','inspection_started_at','inspection_ended_at','event_location','inspection_conclusion'].map(k=>`<option value="${k}">${esc((S.form_fields.fields||[]).find(f=>f.key===k)?.label||k)}</option>`).join('')}</select></label>${optionalField('amend_value','Giá trị nguyên nguồn mới')}${checkbox('amend_check_items','Đính chính các dòng kiểm tra của F02 đã chọn')}<div id="proposal-rows" hidden></div><button type="button" class="btn secondary small" id="proposal-add-row" hidden>Thêm dòng đính chính</button>`;
  if(!['report','complete_f01','accept','check'].includes(action))return '';
  if(action==='report'||action==='complete_f01'){
    const fields=[...(S.form_fields.fields||[]),...(S.form_fields.common||[])].filter(f=>['document_date','reported_symptoms','reported_error_codes','occurrence_context','detected_at','requested_at','reported_device_state','reported_state_other','clinical_impact_reason','priority_requested','initial_actions','initial_actions_other','request_content'].includes(f.key));
    return `<fieldset><legend>${action==='report'?'Nguồn F01 — có thể bổ sung sau':'Hoàn thiện F01 — xác nhận thông tin nguồn'}</legend><p class="mini-info">Khoa sử dụng đọc từ máy; đơn vị người báo đọc riêng từ người thực tế. Không thu thập định danh người bệnh. Ngày ký để trống.</p>${fields.map(f=>sourceControl(f,action)).join('')}${action==='complete_f01'?select('reporter_id','Người báo thực tế',S.actors.map(a=>[a.id,a.name]))+select('department_leader_id','Lãnh đạo khoa nếu tham gia',S.actors.map(a=>[a.id,a.name])).replace(' required',''):''}</fieldset>`;
  }
  return `<fieldset><legend>F02 ${action==='accept'?'ban đầu':'sau sửa'} — mẫu đề xuất / KIỂM THỬ</legend><p class="warning-box">Các đánh giá chọn tường minh, căn cứ phải có nguồn/phiên bản/mục/tiêu chí. Sau sửa giữ checklist bắt buộc hiện hành. Đạt không thay quyết định sử dụng lại.</p>${field('document_date','Ngày lập thực tế','date')}${field('inspection_started_at','Bắt đầu kiểm tra thực tế','datetime-local')}${field('inspection_ended_at','Kết thúc kiểm tra thực tế','datetime-local')}${field('event_location','Địa điểm kiểm tra thực tế','text')}<label class="field">Người kiểm tra thực tế<select name="inspection_people" multiple required>${S.actors.map(a=>`<option value="${esc(a.id)}">${esc(a.name)}</option>`).join('')}</select></label><div id="proposal-rows"></div><button type="button" class="btn secondary small" id="proposal-add-row">Thêm hạng mục</button>${field('inspection_conclusion','Kết luận, nguy cơ còn lại và đề xuất')}${select('department_representative_id','Đại diện khoa nếu có',[['','Chưa có thành phần'] ,...S.actors.map(a=>[a.id,a.name])]).replace(' required','')}</fieldset>`;
}
function proposalRow(item={},index=0){
  const key=item.key||'';
  return `<fieldset class="proposal-row" data-check-key="${esc(key)}"><legend>Hạng mục ${index+1}${key?' — '+esc(key):''}</legend>${optionalField('row_item','Hạng mục / cách kiểm tra')}${optionalField('row_source','Nguồn căn cứ')}${optionalField('row_version','Phiên bản')}${optionalField('row_section','Mục')}${optionalField('row_criterion','Tiêu chí áp dụng')}${optionalField('row_actual','Kết quả thực tế / chưa thực hiện')}<label class="field">Đánh giá<select name="row_assessment"><option value="">Chưa chọn</option>${assessmentChoices.map(([v,l])=>`<option value="${v}">${l}</option>`).join('')}</select></label>${optionalField('row_na','Lý do không áp dụng')}<label class="field">Phiên bản bằng chứng đã có<select name="row_evidence"><option value="">Chưa chọn / không bắt buộc</option>${proposalExistingFiles().map(f=>`<option value="${esc(f.link_id)}">${esc(f.version.file_name)} / ${esc(f.version.id)}</option>`).join('')}</select></label></fieldset>`;
}
function proposalExistingFiles(){return (S.detail?.repair_events||[]).flatMap(e=>e.attachments||[]).filter(f=>f.active)}
function bindProposalRows(){
  if(P.dialog.action==='correct'){bindAmendSource();return}
  const box=$('#proposal-rows');if(!box)return;
  const items=P.dialog.action==='check'?S.checklist.map(i=>({key:i.key,check_item:i.label})):[{},{},{},{}];
  restoreProposalRows(items);
  $('#proposal-add-row').onclick=()=>{box.insertAdjacentHTML('beforeend',proposalRow({},box.children.length));queueRepairDraft(P.dialog)};
}
function bindAmendSource(){
  const selector=$('#action-form [name=predecessor_id]'),box=$('#proposal-rows');if(!selector||!box)return;
  selector.onchange=()=>{
    const f=S.detail.forms.find(f=>f.id===selector.value),toggle=$('#action-form [name=amend_check_items]');
    toggle.checked=false;toggle.disabled=!f?.payload.source_template_version||!f?.payload.check_items;box.hidden=true;
    restoreProposalRows(f?.payload.check_items||[]);
    $('#proposal-add-row').hidden=toggle.disabled;
  };
  $('#action-form [name=amend_check_items]').onchange=e=>{box.hidden=!e.target.checked;queueRepairDraft(P.dialog)};
  $('#proposal-add-row').onclick=()=>{box.insertAdjacentHTML('beforeend',proposalRow({},box.children.length));queueRepairDraft(P.dialog)};
}
function restoreAmendDraft(payload){
  const form=$('#action-form'),changes=payload.amended_fields;if(!changes)return;
  form.elements.predecessor_id.onchange?.();
  const scalar=Object.keys(changes).find(k=>k!=='check_items');
  if(scalar){form.elements.amend_key.value=scalar;form.elements.amend_value.value=['detected_at','requested_at','inspection_started_at','inspection_ended_at'].includes(scalar)&&changes[scalar]?.includes('T')?utc7Input(changes[scalar]):changes[scalar]}
  if(changes.check_items){restoreProposalRows(changes.check_items);form.elements.amend_check_items.checked=true;$('#proposal-rows').hidden=false;}
}
function seedCompletionSource(payload){
  const form=$('#action-form'),fields={...payload,reported_symptoms:payload.reported_symptoms||payload.symptom,clinical_impact_reason:payload.clinical_impact_reason||payload.impact};
  for(const [key,value]of Object.entries(fields)){
    const node=form.elements.namedItem(key);if(!node||P.dialog?.touched?.has(key)||node.value)continue;
    if(node.multiple){for(const option of node.options)option.selected=(value||[]).includes(option.value)}
    else if(typeof value==='string')node.value=['detected_at','requested_at'].includes(key)&&value.includes('T')?utc7Input(value):value;
  }
}
function restoreProposalRows(items){
  const box=$('#proposal-rows');if(!box)return;box.innerHTML=items.map(proposalRow).join('');
  for(const [i,item] of items.entries()){
    const row=box.children[i],values={row_item:item.check_item,row_actual:item.check_actual_result,row_assessment:item.check_assessment,row_na:item.not_applicable_reason,row_source:item.check_acceptance_source?.source,row_version:item.check_acceptance_source?.version,row_section:item.check_acceptance_source?.section,row_criterion:item.check_acceptance_source?.criterion};
    for(const [k,v]of Object.entries(values))row.querySelector(`[name="${k}"]`).value=v||'';
    if(item.check_evidence){const f=proposalExistingFiles().find(f=>f.document_id===item.check_evidence.document_id&&f.version.id===item.check_evidence.version_id);if(f)row.querySelector('[name="row_evidence"]').value=f.link_id;}
  }
}
function proposalBody(form,body,action){
  if(action==='report'){body.symptom=body.reported_symptoms||'';body.impact=body.clinical_impact_reason||'';}
  if(action==='correct'&&body.amend_key){const temporal=['detected_at','requested_at','inspection_started_at','inspection_ended_at'].includes(body.amend_key)&&body.amend_value?.includes('T');body.amended_fields={[body.amend_key]:temporal?utc7ISO(body.amend_value):body.amend_value};delete body.amend_key;delete body.amend_value;}
  if(!['accept','check'].includes(action)&&!(action==='correct'&&form.elements.amend_check_items?.checked))return;
  for(const key of ['inspection_started_at','inspection_ended_at'])if(body[key]){
    const value=body[key],iso=utc7ISO(value);body[key]=iso.slice(0,value.length===16?16:19)+'Z';
  }
  if(action!=='correct')body.inspection_people=[...form.elements.inspection_people.selectedOptions].map(n=>n.value);
  body.check_items=[...form.querySelectorAll('.proposal-row')].map(row=>{
    const v=name=>row.querySelector(`[name="${name}"]`).value;
    if(!['row_item','row_actual','row_assessment','row_na','row_source','row_version','row_section','row_criterion','row_evidence'].some(k=>v(k)))return {};
    const f=proposalExistingFiles().find(f=>f.link_id===v('row_evidence'));
    return {key:row.dataset.checkKey||undefined,check_item:v('row_item'),check_actual_result:v('row_actual'),check_assessment:v('row_assessment'),not_applicable_reason:v('row_na'),check_acceptance_source:{source:v('row_source'),version:v('row_version'),section:v('row_section'),criterion:v('row_criterion')},...(f?{check_evidence:{document_id:f.document_id,version_id:f.version.id}}:{})};
  });
  body.existing_evidence_links=[...form.querySelectorAll('[name="row_evidence"]')].map(n=>n.value).filter((v,i,a)=>v&&a.indexOf(v)===i);
  if(action==='correct'){body.amended_fields={...body.amended_fields,check_items:body.check_items};delete body.check_items;delete body.amend_check_items;}
  for(const k of Object.keys(body))if(k.startsWith('row_'))delete body[k];
}
