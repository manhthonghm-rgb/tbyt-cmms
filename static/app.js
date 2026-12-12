'use strict';
const APP_MOUNT=location.pathname.startsWith('/kiem-thu/')?'/kiem-thu':'';
const localPath=path=>path.startsWith('/')&&!path.startsWith('/kiem-thu/')?APP_MOUNT+path:path;
const pageScripts=new Map();
function loadPageScript(file){
  if(!pageScripts.has(file)){
    const pending=new Promise((resolve,reject)=>{
      const script=document.createElement('script');
      script.async=false;
      script.src=localPath('/'+file);
      script.onload=resolve;
      script.onerror=()=>{script.remove();reject(new Error('Chưa tải được phân hệ. Vui lòng thử lại.'));};
      document.head.append(script);
    });
    pageScripts.set(file,pending);
    pending.catch(()=>pageScripts.delete(file));
  }
  return pageScripts.get(file);
}
async function loadWorkspaceScripts(){
  const template=$('#workspace-scripts');
  if(!template?.content)return;
  const scripts=[...template.content.querySelectorAll('script[src]')];
  await Promise.all(scripts.map(script=>loadPageScript(script.getAttribute('src').slice(1))));
  template.remove();
}
async function loadPageAssets(page){
  if(page==='orders'&&S.operational&&typeof openRepairFault!=='function')await loadPageScript('department.js');
  if(page==='reports'&&typeof reportsPage!=='function')await loadPageScript('reports.js');
  if(page==='parts'&&typeof partsPage!=='function')await loadPageScript('parts.js');
  if(page==='contracts'&&typeof contractsPage!=='function')await loadPageScript('contracts.js');
  if(['department','certification','logbook','standard'].includes(page)){
    if(typeof departmentPage!=='function')await loadPageScript('department.js');
    if(typeof certificationPage!=='function')await loadPageScript('certification.js');
    if(typeof inspectionCreateMenu!=='function')await loadPageScript('inspection-create.js');
    if(typeof radiationWorkspace!=='function')await loadPageScript('radiation-workspace.js');
  }
}
const localRoute=()=>location.pathname.slice(APP_MOUNT.length)||'/';
const $=s=>document.querySelector(s);
const esc=v=>String(v??'').replace(/[&<>"']/g,c=>({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[c]));
const titles={reports:'Báo cáo',parts:'Linh kiện, Phụ kiện',contracts:'Hợp đồng & Bảo hành',liquidation:'Kho thanh lý',assignment:'Việc nhóm',maintenance:'Bảo trì, bảo dưỡng',certification:'Kiểm định',department:'Thiết bị tại khoa',overview:'Tổng quan',assets:'Danh mục tài sản',registry:'Danh mục tài sản',catalogs:'Đơn vị & nhân sự',orders:'Báo hỏng & sửa chữa',data:'Dữ liệu & đối soát',audit:'Nhật ký',logbook:'Sổ lý lịch máy'};
const states={CHO_QUYET_DINH_KIEM_TRA:'Chờ quyết định sử dụng sau kiểm tra',CHO_THEO_DOI:'Hẹn kiểm tra lại',CHO_XAC_NHAN_KET_QUA:'Chờ khoa xác nhận kết quả kiểm tra',CHO_PHAN_LOAI:'Chờ kỹ thuật phân loại',VOIDED:'Đã hủy hiệu lực báo nhầm sơ bộ',CHUA_DANH_GIA:'Chưa đánh giá',DUNG_SU_DUNG:'Dừng sử dụng mô phỏng',CACH_LY:'Cách ly mô phỏng',CHO_KIEM_TRA:'Đang xử lý · chờ kiểm tra',CHO_QUYET_DINH:'Chờ quyết định',CHO_NHAN:'Chờ khoa tiếp nhận · dữ liệu thử',DUOC_SU_DUNG:'Được sử dụng · dữ liệu thử',SAN_SANG_MO_PHONG:'Sẵn sàng mô phỏng',MOI_BAO:'Chờ tiếp nhận',DA_TIEP_NHAN:'Đã tiếp nhận',DANG_XU_LY:'Đang xử lý',DA_GIAO:'Đã giao việc',DANG_SUA:'Đang xử lý',CHO:'Đang chờ',CHO_DUYET:'Chờ quyết định',CHO_BAN_GIAO:'Chờ khoa nhận máy',CHO_HO_SO:'Chờ hoàn thiện hồ sơ',DONG:'Đã đóng',DAT:'Đạt mô phỏng',KHONG_DAT:'Không đạt mô phỏng'};
const flags={CHUA_XAC_MINH_DOC_LAP:'Chưa xác minh độc lập',TRACH_NHIEM_NGUON_CHUA_CAP_QUYEN:'Người phụ trách nguồn chưa có quyền ứng dụng',THIEU_MODEL:'Thiếu Model',THIEU_SERIAL:'Thiếu Serial',SERIAL_SUY_DIEN:'Serial suy từ mã BHXH',ANH_XA_CHO_QUYET_DINH:'Ánh xạ chờ quyết định',THIEU_KHOA_NGUON:'Thiếu khoa/phòng nguồn',DVT_CONG_SUAT_KHONG_PHAI_SO_MAY:'ĐVT công suất'};
let S={csrf:'',actors:[],current:null,permissions:[],checklist:[],page:'overview',pilot:true,site:'',query:'',assetId:null,detail:null,action:null,entity:null};
function toast(message,error=false){const node=$('#toast');node.textContent=message;node.className='toast'+(error?' error':'');node.hidden=false;clearTimeout(S.toastTimer);S.toastTimer=setTimeout(()=>node.hidden=true,7000)}
async function requestJSON(path,options,deadline=10000){
  const controller=new AbortController();let timer,status;
  const timeout=()=>Object.assign(new Error('Kết nối quá thời gian chờ. Chưa xác định kết quả; kiểm tra lại trước khi gửi lại.'),{code:'REQUEST_TIMEOUT',status});
  const expired=new Promise((_,reject)=>{timer=setTimeout(()=>{reject(timeout());controller.abort()},deadline)});
  try{return await Promise.race([expired,(async()=>{
    const res=await fetch(localPath(path),{cache:'no-store',credentials:'same-origin',...options,signal:controller.signal});status=res.status;let value;
    try{value=await res.json()}catch(error){if(res.ok)throw error;value=null;}
    if(!res.ok){const error=new Error(typeof value?.error==='string'?value.error:'Thao tác chưa hoàn tất');error.status=res.status;throw error}
    if(path==='/api/session'){
      const csrf=res.headers?.get('X-CSRF-Token');if(csrf)value={...value,csrf};
      if(typeof value?.csrf!=='string'||!value.csrf)throw new Error('Máy chủ chưa trả thông tin bảo vệ phiên. Tải lại trang để kiểm tra phiên đăng nhập.');
    }
    return value;
  })()])}
  catch(error){if(error.name==='AbortError')throw timeout();throw error}finally{clearTimeout(timer)}
}
async function api(path,body,flow=null){
  const publicRequest=['/api/bootstrap','/api/session','/api/logout','/api/auth/activate'].includes(path);
  if(flow&&!flowCurrent(flow))throw staleResponse();
  if(S.operational&&body&&path!='/api/session'&&path!='/api/logout')body=operationalPayload(body);
  return guardedRequest(path,{method:body?'POST':'GET',headers:body?{'Content-Type':'application/json','X-CSRF-Token':S.csrf,...(S.operational&&path==='/api/session'?{'X-CMMS-CSRF':'header'}:{})}:{},body:body?JSON.stringify(body):undefined},10000,flow,publicRequest);
}
const connection={blocked:false,epoch:0,attempt:0,expired:false};
function staleResponse(){return Object.assign(new Error('Phiên đã thay đổi. Mở lại hồ sơ để kiểm tra kết quả.'),{code:'STALE_RESPONSE'})}
function sessionStamp(){return {epoch:connection.epoch,actor:S.current?.id}}
function sessionMatches(stamp,allowBlocked=false){return !!stamp&&stamp.epoch===connection.epoch&&stamp.actor===S.current?.id&&(allowBlocked||!connection.blocked)}
function sessionFlow(owner,p,node){return {...sessionStamp(),isCurrent:()=>owner.dialog===p&&p.actor===S.current?.id&&node.open===true}}
function flowCurrent(flow){return !!flow?.actor&&sessionMatches(flow)&&(!flow.isCurrent||flow.isCurrent())}
async function guardedRequest(path,options,deadline=10000,flow=null,publicRequest=false){
  const stamp=flow||sessionStamp(),current=()=>sessionMatches(stamp,publicRequest)&&(!flow||flowCurrent(flow));
  if(!current()||(!publicRequest&&!stamp.actor))throw staleResponse();
  try{const value=await requestJSON(path,options,deadline);if(!current())throw staleResponse();return value}
  catch(error){if(!current())throw staleResponse();if(error.status===401&&!publicRequest&&S.operational&&S.current)sessionExpired();throw error}
}
function canNavigate(){return !connection.blocked&&!!(S.current||(S.bootstrapReady&&S.operational===false&&!S.setup_pending))}
function lockWorkspace(){document.querySelectorAll('.nav').forEach(node=>node.disabled=true);const actor=$('#actor');if(actor)actor.disabled=true}
function syncPartsNavigation(enabled){
  S.partsEnabled=enabled;
  const nav=$('#workspace-nav');
  if(!nav)return;
  let entry=nav.querySelector('[data-page=parts]');
  if(!enabled){entry?.remove();return;}
  if(!entry){
    entry=document.createElement('button');
    entry.type='button';entry.className='nav';entry.dataset.page='parts';
    entry.innerHTML='<span>▥</span> Linh kiện, Phụ kiện';
    entry.onclick=()=>go('parts');
    nav.querySelector('[data-page=contracts]').before(entry);
  }
  entry.disabled=!canNavigate();
}
function acceptSession(value){cancelDownloads();connection.attempt++;connection.epoch++;connection.blocked=false;Object.assign(S,value);S.csrf=value.csrf;S.bootstrapReady=true;if(typeof value.parts_enabled==='boolean')syncPartsNavigation(value.parts_enabled);}
function connectionPanel(title,message,button='Thử lại'){
  $('#main').innerHTML=head(title,'')+`<section id="connection-recovery" class="panel" role="alert"><div class="panel-body"><p>${esc(message)}</p><button id="connection-retry" class="btn primary">${esc(button)}</button></div></section>`;
  $('#connection-retry').onclick=()=>boot().catch(error=>toast(error.message,true));
}
function sessionExpired(){
  if(typeof O!=='undefined')O.actor=null;
  if(typeof reportsReset==='function')reportsReset();
  cancelDownloads();
  if(typeof workDraftMemory!=='undefined')workDraftMemory.clear();
  if(typeof workspaceReset==='function')workspaceReset();
  connection.expired=true;connection.blocked=true;connection.epoch++;connection.attempt++;
  closeNavigationDialogs();S.viewSeq=(S.viewSeq||0)+1;S.current=null;S.permissions=[];S.actors=[];S.csrf='';S.detail=null;S.action=null;S.entity=null;
  if(typeof U!=='undefined'){U.seq++;U.detail=null;}
  if(typeof R!=='undefined'){R.detail=null;R.rows=[];R.filterOptions={};R.preview=null;R.catalogs=[];R.editing=null;R.pendingModal=null;R.catalogPreview=null;R.catalogEditing=null;}
  if(typeof B!=='undefined'){B.detail=null;B.rows=[];B.dialog=null;B.selected.clear();}
  for(const state of [typeof D!=='undefined'?D:null,typeof M!=='undefined'?M:null,typeof C!=='undefined'?C:null])if(state){state.detail=null;state.response=null;state.device=null;state.record=null;state.reminders=null;state.dialog=null;state.drafts?.clear();state.selected?.clear();}
  if(typeof D!=='undefined'){D.monthly=null;D.month=null;}
  document.querySelectorAll('dialog').forEach(node=>{if(node.open)node.close();if(node.id==='action-dialog'){$('#action-fields').replaceChildren();$('#action-form').reset();}else if(node.id==='registry-dialog'){$('#registry-fields').replaceChildren();$('#registry-form').reset();}else node.replaceChildren();});
  document.querySelector('.role-label').replaceChildren();$('#toast').hidden=true;lockWorkspace();
  connectionPanel('Phiên đăng nhập đã hết hạn','Đăng nhập lại để kiểm tra quyền và tiếp tục. Nội dung Việc nhóm, Bảo trì và Kiểm định đã giữ trong trình duyệt có thể mở lại bằng đúng tài khoản và hồ sơ. Bản nháp trên máy chủ vẫn theo quyền hiện hành. Thao tác chưa được tự gửi lại.','Đăng nhập lại');
}
async function createBackup(node,request=null){const actor=S.current?.id,view=S.viewSeq,start=Date.now(),pending=await api('/api/backup',request||{background:true});node.textContent=request?.recovery_only?'Đang tạo gói khôi phục trên máy chủ.':request?'Đang xác minh lại bản sao lưu đã tạo…':'Đang tạo sao lưu trên máy chủ. Anh vẫn có thể dùng các phần khác.';while(Date.now()-start<600000){if(actor!==S.current?.id||view!==S.viewSeq)return null;const status=await api('/api/backup-status/'+pending.job_id);if(status.state==='DONE')return {...status.result,job_id:pending.job_id};if(status.state==='FAILED')throw new Error(status.error);await new Promise(resolve=>setTimeout(resolve,2000))}throw new Error('Sao lưu chưa xác nhận hoàn tất sau 10 phút. Kiểm tra nhật ký và bản sao lưu trên máy chủ trước khi tạo lượt mới.')}
function can(permission){return S.permissions.includes(permission)}
function contextLabel(normal,test){return S.operational&&!S.test_fixture?normal:test}
function actorName(id){return S.actors.find(a=>a.id===id)?.name||id}
function stateLabel(status){const operational={DUNG_SU_DUNG:'Dừng sử dụng',CACH_LY:'Cách ly',CHO_NHAN:'Chờ khoa nhận',DUOC_SU_DUNG:'Đã hoàn tất xác nhận sửa chữa và bàn giao',DAT:'Đạt',KHONG_DAT:'Không đạt'};return contextLabel(operational[status]||states[status]||status,states[status]||status)}
function badge(status){let cls=['DAT','DONG','SAN_SANG_MO_PHONG'].includes(status)?'teal':['CACH_LY','KHONG_DAT','DUNG_SU_DUNG'].includes(status)?'red':['CHO','CHO_DUYET','CHO_QUYET_DINH','CHO_BAN_GIAO'].includes(status)?'amber':'';return `<span class="badge ${cls}">${esc(stateLabel(status))}</span>`}
function head(title,subtitle,button=''){return `<div class="page-head"><div><div class="eyebrow">QUẢN LÝ THIẾT BỊ Y TẾ</div><h1>${esc(title)}</h1><p class="subtitle">${esc(subtitle)}</p></div>${button}</div>`}
function assetDisplayValue(a,key,legacyKey){return a&&Object.hasOwn(a,key)?a[key]:(a?.raw&&Object.hasOwn(a.raw,key)?a.raw[key]:a?.raw?.[legacyKey])}
function assetCode(a){return assetDisplayValue(a,'asset_code','Mã tài sản')??'Chưa có mã tài sản'}
function assetBhxhCode(a){return assetDisplayValue(a,'bhxh_code','Mã BHXH')??'Chưa có mã BHXH'}
function assetCodeItem(label,value){return `<div class="detail-item"><dt>${esc(label)}</dt><dd class="raw-code">${esc(value)}</dd></div>`}
function assetRows(rows){return rows.map(a=>`<tr><td><span class="raw-code">${esc(assetCode(a))}</span><small>BHXH: <span class="raw-code">${esc(assetBhxhCode(a))}</span></small><small>${esc(a.site)}</small></td><td><button class="asset-link" data-record-asset="${esc(a.id)}">${esc(a.name)}</button><small>${esc(a.model||'Model chưa có nguồn')} · Serial ${esc(a.serial||'chưa có')}</small></td><td>${badge(a.sim_state)}</td><td><span class="badge amber">${esc(a.raw?.['Kiểm tra nhập']||'Chờ đối soát')}</span></td></tr>`).join('')}
function assetTable(rows){return `<div class="table-wrap"><table><thead><tr><th>MÃ TÀI SẢN / BHXH</th><th>THIẾT BỊ / MODEL / SERIAL</th><th>TRẠNG THÁI XỬ LÝ</th><th>CHẤT LƯỢNG NGUỒN</th></tr></thead><tbody>${assetRows(rows)}</tbody></table></div>`}
function bindAssets(){document.querySelectorAll('[data-asset]').forEach(b=>b.addEventListener('click',()=>showAsset(b.dataset.asset)));document.querySelectorAll('[data-record-asset]').forEach(b=>b.addEventListener('click',()=>registryOpenAsset(b.dataset.recordAsset).catch(e=>toast(e.message,true))))}
// The two former lists both used '/'. Keep that URL contract with explicit history state.
function rememberPage(page,extra={},replace=false,path='/'){
  const state={cmmsPage:page==='assets'?'registry':page,...extra};
  const target=localPath(path),same=location.pathname+ (location.search||'')===target&&JSON.stringify(history.state)===JSON.stringify(state);
  if(!same)history[replace?'replaceState':'pushState'](state,'',target);
}
function closeNavigationDialogs(){
  cancelDownloads();
  if(typeof workspaceCloseAll==='function')workspaceCloseAll();
  closeQrScanner();
  if(typeof standardKeepDrafts==='function')standardKeepDrafts();
  if(typeof closeRegistryDialog==='function')closeRegistryDialog();
  for(const selector of ['#action-dialog','#department-dialog','#maintenance-dialog','#cert-dialog','#cert-detail-dialog','#book-dialog']){const node=$(selector);if(node?.open)node.close();}
  if(typeof P!=='undefined')P.dialog=null;
}
async function restoreAppNavigation(state=history.state){
  closeNavigationDialogs();S.viewSeq=(S.viewSeq||0)+1;
  S.assetId=null;S.registryId=null;S.legacyAssetId=null;S.bookId=null;S.requestId=null;S.detail=null;
  if(typeof U!=='undefined'){U.seq++;U.detail=null;U.deviceId=null;}
  if(typeof D!=='undefined')D.detail=null;if(typeof C!=='undefined')C.detail=null;if(typeof M!=='undefined')M.detail=null;
  const route=localRoute(),repair=route.match(/^\/sua-chua\/([^/]+)$/),book=route.match(/^\/so-ly-lich\/([^/]+)$/);
  if(repair){S.requestId=new URLSearchParams(location.search).get('request_id');S.assetId=decodeURIComponent(repair[1]);S.page='orders';if(S.current)return showAsset(S.assetId,false);}
  else if(book){S.bookId=decodeURIComponent(book[1]);S.page='logbook';if(S.current)return showLogbook(S.bookId,false);}
  else if(route.startsWith('/ban-chuan/')){
    const id=decodeURIComponent(route.slice(11))||null;
    if(S.operational&&!S.test_fixture){S.page='registry';S.registryId=id;rememberPage('registry',id?{registryId:id}:{},true);}
    else {S.page='standard';if(typeof U!=='undefined')U.deviceId=id;}
  }
  else if(route.startsWith('/tai-khoa/'))S.page='department';
  else if(route.startsWith('/kiem-dinh/'))S.page='certification';
  else if(route.startsWith('/bao-tri/'))S.page='maintenance';
  else if(route.startsWith('/kho-cho-thanh-ly/')){S.page='liquidation';if(typeof L!=='undefined'){L.filters={...(state?.liquidationFilters||{})};L.offset=state?.liquidationOffset||0;}}
  else {S.page=state?.cmmsPage|| (S.operational?(S.test_fixture?'standard':'registry'):'overview');if(S.page==='assets'||S.page==='standard'&&S.operational&&!S.test_fixture)S.page='registry';if(S.page==='data'&&S.operational&&!S.test_fixture)S.page='policies';if(S.operational&&!S.test_fixture&&['standard','data'].includes(state?.cmmsPage))rememberPage(S.page,{},true);if(!Object.hasOwn(titles,S.page))S.page='registry';if(S.page==='registry'){S.registryId=state?.registryId||null;S.legacyAssetId=state?.legacyAssetId||null;if(typeof R!=='undefined'){R.returnPage=state?.registryReturnPage||'registry';if(state?.registryFilters)R.filters={...state.registryFilters};}}}
  if(S.page==='parts'&&S.current){
    const view=S.viewSeq,actor=S.current.id;
    await loadPageAssets('parts');
    if(view!==S.viewSeq||actor!==S.current?.id)return;
    restorePartsNavigation(state);
  }
  if(S.current)await render();
}
if(typeof window!=='undefined')window.addEventListener('popstate',event=>{if(typeof workspaceBack==='function'&&workspaceBack(event))return;restoreAppNavigation(event.state).catch(e=>toast(e.message,true))});
function bindPageLinks(){document.querySelectorAll('[data-go]').forEach(b=>b.addEventListener('click',()=>go(b.dataset.go)))}
async function boot(){
  let attempt=++connection.attempt;connection.blocked=true;lockWorkspace();
  if(!S.current)$('#main').innerHTML=head('Đang mở không gian làm việc','Đang kiểm tra kết nối và phiên đăng nhập…');
  try{
    const b=await api('/api/bootstrap');if(attempt!==connection.attempt)return;
    if(!b||typeof b.operational!=='boolean'||!Array.isArray(b.permissions)||!Array.isArray(b.actors))throw new Error('Máy chủ chưa xác nhận chế độ và phạm vi truy cập.');
    if(!b.operational&&!b.setup_pending&&!(b.mode==='LOCAL_MO_PHONG'||b.mode==='SOURCE_REVIEW_COPY'&&b.read_only===true))throw new Error('Chế độ trả về chưa được nhận diện. Kiểm tra cấu hình máy chủ trước khi mở hồ sơ.');
    acceptSession(b);attempt=connection.attempt;
    if(b.operational){await operationalBoot(b);if(!b.current&&connection.expired&&$('#login-error'))$('#login-error').textContent='Phiên trước đã hết hạn. Đăng nhập lại để tiếp tục; phần chưa lưu cần nhập lại sau khi mở đúng hồ sơ.';return;}
    document.querySelector('[data-page=maintenance]').hidden=!b.maintenance_enabled;
    {const contractsNav=document.querySelector('[data-page=contracts]');if(contractsNav)contractsNav.hidden=!b.contracts_enabled;}
    if(b.setup_pending){lockWorkspace();$('.env').textContent='CHỜ CẤU HÌNH TRUY CẬP';$('.notice p').textContent='Bản chuẩn sạch đang chờ cấu hình truy cập và chính sách. Chưa đưa vào vận hành.';$('#main').innerHTML=head('Bản chuẩn sạch','Chưa có dữ liệu và tài khoản được cấu hình.')+'<section class="panel"><div class="panel-body"><h2>Chờ cấu hình truy cập</h2><p>Các phân hệ đã được giữ trong bản chuẩn. Cần xác nhận người quản trị, đăng nhập, phạm vi quyền và chính sách trước khi mở nhập liệu.</p><p>Không có tài khoản hoặc mật khẩu mặc định.</p></div></section>';return;}
    const simulated=b.mode==='LOCAL_MO_PHONG';
    $('.env').textContent=simulated?'MÔ PHỎNG · Máy chủ đã xác nhận':'BẢN ĐỐI SOÁT NGUỒN · Chỉ đọc';
    $('.notice p').textContent=simulated?'Môi trường mô phỏng riêng. Không dùng làm quyết định lâm sàng.':'Bản sao đối soát nguồn theo phạm vi quyền; chưa kích hoạt vận hành.';
    $('.sidebar-foot').textContent=simulated?'Vai trò chỉ dùng trong môi trường mô phỏng.':'Truy cập theo phạm vi bản đối soát được cấp.';
    if(b.inspection_trial){$('.env').textContent='LOCAL · BẢN THỬ 4 NHÓM KIỂM ĐỊNH';$('.notice p').textContent=`Bản Local · ${b.inspection_trial.devices} thiết bị (nguồn ${b.inspection_trial.exported_at.slice(0,10)}). Chỉ dùng tệp giả lập; bộ quét đang mô phỏng. Dữ liệu vận hành chưa thay đổi.`;}
    const select=$('#actor');select.disabled=false;select.parentNode.firstChild.textContent=simulated?'Vai trò mô phỏng':'Vai trò đối soát';select.innerHTML='<option value="">Chọn vai trò</option>'+S.actors.map(a=>`<option value="${esc(a.id)}">${esc(a.name)}</option>`).join('');select.value=S.current?.id||'';
    document.querySelectorAll('.nav').forEach(node=>node.disabled=false);await restoreAppNavigation();if(!S.current)await render();if(typeof refreshMaintenanceReminders==='function'&&S.current)refreshMaintenanceReminders();
  }catch(error){if(attempt!==connection.attempt)return;connection.blocked=true;lockWorkspace();connectionPanel(error.status===401?'Cần xác thực lại':'Chưa kết nối được với hệ thống',error.code==='REQUEST_TIMEOUT'?'Máy chủ chưa trả lời trong thời gian chờ. Thử lại để kiểm tra phiên; chế độ ứng dụng chưa được xác nhận.':error.message);}
}
async function go(page){
  if(!canNavigate())return;
  if(page==='assets'||page==='standard'&&S.operational&&!S.test_fixture)page='registry';
  if(page==='data'&&S.operational&&!S.test_fixture)page='policies';
  S.viewSeq=(S.viewSeq||0)+1;closeNavigationDialogs();
  S.page=page;if(typeof R!=='undefined')R.returnPage='registry';S.assetId=null;S.registryId=null;S.legacyAssetId=null;S.bookId=null;S.requestId=null;
  rememberPage(page,page==='parts'&&typeof partsNavigationState==='function'?partsNavigationState():page==='registry'&&typeof R!=='undefined'?{registryFilters:{...R.filters}}:{},false,page==='liquidation'?'/kho-cho-thanh-ly/':page==='department'?'/tai-khoa/':page==='certification'?'/kiem-dinh/':page==='maintenance'?'/bao-tri/':page==='standard'?'/ban-chuan/':'/');
  document.querySelectorAll('.nav').forEach(n=>n.classList.toggle('active',n.dataset.page===page));$('#crumb').textContent=titles[page];await render();
}
async function render(){
  if(!canNavigate())return;
  const page=S.page,actor=S.current?.id,entryView=S.viewSeq;
  if(S.operational&&await operationalPage(page))return;
  if(page!==S.page||actor!==S.current?.id||entryView!==S.viewSeq)return;
  if(!S.current){$('#main').innerHTML=S.mode==='LOCAL_MO_PHONG'?'<div class="empty"><h1>Bắt đầu bản thử</h1><p>Chọn vai trò mô phỏng ở góc trên để xem thiết bị hoặc thực hiện luồng báo hỏng.</p></div>':'<div class="empty"><h1>Mở bản đối soát nguồn</h1><p>Chọn vai trò đối soát đã được cấp để xem hồ sơ trong phạm vi chỉ đọc.</p></div>';return}
  let view=S.viewSeq;
  try{
    await loadPageAssets(page);
    if(view!==S.viewSeq||actor!==S.current?.id||page!==S.page)return;
    document.querySelectorAll('.nav').forEach(n=>n.classList.toggle('active',n.dataset.page===S.page));$('#crumb').textContent=titles[S.page];
    const pages={reports:()=>reportsPage(),parts:()=>partsPage(),contracts:()=>contractsPage(),liquidation:()=>liquidationPage(),assignment:()=>assignmentPage(),maintenance:()=>maintenancePage(),certification:()=>certificationPage(),department:()=>departmentPage(),logbook:()=>logbookPage(),overview,assets:assetsPage,registry:()=>registryPage(),catalogs:()=>catalogPage(),orders:ordersPage,data:dataPage,audit:auditPage};
    const pending=pages[page]?.();view=S.viewSeq;await pending;
  }catch(e){if(page!==S.page||actor!==S.current?.id||view!==S.viewSeq)return;$('#main').innerHTML=head(titles[S.page],'')+`<div class="panel"><div class="empty"><h3>${esc(e.message)}</h3><p>${contextLabel('Dùng tài khoản có quyền trong phạm vi tương ứng để tiếp tục.','Chọn vai trò mô phỏng có quyền tương ứng để tiếp tục.')}</p></div></div>`}
}
async function overview(){return dashboardPage()}
async function assetsPage(){S.page='registry';S.registryId=null;S.legacyAssetId=null;return registryPage()}
const RepairList={filters:{},offset:0,actor:null};
async function ordersPage(){
  const view=S.viewSeq=(S.viewSeq||0)+1,actor=S.current?.id;
  if(RepairList.actor!==actor){RepairList.actor=actor;RepairList.filters={};RepairList.offset=0;}
  const f=RepairList.filters,r=await queryLoad('orders',()=>api('/api/repair/requests?'+new URLSearchParams({...f,limit:50,offset:RepairList.offset})));
  if(view!==S.viewSeq||actor!==S.current?.id)return;
  if(RepairList.offset&&RepairList.offset>=r.total){RepairList.offset=0;return ordersPage();}
  const o=r.filter_options,label=x=>typeof stateLabel==='function'?stateLabel(x):states[x]||x;
  $('#main').innerHTML=head('Báo hỏng & sửa chữa','Trạng thái phiếu, lệnh và tình trạng thiết bị là các thông tin riêng.',`<button class="btn primary" data-go="registry">＋ Chọn thiết bị báo hỏng</button>`)+`<section class="panel panel-body"><form id="orders-filter" class="query-filters">${queryField('q','Tìm mã/tên máy, phiếu, lệnh hoặc hiện tượng',f.q)}${querySelect('request_status','Trạng thái phiếu',o.request_statuses.map(v=>({value:v,label:label(v)})),f.request_status)}${querySelect('order_status','Trạng thái lệnh',o.order_statuses.map(v=>({value:v,label:label(v)})),f.order_status)}<div class="actions"><button class="btn secondary">Lọc</button><button type="button" id="orders-clear" class="btn secondary">Xóa lọc</button></div><details class="query-advanced"><summary>Lọc nâng cao</summary><div>${querySelect('department_id','Khoa hiện tại của thiết bị',o.departments,f.department_id)}${querySelect('site','Cơ sở của thiết bị',o.sites,f.site)}${querySelect('assignee_id','Người được giao lệnh',o.assignees,f.assignee_id)}${queryField('day_from','Ngày tạo phiếu từ (UTC+7)',f.day_from,'date')}${queryField('day_to','Ngày tạo phiếu đến (UTC+7)',f.day_to,'date')}</div></details></form></section><section class="panel">${queryPager(r,'orders')}<div class="table-wrap"><table><thead><tr><th>PHIẾU / HIỆN TƯỢNG</th><th>THIẾT BỊ</th><th>TRẠNG THÁI PHIẾU</th><th>LỆNH / TRẠNG THÁI LỆNH</th><th>TÌNH TRẠNG THIẾT BỊ</th><th>NGƯỜI / MỐC TIẾP</th></tr></thead><tbody>${r.rows.map(row=>{const a=row.asset,w=row.order,q=row.request;return `<tr><td><span class="code">${esc(q.id)}</span><small>${esc(q.symptom)}</small><small>Tạo phiếu: ${esc(recordTime(q.created_at))}</small></td><td><button class="asset-link" data-repair-request="${esc(q.id)}">${esc(a.name)}</button><small class="raw-code">${esc(assetCode(a))}</small><small>${esc(a.using_department_name)}</small></td><td>${badge(q.status)}</td><td>${esc(w?.id||'Chưa có lệnh')}<small>${w?badge(w.status):''}</small></td><td>${badge(a.sim_state)}</td><td>${esc(row.assignee_label)}<small>${w?.status==='CHO'?esc(w.wait?.reason)+' · '+esc(recordTime(w.wait?.next_at)):''}</small></td></tr>`;}).join('')||queryEmpty(6)}</tbody></table></div></section>`;
  if(S.operational)renderFaultQueue(view,actor).catch(e=>toast(e.message,true));
  $('#orders-filter').onsubmit=e=>{e.preventDefault();RepairList.filters=queryValues(e.target);RepairList.offset=0;ordersPage().catch(e=>toast(e.message,true));};
  $('#orders-clear').onclick=()=>{RepairList.filters={};RepairList.offset=0;ordersPage().catch(e=>toast(e.message,true));};queryBindPager(r,'orders',offset=>{RepairList.offset=offset;ordersPage().catch(e=>toast(e.message,true));},can('registry_export')&&['/api/repair/export',f,'bao-hong-sua-chua']);
  document.querySelectorAll('[data-repair-request]').forEach(n=>n.onclick=()=>{const row=r.rows.find(row=>row.request.id===n.dataset.repairRequest);S.requestId=row.request.id;showAsset(row.asset.id);});bindPageLinks();
}
const detailItem=(label,value)=>`<div class="detail-item"><dt>${esc(label)}</dt><dd>${esc(recordTime(value)??'Chưa có nguồn')}</dd></div>`;
function dataBackupPanel(){return can('backup')?`<section class="panel"><div class="panel-head"><h2>${contextLabel('Sao lưu & khôi phục','Sao lưu & khôi phục thử')}</h2></div><div class="panel-body"><p class="mini-info">Sao lưu nhất quán SQLite, kiểm tra hash, liên kết và chuỗi nhật ký. Khôi phục bằng lệnh local vào tệp mới; ${contextLabel('giữ trạng thái quyền đã thu hồi.','giữ quyền mô phỏng đã thu hồi.')}</p><div class="actions"><button id="backup" class="btn primary small">Tạo bản sao lưu</button>${S.operational?'<button id="backup-recovery" class="btn secondary small" type="button">Tạo gói khôi phục có loại trừ</button>':''}<a id="backup-download" class="btn secondary small" role="link" aria-disabled="true" aria-describedby="backup-result">Tải thủ công về ổ D…</a><button id="backup-verify" class="btn secondary small" type="button" hidden>Xác minh lại bản vừa tạo</button></div>${S.operational?'<details class="section-gap"><summary>Xác minh bản sao lưu đã lưu</summary><label for="backup-saved-name">Tên tệp ZIP hoặc SQLite trên máy chủ</label> <input id="backup-saved-name" type="text" maxlength="80" spellcheck="false"> <button id="backup-saved-verify" class="btn secondary small" type="button">Xác minh bản đã lưu</button></details>':''}<p id="backup-result" class="source-note" role="status" aria-live="polite">Tạo bản sao lưu và chờ xác minh để bật nút tải.</p><p id="backup-download-status" class="source-note" role="status" aria-live="polite"></p>${S.operational?'<div class="section-gap"><strong>Lịch sao lưu tự động</strong><p id="backup-schedule-status" class="source-note" role="status" aria-live="polite">Chưa kiểm tra lịch máy chủ.</p><button id="backup-schedule-refresh" class="btn secondary small">Kiểm tra trạng thái lịch</button></div>':''}</div></section>`:'';}
function backupScheduleText(r){
  const unknown='Chưa xác minh được trạng thái lịch sao lưu. Kiểm tra lại, không coi đây là sao lưu thành công.';
  if(!r||typeof r.enabled!=='boolean'||!Array.isArray(r.days)||r.schedule_timezone!=='Asia/Ho_Chi_Minh'||!/^(?:[01]\d|2[0-3]):[0-5]\d$/.test(r.schedule_time))return unknown;
  const code=value=>typeof value==='string'&&/^[A-Z][A-Z0-9_]{0,95}$/.test(value)?value:null;
  const day=value=>typeof value==='string'&&/^\d{4}-\d{2}-\d{2}$/.test(value)?value:null;
  if(!r.enabled)return r.error?'Lịch sao lưu chưa hoạt động hoặc chưa đọc được cấu hình. '+(code(r.error)||'Cần kiểm tra máy chủ.'):'Lịch sao lưu tự động chưa được bật.';
  const parts=[`Hằng ngày lúc ${r.schedule_time} giờ Việt Nam. Giữ các bản cũ.`];
  const states={CREATING:'đang tạo trên máy chủ',LOCAL_ONLY:'đã lưu trên máy chủ, chưa đủ điều kiện tải',COMPLETED:'đã kiểm chứng gói trên máy chủ',FAILED:'chưa hoàn tất'};
  const latest=r.days[0];
  if(latest){if(!day(latest.scheduled_date)||!Object.hasOwn(states,latest.state))return unknown;parts.push(`Lượt ${latest.scheduled_date}: ${states[latest.state]}.`);if(latest.error)parts.push('Cần xử lý: '+(code(latest.error)||'Lỗi chưa xác định.')+'.');}
  else parts.push('Chưa có lượt sao lưu theo lịch được ghi nhận.');
  if(latest?.state==='COMPLETED'&&Number.isSafeInteger(latest.recovery_excluded)&&latest.recovery_excluded>0)parts.push('Bản đầy đủ được giữ trên máy chủ. Gói tải về là bản phục hồi, không kèm '+latest.recovery_excluded+' tệp đang cách ly.');
  if(Number.isSafeInteger(r.unavailable_count)&&r.unavailable_count>0)parts.push(r.unavailable_count+' mốc lịch sử không còn gói trên máy chủ.');
  if(day(r.last_success_date))parts.push('Lượt kiểm chứng gần nhất: '+r.last_success_date+'.');
  if(r.error)parts.push('Cảnh báo máy chủ: '+(code(r.error)||'Trạng thái cần kiểm tra.')+'.');
  const pending=r.days.filter(x=>x&&['LOCAL_ONLY','FAILED'].includes(x.state));
  if(pending.length)parts.push(`${pending.length} lượt đang hiển thị chưa đủ điều kiện tải hoặc chưa hoàn tất.`);
  if(Number.isSafeInteger(r.free_bytes)&&Number.isSafeInteger(r.required_free_bytes)&&r.free_bytes<r.required_free_bytes)parts.push('Thiếu dung lượng dự phòng. Lịch dừng an toàn; không tự xóa bản cũ.');
  if(Number.isSafeInteger(r.needs_review_count)&&r.needs_review_count>0)parts.push(`${r.needs_review_count} lượt cũ cần kiểm tra riêng; không coi là đã tải đủ.`);
  if(r.credential_expired===true)parts.push('Có khóa tải về máy đã hết hạn. Cần gia hạn riêng; lịch lưu trên máy chủ vẫn độc lập.');
  else if(r.credential_expiry_warning===true)parts.push('Khóa tải về máy sắp hết hạn. Cần gia hạn riêng để tiếp tục tải.');
  parts.push('Trạng thái này không xác nhận tệp đã được lưu vào D:\\Sao lưu. Máy Windows phải bật, có mạng và đăng nhập để tải bù.');
  return parts.join(' ');
}
async function loadBackupSchedule(){
  const node=$('#backup-schedule-status'),button=$('#backup-schedule-refresh');
  if(!S.operational||!can('backup')||!node||!button||button.disabled)return;
  const view=S.viewSeq,stamp=sessionStamp(),current=()=>view===S.viewSeq&&sessionMatches(stamp)&&can('backup')&&node===$('#backup-schedule-status');
  button.disabled=true;node.textContent='Đang kiểm tra trạng thái lịch máy chủ…';
  try{const r=await api('/api/backup-schedule');if(current())node.textContent=backupScheduleText(r);}
  catch(e){if(current())node.textContent=e.status===403?'Cần quyền sao lưu toàn hệ thống để xem lịch.':'Chưa kiểm tra được lịch máy chủ. Kiểm tra lại; chưa có xác nhận sao lưu mới.';}
  finally{if(current())button.disabled=false;}
}
function backupExportReceipt(r){
  const e=r?.export;
  if(r?.download_block_reason||!e||e.assurance!=='ARCHIVAL_MALWARE_SCREENED_NOT_SAFE_TO_OPEN'||
    !/^[a-f0-9]{64}$/.test(e.sha256)||!Number.isSafeInteger(e.bytes)||e.bytes<=0||
    !Number.isFinite(e.expires_at)||!(new Date(e.expires_at*1000).getTime()>Date.now())||
    typeof r.bundle!=='string'||!/^pilot-[A-Za-z0-9_.-]+\.zip$/.test(r.bundle)||
    e.url!=='/api/backup-file/'+r.bundle)return null;
  return e;
}
function setBackupDownload(receipt=null,bundle=null){
  const link=$('#backup-download');
  link.removeAttribute('href');link.removeAttribute('download');
  link.setAttribute('aria-disabled',String(!receipt));
  if(receipt){link.setAttribute('href',localPath(receipt.url));link.setAttribute('download',bundle);}
  return link;
}
function showBackupResult(node,r,current){
  const status=$('#backup-download-status'),receipt=backupExportReceipt(r),link=setBackupDownload(receipt,r.bundle);
  status.textContent='';
  link.onclick=null;
  const excluded=r.storage?.excluded_files;
  node.textContent='Bản sao lưu trên máy chủ: '+r.file+'. Chưa xác nhận lưu trên máy của anh.';
  if(!receipt){
    node.textContent+=' Chưa có gói đủ điều kiện tải'+(r.download_block_reason?': '+r.download_block_reason+'.':'.');
    const detail=new Map([
      ['STORAGE_SCOPE','Phạm vi lưu trữ của tệp đính kèm không khớp. Cần quản trị viên đối soát.'],
      ['QUARANTINE','Có tệp bị cách ly hoặc bị đánh dấu nhiễm. Cần xử lý tệp, không tải bản này.'],
      ['REVIEW_PENDING','Có tệp chưa hoàn tất kiểm tra. Cần đối chiếu trạng thái tệp.'],
      ['SCAN_PROOF','Có tệp thiếu bằng chứng quét hợp lệ. Cần đối chiếu kết quả quét.']
    ]).get(r.download_block_detail);
    if(detail)node.textContent+=' '+detail;
    return;
  }
  node.innerHTML+=`<br><strong>Chỉ lưu trữ dự phòng.</strong> Gói đã qua kiểm tra tính toàn vẹn và quét mã độc; không chứng minh an toàn khi mở hoặc khôi phục thành công.<br><span class="mono">SHA-256: ${esc(receipt.sha256)}</span><br>Kích thước: ${receipt.bytes} bytes. Liên kết hết hạn: ${esc(recordTime(new Date(receipt.expires_at*1000).toISOString()))}.<br>Chọn “Lưu liên kết thành…” hoặc bật hỏi nơi lưu của trình duyệt, rồi chọn D:\\Sao lưu. Nếu gặp lỗi 423 hoặc liên kết đã hết hạn, chọn “Xác minh lại bản vừa tạo”.`;
  if(Array.isArray(excluded))node.innerHTML+='<br>Gói khôi phục để lại '+excluded.length+' tệp cách ly trên máy chủ. Danh sách nằm trong bản kê.';
  let requested=false;
  link.onclick=event=>{
    if(!current()||!backupExportReceipt(r)){
      event.preventDefault();setBackupDownload();
      if(current())status.textContent='Liên kết đã hết hiệu lực. Chọn “Xác minh lại bản vừa tạo”.';
      return;
    }
    if(requested){event.preventDefault();return;}
    requested=true;status.textContent='Đã yêu cầu trình duyệt tải. Kiểm tra mục Tải xuống; chưa xác nhận tệp đã lưu.';
    setTimeout(()=>{requested=false},2000);
  };
}
function bindDataBackup(){
  const button=$('#backup'),verify=$('#backup-verify'),node=$('#backup-result'),view=S.viewSeq,stamp=sessionStamp();
  if(!button||!verify)return;
  if(S.operational&&$('#backup-schedule-refresh')){$('#backup-schedule-refresh').onclick=()=>loadBackupSchedule();loadBackupSchedule();}
  const current=()=>view===S.viewSeq&&sessionMatches(stamp)&&can('backup');
  const saved=$('#backup-saved-verify'),savedName=$('#backup-saved-name'),recovery=$('#backup-recovery');
  let jobId=null;
  async function run(request=null){
    if(button.disabled||!current())return;
    button.disabled=verify.disabled=true;
    if(saved)saved.disabled=true;
    if(recovery)recovery.disabled=true;
    setBackupDownload().onclick=null;
    $('#backup-download-status').textContent='';
    const creating=!request||request.recovery_only===true;
    node.textContent=creating?'Đang tạo bản sao lưu…':'Đang xác minh lại bản sao lưu…';
    try{
      const r=await createBackup(node,request);
      if(!r||!current())return;
      jobId=typeof r.job_id==='string'&&/^[a-f0-9]{32}$/.test(r.job_id)?r.job_id:null;
      showBackupResult(node,r,current);
      if(creating)toast('Đã tạo sao lưu trên máy chủ');
    }catch(e){
      if(current()){node.textContent=(creating?'Chưa xác nhận sao lưu hoàn tất. ':'Chưa xác minh được bản sao lưu. ')+e.message;toast(e.message,true);}
    }finally{
      if(current()){button.disabled=verify.disabled=false;if(saved)saved.disabled=false;if(recovery)recovery.disabled=false;verify.hidden=!S.operational||!jobId;}
    }
  }
  button.addEventListener('click',()=>run());
  if(recovery)recovery.addEventListener('click',()=>run({recovery_only:true}));
  verify.addEventListener('click',()=>{if(jobId&&!verify.disabled)return run({verify_job_id:jobId});});
  if(saved&&savedName)saved.addEventListener('click',()=>{const name=savedName.value.trim();if(!name){node.textContent='Nhập đúng tên bản sao lưu trên máy chủ.';return;}return run({verify_saved_file:name});});
}
async function dataPage(){const view=S.viewSeq=(S.viewSeq||0)+1;const canImport=S.operational?can('import'):['admin','dispatcher'].includes(S.current.role);if(!canImport&&!can('backup'))throw new Error('Đối soát nguồn hoặc sao lưu cần quyền tương ứng');const r=canImport?await api('/api/reconciliation'):null;if(view!==S.viewSeq)return;if(!r){$('#main').innerHTML=head('Dữ liệu & đối soát',canImport?'Chưa có báo cáo đối soát nguồn Excel.':'Sao lưu theo quyền hiện hành.')+dataBackupPanel();bindDataBackup();return}$('#main').innerHTML=head('Dữ liệu & đối soát','Giữ toàn bộ nguồn, ghi chú và định vị sheet/dòng. Nhập lại cùng bytes không tạo bản sao.')+`<div class="stats"><div class="stat accent"><div class="stat-label">Thiết bị danh mục</div><div class="stat-number">${r.catalog_count.toLocaleString('vi')}</div><div class="stat-note">${Object.entries(r.site_counts||{}).map(([site,count])=>esc(site)+': '+Number(count).toLocaleString('vi')).join(' · ')}</div></div><div class="stat"><div class="stat-label">Sheet nguồn đã đọc</div><div class="stat-number">${r.sheets.length}</div><div class="stat-note">${r.source_rows_preserved.toLocaleString('vi')} dòng nguồn lưu staging</div></div><div class="stat"><div class="stat-label">Trùng mã tài sản</div><div class="stat-number">${Object.keys(r.duplicate_codes).length}</div><div class="stat-note">Không gộp theo tên/Serial</div></div><div class="stat"><div class="stat-label">Dòng nhân sự / FINAL</div><div class="stat-number">${r.source_person_rows??r.source_people_count}${r.final_person_rows==null?'':` <small>/ ${Number(r.final_person_rows)}</small>`}</div><div class="stat-note">Đối chiếu dòng, chưa suy số người mới</div></div></div><div class="grid-two"><div><section class="panel"><div class="panel-head"><h2>Cờ chất lượng dữ liệu</h2></div><div class="panel-body">${Object.entries(r.flag_counts).map(([key,num])=>`<div class="quality-item"><span>${esc(flags[key]||key)}</span><b>${num.toLocaleString('vi')}</b></div>`).join('')}<p class="mini-info section-gap">${esc(r.serial_verification)}</p></div></section><section class="panel"><div class="panel-head"><div><h2>Dòng nhân sự không khớp FINAL</h2><p>Đối chiếu đủ họ tên, chức danh, mã và tên đơn vị. Không tạo tài khoản.</p></div></div><div class="table-wrap"><table><thead><tr><th>DÒNG NGUỒN</th><th>HỌ TÊN NGUỒN</th><th>CHỨC DANH / ĐƠN VỊ</th></tr></thead><tbody>${r.people_not_matching_final.map(p=>`<tr><td>DM_nhan_su!${p.row}</td><td>${esc(p.name)}</td><td>${esc(p.title)}<small>${esc(p.unit_code)} · ${esc(p.unit)}</small></td></tr>`).join('')}</tbody></table></div><div class="panel-body"><p class="mini-info">Giữ từng dòng nguồn để xác minh danh tính và hiệu lực. Tên trùng không là căn cứ gộp người; chức danh không chứng minh thẩm quyền.</p></div></section><section class="panel"><div class="panel-head"><h2>Toàn bộ sheet nguồn</h2></div><div class="table-wrap"><table><thead><tr><th>SHEET</th><th>DÒNG CÓ GIÁ TRỊ LƯU</th><th>Ô CÔNG THỨC</th></tr></thead><tbody>${r.sheets.map(s=>`<tr><td>${esc(s.sheet)}</td><td>${s.nonempty_cached_rows.toLocaleString('vi')}</td><td>${s.formula_cells.toLocaleString('vi')}</td></tr>`).join('')}</tbody></table></div><div class="panel-body"><p class="mini-info">${r.missing_formula_cache_count.toLocaleString('vi')} ô công thức không có giá trị cache; gồm các vùng mẫu trống. Không tự tính hoặc coi ô trống là giá trị được xác minh.</p></div></section></div><div><section class="panel"><div class="panel-head"><h2>Gói nguồn hiện hành</h2></div><div class="panel-body"><strong>${esc(r.file_name)}</strong><p class="source-note">${r.bytes.toLocaleString('vi')} bytes · ${esc(r.batch_id)}</p><p class="mono">SHA-256<br>${esc(r.sha256)}</p><p class="mini-info">${esc(r.master_policy)}</p><div class="actions"><button id="download-report" class="btn secondary small">↓ Báo cáo đối soát JSON</button></div></div></section>${can('import')?`<section class="panel"><div class="panel-head"><h2>${contextLabel('Cập nhật dữ liệu trong hệ thống','Cập nhật dữ liệu local')}</h2></div><div class="panel-body"><p class="mini-info">Chọn workbook cùng cấu trúc. Mã nguồn ổn định; xung đột giữ staging. ${contextLabel('Nhập nguồn ghi vào dữ liệu vận hành; lịch sử sửa chữa được giữ riêng.','Dữ liệu sửa chữa và trạng thái mô phỏng được giữ riêng.')}</p><input class="file-input" type="file" id="import-file" accept=".xlsx" aria-label="Chọn workbook cập nhật"><div class="actions"><button id="import-new" class="btn primary small">Nhập tệp đã chọn</button><button id="reimport" class="btn secondary small">Nhập lại nguồn hiện có</button></div><p id="import-result" class="source-note"></p></div></section>`:''}${dataBackupPanel()}<section class="panel"><div class="panel-head"><h2>${contextLabel('Phạm vi dữ liệu','Phạm vi bản thử')}</h2></div><div class="panel-body"><p class="mini-info">Hồ sơ thiết bị, báo hỏng, sửa chữa và kiểm soát trả máy.<br><br>${contextLabel('Nhập dữ liệu không tự phê duyệt chính sách, xác minh danh tính chuyên môn hoặc cho phép sử dụng thiết bị.','Khoa triển khai thật, người duyệt thật, checklist kỹ thuật theo nhóm máy và ma trận quyền còn chờ quyết định. Chưa publish hoặc cấp quyền cho người thật.')}</p></div></section></div></div>`;$('#download-report').addEventListener('click',()=>saveBlob(new Blob([JSON.stringify(r,null,2)],{type:'application/json'}),'doi-soat-pilot.json'));if($('#reimport'))$('#reimport').addEventListener('click',()=>runImport({use_current_source:true}));if($('#import-new'))$('#import-new').addEventListener('click',async()=>{const file=$('#import-file').files[0];if(!file){toast('Chọn một tệp .xlsx trước khi nhập',true);return}if(file.size>8*1024*1024){toast('Tệp tối đa 8 MiB',true);return}const reader=new FileReader();reader.onload=()=>runImport({file_name:file.name,base64:String(reader.result).split(',')[1]});reader.readAsDataURL(file)});bindDataBackup()}
async function runImport(body){const b=$('#import-new');if(b)b.disabled=true;try{const r=await api('/api/import',body);toast(r.duplicate_import?'Nguồn đã nhập: 0 thiết bị mới, không nhân bản.':`Đã nhập ${r.new_assets} mới, ${r.updated_assets} cập nhật; ${r.exceptions.length} ngoại lệ staging.`);await dataPage()}catch(e){toast(e.message,true)}finally{if(b)b.disabled=false}}
const AuditList={filters:{},offset:0,actor:null};
async function auditPage(){
  const view=S.viewSeq=(S.viewSeq||0)+1,actor=S.current?.id;if(!can('audit'))throw new Error('Nhật ký toàn bộ cần quyền kiểm tra nhật ký hợp lệ');
  if(AuditList.actor!==actor){AuditList.actor=actor;AuditList.filters={};AuditList.offset=0;}
  const f=AuditList.filters,r=await queryLoad('audit',()=>api('/api/audit?'+new URLSearchParams({...f,limit:50,offset:AuditList.offset})));if(view!==S.viewSeq||actor!==S.current?.id)return;
  if(AuditList.offset&&AuditList.offset>=r.total){AuditList.offset=0;return auditPage();}
  const options=r.filter_options||{actors:[],actions:[]};
  $('#main').innerHTML=head('Nhật ký thao tác','Ngày lọc là ngày ghi nhật ký theo UTC+7. Kiểm chuỗi bao gồm toàn bộ sự kiện, độc lập kết quả lọc.')+`<section class="panel panel-body"><form id="audit-filter" class="query-filters">${queryField('q','Tìm hồ sơ, tài khoản hoặc thao tác',f.q)}${querySelect('actor_id','Tài khoản thao tác',options.actors,f.actor_id)}${querySelect('action','Thao tác',options.actions,f.action)}<div class="actions"><button class="btn secondary">Lọc</button><button type="button" id="audit-clear" class="btn secondary">Xóa lọc</button></div><details class="query-advanced"><summary>Lọc ngày ghi nhật ký</summary><div>${queryField('day_from','Từ ngày (UTC+7)',f.day_from,'date')}${queryField('day_to','Đến ngày (UTC+7)',f.day_to,'date')}</div></details></form></section><section class="panel"><div class="panel-head"><h2>Toàn chuỗi: ${r.verification.events.toLocaleString('vi')} sự kiện · ${r.verification.valid?'hợp lệ':'cần kiểm tra'}</h2></div>${queryPager({...r,rows:r.events},'audit')}<div class="table-wrap"><table><thead><tr><th>THỜI ĐIỂM GHI</th><th>TÀI KHOẢN THAO TÁC</th><th>THAO TÁC</th><th>HỒ SƠ</th></tr></thead><tbody>${r.events.map(e=>`<tr><td>${esc(recordTime(e.at))}</td><td>${esc(options.actors.find(a=>a.id===e.actor_id)?.label||actorName(e.actor_id))}</td><td>${esc(e.action)}</td><td class="code">${esc(e.entity_id)}</td></tr>`).join('')||queryEmpty(4)}</tbody></table></div></section>`;
  $('#audit-filter').onsubmit=e=>{e.preventDefault();AuditList.filters=queryValues(e.target);AuditList.offset=0;auditPage().catch(e=>toast(e.message,true));};$('#audit-clear').onclick=()=>{AuditList.filters={};AuditList.offset=0;auditPage().catch(e=>toast(e.message,true));};queryBindPager({...r,rows:r.events},'audit',offset=>{AuditList.offset=offset;auditPage().catch(e=>toast(e.message,true));},['/api/audit/export',f,'nhat-ky-thao-tac']);
}
const field=(name,label,type='textarea',help='')=>`<label class="field">${esc(label)}${type==='datetime-local'?' (UTC+7)':''}${type==='textarea'?`<textarea name="${name}" required></textarea>`:`<input name="${name}" type="${type}" ${type==='datetime-local'?'step="1"':''} required>`}${help?`<small>${esc(help)}</small>`:''}</label>`;
const select=(name,label,options)=>`<label class="field">${esc(label)}<select name="${name}" required><option value="">Chọn…</option>${options.map(([v,l])=>`<option value="${esc(v)}">${esc(l)}</option>`).join('')}</select></label>`;
const checkbox=(name,label)=>`<label class="check-field"><input name="${name}" type="checkbox"> ${esc(label)}</label>`;
const pendingDownloads=new Set();
function cancelDownloads(){for(const controller of pendingDownloads)controller.abort()}
if(typeof window!=='undefined')window.addEventListener('pagehide',cancelDownloads);
// ZIP creation includes source checks before headers; this task budget is separate from JSON reads.
async function download(path,name,{deadline=120000,signal=null}={}){
  const stamp=sessionStamp(),view=S.viewSeq,controller=new AbortController();let timer,timedOut=false;
  const current=()=>sessionMatches(stamp)&&view===S.viewSeq;
  const cancelled=()=>Object.assign(new Error(timedOut?'Tải tệp quá thời gian chờ. Có thể thử lại khi máy chủ sẵn sàng.':'Đã hủy tải tệp.'),{code:timedOut?'DOWNLOAD_TIMEOUT':'DOWNLOAD_CANCELLED'});
  const abort=()=>controller.abort();
  pendingDownloads.add(controller);signal?.addEventListener('abort',abort,{once:true});if(signal?.aborted)abort();
  const stopped=new Promise((_,reject)=>{controller.signal.addEventListener('abort',()=>reject(cancelled()),{once:true});if(controller.signal.aborted)reject(cancelled())});
  timer=setTimeout(()=>{timedOut=true;abort()},deadline);
  try{
    return await Promise.race([stopped,(async()=>{
    let r;
    for(let attempt=0;attempt<3;attempt++){
      if(!current())throw staleResponse();if(controller.signal.aborted)throw cancelled();
      r=await fetch(localPath(path),{cache:'no-store',credentials:'same-origin',signal:controller.signal});
      if(!current())throw staleResponse();if(controller.signal.aborted)throw cancelled();
      const retry=r.headers?.get('Retry-After');
      if(r.status!==429||attempt===2||! /^[1-5]$/.test(retry||''))break;
      await r.body?.cancel();
      toast('Máy chủ đang xử lý tệp khác; đang chờ để thử lại.');
      await new Promise(resolve=>{const done=()=>{clearTimeout(wait);controller.signal.removeEventListener('abort',done);resolve()};const wait=setTimeout(done,Number(retry)*1000);controller.signal.addEventListener('abort',done,{once:true});if(controller.signal.aborted)done()});
    }
    if(!r.ok){if(r.status===401&&S.operational&&S.current)sessionExpired();const e=await r.json();throw new Error(e.error)}
    const blob=await r.blob();
    if(!current())throw staleResponse();if(controller.signal.aborted)throw cancelled();
    saveBlob(blob,name);toast(contextLabel('Đã xuất hồ sơ trong phạm vi quyền','Đã xuất hồ sơ mô phỏng'));
    return true;
    })()]);
  }catch(e){if(current()&&(timedOut||!controller.signal.aborted))toast(e.message,true);return false}
  finally{clearTimeout(timer);controller.abort();pendingDownloads.delete(controller);signal?.removeEventListener('abort',abort)}
}
function bindDownload(button,path,name,options={}){
  if(!button)return;
  const label=button.textContent,status=document.createElement('span'),cancel=document.createElement('button');
  status.className='mini-info';status.setAttribute('role','status');status.setAttribute('aria-live','polite');
  cancel.type='button';cancel.className='btn secondary small';cancel.textContent='Hủy tải';cancel.hidden=true;
  button.after(cancel,status);
  button.onclick=async()=>{
    if(button.disabled)return;
    const controller=new AbortController(),stamp=sessionStamp();button.disabled=true;button.setAttribute('aria-busy','true');button.textContent='Đang chuẩn bị tệp…';
    status.textContent='Đang kiểm tra nguồn và chuẩn bị tệp. Anh vẫn có thể dùng các phần khác.';cancel.hidden=false;
    cancel.onclick=()=>controller.abort();
    try{const saved=await download(typeof path==='function'?path():path,name,{...options,signal:controller.signal});if(button.isConnected&&sessionMatches(stamp))status.textContent=saved?(options.empty?'Đã tải tệp chỉ có tiêu đề vì bộ lọc không có dữ liệu.':'Đã tải tệp.'):controller.signal.aborted?'Đã hủy tải.':'Chưa tải được tệp. Có thể thử lại.'}
    finally{button.disabled=false;button.removeAttribute('aria-busy');button.textContent=label;cancel.hidden=true;cancel.onclick=null}
  };
}
function saveBlob(blob,name){const url=URL.createObjectURL(blob),a=document.createElement('a');a.href=url;a.download=name;document.body.append(a);a.click();a.remove();setTimeout(()=>URL.revokeObjectURL(url),5000)}
$('#actor').addEventListener('change',async e=>{const select=e.target;if(!select.value)return;cancelDownloads();const actor_id=select.value,assetId=S.assetId,bookId=S.bookId;select.disabled=true;S.viewSeq=(S.viewSeq||0)+1;S.current=null;S.permissions=[];S.detail=null;S.registryId=null;if(typeof R!=='undefined'){R.detail=null;R.offset=0;}if(typeof L!=='undefined')L.offset=0;if(typeof B!=='undefined'){B.detail=null;B.dialog=null;const bookDialogNode=document.querySelector('#book-dialog');if(bookDialogNode){bookDialogNode.close();bookDialogNode.innerHTML='';}}$('#main').innerHTML='<div class="empty mini">Đang chuyển vai trò mô phỏng…</div>';try{const b=await api('/api/session',{actor_id});acceptSession(b);document.querySelector('[data-page=maintenance]').hidden=!b.maintenance_enabled;refreshMaintenanceReminders();if(bookId)await showLogbook(bookId);else if(assetId)await showAsset(assetId);else await render()}catch(error){$('#main').innerHTML='<div class="empty mini">'+esc(error.message)+'</div>';toast(error.message,true)}finally{select.disabled=false}});
document.querySelectorAll('.nav').forEach(b=>b.addEventListener('click',()=>go(b.dataset.page)));
$('.workspace-skip')?.addEventListener('click',event=>{event.preventDefault();const main=$('#main');main.focus({preventScroll:true});main.scrollIntoView({block:'start'})});
let qrStream=null,qrTimer=null,qrRun=0;
function qrDeviceId(value){
  const u=new URL(value);
  const prefix=APP_MOUNT+'/so-ly-lich/';
  if(u.origin!==location.origin||u.username||u.password||u.search||u.hash||!u.pathname.startsWith(prefix))throw new Error('QR cần là đường dẫn hồ sơ thiết bị trên website này.');
  const id=decodeURIComponent(u.pathname.slice(prefix.length));
  if(!/^[A-Za-z0-9_-]{1,200}$/.test(id))throw new Error('QR không có định danh thiết bị hợp lệ.');
  return id;
}
function closeQrScanner(){
  qrRun++;clearTimeout(qrTimer);qrTimer=null;
  qrStream?.getTracks().forEach(track=>track.stop());qrStream=null;
  const dialog=document.getElementById?.('qr-dialog');
  if(dialog){dialog.querySelector('video').srcObject=null;if(dialog.open)dialog.close();dialog.remove();}
}
async function openQrScanner(){
  if(!S.current)return;
  closeQrScanner();
  const run=qrRun,actor=S.current.id;
  const dialog=document.createElement('dialog');dialog.id='qr-dialog';dialog.className='qr-dialog';
  dialog.innerHTML='<h2>Quét QR thiết bị</h2><p>Đưa một QR vào khung hình. Hồ sơ và các tác vụ được kiểm tra theo quyền của tài khoản.</p><video autoplay muted playsinline aria-label="Camera quét QR"></video><p id="qr-status" role="status">Đang mở camera…</p><form><label for="qr-link">Hoặc dán đường dẫn từ QR</label><input id="qr-link" type="url" required placeholder="https://…/so-ly-lich/…" autocomplete="off"><div class="actions"><button class="btn primary" type="submit">Mở hồ sơ</button><button class="btn secondary" type="button" id="qr-close">Đóng</button></div></form>';
  document.body.append(dialog);dialog.showModal();
  const status=dialog.querySelector('#qr-status'),video=dialog.querySelector('video');
  const active=()=>run===qrRun&&dialog.open&&actor===S.current?.id&&!document.hidden;
  const stop=()=>{if(run===qrRun)closeQrScanner();};
  const open=value=>{
    if(!active()){stop();return false;}
    try{const id=qrDeviceId(value);closeQrScanner();showLogbook(id);return true;}
    catch(e){status.textContent=e.message;return false;}
  };
  dialog.querySelector('#qr-close').onclick=closeQrScanner;
  dialog.addEventListener('cancel',event=>{event.preventDefault();closeQrScanner();});
  dialog.querySelector('form').onsubmit=event=>{event.preventDefault();open(dialog.querySelector('input').value.trim());};
  try{
    // ponytail: native decoder; use the phone camera's QR link when unsupported.
    if(!window.BarcodeDetector||!navigator.mediaDevices?.getUserMedia||!(await BarcodeDetector.getSupportedFormats()).includes('qr_code')){
      status.textContent='Trình duyệt chưa hỗ trợ quét trong web. Dùng Camera của điện thoại quét QR rồi mở liên kết, hoặc dán liên kết bên dưới.';video.hidden=true;return;
    }
    if(!active())return;
    const detector=new BarcodeDetector({formats:['qr_code']});
    const stream=await navigator.mediaDevices.getUserMedia({video:{facingMode:{ideal:'environment'}},audio:false});
    if(!active()){stream.getTracks().forEach(track=>track.stop());return;}
    qrStream=stream;video.srcObject=stream;await video.play();
    if(!active()){stop();return;}
    status.textContent='Đưa một QR thiết bị vào khung hình.';
    const detect=async()=>{
      if(!active()){stop();return;}
      try{
        const codes=await detector.detect(video);
        if(!active()){stop();return;}
        if(codes.length===1&&open(codes[0].rawValue))return;
        if(codes.length>1)status.textContent='Có nhiều QR trong khung hình. Chỉ giữ QR của một thiết bị.';
      }catch(e){status.textContent='Chưa đọc được QR. Giữ camera ổn định hoặc dán liên kết bên dưới.';}
      if(active())qrTimer=setTimeout(detect,250);
    };
    detect();
  }catch(e){
    if(!active())return;
    qrStream?.getTracks().forEach(track=>track.stop());qrStream=null;video.srcObject=null;video.hidden=true;
    status.textContent='Không mở được camera. Kiểm tra quyền camera của trình duyệt, hoặc dùng Camera điện thoại quét QR rồi mở liên kết.';
  }
}
window.addEventListener('pagehide',closeQrScanner);
document.addEventListener?.('visibilitychange',()=>{if(document.hidden)closeQrScanner();});
function bindWorkspaceMenu(){
  const button=document.querySelector('#workspace-menu-toggle'),nav=document.querySelector('#workspace-nav');
  if(!button||!nav)return;
  const close=()=>{button.setAttribute('aria-expanded','false');nav.classList.remove('is-open');};
  button.addEventListener('click',()=>{const open=button.getAttribute('aria-expanded')!=='true';button.setAttribute('aria-expanded',String(open));nav.classList.toggle('is-open',open);});
  nav.addEventListener('click',event=>{if(event.target.closest('.nav:not(:disabled)')){close();if(button.getClientRects().length)document.querySelector('#main').focus({preventScroll:true});}});
  document.addEventListener?.('keydown',event=>{if(event.key==='Escape'&&button.getAttribute('aria-expanded')==='true'){close();button.focus();}});
}
function startApp(){
if(S.appStarted)return;S.appStarted=true;
bindWorkspaceMenu();
boot().catch(e=>toast(e.message,true));
}
if(document.readyState==='loading')document.addEventListener('DOMContentLoaded',startApp,{once:true});else startApp();
