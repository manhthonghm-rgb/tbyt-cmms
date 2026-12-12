'use strict';
// Account administration is a separate view. A catalog row never grants access.
const ACCOUNT_ROLES={
  admin:['Quản trị hệ thống','Quản lý tài khoản, danh mục, dữ liệu và sao lưu. Không tự có thẩm quyền kiểm tra hoặc cho phép sử dụng lại.'],
  viewer:['Chỉ tra cứu','Đọc hồ sơ trong phạm vi được cấp; không mặc nhiên được mở mọi tệp hoặc xuất báo cáo.'],
  reporter:['Đầu mối thiết bị tại khoa','Báo hỏng, bàn giao, cập nhật và tiếp nhận tại khoa theo phạm vi.'],
  dispatcher:['Điều phối kỹ thuật','Tiếp nhận, phân loại, phân công và theo dõi xử lý.'],
  technician:['Kỹ thuật viên','Thực hiện sửa chữa, bảo trì theo phân công và phạm vi.'],
  inspector:['Người kiểm tra độc lập','Kiểm tra sau sửa; quản lý, xác nhận hồ sơ kiểm định theo quyền.'],
  releaser:['Người quyết định sử dụng lại','Quyết định sử dụng lại theo thẩm quyền và phạm vi được giao.'],
  policy_approver:['Người phê duyệt chính sách','Phê duyệt chính sách toàn viện theo ủy quyền chuyên môn riêng.'],
  lifecycle_recorder:['Người ghi nhận phân loại','Ghi nhận phân loại có nguồn trong khoa/cơ sở được cấp; không kết luận không sửa được.'],
  lifecycle_inspector:['Người xác nhận kết luận kỹ thuật','Xác nhận hoặc đánh giá lại kết luận không sửa được; độc lập với người tham gia sửa.'],
  liquidation_manager:['Người xử lý Kho thanh lý','Chờ thanh lý, rút đề nghị và hoàn tất hồ sơ theo ủy quyền; không cấp quyền sử dụng.'],
  owner_admin:['Chủ quản được cấp riêng','Cấp qua console tin cậy với xác nhận riêng; không cấp qua biểu mẫu hoặc tạo hàng loạt.']
};
const ACCOUNT_STATES={inactive:'Đã khóa',expired:'Đã hết hạn',pending_activation:'Chờ kích hoạt',no_effective_grants:'Chưa có quyền hiệu lực',effective:'Đang có quyền hiệu lực'};
let accountsView=null;
const AccountList={actor:null,q:'',status:'',offset:0};
function accountRole(role){return ACCOUNT_ROLES[role]?.[0]||role;}
function accountStatus(user){
  // Fail closed if an older server has not supplied the computed access status.
  const value=user.account_status||user.status||user.state;
  if(Object.hasOwn(ACCOUNT_STATES,value))return value;
  if(!user.active)return 'inactive';
  if(user.valid_until&&Number.isFinite(Date.parse(user.valid_until))&&Date.parse(user.valid_until)<=Date.now())return 'expired';
  if(user.provisioning_state==='pending_activation'||user.activation?.status==='pending_activation'||user.activation?.pending===true)return 'pending_activation';
  return 'unknown';
}
function accountPending(user){return user.provisioning_state==='pending_activation'||user.activation?.status==='pending_activation'||user.activation?.pending===true||accountStatus(user)==='pending_activation';}
function accountCurrent(view){return accountsView===view&&S.page==='accounts'&&S.current?.id===view.actor&&S.viewSeq===view.seq;}
function accountOptions(items,placeholder='Chọn từ danh mục',selected=''){
  return `<option value="">${esc(placeholder)}</option>`+items.map(item=>`<option value="${esc(item.id??item.value)}" ${(item.id??item.value)===selected?'selected':''} ${(item.selectable===false||item.selectable===0)?'disabled':''}>${esc(item.label||[item.name||item.title||item.id,item.code?`mã ${item.code}`:'',item.id?`ID ${item.id}`:''].filter(Boolean).join(' · '))}</option>`).join('');
}
function accountSelect(label,name,items,required=true,placeholder,selected){return `<label class="field">${esc(label)}<select name="${esc(name)}" ${required?'required':''}>${accountOptions(items,placeholder,selected)}</select></label>`;}
function accountInput(label,name,type='text',required=true,extra=''){return `<label class="field">${esc(label)}<input name="${esc(name)}" type="${type}" ${required?'required':''} ${extra}></label>`;}
function accountAck(text='Tôi đã kiểm tra nội dung và xác nhận ghi đúng thao tác này.'){return `<label class="check-field"><input type="checkbox" name="operational_ack" required> ${esc(text)}</label>`;}
function accountReason(){return accountInput('Lý do và căn cứ thao tác','reason','text',true,'maxlength="1000"');}
function accountResult(message,error=false){const node=$('#account-result');if(node){node.textContent=message;node.setAttribute('role',error?'alert':'status');}}
function accountClearSecret(){const box=$('#account-secret');if(box){box.replaceChildren();box.hidden=true;}}
function accountGuide(){return `<section class="panel"><div class="panel-body"><details><summary>Hướng dẫn cấp tài khoản và phân quyền</summary><ol><li>Tạo tài khoản riêng từ nhân sự đã chọn hoặc Excel. Tài khoản mới chờ kích hoạt, chưa có quyền.</li><li>Quản trị viên chủ động cấp mã kích hoạt cho từng tài khoản đang chờ. Người sở hữu tự nhập mã và đặt mật khẩu.</li><li>Đối chiếu đúng người, khoa và tài liệu nguồn; xác minh liên kết danh tính bằng thao tác riêng.</li><li>Chọn vai trò, phạm vi khoa/cơ sở, căn cứ và thời gian hiệu lực. Kiểm tra quyền đang hiệu lực sau khi ghi.</li><li>Khi công việc thay đổi, thu hồi quyền hoặc khóa tài khoản. Chức danh không tự quyết định quyền.</li></ol><div class="table-wrap"><table><thead><tr><th>Vai trò</th><th>Công việc và giới hạn</th></tr></thead><tbody>${Object.entries(ACCOUNT_ROLES).map(([key,value])=>`<tr><td>${esc(value[0])}<small>${esc(key)}</small></td><td>${esc(value[1])}</td></tr>`).join('')}</tbody></table></div><p>Liên kết danh tính, cấp quyền, kiểm tra độc lập và quyết định sử dụng lại là các bước riêng. Vai trò chuyên môn cần căn cứ nguồn đã qua kiểm tra tệp. Quyền khoa/cơ sở không tự trở thành quyền toàn viện.</p></details></div></section>`;}
async function accountPage(data,context){
  accountClearSecret();
  if(AccountList.actor!==context.actor)Object.assign(AccountList,{actor:context.actor,q:'',status:'',offset:0});
  const view={actor:context.actor,seq:context.view,data,preview:null,previewEpoch:0};accountsView=view;
  const users=data.users||[],meta=data.metadata||{},roles=(data.roles||[]).filter(role=>role!=='owner_admin');
  const target=()=>accountSelect('Tài khoản','actor_id',users.map(user=>({id:user.id,label:`${user.username} · ${user.name}`})));
  const source=(prefix='')=>accountSelect('Tài liệu nguồn',prefix+'document_id',meta.documents||[])+accountSelect('Phiên bản nguồn đã kiểm tra',prefix+'version_id',[]);
  const owner=data.owner_admin?`<p class="warning-box">Quyền chủ quản được cấp riêng · USER_ATTESTED · ${data.owner_admin.effective?'Đang có hiệu lực':'Không có hiệu lực'} · ${esc(data.owner_admin.authorization_ref||'Chưa có căn cứ hợp lệ')}. Đây không phải xác minh danh tính/chuyên môn hoặc phê duyệt chính sách.</p>`:'';
  $('#main').innerHTML=head('Tài khoản và quyền','Tạo tài khoản, kích hoạt, xác minh danh tính và cấp quyền theo từng bước.')+accountGuide()+owner+`
    <p id="account-result" role="status" aria-live="polite"></p><section id="account-secret" class="panel" hidden></section>
    <section class="panel"><div class="panel-head"><div><h2>Tài khoản hiện có</h2><p>${users.length} tài khoản · trạng thái quyền do máy chủ kiểm tra</p></div><button id="account-refresh" type="button" class="btn secondary">Tải lại danh sách</button></div><div class="panel-body"><div class="registry-fields-grid"><label class="field">Tìm tài khoản hoặc người dùng<input id="account-search" type="search" value="${esc(AccountList.q)}"></label><label class="field">Trạng thái truy cập tài khoản<select id="account-status-filter"><option value="">Tất cả trạng thái</option>${Object.entries(ACCOUNT_STATES).map(([value,label])=>`<option value="${value}" ${value===AccountList.status?'selected':''}>${label}</option>`).join('')}</select></label><button id="account-clear" type="button" class="btn secondary">Xóa lọc</button></div><p class="mini-info">Lọc trên toàn bộ danh sách máy chủ cho phép xem; trạng thái truy cập tài khoản khác hiệu lực của từng quyền đã ghi.</p></div><div class="toolbar"><p id="account-list-count" role="status"></p><button id="account-list-prev" type="button" class="btn secondary">Trang trước</button><button id="account-list-next" type="button" class="btn secondary">Trang sau</button></div><p id="account-list-empty" class="empty mini" hidden>Không có tài khoản phù hợp bộ lọc.</p><div class="table-wrap"><table><thead><tr><th>Tài khoản / người dùng</th><th>Trạng thái tài khoản</th><th>Danh tính / quyền</th></tr></thead><tbody>${users.map(user=>`<tr data-account-row data-status="${esc(accountStatus(user))}"><td><b>${esc(user.username)}</b><small>${esc(user.name)}</small><small>ID ${esc(user.id)}</small></td><td><span class="badge ${accountStatus(user)==='effective'?'teal':'amber'}">${esc(ACCOUNT_STATES[accountStatus(user)]||'Chưa xác định trạng thái quyền')}</span>${user.valid_until?`<small>Hạn tài khoản: ${esc(recordTime(user.valid_until))}</small>`:''}</td><td>${user.identity_reconciliation?`<span class="warning-box">Cần đối soát danh tính sau khôi phục: ${esc(user.identity_reconciliation)}</span>`:esc(user.identity_verified===true?'Danh tính đã xác minh':user.identity_verified===false?'Chưa xác minh danh tính':'Kiểm tra liên kết danh tính theo nguồn')}${user.person_proposal?'<small>Liên kết nhân sự mới là đề xuất; cần xác minh nguồn riêng.</small>':''}<small>${(user.effective_roles||[]).map(role=>esc(accountRole(role))).join(' · ')||'Xem từng quyền ở phần phân quyền bên dưới.'}</small></td></tr>`).join('')}</tbody></table></div></section>
    <section class="panel"><div class="panel-body"><details><summary>Đổi tên hiển thị</summary><form id="account-display-name">${target()}${accountInput('Tên hiển thị mới','display_name','text',true,'maxlength="200"')}${accountReason()}${accountAck('Tôi đã đối chiếu đúng tài khoản và tên hiển thị.')}<button class="btn primary" type="submit">Lưu tên hiển thị</button><p class="form-error" role="alert"></p></form></details></div></section>
    <section class="panel"><div class="panel-head"><div><h2>Tạo tài khoản hàng loạt</h2><p>Có thể chọn một người hoặc nhiều người. Không tạo mật khẩu, xác minh danh tính hoặc cấp quyền tự động.</p></div></div><div class="panel-body" id="account-bulk-start"><p role="status">Đang tải danh mục nhân sự được phép chọn…</p></div><div class="panel-body" id="account-bulk-preview" hidden></div></section>
    <section class="panel"><div class="panel-body"><details><summary>Kích hoạt tài khoản đang chờ</summary><p>Cấp mã chỉ khi đã xác định người nhận. Mã mới hiển thị một lần; gửi riêng qua kênh đã được phép. Mã không được tự gửi bằng email và không đặt trong URL.</p><form id="account-activation">${accountSelect('Tài khoản đang chờ kích hoạt','actor_id',users.filter(accountPending).map(user=>({id:user.id,label:`${user.username} · ${user.name}`})))}<label class="field">Thao tác<select name="action"><option value="issue">Cấp mã lần đầu</option><option value="reissue">Cấp mã thay thế, hủy mã cũ</option><option value="revoke">Thu hồi mã đang có</option></select></label>${accountReason()}${accountAck('Tôi xác nhận thao tác mã cho đúng tài khoản đang chờ kích hoạt.')}<button class="btn primary" type="submit">Thực hiện thao tác mã đã chọn</button><p class="form-error" role="alert"></p></form></details></div></section>
    <section class="panel"><div class="panel-body"><details><summary>Liên kết danh tính theo nguồn đã xác minh</summary><p>Nhân sự được chọn trong đợt tạo tài khoản chỉ là đề xuất. Chọn đúng người và tài liệu đã đối chiếu trước khi xác minh.</p><form id="account-identity">${target()}${accountSelect('Nhân sự trong danh mục','person_id',meta.people||[])}${accountSelect('Khoa / phòng','department_id',meta.departments||[])}${accountInput('Đơn vị công tác','organization')}${accountInput('Căn cứ xác minh','source_ref')}${source()}<label class="check-field"><input type="checkbox" name="identity_verified" required> Tôi đã đối chiếu nguồn và xác nhận đúng người.</label>${accountReason()}${accountAck()}<button class="btn primary">Ghi liên kết danh tính</button><p class="form-error" role="alert"></p></form></details></div></section>
    <section class="panel"><div class="panel-body"><details><summary>Ghi phân quyền theo phạm vi và căn cứ</summary><form id="account-grant">${target()}${accountSelect('Vai trò','role',roles.map(role=>({id:role,label:`${accountRole(role)} · ${role}`})))}<p id="account-role-help"></p>${accountSelect('Phạm vi khoa / phòng','department_id',[{id:'*',label:'Toàn cục, chỉ dùng khi vai trò và căn cứ cho phép'},...(meta.departments||[])])}${accountSelect('Cơ sở','site',meta.sites||[],false,'Không giới hạn cơ sở, chỉ dùng khi được phép')}${accountInput('Căn cứ ủy quyền','authority_ref','text',false)}${source('authority_')}${accountInput('Có hiệu lực từ (UTC+7)','valid_from','datetime-local')}${accountInput('Hết hiệu lực (UTC+7)','valid_to','datetime-local',false)}<p>Ngày giờ được gửi kèm múi giờ. Quyền toàn cục phải có phạm vi và căn cứ phù hợp.</p>${accountReason()}${accountAck()}<button class="btn primary">Ghi phân quyền</button><p class="form-error" role="alert"></p></form><h3>Các quyền đã ghi</h3><label class="field">Tìm quyền theo tài khoản, vai trò hoặc khoa<input id="account-grant-search" type="search"></label><div class="toolbar"><p id="account-grant-count" role="status"></p><button id="account-grant-prev" type="button" class="btn secondary">Trang trước</button><button id="account-grant-next" type="button" class="btn secondary">Trang sau</button></div><div id="account-grants"></div><form id="account-revoke" hidden><h3>Xác nhận thu hồi quyền đã chọn</h3><p id="account-revoke-summary"></p><input name="grant_id" type="hidden">${accountReason()}${accountAck()}<button class="btn primary">Thu hồi đúng quyền đã chọn</button><button type="button" id="account-revoke-cancel" class="btn secondary">Hủy</button><p class="form-error" role="alert"></p></form></details></div></section>
    <section class="panel"><div class="panel-body"><details><summary>Khóa, mở lại hoặc đổi hạn tài khoản</summary><p>Khóa hoặc đổi hạn sẽ thu hồi các phiên hiện có. Mở lại không tự kích hoạt hoặc cấp quyền.</p><form id="account-update">${target()}<label class="field">Thao tác<select name="action"><option value="disable">Khóa tài khoản</option><option value="enable">Mở lại tài khoản</option><option value="expiry">Đặt hạn tài khoản</option></select></label><label class="field" id="account-expiry" hidden>Hạn tài khoản (UTC+7)<input type="datetime-local" name="valid_until"></label>${accountReason()}${accountAck()}<button class="btn primary">Ghi thay đổi</button><p class="form-error" role="alert"></p></form></details></div></section>
    <section class="panel"><div class="panel-body"><details><summary>Đặt lại mật khẩu tài khoản đã kích hoạt</summary><p>Chỉ dành cho tài khoản đã kích hoạt theo quy trình được phép. Thao tác này thu hồi mọi phiên đăng nhập của tài khoản. Tài khoản đang chờ phải dùng mã kích hoạt để người sở hữu tự đặt mật khẩu.</p><form id="account-password">${accountSelect('Tài khoản đã kích hoạt','actor_id',users.filter(user=>!accountPending(user)).map(user=>({id:user.id,label:`${user.username} · ${user.name}`})))}${accountInput('Mật khẩu mới, 15–256 ký tự','password','password',true,'autocomplete="new-password" minlength="15" maxlength="256"')}${accountReason()}${accountAck('Tôi xác nhận đặt lại mật khẩu đúng tài khoản đã kích hoạt và thu hồi các phiên hiện có.')}<button class="btn primary" type="submit">Đặt lại mật khẩu tài khoản đã kích hoạt</button><p class="form-error" role="alert"></p></form></details></div></section>
    <section class="panel"><div class="panel-body"><details><summary>Xác thực lại để thực hiện thao tác quản trị</summary><p>Thao tác quản trị yêu cầu phiên đăng nhập mới trong 10 phút. Xác thực lại đúng tài khoản hiện tại; bản xem trước vẫn được giữ nếu danh tính không thay đổi.</p><form id="account-reauth"><p>Tài khoản: <b>${esc(users.find(user=>user.id===view.actor)?.username||'')}</b></p>${accountInput('Mật khẩu hiện tại','password','password',true,'autocomplete="current-password" maxlength="256"')}<button class="btn secondary">Xác thực lại</button><p class="form-error" role="alert"></p></form></details></div></section>`;
  $('#account-refresh').onclick=()=>accountReload(view);
  const filter=()=>{
    const rows=[...document.querySelectorAll('[data-account-row]')],matched=rows.filter(row=>row.textContent.toLocaleLowerCase('vi').includes(AccountList.q.toLocaleLowerCase('vi'))&&(!AccountList.status||row.dataset.status===AccountList.status));
    if(AccountList.offset>=matched.length)AccountList.offset=0;
    const page=new Set(matched.slice(AccountList.offset,AccountList.offset+50));for(const row of rows)row.hidden=!page.has(row);
    $('#account-list-count').textContent=`${matched.length} kết quả theo bộ lọc / ${users.length} tài khoản trong quyền xem · Hiển thị ${matched.length?AccountList.offset+1:0}–${AccountList.offset+page.size}`;
    $('#account-list-empty').hidden=matched.length!==0;$('#account-list-prev').disabled=AccountList.offset===0;$('#account-list-next').disabled=AccountList.offset+50>=matched.length;
  };
  const changeFilter=()=>{AccountList.q=$('#account-search').value;AccountList.status=$('#account-status-filter').value;AccountList.offset=0;filter();};
  $('#account-search').oninput=changeFilter;$('#account-status-filter').onchange=changeFilter;
  $('#account-clear').onclick=()=>{Object.assign(AccountList,{q:'',status:'',offset:0});$('#account-search').value='';$('#account-status-filter').value='';filter();};
  $('#account-list-prev').onclick=()=>{AccountList.offset=Math.max(0,AccountList.offset-50);filter();};$('#account-list-next').onclick=()=>{AccountList.offset+=50;filter();};filter();
  accountBindSource($('#account-identity'),meta.documents||[]);accountBindSource($('#account-grant'),meta.documents||[],'authority_');
  const grantForm=$('#account-grant');
  grantForm.elements.role.onchange=()=>{const role=grantForm.elements.role.value,technical=['admin','viewer'].includes(role);$('#account-role-help').textContent=ACCOUNT_ROLES[role]?.[1]||'Chọn vai trò phù hợp với công việc được giao.';for(const key of ['authority_document_id','authority_version_id'])grantForm.elements[key].required=!technical;if(['admin','policy_approver'].includes(role)){grantForm.elements.department_id.value='*';grantForm.elements.site.value='';}};grantForm.elements.role.onchange();
  $('#account-identity').elements.person_id.onchange=()=>{const person=meta.people?.find(person=>person.id===$('#account-identity').elements.person_id.value);$('#account-identity').elements.department_id.value=person?.department_id||'';};
  $('#account-update').elements.action.onchange=()=>{const expiry=$('#account-update').elements.action.value==='expiry';$('#account-expiry').hidden=!expiry;$('#account-update').elements.valid_until.required=expiry;};
  accountBindMutation($('#account-grant'),view,'grant');accountBindMutation($('#account-identity'),view,'identity');accountBindMutation($('#account-update'),view);accountBindMutation($('#account-revoke'),view,'revoke');accountBindMutation($('#account-activation'),view,null,true);
  const nameForm=$('#account-display-name');
  nameForm.elements.actor_id.onchange=()=>{nameForm.elements.display_name.value=users.find(user=>user.id===nameForm.elements.actor_id.value)?.name||'';};
  accountBindMutation(nameForm,view,'display_name');
  const grantUsers=new Map(users.map(user=>[user.id,user])),grantDepartments=new Map((meta.departments||[]).map(dep=>[dep.id,dep.name]));
  let grantOffset=0;
  const grantText=grant=>[grantUsers.get(grant.actor_id)?.username,grantUsers.get(grant.actor_id)?.name,accountRole(grant.role),grantDepartments.get(grant.department_id)||grant.department_id,grant.site,accountGrantStatus(grant)].filter(Boolean).join(' ');
  const bindRevoke=()=>document.querySelectorAll('[data-account-revoke]').forEach(button=>button.onclick=()=>{const form=$('#account-revoke');if(form.accountFrozen)return;const grant=data.grants.find(grant=>grant.id===button.dataset.accountRevoke);form.hidden=false;form.elements.grant_id.value=grant.id;$('#account-revoke-summary').textContent=`${grantUsers.get(grant.actor_id)?.username||grant.actor_id} · ${accountRole(grant.role)} · ${grant.department_id==='*'?'Toàn cục':grantDepartments.get(grant.department_id)||grant.department_id}`;form.scrollIntoView?.({block:'start'});form.elements.reason.focus?.({preventScroll:true});});
  const renderGrants=()=>{
    const q=$('#account-grant-search').value.trim().toLocaleLowerCase('vi'),grants=(data.grants||[]).filter(grant=>grantText(grant).toLocaleLowerCase('vi').includes(q));
    if(grantOffset>=grants.length)grantOffset=0;
    $('#account-grants').innerHTML=grants.slice(grantOffset,grantOffset+50).map(grant=>`<div class="record"><b>${esc(grantUsers.get(grant.actor_id)?.username||grant.actor_id)} · ${esc(accountRole(grant.role))}</b><p>${esc(grant.department_id==='*'?'Toàn cục':grantDepartments.get(grant.department_id)||grant.department_id)}${grant.site?' · '+esc(grant.site):''}</p><p>${esc(accountGrantStatus(grant))} · từ ${esc(recordTime(grant.valid_from))}${grant.valid_to?' đến '+esc(recordTime(grant.valid_to)):''}</p>${!grant.revoked?`<button type="button" class="btn secondary small" data-account-revoke="${esc(grant.id)}">Chọn thu hồi quyền này</button>`:''}</div>`).join('')||'<p>Không có quyền phù hợp bộ lọc.</p>';
    $('#account-grant-count').textContent=`${grants.length} kết quả / ${(data.grants||[]).length} quyền đã ghi · Hiển thị ${grants.length?grantOffset+1:0}–${Math.min(grantOffset+50,grants.length)}`;
    $('#account-grant-prev').disabled=grantOffset===0;$('#account-grant-next').disabled=grantOffset+50>=grants.length;bindRevoke();
  };
  $('#account-grant-search').oninput=()=>{grantOffset=0;renderGrants();};$('#account-grant-prev').onclick=()=>{grantOffset=Math.max(0,grantOffset-50);renderGrants();};$('#account-grant-next').onclick=()=>{grantOffset+=50;renderGrants();};renderGrants();
  $('#account-revoke-cancel').onclick=()=>{$('#account-revoke').hidden=true;};
  accountBindReauth(view);accountBindPassword(view);if(typeof workspaceAccountActions==='function')workspaceAccountActions();
  try{const catalog=await api('/api/auth/bulk/catalog');if(!accountCurrent(view))return;view.catalog=catalog;accountBulkStart(view);}catch(error){if(accountCurrent(view))$('#account-bulk-start').textContent='Chưa tải được danh mục tạo tài khoản: '+error.message;}
}
function accountGrantStatus(grant){
  if(grant.revoked)return 'Đã thu hồi';
  if(grant.effective===true)return 'Đang có hiệu lực';
  if(grant.effective===false)return grant.status_label||'Chưa có hiệu lực hoặc căn cứ không còn hợp lệ';
  if(Date.parse(grant.valid_from)>Date.now())return 'Chưa đến thời điểm hiệu lực';
  if(grant.valid_to&&Date.parse(grant.valid_to)<=Date.now())return 'Đã hết hạn';
  return 'Trong thời hạn ghi nhận; cần kiểm tra hiệu lực tại máy chủ';
}
function accountBindSource(form,documents,prefix=''){
  form.elements[prefix+'document_id'].onchange=()=>{const selected=documents.find(doc=>doc.id===form.elements[prefix+'document_id'].value);form.elements[prefix+'version_id'].innerHTML=accountOptions((selected?.versions||[]).map(version=>({...version,selectable:version.eligible!==false&&version.selectable!==false})),'Chọn phiên bản nguồn đã kiểm tra');};
}
function accountISO(value){return utc7ISO(value);}
async function accountReload(view){if(!accountCurrent(view))return;if(typeof workspaceCloseAll==='function')workspaceCloseAll();accountClearSecret();if(await refreshOperationalAuthority())if(accountCurrent(view))await operationalPage('accounts');}
function accountFreeze(form){form.querySelectorAll('input,select,textarea').forEach(input=>input.disabled=true);form.accountFrozen=true;}
function accountBindMutation(form,view,fixedAction,activation=false){
  let busy=false,frozen=null;
  form.onsubmit=async event=>{event.preventDefault();if(busy||!accountCurrent(view))return;const errorNode=form.querySelector('.form-error');errorNode.textContent='';
    try{
      if(!frozen){
        if(!form.elements.operational_ack.checked)throw Error('Cần xác nhận thao tác.');
        if(!form.reportValidity())return;
        const values=Object.fromEntries(new FormData(form)),action=fixedAction||values.action;delete values.action;values.operational_ack=true;values.request_key=crypto.randomUUID();
        if(!values.reason?.trim())throw Error('Nhập lý do và căn cứ thao tác.');
        if(action==='grant'){values.site=values.site||null;values.valid_from=accountISO(values.valid_from);values.valid_to=accountISO(values.valid_to);}
        if(action==='identity')values.identity_verified=form.elements.identity_verified.checked;
        if(action==='display_name'){const user=view.data.users.find(user=>user.id===values.actor_id);if(!user)throw Error('Chọn tài khoản hiện có.');values.expected_username=user.username;values.expected_revision=user.revision;values.expected_name=user.name;}
        if(['enable','disable','expiry'].includes(action)||activation){const user=view.data.users.find(user=>user.id===values.actor_id);if(!user)throw Error('Chọn tài khoản hiện có.');values.expected_revision=user.revision;if(activation&&!accountPending(user))throw Error('Chỉ cấp hoặc thu hồi mã cho tài khoản đang chờ kích hoạt.');if(action==='expiry')values.valid_until=accountISO(values.valid_until);else delete values.valid_until;}
        frozen={url:activation?'/api/auth/activation/'+action:'/api/auth/action/'+action,body:values};accountFreeze(form);
      }
      busy=true;form.querySelector('button[type=submit],button').disabled=true;
      if(activation)accountClearSecret();
      const result=await api(frozen.url,frozen.body);
      if(!accountCurrent(view))return;
      if(activation){const user=view.data.users.find(user=>user.id===result.actor_id);if(user&&result.revision)user.revision=result.revision;accountShowActivation(result);frozen=null;form.reset();form.querySelectorAll('input,select,textarea').forEach(input=>input.disabled=false);form.accountFrozen=false;}
      else{accountResult('Đã ghi thao tác; không tự cấp quyền khác.');await accountReload(view);}
    }catch(error){if(accountCurrent(view)){errorNode.textContent=error.message+(frozen?' Nếu chưa rõ kết quả, gửi lại đúng yêu cầu này. Muốn sửa nội dung, tải lại danh sách trước.':'');}}
    finally{busy=false;const button=form.querySelector('button[type=submit],button');if(button)button.disabled=false;}
  };
}
function accountShowActivation(result){
  if(typeof workspaceCloseAll==='function')workspaceCloseAll();accountClearSecret();
  if(!result.code){accountResult(result.revoked?'Đã thu hồi mã kích hoạt.':result.code_omitted?'Yêu cầu đã được xử lý trước đó. Mã không hiển thị lại. Nếu người nhận chưa có mã, chọn cấp mã thay thế bằng một thao tác mới.':'Đã ghi thao tác mã kích hoạt.');return;}
  const box=$('#account-secret');box.hidden=false;
  const body=document.createElement('div');body.className='panel-body';
  const title=document.createElement('h2');title.textContent='Mã kích hoạt chỉ hiển thị lần này';
  const target=document.createElement('p');target.textContent='Tài khoản: '+(accountsView?.data.users.find(user=>user.id===result.actor_id)?.username||result.actor_id);
  const code=document.createElement('p');code.className='raw-code';code.setAttribute('aria-label','Mã kích hoạt một lần');code.textContent=result.code;result.code='';
  const note=document.createElement('p');note.textContent='Hạn mã: '+result.activation_expires_at+'. Chuyển riêng cho đúng người nhận bằng kênh được phép. Đóng, rời trang hoặc chuyển ứng dụng sẽ xóa mã khỏi màn hình.';
  const close=document.createElement('button');close.setAttribute('type','button');close.className='btn secondary';close.textContent='Đã ghi nhận, ẩn mã';close.onclick=accountClearSecret;
  body.append(title,target,code,note,close);box.append(body);box.setAttribute('tabindex','-1');box.focus?.({preventScroll:true});box.scrollIntoView?.({behavior:'smooth',block:'start'});
}
function accountBindReauth(view){const form=$('#account-reauth');let busy=false;form.onsubmit=async event=>{event.preventDefault();if(busy||!accountCurrent(view))return;busy=true;const button=form.querySelector('button'),errorNode=form.querySelector('.form-error');button.disabled=true;let password=form.elements.password.value;form.elements.password.value='';try{const username=view.data.users.find(user=>user.id===view.actor)?.username;if(!username)throw Error('Không xác định được tài khoản hiện tại.');const result=await api('/api/session',{username,password});password='';if(S.current?.id!==view.actor)return;if(result.current?.id!==view.actor){accountClearSecret();Object.assign(S,result);await operationalBoot(result);return;}Object.assign(S,result);S.csrf=result.csrf;if(!accountCurrent(view))return;errorNode.textContent='Đã xác thực lại. Bạn có thể tiếp tục thao tác đang chuẩn bị.';}catch(error){if(accountCurrent(view))errorNode.textContent=error.message;}finally{password='';form.elements.password.value='';busy=false;button.disabled=false;}};}
function accountBulkStart(view){
  const catalog=view.catalog,departments=catalog.departments||[];
  $('#account-bulk-start').innerHTML=`<details open><summary>Chọn từ danh mục nhân sự hiện có</summary><p>Chọn đúng bản ghi nhân sự theo mã và khoa. Nhập tên đăng nhập riêng cho từng người; không ghép người chỉ theo họ tên hoặc chức danh.</p><label class="field">Lọc nhân sự<input id="account-person-search" type="search"></label><form id="account-bulk-catalog"><div class="table-wrap" aria-label="Danh mục nhân sự"><table class="account-people-table"><thead><tr><th scope="col">Chọn / nhân sự</th><th scope="col">Tên đăng nhập dự kiến</th><th scope="col">Khoa dự kiến</th></tr></thead><tbody>${(catalog.people||[]).map(person=>`<tr data-account-person="${esc(person.id)}"><td><label class="account-person-choice"><input name="bulk_person" type="checkbox" value="${esc(person.id)}" ${person.available!==true||person.selectable===false?'disabled':''}><span>${esc(person.name)}</span></label><small>ID ${esc(person.id)}</small>${person.available!==true?'<small>Không thể chọn mới: đã có tài khoản/đề xuất hoặc danh mục ngừng sử dụng.</small>':''}</td><td><input name="bulk_username" aria-label="Tên đăng nhập cho ${esc(person.name)}" autocomplete="off" maxlength="64" placeholder="vd: nguyenvana" ${person.available!==true?'disabled':''}></td><td><select name="bulk_department" aria-label="Khoa dự kiến cho ${esc(person.name)}" ${person.available!==true?'disabled':''}>${accountOptions(departments,'Chọn khoa / phòng',person.department_id)}</select></td></tr>`).join('')}</tbody></table></div><p>Tên đăng nhập dài 3–64 ký tự: chữ thường không dấu, số, dấu chấm, gạch dưới hoặc gạch ngang. Tối đa ${esc(catalog.max_rows||500)} dòng mỗi đợt.</p>${accountAck('Tôi xác nhận gửi các dòng đã chọn để kiểm tra bản xem trước.')}<button class="btn primary">Xem trước các nhân sự đã chọn</button><p class="form-error" role="alert"></p></form></details><hr><details><summary>Nhập danh sách tài khoản từ Excel</summary><p><a class="btn secondary" href="${esc(localPath('/api/auth/bulk/template'))}" download="bulk-accounts-template.xlsx">Tải Excel mẫu</a></p><p>Sheet Accounts, dòng tiêu đề đầu tiên: person_id, username, department_id, suggested_role, suggested_site. Dùng ID từ danh mục hiện có; không có cột mật khẩu. Vai trò và cơ sở trong Excel chỉ là đề xuất, phải cấp quyền riêng sau này. Không dùng admin, policy_approver hoặc owner_admin trong danh sách hàng loạt.</p><form id="account-bulk-excel">${accountInput('Tệp Excel .xlsx','file','file',true,'accept=".xlsx"')}${accountAck('Tôi xác nhận tải danh sách này để kiểm tra bản xem trước.')}<button class="btn primary">Tải lên và xem trước</button><p class="form-error" role="alert"></p></form></details>`;
  $('#account-person-search').oninput=event=>document.querySelectorAll('[data-account-person]').forEach(row=>{row.hidden=!row.textContent.toLocaleLowerCase('vi').includes(event.target.value.toLocaleLowerCase('vi'));});
  const form=$('#account-bulk-catalog');
  function showDepartment(event){
    const row=event.target.closest('[data-account-person]');
    if(!row)return;
    const select=row.querySelector('[name=bulk_department]');
    let note=row.querySelector('.account-department-label');
    if(!note){
      note=document.createElement('small');note.className='account-department-label';
      select.after(note);
    }
    const label=select.value?select.selectedOptions[0].textContent:'';
    if(note.textContent!==label)note.textContent=label;
  }
  form.addEventListener('focusin',showDepartment);
  form.addEventListener('change',showDepartment);
  accountBindPreview(form,view,'catalog');accountBindPreview($('#account-bulk-excel'),view,'excel');if(typeof workspaceAccountActions==='function')workspaceAccountActions();
}
function accountBindPreview(form,view,source){let busy=false;form.onsubmit=async event=>{
  event.preventDefault();if(busy||!accountCurrent(view))return;
  const errorNode=form.querySelector('.form-error'),button=form.querySelector('button'),epoch=++view.previewEpoch;errorNode.textContent='';
  const current=()=>accountCurrent(view)&&view.previewEpoch===epoch;
  try{
    if(!form.elements.operational_ack.checked)throw Error('Cần xác nhận xem trước danh sách.');
    if(view.preview?.commitBody)throw Error('Đợt trước đã gửi yêu cầu tạo. Kiểm tra lại đúng yêu cầu hoặc tải lại danh sách trước khi lập đợt khác.');
    const body={source,operational_ack:true};
    busy=true;button.disabled=true;
    if(source==='catalog'){
      body.rows=[...form.querySelectorAll('[name=bulk_person]:checked')].filter(input=>!input.disabled).map(input=>{const row=input.closest('[data-account-person]');return {person_id:input.value,username:row.querySelector('[name=bulk_username]').value.trim(),department_id:row.querySelector('[name=bulk_department]').value};});
      if(!body.rows.length)throw Error('Chọn ít nhất một nhân sự có thể tạo tài khoản.');
      if(body.rows.length>(view.catalog.max_rows||500))throw Error('Danh sách vượt số dòng tối đa của một đợt.');
    }else{
      const file=form.elements.file.files[0];if(!file)throw Error('Chọn tệp Excel .xlsx.');
      if(!/\.xlsx$/i.test(file.name))throw Error('Chỉ nhận tệp Excel .xlsx theo mẫu.');
      if(file.size>8*1024*1024)throw Error('Tệp vượt giới hạn 8 MiB.');
      body.filename=file.name;body.content_base64=await fileBase64(file);if(!current())return;
    }
    const preview=await api('/api/auth/bulk/preview',body);if(!current())return;
    view.preview=preview;accountBulkPreview(view);form.elements.file&&(form.elements.file.value='');
  }catch(error){if(current())errorNode.textContent=error.message;}finally{busy=false;button.disabled=false;}
};}
function accountPreviewSelectable(row){return row.selectable===true&&row.status==='READY'&&!(row.errors||[]).length;}
function accountBulkPreview(view){
  if(typeof workspaceCloseAll==='function')workspaceCloseAll();
  const preview=view.preview,rows=preview.rows||[],valid=rows.filter(accountPreviewSelectable);
  const box=$('#account-bulk-preview');box.hidden=false;
  box.innerHTML=`<h3>Kiểm tra bản xem trước</h3><p>${rows.length} dòng · ${valid.length} dòng hợp lệ · ${rows.length-valid.length} dòng chưa thể tạo. Chưa có tài khoản nào được tạo trong bước xem trước.</p><p>Hạn bản xem trước: ${esc(recordTime(preview.expires_at||'Theo máy chủ'))}. Chỉ tạo các dòng bạn chọn. Tài khoản mới chờ kích hoạt và chưa có quyền; liên kết nhân sự vẫn là đề xuất.</p><form id="account-bulk-commit"><div class="actions"><button type="button" id="account-select-valid" class="btn secondary">Chọn các dòng hợp lệ</button><button type="button" id="account-select-none" class="btn secondary">Bỏ chọn tất cả</button></div><div class="table-wrap"><table><thead><tr><th>Chọn / dòng</th><th>Nhân sự / tên đăng nhập</th><th>Khoa / đề xuất</th><th>Kiểm tra</th></tr></thead><tbody>${rows.map(row=>`<tr><td><label><input name="bulk_selected" type="checkbox" value="${esc(row.key)}" ${accountPreviewSelectable(row)?'':'disabled'}> Dòng ${esc(row.row)}</label></td><td>${esc(row.person_name||row.data?.person_id)}<small>${esc(row.data?.username)}</small></td><td>${esc(row.department_name||row.data?.department_id)}${row.data?.suggested_role?`<small>Đề xuất: ${esc(accountRole(row.data.suggested_role))}</small>`:''}${row.data?.suggested_site?`<small>Cơ sở đề xuất: ${esc(row.data.suggested_site)}</small>`:''}</td><td>${accountPreviewSelectable(row)?'Hợp lệ để tạo tài khoản chờ kích hoạt':'Chưa thể tạo'}${(row.errors||[]).map(error=>`<small class="form-error">${esc(error)}</small>`).join('')}${(row.warnings||[]).map(warning=>`<small>${esc(warning)}</small>`).join('')}</td></tr>`).join('')}</tbody></table></div>${accountReason()}${accountAck('Tôi đã kiểm tra từng dòng được chọn và xác nhận tạo tài khoản chờ kích hoạt, chưa cấp quyền hoặc xác minh danh tính.')}<div class="actions"><button type="submit" class="btn primary">Tạo các tài khoản đã chọn</button><button type="button" id="account-preview-cancel" class="btn secondary">Hủy bản xem trước</button></div><p class="form-error" role="alert"></p><p>Sau khi gửi, đóng trang không hủy giao dịch. Nếu mất kết nối, gửi lại đúng yêu cầu đang giữ để tránh tạo lặp; không tự lập đợt khác khi chưa rõ kết quả.</p></form>`;
  const form=$('#account-bulk-commit');
  $('#account-select-valid').onclick=()=>{if(!preview.commitBody)form.querySelectorAll('[name=bulk_selected]').forEach(input=>{input.checked=!input.disabled;});};
  $('#account-select-none').onclick=()=>{if(!preview.commitBody)form.querySelectorAll('[name=bulk_selected]').forEach(input=>{input.checked=false;});};
  $('#account-preview-cancel').onclick=()=>{if(typeof workspaceCloseAll==='function')workspaceCloseAll();view.previewEpoch++;view.preview=null;if(typeof workspaceUnlaunch==='function')workspaceUnlaunch(box);box.replaceChildren();box.hidden=true;};
  let busy=false;
  form.onsubmit=async event=>{
    event.preventDefault();if(busy||!accountCurrent(view)||view.preview!==preview)return;const errorNode=form.querySelector('.form-error');errorNode.textContent='';
    try{
      if(!preview.commitBody){
        if(!form.elements.operational_ack.checked)throw Error('Cần xác nhận tạo các tài khoản đã chọn.');
        const selected=[...form.querySelectorAll('[name=bulk_selected]:checked')].filter(input=>!input.disabled).map(input=>input.value),reason=form.elements.reason.value.trim();
        if(!selected.length)throw Error('Chọn ít nhất một dòng hợp lệ.');
        if(selected.some(key=>!rows.some(row=>row.key===key&&accountPreviewSelectable(row))))throw Error('Danh sách được chọn có dòng không hợp lệ.');
        if(!reason)throw Error('Nhập lý do và căn cứ tạo tài khoản.');
        preview.commitBody={preview_id:preview.preview_id,expected_revision:preview.revision,expected_fingerprint:preview.fingerprint,selected_rows:selected,reason,request_key:crypto.randomUUID(),operational_ack:true};
        accountFreeze(form);$('#account-select-valid').disabled=true;$('#account-select-none').disabled=true;$('#account-preview-cancel').disabled=true;
      }
      busy=true;form.querySelector('button[type=submit]').disabled=true;
      const result=await api('/api/auth/bulk/commit',preview.commitBody);if(!accountCurrent(view)||view.preview!==preview)return;
      view.preview=null;view.previewEpoch++;
      box.innerHTML=`<h3>Đã tạo ${esc(result.accounts_created)} tài khoản chờ kích hoạt</h3><p>Chưa cấp quyền, chưa xác minh danh tính và chưa cấp mã kích hoạt. Quản trị viên cần chủ động xử lý từng bước tiếp theo.</p><div class="table-wrap"><table><thead><tr><th>Tài khoản</th><th>Trạng thái</th></tr></thead><tbody>${(result.results||[]).map(row=>`<tr><td>${esc(row.username)}</td><td>Chờ kích hoạt · chưa có quyền</td></tr>`).join('')}</tbody></table></div><button type="button" id="account-after-bulk" class="btn primary">Tải danh sách để tiếp tục</button>`;
      $('#account-after-bulk').onclick=()=>accountReload(view);
      $('#account-bulk-start').querySelectorAll('button,input,select').forEach(input=>input.disabled=true);
    }catch(error){if(accountCurrent(view)&&view.preview===preview)errorNode.textContent=error.message+(preview.commitBody?' Nội dung đã được giữ nguyên. Nếu chưa rõ kết quả, gửi lại đúng yêu cầu này; nếu bản xem trước đã cũ, tải lại danh sách và xem trước lại.':'');}
    finally{busy=false;const button=form.querySelector('button[type=submit]');if(button)button.disabled=false;}
  };
  if(typeof workspaceBorrow==='function'){workspaceLaunch(box,'Xem lại bản xem trước tài khoản',$('#account-workspace-actions'));workspaceBorrow(box,'Kiểm tra bản xem trước tài khoản',document.activeElement);}
}
function bindPublicActivation(){
  const login=$('#login-form');if(!login||$('#public-activation'))return;
  const details=document.createElement('details');details.id='public-activation';details.className='panel-body';
  details.innerHTML=`<summary>Kích hoạt tài khoản bằng mã đã nhận</summary><p>Nhập mã do quản trị viên chuyển riêng và tự đặt mật khẩu dài 15–256 ký tự. Mã dùng một lần và có hạn. Kích hoạt không tự cấp quyền đăng nhập sử dụng.</p><form id="account-activate-public" autocomplete="off">${accountInput('Mã kích hoạt một lần','code','password',true,'autocomplete="off" maxlength="128" spellcheck="false"')}${accountInput('Mật khẩu do bạn tự đặt','password','password',true,'autocomplete="new-password" minlength="15" maxlength="256"')}${accountInput('Nhập lại mật khẩu','confirm_password','password',true,'autocomplete="new-password" minlength="15" maxlength="256"')}<button class="btn primary" type="submit">Kích hoạt tài khoản</button><button class="btn secondary" id="account-activation-cancel" type="button">Hủy</button><p class="form-error" role="alert" aria-live="polite"></p></form>`;
  login.parentElement.append(details);
  const form=$('#account-activate-public'),clear=()=>{for(const name of ['code','password','confirm_password'])form.elements[name].value='';};
  $('#account-activation-cancel').onclick=()=>{clear();details.open=false;};
  details.addEventListener('toggle',()=>{if(!details.open)clear();});
  let busy=false;
  form.onsubmit=async event=>{
    event.preventDefault();if(busy)return;const errorNode=form.querySelector('.form-error');errorNode.textContent='';
    if(form.elements.password.value!==form.elements.confirm_password.value){errorNode.textContent='Hai lần nhập mật khẩu chưa giống nhau.';return;}
    if(form.elements.password.value.length<15||form.elements.password.value.length>256){errorNode.textContent='Mật khẩu phải dài 15–256 ký tự.';return;}
    if(!form.elements.code.value.trim()){errorNode.textContent='Nhập mã kích hoạt đã nhận.';return;}
    busy=true;const button=form.querySelector('button[type=submit]');button.disabled=true;
    const payload={code:form.elements.code.value.trim(),password:form.elements.password.value};clear();let activated=false;const loginControls=[...login.querySelectorAll('input,button')];loginControls.forEach(input=>input.disabled=true);
    try{
      const response=await fetch(localPath('/api/auth/activate'),{method:'POST',headers:{'Content-Type':'application/json','X-CSRF-Token':S.csrf},body:JSON.stringify(payload),credentials:'same-origin',cache:'no-store'});payload.code='';payload.password='';
      const result=await response.json();if(!response.ok)throw Error(result.error||'Không thể kích hoạt. Kiểm tra mã và liên hệ quản trị viên nếu cần.');
      activated=true;if($('#account-activate-public')!==form||S.current)return;S.csrf='';
      const fresh=await api('/api/bootstrap');
      if($('#account-activate-public')!==form||S.current)return;
      if(!fresh.csrf)throw Error('Chưa nhận được phiên đăng nhập mới.');
      Object.assign(S,fresh);S.csrf=fresh.csrf;
      if(fresh.current){await operationalBoot(fresh);return;}
      form.reset();errorNode.textContent='Đã kích hoạt tài khoản. Đăng nhập bằng tài khoản và mật khẩu của bạn sau khi được cấp quyền phù hợp.';
    }catch(error){if($('#account-activate-public')===form)errorNode.textContent=activated?'Đã kích hoạt tài khoản. Chưa làm mới được phiên đăng nhập; tải lại trang trước khi đăng nhập.':error.message;}
    finally{payload.code='';payload.password='';clear();busy=false;button.disabled=false;loginControls.forEach(input=>input.disabled=false);}
  };
}
if(typeof document.addEventListener==='function')document.addEventListener('visibilitychange',()=>{if(document.hidden){accountClearSecret();const form=$('#account-activate-public');if(form)for(const name of ['code','password','confirm_password'])form.elements[name].value='';}});
window.addEventListener('pagehide',accountClearSecret);
window.addEventListener('popstate',accountClearSecret);

function accountBindPassword(view){
  const form=$('#account-password');let busy=false,fixed=null;
  form.onsubmit=async event=>{
    event.preventDefault();if(busy||!accountCurrent(view))return;
    const errorNode=form.querySelector('.form-error'),button=form.querySelector('button');errorNode.textContent='';let payload=null;
    try{
      const password=form.elements.password.value;if(password.length<15||password.length>256)throw Error('Mật khẩu phải dài 15–256 ký tự.');
      if(!fixed){
        if(!form.elements.operational_ack.checked)throw Error('Cần xác nhận đặt lại mật khẩu.');
        const user=view.data.users.find(user=>user.id===form.elements.actor_id.value);
        if(!user||accountPending(user))throw Error('Chọn tài khoản đã kích hoạt.');
        const reason=form.elements.reason.value.trim();if(!reason)throw Error('Nhập lý do và căn cứ thao tác.');
        fixed={actor_id:user.id,expected_revision:user.revision,reason,request_key:crypto.randomUUID(),operational_ack:true};
      }
      busy=true;button.disabled=true;for(const key of ['actor_id','reason','operational_ack'])form.elements[key].disabled=true;
      payload={...fixed,password};form.elements.password.value='';
      await api('/api/auth/action/password',payload);payload.password='';if(!accountCurrent(view))return;await accountReload(view);
    }catch(error){if(accountCurrent(view))errorNode.textContent=error.message+(fixed?' Nếu chưa rõ kết quả, nhập lại cùng mật khẩu và gửi lại đúng yêu cầu; tải lại danh sách trước khi đổi nội dung.':'');}
    finally{if(payload)payload.password='';form.elements.password.value='';busy=false;button.disabled=false;}
  };
}
