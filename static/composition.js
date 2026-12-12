'use strict';
const componentLabels={name:'Tên thành phần',model:'Model',manufacturer:'Hãng',country_of_origin:'Xuất xứ',unit:'Đơn vị tính',quantity:'Số lượng đã đối soát',quantity_raw:'Số lượng nguồn nguyên văn',source_ref:'Nguồn thành phần',quantity_reconciliation_ref:'Căn cứ giải quyết sai khác số lượng',change_reason:'Lý do thay đổi / ngừng'};
function compositionPanel(data){
  if(data?.record_kind!=='SYSTEM')return '';
  return `<section class="panel panel-body"><h2>Thành phần hệ thống</h2><p>Căn cứ cấu thành: ${esc(data.composition_source_ref??'Chưa xác nhận')}</p><p class="mini-info">Mỗi dòng có thể gồm nhiều thiết bị. Mã tài sản và Mã BHXH thuộc hồ sơ hệ thống; tài chính và tài liệu dùng chung hồ sơ này.</p><div class="table-wrap"><table><thead><tr><th>Thành phần / Model</th><th>Số lượng nguồn / đối soát</th><th>Serial theo nguồn</th><th>Nguồn / trạng thái</th></tr></thead><tbody>${(data.components??[]).map(c=>`<tr><td>${esc(c.name)}<small>${esc(c.model??'')} · ${esc(c.manufacturer??'')} · ${esc(c.country_of_origin??'')}</small></td><td>${esc(c.quantity_raw??'Chưa có')} / ${esc(c.quantity??'Chưa xác nhận')} ${esc(c.unit??'')}</td><td class="raw-code">${esc(c.serials.join('\n'))}</td><td>${esc(c.source_ref??'Chưa có')}<small>${c.active?'Hiện hành':'Đã ngừng'} · ${c.verification_status==='VERIFIED'?'Đã đối soát':'Cần đối soát'}</small>${c.quantity_reconciliation_ref?`<small>${esc(c.quantity_reconciliation_ref)}</small>`:''}${c.change_reason?`<small>${esc(c.change_reason)}</small>`:''}</td></tr>`).join('')}</tbody></table></div></section>`;
}
function componentRow(c={}){
  return `<fieldset class="system-component" data-original="${esc(JSON.stringify(c))}"><legend>${esc(c.name??'Thành phần mới')}</legend><div class="registry-fields-grid">${Object.entries(componentLabels).map(([k,label])=>`<label class="field">${label}<input data-component-field="${k}" value="${esc(c[k]??'')}" ${k==='quantity'?'type="number" min="1" step="1"':k==='name'?'required':''}></label>`).join('')}</div><label class="field">Serial nguyên văn · một dòng cho mỗi serial<textarea data-component-field="serials" rows="2">${esc((c.serials??[]).join('\n'))}</textarea></label><label class="check-field"><input data-component-field="verification_status" type="checkbox" ${c.verification_status==='VERIFIED'?'checked':''}> Đã đối chiếu nguồn, số lượng và serial</label><label class="check-field"><input data-component-field="active" type="checkbox" ${c.active===false?'':'checked'} ${c.active===false?'disabled':''}> Hiện hành · bỏ chọn để ghi ngừng, bắt buộc lý do</label>${c.component_id?'':'<button type="button" class="btn secondary small" data-remove-component>Bỏ dòng mới chưa lưu</button>'}</fieldset>`;
}
function compositionEditor(data){
  const system=data.record_kind==='SYSTEM';
  return `<section id="composition-editor"><label class="check-field"><input name="system_asset" type="checkbox" ${system?'checked disabled':''}> Đây là tài sản dạng hệ thống theo nguồn</label><div id="composition-fields" ${system?'':'hidden'}><p class="mini-info">Không tự tạo mã cho thành phần. Sửa nội dung đã đối soát sẽ yêu cầu đối soát lại ở phiên bản tiếp theo. Thành phần đã lưu chỉ được ghi ngừng có lý do.</p><label class="field">Căn cứ quan hệ hệ thống–thành phần<input name="composition_source_ref" value="${esc(data.composition_source_ref??'')}"></label><div id="system-components">${(data.components??[]).map(componentRow).join('')}</div><button type="button" id="add-system-component" class="btn secondary">＋ Thành phần</button></div></section>`;
}
function bindCompositionEditor(form){
  const toggle=form.elements.system_asset,fields=form.querySelector('#composition-fields');
  if(!toggle)return;
  const update=()=>{fields.hidden=!toggle.checked;fields.querySelectorAll('input,textarea,button').forEach(n=>{if(n.dataset.componentField==='active'&&JSON.parse(n.closest('fieldset').dataset.original).active===false)return;n.disabled=!toggle.checked;});};
  toggle.onchange=update;update();
  const bind=()=>form.querySelectorAll('[data-remove-component]').forEach(b=>b.onclick=()=>b.closest('fieldset').remove());
  form.querySelector('#add-system-component').onclick=()=>{form.querySelector('#system-components').insertAdjacentHTML('beforeend',componentRow());bind();};bind();
}
function readComposition(form){
  if(!form.elements.system_asset?.checked)return {};
  const components=[...form.querySelectorAll('.system-component')].map(row=>{
    const old=JSON.parse(row.dataset.original),c={};if(old.component_id)c.component_id=old.component_id;
    for(const k of Object.keys(componentLabels)){
      const value=row.querySelector(`[data-component-field="${k}"]`).value;
      if(k==='quantity'){if(value&&!/^\d+$/.test(value))throw new Error('Số lượng thành phần cần số nguyên dương.');c[k]=value?Number(value):null;if(c[k]!==null&&!Number.isSafeInteger(c[k]))throw new Error('Số lượng vượt giới hạn nhập chính xác; cần đối soát nguồn.');}
      else c[k]=value===String(old[k]??'')?(old[k]??null):(value||null);
    }
    const serials=row.querySelector('[data-component-field="serials"]').value;
    c.serials=serials===(old.serials??[]).join('\n')?(old.serials??[]):serials.split('\n');
    c.verification_status=row.querySelector('[data-component-field="verification_status"]').checked?'VERIFIED':'PENDING';
    c.active=row.querySelector('[data-component-field="active"]').checked;return c;
  });
  return {record_kind:'SYSTEM',composition_source_ref:form.elements.composition_source_ref.value||null,components};
}
function compositionScopeFields(data){
  if(data?.record_kind!=='SYSTEM')return '';
  return `<fieldset class="composition-scope"><legend>Phạm vi theo hồ sơ nguồn</legend><label class="field">Phạm vi công việc<select name="composition_scope_kind" required><option value="">Chọn rõ phạm vi</option><option value="SYSTEM">Toàn hệ thống</option><option value="COMPONENTS">Các dòng / nhóm thành phần được chọn</option></select></label><p class="mini-info">Chọn dòng có số lượng lớn hơn 1 nghĩa là cả nhóm trên dòng đó. Chứng nhận một thành phần không xác nhận toàn hệ thống.</p>${(data.components??[]).filter(c=>c.active).map(c=>`<label class="check-field"><input name="composition_scope_id" value="${esc(c.component_id)}" type="checkbox"> ${esc(c.name)} · ${esc(c.quantity??'Chưa xác nhận')} ${esc(c.unit??'')} · ${esc(c.model??'')}</label>`).join('')}</fieldset>`;
}
function readCompositionScope(form){
  if(!form.elements.namedItem('composition_scope_kind'))return undefined;
  const kind=form.elements.composition_scope_kind.value,ids=[...form.querySelectorAll('[name=composition_scope_id]:checked')].map(n=>n.value);
  if(!kind||kind==='COMPONENTS'&&!ids.length||kind==='SYSTEM'&&ids.length)throw new Error('Chọn rõ toàn hệ thống (không đánh dấu thành phần) hoặc các dòng thành phần.');
  return {kind,component_ids:ids};
}
function compositionScopeSummary(snapshot){
  if(!snapshot)return '<p class="mini-info">Phạm vi thành phần chưa được ghi nhận trong hồ sơ này.</p>';
  return `<p class="mini-info">Phạm vi đã lưu: ${snapshot.kind==='SYSTEM'?'Toàn hệ thống':'Các dòng / nhóm thành phần'} · phiên bản hồ sơ ${esc(snapshot.registry_revision)} · ${snapshot.components.map(c=>`${esc(c.name)} (${esc(c.quantity)} ${esc(c.unit??'')})`).join('; ')}</p>`;
}
