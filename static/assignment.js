'use strict';
let assignmentFilter='all';
const assignmentTime=value=>value?recordTime(value):'Chưa nhận';
const assignmentOptions=(rows,value)=>'<option value="">Chưa khớp</option>'+rows.map(r=>`<option value="${esc(r.id)}" ${r.id===value?'selected':''}>${esc(r.name)}</option>`).join('');
function assignmentNav(){
  if($('#assignment-nav'))return;
  const parent=$('#workspace-nav');if(!parent)return;
  const button=document.createElement('button');button.type='button';button.id='assignment-nav';button.className='nav';button.dataset.page='assignment';button.textContent='Việc nhóm';button.onclick=()=>go('assignment');parent.append(button);
}
let assignmentBadgeBusy=false,assignmentBadgeQueued=false;
async function assignmentBadge(){
  assignmentNav();const button=$('#assignment-nav'),actor=S.current?.id;
  if(!button)return;button.hidden=!actor||S.read_only;
  if(!actor||S.read_only||document.hidden)return;
  if(assignmentBadgeBusy){assignmentBadgeQueued=true;return;}
  assignmentBadgeBusy=true;
  try{const data=await api('/api/assignment/pending-count');if(S.current?.id!==actor)return;
    const pending=data.pending_count;
    button.textContent=`Việc nhóm${pending?' · '+pending+' chưa nhận':''}${data.support_pending_count?' · '+data.support_pending_count+' đề nghị cần xử lý':''}`;
    button.title=data.enabled?'Thông báo trong phần mềm; mở để nhận và xử lý':'Chờ khớp danh sách phụ trách';
  }catch(e){if(S.current?.id===actor){button.textContent='Việc nhóm';button.title='Chưa cập nhật được thông báo; mở để thử lại';}}
  finally{assignmentBadgeBusy=false;if(assignmentBadgeQueued){assignmentBadgeQueued=false;assignmentBadge();}}
}
const AssignmentList={q:'',department_id:'',lead_id:'',offset:0,actor:null};
async function assignmentPage(){
  const view=S.viewSeq=(S.viewSeq||0)+1,actor=S.current?.id;
  if(AssignmentList.actor!==actor){AssignmentList.actor=actor;AssignmentList.q='';AssignmentList.department_id='';AssignmentList.lead_id='';AssignmentList.offset=0;assignmentFilter='all';}
  const data=await queryLoad('assignment',()=>api('/api/assignment/tasks?'+new URLSearchParams({view:assignmentFilter,q:AssignmentList.q,department_id:AssignmentList.department_id,lead_id:AssignmentList.lead_id,limit:50,offset:AssignmentList.offset})));
  if(S.viewSeq!==view||S.current?.id!==actor||S.page!=='assignment')return;
  if(AssignmentList.offset&&AssignmentList.offset>=data.total){AssignmentList.offset=0;return assignmentPage();}
  const rows=data.rows.filter(r=>assignmentFilter==='mine'?r.lead_id===actor:assignmentFilter==='exceptions'?!!r.exception&&r.request_status!=='VOIDED':assignmentFilter==='voided'?r.request_status==='VOIDED':assignmentFilter==='pending'?!r.acknowledged_at&&!['DONG','VOIDED'].includes(r.request_status):true);
  $('#main').innerHTML=head('Việc nhóm','Phiếu về đúng người phụ trách khoa · Cùng nhóm cùng xử lý',`<button class="btn secondary" id="assignment-refresh">Làm mới</button>${data.can_configure?'<button class="btn secondary" id="assignment-configure">Cấu hình phân công</button>':''}`)+
    `<p class="mini-info">${data.enabled?'Đang tự giao phiếu mới.':'Chưa bật tự giao; cần khớp tài khoản và khoa phụ trách.'} Chưa tính quá giờ. Mức xác nhận lưu cho giai đoạn sau: thường 120 phút, khẩn 30 phút trong ca trực.</p>`+
    `<form id="assignment-query" class="query-filters panel panel-body">${queryField('q','Tìm phiếu, máy, hiện tượng hoặc người chủ trì',AssignmentList.q)}<label class="field">Danh sách<select id="assignment-filter">${[['all','Tất cả trong phạm vi'],['mine','Tôi chủ trì'],['pending','Chưa xác nhận nhận'],['exceptions','Cần lãnh đạo xử lý'],['voided','Đã hủy hiệu lực']].map(([v,t])=>`<option value="${v}" ${v===assignmentFilter?'selected':''}>${t}</option>`).join('')}</select></label><p role="status">${data.total??rows.length} phiếu theo bộ lọc · Thông báo cập nhật khi đang mở phần mềm.</p><button class="btn secondary">Lọc</button><button type="button" id="assignment-clear" class="btn secondary">Xóa lọc</button><details class="query-advanced"><summary>Lọc khoa / người chủ trì</summary><div>${querySelect('department_id','Khoa được phân công trong phiếu',data.filter_options?.departments||[],AssignmentList.department_id)}${querySelect('lead_id','Người chủ trì được phân công',data.filter_options?.leads||[],AssignmentList.lead_id)}</div></details></form>${queryPager({...data,rows},'assignment')}`+
    `<section class="panel"><div class="panel-body">${rows.length?rows.map(r=>assignmentCard(r,data.members,actor)).join(''):'<p>Chưa có phiếu trong danh sách này. Phiếu đã tồn tại trước khi bật tự giao giữ nguyên phân công.</p>'}</div></section>`+assignmentSupportPanel(data.support_requests);
  $('#assignment-refresh').onclick=assignmentPage;
  $('#assignment-filter').onchange=e=>{assignmentFilter=e.target.value;AssignmentList.offset=0;assignmentPage();};
  $('#assignment-query').onsubmit=e=>{e.preventDefault();const values=queryValues(e.target);Object.assign(AssignmentList,{q:values.q||'',department_id:values.department_id||'',lead_id:values.lead_id||'',offset:0});assignmentPage().catch(e=>toast(e.message,true));};$('#assignment-clear').onclick=()=>{Object.assign(AssignmentList,{q:'',department_id:'',lead_id:'',offset:0});assignmentFilter='all';assignmentPage().catch(e=>toast(e.message,true));};queryBindPager(data,'assignment',offset=>{AssignmentList.offset=offset;assignmentPage().catch(e=>toast(e.message,true));},can('registry_export')&&['/api/assignment/export',{view:assignmentFilter,q:AssignmentList.q,department_id:AssignmentList.department_id,lead_id:AssignmentList.lead_id},'viec-nhom']);
  if($('#assignment-configure'))$('#assignment-configure').onclick=assignmentSettings;
  document.querySelectorAll('[data-assignment-form]').forEach(form=>assignmentBindForm(form,data.rows.find(r=>r.request_id===form.dataset.assignmentForm),view,actor));
}
function assignmentBindForm(form,row,view,actor){
  const saved=workDraftOpen('assignment',row.request_id),current=()=>S.viewSeq===view&&S.current?.id===actor&&S.page==='assignment';let busy=false,completed=false;
  for(const [key,value]of Object.entries(saved.values??{})){const node=form.elements.namedItem(key);if(node)node.value=value;}
  const error=form.querySelector('[role=alert]'),buttons=[...form.querySelectorAll('button')];
  const lock=()=>{workDraftLock(form,saved,busy||completed);for(const button of buttons)button.disabled=busy||completed||!!saved.pending&&button.value!==saved.pendingAction;};
  const keep=()=>{if(!current()||saved.pending)return;saved.values=Object.fromEntries(new FormData(form));workDraftKeep(saved);};
  form.oninput=form.onchange=keep;if(saved.pending)error.textContent=workDraftNotice(saved);lock();
  form.onsubmit=async e=>{
    e.preventDefault();const action=e.submitter?.value;if(busy||completed||!action||!current())return;
    if(saved.pending&&saved.pendingAction!==action){error.textContent=workDraftNotice(saved);return;}
    const body=saved.pending??{request_id:row.request_id,revision:row.revision,request_key:crypto.randomUUID(),simulation_ack:true,...Object.fromEntries(new FormData(form))};
    if(!saved.pending){saved.values=Object.fromEntries(new FormData(form));saved.pendingAction=action;}
    const attempt=workDraftAttempt(saved,body);busy=true;error.textContent='';lock();
    try{await api('/api/assignment/action/'+action,attempt.body);if(!current())return;completed=true;workDraftDone(saved);await assignmentPage();assignmentBadge();}
    catch(err){if(!current())return;if(completed){error.textContent='Đã lưu; chưa tải lại danh sách. Chọn Làm mới để xem kết quả. '+err.message;return;}workDraftFailed(saved,err,attempt.wasUncertain);error.textContent=err.message+' '+workDraftNotice(saved);}
    finally{busy=false;if(current())lock();}
  };
}
function assignmentCard(r,members,actor){
  const open=r.asset_id?`<a class="btn secondary small" href="${localPath('/sua-chua/'+encodeURIComponent(r.asset_id))}?request_id=${encodeURIComponent(r.request_id)}">Mở hồ sơ xử lý</a>`:'';
  const writable=r.request_status!=='VOIDED'&&(r.can_update||r.can_dispatch);
  const stage=r.wo_status||r.request_status,stageLabel=stage==='MOI_BAO'?'Chờ tiếp nhận kỹ thuật':stage==='CHO_XAC_DINH'?'Chờ xác định / đối soát':stateLabel(stage);
  return `<article class="assignment-card"><div class="panel-head"><div><h2>${esc(r.device_name||'Chờ xác định thiết bị')}</h2><p>${esc(r.department_name||'Chưa khớp khoa')} · ${esc(r.request_id)}</p><p>Nhóm ${esc(r.group_id||'chưa xác định')} · Chủ trì: <b>${esc(r.lead_name)}</b></p></div>${open}</div>
    <p>${esc(r.symptom)}</p><p>${r.request_status==='VOIDED'?'Đã hủy hiệu lực báo nhầm sơ bộ':r.acknowledged_at?'Đã nhận phân công: '+esc(r.acknowledged_name)+' · '+esc(assignmentTime(r.acknowledged_at)):'Chờ nhận phân công'} · Trạng thái xử lý: ${esc(stageLabel)}</p>
    ${r.void?`<p>Hủy bởi ${esc(r.void.presentation?.actor?.label||'Chưa có tên tài khoản')} · ${esc(assignmentTime(r.void.recorded_at))}<br>Lý do: ${esc(r.void.reason)}</p>`:''}
    ${r.exception&&r.request_status!=='VOIDED'?`<p class="warning-box">${esc(r.exception)}</p>`:''}
    <details><summary>Cập nhật và lịch sử phối hợp (${r.updates.length})</summary>
      ${r.updates.map(u=>`<p><b>${esc(u.actor_name)}</b> · ${esc(assignmentTime(u.at))}<br>${esc(u.content)}<br>Tiếp theo: ${esc(u.next_action)}</p>`).join('')}
      ${r.history.map(h=>`<p class="mini-info">${esc(assignmentTime(h.at))} · ${esc(h.actor_name)} · ${esc({ASSIGNMENT_ROUTE:'Giao ban đầu',ASSIGNMENT_ACK:'Xác nhận nhận',ASSIGNMENT_HANDOFF:'Bàn giao',ASSIGNMENT_SUPPORT:'Chỉ đạo hỗ trợ',ASSIGNMENT_RETRY:'Kiểm tra lại phân công',ASSIGNMENT_UPDATE:'Cập nhật'}[h.action]||h.action)}${h.detail?.reason?' · '+esc(h.detail.reason):''}</p>`).join('')}
    </details>
    ${writable?`<form data-assignment-form="${esc(r.request_id)}">
      <label class="field">Lý do nhận thay, bàn giao hoặc hỗ trợ<input name="reason" maxlength="1000"></label>
      ${r.can_update&&!r.acknowledged_at?`<button class="btn primary small" value="ack">${r.lead_id===actor?'Xác nhận nhận việc':'Nhận phối hợp thay đồng đội'}</button>`:''}
      ${r.can_update&&r.acknowledged_at?`<details><summary>Ghi cập nhật vào hồ sơ chung</summary><label class="field">Tình hình<select name="kind"><option value="work">Đã thực hiện công việc</option><option value="waiting">Chờ phối hợp / vật tư / hãng</option><option value="blocked">Cần lãnh đạo tháo gỡ</option></select></label><label class="field">Kết quả / nội dung đã làm<textarea name="content" maxlength="10000"></textarea></label><label class="field">Việc tiếp theo / đang chờ ai<textarea name="next_action" maxlength="10000"></textarea></label><button class="btn primary small" value="update">Lưu cập nhật</button></details>`:''}
      <details><summary>Bàn giao hoặc hỗ trợ</summary><label class="field">Kỹ thuật viên<select name="target_id">${assignmentOptions(members,'')}</select></label><button class="btn secondary small" value="handoff">Bàn giao / nhận chủ trì</button>${r.can_dispatch?'<button class="btn secondary small" value="support">Chỉ đạo hỗ trợ phiếu này</button><button class="btn secondary small" value="retry">Kiểm tra lại ngoại lệ</button>':''}</details>
      <p role="alert" class="form-error"></p></form>`:''}</article>`;
}
async function assignmentSettings(){
  const view=S.viewSeq=(S.viewSeq||0)+1,actor=S.current?.id,data=await api('/api/assignment/settings');
  if(S.viewSeq!==view||S.current?.id!==actor||S.page!=='assignment')return;
  const cfg=data.config,normalize=s=>s.trim().toLocaleLowerCase('vi-VN');
  const exact=(rows,field,value)=>{const matches=rows.filter(r=>normalize(r[field])===normalize(value));return matches.length===1?matches[0].id:'';};
  $('#main').innerHTML=head('Phân công theo khoa và nhóm','Đối chiếu một lần. Mỗi phiếu mới giữ người phụ trách khoa; nhóm phối hợp trên cùng hồ sơ.')+
    `<section class="panel"><form id="assignment-settings" class="panel-body"><p>8 kỹ thuật viên · 4 nhóm · 38 đơn vị. Chỉ gợi ý khi tên/mã khớp duy nhất. Không tự tạo tài khoản hoặc cấp thêm quyền.</p>
    ${data.roster.members.map(m=>`<fieldset><legend>Nhóm ${esc(m.group)} · ${esc(m.name)}</legend><label class="field">Tài khoản của ${esc(m.name)}<select data-member="${esc(m.key)}">${assignmentOptions(data.actors,cfg.members?.[m.key]||exact(data.actors,'name',m.name))}</select></label><details><summary>${m.departments.length} khoa/phòng phụ trách</summary>${m.departments.map(([code,name])=>`<label class="field">${esc(code)} · ${esc(name)}<select data-department="${esc(code)}">${assignmentOptions(data.departments,cfg.departments?.[code]||exact(data.departments,'code',code))}</select></label>`).join('')}</details></fieldset>`).join('')}
    <label class="field">Căn cứ / lý do cấu hình<input name="reason" required maxlength="1000" value="${esc(cfg.source_ref||data.roster.source)}"></label>
    <label class="ack"><input name="enabled" type="checkbox" ${cfg.enabled?'checked':''}> Bật tự giao phiếu mới sau khi đã đối chiếu danh sách</label>
    <p>Chức năng tính quá giờ đang tắt theo yêu cầu. Các phiếu cũ và quyền tài khoản hiện có được giữ nguyên.</p><p class="form-error" role="alert"></p>
    <button type="submit" class="btn primary">Lưu cấu hình</button> <button type="button" id="assignment-back" class="btn secondary">Về danh sách</button></form></section>`;
  $('#assignment-back').onclick=assignmentPage;
  assignmentBindSettings($('#assignment-settings'),cfg,view,actor);
}
function assignmentBindSettings(form,cfg,view,actor){
  const saved=workDraftOpen('assignment-settings','configuration'),current=()=>S.viewSeq===view&&S.current?.id===actor&&S.page==='assignment',button=form.querySelector('[type=submit]'),error=form.querySelector('[role=alert]');let busy=false,completed=false;
  const capture=()=>({members:Object.fromEntries([...form.querySelectorAll('[data-member]')].map(n=>[n.dataset.member,n.value])),departments:Object.fromEntries([...form.querySelectorAll('[data-department]')].map(n=>[n.dataset.department,n.value])),enabled:form.elements.enabled.checked,reason:form.elements.reason.value});
  for(const [selector,field,key]of [['[data-member]','members','member'],['[data-department]','departments','department']])for(const n of form.querySelectorAll(selector))if(Object.hasOwn(saved.values?.[field]??{},n.dataset[key]))n.value=saved.values[field][n.dataset[key]];
  for(const key of ['reason','enabled'])if(Object.hasOwn(saved.values??{},key)){if(key==='enabled')form.elements[key].checked=saved.values[key]===true;else form.elements[key].value=saved.values[key];}
  const lock=()=>{workDraftLock(form,saved,busy||completed);button.disabled=busy||completed;};
  form.oninput=form.onchange=()=>{if(!current()||busy||saved.pending)return;saved.values=capture();workDraftKeep(saved);};if(saved.pending)error.textContent=workDraftNotice(saved);lock();
  form.onsubmit=async e=>{e.preventDefault();if(!current()||busy||completed)return;const body=saved.pending??{revision:cfg.revision,...capture(),request_key:crypto.randomUUID(),simulation_ack:true};if(!saved.pending)saved.values=capture();const attempt=workDraftAttempt(saved,body);busy=true;error.textContent='';lock();
    try{await api('/api/assignment/settings',attempt.body);if(!current())return;completed=true;workDraftDone(saved);await assignmentPage();}
    catch(err){if(!current())return;if(completed){error.textContent='Đã lưu cấu hình; mở lại danh sách để xem kết quả. '+err.message;return;}workDraftFailed(saved,err,attempt.wasUncertain);error.textContent=err.message+' '+workDraftNotice(saved);}
    finally{busy=false;if(current())lock();}
  };
}
document.addEventListener('DOMContentLoaded',()=>{assignmentNav();assignmentBadge();});
document.addEventListener('visibilitychange',()=>{if(!document.hidden)assignmentBadge();});
setInterval(assignmentBadge,60000);

function assignmentSupportPanel(queue){
  if(!queue?.total)return '';
  return `<section class="panel panel-body"><h2>Đề nghị hỗ trợ · ${esc(queue.total)} đang mở</h2><p>Theo dõi riêng với phiếu sự cố. Có người nhận, thực hiện và khoa xác nhận mới đóng.</p>${queue.rows.map(r=>`<article class="record"><b>${esc(r.device_name)} · ${esc(r.asset_code)}</b><p>${esc(r.description)}</p><p>${esc(({NEW:'Chờ nhận việc',IN_PROGRESS:'Đang thực hiện',AWAITING_RECEIPT:'Chờ khoa xác nhận'})[r.status])}</p><a class="btn secondary small" href="${localPath('/tai-khoa/')}?device=${encodeURIComponent(r.device_id)}">Mở đề nghị tại khoa</a></article>`).join('')}</section>`;
}
