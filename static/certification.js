'use strict';
const C={filters:{q:'',label:'',inspection_group:'all'},offset:0,detail:null,detailSeq:0,drafts:new Map(),actor:null};
const certDialog=document.createElement('dialog');certDialog.id='cert-dialog';certDialog.className='cert-window workspace-window';certDialog.setAttribute('aria-labelledby','cert-form-title');document.body.append(certDialog);
const certDetailDialog=document.createElement('dialog');certDetailDialog.id='cert-detail-dialog';certDetailDialog.className='cert-window workspace-window';certDetailDialog.setAttribute('aria-labelledby','cert-detail-title');document.body.append(certDetailDialog);
function certCloseDetail(){C.detailSeq++;certDetailDialog.close();}
certDetailDialog.addEventListener('cancel',()=>{C.detailSeq++;});
certDetailDialog.addEventListener('close',()=>{
  if(!certDialog.open)C.dialog=null;
  if(S.page!=='certification'||!C.detail)return;
  history.replaceState({},'',localPath('/kiem-dinh/'));
  [...document.querySelectorAll('[data-cert-device]')].find(n=>n.dataset.certDevice===C.detail.device_id)?.focus({preventScroll:true});
});
const certGroups={radiation:'1. Kiểm định & kiểm xạ bức xạ',medical:'2. Kiểm định về an toàn và tính năng kỹ thuật thiết bị y tế',measuring:'3. Kiểm định phương tiện đo',safety:'4. Kiểm định kỹ thuật an toàn lao động'};
function inspectionGroupsAvailable(){return !S.operational||S.inspection_groups_enabled!==false;}
function inspectionObjectsAvailable(){return !S.operational||S.inspection_objects_enabled===true;}
function inspectionCreateButton(group='all'){
 if(!inspectionGroupsAvailable())return '';
 const device=can('cert_write')||can('cert_manage')&&can('asset_edit'),object=can('cert_manage')&&inspectionObjectsAvailable()&&group!=='medical';
 return !C.filters.as_of&&(device||object)?`<button type="button" class="btn primary" data-inspection-create="${esc(group)}" aria-label="Tạo mới${certGroups[group]?' · '+esc(certGroups[group]):''}">＋ Tạo mới</button>`:'';
}
function inspectionGroupIcon(group){
 const paths={
  radiation:'<circle cx="12" cy="12" r="2"/><path d="M10 8 7 3a10 10 0 0 1 10 0l-3 5M16.5 11.5l5.5.1a10 10 0 0 1-5 8.7l-2.7-4.8M9.7 15.5 7 20.3A10 10 0 0 1 2 11.6l5.5-.1"/>',
  medical:'<path d="m12 3 8 3v6c0 5-8 9-8 9s-8-4-8-9V6l8-3Z"/><path d="M6.5 12h3l1.5-3 2 6 1.5-3h3"/>',
  measuring:'<path d="M4 17a9 9 0 1 1 16 0M12 13l4-5M7 17h10M5 10l2 1M12 4v2M19 10l-2 1"/><circle cx="12" cy="13" r="1"/>',
  safety:'<path d="M4 16v-2a8 8 0 0 1 16 0v2M3 16h18v4H3zM9 6v5M15 6v5M7 20v1M17 20v1"/>'
 };
 return `<span class="inspection-symbol" aria-hidden="true"><svg viewBox="0 0 24 24" width="24" height="24" focusable="false">${paths[group]||''}</svg></span>`;
}
function inspectionNavigation(active,counts={}){
 const shortNames={radiation:'1. Bức xạ',medical:'2. An toàn và tính năng TBYT',measuring:'3. Phương tiện đo',safety:'4. An toàn lao động'};
 if(certGroups[active])return `<nav class="inspection-group-tabs" aria-label="Bốn nhóm kiểm định">${Object.entries(shortNames).map(([g,name])=>`<button data-inspection-group="${g}" aria-label="${esc(certGroups[g])}" ${g===active?'aria-current="page"':''}>${esc(name)}</button>`).join('')}${active==='radiation'&&inspectionObjectsAvailable()?'<button data-inspection-survey>Kiểm xạ bức xạ</button>':inspectionObjectsAvailable()&&['measuring','safety'].includes(active)?`<button data-inspection-instruments="${active}">Dụng cụ / hạng mục ngoài TBYT</button>`:''}</nav>`;
 const descriptions={radiation:'Kiểm định từng máy và kiểm xạ phòng / khu vực liên kết.',medical:'Hồ sơ an toàn và tính năng kỹ thuật của thiết bị y tế.',measuring:'Phương tiện đo trong danh mục TBYT và dụng cụ theo dõi riêng.',safety:'Nồi hấp, máy oxy cao áp, thiết bị áp lực, bình khí và đường ống khí y tế theo phạm vi áp dụng.'};
 return `<section class="inspection-groups" aria-label="Bốn nhóm kiểm định">${Object.entries(certGroups).map(([g,label])=>`<article class="panel inspection-group-card ${g===active?'inspection-active':''}" data-inspection-kind="${g}"><div class="panel-body"><div class="inspection-card-top">${inspectionGroupIcon(g)}<span class="inspection-count"><strong>${esc(counts[g]??'—')}</strong><span>thiết bị</span></span></div><h2>${esc(label)}</h2><p class="inspection-card-description">${esc(descriptions[g])}</p><div class="actions">${inspectionCreateButton(g)}<button data-inspection-group="${g}" ${g===active?'aria-current="page"':''}>${g==='radiation'?'Kiểm định thiết bị bức xạ':'Hồ sơ thiết bị'}</button>${g==='radiation'&&inspectionObjectsAvailable()?'<button data-inspection-survey>Kiểm xạ bức xạ</button>':inspectionObjectsAvailable()&&['measuring','safety'].includes(g)?`<button data-inspection-instruments="${g}">Dụng cụ / hạng mục ngoài TBYT</button>`:''}</div></div></article>`).join('')}</section>`;
}
function inspectionOpenGroup(group){
 C.workspace=null;C.filters={q:'',label:'',inspection_group:group};C.offset=0;
 history.replaceState({},'',localPath('/kiem-dinh/'));
 return group==='radiation'&&inspectionObjectsAvailable()?radiationWorkspace():certificationPage();
}
function bindInspectionNavigation(){
 document.querySelectorAll('[data-inspection-create]').forEach(b=>b.onclick=()=>inspectionCreateMenu(b.dataset.inspectionCreate,b));
 document.querySelectorAll('[data-inspection-group]').forEach(b=>b.onclick=()=>inspectionOpenGroup(b.dataset.inspectionGroup).catch(e=>toast(e.message,true)));
 document.querySelectorAll('[data-inspection-instruments]').forEach(b=>b.onclick=()=>inspectionObjectsPage('INSTRUMENT','',false,b.dataset.inspectionInstruments).catch(e=>toast(e.message,true)));
 document.querySelectorAll('[data-inspection-survey]').forEach(b=>b.onclick=()=>radiationWorkspace('rooms').catch(e=>toast(e.message,true)));
}

const certNames={failed:'Không đạt / chờ xác minh',expired:'Quá hạn',missing:'Thiếu hồ sơ / Cần đối soát',file_recheck:'Đã lưu chứng nhận · Chờ quét lại tệp',unknown:'Chưa xác định diện kiểm định',today:'Đến hạn hôm nay',soon:'Sắp hết hạn',valid:'Còn hạn',unmonitored:'Không theo dõi kiểm định'};
function certDateText(p={}){return [p.issued_on?'Cấp chứng nhận: '+inspectionDay(p.issued_on):null,p.performed_on?'Kiểm định: '+inspectionDay(p.performed_on):null].filter(Boolean).join(' · ')||'Chưa ghi ngày';}
function certExpiryText(status){
 const expiry=status.recorded_expiry||status.nearest_expiry;
 if(expiry)return inspectionDay(expiry);
 return {unknown:'Chưa xác định',unmonitored:'Không áp dụng'}[status.label]||'Chưa đủ hồ sơ';
}
function certScopeText(s){
 const label=!s.current&&!s.pending_failed?'Chưa xác nhận':s.label_text;
 const days=s.days_remaining;
 const remaining=days<0?'quá hạn '+Math.abs(days)+' ngày':days>0?'còn '+days+' ngày':'đến hạn hôm nay';
 if(s.label==='file_recheck')return Number.isInteger(days)?'Theo hồ sơ · '+remaining:'Đã lưu chứng nhận';
 const dated=['valid','soon','today','expired'].includes(s.label)&&Number.isInteger(days);
 return label+(dated&&days!==0?' · '+remaining:'');
}
function certMonitoringText(s){
 const m=s.monitoring,scopes=s.scopes||[];
 if(m?.mode==='NO'&&!scopes.length)return 'Không theo dõi';
 return m?.mode==='YES'&&m.relationship_verified&&m.scopes?.length&&scopes.every(x=>m.scopes.includes(x.scope))?'Có theo dõi':'Chờ xác nhận';
}
function certBadge(s){
 const scopes=s.scopes||[],monitor=certMonitoringText(s);
 const labels=scopes.map(x=>{
  const scope=scopes.length>1?' ('+esc(x.scope)+')':'';
  const color=x.color||(['failed','expired'].includes(x.label)?'red':x.label==='valid'?'teal':'amber');
  const file=x.label==='file_recheck'?`<span class="badge amber">Tệp PDF${scope}: Chờ quét lại</span>`:'';
  return `<span class="badge ${color}">Chứng nhận${scope}: ${esc(certScopeText(x))}</span>${file}`;
 }).join('');
 return `<span class="inspection-labels">${labels||'<span class="badge amber">Chứng nhận: Chưa ghi nhận</span>'}<span class="badge ${monitor==='Chờ xác nhận'?'amber':'teal'}">Diện theo dõi: ${esc(monitor)}</span></span>`;
}
function certLink(s,id,groups=s?.inspection_groups){return s&&(groups?.length||s.has_inspection_history||s.scopes?.length||s.alerts?.some(a=>a.reference_ids?.length))?`<button class="asset-link" data-cert-device="${esc(id)}">${certBadge(s)}</button>`:'';}
function bindCertLinks(inPlace=false){document.querySelectorAll('[data-cert-device]').forEach(n=>n.onclick=()=>inPlace?certificationDetail(n.dataset.certDevice,'').catch(e=>toast(e.message,true)):showCertification(n.dataset.certDevice));}
async function inspectionApprovedPreview(){
 C.workspace={view:'source'};
 const actor=S.current?.id,view=S.viewSeq=(S.viewSeq||0)+1;
 const r=await api('/api/inspection-approved-preview');
 if(view!==S.viewSeq||actor!==S.current?.id)return;
 $('#main').innerHTML=head('Danh mục và nguồn phân nhóm','Tra cứu nguồn của bản Local')+`<section class="panel"><div class="panel-body"><p>Danh mục loại theo các nhóm đã thống nhất. Danh sách lấy theo mã hồ sơ và nguồn đã đối chiếu. Bản sao Local dùng để thử chức năng; xếp nhóm không xác nhận nghĩa vụ, kết quả hay thời hạn kiểm định.</p><button id="approved-back">Quay lại kiểm định</button><h2>Danh mục loại</h2>${Object.entries(certGroups).map(([group,label])=>`<h3>${esc(label)}</h3><p>${Object.entries(r.types).filter(([,value])=>value===group).map(([name])=>esc(name)).join(' · ')}</p>`).join('')}<h3>Kiểm xạ bức xạ · thuộc nhóm 1</h3><p>Quản lý phòng, khu vực và liên kết thiết bị theo hồ sơ thực tế.</p><h2>Thiết bị trong bản thử (${r.devices.length})</h2>${r.devices.map(d=>`<p>${esc(d.asset_code)} · ${esc(d.device_name)} · ${esc(certGroups[d.proposed_group])} · ${esc(d.site)} · Model: ${esc(d.model||'Chưa có')} · Serial: ${esc(d.serial_number||'Chưa có')}</p>`).join('')}<p>Bản xuất ${esc(r.source_exported_at)}; nhãn nguồn ${esc(r.source_scope)} cần làm rõ.</p></div></section>`;
 $('#approved-back').onclick=()=>{C.workspace=null;return certificationPage().catch(e=>toast(e.message,true));};
}
async function certificationPage(){
  const actor=S.current?.id;
  if(C.actor!==actor){C.actor=actor;C.workspace=null;C.detail=null;C.filters={q:'',label:'',inspection_group:'all'};C.offset=0;certDialog.close();certCloseDetail();}
  if(!inspectionGroupsAvailable()){C.workspace=null;C.filters.inspection_group='';}
  const w=C.workspace;
  if(w?.view==='radiation')return radiationWorkspace(w.panel);
  if(w?.view==='objects')return inspectionObjectsPage(w.kind,w.objectId,w.returnToRadiation,w.group);
  if(w?.view==='source')return inspectionApprovedPreview();
  return certificationList();
}
async function certificationList(){
  C.workspace=null;
  const actor=S.current?.id,view=S.viewSeq=(S.viewSeq||0)+1;
  const f=C.filters;let r;
  try{r=await queryLoad('cert',()=>api('/api/certification/devices?'+new URLSearchParams({...f,limit:50,offset:C.offset})));}
  catch(e){if(e.status===409&&String(e.message).includes('Chưa cấu hình nhóm kiểm định')&&view===S.viewSeq&&actor===S.current?.id){const b=document.createElement('button');b.className='btn secondary';b.textContent='Tra cứu toàn bộ hồ sơ cũ';b.onclick=()=>{C.filters={q:'',label:''};C.offset=0;certificationPage().catch(err=>toast(err.message,true));};$('#main').append(b);return;}throw e;}
  if(view!==S.viewSeq||actor!==S.current?.id)return;
  if(C.offset&&C.offset>=r.total){C.offset=0;return certificationPage();}C.response=r;C.today=r.today;
  $('#main').innerHTML=head(inspectionGroupsAvailable()?(certGroups[f.inspection_group]||'Kiểm định · 4 nhóm'):'Kiểm định',inspectionDay(r.today)+' · '+r.timezone+(r.as_of?' · Lịch sử tại '+recordTime(r.as_of)+' · chỉ xem':''),r.historical_read_only?'':inspectionCreateButton(f.inspection_group))+`<form id="inspection-quick-search" class="inspection-quick-search"><label class="field">Tìm thiết bị theo tên, mã, model hoặc serial<input name="q" type="search" value="${esc(f.q||'')}" placeholder="Nhập tên hoặc mã thiết bị…" autocomplete="off"></label><button class="btn primary" type="submit">Tìm thiết bị</button></form>`+(inspectionGroupsAvailable()?inspectionNavigation(f.inspection_group,r.group_counts):'')+`<details class="inspection-guidance"><summary>Hướng dẫn đọc hồ sơ và trạng thái</summary><p class="mini-info">Chứng nhận do đơn vị kiểm định cấp. Khoa lọc theo hồ sơ hiện tại; nhãn và ngày chứng nhận theo thời điểm đang xem. Chưa xác định diện kiểm định không đồng nghĩa thiếu hồ sơ; không tự kết luận đã kiểm định hoặc không cần kiểm định. Hồ sơ kiểm định máy, kiểm xạ và dụng cụ có chứng chỉ, thời hạn, quyền truy cập và lịch sử riêng.</p></details><div class="inspection-stats" aria-label="Lọc theo trạng thái">${Object.entries(r.counts).map(([k,n])=>`<button class="inspection-status ${f.label===k?'selected':''}" data-cert-filter="${k}" aria-pressed="${f.label===k}"><span>${esc(certNames[k])}</span><strong>${n}</strong></button>`).join('')}</div><section class="panel"><div class="panel-body"><details class="inspection-filter-panel" ${[f.department_id,f.expiry_from,f.expiry_to,f.as_of].some(Boolean)?'open':''}><summary>Bộ lọc chi tiết: nhóm, khoa, hạn và lịch sử</summary><form id="cert-filter" class="query-filters">${queryField('q','Tìm mã/tên/model/serial',f.q).replace('name="q"','name="q" id="cert-query"')}${querySelect('inspection_group','Nhóm kiểm định',inspectionGroupsAvailable()?[{id:'all',name:'Các nhóm đã gán'},...Object.entries(certGroups).map(([id,name])=>({id,name}))]:[],f.inspection_group,'Toàn bộ hồ sơ / rà soát dữ liệu cũ')}${querySelect('department_id','Khoa hiện tại (phạm vi)',[{id:'__MISSING__',name:'Chưa liên kết khoa'},...(r.departments||[])],f.department_id)}<div class="actions"><button type="submit" id="cert-refresh" class="btn secondary">Lọc</button><button type="button" id="cert-all" class="btn secondary">Tất cả nhãn</button><button type="button" id="cert-clear" class="btn secondary">Xóa lọc</button></div><details class="query-advanced"><summary>Lọc hạn và xem lịch sử</summary><div>${queryField('expiry_from','Hạn gần nhất từ',f.expiry_from,'date')}${queryField('expiry_to','Hạn gần nhất đến',f.expiry_to,'date')}${queryField('as_of','Thời điểm xem lịch sử (UTC+7)',utc7Input(f.as_of||''),'datetime-local')}</div><p class="mini-info">Hạn gần nhất lấy theo ngày hết hạn trên chứng nhận đã xác nhận. Tình trạng quét tệp PDF hiển thị riêng.</p></details></form></details><p>Nhãn đang lọc: ${esc(certNames[f.label]||'Tất cả nhãn trong phạm vi')}</p>${can('registry_export')?'<button id="cert-export" class="btn secondary">Xuất danh sách (JSON)</button>':''}</div>${queryPager(r,'cert')}<div class="table-wrap inspection-table-wrap"><table class="inspection-table" data-kind="cert"><thead><tr><th>MÃ / TÊN MÁY HIỆN TẠI</th><th>KHOA TẠI THỜI ĐIỂM XEM</th><th>NGÀY TRÊN HỒ SƠ</th><th>HẠN GẦN NHẤT</th><th>NHÃN KIỂM ĐỊNH</th><th>THAO TÁC</th></tr></thead><tbody>${r.rows.map(d=>`<tr><td data-label="Thiết bị"><strong>${esc(d.data.device_name)}</strong><small>Mã: ${esc(d.data.asset_code??'Chưa xác nhận')}</small><small>Model: ${esc(d.data.model||'Chưa có')} · Serial: ${esc(d.data.serial_number||'Chưa có')}</small>${(d.inspection_groups||[]).map(g=>`<small>${esc(certGroups[g]||g)}</small>`).join('')}</td><td data-label="Khoa / đơn vị">${esc(d.using_department_name||'Chưa có tên đơn vị')}</td><td data-label="Ngày trên hồ sơ">${d.scopes.map(x=>esc(x.scope)+': '+esc(certDateText(x.current?.payload))).join('<br>')||'Chưa ghi nhận ngày'}</td><td data-label="Hạn gần nhất">${esc(certExpiryText(d))}</td><td data-label="Trạng thái">${certBadge(d)}</td><td data-label="Thao tác"><button class="btn secondary" data-cert-device="${esc(d.device_id)}">${!r.historical_read_only&&can('cert_write')&&!d.lifecycle?.operational_blocker?'Cập nhật kiểm định':'Xem chứng nhận'}</button></td></tr>`).join('')||queryEmpty(6)}</tbody></table></div></section>`;
  bindInspectionNavigation();
  $('#inspection-quick-search').onsubmit=e=>{e.preventDefault();C.filters={...C.filters,q:new FormData(e.target).get('q').trim()};C.offset=0;certificationPage().catch(error=>toast(error.message,true));};
  if(!S.operational&&S.inspection_trial&&can('cert_manage')){$('#main').insertAdjacentHTML('beforeend','<button id="approved-preview">Danh mục và nguồn phân nhóm</button>');$('#approved-preview').onclick=()=>inspectionApprovedPreview().catch(e=>toast(e.message,true));}

  const refresh=()=>{const values=queryValues($('#cert-filter'));if(values.as_of)values.as_of=utc7ISO(values.as_of);C.filters={...values,label:C.filters.label||''};C.offset=0;certificationPage().catch(e=>toast(e.message,true));};$('#cert-filter').onsubmit=e=>{e.preventDefault();refresh();};$('#cert-all').onclick=()=>{C.filters.label='';refresh();};$('#cert-clear').onclick=()=>{C.filters={q:'',label:'',inspection_group:'all'};C.offset=0;certificationPage().catch(e=>toast(e.message,true));};
  document.querySelectorAll('[data-cert-filter]').forEach(n=>n.onclick=()=>{C.filters.label=n.dataset.certFilter;C.offset=0;certificationPage().catch(e=>toast(e.message,true));});queryBindPager(r,'cert',offset=>{C.offset=offset;certificationPage().catch(e=>toast(e.message,true));},can('registry_export')&&['/api/certification/export',C.filters,'kiem-dinh-kiem-thu']);if($('#cert-export'))$('#cert-export').onclick=()=>download('/api/certification/export?'+new URLSearchParams(C.filters),contextLabel('kiem-dinh.json','kiem-dinh-kiem-thu.json'));bindCertLinks();
  const id=new URLSearchParams(location.search).get('device');if(id)await certificationDetail(id);
}
const inspectionUploadPrefix='cmms-inspection-upload-v1:';
// Only a busy lock; recovery metadata has one source in this tab's sessionStorage.
const inspectionUploadInflight=new Set();
const inspectionCertificateFields=['number','organization','performed_on','issued_on','expires_on','result'];
function inspectionUploadKey(objectId){return inspectionUploadPrefix+JSON.stringify([APP_MOUNT,!!S.operational,!!S.test_fixture,S.current?.id,S.current?.site??'',objectId]);}
function inspectionUploadRecord(value){
  const fields=['version','digest','name','size','basis','source','certificateKey','request_key','revision'];
  const text=(v,max)=>typeof v==='string'&&v.trim().length>0&&v.length<=max;
  if(!value||typeof value!=='object'||Array.isArray(value)||Object.keys(value).length!==fields.length||fields.some(k=>!Object.hasOwn(value,k))||value.version!==1||!(/^[0-9a-f]{64}$/).test(value.digest)||!text(value.name,180)||/[\\/\x00-\x1f\x7f]/.test(value.name)||!Number.isSafeInteger(value.size)||value.size<=0||value.size>8*1024*1024||!text(value.basis,500)||!text(value.source,500)||!Number.isSafeInteger(value.revision)||value.revision<0||typeof value.request_key!=='string'||!(/^[A-Za-z0-9][A-Za-z0-9._:-]{0,119}$/).test(value.request_key)||typeof value.certificateKey!=='string'||value.certificateKey.length>4000)throw new Error('Bản khôi phục tải tệp không hợp lệ. Chưa gửi tệp; đối soát lịch sử hồ sơ trước khi đăng xuất và nhập lại.');
  let certificate;try{certificate=JSON.parse(value.certificateKey);}catch(_){throw new Error('Thông tin chứng chỉ đang khôi phục không hợp lệ; chưa gửi tệp.');}
  if(!certificate||typeof certificate!=='object'||Array.isArray(certificate)||Object.keys(certificate).some(k=>!inspectionCertificateFields.includes(k)||!text(certificate[k],500))||JSON.stringify(certificate)!==value.certificateKey||['performed_on','issued_on','expires_on'].some(k=>certificate[k]&&!(/^\d{4}-\d{2}-\d{2}$/).test(certificate[k]))||certificate.result&&!['PASSED','FAILED','UNKNOWN'].includes(certificate.result))throw new Error('Thông tin chứng chỉ đang khôi phục không hợp lệ; chưa gửi tệp.');
  return value;
}
function inspectionUploadLoad(key){
  let raw;try{raw=sessionStorage.getItem(key);}catch(_){throw new Error('Không đọc được bộ nhớ phiên. Bật bộ nhớ phiên rồi thử lại; tệp chưa được gửi.');}
  if(raw===null)return null;
  let value;try{value=JSON.parse(raw);}catch(_){throw new Error('Bản khôi phục tải tệp bị lỗi. Chưa gửi tệp; đối soát lịch sử hồ sơ trước khi đăng xuất và nhập lại.');}
  return inspectionUploadRecord(value);
}
function inspectionUploadKeep(key,pending){
  inspectionUploadRecord(pending);
  try{sessionStorage.setItem(key,JSON.stringify(pending));}catch(_){throw new Error('Không lưu được mã khôi phục. Bật bộ nhớ phiên hoặc giải phóng dung lượng rồi thử lại; tệp chưa được gửi.');}
}
function inspectionUploadDone(key,pending){
  if(!pending||inspectionUploadLoad(key)?.request_key!==pending.request_key)return;
  try{sessionStorage.removeItem(key);}catch(_){throw new Error('Tệp đã được phản hồi nhưng chưa dọn được mã khôi phục. Bật bộ nhớ phiên rồi gửi lại đúng yêu cầu để kiểm tra.');}
}
function inspectionUploadForget(){
  const owner=[APP_MOUNT,!!S.operational,!!S.test_fixture,S.current?.id];
  const owned=key=>{try{return key.startsWith(inspectionUploadPrefix)&&JSON.stringify(JSON.parse(key.slice(inspectionUploadPrefix.length)).slice(0,4))===JSON.stringify(owner);}catch(_){return false;}};
  for(let i=sessionStorage.length-1;i>=0;i--){const key=sessionStorage.key(i);if(owned(key))sessionStorage.removeItem(key);}
}
function inspectionFold(value){return String(value??'').toLocaleLowerCase('vi').normalize('NFD').replace(/[\u0300-\u036f]/g,'').replaceAll('đ','d');}
function inspectionDay(value){return /^\d{4}-\d{2}-\d{2}$/.test(value||'')?value.split('-').reverse().join('/'):(value||'Chưa ghi nhận');}
function inspectionCanRefresh(form){return [...document.querySelectorAll('dialog[open]')].every(dialog=>dialog.contains(form));}
function inspectionBindWrite(form,key,build,send,complete,current){
  if(!form)return;
  const saved=workDraftOpen('inspection-object',key),status=form.querySelector('[role=alert]'),button=form.querySelector('[type=submit]');
  for(const [name,value] of Object.entries(saved.values)){const input=form.elements.namedItem(name);if(input&&input.type!=='file')input.value=value??'';}
  const capture=()=>Object.fromEntries(new FormData(form));
  form.oninput=()=>{if(!form.inspectionBusy&&!saved.pending){saved.values=capture();workDraftKeep(saved);}};
  form.onchange=form.oninput;workDraftLock(form,saved);if(saved.pending&&status)status.textContent=workDraftNotice(saved);
  form.onsubmit=async e=>{
    e.preventDefault();if(form.inspectionBusy||!current())return;
    let attempt;form.inspectionBusy=true;button.disabled=true;
    try{
      const body=saved.pending||{...build(),request_key:crypto.randomUUID(),simulation_ack:true};
      if(!saved.pending)saved.values=capture();
      attempt=workDraftAttempt(saved,body);workDraftLock(form,saved,true);
      const result=await send(attempt.body);workDraftDone(saved);if(!current())return;
      if(!inspectionCanRefresh(form)){toast('Đã lưu thao tác trước. Làm mới hồ sơ sau khi đóng cửa sổ đang nhập.');return;}if(typeof workspaceCloseAll==='function')workspaceCloseAll();await complete(result);
    }catch(error){
      if(!current())return;if(attempt)workDraftFailed(saved,error,attempt.wasUncertain);
      if(status)status.textContent=error.message+' '+workDraftNotice(saved);
    }finally{form.inspectionBusy=false;button.disabled=false;workDraftLock(form,saved);}
  };
}
function inspectionObjectEvent(event,events=[]){
  const ref=event.reference,stamp=typeof recordTime==='function'?recordTime(event.at):event.at||'';
  const kind=event.kind==='DEVICE'?'Liên kết thiết bị':'Chứng chỉ / biên bản';
  if(ref.access)return `<article class="inspection-event"><h3>${kind}</h3><p>Không có quyền xem nội dung liên kết này.</p><small>${esc(stamp)}</small></article>`;
  const certificate=ref.certificate||{},device=event.device,lifecycle=event.lifecycle;
  const status=lifecycle?.status==='ENDED'?'Đã kết thúc liên kết':lifecycle?.status==='REPLACED'?'Đã được thay thế':lifecycle?.status==='ACTIVE'?(event.kind==='DEVICE'?'Liên kết đang theo dõi':'Bản đang theo dõi'):'';
  const relatedLabel=id=>{const linked=events.find(item=>item.id===id);return linked&&linked.reference?.access!=='DENIED'?[linked.reference.certificate?.number,linked.file_name].filter(Boolean).join(' · ')||id:id;};
  const lifecycleInfo=lifecycle?`${status?`<p class="mini-info"><strong>${esc(status)}</strong></p>`:''}${lifecycle.reason?`<p>Lý do: ${esc(lifecycle.reason)}</p><p class="mini-info">${lifecycle.ended_on?'Ngày kết thúc: '+esc(inspectionDay(lifecycle.ended_on))+' · ':''}${esc(lifecycle.actor_name||'')} · ${esc(typeof recordTime==='function'?recordTime(lifecycle.at):lifecycle.at||'')}</p>`:''}${lifecycle.replacement_event_id?`<p class="mini-info">Thay bằng hồ sơ: ${esc(relatedLabel(lifecycle.replacement_event_id))}</p>`:''}${lifecycle.replaces_event_id?`<p class="mini-info">Thay thế hồ sơ: ${esc(relatedLabel(lifecycle.replaces_event_id))}</p>`:''}`:'';
  const filePath=`/api/${ref.object_owned?'inspection-objects':'registry'}/file/${encodeURIComponent(ref.version_id)}`;
  return `<article class="inspection-event"><div class="inspection-event-head"><h3>${kind}</h3><small>${esc(stamp)}</small></div>${lifecycleInfo}${event.kind==='DEVICE'?`<button class="asset-link" data-cert-device="${esc(ref.related_device_id)}">${device?esc(device.name)+' · '+esc(device.code||'Chưa có mã'):'Hồ sơ kiểm định máy liên quan'}</button>`:`<dl class="detail-grid">${detailItem('Số chứng chỉ',certificate.number)}${detailItem('Đơn vị thực hiện',certificate.organization)}${detailItem('Ngày thực hiện',inspectionDay(certificate.performed_on))}${detailItem('Ngày cấp',inspectionDay(certificate.issued_on))}${detailItem('Hạn theo hồ sơ',inspectionDay(certificate.expires_on))}${detailItem('Kết quả ghi nhận',({PASSED:'Đạt',FAILED:'Không đạt',UNKNOWN:'Chưa xác định'})[certificate.result]||'Chưa ghi nhận')}</dl><section class="cert-record-documents" aria-label="Tài liệu"><h4>Tài liệu</h4><button type="button" class="asset-link" data-obj-download="${esc(filePath)}" data-file-name="${esc(event.file_name||'Chung_chi')}">${esc(event.file_name||'Tải xuống tệp')}</button>${typeof event.file_ready==='boolean'?`<p class="mini-info">${event.file_ready?'Đã kiểm tra, sẵn sàng':'Chưa sẵn sàng; làm mới sau khi kiểm tra'}</p>`:''}</section>${ref.date_order_warning?'<p class="warning-box">Mốc thời gian cần đối chiếu với chứng chỉ.</p>':''}`}<p class="mini-info">Căn cứ: ${esc(ref.basis||'Chưa ghi nhận')}</p><details><summary>Dấu vết hồ sơ</summary><p>${esc(event.actor_id||'')} · ${esc(event.id||'')}${ref.version_id?' · '+esc(ref.version_id):''}</p><p>${esc(ref.source_ref||'')}</p></details></article>`;
}
function inspectionLifecycleLabel(event){
  return event.kind==='DEVICE'?[event.device?.name||'Thiết bị',event.device?.code,event.id].filter(Boolean).join(' · '):[event.reference.certificate?.number||'Chưa ghi số chứng chỉ',event.file_name||event.reference.version_id,event.id].filter(Boolean).join(' · ');
}
function inspectionLifecycleForms(detail){
  if(!detail||detail.lifecycle_edit_available!==true)return '';
  const active=detail.events.filter(e=>e.reference?.access!=='DENIED'&&e.lifecycle?.status==='ACTIVE');
  const options=events=>events.map(e=>`<option value="${esc(e.id)}">${esc(inspectionLifecycleLabel(e))}</option>`).join('');
  const devices=active.filter(e=>e.kind==='DEVICE'),documents=active.filter(e=>e.kind==='DOCUMENT');
  const reason='<label>Lý do<textarea name="reason" required maxlength="2000" rows="3"></textarea></label><p role="alert" class="form-error"></p>';
  return (can('cert_manage')&&devices.length?`<form id="obj-end-link" class="inspection-form"><h2>Kết thúc liên kết máy–khu vực</h2><p class="mini-info">Kết thúc theo dõi liên kết đã chọn. Giữ nguyên máy, khu vực, chứng chỉ và lịch sử; có thể liên kết lại khi có căn cứ mới.</p><label>Liên kết đang theo dõi<select name="event_id" required><option value="">Chọn máy và liên kết cần kết thúc</option>${options(devices)}</select></label><label>Ngày kết thúc theo hồ sơ<input name="ended_on" type="date" required></label>${reason}<button type="submit" class="btn primary">Lưu kết thúc liên kết</button></form>`:'')+(can('cert_write')&&can('files_read')&&documents.length?`<form id="obj-replace-document" class="inspection-form"><h2>Thay thế chứng chỉ</h2><p class="mini-info">Tải lên hoặc liên kết bản mới trước, chờ kiểm tra an toàn rồi làm mới hồ sơ. Chọn bản cần thay và bản mới; thao tác chỉ ghi quan hệ thay thế, giữ nguyên mọi tệp và chứng chỉ cũ. Không tự xác nhận hiệu lực chứng chỉ.</p><label>Chứng chỉ cần thay<select name="event_id" required><option value="">Chọn bản đang theo dõi</option>${options(documents)}</select></label><label>Chứng chỉ mới thay thế<select name="replacement_event_id" required><option value="">Chọn chứng chỉ cần thay trước</option></select></label><p id="obj-replace-status" class="mini-info" role="status">Chỉ nhận bản liên kết mới hơn, đã kiểm tra an toàn và chưa dùng thay thế bản khác.</p>${reason}<button type="submit" class="btn primary">Lưu thay thế chứng chỉ</button></form>`:'');
}
function inspectionDepartmentsForSite(departments,site){return departments.filter(x=>(!S.inspection_trial||x.data?.source!=='QA:repair')&&(!x.data?.site||x.data.site===site));}
function inspectionProfileHistory(detail,departments){
  const entries=detail.profile_history||[];if(!entries.length)return '';
  const labels={name:'Tên',code:'Mã theo dõi',site:'Cơ sở',department_id:'Khoa / đơn vị',group_id:'Nhóm theo dõi',inspection_type:'Loại theo dõi',model:'Model',serial:'Serial'};
  const display=(key,value)=>key==='department_id'?(departments.find(x=>x.id===value)?.name||value):key==='group_id'?(value==='rooms'?'Kiểm xạ bức xạ':certGroups[value]||value):value;
  return `<details class="inspection-guidance"><summary>Lịch sử thông tin hồ sơ (${entries.length} phiên bản)</summary>${entries.slice().reverse().map((entry,index)=>{
    const previous=entries[entries.length-index-2]?.data,values=entry.data||{};
    const changes=Object.keys(labels).filter(key=>values[key]!==previous?.[key]&&(kindField(key,detail.kind)||values[key]));
    return `<article class="inspection-event"><h3>${entry.revision?'Đính chính · Phiên bản '+esc(entry.revision):'Thông tin gốc · Phiên bản 0'}</h3><p>${esc(typeof recordTime==='function'?recordTime(entry.at):entry.at||'')} · ${esc(entry.actor_name||entry.actor_id||'Chưa ghi nhận')}</p>${entry.reason?`<p>Lý do: ${esc(entry.reason)}</p>`:''}<dl class="detail-grid">${changes.map(key=>detailItem(labels[key],previous?`${display(key,previous[key])||'Chưa ghi nhận'} → ${display(key,values[key])||'Chưa ghi nhận'}`:display(key,values[key]))).join('')}</dl></article>`;
  }).join('')}</details>`;
  function kindField(key,kind){return kind==='INSTRUMENT'||!['inspection_type','model','serial'].includes(key);}
}
function inspectionProfileForm(detail,kind,departments,types){
  if(!detail||!can('cert_manage')||detail.profile_edit_available!==true)return '';
  const input=(name,label,max,required=false)=>`<label>${label}<input name="${name}" value="${esc(detail[name]??'')}" maxlength="${max}" ${required?'required':''}></label>`;
  return `<form id="obj-amend" class="inspection-form"><h2>Đính chính hồ sơ</h2><p class="mini-info">Lưu phiên bản thông tin mới, giữ hồ sơ gốc, chứng chỉ và lịch sử liên kết. Loại hồ sơ và định danh được giữ nguyên.</p>${input('name','Tên',200,true)}${input('code',kind==='INSTRUMENT'?'Mã theo dõi (*)':'Mã theo dõi (nếu có)',100,kind==='INSTRUMENT')}${kind==='INSTRUMENT'?input('model','Model (nếu có)',120)+input('serial','Serial (nếu có)',120):''}<label>Cơ sở<select name="site">${['CS1','CS2'].map(site=>`<option ${site===detail.site?'selected':''}>${site}</option>`).join('')}</select></label><label>Khoa<select name="department_id" required><option value="">Chọn khoa thuộc cơ sở</option>${departments.map(x=>`<option value="${esc(x.id)}" ${x.id===detail.department_id?'selected':''}>${esc(x.name)}</option>`).join('')}</select></label>${kind==='INSTRUMENT'?`<label>Loại đã chốt<select name="inspection_type" required><option value="">Chọn loại sau khi đối chiếu</option>${types.map(t=>`<option value="${esc(t.value)}" ${t.value===detail.inspection_type?'selected':''}>${esc(t.value)} · ${esc(certGroups[t.group])}</option>`).join('')}</select></label>`:''}<label>Lý do đính chính<textarea name="reason" required maxlength="2000" rows="3"></textarea></label><p role="alert" class="form-error"></p><button type="submit" class="btn primary">Lưu đính chính</button></form>`;
}
async function inspectionObjectsPage(kind,objectId='',returnToRadiation=false,group=''){
  if(group&&!['measuring','safety'].includes(group))throw new Error('Nhóm dụng cụ không hợp lệ');
  C.workspace={view:'objects',kind,objectId,returnToRadiation,group};
  const actor=S.current?.id,view=S.viewSeq=(S.viewSeq||0)+1,current=()=>view===S.viewSeq&&actor===S.current?.id;
  const [allItems,catalogs,detail,options]=await Promise.all([
    api('/api/inspection-objects?kind='+encodeURIComponent(kind)),api('/api/registry/catalogs'),
    objectId?api('/api/inspection-objects/detail/'+encodeURIComponent(objectId)):Promise.resolve(null),
    kind==='INSTRUMENT'&&can('cert_manage')?api('/api/registry/filter-options'):Promise.resolve({inspection_types:[]})
  ]);
  if(!current())return;
  const items=allItems.filter(x=>!group||x.group_id===group),departments=catalogs.filter(x=>x.kind==='department'&&x.selectable);
  const profileTypes=(options.inspection_types||[]).filter(x=>['measuring','safety'].includes(x.group));
  const types=profileTypes.filter(x=>!group||x.group===group);
  const title=kind==='ROOM'?'Kiểm xạ bức xạ · Phòng / khu vực':(certGroups[group]?certGroups[group]+' · Hạng mục ngoài TBYT':'Dụng cụ / hạng mục ngoài TBYT');
  const createTitle=kind==='ROOM'?'Thêm phòng / khu vực':'Thêm dụng cụ / hạng mục';
  const backLabel=returnToRadiation?'Quay lại nhóm 1':group?'Quay lại nhóm kiểm định':'Quay lại kiểm định';
  $('#main').innerHTML=head(title,contextLabel('Hồ sơ, tài liệu và lịch sử theo quyền truy cập','Bản thử Local · Tệp và thao tác chỉ lưu trong môi trường thử'))+`<div class="actions inspection-toolbar"><button id="obj-back" class="btn secondary">${backLabel}</button><button id="obj-refresh" class="btn secondary">Làm mới hồ sơ</button><div id="obj-create-actions" class="actions"></div></div><div class="inspection-object-layout"><aside class="panel inspection-object-list"><div class="panel-body"><h2>Danh sách (${items.length})</h2><label class="field">Tìm tên, mã, model, serial<input id="obj-search" type="search" autocomplete="off"></label><div id="obj-list-results"></div></div></aside><section class="panel inspection-object-detail"><div class="panel-body">${detail?`<h2>${esc(detail.name)}</h2><dl class="detail-grid">${detailItem('Mã theo dõi',detail.code)}${detailItem('Cơ sở',detail.site)}${detailItem('Khoa / đơn vị',departments.find(x=>x.id===detail.department_id)?.name||'Chưa xác nhận')}${kind==='INSTRUMENT'?detailItem('Loại theo dõi',detail.inspection_type)+detailItem('Model',detail.model)+detailItem('Serial',detail.serial):''}</dl><p class="mini-info">Phiên bản thông tin: ${detail.profile_revision??0} · Phiên bản liên kết: ${detail.revision}</p><div id="obj-detail-actions" class="actions inspection-toolbar"></div><h2>Chứng chỉ và lịch sử liên kết</h2>${detail.events.slice().reverse().map(event=>inspectionObjectEvent(event,detail.events)).join('')||'<div class="empty mini">Chưa có chứng chỉ hoặc liên kết. Dùng nút thao tác phía trên để bổ sung.</div>'}${inspectionProfileHistory(detail,departments)}`:'<div class="empty mini"><h2>Chọn hồ sơ để xem</h2><p>Mở một phòng, khu vực hoặc dụng cụ bên danh sách để xem chứng chỉ và lịch sử.</p></div>'}</div></section></div>${inspectionProfileForm(detail,kind,departments,profileTypes)}${inspectionLifecycleForms(detail)}${can('cert_manage')?`<form id="obj-create" class="inspection-form"><h2>${createTitle}</h2><label>Tên <input name="name" required maxlength="200"></label><label>Mã theo dõi ${kind==='INSTRUMENT'?'(*)':'(nếu có)'} <input name="code" maxlength="100" ${kind==='INSTRUMENT'?'required':''}></label>${kind==='INSTRUMENT'?'<label>Model (nếu có) <input name="model" maxlength="120"></label><label>Serial (nếu có) <input name="serial" maxlength="120"></label>':''}<label>Cơ sở <select name="site"><option>CS1</option><option>CS2</option></select></label><label>Khoa <select name="department_id" required><option value="">Chọn khoa thuộc cơ sở</option>${departments.map(x=>`<option value="${esc(x.id)}">${esc(x.name)}</option>`).join('')}</select></label>${kind==='INSTRUMENT'?`<label>Loại đã chốt <select name="inspection_type" required><option value="">Chọn loại sau khi đối chiếu</option>${types.map(t=>`<option value="${esc(t.value)}">${esc(t.value)} · ${esc(certGroups[t.group])}</option>`).join('')}</select></label>`:''}<p class="mini-info">Mỗi dụng cụ cần mã theo dõi riêng. Tên và thông số ghi theo thực tế; chọn loại không thay thế đối chiếu phạm vi kiểm định.</p><p role="alert" class="form-error"></p><button type="submit" class="btn primary">Lưu hồ sơ</button></form>`:''}${detail&&can('cert_manage')&&kind==='ROOM'?`<form id="obj-device" class="inspection-form"><h3>Liên kết thiết bị bức xạ</h3><label>Tìm máy theo tên, mã, model hoặc serial <input id="obj-device-query" type="search" maxlength="120"></label><button type="button" id="obj-find-device" class="btn secondary">Tìm máy</button><label>Chọn máy đã xếp nhóm bức xạ <select name="related_device_id" required><option value="">Tìm và chọn máy</option></select></label><p id="obj-device-search-status" class="mini-info" role="status">Chỉ hiển thị máy bức xạ trong phạm vi quyền của bạn.</p><label>Căn cứ <input name="basis" required></label><p role="alert" class="form-error"></p><button type="submit" class="btn primary">Lưu liên kết</button></form>`:''}${detail&&can('cert_write')&&can('files_read')&&can('files_write')?'<form id="obj-upload" class="inspection-form"><h3>Tải lên chứng chỉ / biên bản</h3><label>Tệp PDF hoặc ảnh <input name="file" type="file" accept=".pdf,.jpg,.jpeg,.png" required></label><label>Căn cứ liên kết <input name="basis" required maxlength="500"></label><label>Nguồn tài liệu <input name="source_ref" required maxlength="500"></label><details open><summary>Thông tin ghi trên chứng chỉ (nếu có)</summary><div class="inspection-certificate-fields"><label>Số chứng chỉ <input name="certificate_number" maxlength="500"></label><label>Đơn vị thực hiện <input name="certificate_organization" maxlength="500"></label><label>Ngày thực hiện <input name="certificate_performed_on" type="date"></label><label>Ngày cấp <input name="certificate_issued_on" type="date"></label><label>Ngày hết hạn <input name="certificate_expires_on" type="date"></label><label>Kết quả theo chứng chỉ <select name="certificate_result"><option value="">Chưa ghi nhận</option><option value="PASSED">Đạt</option><option value="FAILED">Không đạt</option><option value="UNKNOWN">Chưa xác định</option></select></label></div></details><p class="mini-info">Không tự tính hạn nếu chứng chỉ không ghi. Bản mới được lưu thêm, giữ lịch sử cũ.</p><button type="submit" class="btn primary">Tải lên tệp</button><p id="obj-upload-status" class="form-error" role="status">Tệp được kiểm tra an toàn trước khi mở.</p></form>':''}${detail&&can('cert_write')&&can('files_read')?'<form id="obj-document" class="inspection-form"><h3>Liên kết tài liệu đã lưu</h3><label>Tìm thiết bị đang lưu tài liệu <input id="obj-document-query" type="search" maxlength="120"></label><button type="button" class="btn secondary" id="obj-find-document-device">Tìm thiết bị lưu tài liệu</button><label>Thiết bị lưu tài liệu <select id="obj-document-device"><option value="">Tìm và chọn thiết bị</option></select></label><label>Tài liệu / chứng chỉ đã lưu <select name="file_ref" required><option value="">Chọn thiết bị trước</option></select></label><p id="obj-document-search-status" class="mini-info" role="status">Chỉ tra cứu tài liệu trong phạm vi quyền; liên kết không mở rộng quyền đọc.</p><label>Căn cứ <input name="basis" required></label><p role="alert" class="form-error"></p><button type="submit" class="btn primary">Lưu liên kết tài liệu</button></form>':''}`;
  const reopen=id=>inspectionObjectsPage(kind,id,returnToRadiation,group);
  $('#obj-back').onclick=()=>{C.workspace=null;return(returnToRadiation?radiationWorkspace('rooms'):group?inspectionOpenGroup(group):certificationPage()).catch(e=>toast(e.message,true));};
  $('#obj-refresh').onclick=()=>reopen(objectId).catch(e=>toast(e.message,true));
  function listRows(){
    const q=inspectionFold($('#obj-search').value.trim()),visible=items.filter(x=>inspectionFold([x.name,x.code,x.model,x.serial,x.site].join(' ')).includes(q));
    $('#obj-list-results').innerHTML=visible.map(x=>`<button class="inspection-object-choice ${x.id===objectId?'selected':''}" data-obj-id="${esc(x.id)}" ${x.id===objectId?'aria-current="true"':''}><strong>${esc(x.name)}</strong><small>${esc(x.code||'Chưa có mã')} · ${esc(x.site)}</small></button>`).join('')||'<p class="mini-info">Không có hồ sơ phù hợp.</p>';
    document.querySelectorAll('[data-obj-id]').forEach(b=>b.onclick=()=>reopen(b.dataset.objId).catch(e=>toast(e.message,true)));
  }
  listRows();$('#obj-search').oninput=listRows;bindCertLinks(true);
  if(!S.read_only&&can('registry_export')){
    const button=document.createElement('button');button.id='obj-xlsx-export';
    button.type='button';button.className='btn secondary';button.textContent='Xuất Excel';
    $('#obj-refresh').after(button);
    bindListExcel(button,['/api/inspection-objects/export',()=>({kind,group,q:$('#obj-search').value}),'doi-tuong-kiem-dinh']);
  }
  document.querySelectorAll('[data-obj-download]').forEach(b=>bindDownload(b,b.dataset.objDownload,b.dataset.fileName));
  const create=$('#obj-create');inspectionBindWrite(create,[kind,group,'create'].join(':'),()=>{
    const values=Object.fromEntries(new FormData(create)),type=types.find(x=>x.value===values.inspection_type);
    if(kind==='INSTRUMENT'&&!type)throw new Error('Vui lòng chọn loại đã chốt');
    return {...values,kind,group_id:kind==='ROOM'?'rooms':type.group};
  },body=>api('/api/inspection-objects/create',body),async r=>{await reopen(r.object_id||'');toast(contextLabel('Đã lưu hồ sơ.','Đã lưu hồ sơ trong bản thử'));},current);
  const amend=detail&&can('cert_manage')&&detail.profile_edit_available===true?$('#obj-amend'):null;
  inspectionBindWrite(amend,[objectId,'amend',detail?.profile_revision??0].join(':'),()=>{
    const {reason,...changes}=Object.fromEntries(new FormData(amend));
    if(!reason?.trim())throw new Error('Cần ghi lý do đính chính');
    const type=profileTypes.find(x=>x.value===changes.inspection_type);
    if(kind==='INSTRUMENT'&&!type)throw new Error('Vui lòng chọn loại đã chốt');
    return {object_id:objectId,expected_profile_revision:detail.profile_revision,reason:reason.trim(),changes:{...changes,group_id:kind==='ROOM'?'rooms':type.group}};
  },body=>api('/api/inspection-objects/amend',body),async r=>{
    await inspectionObjectsPage(kind,r.object_id||objectId,returnToRadiation,kind==='INSTRUMENT'?(r.group_id||group):group);
    toast('Đã lưu đính chính, giữ thông tin gốc và chứng chỉ');
  },current);
  if(detail?.lifecycle_edit_available===true){
    const active=detail.events.filter(event=>event.reference?.access!=='DENIED'&&event.lifecycle?.status==='ACTIVE');
    const endForm=can('cert_manage')&&active.some(event=>event.kind==='DEVICE')?$('#obj-end-link'):null;
    const replaceForm=can('cert_write')&&can('files_read')&&active.some(event=>event.kind==='DOCUMENT')?$('#obj-replace-document'):null;
    for(const [form,action]of [[endForm,'end-link'],[replaceForm,'replace-document']]){
      inspectionBindWrite(form,[objectId,action,detail.revision,detail.lifecycle_revision].join(':'),()=>{
        const values=Object.fromEntries(new FormData(form));
        if(!values.event_id)throw new Error('Cần chọn hồ sơ liên kết');
        if(!values.reason?.trim())throw new Error('Cần ghi lý do');
        if(action==='end-link'&&!values.ended_on)throw new Error('Cần ghi ngày kết thúc theo hồ sơ');
        if(action==='replace-document'&&!values.replacement_event_id)throw new Error('Cần chọn chứng chỉ mới đã sẵn sàng');
        return {...values,reason:values.reason.trim(),object_id:objectId,expected_revision:detail.revision,expected_lifecycle_revision:detail.lifecycle_revision};
      },body=>api('/api/inspection-objects/'+action,body),async()=>{await reopen(objectId);toast(action==='end-link'?'Đã kết thúc liên kết; giữ nguyên lịch sử và chứng chỉ':'Đã lưu quan hệ thay thế; giữ nguyên chứng chỉ cũ');},current);
    }
    if(replaceForm){
      const target=replaceForm.elements.namedItem('event_id'),successor=replaceForm.elements.namedItem('replacement_event_id');
      const sync=()=>{
        const old=active.find(event=>event.id===target.value),selected=successor.value;
        const choices=old?active.filter(event=>event.kind==='DOCUMENT'&&event.id!==old.id&&event.revision>old.revision&&event.file_ready===true&&!event.lifecycle.replaces_event_id):[];
        successor.innerHTML='<option value="">'+(old?'Chọn bản mới đã kiểm tra an toàn':'Chọn chứng chỉ cần thay trước')+'</option>'+choices.map(event=>`<option value="${esc(event.id)}">${esc(inspectionLifecycleLabel(event))}</option>`).join('');
        successor.value=choices.some(event=>event.id===selected)?selected:'';
        $('#obj-replace-status').textContent=!old?'Chọn chứng chỉ cần thay trước.':choices.length?'Đối chiếu nội dung và căn cứ trước khi lưu thay thế.':'Chưa có bản mới đủ điều kiện. Tải lên / liên kết bản mới, chờ kiểm tra an toàn rồi làm mới hồ sơ.';
      };
      sync();target.addEventListener('change',sync);
    }
  }
  for(const form of [create,amend]){
    const siteChoice=form?.elements.namedItem('site'),departmentChoice=form?.elements.namedItem('department_id');
    if(siteChoice&&departmentChoice){
      const syncDepartments=()=>{const selected=departmentChoice.value,available=inspectionDepartmentsForSite(departments,siteChoice.value);departmentChoice.innerHTML='<option value="">Chọn khoa thuộc cơ sở</option>'+available.map(x=>`<option value="${esc(x.id)}">${esc(x.name)}</option>`).join('');departmentChoice.value=available.some(x=>x.id===selected)?selected:'';};
      syncDepartments();siteChoice.addEventListener('change',syncDepartments);
    }
  }
  for(const [selector,type] of [['#obj-device','DEVICE'],['#obj-document','DOCUMENT']]){
    const form=$(selector);inspectionBindWrite(form,[objectId,type].join(':'),()=>{const values=Object.fromEntries(new FormData(form));if(type==='DOCUMENT'){const ref=(values.file_ref||'').split('|');if(ref.length!==2||!ref[0]||!ref[1])throw new Error('Chọn một phiên bản tài liệu đã lưu');delete values.file_ref;values.ref_document_id=ref[0];values.ref_version_id=ref[1];}return {...values,object_id:objectId,kind:type,expected_revision:detail.revision};},body=>api('/api/inspection-objects/attach',body),async()=>{await reopen(objectId);toast('Đã lưu liên kết, giữ lịch sử trước');},current);
  }
  const findDevice=$('#obj-find-device');if(findDevice)findDevice.onclick=async()=>{
    const q=$('#obj-device-query').value.trim(),status=$('#obj-device-search-status'),select=$('#obj-device select[name=related_device_id]');findDevice.disabled=true;
    try{const result=await api('/api/certification/devices?'+new URLSearchParams({inspection_group:'radiation',q,limit:50}));if(!current())return;
      select.innerHTML='<option value="">Chọn máy</option>'+result.rows.map(x=>`<option value="${esc(x.device_id)}">${esc(x.data.device_name)} · ${esc(x.data.asset_code||'Chưa có mã')} · ${esc(x.data.model||'Chưa có model')} · ${esc(x.data.serial_number||'Chưa có serial')}</option>`).join('');
      status.textContent=result.total>50?'Hiển thị 50 kết quả đầu; nhập thêm tên hoặc mã để tìm chính xác.':result.total?`Có ${result.total} máy phù hợp.`:'Không tìm thấy máy bức xạ đã xếp nhóm trong phạm vi quyền.';
    }catch(error){if(current())status.textContent=error.message;}finally{findDevice.disabled=false;}
  };
  const findDocumentDevice=$('#obj-find-document-device'),documentDevice=$('#obj-document-device');
  if(findDocumentDevice)findDocumentDevice.onclick=async()=>{
    const status=$('#obj-document-search-status');findDocumentDevice.disabled=true;
    try{const result=await api('/api/certification/devices?'+new URLSearchParams({inspection_group:kind==='ROOM'?'radiation':group||'all',q:$('#obj-document-query').value.trim(),limit:50}));if(!current())return;
      $('#obj-document select[name=file_ref]').innerHTML='<option value="">Chọn thiết bị trước</option>';documentDevice.innerHTML='<option value="">Chọn thiết bị</option>'+result.rows.map(x=>`<option value="${esc(x.device_id)}">${esc(x.data.device_name)} · ${esc(x.data.asset_code||'Chưa có mã')}</option>`).join('');
      status.textContent=result.total>50?'Có hơn 50 kết quả; nhập thêm mã hoặc serial để tìm đúng máy.':`Có ${result.total} thiết bị phù hợp.`;
    }catch(error){if(current())status.textContent=error.message;}finally{findDocumentDevice.disabled=false;}
  };
  if(documentDevice)documentDevice.onchange=async()=>{
    const did=documentDevice.value,select=$('#obj-document select[name=file_ref]'),status=$('#obj-document-search-status');if(!did){select.innerHTML='<option value="">Chọn thiết bị trước</option>';status.textContent='Chọn thiết bị để xem tài liệu được phép đọc.';return;}select.innerHTML='<option value="">Đang tải tài liệu…</option>';
    try{const result=await api('/api/registry/device/'+encodeURIComponent(did));if(!current()||documentDevice.value!==did)return;
      select.innerHTML='<option value="">Chọn tài liệu / phiên bản</option>'+result.documents.flatMap(doc=>doc.versions.map(v=>`<option value="${esc(doc.id+'|'+v.id)}">${esc(doc.title+' · '+v.file_name+' · phiên bản '+v.revision+' · '+v.safety+' / '+v.process_status)}</option>`)).join('');
      status.textContent=result.documents.length?'Đối chiếu nội dung, phạm vi và căn cứ trước khi liên kết. Tệp chưa sẵn sàng vẫn bị máy chủ chặn.':'Thiết bị này chưa có tài liệu được phép đọc.';
    }catch(error){if(current()&&documentDevice.value===did){select.innerHTML='<option value="">Chưa tải được tài liệu</option>';status.textContent=error.message;}}
  };
  const uploadForm=$('#obj-upload');if(uploadForm){
    try{
      const key=inspectionUploadKey(objectId),pending=inspectionUploadLoad(key);
      if(pending){uploadForm.elements.basis.value=pending.basis;uploadForm.elements.source_ref.value=pending.source;
        const certificate=JSON.parse(pending.certificateKey);for(const k of inspectionCertificateFields){const input=uploadForm.elements.namedItem('certificate_'+k);if(input)input.value=certificate[k]||'';}
        $('#obj-upload-status').textContent='Yêu cầu tải trước chưa rõ kết quả. Chọn lại đúng tệp '+pending.name+' để gửi lại cùng yêu cầu; không tự gửi lại.';}
    }catch(error){$('#obj-upload-status').textContent=error.message;}
    uploadForm.onsubmit=async e=>{
    e.preventDefault();if(uploadForm.inspectionBusy||!current())return;
    const status=$('#obj-upload-status'),button=uploadForm.querySelector('[type=submit]'),f=uploadForm.elements.file.files[0],basis=uploadForm.elements.basis.value.trim(),source=uploadForm.elements.source_ref.value.trim(),key=inspectionUploadKey(objectId),flow=sessionStamp();
    if(inspectionUploadInflight.has(key)){status.textContent='Yêu cầu của hồ sơ này đang được xử lý. Chờ phản hồi rồi thử lại; chưa gửi thêm tệp.';return;}
    if(!f||!basis||!source)return;
    const certificate={};for(const k of ['number','organization','performed_on','issued_on','expires_on','result']){const v=uploadForm.elements.namedItem('certificate_'+k)?.value?.trim();if(v)certificate[k]=v;}
    const certificateKey=JSON.stringify(certificate);let attempted=false,wasPending=false,sentPending=null;inspectionUploadInflight.add(key);uploadForm.inspectionBusy=true;button.disabled=true;
    try{
      const digest=await workFileDigest(f);if(!current())return;let pending=inspectionUploadLoad(key);
      wasPending=!!pending;
      if(pending&&(pending.digest!==digest||pending.name!==f.name||pending.size!==f.size||pending.basis!==basis||pending.source!==source||pending.certificateKey!==certificateKey))throw new Error('Kết quả tải trước chưa rõ. Chọn lại đúng tệp và giữ nguyên thông tin để thử lại.');
      if(!pending)pending={version:1,digest,name:f.name,size:f.size,basis,source,certificateKey,request_key:crypto.randomUUID(),revision:detail.revision};
      inspectionUploadKeep(key,pending);
      sentPending=pending;
      const meta={object_id:objectId,expected_revision:pending.revision,request_key:pending.request_key,simulation_ack:true,file_name:pending.name,title:pending.name,basis:pending.basis,source_ref:pending.source,certificate:JSON.parse(pending.certificateKey)};
      attempted=true;status.textContent='Đang nhận tệp và ghi hồ sơ…';
      await guardedRequest('/api/inspection-objects/upload-stream',{method:'POST',headers:{'Content-Type':'application/octet-stream','X-CSRF-Token':S.csrf,'X-Attachment-Metadata':encodeURIComponent(JSON.stringify(S.operational?operationalPayload(meta):meta))},body:f},60000,flow);
      inspectionUploadDone(key,pending);if(!current())return;if(!inspectionCanRefresh(uploadForm)){toast('Đã nhận tệp của thao tác trước. Làm mới hồ sơ sau khi đóng cửa sổ đang nhập.');return;}if(typeof workspaceCloseAll==='function')workspaceCloseAll();await reopen(objectId);toast('Đã nhận tệp; đang kiểm tra an toàn.');
    }catch(error){
      if(attempted&&!wasPending&&error.status&&error.status<500){try{inspectionUploadDone(key,sentPending);}catch(cleanup){if(current())status.textContent=cleanup.message;return;}}
      if(!current())return;let retained=false;try{retained=!!inspectionUploadLoad(key);}catch(_){}
      status.textContent=error.message+(retained?' Thử lại với đúng tệp và thông tin đã gửi.':'');
    }
    finally{inspectionUploadInflight.delete(key);uploadForm.inspectionBusy=false;button.disabled=false;}
  };}
  if(typeof workspaceLaunch==='function')for(const [id,title,toolbar]of [['obj-create',createTitle,'obj-create-actions'],['obj-amend','Đính chính hồ sơ','obj-detail-actions'],['obj-device','Liên kết thiết bị bức xạ','obj-detail-actions'],['obj-upload','Tải lên chứng chỉ / biên bản','obj-detail-actions'],['obj-document','Liên kết tài liệu đã lưu','obj-detail-actions'],['obj-end-link','Kết thúc liên kết máy–khu vực','obj-detail-actions'],['obj-replace-document','Thay thế chứng chỉ','obj-detail-actions']]){
    if(['obj-end-link','obj-replace-document'].includes(id)&&detail?.lifecycle_edit_available!==true)continue;
    const form=$('#'+id);if(!form)continue;
    form.querySelectorAll('label').forEach(n=>n.classList.add('field'));
    workspaceLaunch(form,title,$('#'+toolbar));
  }
}

async function showCertification(id){C.workspace=null;S.page='certification';S.assetId=null;S.bookId=null;S.registryId=null;C.detail=null;history.pushState({},'',localPath('/kiem-dinh/?device='+encodeURIComponent(id)));await render();}
function certRecordDocuments(record,writable){
  const files=record.documents||[];
  const list=can('files_read')?(files.length?`<ul>${files.map(file=>`<li><a href="${APP_MOUNT}/api/registry/file/${encodeURIComponent(file.version_id)}" download data-cert-filename="${esc(file.file_name)}">${esc(file.file_name)}</a></li>`).join('')}</ul>`:'<p class="mini-info">Chưa có tài liệu.</p>'):'<p class="mini-info">Không có quyền xem tài liệu.</p>';
  const upload=writable&&can('cert_write')&&can('files_write')&&can('files_read')?`<button type="button" class="btn secondary small" data-cert-attach="${esc(record.id)}">Tải lên tài liệu</button>`:'';
  return `<section class="cert-record-documents" aria-label="Tài liệu"><h4>Tài liệu</h4>${list}${upload}</section>`;
}
async function certificationDetail(id,asOf=C.filters.as_of){
  if(certDialog.open)return;
  const actor=S.current?.id,view=S.viewSeq,request=++C.detailSeq,wasOpen=certDetailDialog.open;
  const d=await api('/api/certification/device/'+encodeURIComponent(id)+(asOf?'?as_of='+encodeURIComponent(asOf):''));
  if(actor!==S.current?.id||view!==S.viewSeq||request!==C.detailSeq||S.page!=='certification'||certDialog.open||(wasOpen&&!certDetailDialog.open))return;C.detail=d;
  certDetailDialog.innerHTML=`<header class="dialog-head"><div><small>HỒ SƠ THIẾT BỊ</small><h2 id="cert-detail-title">Kiểm định thiết bị</h2></div><button type="button" class="icon-button" id="cert-detail-close" aria-label="Đóng chi tiết kiểm định">×</button></header><section id="cert-detail" class="cert-body"></section>`;
  const confirmed=new Set(d.confirmations.map(x=>x.record_id)),writable=!d.historical_read_only&&!d.lifecycle?.operational_blocker;
  const recordWritable=writable&&(d.inspection_groups_available!==true||(Array.isArray(d.inspection_groups)&&d.inspection_groups.length>0));
  $('#cert-detail').innerHTML=`<div class="panel-body"><h2>${esc(d.data.device_name)} · ${certBadge(d)}</h2><dl class="detail-grid">${detailItem('Mã tài sản nguyên văn',d.data.asset_code)}${detailItem('Khoa / đơn vị sử dụng',d.using_department_name||'Chưa có tên đơn vị')}${detailItem('Mã BHXH độc lập',d.data.bhxh_code)}${detailItem('Model / serial',(d.data.model??'')+' / '+(d.data.serial_number??''))}${detailItem('Diện theo dõi',certMonitoringText(d)+(d.monitoring.scopes.length?' · '+d.monitoring.scopes.join(', '):''))}</dl>${lifecycleNotice(d.lifecycle)}${d.as_of?`<p class="mini-info">Lịch sử tại ${esc(recordTime(d.as_of))} · Chỉ xem.</p>`:''}<p>Kiểm định không tự cho phép sử dụng hoặc gỡ hạn chế sửa chữa. Không thu thập định danh người bệnh.</p><div class="actions">${recordWritable&&can('cert_write')?'<button id="cert-add" class="btn primary">Cập nhật kiểm định</button>':''}${recordWritable&&can('cert_manage')?'<button id="cert-monitor">Xác nhận diện theo dõi</button>':''}${writable&&can('cert_manage')&&d.inspection_groups_available===true&&Array.isArray(d.inspection_groups)?'<button id="cert-group">Gán nhóm kiểm định</button>':''}<button id="cert-book">Sổ / QR</button><button id="cert-department">Thiết bị tại khoa</button></div>${d.scopes.map(s=>`<article class="record"><b>${esc(s.scope)} · Chứng nhận: ${esc(certScopeText(s))}</b><p>Hiện hành: ${s.current?(s.current.payload?.number?'Số chứng nhận '+esc(s.current.payload.number):'Chưa ghi số chứng nhận')+' · Hạn '+esc(inspectionDay(s.current.payload?.expires_on??'Chưa có ngày hạn')):'Chưa xác nhận'}</p></article>`).join('')}${d.alerts.map(a=>`<p class="warning-box">${esc(a.message)}</p>`).join('')}<h3>Chứng nhận và lịch sử bất biến</h3>${d.history.map(r=>`<article class="record" data-cert-record="${esc(r.id)}"><b>${esc(r.scope)} · ${esc(({PASSED:'Đạt',FAILED:'Không đạt'})[r.payload.result]||'Chưa kết luận')} · ${confirmed.has(r.id)?contextLabel('Đã xác nhận','Đã xác nhận KIỂM THỬ'):'Chưa xác nhận'}</b><p>${esc(r.presentation?.actor?.label||'Chưa có tên người ghi')} · ${esc(recordTime(r.at))}</p><p>${esc(certDateText(r.payload))} → ${esc(inspectionDay(r.payload.expires_on??'Thiếu ngày hết hạn'))} · Số ${esc(r.payload.number??'Chưa có')} · ${esc(r.payload.organization??'Chưa có đơn vị')}</p>${r.predecessor_id?`<p>Thay thế / đính chính · ${esc(r.reason||'Chưa ghi lý do')}</p>`:''}<details><summary>Mã đối chiếu hồ sơ</summary><p>Hồ sơ: ${esc(r.id)}</p>${r.predecessor_id?`<p>Hồ sơ được thay thế: ${esc(r.predecessor_id)}</p>`:''}</details>${certRecordDocuments(r,recordWritable)}<div class="actions">${recordWritable&&!confirmed.has(r.id)&&can('cert_confirm')?`<button data-cert-confirm="${esc(r.id)}">Xác nhận hồ sơ</button>`:''}${recordWritable&&can('cert_write')?`<button data-cert-correct="${esc(r.id)}">Đính chính / thay thế</button>`:''}</div></article>`).join('')||'<p class="empty mini">Chưa có chứng nhận được nhập tại hồ sơ này.</p>'}</div>`;
  const actions=$('#cert-detail .actions');actions.classList.add('dialog-foot');certDetailDialog.append(actions);
  $('#cert-detail-close').onclick=certCloseDetail;
  if(!certDetailDialog.open)certDetailDialog.showModal();
  if($('#cert-add'))$('#cert-add').onclick=()=>certOpen('save');if($('#cert-monitor'))$('#cert-monitor').onclick=()=>certOpen('monitor');if($('#cert-group'))$('#cert-group').onclick=()=>certOpen('group');$('#cert-book').onclick=()=>{certCloseDetail();showLogbook(id);};$('#cert-department').onclick=()=>{certCloseDetail();D.detail=null;history.pushState({},'',localPath('/tai-khoa/?device='+encodeURIComponent(id)));S.page='department';render();};
  certDetailDialog.querySelectorAll('[data-cert-attach]').forEach(n=>n.onclick=()=>certOpen('document',d.history.find(r=>r.id===n.dataset.certAttach)));
  certDetailDialog.querySelectorAll('[data-cert-filename]').forEach(link=>link.onclick=e=>{
    e.preventDefault();
    const path=link.getAttribute('href').slice(APP_MOUNT.length);
    return download(path,link.dataset.certFilename);
  });
  document.querySelectorAll('[data-cert-confirm]').forEach(n=>n.onclick=()=>certOpen('confirm',d.history.find(r=>r.id===n.dataset.certConfirm)));document.querySelectorAll('[data-cert-correct]').forEach(n=>n.onclick=()=>certOpen('save',d.history.find(r=>r.id===n.dataset.certCorrect)));
}
async function certOpen(action,original=null){
  const d=C.detail,actor=S.current.id,key=[actor,d.device_id,action,original?.id??'new'].join(':');const saved=workDraftOpen('certification',key);C.drafts.set(key,saved);C.dialog={action,original,d,key,saved,actor,busy:false};C.dialog.flow=sessionFlow(C,C.dialog,certDialog);
  const opening=C.dialog;let fields;
  if(action==='document')fields=`<p>Gắn tài liệu vào bản ghi ${esc(original.payload.number||original.id)} của thiết bị này. Tệp được kiểm tra trước khi tải xuống.</p><label class="field">Tài liệu<input type="file" name="cert_file" accept=".pdf,.png,.jpg,.jpeg,.txt,.docx,.xlsx" ${saved.upload?'':'required'}><small>Tối đa 8 MiB mỗi tệp.</small></label>`+field('source_ref','Nguồn tài liệu','text');
  else if(action==='group')fields=`<p>Chỉ gán nhóm theo căn cứ đã đối chiếu. Điều chỉnh nhóm không xóa hoặc xác nhận chứng chỉ cũ.</p>${Object.entries(certGroups).map(([id,label])=>`<label class="check-field"><input type="checkbox" name="inspection_groups" value="${esc(id)}"><span>${esc(label)}</span></label>`).join('')}`+field('basis','Căn cứ phân nhóm');
  else if(action==='monitor')fields=select('mode','Diện theo dõi',[['YES','Có'],['NO','Không'],['UNKNOWN','Chưa xác định']])+field('scopes','Phạm vi bắt buộc theo căn cứ (phân tách dấu phẩy)','text')+checkbox('relationship_verified',contextLabel('Đã đối soát quan hệ / phạm vi theo căn cứ','Đã đối soát quan hệ / phạm vi theo căn cứ KIỂM THỬ'))+field('basis','Căn cứ phân loại; không dùng để che quá hạn');
  else if(action==='confirm')fields=`<p>${esc(original.id)} · ${esc(original.payload.result)}. Đối chiếu hồ sơ đã nhập với chứng nhận của đơn vị kiểm định. Xác nhận thay đúng hồ sơ hiện hành cùng phạm vi. Tệp chờ kiểm tra chưa được dùng xác nhận Đạt.</p>`+field('effective_at','Thời điểm hiệu lực theo căn cứ (UTC+7)','datetime-local');
  else{
    const registry=await api('/api/registry/device/'+encodeURIComponent(d.device_id));if(C.dialog!==opening||!sessionMatches(opening.flow)||!certDetailDialog.open||C.detail?.device_id!==d.device_id)return;opening.documents=registry.documents;
    fields=`<dl class="detail-grid">${detailItem('Mã thiết bị',d.data.asset_code)}${detailItem('Model',d.data.model)}${detailItem('Serial',d.data.serial_number)}</dl>`+(d.data.record_kind==='SYSTEM'?compositionScopeFields(d.data):'')+field('scope','Phạm vi kiểm định theo nguồn','text')+select('result','Kết quả theo nguồn',[['PASSED','Đạt'],['FAILED','Không đạt']])+`<label class="field">Ngày cấp chứng nhận<input type="date" name="issued_on"></label><label class="field">Ngày kiểm định thực tế (nếu nguồn ghi rõ)<input type="date" name="performed_on"></label><label class="field">Ngày hết hạn theo chứng nhận<input type="date" name="expires_on"></label>`+`<label class="field">Số giấy chứng nhận<input name="number"></label><label class="field">Đơn vị kiểm định / cấp chứng nhận<input name="organization"></label>`+field('source_ref','Nguồn kết quả / căn cứ','text')+checkbox('source_checked',contextLabel('Đã đối chiếu chứng nhận với đúng thiết bị, kết quả và ngày hết hạn','Đã kiểm tra nguồn kết quả trong KIỂM THỬ'))+`<label class="field">Chọn một tệp chứng nhận đã lưu cho máy này<select name="file_ref"><option value="">Chưa có / bổ sung sau</option>${registry.documents.flatMap(doc=>doc.versions.map(v=>`<option value="${esc(doc.id+'|'+v.id)}">${esc(doc.title+' · v'+v.revision+' · '+v.safety+' / '+v.process_status)}</option>`)).join('')}</select></label><label class="field">Hoặc tải một tệp chứng nhận của máy này (PDF hoặc ảnh)<input type="file" name="cert_file" accept=".pdf,.png,.jpg,.jpeg"></label><p id="cert-file-status" role="status">Mỗi lần kiểm định của một máy gắn một tệp chứng nhận. Bản mới được lưu cùng lịch sử.</p>`+(original?field('reason','Lý do đính chính / thay thế'):'');
  }
  certDialog.innerHTML=`<form id="cert-form"><header class="dialog-head"><div><small>KIỂM ĐỊNH</small><h2 id="cert-form-title">${action==='group'?'Gán nhóm kiểm định':action==='monitor'?'Diện theo dõi':action==='confirm'?'Xác nhận hồ sơ':action==='document'?'Tải lên tài liệu':'Nhập chứng nhận kiểm định'}${contextLabel('',' · KIỂM THỬ')}</h2><p class="subtitle">${esc(d.data.device_name)} · ${esc(d.using_department_name||'Chưa có tên đơn vị')}</p></div><button type="button" class="icon-button" id="cert-close" aria-label="Đóng và giữ nội dung">×</button></header><div class="cert-body panel-body"><div class="cert-fields">${fields}</div><p class="warning-box">${contextLabel('Thao tác gửi ghi vào dữ liệu vận hành. Ghi nhận kiểm định không tự cho phép sử dụng thiết bị hoặc gỡ hạn chế sửa chữa.','Thao tác ghi dữ liệu kiểm thử, không dùng làm quyết định lâm sàng.')}</p><p id="cert-error" class="form-error" role="alert"></p></div><footer class="dialog-foot"><button type="button" id="cert-cancel">Hủy / giữ nội dung</button><button type="submit" class="btn primary">${action==='save'?'Lưu hồ sơ, chưa xác nhận':action==='document'?'Tải lên':contextLabel('Xác nhận','Xác nhận KIỂM THỬ')}</button></footer></form>`;
  const form=$('#cert-form');const defaults=action==='group'?{basis:''}:action==='monitor'?{mode:d.monitoring.mode,scopes:d.monitoring.scopes.join(', '),relationship_verified:!!d.monitoring.relationship_verified,basis:d.monitoring.basis??''}:action==='confirm'?{effective_at:new Date().toISOString()}:original?{...original.payload,file_ref:original.payload.document_id?original.payload.document_id+'|'+original.payload.version_id:''}:{};
  for(const [k,v]of Object.entries({...defaults,...saved.values})){const n=form.elements.namedItem(k);if(n&&n.type!=='file'){if(n.type==='checkbox')n.checked=v===true;else if(n.type==='datetime-local')restoreTimeInput(n,v,saved);else n.value=v??'';}}
  if(action==='group'){const selected=saved.values.inspection_groups??d.inspection_groups;for(const n of form.querySelectorAll('[name=inspection_groups]'))n.checked=selected.includes(n.value);}
  if(action==='save'&&d.data.record_kind==='SYSTEM'){const scope=saved.values.operation_scope;if(scope){form.elements.composition_scope_kind.value=scope.kind;for(const n of form.querySelectorAll('[name=composition_scope_id]'))n.checked=scope.component_ids.includes(n.value);}}
  const requiredScopes=()=>{if(action==='monitor')form.elements.scopes.required=form.elements.mode.value==='YES';if(action==='save')form.elements.scope.required=false;};requiredScopes();
  form.oninput=()=>{if(opening.busy||saved.pending)return;requiredScopes();saved.values=certCapture(form,d);workDraftKeep(saved);};form.onchange=form.oninput;
  $('#cert-cancel').onclick=$('#cert-close').onclick=()=>{if(!opening.busy&&!saved.pending)saved.values=certCapture(form,d);workDraftKeep(saved);certDialog.close();};form.onsubmit=certSubmit;workDraftLock(form,saved);if(saved.pending)$('#cert-error').textContent=workDraftNotice(saved);else if(timeDraftNotice(saved))$('#cert-error').textContent=timeDraftNotice(saved);certDialog.showModal();
}
function certCapture(form,d){const values=Object.fromEntries([...new FormData(form)].filter(([k])=>k!=='cert_file'));if(form.querySelector('[name=inspection_groups]'))values.inspection_groups=[...form.querySelectorAll('[name=inspection_groups]:checked')].map(n=>n.value);for(const k of ['relationship_verified','source_checked'])if(form.elements.namedItem(k))values[k]=form.elements.namedItem(k).checked;if(d.data.record_kind==='SYSTEM'&&form.elements.namedItem('composition_scope_kind'))values.operation_scope={kind:form.elements.composition_scope_kind.value,component_ids:[...form.querySelectorAll('[name=composition_scope_id]:checked')].map(n=>n.value)};return captureTimeInputs(form,values,C.dialog?.saved);}
async function certSubmit(e){
  e.preventDefault();const p=C.dialog;if(!p||p.busy||!flowCurrent(p.flow))return;const current=()=>flowCurrent(p.flow),form=e.target,values=p.saved.pending?p.saved.values:certCapture(form,p.d);p.saved.values=values;workDraftKeep(p.saved);p.busy=true;const button=form.querySelector('[type=submit]');button.disabled=true;workDraftLock(form,p.saved,true);let attempt;
  try{
    if(p.action==='document'){
      const file=form.elements.cert_file.files[0];
      if(!file&&!p.saved.upload)throw new Error('Chọn tài liệu để tải lên.');
      const meta=file?{simulation_ack:true,file_name:file.name,title:file.name,classification:'DOCUMENT',
        metadata:{source_ref:values.source_ref,certification_record_id:p.original.id},
        devices:[{device_id:p.d.device_id,expected_revision:p.d.registry_revision}]}:null;
      const saved=await workUpload(p.saved,file,meta,p.flow,current);
      if(!saved||!current())return;
      workDraftDone(p.saved);C.drafts.delete(p.key);certDialog.close();
      if(sessionMatches(p.flow)){
        await certificationDetail(p.d.device_id);
        toast('Đã gắn tài liệu vào bản ghi kiểm định. Tệp đang được kiểm tra.');
      }
      return;
    }
    let body=p.saved.pending;
    if(!body){
      body={device_id:p.d.device_id,request_key:crypto.randomUUID(),simulation_ack:true};
      if(p.action==='group')Object.assign(body,{groups:values.inspection_groups||[],basis:values.basis,expected_revision:p.d.inspection_group_revision});
      else if(p.action==='monitor')Object.assign(body,{mode:values.mode,scopes:values.scopes.split(',').map(s=>s.trim()).filter(Boolean),basis:values.basis,relationship_verified:form.elements.relationship_verified.checked,expected_revision:p.d.monitoring.revision});
      else if(p.action==='confirm'){const head=p.d.scopes.find(s=>s.scope===p.original.scope);Object.assign(body,{record_id:p.original.id,record_revision:p.original.revision,current_id:head?.current?.id??null,current_revision:head?.version??0,effective_at:utc7ISO(values.effective_at)});}
      else{
        const file=form.elements.namedItem('cert_file')?.files[0];let uploaded;
        if(file||p.saved.upload){uploaded=await workUpload(p.saved,file,file?{simulation_ack:true,file_name:file.name,title:file.name,classification:'DOCUMENT',metadata:{source_ref:values.source_ref},devices:[{device_id:p.d.device_id,expected_revision:p.d.registry_revision}]}:null,p.flow,current);if(!current())return;if(uploaded){p.saved.values.file_ref=uploaded.document_id+'|'+uploaded.version_id;workDraftKeep(p.saved);const status=$('#cert-file-status');if(status)status.textContent='Đã lưu đúng phiên bản; trạng thái an toàn được kiểm tra khi xác nhận.';}}
        const ref=uploaded?[uploaded.document_id,uploaded.version_id]:(values.file_ref||'').split('|');
        body.fields=Object.fromEntries(['scope','result','performed_on','issued_on','expires_on','number','organization','source_ref'].map(k=>[k,values[k]||null]));body.fields.source_checked=form.elements.source_checked.checked;if(p.d.data.record_kind==='SYSTEM')body.fields.operation_scope=readCompositionScope(form);if(ref[0])Object.assign(body.fields,{document_id:ref[0],version_id:ref[1]});if(p.original)Object.assign(body,{predecessor_id:p.original.id,reason:values.reason});
      }
    }
    if(!current())return;attempt=workDraftAttempt(p.saved,body);await api('/api/certification/action/'+p.action,attempt.body,p.flow);if(!current())return;workDraftDone(p.saved);C.drafts.delete(p.key);certDialog.close();await certificationPage();if(!sessionMatches(p.flow))return;await certificationDetail(p.d.device_id);toast(p.action==='save'?'Đã lưu hồ sơ; chưa xác nhận hiệu lực.':contextLabel('Đã ghi xác nhận vào dữ liệu vận hành.','Đã xác nhận trong KIỂM THỬ.'));
  }catch(error){if(!current())return;if(attempt)workDraftFailed(p.saved,error,attempt.wasUncertain);const errorNode=$('#cert-error');if(errorNode)errorNode.textContent=error.message+' '+workDraftNotice(p.saved);if(!p.saved.pending&&error.status===409){p.conflict=true;if(errorNode)errorNode.textContent+=' Đóng rồi mở lại để đối chiếu hồ sơ hiện hành trước khi gửi.';}}
  finally{p.busy=false;if(current()){button.disabled=!!p.conflict;workDraftLock(form,p.saved);}}
}
$('#actor')?.addEventListener('change',()=>{certDialog.close();certCloseDetail();C.detail=null;C.dialog=null;C.workspace=null;},true);
document.addEventListener('visibilitychange',()=>{
  if(document.hidden||!S.current||!['department','certification'].includes(S.page))return;
  if(S.page==='certification'&&(certDialog.open||certDetailDialog.open||C.workspace?.view==='objects'))return;
  render();
});
setInterval(async()=>{if(!S.current||!['department','certification'].includes(S.page)||certDialog.open||certDetailDialog.open||departmentDialog.open||C.workspace)return;try{const r=await api('/api/certification/calendar');const last=C.today;C.today=r.today;if(last&&last!==r.today)await render();}catch(_){}},30000);
