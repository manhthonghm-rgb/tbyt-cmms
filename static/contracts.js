'use strict';
const CW={actor:null,tab:'warranties',filters:{},offset:0,response:null,dialog:null};
const cwStatuses={UNKNOWN:'Chưa đủ mốc',NOT_STARTED:'Chưa bắt đầu',ACTIVE:'Trong thời hạn ghi nhận',EXPIRED:'Đã qua hạn ghi nhận'};
const cwLabels={provider:'Bên bảo hành',contact:'Liên hệ',starts_on:'Bắt đầu bảo hành',expires_on:'Hết ngày',scope:'Phạm vi / lưu ý',source_ref:'Nguồn / căn cứ ghi nhận'};
const cwFiles=new Map();
let cwTabId;try{cwTabId=sessionStorage.getItem('cw-tab-id');if(!cwTabId){cwTabId=crypto.randomUUID();sessionStorage.setItem('cw-tab-id',cwTabId);}}catch{cwTabId=crypto.randomUUID();}
function cwField(name,label,value='',type='text',required=false){return `<label class="field">${esc(label)}${required?' *':''}<input name="${esc(name)}" type="${type}" value="${esc(value||'')}" ${required?'required':''}></label>`;}
function cwWarrantyFields(prefix,fields={},requireSource=false){return `<div class="cw-grid">${Object.entries(cwLabels).map(([k,label])=>cwField(prefix+k,label,fields[k],['starts_on','expires_on'].includes(k)?'date':'text',requireSource&&k==='source_ref')).join('')}</div>`;}
function cwDeviceLabel(device){
  const codes=[device.asset_code,device.serial_number].filter(Boolean);
  return [device.device_name,...(codes.length?codes:[device.device_id]),device.site].filter(Boolean).join(' · ');
}
function cwSafe(task){return Promise.resolve().then(task).catch(e=>toast(e.message,true));}

async function contractsPage(){
  if(CW.actor!==S.current?.id)Object.assign(CW,{actor:S.current?.id,tab:'warranties',filters:{},offset:0,response:null,dialog:null});
  const actor=S.current?.id,view=S.viewSeq=(S.viewSeq||0)+1,tab=CW.tab;
  if($('#cw-json'))$('#cw-json').disabled=true;
  const response=await queryLoad('cw',()=>api('/api/'+tab+'?'+new URLSearchParams({...CW.filters,...(tab==='warranties'?{tracked:'1'}:{}),limit:50,offset:CW.offset})));
  if(view!==S.viewSeq||actor!==S.current?.id||S.page!=='contracts')return;
  CW.response=response;if(CW.offset&&CW.offset>=response.total){CW.offset=0;return contractsPage();}
  const manage=response.can_manage,contractTab=tab==='contracts',f=CW.filters;
  $('#main').innerHTML=`<div class="page-head"><div><h1>Hợp đồng &amp; Bảo hành</h1><p>Theo dõi hợp đồng và bảo hành của thiết bị mới mua.</p></div><div class="actions">${manage?`<button class="btn primary" id="cw-create">${contractTab?'Ghi hợp đồng đã ký':'Ghi nhận bảo hành'}</button>`:''}</div></div>
  <div class="actions cw-tabs" role="tablist" aria-label="Loại danh sách">${manage?`<button class="btn ${contractTab?'primary':'secondary'}" role="tab" aria-selected="${contractTab}" data-cw-tab="contracts">Hợp đồng</button>`:''}<button class="btn ${!contractTab?'primary':'secondary'}" role="tab" aria-selected="${!contractTab}" data-cw-tab="warranties">Bảo hành theo thiết bị</button></div>
  <p class="mini-info">${contractTab?'':'Danh sách gồm thiết bị đã được ghi nhận bảo hành; thiết bị cũ chưa ghi nhận không phải bổ sung đại trà. '}${manage?'VT-TBYT nhập/sửa; điều chỉnh tạo phiên bản mới.':'Tra cứu máy trong phạm vi được phép; tệp hợp đồng đầy đủ không được cấp thêm quyền.'} Ngày đánh giá: ${esc(response.today)} · UTC+7. Thời hạn ghi nhận không quyết định quyền sử dụng hoặc việc được bảo hành miễn phí.</p>
  <form id="cw-filters" class="panel panel-body">
    <div class="cw-search-line">${queryField('q',contractTab?'Tìm số hợp đồng, bên cung cấp':'Tìm thiết bị, mã, serial, hợp đồng, liên hệ',f.q||'')}<div class="actions"><button class="btn primary" type="submit">Lọc</button><button class="btn secondary" type="button" id="cw-clear">Xóa lọc</button><button class="btn secondary" type="button" id="cw-export">Xuất Excel kết quả lọc</button><button class="btn secondary" type="button" id="cw-json">Xuất JSON</button></div></div>
    ${contractTab?'':'<details class="query-advanced"><summary>Bộ lọc khác</summary><div class="cw-grid">'+querySelect('site','Cơ sở',response.sites,f.site||'')+querySelect('department_id','Khoa / phòng',response.departments,f.department_id||'')+querySelect('status','Thời hạn',Object.entries(cwStatuses).map(([value,label])=>({value,label})),f.status||'')+querySelect('linked','Liên kết hợp đồng',[{value:'1',label:'Đã liên kết'},{value:'0',label:'Chưa liên kết'}],f.linked||'')+queryField('expiry_from','Hết hạn từ ngày',f.expiry_from||'','date')+queryField('expiry_to','Đến hết ngày',f.expiry_to||'','date')+'</div></details>'}
  </form>
  ${queryPager(response,'cw')}<p class="mini-info">${contractTab?'Mỗi dòng là một hợp đồng.':`${response.filtered_device_count} thiết bị trong kết quả; một máy có thể có nhiều điều khoản.`} Xuất toàn bộ kết quả lọc trong quyền xem.</p>
  <div class="table-wrap"><table class="cw-table ${contractTab?'cw-contract-list':'cw-warranty-list'}"><thead><tr>${contractTab?'<th>Hợp đồng</th><th>Bên cung cấp / liên hệ</th><th>Thiết bị</th><th>Thao tác</th>':'<th>Thiết bị</th><th>Hợp đồng / bên bảo hành</th><th>Thời hạn</th><th>Phạm vi / liên hệ</th><th>Nguồn cũ</th><th>Thao tác</th>'}</tr></thead><tbody>${response.rows.map(row=>contractTab?`<tr><td><b>${esc(row.number)}</b><small>Ngày ký ${esc(row.signed_on)}</small></td><td>${esc(row.supplier)}<small>${esc(row.contact||'Chưa có liên hệ')}</small></td><td>${row.device_count}</td><td><div class="actions"><button class="btn secondary" data-cw-contract="${esc(row.id)}">Xem / sửa</button><button class="btn secondary" data-cw-renew-contract="${esc(row.id)}" ${row.warranty_count?'':'disabled'}>Gia hạn/điều chỉnh</button></div></td></tr>`:`<tr><td><b>${esc(row.device_name)}</b><small>${esc(row.asset_code||'Chưa có mã')} · ${esc(row.serial_number||'Chưa có serial')}</small><small>${esc(row.department_name||'Chưa liên kết khoa')} · ${esc(row.site||'Chưa rõ cơ sở')}</small></td><td>${esc(row.contract_number||'Chưa liên kết hợp đồng')}<small>${esc(row.fields.provider||'Chưa ghi bên bảo hành')}</small></td><td><span class="badge ${row.status==='EXPIRED'?'cw-expired':row.status==='ACTIVE'?'teal':'gray'}">${esc(cwStatuses[row.status])}</span><small class="cw-dates"><span>${esc(row.fields.starts_on||'Chưa rõ bắt đầu')}</span> → <span>${esc(row.fields.expires_on||'Chưa rõ hết hạn')}</span></small></td><td>${esc(row.fields.scope||'Chưa ghi phạm vi')}<small>${esc(row.fields.contact||'Chưa có liên hệ')}</small><small>${esc(row.fields.source_ref||'Chưa có căn cứ mới')}</small></td><td>${esc(row.legacy_text||'Không có ghi nhận cũ')}${row.legacy_conflict?'<small class="warning-box">Sai khác với hạn trong Sổ cũ; giữ cả hai nguồn.</small>':row.legacy_needs_review?'<small>Văn bản cũ cần đối chiếu, chưa tự tính ngày.</small>':''}</td><td><div class="actions">${row.revision?`<button class="btn secondary" data-cw-history="${esc(row.id)}">Lịch sử</button>`:''}${manage?`<button class="btn secondary" data-cw-row="${esc(row.id)}">${row.revision?'Gia hạn/điều chỉnh':'Ghi nhận'}</button>`:''}</div></td></tr>`).join('')||queryEmpty(contractTab?4:6)}</tbody></table></div>`;
  document.querySelectorAll('[data-cw-tab]').forEach(n=>n.onclick=()=>{CW.tab=n.dataset.cwTab;CW.filters={};CW.offset=0;cwSafe(contractsPage);});
  $('#cw-filters').onsubmit=e=>{e.preventDefault();CW.filters=queryValues(e.target);CW.offset=0;cwSafe(contractsPage);};
  $('#cw-clear').onclick=()=>{CW.filters={};CW.offset=0;cwSafe(contractsPage);};queryBindPager(response,'cw',offset=>{CW.offset=offset;cwSafe(contractsPage);});
  for(const [id,format]of [['cw-export','xlsx'],['cw-json','json']])$('#'+id).onclick=()=>cwSafe(()=>download('/api/'+tab+'/export?'+new URLSearchParams({...CW.filters,...(tab==='warranties'?{tracked:'1'}:{}),format}),tab+'.'+format));
  if(manage)$('#cw-create').onclick=()=>cwSafe(()=>contractTab?cwEditContract():cwNewWarranty());
  if(!response.can_export)for(const id of ['cw-export','cw-json']){$('#'+id).disabled=true;$('#'+id).title='Cần quyền xuất trong phạm vi tương ứng';}
  document.querySelectorAll('[data-cw-contract]').forEach(n=>n.onclick=()=>cwSafe(()=>cwEditContract(n.dataset.cwContract)));
  document.querySelectorAll('[data-cw-renew-contract]').forEach(n=>n.onclick=()=>cwSafe(()=>cwRenewContract(n.dataset.cwRenewContract)));
  document.querySelectorAll('[data-cw-history]').forEach(n=>n.onclick=()=>cwSafe(()=>cwHistory(n.dataset.cwHistory)));
  document.querySelectorAll('[data-cw-row]').forEach(n=>n.onclick=()=>{const row=response.rows.find(r=>r.id===n.dataset.cwRow);cwSafe(()=>row.revision?cwAmend([row]):cwNewWarranty(row.device_id));});
  if(typeof polishTables==='function')polishTables();
}

function cwDialog(title,entity,html,initial={},baseRevision){
  let dialog=$('#cw-dialog');if(!dialog){dialog=document.createElement('dialog');dialog.id='cw-dialog';document.body.append(dialog);}
  const saved=workDraftOpen('contracts-warranty:'+cwTabId,entity),state={saved,entity,busy:false,actor:S.current?.id,file:cwFiles.get(saved.draftKey)||null};
  if(saved.baseRevision===undefined&&baseRevision!==undefined)saved.baseRevision=baseRevision;
  CW.dialog=state;state.flow=sessionFlow(CW,state,dialog);
  dialog.innerHTML=`<form id="cw-form"><header class="dialog-head"><h2>${esc(title)}</h2></header><div class="cw-form-content">${html}<p id="cw-error" class="form-error" role="alert"></p><p id="cw-draft-status" class="mini-info" role="status"></p></div><footer class="dialog-foot"><button type="button" class="btn secondary" id="cw-cancel">Đóng / giữ nội dung</button><button type="submit" class="btn primary">Lưu</button></footer></form>`;
  const form=$('#cw-form'),values={...initial,...saved.values};
  for(const [name,value]of Object.entries(values)){const n=form.elements.namedItem(name);if(n&&n.type!=='file'){if(n.type==='checkbox')n.checked=value===true;else n.value=value??'';}}
  const capture=()=>{if(state.busy||saved.pending)return;saved.values={...saved.values};for(const n of form.querySelectorAll('[name]'))if(n.type!=='file')saved.values[n.name]=n.type==='checkbox'?n.checked:n.value;workDraftKeep(saved);$('#cw-draft-status').textContent=workDraftNotice(saved);};
  form.oninput=capture;form.onchange=capture;$('#cw-cancel').onclick=()=>{capture();workspaceClose(dialog);};
  const view={dialog,form,state},file=form.elements.namedItem('contract_file');state.canUpload=!!file&&!file.disabled;
  if(file){file.onchange=()=>{state.file=file.files[0]||null;if(state.file)cwFiles.set(saved.draftKey,state.file);else cwFiles.delete(saved.draftKey);saved.selectedFile=state.file?{name:state.file.name,bytes:state.file.size}:null;workDraftKeep(saved);cwFileNotice(view);};cwFileNotice(view);}
  cwLock(view);$('#cw-draft-status').textContent=workDraftNotice(saved);if(saved.pending)form.querySelector('[type=submit]').textContent='Gửi lại đúng yêu cầu';
  workspaceHold(dialog,entity,state,form);workspaceOpen(dialog,'wide');return view;
}

function cwFileNotice(view){const n=view.form.querySelector('#cw-file-status'),s=view.state.saved;if(n)n.textContent=view.state.file?'Đã chọn '+view.state.file.name+' · chỉ gửi khi Lưu.':s.pending?.upload?'Đang khôi phục yêu cầu có tệp '+s.pending.upload.file_name+'. Kiểm tra kết quả trước; nếu chưa nhận cần chọn lại đúng tệp.':s.selectedFile?'Chọn lại '+s.selectedFile.name+' để đính kèm; nội dung form vẫn được giữ.':'Chưa chọn tệp mới; không bắt buộc.';}
function cwLock(view){const {state,form}=view;workDraftLock(form,state.saved,state.busy);if(!state.busy&&!state.saved.pending)state.refresh?.();const file=form.elements.namedItem('contract_file');if(file&&state.canUpload&&state.saved.pending?.upload&&!state.busy)file.disabled=false;}
async function cwSaveRequest(view,path,body){
  if(!body.upload)return api(path,body,view.state.flow);
  const {state}=view,found=await api('/api/contracts/result',body,state.flow);if(found.result)return found.result;
  const file=state.file;if(!file)throw new Error('Chưa xác định kết quả. Chọn lại đúng tệp để tiếp tục cùng yêu cầu; nội dung form được giữ.');
  const sha=await workFileDigest(file);if(!flowCurrent(state.flow))throw staleResponse();
  if(sha!==body.upload.sha256||file.size!==body.upload.bytes||file.name!==body.upload.file_name)throw new Error('Tệp khác yêu cầu đang giữ. Chọn lại đúng tệp gốc; chưa gửi yêu cầu mới.');
  const meta=new TextEncoder().encode(JSON.stringify(S.operational?operationalPayload(body):body)),prefix=new Uint8Array(4);new DataView(prefix.buffer).setUint32(0,meta.length);
  return guardedRequest('/api/contracts/save-file',{method:'POST',headers:{'Content-Type':'application/octet-stream','X-CSRF-Token':S.csrf},body:new Blob([prefix,meta,file])},60000,state.flow);
}

function cwWireSubmit(view,path,build){
  const {form,state,dialog}=view,saved=state.saved;
  form.onsubmit=async event=>{
    event.preventDefault();if(state.busy||!flowCurrent(state.flow))return;state.busy=true;let attempt;
    try{
      const body=saved.pending||{...build(form),simulation_ack:true,request_key:crypto.randomUUID()};cwLock(view);form.querySelector('[type=submit]').disabled=true;
      if(!saved.pending&&state.file){body.upload={file_name:state.file.name,bytes:state.file.size,sha256:await workFileDigest(state.file)};if(!flowCurrent(state.flow))return;}
      attempt=workDraftAttempt(saved,body);cwLock(view);
      await cwSaveRequest(view,path,attempt.body);if(!flowCurrent(state.flow))return;workDraftDone(saved);cwFiles.delete(saved.draftKey);workspaceForget(dialog);dialog.close();CW.dialog=null;await contractsPage();toast('Đã lưu; lịch sử trước được giữ.');
    }catch(error){if(!flowCurrent(state.flow))return;if(attempt)workDraftFailed(saved,error,attempt.wasUncertain);const node=$('#cw-error');node.textContent=error.message+' '+(saved.pending?'Chưa xác định kết quả; giữ nguyên yêu cầu để gửi lại.':'Chưa lưu; nội dung đang nhập được giữ.');node.tabIndex=-1;node.focus({preventScroll:true});node.scrollIntoView({block:'nearest'});}
    finally{state.busy=false;if(flowCurrent(state.flow)){cwLock(view);form.querySelector('[type=submit]').disabled=false;form.querySelector('[type=submit]').textContent=saved.pending?'Gửi lại đúng yêu cầu':'Lưu';$('#cw-draft-status').textContent=workDraftNotice(saved);}}
  };
}

function cwCompareDraft(view,current,summary){
  const saved=view.state.saved;
  if(saved.pending||Object.entries(current).every(([key,value])=>JSON.stringify(saved[key])===JSON.stringify(value)))return;
  const box=document.createElement('aside');box.className='warning-box';box.setAttribute('role','status');
  box.innerHTML=`<p>Hồ sơ đã có phiên bản mới. Nội dung đang nhập vẫn được giữ; đối chiếu dữ liệu máy chủ trước khi lưu.</p><details><summary>Dữ liệu máy chủ hiện tại</summary>${summary}</details><button type="button" class="btn secondary" data-cw-rebase>Giữ nội dung nhập, dùng phiên bản mới</button>`;
  view.form.querySelector('.cw-form-content').prepend(box);
  box.querySelector('[data-cw-rebase]').onclick=()=>{Object.assign(saved,current);workDraftKeep(saved);box.remove();$('#cw-error').textContent='Đã chọn phiên bản hiện tại làm căn cứ; nội dung đang nhập chưa được lưu.';};
}

async function cwEditContract(id=null){
  const stamp=sessionStamp(),view=S.viewSeq;
  const options=await api('/api/contracts/options');
  if(!sessionMatches(stamp)||view!==S.viewSeq||S.page!=='contracts')return;
  const detail=id?await api('/api/contracts/detail/'+encodeURIComponent(id)):null;
  if(!sessionMatches(stamp)||view!==S.viewSeq||S.page!=='contracts')return;
  const existing=new Set((detail?.warranties||[]).map(w=>w.device_id)),initial={number:detail?.number||'',signed_on:detail?.signed_on||'',supplier:detail?.supplier||'',contact:detail?.contact||''};
  for(const [key,value]of Object.entries(detail?.common_template||{}))initial['w_'+key]=value;
  for(const d of detail?.documents||[])initial['doc_'+d.version_id]=true;
  const html=`<p class="mini-info">Ba trường có dấu * là đủ để ghi hợp đồng. Chưa có ngày bảo hành hoặc tệp vẫn lưu được; ngày ký không tự thành ngày bắt đầu bảo hành.</p><div class="cw-grid">${cwField('number','Số hợp đồng',initial.number,'text',true)}${cwField('signed_on','Ngày ký',initial.signed_on,'date',true)}<label class="field">Bên cung cấp *<input name="supplier" list="cw-suppliers" required><datalist id="cw-suppliers">${options.suppliers.map(v=>`<option value="${esc(v)}">`).join('')}</datalist></label>${cwField('contact','Liên hệ chung',initial.contact)}</div><p id="cw-duplicate" class="mini-info"></p>
  <fieldset><legend>Đính kèm hợp đồng ngay tại đây (tùy chọn)</legend><label class="field">Chọn tệp mới · tối đa 8 MiB<input type="file" name="contract_file" accept=".pdf,.docx,.xlsx,.txt,.png,.jpg,.jpeg" ${options.can_upload?'':'disabled'}></label><p id="cw-file-status" class="mini-info" role="status"></p><p class="mini-info">${options.can_upload?'Chọn tệp rồi bấm Lưu cùng form. Tệp thuộc hợp đồng, không cần chọn máy để tải tệp.':'Cần quyền tệp và tài chính toàn phạm vi hiện có để đính kèm toàn hợp đồng; vẫn có thể lưu thông tin hợp đồng.'}</p></fieldset>
  <details ${id?'':'open'}><summary>Điều khoản chung khi thêm thiết bị</summary>${cwWarrantyFields('w_',detail?.common_template||{})}<p class="mini-info">${id?'Sửa mẫu chung không thay điều khoản đã lưu; dùng Gia hạn/điều chỉnh để đổi các máy đã liên kết.':'Bên bảo hành và liên hệ để trống sẽ dùng bên cung cấp/liên hệ chung.'}</p></details>
  <fieldset><legend>${id?'Thêm thiết bị hiện có':'Chọn thiết bị hiện có'}</legend><label class="field">Tìm máy để chọn<input id="cw-device-search" type="search"></label><p id="cw-selection-count" role="status"></p><div class="cw-device-options">${options.devices.map(d=>`<div class="cw-device-option" data-cw-device-option><label class="check-field"><input type="checkbox" name="device_${esc(d.device_id)}" ${existing.has(d.device_id)?'disabled':''}><span>${esc(cwDeviceLabel(d))} ${existing.has(d.device_id)?'· đã liên kết':''}</span></label><details data-cw-exception="${esc(d.device_id)}" hidden></details></div>`).join('')}</div></fieldset>
  <details><summary>Tệp đã lưu (tùy chọn)</summary><p class="mini-info">Chọn đúng phiên bản trong kho tệp hiện có. Khoa không được cấp thêm quyền tải toàn hợp đồng.</p>${options.documents.map(d=>`<label class="check-field"><input type="checkbox" name="doc_${esc(d.version_id)}"><span>${esc(d.title)} · ${esc(d.file_name)} · phiên bản ${d.revision}</span></label>`).join('')||'<p>Chưa có tệp phù hợp quyền. Có thể bổ sung sau từ kho tệp hiện có.</p>'}</details>${detail?`<details><summary>Lịch sử hợp đồng (${detail.versions.length} phiên bản)</summary>${detail.versions.map(v=>`<p>Phiên bản ${v.revision}: ${esc(v.data.number)} · ${esc(v.data.supplier)} · ${esc(v.data.signed_on)}</p>`).join('')}</details>`:''}`;
  const modal=cwDialog(id?'Hợp đồng đã ký · xem/sửa':'Ghi hợp đồng đã ký','contract:'+(id||'new'),html,initial,detail?.revision||0);
  if(detail)cwCompareDraft(modal,{baseRevision:detail.revision},`<p>Phiên bản ${detail.revision}: ${esc(detail.number)} · ${esc(detail.signed_on)} · ${esc(detail.supplier)} · ${esc(detail.contact||'Chưa có liên hệ')}</p>`);
  for(const doc of options.documents){const input=modal.form.elements.namedItem('doc_'+doc.version_id);if(input){const button=document.createElement('button');button.type='button';button.className='btn secondary small';button.textContent='Tải phiên bản tệp';button.onclick=()=>cwSafe(()=>download('/api/registry/file/'+encodeURIComponent(doc.version_id),doc.file_name));input.closest('label').after(button);}}
  const refresh=()=>{let count=0;for(const d of options.devices){const checked=modal.form.elements.namedItem('device_'+d.device_id).checked;const exception=modal.form.querySelector('[data-cw-exception="'+d.device_id+'"]');exception.hidden=!checked;if(checked&&!exception.childElementCount){exception.innerHTML=`<summary>Ngoại lệ riêng máy này</summary><p class="mini-info">Thông tin để trống dùng điều khoản chung. Muốn ghi mốc ngày riêng hoặc chưa rõ ngày, chọn bên dưới.</p><label class="check-field"><input type="checkbox" name="o_${esc(d.device_id)}_dates"><span>Ghi mốc ngày riêng (có thể để trống khi chưa rõ)</span></label>${cwWarrantyFields('o_'+d.device_id+'_')}`;for(const n of exception.querySelectorAll('[name]')){const value=modal.state.saved.values?.[n.name];if(value!==undefined){if(n.type==='checkbox')n.checked=value===true;else n.value=value??'';}}}if(exception.childElementCount){const ownDates=modal.form.elements.namedItem('o_'+d.device_id+'_dates').checked;for(const key of ['starts_on','expires_on'])modal.form.elements.namedItem('o_'+d.device_id+'_'+key).disabled=!ownDates;}if(checked)count++;}$('#cw-selection-count').textContent=`Đã chọn ${count} máy để ${id?'thêm liên kết':'ghi nhận điều khoản'}.`;const input=modal.form.elements.number.value;const duplicate=options.contracts.find(c=>c.number===input&&c.id!==id);$('#cw-duplicate').textContent=duplicate?'Đã có hợp đồng cùng số; nên mở hồ sơ hiện có để đối chiếu trước khi ghi thêm.':'';};
  modal.form.addEventListener('change',refresh);modal.form.elements.number.addEventListener('input',refresh);modal.state.refresh=refresh;cwLock(modal);
  $('#cw-device-search').oninput=event=>{const q=event.target.value.toLocaleLowerCase('vi');modal.form.querySelectorAll('[data-cw-device-option]').forEach(n=>n.hidden=!n.querySelector('label').textContent.toLocaleLowerCase('vi').includes(q));};
  cwWireSubmit(modal,'/api/contracts/save',form=>{
    const data=Object.fromEntries(new FormData(form)),devices=[],overrides={};
    for(const d of options.devices)if(form.elements.namedItem('device_'+d.device_id).checked){devices.push({device_id:d.device_id,expected_revision:d.device_revision});const fields={};for(const key of Object.keys(cwLabels)){const value=data['o_'+d.device_id+'_'+key];if(value)fields[key]=value;}if(form.elements.namedItem('o_'+d.device_id+'_dates').checked)for(const key of ['starts_on','expires_on'])fields[key]=data['o_'+d.device_id+'_'+key]||'';if(Object.keys(fields).length)overrides[d.device_id]=fields;}
    const documents=options.documents.filter(d=>form.elements.namedItem('doc_'+d.version_id).checked).map(d=>({document_id:d.document_id,version_id:d.version_id}));
    for(const old of detail?.documents||[])if(!options.documents.some(d=>d.version_id===old.version_id))documents.push(old);
    return {contract_id:id,expected_revision:modal.state.saved.baseRevision,number:data.number,signed_on:data.signed_on,supplier:data.supplier,contact:data.contact,common:Object.fromEntries(Object.keys(cwLabels).map(k=>[k,data['w_'+k]||''])),devices,overrides,documents};
  });
}

async function cwNewWarranty(deviceId=null){
  const stamp=sessionStamp(),view=S.viewSeq,options=await api('/api/contracts/options');if(!sessionMatches(stamp)||view!==S.viewSeq||S.page!=='contracts')return;
  const html=`<p class="mini-info">Ghi nhận bảo hành cho thiết bị mới mua khi chưa có hồ sơ hợp đồng trong phần mềm. Giữ đúng thiết bị và căn cứ nguồn.</p><div class="cw-grid"><label class="field">Thiết bị *<select name="device_id" required><option value="">Chọn thiết bị</option>${options.devices.map(d=>`<option value="${esc(d.device_id)}">${esc(cwDeviceLabel(d))}</option>`).join('')}</select></label><label class="field">Hợp đồng (nếu có)<select name="contract_id"><option value="">Chưa liên kết hợp đồng</option>${options.contracts.map(c=>`<option value="${esc(c.id)}">${esc(c.number)}</option>`).join('')}</select></label></div>${cwWarrantyFields('w_',{},true)}`;
  const old=CW.response?.rows?.find(r=>r.device_id===deviceId);
  const modal=cwDialog('Ghi nhận bảo hành','new-warranty:'+(deviceId||'new'),html,{device_id:deviceId||'',w_source_ref:old?.legacy_source||''});querySearchSelect(modal.form.elements.device_id);
  modal.form.elements.contract_id.onchange=()=>{if(!modal.form.elements.w_source_ref.value){const selected=options.contracts.find(c=>c.id===modal.form.elements.contract_id.value);if(selected)modal.form.elements.w_source_ref.value='Hợp đồng '+selected.number;}};
  cwWireSubmit(modal,'/api/warranties/save',form=>{const data=Object.fromEntries(new FormData(form)),device=options.devices.find(d=>d.device_id===data.device_id);return {device_id:data.device_id,expected_device_revision:device?.device_revision,contract_id:data.contract_id||null,fields:Object.fromEntries(Object.keys(cwLabels).map(k=>[k,data['w_'+k]||'']))};});
}

async function cwRenewContract(id){const stamp=sessionStamp(),view=S.viewSeq,detail=await api('/api/contracts/detail/'+encodeURIComponent(id));if(!sessionMatches(stamp)||view!==S.viewSeq||S.page!=='contracts')return;cwAmend(detail.warranties.map(w=>({...w,id:w.id,revision:w.revision,device_name:w.device_id})),id);}
function cwAmend(rows,contractId=null){
  const entity='amend:'+(contractId||rows.map(r=>r.id).sort().join(',')),single=rows.length===1;
  const html=`<p>Điều chỉnh ${rows.length} điều khoản. Phiên bản cũ được giữ; không thay Registry hoặc phiếu sửa chữa.</p>${single?cwWarrantyFields('w_',rows[0].fields):cwField('w_expires_on','Hết ngày mới','','date')+cwField('w_source_ref','Nguồn / căn cứ điều chỉnh','','text',true)}<p class="mini-info">Hạn gồm cả ngày được ghi theo UTC+7. Không tự tính từ ngày ký.</p>`;
  const initial={};if(single)for(const [k,v]of Object.entries(rows[0].fields))initial['w_'+k]=v;
  const modal=cwDialog('Gia hạn/điều chỉnh',entity,html,initial);if(!modal.state.saved.items)modal.state.saved.items=rows.map(r=>({id:r.id,expected_revision:r.revision}));
  cwCompareDraft(modal,{items:rows.map(r=>({id:r.id,expected_revision:r.revision}))},rows.map(r=>`<p>${esc(r.device_name||r.device_id)} · phiên bản ${r.revision}: ${Object.entries(cwLabels).map(([k,label])=>esc(label)+': '+esc(r.fields[k]||'Chưa ghi')).join(' · ')}</p>`).join(''));
  cwWireSubmit(modal,'/api/warranties/amend',form=>{const values=Object.fromEntries(new FormData(form));return {items:modal.state.saved.items,fields:single?Object.fromEntries(Object.keys(cwLabels).map(k=>[k,values['w_'+k]||''])):{expires_on:values.w_expires_on||'',source_ref:values.w_source_ref}};});
}
async function cwHistory(id){
  const stamp=sessionStamp(),view=S.viewSeq,result=await api('/api/warranties/history/'+encodeURIComponent(id));if(!sessionMatches(stamp)||view!==S.viewSeq||S.page!=='contracts')return;
  let dialog=$('#cw-history-dialog');if(!dialog){dialog=document.createElement('dialog');dialog.id='cw-history-dialog';document.body.append(dialog);}
  dialog.innerHTML=`<header class="dialog-head"><h2>Lịch sử bảo hành</h2></header><div class="cw-form-content">${result.versions.map(v=>`<article class="panel panel-body"><b>Phiên bản ${v.revision}</b><p>${esc(v.fields.starts_on||'Chưa rõ bắt đầu')} → ${esc(v.fields.expires_on||'Chưa rõ hết hạn')}</p><p>${esc(v.fields.scope||'Chưa ghi phạm vi')} · ${esc(v.fields.source_ref)}</p><small>${esc(recordTime(v.at))} · ${esc(v.reason)}</small></article>`).join('')}</div><footer class="dialog-foot"><button class="btn secondary" id="cw-history-close">Đóng</button></footer>`;$('#cw-history-close').onclick=()=>workspaceClose(dialog);workspaceOpen(dialog,'wide');
}
