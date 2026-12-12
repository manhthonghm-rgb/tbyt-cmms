'use strict';
async function operationalBoot(b){
  if(b.current&&$('#workspace-scripts')?.content){
    const stamp=sessionStamp();
    try{await loadWorkspaceScripts();}
    catch(error){
      if(!sessionMatches(stamp))return;
      connection.blocked=true;lockWorkspace();
      connectionPanel('Chưa tải xong không gian làm việc',error.message);
      $('#connection-retry').onclick=()=>location.reload();
      return;
    }
    if(!sessionMatches(stamp))return;
  }
  const organization=document.querySelector('.workspace-brand-full').textContent;
  document.title='CMMS | '+organization;
  document.body?.classList?.toggle('signed-out',!b.current);
  const role=document.querySelector('.role-label');
  role.replaceChildren();
  document.querySelector('.env').textContent=b.local_acceptance?'NGHIỆM THU LOCAL · Dữ liệu mẫu':b.test_fixture?'KIỂM THỬ · Dữ liệu giả lập · Tài khoản tạm':'DỮ LIỆU VẬN HÀNH · Tài khoản riêng';
  document.querySelector('.sidebar-foot').innerHTML='<strong>Quyền được kiểm tra tại máy chủ</strong><p>Danh tính từ phiên đăng nhập. Quyền khoa/cơ sở có hiệu lực và có thể thu hồi.</p>';
  document.querySelector('.notice p').textContent=contextLabel('Thao tác ghi vào dữ liệu vận hành. ','Dữ liệu kiểm thử riêng. ')+'Kỹ thuật ghi kết quả thực tế; khoa xác nhận tình trạng máy và tiếp nhận. Kiểm tra chuyên biệt thực hiện theo yêu cầu của thiết bị và quy trình.';
  if(b.local_acceptance)document.querySelector('.notice p').textContent='Bản sao nghiệm thu Local · Dữ liệu mẫu · '+(b.local_acceptance.scanner_available?'Bộ quét thật đang sẵn sàng. ':'Bộ quét chưa sẵn sàng; tệp chờ quét được giữ lại. ')+'Chứng chỉ thử và lịch sử được giữ để đối chiếu. Chưa cập nhật CMMS.';
  document.querySelectorAll('.nav').forEach(n=>n.disabled=!b.current);
  document.querySelector('[data-page=maintenance]').hidden=false;
  {const contractsNav=document.querySelector('[data-page=contracts]');if(contractsNav)contractsNav.hidden=!b.contracts_enabled;}
  if(b.setup_pending){
    $('#main').innerHTML=head('Chờ thiết lập quản trị','Chưa có tài khoản hoặc mật khẩu mặc định.')+'<section class="panel"><div class="panel-body"><p>Người quản trị cần thực hiện bước thiết lập trực tiếp trên console tin cậy. Trang web không có chức năng tự nhận quyền quản trị.</p><p>Chưa kích hoạt vận hành.</p></div></section>';
    return;
  }
  if(!b.current){
    $('#main').innerHTML="<header class=\"entry-header\"><a class=\"entry-brand\" href=\"/\" aria-label=\"CMMS — Trang chủ\"><img src=\"/mark.svg\" width=\"66\" height=\"66\" alt=\"CMMS\"><span><b class=\"entry-full-name\">CMMS Community</b><b class=\"entry-short-name\">CMMS</b><small class=\"entry-motto\">Quản lý thiết bị y tế</small><small class=\"entry-short-name\">Community</small></span></a><nav aria-label=\"Thông tin hệ thống\"><a href=\"#huong-dan\">Hướng dẫn</a><a href=\"#thong-bao\">Hỗ trợ</a></nav><a class=\"btn primary\" href=\"#login-form\">Đăng nhập <span aria-hidden=\"true\">↗</span></a></header>\n<section class=\"entry-hero\"><div class=\"entry-copy\"><p class=\"entry-eyebrow\">CMMS Community</p><h1>Quản lý thiết bị y tế</h1><p class=\"entry-lead\">Tra cứu hồ sơ, báo hỏng và theo dõi sửa chữa, bảo trì, kiểm định theo phạm vi được giao.</p><a class=\"btn entry-button\" href=\"#huong-dan\">Xem hướng dẫn sử dụng <span aria-hidden=\"true\">↓</span></a></div>\n<div class=\"entry-login\"><div class=\"entry-login-heading\"><div><h2 id=\"entry-login-title\">Đăng nhập hệ thống</h2><p>Dùng tài khoản đã được cấp để mở hồ sơ và công việc.</p></div></div><section class=\"panel\"><form id=\"login-form\" class=\"panel-body\" aria-labelledby=\"entry-login-title\"><label class=\"field\">Tên đăng nhập<input name=\"username\" autocomplete=\"username\" autocapitalize=\"none\" spellcheck=\"false\" aria-describedby=\"login-error\" required maxlength=\"64\"></label><label class=\"field\">Mật khẩu<input name=\"password\" type=\"password\" autocomplete=\"current-password\" aria-describedby=\"login-error\" required maxlength=\"256\"></label><p id=\"login-error\" role=\"alert\"></p><button class=\"btn primary\" type=\"submit\">Đăng nhập</button><p id=\"entry-login-note\" class=\"entry-login-note\">Truy cập theo tài khoản và phạm vi được cấp.</p><a class=\"entry-login-help\" href=\"#thong-bao\">Cần hỗ trợ đăng nhập?</a></form></section></div></section>"+publicInformation()+'<footer id="thong-bao" class="entry-footer" aria-label="Thông tin đơn vị và hỗ trợ"><div class="entry-footer-main"><div class="entry-footer-brand"><img src="/mark.svg" width="72" height="72" alt="CMMS"><div><p class="entry-footer-label">Hệ thống quản lý thiết bị</p><strong>CMMS Community</strong><p>CMMS Community</p></div></div><div class="entry-footer-contact"><p>Liên hệ quản trị viên của đơn vị để được hỗ trợ.</p></div></div><a class="entry-footer-top" href="#login-form">Về khu vực đăng nhập ↑</a></footer>';
    if(b.local_acceptance)$('#login-form').insertAdjacentHTML('beforebegin','<p class="mini-info" role="status"><strong>Nghiệm thu Local · Dữ liệu mẫu</strong><br>Dùng tài khoản nghiệm thu riêng được cấp cho Web Local.</p>');
    for(const el of document.querySelectorAll('.entry-full-name,.entry-footer-brand strong'))el.textContent=organization;
    $('#login-form').addEventListener('submit',async event=>{
      event.preventDefault();const form=event.currentTarget,button=form.querySelector('button');if(button.disabled)return;
      const values=Object.fromEntries(new FormData(form)),label=button.textContent,error=form.querySelector('#login-error');
      error.textContent='';button.disabled=true;button.textContent='Đang đăng nhập…';form.setAttribute('aria-busy','true');
      try{const r=await api('/api/session',values);form.reset();acceptSession(r);connection.expired=false;await operationalBoot(r);}
      catch(e){form.elements.password.value='';error.textContent=e.message;form.elements.password.focus();}
      finally{values.password='';button.disabled=false;button.textContent=label;form.removeAttribute('aria-busy');}
    });
    if(typeof bindPublicActivation==='function')bindPublicActivation();return;
  }
  const current=document.createElement('span');current.textContent=b.current.name;role.append(current);
  refreshOwnerBadge(b.current);
  const scan=document.createElement('button');scan.className='btn secondary small';scan.textContent='Quét QR';scan.id='scan-qr';role.append(scan);scan.onclick=openQrScanner;
  const logout=document.createElement('button');logout.className='btn secondary small';logout.textContent='Đăng xuất';logout.id='logout';role.append(logout);
  logout.onclick=async()=>{await api('/api/logout',{});try{if(typeof inspectionUploadForget==='function')inspectionUploadForget();}finally{try{sessionExpired();}finally{location.replace('/');}}};
  if(typeof assignmentNav==='function')assignmentNav();
  const nav=document.querySelector('nav');
  Object.assign(titles,{accounts:'Tài khoản & quyền',policies:'Chính sách & nguồn'});
  for(const [page,label,permission] of [['accounts','Tài khoản & quyền','auth_manage'],['policies','Chính sách & nguồn','read']]){
    let node=nav.querySelector(`[data-page=${page}]`);
    if(!node){node=document.createElement('button');node.dataset.page=page;node.className='nav';node.textContent=label;nav.append(node);node.onclick=()=>go(page);}
    node.hidden=!can(permission);node.disabled=false;
  }
  S.pilot=false;
  await restoreAppNavigation();
  if(typeof assignmentBadge==='function')assignmentBadge();
}

function operationalPayload(body){
  if(!S.operational)return body;
  const result={...body};if(Object.hasOwn(result,'simulation_ack'))result.operational_ack=result.simulation_ack===true&&(!Object.hasOwn(result,'operational_ack')||result.operational_ack===true);else if(!Object.hasOwn(result,'operational_ack'))result.operational_ack=true;delete result.simulation_ack;if(result.decision==='CHO_PHEP_MO_PHONG')result.decision='CHO_PHEP';if(typeof result.priority==='string')result.priority=result.priority.replace('_MO_PHONG','');
  return result;
}

function refreshOwnerBadge(current){
  document.getElementById('owner-capability-badge')?.remove();
  if(current?.roles?.includes('owner_admin')){
    const badge=document.createElement('small');badge.id='owner-capability-badge';
    badge.textContent='Chủ quản · USER_ATTESTED · Không phải xác minh chuyên môn';
    document.querySelector('.role-label')?.append(badge);
  }
}
async function refreshOperationalAuthority(){
  const fresh=await api('/api/bootstrap');acceptSession(fresh);
  refreshOwnerBadge(fresh.current);
  if(!fresh.current){await operationalBoot(fresh);return false;}
  return true;
}

function policyGroups(){return {department_policy:'Tiếp nhận báo hỏng',repair_policy:'Sửa chữa',certification_policy:'Kiểm định',maintenance_policy:'Bảo trì',lifecycle_policy:'Phân loại và Kho thanh lý'};}
function policyStructureError(key,value){
  if(value==null)return '';
  if(typeof value!=='object'||Array.isArray(value))return 'Nội dung đang lưu không đúng cấu trúc chính sách. Giữ dữ liệu gốc để đối soát trước khi sửa.';
  const textFields=['source_ref',...(key==='department_policy'?['timezone']:key==='repair_policy'?['release_authority_source']:key==='maintenance_policy'?['procedure_source']:key==='lifecycle_policy'?['authority_source']:[])];
  if(textFields.some(field=>Object.hasOwn(value,field)&&typeof value[field]!=='string'))return 'Trường nguồn hoặc múi giờ đang lưu không đúng cấu trúc văn bản. Giữ dữ liệu gốc để đối soát trước khi sửa.';
  if(key==='repair_policy'&&Object.hasOwn(value,'checklist')&&(!Array.isArray(value.checklist)||value.checklist.some(item=>!item||typeof item!=='object'||Array.isArray(item)||['key','label','source_ref'].some(field=>typeof item[field]!=='string'))))return 'Checklist đang lưu không đúng cấu trúc. Giữ dữ liệu gốc để đối soát trước khi sửa.';
  if(key==='certification_policy'&&Object.hasOwn(value,'thresholds')&&(!Array.isArray(value.thresholds)||value.thresholds.some(item=>!Number.isSafeInteger(item))))return 'Các mốc nhắc đang lưu không đúng cấu trúc. Giữ dữ liệu gốc để đối soát trước khi sửa.';
  return '';
}
function policyValue(key,base,fields,checklist=[]){
  if(!Object.hasOwn(policyGroups(),key))throw Error('Nhóm chính sách không hợp lệ.');
  const structureError=policyStructureError(key,base);if(structureError)throw Error(structureError);
  const value=JSON.parse(JSON.stringify(base||{}));
  for(const field of ['mode','approved','revision','proposed_by','approved_by','withdrawn_by','at','authority_ref','source_document_id','source_version_id'])delete value[field];
  const required=(name,label)=>{const text=fields[name];if(typeof text!=='string'||!text.trim())throw Error('Cần nhập '+label+'.');return text;};
  const choice=(name,label)=>{if(!['true','false'].includes(fields[name]))throw Error('Cần chọn '+label+'.');return fields[name]==='true';};
  value.source_ref=required('source_ref','nguồn căn cứ');
  if(key==='department_policy'){value.timezone=required('timezone','múi giờ theo nguồn');value.ordinary_report_approval=false;value.correction_approval=false;}
  if(key==='repair_policy'){
    value.release_authority_source=required('release_authority_source','căn cứ thẩm quyền sử dụng lại');
    if(!checklist.length||checklist.length>100)throw Error('Checklist cần từ 1 đến 100 hạng mục có nguồn.');
    value.checklist=checklist.map(item=>{if(!item||['key','label','source_ref'].some(k=>typeof item[k]!=='string'||!item[k].trim()))throw Error('Mỗi hạng mục cần mã, nội dung và nguồn.');return {...item};});
    if(new Set(value.checklist.map(item=>item.key)).size!==value.checklist.length)throw Error('Mã hạng mục checklist không được trùng.');
  }
  if(key==='certification_policy'){
    if(fields.threshold_mode==='none')value.thresholds=[];
    else if(fields.threshold_mode==='custom'){
      const parts=required('thresholds','các mốc nhắc trước hạn').trim().split(/[\s,;]+/);
      if(parts.some(part=>!/^\d+$/.test(part)||!Number.isSafeInteger(Number(part))))throw Error('Mốc nhắc phải là số ngày nguyên không âm.');
      value.thresholds=parts.map(Number);
      if(new Set(value.thresholds).size!==value.thresholds.length)throw Error('Các mốc nhắc không được trùng.');
    }else throw Error('Cần chọn cách nhắc trước hạn.');
    value.expiry_inclusive=choice('expiry_inclusive','cách tính ngày hết hạn theo nguồn');
  }
  if(key==='maintenance_policy')value.procedure_source=required('procedure_source','nguồn quy trình bảo trì');
  if(key==='lifecycle_policy')value.authority_source=required('authority_source','căn cứ thẩm quyền phân loại và thanh lý');
  return value;
}
function policyRequestKey(form,payload){
  const signature=JSON.stringify(payload);
  if(form.dataset.requestPayload!==signature||!form.dataset.requestKey){form.dataset.requestPayload=signature;form.dataset.requestKey=crypto.randomUUID();}
  return form.dataset.requestKey;
}
function policyDetails(value,label,key){
  if(value==null)return '';
  const structureError=policyStructureError(key,value);
  if(structureError)return `<p class="policy-help" role="alert">${esc(structureError)}</p><details class="policy-details"><summary>Xem dữ liệu gốc cần đối soát (JSON)</summary><pre>${esc(JSON.stringify(value,null,2))}</pre></details>`;
  let content='';
  const line=(name,text)=>`<p><strong>${esc(name)}:</strong> ${esc(text??'Chưa chọn')}</p>`;
  if(key==='department_policy')content=line('Múi giờ',value.timezone)+line('Thiết lập duyệt báo hỏng đã lưu (lịch sử)',value.ordinary_report_approval===true?'Có':value.ordinary_report_approval===false?'Không':null)+'<p>Báo hỏng thường và đính chính quan sát mới được ghi trực tiếp theo quyền. Sự kiện cũ đang chờ không tự được duyệt.</p>';
  if(key==='repair_policy')content=line('Căn cứ thẩm quyền sử dụng lại',value.release_authority_source)+`<ol>${(value.checklist||[]).map(item=>`<li><strong>${esc(item.key)} · ${esc(item.label)}</strong><p>Nguồn: ${esc(item.source_ref)}</p></li>`).join('')}</ol>`;
  if(key==='certification_policy')content=line('Mốc nhắc trước hạn',Array.isArray(value.thresholds)?value.thresholds.length?value.thresholds.join(', ')+' ngày':'Không đặt mốc nhắc trước hạn':null)+line('Ngày hết hạn',value.expiry_inclusive===true?'Đến hạn hôm nay; quá hạn từ ngày tiếp theo':value.expiry_inclusive===false?'Ngày ghi trên nguồn được tính là quá hạn':null);
  if(key==='maintenance_policy')content=line('Nguồn quy trình bảo trì',value.procedure_source);
  if(key==='lifecycle_policy')content=line('Căn cứ thẩm quyền phân loại và thanh lý',value.authority_source);
  return `<p class="policy-source"><strong>Nguồn:</strong> ${esc(value.source_ref||'Chưa có nguồn')}</p><details class="policy-details"><summary>${esc(label)}</summary>${content}<details><summary>Dữ liệu gốc và dấu vết (JSON)</summary><pre>${esc(JSON.stringify(value,null,2))}</pre></details></details>`;
}
function policyCards(r){
  return Object.entries(policyGroups()).map(([key,label])=>{
    const current=r.policies[key],draft=r.drafts[key],reconcile=r.restore_reconciliation?.[key];
    const basic=current==null&&!reconcile&&r.basic_workflows?.[key]===true;
    const state=reconcile?'Cần đối soát sau khôi phục':policyStructureError(key,current)?'Cần đối soát cấu trúc dữ liệu':current?.approved?current.mode==='OPERATIONAL'&&current.source_ref?'Đã xác nhận cấu hình trong hệ thống · Phiên bản '+esc(current.revision):'Cần đối chiếu điều kiện hiệu lực':current?.withdrawn_by?'Đã thu hồi':basic?'Đang quản lý cơ bản. Chưa ghi nhận chính sách được phê duyệt trong hệ thống.':'Chưa có chính sách được phê duyệt trong hệ thống';
    const help=basic&&key==='repair_policy'?'<p class="policy-help">Kỹ thuật ghi nội dung sửa, kết quả thực tế và xác nhận đủ điều kiện bàn giao. Khoa chỉ xác nhận máy hoạt động bình thường và tiếp nhận, hoặc còn vấn đề và chưa tiếp nhận. Luồng hai bên hoàn tất bằng hai xác nhận này; kiểm tra chuyên biệt và quyết định riêng chỉ áp dụng khi hồ sơ thiết bị hoặc quy trình yêu cầu. Không ghi F02 hoặc chữ ký thay người khác. Thao tác theo quyền và phạm vi khoa/cơ sở.</p>':'';
    const lifecycleButtonNote=key==='lifecycle_policy'?'<p class="policy-help">Chỉ tài khoản chủ quản admin của Trưởng phòng Vật tư – Thiết bị y tế được chuyển thiết bị vào Kho thanh lý trên toàn viện. Mở thao tác trong chi tiết tài sản. Khi lưu, hệ thống kiểm tra chính sách, trạng thái thiết bị và tài liệu căn cứ.</p>':'';
    return `<article class="policy-card"><h2>${esc(label)}</h2><div class="policy-summary"><h3>Chính sách hiện hành trong hệ thống</h3><p class="policy-state">${state}</p>${current?.approved?'<p class="policy-help">Trạng thái này phản ánh cấu hình trong hệ thống; đối chiếu văn bản và thẩm quyền để xác định hiệu lực.</p>':''}${help}${lifecycleButtonNote}${reconcile?`<p class="policy-help">${esc(reconcile)}</p>`:''}${policyDetails(current,'Xem nội dung và dấu vết hiện hành',key)}</div><div class="policy-summary"><h3>Đề xuất đang lưu</h3><p>${draft?'Phiên bản đề xuất '+esc(draft.revision):'Chưa có đề xuất.'}</p>${policyDetails(draft,'Xem toàn bộ đề xuất đã lưu',key)}</div></article>`;
  }).join('');
}
function policyField(name,label,value='',multiline=false){return `<label class="field">${esc(label)}${multiline?`<textarea name="${name}" rows="3" required>${esc(value)}</textarea>`:`<input name="${name}" value="${esc(value)}" required>`}</label>`;}
function policyChoice(name,label,value,yes,no){return `<label class="field">${esc(label)}<select name="${name}" required><option value="">Chưa chọn — đối chiếu nguồn</option><option value="true"${value===true?' selected':''}>${esc(yes)}</option><option value="false"${value===false?' selected':''}>${esc(no)}</option></select></label>`;}
function policyChecklistRow(item={}){return `<div class="policy-checklist-row">${policyField('checklist_key','Mã hạng mục',item.key)}${policyField('checklist_label','Nội dung kiểm tra',item.label,true)}${policyField('checklist_source','Nguồn hạng mục',item.source_ref,true)}<button class="btn secondary small" type="button" data-policy-remove>Xóa hạng mục</button></div>`;}
function policyFields(key,value){
  if(policyStructureError(key,value))return policyDetails(value,'Dữ liệu gốc',key);
  let html=policyField('source_ref','Nguồn căn cứ: tên, phiên bản, mục/trang hoặc đường dẫn',value.source_ref,true);
  if(key==='department_policy')html+=policyField('timezone','Múi giờ IANA theo nguồn',value.timezone)+'<p class="policy-help">Báo hỏng thường và đính chính quan sát mới không cần duyệt riêng. Người ghi chịu trách nhiệm theo quyền và phạm vi hiện tại. Không tự duyệt sự kiện cũ; tiếp nhận báo hỏng không thay phê duyệt kinh phí hoặc kết luận kỹ thuật.</p>';
  if(key==='repair_policy')html+=policyField('release_authority_source','Căn cứ thẩm quyền quyết định sử dụng lại',value.release_authority_source,true)+'<div class="policy-checklist"><h3>Checklist theo nguồn</h3><p class="policy-help">Mỗi mã gắn với một hạng mục và nguồn. Không dùng “Đạt” thay “Không áp dụng”; chưa tự đặt tiêu chí kỹ thuật.</p><div data-policy-rows>'+(value.checklist||[]).map(policyChecklistRow).join('')+'</div><button class="btn secondary small" type="button" data-policy-add>Thêm hạng mục có nguồn</button></div>';
  if(key==='certification_policy'){
    const mode=Array.isArray(value.thresholds)?value.thresholds.length?'custom':'none':'';
    html+=`<label class="field">Cách nhắc trước hạn<select name="threshold_mode" required><option value="">Chưa chọn</option><option value="custom"${mode==='custom'?' selected':''}>Nhập mốc nhắc</option><option value="none"${mode==='none'?' selected':''}>Không đặt mốc nhắc</option></select></label><label class="field" data-threshold-field${mode!=='custom'?' hidden':''}>Số ngày nhắc trước hạn, cách nhau bằng dấu phẩy<input name="thresholds" value="${esc(value.thresholds?.join(', ')||'')}"${mode==='custom'?' required':''}></label>`+policyChoice('expiry_inclusive','Cách hiểu ngày hết hạn theo nguồn',value.expiry_inclusive,'Ngày cuối: đến hạn hôm nay','Ngày cuối: đã quá hạn')+'<p class="policy-help">Mốc nhắc không phải chu kỳ kiểm định. Cách hiển thị ngày không thay kết luận về hiệu lực hoặc quyền sử dụng thiết bị.</p>';
  }
  if(key==='maintenance_policy')html+=policyField('procedure_source','Nguồn quy trình bảo trì áp dụng',value.procedure_source,true)+'<p class="policy-help">Dùng quy trình và tài liệu đúng phạm vi thiết bị. Không tự đặt chu kỳ hoặc lấy ngày hoàn thành làm kỳ tiếp theo.</p>';
  if(key==='lifecycle_policy')html+=policyField('authority_source','Căn cứ thẩm quyền phân loại, kết luận kỹ thuật và xử lý thanh lý',value.authority_source,true)+'<p class="policy-help">Cấp riêng quyền khoa/cơ sở theo tài liệu nguồn. Chờ thanh lý chưa phải đã thanh lý; rút đề nghị chưa cho phép sử dụng lại.</p>';
  return html;
}
function policySourceReady(version){return (version.usable??(version.safety==='CLEAN'))&&['READY','PRESERVED','NO_BENEFIT'].includes(version.status);}
function policySourceRecords(sources,approve=false,retry=false){
  return sources.map(doc=>`<article class="record"><h3>${esc(doc.title)}</h3><p>Mã tài liệu: <code>${esc(doc.id)}</code></p>${doc.versions.map(v=>`<div class="policy-source-version"><p><strong>${esc(v.file_name)} · phiên bản ${esc(v.revision)}</strong></p><p>${policySourceReady(v)?(v.validation_policy?'Đã kiểm tra định dạng và nội dung; chưa quét mã độc':'Đã qua kiểm tra tệp'):v.reason==='MALWARE_SCANNER_UNAVAILABLE'?'Đã lưu nguồn · chưa có bộ quét an toàn khả dụng; chưa dùng để phê duyệt':esc(attachmentStatuses[v.status]||v.status||'Chưa xác nhận an toàn')}</p><p>Mã phiên bản: <code>${esc(v.id)}</code></p><p>Nguồn: ${esc(v.metadata?.source_ref)}</p><details><summary>Dấu vết tệp gốc</summary><p>${esc(v.source_bytes)} byte · SHA-256: <code>${esc(v.source_sha)}</code></p><p>Tải lên: ${esc(recordTime(v.uploaded_at))}</p></details>${policySourceReady(v)?`<a class="btn secondary small" href="${APP_MOUNT}/api/registry/file/${encodeURIComponent(v.id)}">Tải bản gốc</a>${approve?` <button type="button" class="btn secondary small" data-policy-source-use="${esc(v.id)}">Chọn phiên bản để xét duyệt</button>`:''}`:''}${retry&&['QUARANTINE','ERROR'].includes(v.status)?` <button type="button" class="btn secondary small" data-policy-source-retry="${esc(v.id)}">Quét lại phiên bản này</button>`:''}</div>`).join('')}</article>`).join('')||'<p>Chưa có tài liệu trong kho nguồn chính sách chung.</p>';
}
function policySourcesPanel(r){
  if(!r.source_read_allowed)return '';
  return `<section class="panel policy-editor"><div class="panel-body"><h2>Nguồn chính sách chung</h2><p>Tài liệu dùng chung, không gắn vào hồ sơ thiết bị. Tải lên không tự phê duyệt chính sách.</p><div id="policy-source-records">${policySourceRecords(r.sources||[],can('policy_approve'),r.source_upload_allowed&&(r.content_validation_only||r.scanner_available))}</div><p id="policy-scanner-status" role="status">${r.content_validation_only?'Máy chủ kiểm tra định dạng và nội dung, không quét mã độc trong phiên bản này.':r.scanner_available?'Máy quét đang kết nối.':'Máy quét chưa kết nối. Tệp có bằng chứng quét còn hiệu lực vẫn dùng được; tệp chưa kiểm tra tiếp tục chờ máy chủ xử lý.'}</p><button class="btn secondary small" type="button" id="policy-source-refresh">Cập nhật trạng thái tệp</button><p id="policy-source-feedback" role="status"></p></div>${r.source_upload_allowed?`<form id="policy-source-upload" class="panel-body"><h3>Tải tài liệu nguồn</h3><label class="field">Tài liệu<select name="source_document"><option value="">Tạo tài liệu nguồn mới</option>${(r.sources||[]).map(d=>`<option value="${esc(d.id)}">${esc(d.title)} · phiên bản hiện tại ${esc(d.revision)}</option>`).join('')}</select></label>${policyField('title','Tên tài liệu nguồn')}${policyField('source_ref','Nguồn căn cứ và phiên bản tài liệu')}<label class="field">Tệp nguồn<input name="file" type="file" accept=".pdf,.txt,.docx,.xlsx,.png,.jpg,.jpeg" required></label><p>Tối đa 8 MiB. Với tài liệu Markdown, dùng bản .txt giữ nguyên nội dung; giữ tệp .md gốc trên máy.</p><p class="policy-error" role="alert" tabindex="-1"></p><button class="btn primary" type="submit">Tải và lưu nguồn</button></form>`:''}</section>`;
}
function bindPolicySources(r,active,approve){
  if(!r.source_read_allowed)return;
  const form=r.source_upload_allowed?$('#policy-source-upload'):null,feedback=$('#policy-source-feedback');let uploading=false,refreshing=false;
  const bindUse=()=>{document.querySelectorAll('[data-policy-source-use]').forEach(button=>button.onclick=()=>{
    if(!active()||!approve)return;
    const doc=r.sources.find(d=>d.versions.some(v=>v.id===button.dataset.policySourceUse)),version=doc?.versions.find(v=>v.id===button.dataset.policySourceUse);
    if(!version||!policySourceReady(version))return;
    approve.querySelector('[name="document_id"]').value=doc.id;approve.querySelector('[name="version_id"]').value=version.id;
    feedback.textContent='Đã chọn '+doc.title+' · phiên bản '+version.revision+'. Xem đề xuất và chọn quyết định; chưa ghi phê duyệt.';if(typeof workspaceBorrow==='function'&&approve.classList.contains('workspace-source'))workspaceBorrow(approve,'Quyết định theo thẩm quyền',button);
  });
  document.querySelectorAll('[data-policy-source-retry]').forEach(button=>button.onclick=async()=>{
    if(!active()||button.disabled||!r.source_upload_allowed||(!r.content_validation_only&&!r.scanner_available))return;
    button.disabled=true;
    try{await api('/api/registry/retry-file',{simulation_ack:true,request_key:crypto.randomUUID(),version_id:button.dataset.policySourceRetry});if(!active())return;feedback.textContent='Đã yêu cầu quét lại đúng phiên bản. Chọn Cập nhật trạng thái tệp sau khi máy quét trả kết quả.';await refresh();}
    catch(e){if(active()){feedback.textContent=e.message;button.disabled=false;}}
  });};
  const refresh=async()=>{if(!active()||refreshing)return;refreshing=true;try{const current=await api('/api/operational/policies');if(!active())return;
    r.sources=current.sources||[];r.source_read_allowed=current.source_read_allowed;r.source_upload_allowed=current.source_upload_allowed;r.scanner_available=current.scanner_available;r.content_validation_only=current.content_validation_only;
    $('#policy-source-records').innerHTML=current.source_read_allowed?policySourceRecords(r.sources,!!approve,r.source_upload_allowed&&(r.content_validation_only||r.scanner_available)):'<p>Quyền xem nguồn đã thay đổi; tải lại trang để tiếp tục.</p>';bindUse();
    $('#policy-scanner-status').textContent=r.content_validation_only?'Máy chủ kiểm tra định dạng và nội dung, không quét mã độc trong phiên bản này.':r.scanner_available?'Máy quét đang kết nối.':'Máy quét chưa kết nối. Tệp có bằng chứng quét còn hiệu lực vẫn dùng được; tệp chưa kiểm tra tiếp tục chờ máy chủ xử lý.';
    if(form){form.querySelector('[type="submit"]').disabled=!current.source_upload_allowed||uploading;const select=form.elements.source_document,selected=select.value;
      select.innerHTML='<option value="">Tạo tài liệu nguồn mới</option>'+r.sources.map(d=>`<option value="${esc(d.id)}">${esc(d.title)} · phiên bản hiện tại ${esc(d.revision)}</option>`).join('');select.value=r.sources.some(d=>d.id===selected)?selected:'';select.onchange();}
  }finally{refreshing=false;}};
  $('#policy-source-refresh').onclick=async()=>{try{await refresh();}catch(e){if(active())feedback.textContent=e.message;}};
  bindUse();if(!form)return;
  form.elements.source_document.onchange=()=>{const existing=!!form.elements.source_document.value;form.elements.title.disabled=existing;form.elements.title.required=!existing;};form.elements.source_document.onchange();
  form.onsubmit=async event=>{event.preventDefault();if(!active()||uploading||!r.source_upload_allowed)return;const error=form.querySelector('.policy-error');error.textContent='';
    try{if(!form.reportValidity())return;const fields=Object.fromEntries(new FormData(form)),file=form.elements.file.files[0];if(!file||file.size<1||file.size>8*1024*1024)throw Error('Chọn tệp nguồn từ 1 byte đến 8 MiB.');
      const payload={simulation_ack:true,policy_source:true,classification:'DOCUMENT',file_name:file.name,metadata:{source_ref:fields.source_ref}};
      if(fields.source_document){const doc=r.sources.find(d=>d.id===fields.source_document);if(!doc)throw Error('Tài liệu đã thay đổi; cập nhật trạng thái trước khi tải.');Object.assign(payload,{document_id:doc.id,expected_document_revision:doc.revision});}else payload.title=fields.title;
      if(form.policyFile!==file){form.policyFile=file;delete form.dataset.requestKey;}payload.request_key=policyRequestKey(form,payload);uploading=true;form.querySelector('[type="submit"]').disabled=true;
      const saved=await uploadAttachment(payload,file);if(!active())return;
      feedback.textContent='Đã lưu tệp. Mã tài liệu: '+saved.document_id+'; mã phiên bản: '+saved.version_id+'. Tệp phải qua kiểm tra trước khi dùng để phê duyệt.';
      form.elements.file.value='';form.policyFile=null;delete form.dataset.requestKey;
      try{await refresh();}catch(e){feedback.textContent+=' Chưa cập nhật danh sách: '+e.message;}if(typeof workspaceNotice==='function')workspaceNotice(form,feedback.textContent);
    }catch(e){if(active()){error.textContent=e.message;error.focus();}}
    finally{uploading=false;if(active())form.querySelector('[type="submit"]').disabled=!r.source_upload_allowed;}
  };
}
function policyPage(r,{view,actor}){
  const groups=policyGroups(),keys=Object.keys(groups),bases=Object.fromEntries(keys.map(key=>[key,r.drafts[key]??r.policies[key]??{}]));
  const options=keys.map(key=>`<option value="${key}">${esc(groups[key])}</option>`).join('');
  const active=()=>view===S.viewSeq&&actor===S.current?.id&&S.page==='policies';
  $('#main').innerHTML=head('Chính sách và nguồn','Nhập theo nghiệp vụ, đối chiếu nguồn và lưu đề xuất trước khi xét duyệt.')+`<div id="policy-cards" class="policy-grid">${policyCards(r)}</div><p id="policy-feedback" role="status"></p>`+dataBackupPanel()+policySourcesPanel(r)+(can('policy_manage')?`<section class="panel policy-editor"><form id="policy-propose" class="panel-body"><h2>Soạn đề xuất có nguồn</h2><p class="policy-help">Biểu mẫu lấy lại đề xuất đang lưu, hoặc chính sách hiện hành nếu chưa có đề xuất. Chuyển nhóm vẫn giữ nội dung đang nhập trong trang này. Lưu đề xuất chưa làm thay đổi chính sách hiện hành.</p><label class="field">Nhóm chính sách<select name="key">${options}</select></label>${keys.map((key,index)=>`<fieldset class="policy-fields" data-policy-group="${key}"${index?' hidden disabled':''}><legend>${esc(groups[key])}</legend>${policyFields(key,bases[key])}</fieldset>`).join('')}<p class="policy-error" role="alert" tabindex="-1"></p><button class="btn primary" type="submit">Lưu đề xuất</button></form></section>`:'')+(can('policy_approve')?`<section class="panel policy-editor"><form id="policy-approve" class="panel-body"><h2>Quyết định theo thẩm quyền được giao</h2><label class="field">Nhóm chính sách<select name="key">${options}</select></label><div id="policy-review"></div><label class="field">Thao tác<select name="action" required><option value="">Chọn quyết định</option><option value="approve">Phê duyệt đề xuất đã xem</option><option value="withdraw">Thu hồi chính sách hiện hành</option></select></label><div data-policy-source>${policyField('document_id','Mã tài liệu nguồn đã lưu')}${policyField('version_id','Mã phiên bản nguồn đã lưu')}<p class="policy-help">Chọn phiên bản từ kho nguồn chính sách chung phía trên để điền mã. Với nguồn đã lưu tại hồ sơ thiết bị, nhập đúng hai mã; không nhập tên tài liệu thay mã.</p></div><p class="policy-error" role="alert" tabindex="-1"></p><button class="btn primary" type="submit">Ghi quyết định</button></form></section>`:'')+'<p class="policy-help">Quản trị kỹ thuật chỉ ghi đề xuất. Phê duyệt cần ủy quyền chuyên môn toàn cục và phiên bản tệp nguồn đã qua kiểm tra.</p>';
  const propose=can('policy_manage')?$('#policy-propose'):null,approve=can('policy_approve')?$('#policy-approve'):null;
  bindDataBackup();bindPolicySources(r,active,approve);if(typeof workspacePolicyActions==='function')workspacePolicyActions();
  let busy=false;
  const review=()=>{if(!approve)return;const key=approve.elements.key.value,withdraw=approve.elements.action.value==='withdraw',value=withdraw?r.policies[key]:r.drafts[key];$('#policy-review').innerHTML=`<h3>${esc(groups[key])} · ${withdraw?'Chính sách để xem xét thu hồi':'Bản để xét duyệt'}</h3>`+(value?`<p>Phiên bản ${esc(value.revision)}</p>${policyDetails(value,'Đọc toàn bộ phiên bản đang xem',key)}`:withdraw?'<p>Chưa có chính sách hiện hành.</p>':'<p>Chưa có đề xuất để phê duyệt.</p>');const sources=approve.querySelector('[data-policy-source]'),needed=approve.elements.action.value==='approve';sources.hidden=!needed;for(const input of sources.querySelectorAll('input')){input.disabled=!needed;input.required=needed;}};
  if(propose){
    propose.elements.key.onchange=()=>{for(const section of propose.querySelectorAll('[data-policy-group]')){const selected=section.dataset.policyGroup===propose.elements.key.value;section.hidden=!selected;section.disabled=!selected||!!policyStructureError(section.dataset.policyGroup,bases[section.dataset.policyGroup]);}};
    propose.elements.key.onchange();
    if(!policyStructureError('repair_policy',bases.repair_policy)){
    const repair=propose.querySelector('[data-policy-group="repair_policy"]'),rows=repair.querySelector('[data-policy-rows]');
    const bindRow=(row,base)=>{row.policyBase=base;row.querySelector('[data-policy-remove]').onclick=()=>{if(active()&&!busy)row.remove();};};
    [...rows.querySelectorAll('.policy-checklist-row')].forEach((row,index)=>bindRow(row,bases.repair_policy.checklist[index]));
    repair.querySelector('[data-policy-add]').onclick=()=>{if(!active()||busy)return;const box=document.createElement('div');box.innerHTML=policyChecklistRow();const row=box.firstElementChild;rows.append(row);bindRow(row,{});row.querySelector('input').focus();};
    }
    if(!policyStructureError('certification_policy',bases.certification_policy)){
    const certification=propose.querySelector('[data-policy-group="certification_policy"]'),mode=certification.querySelector('[name="threshold_mode"]'),thresholds=certification.querySelector('[name="thresholds"]');
    mode.onchange=()=>{const custom=mode.value==='custom';certification.querySelector('[data-threshold-field]').hidden=!custom;thresholds.required=custom;};
    }
  }
  if(approve){approve.elements.key.onchange=review;approve.elements.action.onchange=review;review();}
  for(const form of [propose,approve].filter(Boolean))form.onsubmit=async event=>{
    event.preventDefault();if(!active()||busy)return;
    const error=form.querySelector('.policy-error');error.textContent='';
    try{
      if(!form.reportValidity())return;
      const fields=Object.fromEntries(new FormData(form)),key=fields.key,action=form===propose?'propose':fields.action;
      if(!Object.hasOwn(groups,key)||!['propose','approve','withdraw'].includes(action))throw Error('Chọn nhóm chính sách và thao tác cần thực hiện.');
      const payload={action,key,expected_revision:r.policies[key]?.revision||0,expected_draft_revision:r.drafts[key]?.revision||0};
      if(action==='propose'){
        const section=form.querySelector(`[data-policy-group="${key}"]`),items=[...section.querySelectorAll('.policy-checklist-row')].map(row=>({...row.policyBase,key:row.querySelector('[name="checklist_key"]').value,label:row.querySelector('[name="checklist_label"]').value,source_ref:row.querySelector('[name="checklist_source"]').value}));
        payload.value=policyValue(key,bases[key],fields,items);
      }else{
        if(action==='approve'&&!r.drafts[key])throw Error('Cần có đề xuất đã lưu để xem xét phê duyệt.');
        if(action==='approve'&&policyStructureError(key,r.drafts[key]))throw Error(policyStructureError(key,r.drafts[key]));
        if(action==='withdraw'&&!r.policies[key])throw Error('Chưa có chính sách hiện hành để thu hồi.');
        if(action==='approve')Object.assign(payload,{document_id:fields.document_id,version_id:fields.version_id});
      }
      payload.request_key=policyRequestKey(form,payload);busy=true;for(const other of [propose,approve].filter(Boolean))other.querySelector('[type="submit"]').disabled=true;
      const result=await api('/api/operational/policy',payload);if(!active())return;
      if(action==='propose'){r.drafts[key]=result.draft;bases[key]=result.draft;}else{r.policies[key]=result.policy;if(r.restore_reconciliation)delete r.restore_reconciliation[key];}
      $('#policy-cards').innerHTML=policyCards(r);review();$('#policy-feedback').textContent=groups[key]+': '+(action==='propose'?'Đã lưu đề xuất. Chính sách hiện hành được giữ nguyên.':action==='approve'?'Đã ghi quyết định phê duyệt.':'Đã ghi quyết định thu hồi.');toast($('#policy-feedback').textContent);if(typeof workspaceNotice==='function')workspaceNotice(form,$('#policy-feedback').textContent);
    }catch(e){if(active()){error.textContent=e.message;error.focus();}}
    finally{busy=false;if(active())for(const other of [propose,approve].filter(Boolean))other.querySelector('[type="submit"]').disabled=false;}
  };
}

async function operationalPage(page){
  if(!['accounts','policies'].includes(page))return false;
  if(S.page!==page)return true;
  const view=S.viewSeq=(S.viewSeq||0)+1,actor=S.current?.id;
  if(page==='accounts'){
    const r=await api('/api/auth/accounts');
    if(view!==S.viewSeq||actor!==S.current?.id||S.page!==page)return true;
    await accountPage(r,{view,actor});
    return true;
  }
  if(page==='policies'){
    const r=await api('/api/operational/policies');
    if(view!==S.viewSeq||actor!==S.current?.id||S.page!==page)return true;
    policyPage(r,{view,actor});
    return true;
  }
  return false;
}

function publicInformation(){return "\n<div class=\"public-info\">\n<section id=\"nen-tang\"><h2>Tra cứu và xử lý công việc</h2>\n<div class=\"entry-task-list\">\n<article><h3>Hồ sơ thiết bị</h3><p>Tìm theo mã tài sản, mã BHXH, tên, model hoặc serial. Mở sổ lý lịch để xem đơn vị sử dụng, tài liệu và lịch sử liên quan.</p></article>\n<article><h3>Báo hỏng và sửa chữa</h3><p>Ghi hiện tượng, thời điểm phát hiện và cảnh báo trên máy. Theo dõi người được giao, kết quả xử lý và tình trạng bàn giao.</p></article>\n<article><h3>Bảo trì và kiểm định</h3><p>Tra cứu kế hoạch, công việc đến hạn và chứng nhận. Phân biệt lịch dự kiến với kết quả đã thực hiện.</p></article>\n</div></section>\n<section id=\"vong-doi\"><h2>Thông tin theo vòng đời thiết bị</h2><p>Hồ sơ liên kết tài liệu và từng lần công việc. Trình tự thực hiện theo quy trình và thẩm quyền áp dụng tại bệnh viện.</p>\n<details><summary>Xem các giai đoạn quản lý</summary><ol class=\"entry-lifecycle\">\n<li><strong>Nhu cầu và chuẩn bị:</strong> mục đích sử dụng, hiện trạng, cấu hình và nguồn đề xuất.</li>\n<li><strong>Tiếp nhận và bàn giao:</strong> tên, model, serial, phụ kiện, tài liệu và sai lệch cần xử lý.</li>\n<li><strong>Sử dụng và theo dõi:</strong> đơn vị sử dụng, tình trạng ghi nhận và lịch sử công việc.</li>\n<li><strong>Bảo trì và kiểm định:</strong> kế hoạch, thời hạn, nội dung thực hiện và kết quả theo nguồn.</li>\n<li><strong>Sửa chữa và bàn giao:</strong> nội dung kỹ thuật, kết quả xử lý, xác nhận của khoa; kiểm tra chuyên biệt và quyết định riêng khi hồ sơ hoặc quy trình yêu cầu.</li>\n<li><strong>Điều chuyển và kết thúc sử dụng:</strong> quyết định, đơn vị nhận và lịch sử thay đổi.</li>\n</ol></details></section>\n<section id=\"vai-tro\"><h2>Công việc theo người sử dụng</h2><div class=\"entry-task-list\">\n<article><h3>Khoa sử dụng</h3><p>Tra cứu thiết bị của khoa, báo hỏng và xác nhận tình trạng máy khi tiếp nhận sau sửa.</p></article>\n<article><h3>Nhân sự kỹ thuật</h3><p>Nhận phân công, đối chiếu tài liệu và ghi nội dung kiểm tra, xử lý, kết quả thực tế.</p></article>\n<article><h3>Quản lý và điều phối</h3><p>Phân công, theo dõi tiến độ và đối chiếu hồ sơ cần xử lý trong phạm vi được cấp.</p></article>\n</div><p class=\"entry-permission-note\">Quyền xem và thao tác phụ thuộc tài khoản, khoa và cơ sở được cấp.</p></section>\n<section id=\"huong-dan\"><h2>Hướng dẫn sử dụng</h2><div class=\"entry-help-list\">\n<details><summary>Tìm thiết bị và mở sổ lý lịch</summary><ol><li>Đăng nhập bằng tài khoản riêng.</li><li>Mở Danh mục tài sản hoặc Thiết bị tại khoa.</li><li>Tìm bằng mã hoặc thông tin nhận diện; đối chiếu tên, model, serial và đơn vị sử dụng.</li><li>Mở hồ sơ, chọn Sổ lý lịch để xem thông tin được phép truy cập.</li></ol><p>Không tạo hồ sơ mới chỉ vì chưa tìm thấy. Kiểm tra từ khóa, bộ lọc và phạm vi tài khoản trước.</p></details>\n<details><summary>Chuẩn bị thông tin báo hỏng</summary><ul><li>Thiết bị, nơi sử dụng và thời điểm phát hiện.</li><li>Hiện tượng quan sát; cảnh báo hoặc mã lỗi đúng như máy hiển thị.</li><li>Ảnh, tài liệu được phép chia sẻ và thông tin để phối hợp.</li></ul><p>Ghi hiện tượng thực tế; nguyên nhân cần được kiểm tra kỹ thuật.</p></details>\n<details><summary>Mở hồ sơ bằng mã QR</summary><p>Quét QR trên nhãn thiết bị, đăng nhập nếu được yêu cầu và đối chiếu thông tin nhận diện. QR hỗ trợ mở hồ sơ; quyền xem và tải tệp vẫn theo tài khoản.</p></details>\n<details><summary>Khi nào hoàn tất sửa chữa và bàn giao?</summary><p>Kỹ thuật ghi kết quả thực tế và xác nhận đủ điều kiện bàn giao. Khoa xác nhận máy hoạt động bình thường và tiếp nhận, hoặc ghi còn vấn đề và chưa tiếp nhận. Kiểm tra chuyên biệt và quyết định riêng thực hiện khi hồ sơ thiết bị hoặc quy trình yêu cầu.</p><p>Hướng dẫn trên trang không thay thế quy trình, tài liệu và thẩm quyền áp dụng tại bệnh viện.</p></details>\n</div></section>\n</div>";}
