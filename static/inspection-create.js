'use strict';
function inspectionCreateMenu(group='all',opener){
 if(C.filters.as_of)return;
 const groups=certGroups[group]?[[group,certGroups[group]]]:Object.entries(certGroups),content=document.createElement('section');
 content.className='inspection-create-menu';content.hidden=true;
 content.innerHTML='<p>Chọn hồ sơ phù hợp. Với máy đã có, lập hồ sơ trên đúng thiết bị để giữ chung chứng chỉ và lịch sử.</p>'+groups.map(([id,title])=>`<section><h3>${esc(title)}</h3><div class="actions">${can('cert_write')?`<button type="button" class="btn primary" data-create-kind="certificate" data-create-group="${id}">Lập hồ sơ cho thiết bị đã có</button>`:''}${can('asset_edit')&&can('cert_manage')?`<button type="button" class="btn secondary" data-create-kind="device" data-create-group="${id}">Thêm thiết bị mới</button>`:''}${can('cert_manage')&&inspectionObjectsAvailable()&&id!=='medical'?`<button type="button" class="btn secondary" data-create-kind="${id==='radiation'?'ROOM':'INSTRUMENT'}" data-create-group="${id}">${id==='radiation'?'Thêm phòng / khu vực':'Thêm dụng cụ / hạng mục ngoài TBYT'}</button>`:''}</div></section>`).join('');
 document.body.append(content);workspaceBorrow(content,'Tạo mới hồ sơ kiểm định',opener,{onClose:()=>content.remove()});
 const actor=S.current?.id,view=S.viewSeq;
 content.querySelectorAll('[data-create-kind]').forEach(button=>button.onclick=async()=>{
  if(actor!==S.current?.id||view!==S.viewSeq)return;
  const kind=button.dataset.createKind,selected=button.dataset.createGroup;workspaceCloseAll();
  try{
   if(kind==='certificate')return inspectionNewCertificate(selected,opener);
   if(kind==='device'){
    if(!can('asset_edit')||!can('cert_manage'))throw new Error('Cần quyền thêm thiết bị và quản lý nhóm kiểm định');
    const [catalogs,options]=await Promise.all([api('/api/registry/catalogs'),api('/api/registry/filter-options')]);
    if(actor!==S.current?.id||view!==S.viewSeq)return;
    R.catalogs=catalogs;R.filterOptions=options;R.detail=null;R.returnPage='registry';registryForm(null,selected);return;
   }
   if(!can('cert_manage')||!inspectionObjectsAvailable())throw new Error('Chưa có quyền tạo hồ sơ tại môi trường này');
   const targetView=(S.viewSeq||0)+1;await inspectionObjectsPage(kind,'',kind==='ROOM',kind==='INSTRUMENT'?selected:'');
   if(targetView!==S.viewSeq||actor!==S.current?.id||C.workspace?.view!=='objects'||C.workspace.kind!==kind)return;
   const form=$('#obj-create');if(!form?.workspaceLauncher)throw new Error('Chưa mở được biểu mẫu tạo mới');
   form.workspaceLauncher.click();
  }catch(error){if(actor===S.current?.id)toast(error.message,true);}
 });
}
function inspectionNewCertificate(group,opener){
 if(!certGroups[group]||!can('cert_write')||C.filters.as_of)return;
 const form=document.createElement('form');form.id='inspection-select-device';form.className='inspection-form';form.hidden=true;
 form.innerHTML=`<p>${esc(certGroups[group])}</p><label class="field">Tìm tên, mã, model hoặc serial<input name="q" type="search" maxlength="120"></label><button type="button" class="btn secondary" id="inspection-find-device">Tìm thiết bị</button><label class="field">Thiết bị đã có<select name="device_id" required><option value="">Tìm và chọn thiết bị</option></select></label><p role="status" class="mini-info"></p><button type="submit" class="btn primary">Lập hồ sơ kiểm định</button>`;
 document.body.append(form);workspaceBorrow(form,'Chọn thiết bị để lập hồ sơ',opener,{onClose:()=>form.remove()});
 const actor=S.current?.id,view=S.viewSeq,current=()=>actor===S.current?.id&&view===S.viewSeq&&form.isConnected&&form.closest('dialog')?.open;
 const search=form.querySelector('#inspection-find-device'),choice=form.elements.device_id,status=form.querySelector('[role=status]');let request=0,rows=[];
 const find=async()=>{
  const seq=++request;search.disabled=true;choice.disabled=true;
  try{
   const r=await api('/api/certification/devices?'+new URLSearchParams({inspection_group:group,q:form.elements.q.value.trim(),limit:50}));
   if(!current()||seq!==request)return;rows=r.rows;
   choice.innerHTML='<option value="">Chọn đúng thiết bị</option>'+rows.map(d=>`<option value="${esc(d.device_id)}">${esc(d.data.device_name)} · ${esc(d.data.asset_code||'Chưa có mã')} · ${esc(d.data.model||'')} · ${esc(d.data.serial_number||'')}</option>`).join('');
   status.textContent=r.total>50?'Có hơn 50 kết quả; nhập mã hoặc serial để thu hẹp.':`Có ${r.total} thiết bị trong phạm vi quyền.`;
  }catch(error){if(current()&&seq===request){rows=[];choice.innerHTML='<option value="">Chưa tải được thiết bị</option>';status.textContent=error.message;}}
  finally{if(current()&&seq===request){search.disabled=false;choice.disabled=false;}}
 };
 search.onclick=find;
 form.onsubmit=async event=>{
  event.preventDefault();if(!current())return;
  const id=choice.value;if(choice.disabled||!rows.some(d=>d.device_id===id)){status.textContent='Chọn đúng thiết bị đã tải trong nhóm.';return;}
  workspaceCloseAll();
  try{await certificationDetail(id,null);if(actor===S.current?.id&&view===S.viewSeq&&C.detail?.device_id===id&&certDetailDialog.open&&!C.detail.historical_read_only&&!C.detail.lifecycle?.operational_blocker)await certOpen('save');}
  catch(error){if(actor===S.current?.id)toast(error.message,true);}
 };
 find();
}
