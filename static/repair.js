'use strict';
// Shared workflow records and existing attachment APIs; no second file store.
const P={dialog:null};
function draftNotice(text,error=false){const node=$('#draft-status');if(node){node.textContent=text;node.className=error?'form-error':'mini-info'}}
const formSourceChoices={reported_device_state:['Ngừng hoạt động','Hoạt động bất thường','Khác'],priority_requested:['Khẩn','Ưu tiên','Thông thường'],initial_actions:['Ngừng sử dụng','Dán cảnh báo','Khác']};
const repairRoutes={QUICK:'Xử lý nhanh',COMPLEX:'Xử lý phức tạp'};
const repairNeeds={ASSESSMENT:'Kiểm tra chuyên sâu / chưa rõ phương án',SUPPLIER:'Cần hãng hỗ trợ',PURCHASE:'Cần mua vật tư / linh kiện'};
const repairStages={ASSESSMENT:'Kiểm tra, lập biên bản',SUPPLIER_REQUEST:'Đề nghị hãng hỗ trợ',SUPPLIER_CHECK:'Hãng kiểm tra, kết luận',PARTS:'Xác định vật tư / linh kiện',PURCHASE:'Mua sắm, nhận vật tư',REPAIR:'Sửa chữa, thay thế'};
const repairWaitKinds={INFORMATION:'Chờ thông tin',ASSIGNMENT:'Chờ người xử lý',SUPPLIER:'Chờ hãng',CONCLUSION:'Chờ kết luận kỹ thuật',APPROVAL:'Chờ phê duyệt',PURCHASE:'Chờ mua sắm',PARTS:'Chờ vật tư / linh kiện',REPAIR:'Chờ lịch sửa',CHECK:'Chờ hậu kiểm',OTHER:'Chờ việc khác'};
function repairExistingFiles(){
  const id=P.dialog?.id,requestId=S.detail?.orders?.find(w=>w.id===id)?.request_id||S.detail?.requests?.find(r=>r.id===id)?.id||S.detail?.selected_request_id||S.detail?.requests?.find(r=>r.status!=='DONG')?.id||S.detail?.requests?.[0]?.id;
  const files=(S.detail?.repair_events||[]).filter(e=>e.context.request_id===requestId).flatMap(e=>e.attachments||[]).filter(f=>f.active);
  return files.filter((f,i)=>files.findIndex(x=>x.version.id===f.version.id)===i);
}
function repairHandlingFields(action){
  if(!['accept','plan'].includes(action))return '';
  const option=S.detail?.actions?.find(o=>o.action===action&&o.entity_id===P.dialog?.id),assignment=S.detail?.assignment;
  const afterFinish=action==='plan'&&S.detail?.two_party&&S.detail?.orders?.some(w=>w.id===P.dialog?.id&&w.status==='CHO_BAN_GIAO');
  return (afterFinish?'':`<fieldset><legend>Phương án xử lý</legend>${select('handling_route','Chọn luồng',[['','Chưa xác định'],...Object.entries(repairRoutes)])}${checkbox('local_ready','Đã xác nhận sửa nội bộ, đủ vật tư sẵn có, không cần hãng / mua mới và không đổi cấu hình')}<label class="field" data-complex-handling>Nhu cầu cần giải quyết<select name="handling_needs" multiple size="3">${Object.entries(repairNeeds).map(([v,l])=>`<option value="${v}">${esc(l)}</option>`).join('')}</select></label><div data-complex-handling>${select('handling_stage','Công việc hiện tại',Object.entries(repairStages))}</div><p class="mini-info">Hãng và mua sắm áp dụng theo nhu cầu đã xác nhận. Chuyển về luồng nhanh hoặc giảm nhu cầu cần điều phối đúng quyền, lý do và bằng chứng.</p></fieldset>`)+
    (action==='accept'&&S.detail?.two_party_available?select('post_repair_path','Yêu cầu sau sửa',[['UNCONFIRMED','Chưa rõ — giữ kiểm tra riêng'],['TWO_PARTY','Hai bên — đã xác định không cần kiểm tra chuyên biệt'],['SPECIALIZED','Cần kiểm tra chuyên biệt / độc lập']])+'<label class="field" data-post-repair-basis hidden>Căn cứ xác định không cần kiểm tra chuyên biệt<textarea name="post_repair_basis"></textarea></label>':'')+
    (action==='plan'&&S.detail?.two_party&&can('finish')?select('post_repair_path','Yêu cầu kiểm tra phát sinh',[[afterFinish?'':'UNCHANGED',afterFinish?'Chọn yêu cầu':'Giữ yêu cầu hiện tại'],['SPECIALIZED','Cần kiểm tra chuyên biệt / độc lập']])+'<p class="mini-info">Chỉ chọn khi phát sinh yêu cầu chuyên biệt; ghi căn cứ trong nội dung cập nhật bên dưới. Khoa vẫn chỉ xác nhận tình trạng máy và tiếp nhận.</p>':'')+
    (action==='plan'?field('reason','Lý do cập nhật / chuyển luồng')+field('notes','Kết quả, căn cứ và việc cần làm tiếp'):'' )+
    (option?.receive_now?`<label class="ack"><input type="checkbox" name="receive_now" checked> Tôi nhận việc cùng lần xác nhận kiểm tra ban đầu này.</label><input type="hidden" name="assignment_revision" value="${assignment.revision}">${assignment.lead_id!==S.current.id?field('receipt_reason','Lý do nhận phối hợp thay người chủ trì'):''}`:'')+
    (option?.begin_now?'<label class="ack"><input type="checkbox" name="begin_now" checked> Bắt đầu xử lý ngay khi xác nhận; hệ thống ghi riêng thời điểm bắt đầu.</label>':'');
}
function bindRepairHandling(seed=false){
  const form=$('#action-form'),path=form.elements.namedItem('post_repair_path');if(path){const syncPath=()=>{const basis=form.elements.post_repair_basis;if(!basis)return;basis.required=path.value==='TWO_PARTY'||repairLegacyTransition();basis.closest('label').hidden=!basis.required;};path.onchange=()=>{syncPath();queueRepairDraft(P.dialog)};syncPath();}
  const route=form.elements.namedItem('handling_route');if(!route)return;
  const handling=S.detail?.handling;
  if(seed&&P.dialog.action==='plan'&&handling){route.value=handling.route;form.elements.local_ready.checked=handling.local_ready;form.elements.handling_stage.value=handling.stage;for(const o of form.elements.handling_needs.options)o.selected=handling.needs.includes(o.value);}
  const sync=()=>{const quick=route.value==='QUICK',ready=form.elements.local_ready;ready.closest('label').hidden=!quick;for(const n of form.querySelectorAll('[data-complex-handling]'))n.hidden=quick;if(quick){form.elements.handling_stage.value='REPAIR';for(const o of form.elements.handling_needs.options)o.selected=false;}else ready.checked=false;};
  route.onchange=()=>{sync();queueRepairDraft(P.dialog)};sync();
}
function repairEvidenceFields(action){
  if(!['accept','plan','start','finish','check','release','wait','resume','handover','supplement'].includes(action))return '';
  if(action==='handover')return '';
  const files=repairExistingFiles();
  return files.length?`<label class="field">Bằng chứng đã có cho bước này<select name="reuse_evidence_links" multiple>${files.map(f=>`<option value="${esc(f.link_id)}">${esc(f.version.file_name)} / ${esc(f.version.id)}</option>`).join('')}</select><small>Chỉ tạo liên kết tới đúng phiên bản; giữ nguyên tệp gốc.</small></label>`:'';
}
function repairFinishHandlingFields(){
  const handling=S.detail?.handling;if(!handling)return '';
  const proof=(name,label)=>`<label class="field">${label}<select name="${name}" data-handling-proof required><option value="">Chọn bằng chứng đã có hoặc chọn tệp bên dưới</option>${repairExistingFiles().map(f=>`<option value="${esc(f.version.id)}">${esc(f.version.file_name)} / ${esc(f.version.id)}</option>`).join('')}</select></label>`;
  return (handling.needs.includes('SUPPLIER')?proof('supplier_report_version_id','Kết luận / báo cáo hãng')+field('vendor_engineers','Kỹ sư hãng thực tế tham gia theo báo cáo'):'')+
    (handling.needs.includes('PURCHASE')?proof('purchase_source_version_id','Nguồn xác nhận mua sắm, nhận đúng vật tư / linh kiện'):'')+
    (handling.route==='COMPLEX'?checkbox('handling_ready','Đã đối chiếu kết luận, vật tư và điều kiện thực hiện với nguồn được phép áp dụng'):'');
}
function refreshRepairProofChoices(p){
  for(const node of $('#action-form').querySelectorAll('[data-handling-proof]')){
    const old=node.value,item=p.files.find(f=>'upload:'+f.key===old),value=item?.result?.version_id||old;
    const options=repairExistingFiles().map(f=>[f.version.id,f.version.file_name+' / '+f.version.id]);
    for(const f of p.files){const id=f.result?.version_id||'upload:'+f.key;if(!options.some(([v])=>v===id))options.push([id,f.file.name+(f.result?' / '+id:' · tệp đã chọn')]);}
    node.innerHTML='<option value="">Chọn bằng chứng đã có hoặc chọn tệp bên dưới</option>'+options.map(([v,l])=>`<option value="${esc(v)}">${esc(l)}</option>`).join('');node.value=value;
  }
}
function sourceControl(f,action){
  const attrs=`name="${esc(f.key)}" data-source-field data-source-row="${f.row}"`,choices=formSourceChoices[f.key];
  if(choices)return `<label class="field">${esc(f.label)}<select ${attrs} ${f.key==='initial_actions'?'multiple size="3"':' '}>${f.key==='initial_actions'?'':'<option value="">Chưa ghi nhận</option>'}${choices.map(x=>`<option value="${esc(x)}">${esc(x)}</option>`).join('')}</select>${f.key==='initial_actions'?'<small>Chọn các việc thực tế đã làm; Chưa thực hiện ghi ở mô tả, không nhập vào enum.</small>':''}</label>`;
  return `<label class="field">${esc(f.label)}<input ${attrs} ${f.key==='document_date'?'type="date"':f.key==='inspection_purpose'?`value="${action==='accept'?'BAN_DAU':'SAU_SUA'}" readonly`:''}>${['detected_at','requested_at'].includes(f.key)?'<small>Giữ ngày nguồn YYYY-MM-DD khi không biết giờ; nếu biết giờ nhập YYYY-MM-DDTHH:mm:ss theo UTC+7, hoặc kèm offset của nguồn.</small>':''}</label>`;
}
function sourceFields(action){
  if(S.operational)return action==='correct'&&(S.detail?.forms||[]).some(f=>f.payload?.source_template_version)?'<section id="repair-historical-amend">'+proposalFields(action)+'</section>':'';
  if(S.forms_proposal_enabled)return proposalFields(action);
  if(!['report','accept','check'].includes(action))return '';
  const a=S.detail?.asset,scope=action==='report'?'F01':'F02';
  const fields=(S.form_fields?.fields||[]).filter(f=>f.scope.includes(scope)&&!['source_template_version'].includes(f.key));
  return `<details><summary>Các trường nguồn ${scope} theo từ điển v1.3</summary><p class="mini-info">Trường nguồn theo ánh xạ và mẫu tinh gọn đề xuất. Xuất Word theo mẫu mới chưa tích hợp trên bản này. Kết quả và kết luận do người xác nhận nhập.</p><dl class="detail-grid">${detailItem('Thiết bị',a?.name)}${detailItem('Khoa nguồn',a?.using_department_name||'Chưa có tên đơn vị')}${detailItem('Mã hồ sơ',S.detail?.requests[0]?.id)}</dl>${fields.map(f=>sourceControl(f,action)).join('')}</details>`;
}
function repairBody(form,action,complete=false){
  const body=Object.fromEntries(new FormData(form));delete body.file_source_ref;delete body.simulation_ack;
  if(action==='plan'&&(!body.post_repair_path||body.post_repair_path==='UNCHANGED')){delete body.post_repair_path;delete body.post_repair_basis;}
  for(const node of form.querySelectorAll('[data-source-field]'))if(!node.value)delete body[node.name];
  const actions=form.elements.namedItem('initial_actions');if(actions){const values=[...actions.selectedOptions].map(n=>n.value);if(values.length)body.initial_actions=values;else delete body.initial_actions;}
  for(const k of ['safe_confirmed','isolated','baseline_unchanged','technical_change','receive_now','begin_now','local_ready','handling_ready','next_at_unconfirmed','technical_ready'])if(form.elements.namedItem(k))body[k]=form.elements.namedItem(k).checked===true;
  if(form.elements.namedItem('handling_route')){body.handling={route:body.handling_route,needs:[...form.elements.handling_needs.selectedOptions].map(o=>o.value),stage:body.handling_stage,local_ready:body.local_ready};for(const k of ['handling_route','handling_needs','handling_stage','local_ready'])delete body[k];}
  if(body.assignment_revision)body.assignment_revision=Number(body.assignment_revision);
  for(const k of ['occurred_at','next_at','completed_at','started_at'])if(body[k])body[k]=utc7ISO(body[k]);
  for(const k of ['detected_at','requested_at'])if(body[k]?.includes('T'))body[k]=utc7ISO(body[k]);
  if(action==='finish')body.participants=[...form.elements.participants.selectedOptions].map(n=>n.value);
  if(action==='check'&&(!S.forms_proposal_enabled||S.operational)){body.checklist=S.checklist.map((c,i)=>({key:c.key,result:body['check_'+i],notes:body['check_notes_'+i]}));body.result=body.checklist.every(i=>i.result==='DAT')?'DAT':'KHONG_DAT'}
  if(S.forms_proposal_enabled&&!S.operational||action==='correct'&&(S.detail?.forms||[]).find(f=>f.id===body.predecessor_id)?.payload?.source_template_version)proposalBody(form,body,action);
  const existing=form.elements.namedItem('reuse_evidence_links');body.existing_evidence_links=[...new Set([...(body.existing_evidence_links||[]),...(existing?[...existing.selectedOptions].map(o=>o.value):[])])];delete body.reuse_evidence_links;
  for(const key of ['supplier_report_version_id','purchase_source_version_id'])if(body[key]){const file=repairExistingFiles().find(f=>f.version.id===body[key]);if(file&&!body.existing_evidence_links.includes(file.link_id))body.existing_evidence_links.push(file.link_id);}
  delete body.composition_scope_kind;delete body.composition_scope_id;
  if(form.elements.composition_scope_kind&&['report','accept'].includes(action)&&S.detail.registry_data?.record_kind==='SYSTEM')body.operation_scope=complete?readCompositionScope(form):{kind:form.elements.composition_scope_kind.value,component_ids:[...form.querySelectorAll('[name=composition_scope_id]:checked')].map(n=>n.value)};
  return body;
}
async function restoreRepairDraft(p){
  p.restoring=true;
  try{
    const draft=await api('/api/repair/draft?action='+encodeURIComponent(p.action)+'&entity_id='+encodeURIComponent(p.id),undefined,p.flow);
    if(!flowCurrent(p.flow))return;p.draftLoaded=true;
    if(draft){
      p.draft={id:draft.id,revision:draft.revision,...draft.context};
      const form=$('#action-form');
      const receiptChanged=p.action==='handover'&&form.elements.namedItem('technical_form_id')?.value!==draft.payload.technical_form_id;
      if(draft.payload.operation_scope&&form.elements.namedItem('composition_scope_kind')){const scope=draft.payload.operation_scope;form.elements.composition_scope_kind.value=scope.kind;for(const n of form.querySelectorAll('[name=composition_scope_id]'))n.checked=scope.component_ids.includes(n.value);}
      for(const [key,value]of Object.entries(draft.payload)){
        if(S.operational&&p.action==='release'&&key==='authority_ref')continue;
        if(p.action==='handover'&&(key==='technical_form_id'||receiptChanged&&key==='receipt_status'))continue;
        if(key==='handling'){if(form.elements.namedItem('handling_route')&&!['handling_route','local_ready','handling_stage','handling_needs'].some(k=>p.touched?.has(k))){form.elements.handling_route.value=value.route;form.elements.local_ready.checked=value.local_ready;form.elements.handling_stage.value=value.stage;for(const o of form.elements.handling_needs.options)o.selected=value.needs.includes(o.value);}continue;}
        const name=key==='existing_evidence_links'?'reuse_evidence_links':key,node=form.elements.namedItem(name);if(!node||p.touched?.has(name))continue;
        if(node.type==='checkbox')node.checked=value===true;
        else if(node.multiple){for(const option of node.options)option.selected=(value||[]).includes(option.value)}
        else if(node.type==='datetime-local'||['detected_at','requested_at'].includes(key)&&value?.includes('T')){node.value=utc7Input(value);if(value&&!node.value)draftNotice('Nguồn thời gian chưa rõ múi giờ; giữ bản gốc, không tự điền giờ.',true);}
        else node.value=typeof value==='string'||Number.isSafeInteger(value)?String(value):'';
      }
      p.files.push(...draft.files.filter(f=>!p.files.some(item=>item.result?.version_id===f.version.id)).map(f=>({file:{name:f.version.file_name,size:f.version.size_bytes},result:{version_id:f.version.id,repair_link_id:f.link_id},key:crypto.randomUUID()})));
      if(S.forms_proposal_enabled&&draft.payload.check_items)restoreProposalRows(draft.payload.check_items);
      if(p.action==='correct'&&(S.forms_proposal_enabled||(S.detail?.forms||[]).some(f=>f.payload?.source_template_version)))restoreAmendDraft(draft.payload);
      if(receiptChanged&&!p.touched?.has('receipt_status'))form.elements.receipt_status.value='';
      renderRepairSelection(p);draftNotice(receiptChanged?'Kết quả kỹ thuật đã thay đổi so với bản nháp. Nội dung đã nhập được giữ; kiểm tra kết quả mới và chọn lại xác nhận tiếp nhận.':'Đã khôi phục bản nháp đã lưu · không chuyển bước.',receiptChanged);
    }else if(S.forms_proposal_enabled&&p.action==='complete_f01'){
      const source=[...(S.detail.forms||[])].reverse().find(f=>f.stage==='report'&&f.request_id===p.id);
      if(source)seedCompletionSource(source.payload);
    }
  }catch(error){if(flowCurrent(p.flow))draftNotice('Chưa tải được bản nháp đã lưu. Nội dung đang nhập được giữ; lần lưu/gửi tiếp theo sẽ thử tải lại. '+error.message,true);throw error;}
  finally{if(flowCurrent(p.flow)){bindRepairHandling();bindRepairReceipt();$('#action-form').elements.namedItem('next_at_unconfirmed')?.onchange?.();}p.restoring=false;if(flowCurrent(p.flow)&&p.draftLoaded&&p.touched?.size&&!p.saving)queueRepairDraft(p)}
}
async function saveRepairDraft(p){
  if(!p?.action||!flowCurrent(p.flow))return;
  const run=async()=>{
    if(!flowCurrent(p.flow))return;
    if(!p.draftLoaded&&!p.draft&&!p.draftRequest){await restoreRepairDraft(p);if(!flowCurrent(p.flow))return;}
    const fields=repairBody($('#action-form'),p.action);
    let wasUncertain=!!p.draftRequest;
    p.draftRequest=p.draftRequest||{simulation_ack:true,request_key:crypto.randomUUID(),action:p.action,entity_id:p.id,
      expected_revision:p.draft?.revision||0,fields};
    draftNotice('Đang lưu bản nháp…');
    try{
      // Resolve the old intent, then save the captured form at most once.
      for(let step=0;step<2;step++){
        const payload=p.draftRequest;if(!flowCurrent(p.flow))return;
        p.draft=await api('/api/repair/draft',payload,p.flow);if(!flowCurrent(p.flow))return;p.draftRequest=null;
        if(step===1||payload.fields===fields||JSON.stringify(payload.fields)===JSON.stringify(fields))break;
        wasUncertain=false;
        p.draftRequest={...payload,request_key:crypto.randomUUID(),expected_revision:p.draft.revision,fields};
      }
      if(P.dialog===p)draftNotice(JSON.stringify(repairBody($('#action-form'),p.action))===JSON.stringify(fields)?'Đã lưu bản nháp · không chuyển bước.':'Có thay đổi chưa lưu.');
    }
    catch(error){if(!wasUncertain&&error.status&&error.status<500)p.draftRequest=null;if(P.dialog===p)draftNotice((p.draftRequest?'Kết quả lưu trước chưa rõ; giữ nguyên yêu cầu để gửi lại, nội dung mới vẫn được giữ. ':'Lưu nháp chưa thành công: ')+error.message,true);throw error;}
  };
  p.saving=(p.saving||Promise.resolve()).catch(()=>{}).then(run);return p.saving;
}
function queueRepairDraft(p){
  if(!p?.action||!flowCurrent(p.flow)||p.busy||p.restoring||p.body)return;
  clearTimeout(p.draftTimer);draftNotice('Có thay đổi chưa lưu.');
  p.draftTimer=setTimeout(()=>saveRepairDraft(p).catch(()=>{}),700);
}
const repairLabels={corrected_content:'Nội dung đính chính',correction_reason:'Lý do đính chính',symptom:'Hiện tượng quan sát',impact:'Ảnh hưởng / biện pháp tạm thời',
  occurred_at:'Thời điểm sự cố',risk:'Nguy cơ mô phỏng',priority:'Ưu tiên mô phỏng',
  containment:'Kiểm soát nguy cơ',initial_notes:'Đánh giá ban đầu',warranty:'Bảo hành ghi nhận',
  assigned_to:'Người nhận lệnh',plan:'Phạm vi giao việc',safety_notes:'Điều kiện an toàn',
  method_ref:'Căn cứ phương pháp',reason:'Lý do',owner:'Người theo dõi',next_at:'Mốc tiếp theo',
  next_step:'Việc tiếp theo',diagnosis:'Chẩn đoán mô phỏng',work_done:'Công việc đã làm',
  post_repair_path:'Yêu cầu kiểm tra sau sửa',post_repair_basis:'Căn cứ phân loại sau sửa',transition_snapshot:'Liên kết chuyển tiếp có xác nhận mới',
  receipt_status:'Khoa xác nhận',technical_ready:'Kỹ thuật xác nhận sẵn sàng bàn giao',safety_basis:'Kết quả thử / căn cứ an toàn',technical_confirmation_id:'Bản xác nhận kỹ thuật',
  result:'Kết quả',evidence:'Bằng chứng / tham chiếu',materials_reason:'Vật tư / lý do không dùng',handling:'Phương án xử lý',waiting_for:'Đang chờ',vendor_engineers:'Kỹ sư hãng theo báo cáo',
  checklist_ref:'Nguồn checklist',checklist:'Kết quả từng mục',decision:'Quyết định mô phỏng',
  rationale:'Căn cứ quyết định',authority_ref:'Căn cứ quyền mô phỏng',notes:'Ghi nhận bàn giao',status:'Trạng thái bước',participants:'Người tham gia sửa chữa',completed_at:'Thời điểm hoàn tất',required_work:'Việc cần bổ sung',technical_fault:'Lỗi khi nhận máy'};
const repairOperationalLabels={risk:'Nguy cơ',priority:'Ưu tiên',diagnosis:'Chẩn đoán kỹ thuật',decision:'Quyết định',authority_ref:'Căn cứ thẩm quyền'};
const repairContent=e=>Object.entries(e.after||{}).filter(([k])=>repairLabels[k])
  .map(([k,v])=>detailItem(contextLabel(repairOperationalLabels[k]||repairLabels[k],repairLabels[k]),e.presentation?.fields?.[k]??(v==null?'Chưa có nguồn':k==='handling'?`${repairRoutes[v.route]} · ${repairStages[v.stage]}${v.needs.length?' · '+v.needs.map(n=>repairNeeds[n]).join('; '):''}`:k==='waiting_for'?repairWaitKinds[v]||v:typeof v==='object'?JSON.stringify(v,null,2):v))).join('');

function repairWaitOwner(wo){return wo.wait_presentation?.owner?.label||'Chưa có tên người theo dõi'}
function repairFileRecords(event,editable){
  return event.attachments.map(f=>{
    const v=f.version,ready=(v.usable??(v.safety==='CLEAN'))&&['READY','PRESERVED','NO_BENEFIT'].includes(v.process_status);
    return `<article class="repair-file" data-repair-link="${esc(f.link_id)}"><strong>${esc(v.file_name)} · v${v.revision}</strong>
      <span class="badge ${ready?'teal':'amber'}" data-repair-status="${esc(v.id)}" data-process="${esc(v.process_status)}">${esc(attachmentStatuses[v.process_status]||v.process_status)}</span>
      <p>${f.active?'Tệp bổ sung · chưa xác nhận nội dung':'Đã gỡ bằng hiệu chỉnh · giữ bản gốc và lịch sử'}<br>${esc((f.actor_id===v.actor_id&&v.presentation?.actor?.label)||'Chưa có tên người gắn tệp')} · ${esc(recordTime(f.at))} · ${Number(v.size_bytes).toLocaleString('vi')} bytes</p>
      ${v.validation_policy?'<p class="mini-info">Đã kiểm tra định dạng và nội dung; chưa quét mã độc.</p>':''}
      <small class="mono">SHA256 ${esc(v.source_sha||v.file_sha256)}</small>
      ${v.storage_reason?.includes('MOCK')?'<p class="warning-box">Bộ quét MOCK · chỉ dữ liệu thử, không xác nhận an toàn vận hành.</p>':''}
      <div class="actions">${ready?`<a class="btn secondary small" data-repair-original href="${APP_MOUNT}/api/registry/file/${encodeURIComponent(v.id)}">Tải bản gốc</a>`:'<button class="btn secondary small" disabled>Chưa được tải / mở</button>'}
      ${ready&&v.mime?.startsWith('image/')?`<a class="btn secondary small" data-repair-preview href="${APP_MOUNT}/api/registry/preview/${encodeURIComponent(v.id)}?kind=view" target="_blank" rel="noopener">Xem ảnh</a>`:''}
      ${ready&&!v.validation_policy&&v.mime==='text/plain'?`<a class="btn secondary small" data-repair-text href="${APP_MOUNT}/api/registry/file/${encodeURIComponent(v.id)}?inline=1" target="_blank" rel="noopener">Mở bằng chứng</a>`:''}
      ${editable&&f.can_unlink&&f.active?`<button class="btn secondary small" data-repair-unlink="${esc(f.link_id)}" data-event="${event.seq}">Gỡ liên kết · giữ nguồn</button><button class="btn secondary small" data-repair-version="${esc(f.document_id)}" data-revision="${f.document_revision}" data-event="${event.seq}">Tải phiên bản bổ sung</button>`:''}</div>
      ${!ready?'<p class="mini-info">Tệp chưa qua kiểm tra an toàn. Không dùng làm bằng chứng đã duyệt; nội dung gốc vẫn được giữ.</p>':''}</article>`;
  }).join('')||'<p class="mini-info">Chưa có tệp bước trong phạm vi quyền hiện tại.</p>';
}
function repairTimeline(events,editable=true){
  return `<section class="panel" id="repair-history"><div class="panel-head"><div><h2>Các bước sửa chữa · tự cập nhật vào Sổ</h2><p>Cùng device_id / Request_ID / WO_ID. Không cần nhập lại lịch sử.</p></div><span class="badge amber">${contextLabel('HỒ SƠ SỬA CHỮA','MÔ PHỎNG · CHƯA XÁC NHẬN')}</span></div><div class="panel-body">
    ${events.map(e=>`<article class="repair-event" data-repair-event="${e.seq}" data-stage="${esc(e.stage)}"><div class="record-top"><h3>${esc(e.label)}</h3><span class="badge">Sự kiện ${e.seq}</span></div>
      <p>${esc(e.presentation?.actor.label||'Chưa có tên người xác nhận')} · ${esc(e.presentation?.recorded_at||recordTime(e.at))} · ${esc(e.verification==='MO_PHONG_CHUA_XAC_MINH'?contextLabel('Nguồn/bằng chứng chưa xác minh','Mô phỏng · chưa xác minh'):e.verification)}</p><small class="code">${esc(e.context.request_id)} · ${esc(e.context.wo_id||'WO chưa có tại bước')}</small>
      <dl class="detail-grid">${repairContent(e)}</dl>${repairFileRecords(e,editable)}
      ${editable?`<button class="btn secondary small" data-repair-upload="${e.seq}" ${e.can_upload?'':'disabled'}>＋ Tải tệp bổ sung cho bước này</button>${e.upload_disabled_reason?`<small>${esc(e.upload_disabled_reason)}</small>`:''}`:''}
      </article>`).join('')||'<p class="mini-info">Chưa có bước sửa chữa đã lưu. Các bản nguồn và snapshot đã chốt được giữ riêng.</p>'}</div></section>`;
}
function bindRepairFiles(events,refresh){
  document.querySelectorAll('[data-repair-upload]').forEach(b=>b.onclick=()=>openRepairUpload(events.find(e=>e.seq===Number(b.dataset.repairUpload))));
  document.querySelectorAll('[data-repair-version]').forEach(b=>b.onclick=()=>openRepairUpload(events.find(e=>e.seq===Number(b.dataset.event)),{id:b.dataset.repairVersion,revision:Number(b.dataset.revision)}));
  document.querySelectorAll('[data-repair-unlink]').forEach(b=>b.onclick=async()=>{
    const e=events.find(e=>e.seq===Number(b.dataset.event));if(!e)return;
    const reason=prompt('Lý do hiệu chỉnh liên kết? Bản gốc và sự kiện cũ vẫn được giữ.');if(!reason)return;
    b.disabled=true;try{await api('/api/repair/unlink-file',{simulation_ack:true,request_key:crypto.randomUUID(),repair_context:e.context,link_id:b.dataset.repairUnlink,reason});await refresh()}catch(error){toast(error.message,true);b.disabled=false}
  });
  const pending=[...document.querySelectorAll('[data-repair-status]')].filter(n=>['CHECKING','PROCESSING'].includes(n.dataset.process));
  const view=S.viewSeq,actor=S.current?.id;
  if(pending.length)setTimeout(async()=>{
    if(view!==S.viewSeq||actor!==S.current?.id||$('#action-dialog').open)return;
    try{const statuses=[];for(const n of pending){if(view!==S.viewSeq||actor!==S.current?.id||$('#action-dialog').open)return;statuses.push(await api('/api/registry/file-status/'+encodeURIComponent(n.dataset.repairStatus)));}
      if(view===S.viewSeq&&actor===S.current?.id&&!$('#action-dialog').open){if(statuses.some(s=>!['CHECKING','PROCESSING'].includes(s.status)))await refresh();else bindRepairFiles(events,refresh)}
    }catch(error){if(view===S.viewSeq&&actor===S.current?.id)toast(error.message,true)}
  },1200);
}

function repairResponsibilityHelp(action){
  if(!S.operational||!['check','release'].includes(action))return '';
  const step=action==='check'?'Kiểm tra chuyên biệt do nhân sự kỹ thuật đủ năng lực và quyền tại đúng khoa/cơ sở thực hiện. Người kiểm tra độc lập với người sửa, ghi kết quả thực tế theo căn cứ hiện hành.':'Quyết định sử dụng cho luồng kiểm tra chuyên biệt cần đúng thẩm quyền tại khoa/cơ sở, độc lập với người sửa và người kiểm tra, đủ căn cứ hiện hành.';
  return `<p class="mini-info" role="status">${esc(step)} Khoa chỉ xác nhận tình trạng máy và tiếp nhận, không xác nhận thay kiểm tra kỹ thuật.</p>`;
}
function repairActionPanel(d,request,wo){
  const inspection=wo?.inspection_only?(wo.inspection_use_decided?'Đã có quyết định sử dụng sau kiểm tra':'Khoa đã nhận kết quả kiểm tra – không cần sửa'):({CHO_QUYET_DINH_KIEM_TRA:'Chờ người có thẩm quyền quyết định sử dụng sau kiểm tra',CHO_THEO_DOI:'Đang theo dõi – chờ kỹ thuật kiểm tra lại',CHO_XAC_NHAN_KET_QUA:'Đã kiểm tra – chờ khoa nhận kết quả'})[wo?.status];
  if(inspection){
    const report=d.actions?.find(o=>o.action==='report'&&o.enabled);
    const warnings=(d.return_blockers||[]).map(reason=>`<p class="warning-box" role="status">${esc(reason)}</p>`).join('');
    return `<section class="panel panel-body"><h2>${esc(inspection)}</h2>${warnings}<div class="actions">${report?`<button class="btn primary small" data-action="report" data-entity="${esc(report.entity_id)}" data-revision="${esc(report.revision)}">${esc(report.label)}</button>`:''}<button id="repair-refresh" class="btn secondary small">Làm mới</button></div></section>`;
  }
  if(d.two_party){
    const state=wo?.status,action={DA_GIAO:'start',DANG_SUA:'finish',CHO:'resume',CHO_BAN_GIAO:'handover',CHO_HO_SO:'supplement'}[state],next=d.actions.find(o=>o.action===action);
    const waiting=state==='DANG_SUA'&&S.current?.permissions?.includes('handover')?'Kỹ thuật đang xử lý; khoa sẽ xác nhận khi nhận bàn giao.':next?.reason||'Hồ sơ đã đóng';
    const extra=d.actions.filter(o=>o.enabled&&o.action!==action&&!['check','release'].includes(o.action));
    return `<section class="panel"><div class="panel-head"><h2>${state==='DONG'?'Đã tiếp nhận sau sửa':'Công việc hiện tại'}</h2><button id="repair-refresh" class="btn secondary small">Làm mới</button></div><div class="panel-body"><p>Tiếp nhận kỹ thuật → Sửa chữa → Kỹ thuật xác nhận → Khoa tiếp nhận</p>${next?.enabled?`<button class="btn primary" data-action="${next.action}" data-entity="${esc(next.entity_id)}" data-revision="${next.revision}">${esc(next.label)}</button>`:`<p>${esc(waiting)}</p>`}${extra.length?`<details class="section-gap"><summary>Thao tác khác</summary><div class="actions">${extra.map(o=>`<button class="btn secondary small" data-action="${o.action}" data-entity="${esc(o.entity_id)}" data-revision="${o.revision}">${esc(o.label)}</button>`).join('')}</div></details>`:''}<p>${(d.repair_ready??d.use_allowed)?'Đã hoàn tất sửa chữa và khoa tiếp nhận. Kiểm định được theo dõi riêng.':'Chưa hoàn tất xác nhận sửa chữa và tiếp nhận.'}</p>${(d.return_blockers||[]).map(b=>`<p class="warning-box">${esc(b)}</p>`).join('')}</div></section>`;
  }
  const state=wo?.status||request?.status,action=state==='CHO_KIEM_TRA'&&d.legacy_transition?.available?'finish':{MOI_BAO:'accept',DA_GIAO:'start',DANG_SUA:'finish',CHO:'resume',CHO_KIEM_TRA:'check',CHO_DUYET:'release',CHO_BAN_GIAO:'handover',CHO_HO_SO:'supplement'}[state]||(!request?'report':null);
  const phase=state==='CHO'
    ?{DA_GIAO:2,DANG_SUA:2,CHO_KIEM_TRA:3}[wo?.previous_status]
    :{report:0,accept:1,start:2,finish:2,check:3,release:4,handover:5,supplement:5}[action];
  const next=d.actions.find(o=>o.action===action),button=o=>`<button class="btn primary small" data-action="${o.action}" data-entity="${esc(o.entity_id)}" data-revision="${o.revision}">${esc(o.label)}</button>`;
  const extra=d.actions.filter(o=>o.enabled&&o.action!==action);
  const handling=d.handling,route=handling?`${repairRoutes[handling.route]}${phase===2?' · '+repairStages[handling.stage]:''}`:'Chưa ghi nhận luồng xử lý';
  return `<section class="panel"><div class="panel-head"><h2>Công việc hiện tại</h2><button class="btn secondary small" id="repair-refresh">Làm mới</button></div><div class="panel-body"><ol class="detail-grid">${['Báo hỏng','Tiếp nhận và kiểm tra ban đầu','Sửa chữa','Kiểm tra sau sửa','Quyết định sử dụng lại','Bàn giao và hoàn thiện hồ sơ'].map((t,i)=>`<li${i===phase?' aria-current="step"':''}>${i===phase?'<strong>':''}${t}${i===phase?'</strong>':''}</li>`).join('')}</ol><p class="mini-info">${esc(route)}${handling?.needs.length?' · '+esc(handling.needs.map(n=>repairNeeds[n]).join('; ')):''}</p>${next?.enabled?button(next):`<p role="status">${state==='DONG'?'Hồ sơ đã đóng.':esc(next?.label||'Chờ xử lý')} ${next?.reason?'· '+esc(next.reason):''}</p>`}${repairResponsibilityHelp(action)}${next?.blockers?.length?`<p class="warning-box">${esc(next.blockers.join('; '))}. Chưa đủ căn cứ cho phép sử dụng.</p>`:''}${extra.length?`<details class="section-gap"><summary>Thao tác khác</summary><div class="actions">${extra.map(button).join('')}</div></details>`:''}<p class="mini-info">Hoàn thành sửa, hậu kiểm đạt, quyết định sử dụng lại và nhận máy được xác nhận riêng theo trách nhiệm.</p></div></section>`;
}
function repairSavedRecord(f){
  const content=f.payload?.content_model==='work-content-v1';
  const label={report:'Báo hỏng',accept:'Tiếp nhận kỹ thuật',start:'Bắt đầu xử lý',finish:'Kết quả sửa chữa',check:'Kiểm tra chuyên biệt sau sửa',release:'Quyết định sử dụng lại',handover:'Xác nhận bàn giao sau sửa',plan:'Phương án / tiến độ',correct:'Đính chính nội dung'}[f.stage]||f.stage;
  const body=content?`<dl class="detail-grid">${repairContent({after:f.payload,presentation:f.presentation})}</dl>`:`<pre>${esc(JSON.stringify(displayRecordData(f.payload),null,2))}</pre>`;
  return `<details class="record"><summary>${esc(content?label:f.id+' · '+f.stage)} · ${esc(f.presentation?.actor.label||'Chưa có tên người xác nhận')} · ${esc(recordTime(f.at))}</summary>${body}<p class="mini-info">Mã bản ghi: ${esc(f.id)} · Giờ hệ thống là giờ xác nhận nội dung.</p>${f.predecessor_id?`<p>Đính chính từ ${esc(f.predecessor_id)}: ${esc(f.correction_reason)}</p>`:''}${f.postrepair_reference&&!content?`<p>F04 đọc từ F02: ${esc(f.postrepair_reference.postrepair_inspection_id)} / ${esc(f.postrepair_reference.document_snapshot_id||'nguồn cũ')} — ${esc(f.postrepair_reference.result)}</p>`:''}${can('export')?`${content||f.payload.form_complete&&f.payload.source_template_version?`<a class="btn primary small" href="${APP_MOUNT}/api/repair/form/${encodeURIComponent(f.id)}?format=docx">${content?'Xuất nội dung Word':'Xuất Word '+(f.stage==='report'?'F01':'F02')}</a>`:''}<a class="btn secondary small" href="${APP_MOUNT}/api/repair/form/${encodeURIComponent(f.id)}?format=html" target="_blank" rel="noopener">Xem / in nội dung đã lưu</a><a class="btn secondary small" href="${APP_MOUNT}/api/repair/form/${encodeURIComponent(f.id)}?format=json">Xuất JSON</a>`:''}</details>`;
}
async function showAsset(id,push=true){
  cancelDownloads();
  const view=S.viewSeq=(S.viewSeq||0)+1,actor=S.current?.id;
  S.assetId=id;S.bookId=null;S.registryId=null;S.page='orders';S.detail=null;
  $('#main').innerHTML='<div class="empty mini">Đang mở đúng thiết bị và kiểm tra quyền…</div>';
  try{
    if(S.operational&&typeof openRepairFault!=='function')await loadPageScript('department.js');
    const d=await api('/api/asset/'+encodeURIComponent(id)+(S.requestId?'?request_id='+encodeURIComponent(S.requestId):''));if(view!==S.viewSeq||actor!==S.current?.id)return;
    S.detail=d;const a=d.asset,request=(d.selected_request_id?d.requests.find(r=>r.id===d.selected_request_id):null)||d.requests.find(r=>r.status!=='DONG')||d.requests[0];
    const wo=d.orders.find(w=>request&&w.request_id===request.id),path=localPath('/sua-chua/'+encodeURIComponent(id))+(S.requestId?'?request_id='+encodeURIComponent(S.requestId):'');
    if(push&&location.pathname+location.search!==path)history.pushState({repair:id},'',path);
    document.querySelectorAll('.nav').forEach(n=>n.classList.toggle('active',n.dataset.page==='orders'));
    $('#crumb').textContent='Sửa chữa / '+assetCode(a);
    $('#main').innerHTML=`<button id="repair-back" class="link-button">← Danh sách báo hỏng & sửa chữa</button>`+
      head(a.name,`${assetCode(a)} · ${a.site} · ${contextLabel('Hồ sơ vận hành',a.pilot?'Tập kiểm thử':'Staging')}`,`<div class="actions">${d.device_id?'<button id="repair-registry" class="btn secondary">Hồ sơ tài sản</button><button id="repair-book" class="btn secondary">Mở Sổ lý lịch</button>':''}${can('export')?`<button id="export-record" class="btn secondary">${contextLabel('Xuất hồ sơ sửa chữa','Xuất hồ sơ mô phỏng')}</button>`:''}</div>`)+
      `<section class="panel"><div class="panel-body">${['DUNG_SU_DUNG','CACH_LY'].includes(a.sim_state)?`<p class="warning-box" role="status">Hạn chế hiện tại: ${badge(a.sim_state)}.</p>`:''}<dl class="detail-grid">${assetCodeItem('Mã tài sản nguyên văn',assetCode(a))}${assetCodeItem('Mã BHXH độc lập',assetBhxhCode(a))}${detailItem('Model / Serial chưa xác minh',(a.model??'Chưa có')+' / '+(a.serial??'Chưa có'))}${detailItem('Đơn vị sử dụng hiện tại',a.using_department_name)}${detailItem('Đơn vị quản lý hiện tại',a.managing_department_name)}${detailItem('Tình trạng ghi nhận theo nguồn',a.operating_condition)}${detailItem('Trạng thái hồ sơ',a.record_state?registryStateLabel(a.record_state):'Chưa liên kết hồ sơ danh mục')}${detailItem('device_id',d.device_id)}${detailItem('Request_ID',request?.id)}${detailItem('WO_ID',wo?.id)}</dl><div class="actions"><span>Trạng thái lệnh ${badge(wo?.status||request?.status||'Chưa có')}</span><span>Trạng thái xử lý ${badge(a.sim_state)}</span></div><p class="mini-info">${d.two_party?'Kỹ thuật xác nhận kết quả và điều kiện an toàn; khoa chỉ xác nhận tình trạng máy và tiếp nhận.':'Kiểm tra chuyên biệt và quyết định sử dụng do người có chuyên môn, thẩm quyền thực hiện. Khoa chỉ xác nhận tình trạng máy khi tiếp nhận.'}</p>${wo?.status==='CHO'?`<p class="warning-box">Chờ: ${esc(wo.wait.reason)} · ${esc(repairWaitOwner(wo))} · ${esc(recordTime(wo.wait.next_at||'Chưa xác nhận mốc theo dõi'))}<br>${esc(wo.wait.next_step)}</p>`:''}</div></section>
      ${repairActionPanel(d,request,wo)}`+
      `<details class="panel"><summary>Nội dung và xác nhận đã lưu</summary><div>${!S.operational&&S.forms_proposal_enabled?`<p class="mini-info">Mẫu đề xuất chỉ áp dụng hồ sơ nguồn đã có; chưa xác nhận ban hành và không tự điền chữ ký.</p><p><a class="btn secondary small" href="${APP_MOUNT}/api/repair/template/F01">Mẫu F01 cũ</a> <a class="btn secondary small" href="${APP_MOUNT}/api/repair/template/F02">Mẫu F02 cũ</a></p>`:''}${(d.forms||[]).map(repairSavedRecord).join('')}${(d.closure_blockers?.[wo?.id]||[]).map(t=>`<p class="warning-box">${esc(t)}</p>`).join('')}${d.releases.filter(r=>r.no_longer_applies).map(r=>`<p class="warning-box">Quyết định ${esc(r.id)} không còn áp dụng: ${esc(r.invalidation?.reason)}</p>`).join('')}</div></details>`+repairTimeline(d.repair_events)+`<details class="panel"><summary>Nhật ký / nguồn / snapshot giữ nguyên</summary><pre>${esc(JSON.stringify(displayRecordData({flags:a.flags,source:a.raw,history:d.history}),null,2))}</pre></details>`;
    const operations=S.operational&&wo?faultOrderTools(wo):'';
    if(operations){const tools=document.createElement('section');tools.className='panel panel-body';$('#main').prepend(tools);tools.innerHTML=operations;tools.querySelectorAll('[data-fault-operation]').forEach(b=>b.onclick=()=>openRepairFault(b.dataset.faultOperation,d.device_id,wo.id).catch(e=>toast(e.message,true)));}
    $('#repair-back').onclick=()=>go('orders');$('#repair-refresh').onclick=()=>showAsset(id,false);
    if($('#repair-book'))$('#repair-book').onclick=()=>showLogbook(d.device_id);
    if($('#repair-registry'))$('#repair-registry').onclick=()=>registryDetail(d.device_id);
    bindDownload($('#export-record'),'/api/export/'+encodeURIComponent(id),'ho-so-sua-chua.zip',{deadline:120000});
    document.querySelectorAll('[data-action]:not(:disabled)').forEach(b=>b.onclick=()=>openAction(b.dataset.action,b.dataset.entity,Number(b.dataset.revision)));
    bindRepairFiles(d.repair_events,()=>showAsset(id,false));
  }catch(error){if(view!==S.viewSeq||actor!==S.current?.id)return;S.detail=null;$('#main').innerHTML=head('Quy trình sửa chữa','')+`<p class="warning-box">${esc(error.message)}</p>`}
}

function repairLegacyTransition(){
  return !!(S.detail?.legacy_transition?.available&&S.detail?.orders?.some(w=>w.id===P.dialog?.id&&w.status==='CHO_KIEM_TRA'));
}
function repairTransitionFields(){
  if(!repairLegacyTransition())return '';
  return `<fieldset><legend>Phân loại sau sửa cho hồ sơ cũ</legend><p class="mini-info">Ghi xác nhận kỹ thuật thực tế mới, tiếp nối bản ${esc(S.detail.legacy_transition.prior_form_id)}. Bản cũ được giữ nguyên; giờ hệ thống là giờ xác nhận. Chưa rõ yêu cầu kiểm tra thì chưa chuyển tiếp.</p><input type="hidden" name="transition_from_form_id" value="${esc(S.detail.legacy_transition.prior_form_id)}">${select('post_repair_path','Yêu cầu kiểm tra sau sửa',[['','Chưa xác định'],['TWO_PARTY','Không có kiểm tra chuyên biệt bắt buộc — kỹ thuật và khoa xác nhận'],['SPECIALIZED','Cần kiểm tra chuyên biệt / độc lập trước tiếp nhận']])}${field('post_repair_basis','Căn cứ phân loại yêu cầu kiểm tra sau sửa')}</fieldset>`;
}
function repairHandoverFields(){
  const d=S.detail||{},a=d.asset||{},wo=d.orders?.find(w=>w.id===P.dialog?.id)||d.orders?.find(w=>w.request_id===d.selected_request_id)||d.orders?.[0];
  const finish=[...(d.forms||[])].reverse().find(f=>f.wo_id===wo?.id&&f.stage==='finish'),p=finish?.payload||{};
  const files=(d.repair_events||[]).find(e=>e.seq===finish?.event_seq)?.attachments?.filter(f=>f.active)||[];
  return `<dl class="detail-grid">${detailItem('Thiết bị',a.name)}${detailItem('Mã tài sản',a.asset_code||a.source_code)}${detailItem('Khoa',a.using_department_name||'Chưa có tên đơn vị')}${detailItem('Nội dung sửa',p.work_done)}${detailItem('Kết quả kỹ thuật thực tế',p.result)}${detailItem('Kỹ thuật xác nhận',finish?.presentation?.actor?.label||p.actor_snapshot?.name||'Chưa có tên người xác nhận')}${detailItem('Giờ xác nhận trên hệ thống',finish?.at)}${detailItem('Hoàn tất thực tế do kỹ thuật ghi',p.completed_at)}</dl>
    ${files.length?'<p>Bằng chứng đã có: '+files.map(f=>`<a href="${APP_MOUNT}/api/registry/file/${encodeURIComponent(f.version.id)}" target="_blank" rel="noopener">${esc(f.version.file_name)} · v${f.version.revision}</a>`).join(' · ')+'</p>':''}
    ${d.return_blockers?.length?`<p class="warning-box">Chưa đủ điều kiện hoàn tất bàn giao: ${esc(d.return_blockers.join('; '))}</p>`:''}
    <input type="hidden" name="technical_form_id" value="${esc(finish?.id||'')}">
    ${select('receipt_status','Khoa xác nhận',[['NORMAL','Máy hoạt động bình thường — đồng ý tiếp nhận'],['PROBLEM','Còn vấn đề — chưa tiếp nhận']])}
    <label class="field" data-receipt-reason hidden>Vấn đề cần xử lý<textarea name="technical_fault"></textarea></label>`;
}
function bindRepairReceipt(){
  const form=$('#action-form'),choice=form.elements.namedItem('receipt_status');if(!choice)return;
  const sync=()=>{const reason=form.elements.technical_fault;reason.required=choice.value==='PROBLEM';reason.closest('label').hidden=!reason.required;if(choice.value==='NORMAL')reason.value='';};
  choice.onchange=()=>{sync();queueRepairDraft(P.dialog)};sync();
}
function repairFields(action,option){
  if(action==='handover')return repairHandoverFields();
  if(S.forms_proposal_enabled&&!S.operational&&action==='report')return '';
  if(S.forms_proposal_enabled&&!S.operational&&action==='check')return '';
  if(action==='complete_f01')return '';
  const actors=S.actors.filter(a=>!S.current.site||!a.site||a.site===S.current.site).map(a=>[a.id,a.name]);
  if(action==='report')return field('symptom','Hiện tượng lỗi được quan sát')+field('impact','Ảnh hưởng / biện pháp tạm thời')+'<label class="field">Thời điểm xảy ra nếu biết<input name="occurred_at" type="datetime-local" step="1"><small>Giờ Việt Nam (UTC+7). Không biết thời điểm thì để trống; không tự lấy giờ xác nhận làm giờ sự cố.</small></label>';
  if(action==='accept')return select('risk',contextLabel('Nguy cơ','Nguy cơ mô phỏng'),[['THAP','Thấp'],['TRUNG_BINH','Trung bình'],['CAO','Cao']])+select('priority',contextLabel('Ưu tiên','Ưu tiên mô phỏng'),[['THUONG_MO_PHONG','Thường'],['KHAN_MO_PHONG','Khẩn']])+field('containment','Biện pháp kiểm soát nguy cơ')+checkbox('isolated',contextLabel('Đã cách ly thiết bị','Đã cách ly trong tình huống thử'))+(S.forms_proposal_enabled&&!S.operational?'':field('initial_notes','Nội dung / kết luận kiểm tra ban đầu'))+field('warranty','Tình trạng bảo hành ghi nhận','text','Chưa có nguồn có thể ghi chưa xác định.')+select('assigned_to',contextLabel('Người được giao xử lý','Người xử lý KIỂM THỬ'),S.actors.filter(a=>(a.permissions?.includes('finish')??a.role==='technician')).map(a=>[a.id,a.name]))+field('plan','Phạm vi giao xử lý')+field('safety_notes',contextLabel('Điều kiện an toàn','Điều kiện an toàn kiểm thử'))+field('method_ref',contextLabel('Căn cứ phương pháp thực hiện','Căn cứ phương pháp / kịch bản thử'),'text')+checkbox('safe_confirmed',contextLabel('Đã kiểm tra và đáp ứng điều kiện an toàn','Điều kiện an toàn đã đáp ứng trong kiểm thử'));
  if(action==='assign')return select('assigned_to',contextLabel('Kỹ thuật viên được giao','Kỹ thuật viên mô phỏng'),S.actors.filter(a=>(a.permissions?.includes('finish')??a.role==='technician')&&(!S.current.site||!a.site||a.site===S.current.site)).map(a=>[a.id,a.name]))+field('plan','Phạm vi công việc được giao');
  if(action==='start')return field('started_at','Thời điểm nhận / bắt đầu thực tế','datetime-local')+field('safety_notes',contextLabel('Điều kiện an toàn','Điều kiện an toàn mô phỏng'))+field('method_ref',contextLabel('Căn cứ phương pháp thực hiện','Căn cứ phương pháp / kịch bản thử'),'text')+checkbox('safe_confirmed',contextLabel('Đã kiểm tra điều kiện an toàn thực hiện','Đã kiểm tra điều kiện an toàn trong tình huống mô phỏng'));
  if(action==='plan')return '';
  if(action==='wait')return select('waiting_for','Đang chờ',Object.entries(repairWaitKinds))+field('reason','Lý do / nội dung còn thiếu')+select('owner',contextLabel('Người theo dõi','Người mô phỏng theo dõi'),actors)+field('next_at','Mốc tiếp theo','datetime-local')+checkbox('next_at_unconfirmed','Chưa xác nhận mốc theo dõi; giữ trống thời gian')+field('next_step','Công việc tại mốc tiếp');
  if(action==='resume'||action==='reopen')return field('reason',action==='resume'?'Căn cứ kết thúc chờ':'Lý do xử lý / kiểm tra lại')+(action==='reopen'?select('return_to','Công việc cần thực hiện',[['repair','Sửa lại'],['check','Kiểm tra lại']]):'');
  if(action==='finish')return field('diagnosis',contextLabel('Chẩn đoán kỹ thuật','Chẩn đoán mô phỏng'))+field('work_done','Biện pháp xử lý đã thực hiện')+field('result','Kết luận phạm vi sửa chữa')+(S.detail?.two_party?'<label class="field">Nguồn / ghi chú bổ sung (nếu có)<input name="evidence"><small>Không bắt tệp cho mọi phiếu. Hồ sơ hãng, mua sắm hoặc kiểm tra chuyên biệt vẫn cần đúng chứng cứ theo yêu cầu.</small></label>':field('evidence','Mô tả / nguồn bằng chứng sửa chữa','text','Dùng lại đúng phiên bản đã lưu khi có; giữ trạng thái kiểm tra an toàn.'))+field('materials_reason','Vật tư / linh kiện hoặc lý do không dùng')+field('completed_at','Thời điểm hoàn tất thực tế','datetime-local')+`<label class="field">Người tham gia sửa chữa<select name="participants" multiple required>${actors.map(([id,name])=>`<option value="${esc(id)}" ${id===S.current.id?'selected':''}>${esc(name)}</option>`).join('')}</select><small>Chọn đầy đủ mọi người tham gia; giữ danh tính riêng khi có nhiều vai trò.</small></label>`+checkbox('baseline_unchanged',contextLabel('Không thay baseline/cấu hình khi sửa chữa','Không thay baseline/cấu hình trong kịch bản thử'))+(S.detail?.two_party||repairLegacyTransition()?field('safety_basis','Kết quả thử thực tế và căn cứ đáp ứng điều kiện an toàn')+checkbox('technical_ready','Tôi xác nhận kết quả thực tế và điều kiện an toàn trong phạm vi sửa chữa; kiểm tra chuyên biệt vẫn thực hiện khi được yêu cầu'):'')+repairTransitionFields();
  if(action==='check')return `<p class="warning-box">${contextLabel('Kiểm tra chuyên biệt sau sửa được ghi riêng. Checklist và tiêu chí cần căn cứ được phê duyệt; thiếu căn cứ phải xác minh. Không đạt sẽ quay lại sửa. Kiểm tra đạt không thay quyết định sử dụng lại.','F02 sau sửa riêng. Checklist mô phỏng chưa xác nhận kỹ thuật; không có ngưỡng y tế. Không đạt sẽ quay lại sửa.')}</p>`+field('checklist_ref',contextLabel('Nguồn checklist đã phê duyệt','Nguồn checklist mô phỏng'),'text')+S.checklist.map((c,i)=>select('check_'+i,c.label,[['DAT',contextLabel('Đạt','Đạt mô phỏng')],['KHONG_DAT',contextLabel('Không đạt','Không đạt mô phỏng')]])+field('check_notes_'+i,'Ghi nhận mục '+(i+1),'text')).join('')+field('evidence','Mô tả / nguồn bằng chứng kiểm tra','text');
  if(action==='release')return select('decision',contextLabel('Quyết định sử dụng lại','Quyết định mô phỏng'),[[S.operational?'CHO_PHEP':'CHO_PHEP_MO_PHONG',contextLabel('Cho phép theo thẩm quyền','Cho phép trong kiểm thử')],['TU_CHOI','Chưa cho phép']])+field('rationale','Căn cứ quyết định')+`<label class="field">${contextLabel('Căn cứ thẩm quyền','Căn cứ quyền mô phỏng')}<input name="authority_ref" value="${esc((S.operational?option?.authority_ref:S.current.authority_ref)||'')}" readonly required></label>`+`<label class="field">Khi chưa cho phép: công việc cần thực hiện<select name="return_to"><option value="repair">Sửa lại</option><option value="check">Kiểm tra lại</option><option value="documents">Bổ sung hồ sơ</option></select></label><label class="field">Việc cần bổ sung / xử lý<textarea name="required_work"></textarea></label><label class="field">Khi chưa cho phép: người phụ trách<select name="owner"><option value="">Chọn…</option>${actors.map(([id,name])=>`<option value="${esc(id)}">${esc(name)}</option>`).join('')}</select></label><label class="field">Khi chưa cho phép: mốc tiếp theo<input name="next_at" type="datetime-local"></label>`;
  if(action==='supplement')return field('notes','Nội dung bổ sung / việc đã đáp ứng')+checkbox('technical_change','Phần bổ sung làm thay đổi căn cứ kỹ thuật; cần kiểm tra và quyết định lại');
  if(action==='correct')return select('predecessor_id','Bản ghi cần đính chính',(S.detail.forms||[]).filter(f=>['report','accept','check'].includes(f.stage)).map(f=>[f.id,f.id+' · '+f.stage]))+field('correction_reason','Lý do đính chính')+field('corrected_content','Nội dung đính chính, giữ bản nguồn');
  return '';
}
function openAction(action,id,revision){
  const option=S.detail?.actions.find(a=>a.action===action&&a.entity_id===id);if(!option?.enabled)return;
  if(action==='report'&&S.operational&&S.detail?.device_id){openRepairFault('repair_report',S.detail.device_id).catch(e=>toast(e.message,true));return;}
  const workspaceId=JSON.stringify(['repair',action,id,revision,S.assetId]);
  const restored=typeof workspaceRestore==='function'?workspaceRestore($('#action-dialog'),workspaceId,$('#action-form')):null;
  if(restored){
    if(S.operational&&action==='release'&&!restored.body)$('#action-form').elements.authority_ref.value=option.authority_ref||'';
    P.dialog=restored;P.dialog.flow=sessionFlow(P,P.dialog,$('#action-dialog'));workspaceOpen($('#action-dialog'),restored.workspaceKind);return;
  }
  P.dialog={action,id,revision,assetId:S.assetId,actor:S.current.id,key:crypto.randomUUID(),result:null,files:[],doc:null};
  P.dialog.flow=sessionFlow(P,P.dialog,$('#action-dialog'));
  showRepairDialog(option.label,repairResponsibilityHelp(action)+repairHandlingFields(action)+repairFields(action,option)+(action==='finish'?repairFinishHandlingFields():'')+sourceFields(action)+repairEvidenceFields(action)+(S.detail.registry_data?.record_kind==='SYSTEM'?(action==='report'||(action==='accept'&&!repairCompositionScope(action,id))?compositionScopeFields(S.detail.registry_data):compositionScopeSummary(repairCompositionScope(action,id))):''));
  if(S.forms_proposal_enabled&&!S.operational)bindProposalRows();
  else if(action==='correct'&&$('#repair-historical-amend')){
    bindAmendSource();const selector=$('#action-form [name=predecessor_id]'),original=selector.onchange;
    selector.onchange=()=>{const section=$('#repair-historical-amend'),historical=(S.detail.forms||[]).find(f=>f.id===selector.value)?.payload?.source_template_version;section.hidden=!historical;for(const node of section.querySelectorAll('input,textarea,select,button'))node.disabled=!historical;original?.();};selector.onchange();
  }
  if(typeof workspaceHold==='function')workspaceHold($('#action-dialog'),workspaceId,P.dialog,$('#action-form'));
  restoreRepairDraft(P.dialog).catch(()=>{});
}
function openRepairUpload(event,doc=null){
  if(!event||!event.can_upload||event.actor_id!==S.current?.id||!can('repair_files_write'))return;
  P.dialog={action:null,assetId:S.assetId,bookId:S.bookId,actor:S.current.id,key:crypto.randomUUID(),result:{...event.context},files:[],doc};
  P.dialog.flow=sessionFlow(P,P.dialog,$('#action-dialog'));
  showRepairDialog(doc?'Phiên bản tệp bổ sung · giữ bản cũ':'Tải tệp bổ sung · '+event.label,'<p class="mini-info">Bổ sung chưa xác nhận cho đúng sự kiện đã lưu. Không thay snapshot, kết quả kiểm tra hoặc quyết định cũ.</p>');
}
function repairFileReady(status){return !!status&&(status.usable??(status.safety==='CLEAN'))&&['READY','PRESERVED','NO_BENEFIT'].includes(status.status)}
function repairFileStatusText(status){
  if(!status)return 'Chưa cập nhật trạng thái kiểm tra an toàn.';
  if(status.safety==='INFECTED')return 'Bị cách ly do phát hiện mã độc. Không được dùng tệp này.';
  if(status.validation_policy==='format-content-no-malware-v1'){
    if(repairFileReady(status))return 'Đã kiểm tra định dạng và nội dung; chưa quét mã độc. Chưa xác nhận bước sửa chữa.';
    if(status.status==='QUARANTINE'||status.status==='ERROR')return 'Tệp được giữ để đối soát: '+(status.reason||'Nội dung chưa hợp lệ');
    return 'Máy chủ đang kiểm tra định dạng và nội dung. Bản nháp và tệp đã tải được giữ.';
  }
  if(['MALWARE_SCANNER_UNAVAILABLE','WINDOWS_SCANNER_UNAVAILABLE','WAITING_FOR_SCANNER','WAITING_FOR_CURRENT_SCANNER'].includes(status.reason))return 'Chờ bộ quét an toàn kết nối. Chưa xác minh được trạng thái an toàn hiện tại.';
  if(status.status==='QUARANTINE')return 'Bị cách ly; chưa xác nhận an toàn. Lý do: '+(status.reason||'Chưa có kết luận');
  if(status.status==='ERROR')return 'Xử lý tệp gặp lỗi: '+(status.reason||'Chưa rõ nguyên nhân');
  if(repairFileReady(status))return 'Đã qua kiểm tra an toàn; chưa xác nhận bước sửa chữa.';
  if(status.status==='CHECKING')return 'Chờ kiểm tra an toàn; tệp chưa được dùng để xác nhận.';
  if(status.status==='PROCESSING')return 'Đang xử lý tệp; chờ xử lý xong trước khi xác nhận.';
  return 'Chưa xác nhận an toàn: '+(status.reason||status.status||'Chưa có trạng thái');
}
async function refreshRepairFileStatuses(p){
  if(!p||P.dialog!==p||!flowCurrent(p.flow))throw new Error('Phiên hoặc hồ sơ đã thay đổi. Giữ nội dung đang nhập; mở lại đúng hồ sơ để khôi phục bản nháp đã lưu.');
  if(p.statusRequest)return p.statusRequest;
  const files=p.files.filter(f=>f.result);if(!files.length)return [];
  const button=$('#repair-refresh-status'),submit=$('#action-form').querySelector('[type=submit]'),input=$('#repair-files'),notice=$('#repair-file-status');
  if(button)button.disabled=true;submit.disabled=true;if(input)input.disabled=true;notice.textContent='Đang cập nhật trạng thái tệp; không gửi xác nhận…';
  p.statusRequest=(async()=>{
    const statuses=[];
    for(const f of files){
      statuses.push(await api('/api/registry/file-status/'+encodeURIComponent(f.result.version_id),undefined,p.flow));
      if(P.dialog!==p||!flowCurrent(p.flow))throw new Error('Phiên hoặc hồ sơ đã thay đổi. Giữ nội dung đang nhập; mở lại đúng hồ sơ để khôi phục bản nháp đã lưu.');
    }
    files.forEach((f,i)=>{f.status=statuses[i]});renderRepairSelection(p,false);
    const blocked=statuses.find(s=>!repairFileReady(s));notice.textContent=blocked?repairFileStatusText(blocked)+' Bản nháp và tệp đã tải được giữ.':statuses.some(s=>s.validation_policy)?'Các tệp đã kiểm tra định dạng và nội dung; chưa quét mã độc. Kiểm tra nội dung rồi xác nhận khi sẵn sàng.':'Các tệp đã qua kiểm tra an toàn. Kiểm tra nội dung rồi bấm xác nhận khi sẵn sàng.';
    if(p.evidenceError&&$('#form-error').textContent===p.evidenceError)$('#form-error').textContent='';p.evidenceError=null;
    return statuses;
  })().catch(error=>{
    if(P.dialog===p){files.forEach(f=>{delete f.status});renderRepairSelection(p,false);notice.textContent='Chưa cập nhật được trạng thái. Giữ bản nháp và tệp đã tải; không cần tải lại tệp. '+error.message;}
    throw error;
  }).finally(()=>{
    p.statusRequest=null;
    if(P.dialog===p){if(button)button.disabled=!p.files.some(f=>f.result);submit.disabled=!!(p.busy||p.selecting||p.restoring);if(input)input.disabled=!!(p.busy||p.selecting);}
  });
  return p.statusRequest;
}
function renderRepairSelection(p,proofChoices=true){
  if(!$('#repair-selected-files'))return;
  $('#repair-selected-files').innerHTML=p.files.map((f,i)=>`<li>${esc(f.file.name)} · ${f.file.size.toLocaleString('vi')} bytes · ${f.result?'Đã lưu; không gửi lại · '+esc(repairFileStatusText(f.status)):f.uncertain?'Chưa rõ kết quả; thử lại cùng tệp':f.error?esc(f.error):'Chưa gửi'} ${!f.result&&!f.uncertain?`<button type="button" class="btn secondary small" data-remove-selected="${i}">Bỏ khỏi danh sách chọn</button>`:''}</li>`).join('');
  $('#action-form').elements.file_source_ref.required=p.files.some(f=>!f.result);
  document.querySelectorAll('[data-remove-selected]').forEach(b=>b.onclick=()=>{if(p.busy||p.selecting||p.statusRequest||P.dialog!==p)return;p.files.splice(Number(b.dataset.removeSelected),1);renderRepairSelection(p);$('#form-error').textContent=p.files.find(f=>f.error)?.error||'';});
  if($('#repair-refresh-status'))$('#repair-refresh-status').disabled=!!p.statusRequest||!p.files.some(f=>f.result);
  if(proofChoices)refreshRepairProofChoices(p);
}
function lockSavedRepairFields(p){
  if(!p.action)return;
  if(p.body&&!p.lockedFields){
    p.lockedFields=[];
    for(const node of $('#action-fields').querySelectorAll('input,textarea,select,.repair-upload')){
      if(node.tagName!=='FIELDSET'&&node.closest('.repair-upload'))continue;
      p.lockedFields.push({node,disabled:node.disabled,readOnly:node.readOnly});
      if(node.tagName==='SELECT'||node.tagName==='FIELDSET'||node.type==='checkbox')node.disabled=true;else node.readOnly=true;
    }
  }else if(!p.body&&p.lockedFields){
    for(const {node,disabled,readOnly}of p.lockedFields)Object.assign(node,{disabled,readOnly});
    p.lockedFields=null;
  }
}
function showRepairDialog(title,fields){
  for(const id of ['#close-dialog','#cancel-action'])$(id).onclick=()=>closeRepairDialog().catch(e=>toast(e.message,true));
  $('#action-title').textContent=title;const config=S.repair_files;
  $('#action-dialog .dialog-head small').textContent=contextLabel('THAO TÁC VẬN HÀNH','THAO TÁC MÔ PHỎNG');
  const receipt=P.dialog.action==='handover';$('#action-form .ack').hidden=receipt;
  $('#action-form .ack').innerHTML=receipt?'':`<input type="checkbox" name="simulation_ack" required> ${contextLabel('Tôi xác nhận thao tác ghi vào dữ liệu vận hành, đúng phạm vi quyền và căn cứ hồ sơ. Giữ đúng người thực hiện và kết quả thực tế; khoa xác nhận việc tiếp nhận máy.','Tôi xác nhận đây là tình huống kiểm thử, không dùng làm quyết định lâm sàng.')}`;
  if(!receipt)fields=contextLabel(P.dialog.action?'<p class="warning-box">Nội dung nhập được lưu nháp vào dữ liệu vận hành. Gửi xác nhận sẽ ghi bước xử lý và tệp vào hồ sơ chung; không tự cấp quyền hoặc thay thế quyết định sử dụng lại.</p>':'<p class="warning-box">Tải tệp sẽ ghi vào dữ liệu vận hành và liên kết đúng sự kiện. Tệp chưa kiểm tra an toàn bị cách ly; không thay kết quả hoặc quyết định đã chốt.</p>','')+fields;
  if(!receipt&&config.scanner_mode?.startsWith('MOCK'))fields='<p class="warning-box">Scanner MOCK chỉ dùng dữ liệu giả lập. Không đưa tệp thật vào môi trường này.</p>'+fields;
  $('#action-fields').innerHTML=fields+`<p id="draft-status" role="status">Chưa lưu bản nháp.</p>`+(receipt?'':`<fieldset class="repair-upload"><legend>Tệp cho bước này ${P.dialog.doc?'· một phiên bản mới':'· có thể chọn nhiều tệp'}</legend><p class="mini-info">${config.extensions.map(e=>'.'+e).join(', ')} · tối đa ${(config.max_upload_bytes/1024/1024).toLocaleString('vi')} MiB mỗi tệp. ${config.content_validation_only?'Máy chủ kiểm tra định dạng và nội dung; phiên bản này không quét mã độc.':'Máy chủ kiểm tra nội dung; tệp chưa kiểm tra an toàn bị cách ly.'}</p><label class="field">Chọn tệp<input id="repair-files" type="file" ${P.dialog.doc?'':'multiple'} accept="${config.extensions.map(e=>'.'+e).join(',')}"></label><label class="field">Nguồn / nội dung tệp bổ sung<input name="file_source_ref"></label><ul id="repair-selected-files"></ul><button type="button" class="btn secondary small" id="repair-refresh-status" disabled>Cập nhật trạng thái tệp</button><p id="repair-file-status" role="status">Cập nhật chỉ đọc trạng thái; giữ nội dung đang nhập và không gửi xác nhận.</p></fieldset>`);
  $('#form-error').textContent='';$('#action-form').reset();
  if(P.dialog.action==='accept'&&S.detail?.assignment?.lead_id){const choice=$('#action-form select[name=assigned_to]');if(choice)choice.value=S.detail.assignment.lead_id;}
  if(P.dialog.action==='accept'&&!S.detail?.assignment&&can('finish')){const choice=$('#action-form select[name=assigned_to]');if(choice)choice.value=S.current.id;}
  if(P.dialog.action==='start'){
    const wo=S.detail?.orders?.find(w=>w.id===P.dialog.id),request=S.detail?.requests?.find(r=>r.id===wo?.request_id);
    for(const key of ['safety_notes','method_ref'])if(request?.triage?.[key]&&$('#action-form').elements.namedItem(key))$('#action-form').elements.namedItem(key).value=request.triage[key];
  }
  bindRepairHandling(true);bindRepairReceipt();
  const unknown=$('#action-form').elements.namedItem('next_at_unconfirmed');if(unknown)unknown.onchange=()=>{const next=$('#action-form').elements.next_at;next.required=!unknown.checked;if(unknown.checked)next.value='';queueRepairDraft(P.dialog)};
$('#action-form [type=submit]').disabled=false;$('#action-form').querySelector('[type=submit]').textContent=P.dialog.action?title:'Tải tệp bổ sung';
  if($('#repair-files'))$('#repair-files').onchange=async e=>{
    const p=P.dialog,input=e.target,chosen=[...input.files],button=$('#action-form [type=submit]');
    if(!p||p.busy||p.selecting||p.statusRequest)return;p.selecting=true;button.disabled=true;input.disabled=true;$('#form-error').textContent='Đang đọc tệp đã chọn…';
    try{
      for(const file of chosen){
        const item={file,key:crypto.randomUUID(),result:null,error:null,uncertain:false};
        try{
          if(!file.size||file.size>config.max_upload_bytes)throw new Error('Tệp rỗng hoặc vượt hạn mức: '+file.name);
          if(!config.extensions.includes(file.name.split('.').at(-1).toLowerCase()))throw new Error('Loại tệp không được hỗ trợ: '+file.name);
          const bytes=await file.arrayBuffer();if(bytes.byteLength!==file.size)throw new Error('Đọc tệp chưa đầy đủ: '+file.name);
          item.digest=[...new Uint8Array(await crypto.subtle.digest('SHA-256',bytes))].map(n=>n.toString(16).padStart(2,'0')).join('');
          item.uploadBlob=new Blob([bytes],{type:file.type});
        }catch(error){item.error=error.message||('Không đọc được tệp: '+file.name);}
        if(P.dialog!==p)return;
        // Same selected bytes/name keep the existing retry key, never a second upload.
        if(!item.digest||!p.files.some(f=>f.digest===item.digest&&f.file.name===file.name))p.files.push(item);
      }
      input.value='';renderRepairSelection(p);
      $('#form-error').textContent=p.files.find(f=>f.error)?.error||'';
    }finally{p.selecting=false;if(P.dialog===p){button.disabled=false;input.disabled=false;}}
  };
  if($('#repair-refresh-status'))$('#repair-refresh-status').onclick=async()=>{
    const p=P.dialog;if(!p||p.busy||p.selecting||p.restoring)return;
    try{await refreshRepairFileStatuses(p)}catch(error){if(P.dialog===p)$('#repair-file-status').textContent='Chưa cập nhật được trạng thái. Giữ bản nháp và tệp đã tải; không cần tải lại tệp. '+error.message;}
  };
  const draftInput=e=>{const p=P.dialog;if(p&&(p.restoring||!p.draftLoaded)&&e.target.name){p.touched=p.touched||new Set();p.touched.add(e.target.name)}queueRepairDraft(p)};
  $('#action-form').oninput=draftInput;
  $('#action-form').onchange=draftInput;
  if(typeof workspaceOpen==='function'){P.dialog.workspaceKind=['report','complete_f01','accept','plan','finish','check','correct'].includes(P.dialog.action)?'wide':'dialog';workspaceOpen($('#action-dialog'),P.dialog.workspaceKind);}else $('#action-dialog').showModal();
}
$('#action-form').addEventListener('submit',async e=>{
  e.preventDefault();const form=e.target,p=P.dialog,button=form.querySelector('[type=submit]');
  if(!p||!flowCurrent(p.flow)){const error=$('#form-error');if(error)error.textContent='Phiên hoặc hồ sơ đã thay đổi; mở lại đúng hồ sơ.';return}
  if(p.busy||p.selecting||p.restoring||p.statusRequest)return;const wasUncertain=!!p.body;p.busy=true;button.disabled=true;clearTimeout(p.draftTimer);
  if($('#repair-files'))$('#repair-files').disabled=true;$('#form-error').textContent='';
  try{
    if(p.files.some(f=>f.error))throw new Error(p.files.find(f=>f.error).error);
    if(!p.action&&!p.files.length)throw new Error('Chọn ít nhất một tệp.');
    if(p.action&&!p.body)await saveRepairDraft(p);
    const context=p.action?p.draft:p.result;
    if(!flowCurrent(p.flow))return;
    for(const item of p.files){
      if(item.result)continue;
      if(!form.elements.file_source_ref.value.trim())throw new Error('Cần nguồn / nội dung bằng chứng.');
      if(!item.body){const d=await api('/api/registry/device/'+encodeURIComponent(context.device_id),undefined,p.flow);if(!flowCurrent(p.flow))return;
        item.body={simulation_ack:true,request_key:item.key,file_name:item.file.name,title:item.file.name,
          classification:item.file.type.startsWith('image/')?'PHOTO':'DOCUMENT',metadata:{source_ref:form.elements.file_source_ref.value},
          repair_context:Object.fromEntries(['device_id','request_id','wo_id','stage','event_seq'].map(k=>[k,context[k]])),
          ...(p.doc?{document_id:p.doc.id,expected_document_revision:p.doc.revision}:{devices:[{device_id:context.device_id,expected_revision:d.revision}]})};
      }
      try{item.result=await uploadAttachment(item.body,item.uploadBlob||item.file,p.flow);if(!flowCurrent(p.flow))return;item.uncertain=false;}
      catch(error){item.uncertain=!error.status||error.status>=500;if(!item.uncertain){item.body=null;item.key=crypto.randomUUID();}throw error;}
      renderRepairSelection(p);
    }
    if(p.action){
      // Bytes are committed and linked to the draft before any confirmation.
      const statuses=await refreshRepairFileStatuses(p);if(!flowCurrent(p.flow))return;
      const blocked=statuses.find(s=>!repairFileReady(s));
      if(blocked){p.evidenceError=repairFileStatusText(blocked)+' Bản nháp và tệp đã tải được giữ; không cần tải lại tệp.';throw new Error(p.evidenceError);}
      if(!p.body)p.body={...repairBody(form,p.action,true),entity_id:p.id,revision:p.revision,request_key:p.key,
        simulation_ack:true,draft_id:p.draft.id,draft_revision:p.draft.revision,evidence_links:p.files.map(f=>f.result.repair_link_id)};
      if(!flowCurrent(p.flow))return;lockSavedRepairFields(p);p.result=await api('/api/action/'+p.action,p.body,p.flow);
    }
    if(!flowCurrent(p.flow))return;
    if(typeof workspaceForget==='function')workspaceForget($('#action-dialog'));$('#action-dialog').close();toast(p.action?contextLabel('Đã xác nhận và lưu bước xử lý vào dữ liệu vận hành.','Đã xác nhận và kiểm tra điều kiện trong KIỂM THỬ.'):'Đã lưu tệp bổ sung; giữ nguyên nguồn và lịch sử.');
    P.dialog=null;if(p.bookId)await showLogbook(p.bookId);else await showAsset(p.assetId,false);
  }catch(error){
    if(!flowCurrent(p.flow))return;
    if(!wasUncertain&&error.status&&error.status<500){p.body=null;p.key=crypto.randomUUID();}
    $('#form-error').textContent=(error.message||'Lưu chưa thành công; giữ nội dung để thử lại.')+(p.body?' Kết quả xác nhận trước chưa rõ. Nội dung đã gửi được khóa; thử lại đúng yêu cầu cũ để tránh ghi trùng.':'');
    renderRepairSelection(p);button.textContent=p.body?'Thử lại đúng yêu cầu':'Thử lại xác nhận';
  }finally{p.busy=false;if(P.dialog===p){lockSavedRepairFields(p);button.disabled=false;if($('#repair-files'))$('#repair-files').disabled=!!p.body;}}
});
async function closeRepairDialog(){
  const p=P.dialog;if(typeof workspaceClose==='function')workspaceClose($('#action-dialog'));else $('#action-dialog').close();P.dialog=null;
  if(p?.result){if(p.bookId)await showLogbook(p.bookId);else if(p.assetId&&S.current)await showAsset(p.assetId,false)}
}
// Close controls are bound to the current live form in showRepairDialog.
$('#action-dialog').addEventListener('cancel',()=>{const p=P.dialog;P.dialog=null;if(p?.result)setTimeout(()=>{if(p.bookId)showLogbook(p.bookId);else if(p.assetId&&S.current)showAsset(p.assetId,false)},0)});
$('#actor')?.addEventListener('change',()=>{$('#action-dialog').close();P.dialog=null},true);

function repairCompositionScope(action,id){const requestId=S.detail.orders.find(w=>w.id===id)?.request_id??id;return S.detail.forms.find(f=>f.request_id===requestId&&['report','accept'].includes(f.stage)&&f.payload.composition_scope_snapshot)?.payload.composition_scope_snapshot;}
