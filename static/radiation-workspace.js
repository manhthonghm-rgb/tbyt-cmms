'use strict';
function radiationRoomCells(room,today){
 const records=room.certificates||[],dates=[],labels=[],expiries=[];
 for(const record of records){
  const p=record.certificate||{},days=p.expires_on?Math.round((Date.parse(p.expires_on)-Date.parse(today))/86400000):null;
  const complete=record.file_ready&&!record.date_order_warning&&p.number&&p.organization&&(p.issued_on||p.performed_on)&&Number.isInteger(days);
  dates.push(esc(certDateText(p).replace('Kiểm định:','Kiểm xạ:')));
  if(complete&&p.result==='PASSED')expiries.push(p.expires_on);
  const failed=p.result==='FAILED',dated=complete&&p.result==='PASSED';
  const text=failed?'Không đạt':dated?(days<0?'Quá hạn · '+Math.abs(days)+' ngày':days===0?'Đến hạn hôm nay':'Đạt theo hồ sơ · còn '+days+' ngày'):'Cần đối soát';
  labels.push(`<span class="badge ${failed||dated&&days<0?'red':dated&&days>0?'teal':'amber'}">Kiểm xạ: ${esc(text)}</span>`);
 }
 return `<td data-label="Ngày trên hồ sơ">${dates.join('<br>')||'Chưa ghi nhận ngày'}</td><td data-label="Hạn gần nhất">${esc(inspectionDay(expiries.sort()[0]||'Chưa đủ hồ sơ'))}</td><td data-label="Nhãn kiểm định"><span class="inspection-labels">${labels.join('')||'<span class="badge amber">Kiểm xạ: Chưa ghi nhận</span>'}</span></td>`;
}
async function radiationWorkspace(panel='devices',fromPanel=panel){
 C.workspace={view:'radiation',panel};
 const actor=S.current?.id,view=S.viewSeq=(S.viewSeq||0)+1;
 const r=await api('/api/inspection-objects/radiation-overview');
 if(view!==S.viewSeq||actor!==S.current?.id)return;
 const links=r.rooms.reduce((n,room)=>n+room.device_ids.length,0);
 $('#main').innerHTML=head('1. Kiểm định & kiểm xạ bức xạ','Thiết bị và phòng / khu vực liên quan',inspectionCreateButton('radiation'))+`<section class="panel"><div class="panel-body"><p>Một chức năng chung để tra cứu máy và phòng. Chứng chỉ kiểm định của máy, biên bản kiểm xạ và thời hạn được theo dõi riêng.</p><div class="actions"><button id="radiation-back">Các nhóm kiểm định khác</button>${can('cert_manage')?'<button id="radiation-add-room">Thêm phòng / khu vực và liên kết máy</button>':''}<button id="radiation-refresh">Làm mới</button></div><div class="inspection-stats"><div class="inspection-status"><span>Thiết bị bức xạ</span><strong>${r.devices.length}</strong></div><div class="inspection-status"><span>Phòng / khu vực</span><strong>${r.rooms.length}</strong></div><div class="inspection-status"><span>${r.active_only?'Liên kết đang theo dõi':'Liên kết trong hồ sơ'}</span><strong>${links}</strong></div></div><div class="actions inspection-tabs" role="tablist" aria-label="Hồ sơ bức xạ" data-active="${panel}" data-from="${fromPanel}"><button id="radiation-tab-devices" data-radiation-tab="devices" role="tab" tabindex="${panel==='devices'?0:-1}" aria-controls="radiation-records" aria-selected="${panel==='devices'}">Kiểm định thiết bị bức xạ</button><button id="radiation-tab-rooms" data-radiation-tab="rooms" role="tab" tabindex="${panel==='rooms'?0:-1}" aria-controls="radiation-records" aria-selected="${panel==='rooms'}">Kiểm xạ bức xạ</button></div><details class="inspection-guidance"><summary>Liên kết máy di động và khu vực</summary><p class="mini-info">Máy di động cũng theo dõi kiểm xạ khu vực sử dụng, có thể liên kết nhiều khu vực; mỗi khu vực có biên bản riêng. Một phòng có thể liên kết nhiều máy. Liên kết theo hồ sơ không thay thế xác nhận vị trí sử dụng. ${r.active_only?'Bảng này chỉ hiển thị liên kết đang theo dõi; liên kết đã kết thúc vẫn xem trong lịch sử hồ sơ khu vực.':''} Chưa có liên kết không tự đồng nghĩa không đạt kiểm định.</p></details><label class="field">Tìm tên, mã, model, serial hoặc cơ sở <input id="radiation-search" type="search" maxlength="120"></label><div id="radiation-records" class="table-wrap inspection-table-wrap" role="tabpanel" aria-labelledby="radiation-tab-${panel}"></div></div></section>`;
 const devices=new Map(r.devices.map(d=>[d.device_id,d])),areasByDevice=new Map();
 for(const room of r.rooms)for(const id of room.device_ids){if(!areasByDevice.has(id))areasByDevice.set(id,[]);areasByDevice.get(id).push(room);}
 const deviceButton=d=>`<button class="asset-link" data-cert-device="${esc(d.device_id)}">${esc(d.name)} · ${esc(d.code||'Chưa có mã')}</button>`;
 const roomButton=room=>`<button class="asset-link" data-radiation-room="${esc(room.id)}">${esc(room.name)}</button>`;
 const deviceCells=d=>{
  const s=d.certification||{},dates=(d.record_dates||[]).map(x=>esc((x.scope?x.scope+': ':'')+certDateText(x.payload)+(x.confirmed?'':' · Chưa xác nhận')));
  return `<td data-label="Ngày trên hồ sơ">${dates.join('<br>')||'Chưa ghi nhận ngày'}</td><td data-label="Hạn gần nhất">${esc(certExpiryText(s))}</td><td data-label="Nhãn kiểm định">${certBadge(s)}</td>`;
 };
 function renderRows(){
  const q=inspectionFold($('#radiation-search').value.trim());
  const match=x=>[x.name,x.code,x.model,x.serial,x.site].some(v=>inspectionFold(v).includes(q));
  const body=panel==='devices'?r.devices.filter(match).map(d=>{
   const rooms=areasByDevice.get(d.device_id)||[];
   return `<tr><td data-label="Thiết bị"><strong>${esc(d.name)}</strong><small>${esc(d.code||'Chưa có mã')} · ${esc(d.site)} · Model: ${esc(d.model||'Chưa có')} · Serial: ${esc(d.serial||'Chưa có')}</small></td><td data-label="Phòng / khu vực">${rooms.map(roomButton).join(' ')||'Chưa có liên kết phòng / khu vực'}</td>${deviceCells(d)}<td data-label="Thao tác"><button class="btn secondary" data-cert-device="${esc(d.device_id)}">Hồ sơ kiểm định máy</button></td></tr>`;
  }).join(''):r.rooms.filter(match).map(room=>`<tr><td data-label="Phòng / khu vực"><strong>${esc(room.name)}</strong><small>${esc(room.code||'Chưa có mã')} · ${esc(room.site)}</small></td><td data-label="Thiết bị liên kết">${room.device_ids.map(id=>deviceButton(devices.get(id))).join(' ')||'Chưa có máy liên kết trong phạm vi quyền'}</td>${radiationRoomCells(room,r.today)}<td data-label="Thao tác"><button class="btn secondary" data-radiation-room="${esc(room.id)}">Hồ sơ kiểm xạ bức xạ</button></td></tr>`).join('');
  $('#radiation-records').innerHTML=`<table class="inspection-table"><thead><tr><th>${panel==='devices'?'Thiết bị bức xạ':'Phòng / khu vực'}</th><th>${panel==='devices'?'Phòng / khu vực liên kết':'Thiết bị liên kết'}</th><th>NGÀY TRÊN HỒ SƠ</th><th>HẠN GẦN NHẤT</th><th>NHÃN KIỂM ĐỊNH</th><th>Hồ sơ riêng</th></tr></thead><tbody>${body||'<tr><td colspan="6">Chưa có hồ sơ phù hợp trong phạm vi quyền.</td></tr>'}</tbody></table><p class="mini-info">Ngày trên hồ sơ giữ ngày cấp và ngày thực hiện riêng. Hạn gần nhất của máy lấy từ chứng nhận đã xác nhận, đủ hồ sơ; ngày của bản chưa xác nhận được ghi rõ. Kiểm xạ lấy từ chứng chỉ khu vực đang theo dõi, đủ thông tin và tệp sẵn sàng; không thay đổi trạng thái xác nhận kiểm định máy.</p>`;
  bindCertLinks(true);
  document.querySelectorAll('[data-radiation-room]').forEach(b=>b.onclick=()=>inspectionObjectsPage('ROOM',b.dataset.radiationRoom,true).catch(e=>toast(e.message,true)));
 }
 renderRows();$('#radiation-search').oninput=renderRows;
 const create=$('[data-inspection-create]');if(create)create.onclick=()=>inspectionCreateMenu('radiation',create);
 $('#radiation-back').onclick=()=>inspectionOpenGroup('all').catch(e=>toast(e.message,true));
 $('#radiation-refresh').onclick=()=>radiationWorkspace(panel).catch(e=>toast(e.message,true));
 if($('#radiation-add-room'))$('#radiation-add-room').onclick=()=>inspectionObjectsPage('ROOM','',true).catch(e=>toast(e.message,true));
 const tabs=[...document.querySelectorAll('[data-radiation-tab]')];
 tabs.forEach((button,index)=>{
  button.onclick=async event=>{
   const next=button.dataset.radiationTab,keyboard=event?.detail===0,activationView=(S.viewSeq||0)+1;
   try{await radiationWorkspace(next,keyboard?next:panel);
    if(activationView===S.viewSeq&&actor===S.current?.id&&C.workspace?.view==='radiation'&&C.workspace.panel===next)document.getElementById('radiation-tab-'+next)?.focus({preventScroll:true});
   }catch(error){if(actor===S.current?.id)toast(error.message,true);}
  };
  button.onkeydown=event=>{
   const next=event.key==='Home'?0:event.key==='End'?tabs.length-1:event.key==='ArrowRight'?(index+1)%tabs.length:event.key==='ArrowLeft'?(index+tabs.length-1)%tabs.length:null;
   if(next===null)return;event.preventDefault();tabs.forEach((tab,i)=>tab.tabIndex=i===next?0:-1);tabs[next].focus();
  };
 });
}
