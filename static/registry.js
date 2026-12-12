'use strict';
const R={offset:0,returnPage:'registry',filters:{},filterOptions:{},catalogs:[],rows:[],detail:null,preview:null,formKey:null,action:null};
const labels={asset_code:'Mã tài sản · nguyên văn',bhxh_code:'Mã BHXH · nguyên văn',device_name:'Tên thiết bị',country_of_origin:'Xuất xứ',standard_device_name:'Tên thiết bị theo định mức',standard_name_source_ref:'Căn cứ tên theo định mức',site:'Cơ sở',model:'Model',serial_number:'Serial',manufacturer:'Hãng sản xuất',device_unit:'Đơn vị tính',device_quantity:'Số lượng hồ sơ · cố định 1',commissioned_year:'Năm đưa vào sử dụng',device_location:'Vị trí thiết bị',operating_condition:'Tình trạng ghi nhận',verification_ref:'Căn cứ đối chiếu hai mã',source_ref:'Nguồn đối chiếu',formation_source:'Nguồn hình thành',notes:'Ghi chú',managing_department_id:'Đơn vị quản lý',using_department_id:'Đơn vị sử dụng',responsible_person_id:'Người phụ trách · không phải người ký'};
const raw=v=>`<span class="raw-code">${esc(v??'Chưa có')}</span>`;
const registryConfirmedState=()=>S.operational?'CONFIRMED':'CONFIRMED_SIM';
const registryStateLabel=s=>s==='CANCELLED'?'Đã hủy nháp · có thể khôi phục':s==='CONFIRMED'?'Đã chốt hồ sơ':s==='CONFIRMED_SIM'?'Đã chốt mô phỏng':'Nháp · chưa chốt hồ sơ';
const regState=s=>`<span class="badge ${['CONFIRMED','CONFIRMED_SIM'].includes(s)?'teal':'amber'}">${esc(registryStateLabel(s))}</span>`;
function siteOptions(choices,value=''){const items=[...choices];if(value&&!items.some(c=>c.value===value))items.push({value,label:value});return items.map(c=>`<option value="${esc(c.value)}" ${c.value===value?'selected':''}>${esc(c.label)}</option>`).join('')}
function registrySiteField(value){return S.operational?`<input name="site" value="${esc(value??'')}" list="registry-site-options" required aria-describedby="site-entry-note"><datalist id="registry-site-options">${siteOptions(R.filterOptions.site||[],value)}</datalist><small id="site-entry-note">Nhập đúng tên/mã cơ sở theo nguồn hoặc chọn gợi ý từ hồ sơ trong quyền xem. Không tự chọn mặc định; tên mới không tạo quyền truy cập.</small>`:`<select name="site" required><option value="">Chọn cơ sở kiểm thử</option>${siteOptions([{value:'CS1',label:'CS1'},{value:'CS2',label:'CS2'}],value)}</select>`}
function options(kind,value,activeOnly=false){return R.catalogs.filter(c=>c.kind===kind&&(!activeOnly||c.selectable||c.id===value)).map(c=>`<option value="${esc(c.id)}" ${c.id===value?'selected':''}>${esc(c.name)} · ${esc(c.code??(c.kind==='person'?c.data.title:'nhóm không mã'))} · ${esc(c.id.slice(-8))}${c.selectable?'':' · ngừng chọn mới'}</option>`).join('')}
function rf(name,value='',type='text',requiredField=false,label=labels[name]||name){return `<label class="field"><span class="registry-field-label">${esc(label)}</span>${name==='device_quantity'?'<input name="device_quantity" type="number" value="1" readonly aria-describedby="quantity-policy-note">':name.endsWith('_id')&&['managing_department_id','using_department_id','responsible_person_id'].includes(name)?`<select name="${name}"><option value="">Chưa liên kết</option>${options(name==='responsible_person_id'?'person':'department',value,true)}</select>`:name==='site'?registrySiteField(value):['asset_code','bhxh_code','notes'].includes(name)?`<textarea class="${name==='notes'?'':'raw-input'}" name="${name}" ${requiredField?'required':''} rows="${name==='notes'?3:1}">${esc(value??'')}</textarea>`:`<input name="${name}" type="${type}" value="${esc(value??'')}" ${requiredField?'required':''}>${type==='datetime-local'?'<small>Giờ Việt Nam (UTC+7)</small>':''}`}</label>`}
const quantityLabels={SOURCE_QUANTITY_MISSING:'Nguồn chưa có số lượng',SOURCE_QUANTITY_ONE:'Nguồn ghi 1 · chưa kiểm kê',SOURCE_QUANTITY_DIFFERENT:'Số lượng nguồn khác 1 · chờ đối soát',SOURCE_QUANTITY_INVALID:'Số lượng nguồn không hợp lệ · chờ đối soát',MANUAL_POLICY_ONE:'Hồ sơ mới theo quy tắc 1'};
const quantityLabel=q=>quantityLabels[q]||q;

function registryFinanceYear(instant=new Date()){return new Intl.DateTimeFormat('en-US',{timeZone:'Asia/Ho_Chi_Minh',year:'numeric'}).format(instant)}
function registryQuantityCell(row){return esc(row.data.device_quantity)}
function registryMoney(value,currency){if(value==null)return 'Chưa đủ dữ liệu';const [whole,decimal]=String(value).split('.');return esc(whole.replace(/\B(?=(\d{3})+(?!\d))/g,'.')+(decimal?','+decimal.replace(/0+$/,''):'')).replace(/,$/,'')+(currency?' '+esc(currency):'')}
function registryFinancePanel(d){const f=d.finance;if(!f)return '';const p=f.input||{},c=f.calculation;return `<section class="panel" id="reg-accounting"><div class="panel-head"><h2>Nguyên giá và khấu hao lũy kế</h2>${f.can_edit?'<button id="reg-finance-edit" class="btn secondary small">Nhập / sửa nguyên giá</button>':''}</div><div class="panel-body"><p class="mini-info">12,5% nguyên giá mỗi năm; số năm = năm chốt − năm đưa vào sử dụng. Từ 8 năm còn 0. Kết quả tính chưa phải phê duyệt kế toán; số lượng không làm thay đổi tiền.</p>${!f.available?'<p class="warning-box">Chưa mở chức năng nhập nguyên giá; cần migration có sao lưu.</p>':''}<label class="field">Năm chốt khấu hao<input id="reg-finance-year" type="number" min="1000" max="9999" step="1" value="${esc(c.as_of_year)}"></label><dl class="detail-grid">${detailItem('Năm đưa vào sử dụng',d.data.commissioned_year??'Chưa có')}${detailItem('Nguyên giá',registryMoney(p.original_cost,p.currency))}${detailItem('Khấu hao lũy kế',registryMoney(c.accumulated_depreciation,p.currency))}${detailItem('Giá trị còn lại',registryMoney(c.remaining_value,p.currency))}${detailItem('Phạm vi tiền',p.value_scope==='SOURCE_LINE'?'Theo dòng nguồn':p.value_scope==='PER_DEVICE'?'Theo từng thiết bị':'Chưa rõ')}${detailItem('Căn cứ nguyên giá',p.source_ref??'Chưa có')}${detailItem('Xác nhận đầu vào',p.status==='USER_CONFIRMED_ACCOUNTING_BASIS'?'Người nhập xác nhận đã đối chiếu căn cứ kế toán':'Chưa xác nhận')}</dl>${c.status!=='CALCULATED'?`<p role="status">${esc(c.message||'Chưa đủ nguyên giá đã xác nhận và năm đưa vào sử dụng.')}</p>`:''}<details><summary>Lịch sử nguyên giá</summary>${(f.versions||[]).map(v=>`<p>v${v.revision} · ${esc(recordTime(v.recorded_at))} · ${esc(v.reason)}</p><pre>${esc(JSON.stringify(displayRecordData(v.input),null,2))}</pre>`).join('')||'<p>Chưa có phiên bản.</p>'}</details></div></section>`}
function bindRegistryFinance(d){const year=$('#reg-finance-year');if(year)year.onchange=()=>{if(!year.reportValidity()||!/^[1-9][0-9]{3}$/.test(year.value))return;R.filters.as_of_year=year.value;registryDetail(d.device_id,false).catch(e=>toast(e.message,true))};const edit=$('#reg-finance-edit');if(edit)edit.onclick=()=>registryFinanceForm(d)}
function registryFinanceForm(d){if(!d.finance?.can_edit||d.state==='CANCELLED')return;const p=d.finance.input||{};regModal('finance-save','Nguyên giá theo căn cứ kế toán',`<p class="mini-info">Nhập số thập phân nguyên văn, dùng dấu chấm cho phần lẻ. Để trống nguyên giá để ghi nhận thiếu dữ liệu; số 0 có căn cứ là giá trị hợp lệ. Nguồn Excel/cache không tự được xác nhận. Phiên bản cũ được giữ.</p>${rf('original_cost',p.original_cost??'','text',false,'Nguyên giá')}${rf('currency',p.currency??'','text',false,'Tiền tệ (VD: VND)')}<label class="field">Phạm vi giá trị<select name="value_scope"><option value="">Chưa rõ</option><option value="SOURCE_LINE" ${p.value_scope==='SOURCE_LINE'?'selected':''}>Theo dòng nguồn</option><option value="PER_DEVICE" ${p.value_scope==='PER_DEVICE'?'selected':''}>Theo từng thiết bị</option></select></label>${rf('source_ref',p.source_ref??'','text',false,'Căn cứ kế toán của nguyên giá')}<label class="check-field"><input name="accounting_basis_confirmed" type="checkbox"> Tôi đã đối chiếu nguyên giá, tiền tệ và phạm vi với căn cứ kế toán nêu trên.</label>${rf('reason','','text',true,'Lý do ghi nhận / sửa nguyên giá')}`)}
function registryFinancePayload(p,form,body){return {...body,device_id:p.detail.device_id,expected_revision:p.detail.revision,finance_revision:p.detail.finance.revision,reason:form.elements.reason.value,input:{original_cost:form.elements.original_cost.value===''?null:form.elements.original_cost.value,currency:form.elements.currency.value||null,value_scope:form.elements.value_scope.value||null,source_ref:form.elements.source_ref.value||null,accounting_basis_confirmed:form.elements.accounting_basis_confirmed.checked}}}

function regFilterQuery(){
  const filters={...R.filters};
  if(['PENDING','DISPOSED'].includes(filters.lifecycle_category))delete filters.lifecycle_category;
  if(filters.state!=='CANCELLED'&&!filters.lifecycle_category)filters.lifecycle_category='MANAGED';
  return new URLSearchParams(filters).toString();
}
function regFilterChoices(name,value){
  const choices=R.filterOptions[name]||[];
  const active=value&&!choices.some(choice=>choice.value===value)?`<option value="${esc(value)}" selected>Đang áp dụng</option>`:'';
  return '<option value="">Tất cả</option>'+active+choices.map(c=>
    `<option value="${esc(c.value)}" ${c.value===value?'selected':''}>${esc(c.label)}</option>`).join('');
}
function regFilterSelect(name,label){
  const key=name==='operating_condition'?'operating_condition_filter':name;
  return `<label class="field">${esc(label)}<select name="${name}" data-reg-options>${regFilterChoices(name,R.filters[key])}</select></label>`;
}
function regFilterCell(row,name){return esc(row.filter_details[name].label)+(name==='operating_condition'&&row.lifecycle?`<small>${esc(row.lifecycle.label)}${row.lifecycle.operational_blocker?' · Dừng sử dụng':''}</small>`:'')}
function applyRegistryFilters(form){
  const values=Object.fromEntries([...new FormData(form)].filter(([,v])=>v!==''));
  if('operating_condition' in values){values.operating_condition_filter=values.operating_condition;delete values.operating_condition;}
  R.filters=values;R.offset=0;
  registryPage().catch(e=>toast(e.message,true));
}
function registryPage(){
  if(S.registryId)return registryDetail(S.registryId,false);
  if(S.legacyAssetId)return registryOpenAsset(S.legacyAssetId,false);
  const actor=S.current?.id;
  const endpoint='/api/registry/page?'+regFilterQuery()+'&offset='+R.offset+'&limit=50&include_finance=0';
  if(R.listRead?.endpoint===endpoint&&R.listRead.actor===actor&&R.listRead.view===S.viewSeq)return R.listRead.promise;
  const keepOptions=R.listView===S.viewSeq&&R.listActor===actor&&R.optionsReady;
  const view=S.viewSeq=(S.viewSeq||0)+1;
  const read={endpoint,actor,view};
  R.listRead=read;
  read.promise=loadRegistryPage(endpoint,view,actor,keepOptions).finally(()=>{if(R.listRead===read)R.listRead=null;});
  return read.promise;
}
async function loadRegistryPage(endpoint,view,actor,keepOptions){
  S.page='registry';R.detail=null;
  const current=()=>view===S.viewSeq&&actor===S.current?.id;
  const previous=$('#reg-results');
  if(previous){previous.setAttribute('aria-busy','true');previous.innerHTML='<div class="empty mini" role="status">Đang lọc dữ liệu…</div>';}
  let page;
  try{
    page=await api(endpoint);
  }
  catch(error){if(view!==S.viewSeq||actor!==S.current?.id)return;if($('#reg-results')){$('#reg-results').setAttribute('aria-busy','false');$('#reg-results').innerHTML='<div class="empty mini" role="alert">Không tải được danh sách. Hãy bấm Lọc để thử lại.</div>';}throw error;}
  if(!current())return;
  R.rows=page.rows;R.listView=view;R.listActor=actor;
  if(!keepOptions){R.filterOptions={};R.optionsReady=false;}
  const cancelledView=R.filters.state==='CANCELLED';
  rememberPage('registry',{registryFilters:{...R.filters}},true);
  $('#crumb').textContent=titles.registry;
  document.querySelectorAll('.nav').forEach(n=>n.classList.toggle('active',n.dataset.page==='registry'));
  $('#main').innerHTML=head(cancelledView?'Hồ sơ đã hủy nháp':'Danh mục tài sản','Bấm một dòng để mở hồ sơ · Trạng thái hồ sơ, tình trạng ghi nhận và xử lý nghiệp vụ là ba thông tin riêng',can('asset_edit')?'<button id="reg-new" class="btn primary">＋ Thêm hồ sơ nháp</button>':'')+`
  <div class="actions" aria-label="Chế độ danh mục"><button type="button" id="reg-active-view" class="btn ${cancelledView?'secondary':'primary'}" aria-pressed="${!cancelledView}">Hồ sơ đang theo dõi</button><button type="button" id="reg-cancelled-view" class="btn ${cancelledView?'primary':'secondary'}" aria-pressed="${cancelledView}">Đã hủy nháp</button></div>
  ${cancelledView?'<p class="warning-box">Hồ sơ đã hủy được giữ để tra cứu lịch sử và khôi phục. Không tính trong danh mục đang theo dõi.</p>':''}
  <form id="reg-filters" class="registry-filters">
    <label class="field">Tìm cả hai mã / tên / Serial / vị trí<input name="q" value="${esc(R.filters.q||'')}" placeholder="Giữ nguyên mã khi lưu; tìm kiếm theo văn bản"></label>
    ${regFilterSelect('site','Cơ sở')}
    ${regFilterSelect('using_department_id','Đơn vị sử dụng')}
<details class="query-advanced" ${Object.keys(R.filters).some(k=>!['q','site','using_department_id'].includes(k)&&R.filters[k]!==''&&R.filters[k]!==null)?'open':''}><summary>Lọc quản lý, tình trạng, số lượng và tài chính</summary><div>
    ${regFilterSelect('managing_department_id','Đơn vị quản lý')}
    ${regFilterSelect('responsible_person_id','Người phụ trách')}
    ${regFilterSelect('operating_condition','Tình trạng ghi nhận từ nguồn')}
    <label class="field">Phân loại vòng đời<select name="lifecycle_category"><option value="">Tất cả trong danh sách hiện tại</option>${Object.entries({ACTIVE:'Hoạt động',REPAIR:'Hỏng đang sửa',IRREPARABLE:'Hỏng không sửa được',UNKNOWN:'Chưa đủ căn cứ'}).map(([value,label])=>`<option value="${value}" ${R.filters.lifecycle_category===value?'selected':''}>${label}</option>`).join('')}</select></label>
    <label class="field">Trạng thái hồ sơ<select name="state"><option value="">Tất cả đang theo dõi</option><option value="CANCELLED" ${cancelledView?'selected':''}>Đã hủy nháp</option><option value="DRAFT" ${R.filters.state==='DRAFT'?'selected':''}>Nháp</option><option value="${registryConfirmedState()}" ${R.filters.state===registryConfirmedState()?'selected':''}>${esc(registryStateLabel(registryConfirmedState()))}</option></select></label>
    <label class="field">Đối soát số lượng<select name="quantity_review"><option value="">Tất cả</option>${Object.entries(quantityLabels).map(([k,v])=>`<option value="${k}" ${R.filters.quantity_review===k?'selected':''}>${esc(v)}</option>`).join('')}</select></label>
    ${can('finance_read')?`<label class="field">Năm chốt khấu hao<input name="as_of_year" type="number" min="1000" max="9999" step="1" value="${esc(R.filters.as_of_year??registryFinanceYear())}"></label>`:''}
</div></details>
    <div class="actions"><button class="btn secondary" type="submit">Lọc</button><button type="button" id="reg-reset" class="btn secondary">Xóa lọc</button></div>
  </form>
  <p class="mini-info">Đổi lựa chọn để lọc ngay; các điều kiện kết hợp đồng thời. Giá trị theo nguồn chưa tạo liên kết danh mục hoặc xác nhận người phụ trách.</p>
  <div id="reg-results" aria-busy="false">
    <div class="toolbar"><span class="count-label" role="status">${page.total.toLocaleString('vi')} hồ sơ · SL quy ước ${page.quantity_total.toLocaleString('vi')} · ${page.reconciliation_total.toLocaleString('vi')} chờ đối soát nguồn</span>${can('registry_export')?'<button class="btn secondary small" data-reg-export="xlsx">Xuất Excel</button><button class="btn secondary small" data-reg-export="json">↓ JSON nguyên chuỗi</button><button class="btn secondary small" data-reg-export="csv">↓ CSV UTF-8</button>':''}${can('registry_import')?'<button class="btn primary small" id="reg-import">Nhập Excel · xem trước</button>':''}</div>
    <section class="panel registry-results-panel"><div class="table-wrap registry-table-scroll" tabindex="0" role="region" aria-label="Danh mục tài sản"><table class="registry-list-table"><thead><tr><th>MÃ TÀI SẢN</th><th>MÃ BHXH</th><th>THIẾT BỊ</th><th>CƠ SỞ / VỊ TRÍ</th><th>TÌNH TRẠNG GHI NHẬN</th><th>Số lượng</th><th>XUẤT XỨ</th><th>TÊN THEO ĐỊNH MỨC</th><th>HỒ SƠ</th></tr></thead><tbody>${R.rows.map(r=>`<tr data-reg-row="${esc(r.device_id)}" tabindex="0" aria-label="Mở hồ sơ ${esc(r.data.device_name)}"><td data-label="Mã tài sản">${raw(r.data.asset_code)}</td><td data-label="Mã BHXH">${raw(r.data.bhxh_code)}</td><td data-label="Thiết bị"><button class="asset-link" data-reg-id="${esc(r.device_id)}">${esc(r.data.device_name)}</button><small>${esc(r.data.model??'Model chưa có')} · ${esc(r.data.serial_number??'Serial chưa có')}</small></td><td data-label="Cơ sở / vị trí">${esc(r.data.site)}<small>${esc(r.data.device_location??'Vị trí chưa có')}</small></td><td data-label="Tình trạng ghi nhận">${regFilterCell(r,'operating_condition')}</td><td data-label="Số lượng">${registryQuantityCell(r)}</td><td data-label="Xuất xứ">${esc(r.data.country_of_origin??'Chưa có')}</td><td data-label="Tên theo định mức">${esc(r.data.standard_device_name??'Chưa có')}<small>${esc(r.data.standard_name_source_ref??'Chưa có căn cứ')}</small></td><td data-label="Hồ sơ">${regState(r.state)}<small>${r.problems.length} nội dung cần hoàn thiện</small></td></tr>`).join('')||`<tr><td colspan="9">Không có hồ sơ phù hợp.</td></tr>`}</tbody></table></div></section>
  </div><div class="toolbar"><p>Hiển thị ${R.rows.length?R.offset+1:0}–${R.offset+R.rows.length} / ${page.total}</p><button id="reg-prev" class="btn secondary" ${R.offset?'':'disabled'}>Trang trước</button><button id="reg-next" class="btn secondary" ${page.next_offset===null?'disabled':''}>Trang sau</button></div>${cancelledView?'':`<details id="reg-legacy" class="panel"><summary>Hồ sơ cũ chưa liên kết</summary><div class="panel-body" id="reg-legacy-list"></div></details>`}`;
  $('#reg-prev').onclick=()=>{R.offset=Math.max(0,R.offset-50);registryPage().catch(e=>toast(e.message,true))};
  $('#reg-next').onclick=()=>{if(page.next_offset===null)return;R.offset=page.next_offset;registryPage().catch(e=>toast(e.message,true))};
  const form=$('#reg-filters');
  form.onsubmit=e=>{e.preventDefault();applyRegistryFilters(form)};
  form.onchange=()=>applyRegistryFilters(form);
  $('#reg-active-view').onclick=()=>{delete R.filters.state;R.offset=0;registryPage().catch(e=>toast(e.message,true))};
  $('#reg-cancelled-view').onclick=()=>{R.filters.state='CANCELLED';R.offset=0;registryPage().catch(e=>toast(e.message,true))};
  $('#reg-reset').onclick=()=>{R.filters=cancelledView?{state:'CANCELLED'}:{};R.offset=0;registryPage().catch(e=>toast(e.message,true))};
  document.querySelectorAll('[data-reg-id]').forEach(b=>b.onclick=e=>{e.stopPropagation();registryDetail(b.dataset.regId).catch(error=>toast(error.message,true))});
  document.querySelectorAll('[data-reg-row]').forEach(row=>{const open=()=>registryDetail(row.dataset.regRow).catch(error=>toast(error.message,true));row.onclick=open;row.onkeydown=e=>{if(e.target===row&&['Enter',' '].includes(e.key)){e.preventDefault();open()}}});
  document.querySelectorAll('[data-reg-export]').forEach(b=>b.onclick=()=>download('/api/registry/export?'+regFilterQuery()+'&format='+b.dataset.regExport,'tai-san-hai-ma.'+b.dataset.regExport));
  const readOptions=keepOptions?null:api('/api/registry/filter-options');
  const addRecord=$('#reg-new');
  let entryCatalogs=null;
  if(addRecord)addRecord.onclick=async()=>{
    if(entryCatalogs!==null){
      R.catalogs=entryCatalogs;registryForm();return;
    }
    if(addRecord.disabled)return;
    addRecord.disabled=true;
    try{
      if(readOptions)await readOptions;
      if(!current())return;
      entryCatalogs=await api('/api/registry/catalogs');
      if(current()){R.catalogs=entryCatalogs;registryForm();}
    }catch(error){if(current())toast(error.message,true);}
    finally{if(current())addRecord.disabled=false;}
  };
  if($('#reg-import'))$('#reg-import').onclick=()=>registryImportForm();
  if(readOptions){
    readOptions.then(options=>{
      if(!current())return;
      R.filterOptions=options;R.optionsReady=true;
      form.querySelectorAll('[data-reg-options]').forEach(field=>{
        const value=field.value;
        field.innerHTML=regFilterChoices(field.name,value);
      });
    }).catch(error=>{if(current())toast(error.message,true);});
  }
  const legacyPanel=$('#reg-legacy');
  if(legacyPanel&&!cancelledView){
    let loading=false,loaded=false;
    legacyPanel.ontoggle=async()=>{
      if(!legacyPanel.open||loading||loaded)return;
      const body=$('#reg-legacy-list');
      body.textContent='Đang tải hồ sơ cũ…';loading=true;
      try{
        const assets=await api('/api/assets?pilot=0&legacy=1');
        if(!current())return;
        const rows=assets.filter(asset=>!asset.device_id);
        body.innerHTML=rows.length?assetTable(rows):'<p>Không có hồ sơ cũ chưa liên kết trong phạm vi quyền.</p>';
        legacyPanel.querySelector('summary').textContent='Hồ sơ cũ chưa liên kết · '+rows.length;
        bindAssets();
        loaded=true;
      }catch(error){if(current())body.textContent=error.message;}
      finally{loading=false;}
    };
  }
}
async function registryDetail(id,push=true){cancelDownloads();R.detail=null;return registryNavigation(()=>loadRegistryDetail(id,push),'Hồ sơ tài sản')}
async function loadRegistryDetail(id,push=true){const view=S.viewSeq=(S.viewSeq||0)+1,actor=S.current?.id;const d=await api('/api/registry/device/'+encodeURIComponent(id)+'?summary=1'+(R.filters.as_of_year?'&as_of_year='+encodeURIComponent(R.filters.as_of_year):''));if(view!==S.viewSeq||actor!==S.current?.id)return;const catalogs=await api('/api/registry/catalogs');if(view!==S.viewSeq||actor!==S.current?.id)return;const filterOptions=await api('/api/registry/filter-options');if(view!==S.viewSeq||actor!==S.current?.id)return;R.detail=d;R.catalogs=catalogs;R.filterOptions=filterOptions;S.registryId=id;S.legacyAssetId=null;S.assetId=null;S.bookId=null;S.requestId=null;S.page='registry';if(push)rememberPage('registry',{registryId:id,registryFilters:{...R.filters},...(R.returnPage==='liquidation'?{registryReturnPage:R.returnPage}:{})});document.querySelectorAll('.nav').forEach(n=>n.classList.toggle('active',n.dataset.page==='registry'));const x=d.data;$('#crumb').textContent='Tài sản / '+(x.asset_code??id);$('#main').innerHTML=`<button id="reg-back" class="link-button">← ${R.returnPage==='liquidation'?'Kho thanh lý':'Danh mục tài sản'}</button>`+head(x.device_name,'Phiên bản '+d.revision+' · '+contextLabel('Dữ liệu đã lưu trong hệ thống vận hành','Dữ liệu và xác nhận trong bản thử'),can('asset_edit')&&d.state!=='CANCELLED'?'<button id="reg-edit" class="btn primary">Sửa · tạo bản mới</button>':'')+registryCancellationPanel(d)+registryOperationPanel(d)+compositionPanel(d.data)+`<div class="grid-two"><div><section class="panel"><div class="panel-head"><h2>Thông tin chung và định danh</h2>${regState(d.state)}</div><div class="panel-body"><dl class="detail-grid"><div><dt>Mã tài sản</dt><dd>${raw(x.asset_code)}</dd></div><div><dt>Mã BHXH</dt><dd>${raw(x.bhxh_code)}</dd></div>${detailItem('device_id · khóa kỹ thuật',id)}${detailItem('Mã tra cứu local · ổn định',d.qr_token)}${Object.entries(labels).filter(([k])=>!['asset_code','bhxh_code'].includes(k)).map(([k,label])=>detailItem(label,k.endsWith('_id')?x[k+'_snapshot']?.name??'Chưa liên kết danh mục':x[k])).join('')}</dl><section class="section-gap" id="reg-quantity"><h3>Số lượng hồ sơ: ${x.device_quantity} · quy tắc 1</h3><p class="mini-info">Mỗi hồ sơ là một hạng mục. Đây là quy ước hồ sơ, chưa xác minh hiện vật; không tách máy hoặc đổi dữ liệu tài chính.</p><p>${esc(quantityLabel(d.quantity_review.status))}</p><details><summary>Số lượng nguồn nguyên văn và dấu vết đối soát</summary><pre>${esc(JSON.stringify(displayRecordData(d.quantity_sources),null,2))}</pre></details></section><p class="mini-info">Mã tài sản liên kết hồ sơ tài sản; Mã BHXH phục vụ đối chiếu BHXH. Hai mã không thay thế hoặc suy ra từ nhau. Serial không là khóa duy nhất.</p>${(d.warnings||[]).map(w=>`<p class="mini-info" data-code-warning>${esc(w.message)}</p>`).join('')}<div class="warning-box"><strong>Điều kiện chốt</strong><p>${d.problems.map(p=>esc(p)).join('<br>')||contextLabel('Đủ trường dữ liệu để chốt hồ sơ; chốt hồ sơ không cấp quyền sử dụng thiết bị.','Đủ điều kiện chốt trong kịch bản mô phỏng; không xác nhận vận hành thật.')}</p></div>${can('asset_confirm')&&d.state!=='CANCELLED'&&d.state!==registryConfirmedState()?'<button id="reg-confirm" class="btn secondary section-gap">'+contextLabel('Chốt hồ sơ','Chốt hồ sơ mô phỏng')+'</button>':''}<details class="section-gap"><summary>Dữ liệu nguồn và ghi chú chưa xác minh</summary><pre>${esc(JSON.stringify(displayRecordData(d.source),null,2))}</pre></details></div></section><section class="panel"><div class="panel-head"><h2>Tài liệu & ảnh</h2>${can('files_write')&&d.state!=='CANCELLED'?'<button id="reg-file" class="btn secondary small">＋ Tải tệp</button>':''}</div><div class="panel-body">${dossierFolders(d)}${can('files_write')?'<button id="reg-storage-metrics" class="btn secondary small">Dung lượng tệp trong phạm vi quyền</button><div id="storage-metrics" hidden></div>':''}</div></section><section class="panel"><div class="panel-head"><h2>Liên kết nghiệp vụ · tham chiếu</h2>${can('asset_edit')&&d.state!=='CANCELLED'?'<button id="reg-link" class="btn secondary small">＋ Liên kết</button>':''}</div><div class="panel-body"><p class="mini-info">Quyết định, bàn giao, bảo trì, sửa chữa, kiểm định và hiệu chuẩn giữ riêng. Thêm liên kết không tự đổi trách nhiệm, cho phép dùng hoặc xác nhận tuân thủ.</p>${dossierReferences(d)}</div></section>${registryFinancePanel(d)}${registryDraftFinancePanel(d.finance_sources)}</div><div>${registryRecordHistory(d)}</div></div>`;bindDossierFolders(d);bindRegistryRecordHistory(id);bindRegistryOperations(d);bindRegistryFinance(d);if($('#reg-cancel-draft'))$('#reg-cancel-draft').onclick=()=>registryCancellationForm('cancel-draft');if($('#reg-restore-draft'))$('#reg-restore-draft').onclick=()=>registryCancellationForm('restore-draft');$('#reg-back').onclick=()=>go(R.returnPage==='liquidation'?'liquidation':'registry');if($('#reg-edit'))$('#reg-edit').onclick=()=>registryForm(d);if($('#reg-confirm'))$('#reg-confirm').onclick=()=>regModal('confirm',contextLabel('Chốt bản hồ sơ','Chốt bản hồ sơ mô phỏng'),rf('reason','','text',true,'Lý do và căn cứ chốt'));if($('#reg-file'))$('#reg-file').onclick=()=>registryFileForm();bindAttachmentActions(id,()=>registryDetail(id,false));if($('#reg-link'))$('#reg-link').onclick=()=>registryLinkForm();}

async function registryNavigation(open,title){
  const actor=S.current?.id;
  $('#main').innerHTML=head(title,'Đang tải theo quyền hiện tại…');
  const pending=open(),view=S.viewSeq;
  try{return await pending}catch(error){if(view!==S.viewSeq||actor!==S.current?.id)return;$('#main').innerHTML=head(title,'')+`<section class="panel"><div class="empty"><h3>${esc(error.message)}</h3><p>Kiểm tra quyền, chính sách và điều kiện hồ sơ hiện hành trước khi tiếp tục.</p><button id="registry-error-back" class="btn secondary">Về Danh mục tài sản</button></div></section>`;$('#registry-error-back').onclick=()=>go('registry');}
}
function registryCancellationPanel(d){
  const cancelled=d.state==='CANCELLED',eligible=d.cancellation?.[cancelled?'can_restore':'can_cancel'];
  if(!cancelled&&d.state!=='DRAFT')return '';
  return `<section class="panel panel-body" id="reg-cancellation"><h2>${cancelled?'Hồ sơ nháp đã hủy':'Hủy hồ sơ nháp có thể khôi phục'}</h2><p>${cancelled?'Hồ sơ chỉ để tra cứu. Dữ liệu, mã tra cứu và lịch sử được giữ nguyên; khôi phục về Nháp trước khi sửa hoặc tiếp tục nghiệp vụ.':'Hủy đưa hồ sơ khỏi danh mục đang theo dõi, không xóa dữ liệu. Chỉ áp dụng hồ sơ nháp đủ điều kiện; có thể khôi phục.'}</p>${can('asset_edit')&&eligible?`<button id="reg-${cancelled?'restore':'cancel'}-draft" class="btn secondary">${cancelled?'Khôi phục về Nháp':'Hủy hồ sơ nháp'}</button>`:''}${d.cancellation?.blocked_reason?`<p class="mini-info">${esc(d.cancellation.blocked_reason)}</p>`:''}</section>`;
}
function registryCancellationForm(action){
  const d=R.detail,restore=action==='restore-draft';
  if(!d||!can('asset_edit')||!d.cancellation?.[restore?'can_restore':'can_cancel'])return;
  regModal(action,restore?'Khôi phục hồ sơ về Nháp':'Hủy hồ sơ nháp có thể khôi phục',`<p><strong>${esc(d.data.device_name)}</strong> · ${raw(d.data.asset_code)} · phiên bản ${d.revision}</p><p class="warning-box">${restore?'Khôi phục giữ nguyên mã và dữ liệu, đưa hồ sơ về Nháp. Cần rà soát và chốt riêng.':'Hồ sơ sẽ được chuyển sang Đã hủy nháp, ẩn khỏi danh mục đang theo dõi. Dữ liệu, lịch sử và mã tra cứu được giữ; có thể khôi phục.'}</p>${rf('reason','','text',true,restore?'Lý do khôi phục':'Lý do hủy hồ sơ nháp')}<label class="check-field"><input type="checkbox" name="confirmed" required> Tôi xác nhận ${restore?'khôi phục':'hủy'} đúng hồ sơ nêu trên.</label><p class="mini-info">Đóng trước khi gửi sẽ không thay đổi hồ sơ. Sau khi gửi, đóng cửa sổ không hủy yêu cầu. Nếu mất kết nối, gửi lại tại đây để kiểm tra cùng yêu cầu.</p>`);
}
function registryCancellationPayload(p,form,body){
  if(p.cancellationBody)return p.cancellationBody;
  const reason=form.elements.reason.value.trim();
  if(!reason)throw new Error('Nhập lý do trước khi xác nhận.');
  if(!form.elements.confirmed.checked)throw new Error('Cần xác nhận đúng hồ sơ.');
  p.cancellationBody={...body,device_id:p.detail.device_id,expected_revision:p.detail.revision,reason,confirmed:true};
  for(const node of form.querySelectorAll('#registry-fields input,#registry-fields textarea,#registry-fields select'))node.disabled=true;
  return p.cancellationBody;
}
function registryRecordHistory(d){
  if(d.history_deferred)return '<details class="panel" id="reg-dossier-history"><summary>Phiên bản hồ sơ và lịch sử thay đổi</summary><div class="panel-body" data-history-body>Mở để tải lịch sử trong phạm vi quyền hiện tại.</div></details>';
  return `<section class="panel"><div class="panel-head"><h2>Phiên bản hồ sơ</h2></div><div class="panel-body">${d.versions.map(v=>`<details class="record"><summary>v${v.revision} · ${esc(registryStateLabel(v.state))} · ${esc(recordTime(v.recorded_at))}</summary><p>${esc(v.reason)}</p><p class="mono">${esc(v.data_hash)}</p><pre>${esc(JSON.stringify(displayRecordData(v.data),null,2))}</pre></details>`).join('')}</div></section><section class="panel"><div class="panel-head"><h2>Lịch sử thay đổi</h2></div><div class="panel-body">${d.history.map(h=>`<div class="workflow-step"><span class="step-number">↻</span><div><strong>${esc(h.action)}</strong><p>${esc(h.presentation?.actor?.label||'Chưa có tên người thay đổi')}<br>${esc(recordTime(h.at))}</p><details><summary>Trước / sau</summary><pre>${esc(JSON.stringify(displayRecordData({before:h.before,after:h.after}),null,2))}</pre></details></div></div>`).join('')||'<p class="mini-info">Bản đầu có nguồn và thời điểm migration; chưa có thay đổi thủ công.</p>'}</div></section>`;
}
function bindRegistryRecordHistory(id){
  const node=$('#reg-dossier-history');if(!node)return;let busy=false,loaded=false;const view=S.viewSeq,actor=S.current?.id;
  node.ontoggle=async()=>{if(!node.open||busy||loaded)return;busy=true;try{const d=await api('/api/registry/device-history/'+encodeURIComponent(id));if(view!==S.viewSeq||actor!==S.current?.id)return;node.querySelector('[data-history-body]').innerHTML=registryRecordHistory(d);loaded=true;}catch(error){if(view===S.viewSeq&&actor===S.current?.id)node.querySelector('[data-history-body]').textContent=error.message;}finally{busy=false;}};
}
function registryOperationPanel(d){
  const state=d.cmms?.asset?.sim_state;
  const lifecycleActions=d.state==='CANCELLED'?[]:(d.lifecycle?.allowed_actions||[]);
  const showPendingButton=d.state!=='CANCELLED'&&S.current?.can_show_pending_transfer===true;
  const pendingAllowed=lifecycleActions.includes('pending');
  const pendingButton=showPendingButton?`<button id="reg-liquidation-pending" class="btn secondary"${pendingAllowed?'':' disabled aria-describedby="reg-pending-unavailable"'}>Chuyển kho chờ thanh lý</button>`:'';
  return `<section class="panel" id="registry-operations"><div class="panel-head"><h2>Trạng thái và nghiệp vụ của thiết bị</h2>${d.lifecycle?`<p role="status">${esc(d.lifecycle.label)}${d.lifecycle.operational_blocker?' · Dừng sử dụng và nghiệp vụ vận hành':''}</p>${lifecycleActions.some(action=>action!=='pending')?'<button id="reg-lifecycle" class="btn secondary">Cập nhật tình trạng / thanh lý</button>':''}`:''}${pendingButton}</div><div class="panel-body">${showPendingButton&&!pendingAllowed?'<p id="reg-pending-unavailable" class="mini-info">Chưa thể chuyển kho. Hệ thống kiểm tra chính sách vòng đời, quyền xử lý và trạng thái thiết bị.</p>':''}${['DUNG_SU_DUNG','CACH_LY'].includes(state)?`<p class="warning-box" role="status">Hạn chế hiện tại: ${badge(state)}.</p>`:''}<div class="grid-two"><div><h3>Trạng thái hồ sơ</h3>${regState(d.state)}</div><div><h3>Tình trạng ghi nhận theo nguồn</h3><p>${esc(d.data.operating_condition??'Chưa ghi nhận')}</p></div><div><h3>Trạng thái xử lý</h3>${state?badge(state):'<p>Chưa có hồ sơ xử lý liên kết</p>'}</div><div><h3>Hạn chế và quyền sử dụng</h3><p>Kiểm tra ghi nhận tại khoa, kiểm định và quyết định sử dụng hiện hành.</p></div></div><p class="warning-box">Đã chốt hồ sơ không đồng nghĩa được phép sử dụng. Tình trạng ghi nhận không thay thế kiểm tra an toàn hoặc quyết định sử dụng.</p>${d.cmms?.workflow_blocked_reason?`<p class="mini-info" id="registry-workflow-blocked">${esc(d.cmms.workflow_blocked_reason)}</p>`:''}<div class="actions"><button id="reg-cmms" class="btn secondary" ${d.legacy_asset_id&&d.state!=='CANCELLED'?'':'disabled'}>Báo hỏng / sửa chữa</button><button id="reg-maintenance" class="btn secondary" ${d.state==='CANCELLED'?'disabled':''}>Bảo trì, bảo dưỡng</button>${d.certification?.inspection_groups?.length||d.certification?.has_inspection_history?`<button id="reg-certification" class="btn secondary" ${d.state==='CANCELLED'?'disabled':''}>${d.certification.inspection_groups?.length?'Kiểm định':'Lịch sử kiểm định'}</button>`:''}${d.state==='DRAFT'&&!d.legacy_asset_id&&can('department_update')?'<button id="reg-report" class="btn primary">Báo hỏng tại khoa</button>':''}<button id="reg-department" class="btn secondary" ${d.state==='CANCELLED'?'disabled':''}>Theo dõi tại khoa</button><button id="reg-book" class="btn secondary">Sổ lý lịch / QR</button></div><p class="mini-info">${d.state==='CANCELLED'?'Hồ sơ đã hủy: chỉ tra cứu lịch sử và mã QR; khôi phục về Nháp trước khi tiếp tục nghiệp vụ.':d.legacy_asset_id?'Mở đúng hồ sơ liên kết; từng phân hệ vẫn kiểm tra quyền, chính sách và trạng thái hiện hành.':'Hồ sơ nháp chưa tạo liên kết sửa chữa. Có thể báo vấn đề tại khoa theo quyền; hoàn thiện và chốt hồ sơ trước khi bắt đầu nghiệp vụ cần liên kết.'}</p></div></section>`;
}
function bindRegistryOperations(d){
  if(S.partsEnabled){
    const panel=$('#registry-operations .panel-head');
    const button=document.createElement('button');
    button.type='button';button.className='btn secondary';button.textContent='Linh kiện, Phụ kiện';
    button.onclick=async()=>{
      const view=S.viewSeq,actor=S.current?.id;
      try{
        await loadPageAssets('parts');
        if(view===S.viewSeq&&actor===S.current?.id)await openDeviceParts(d.device_id);
      }catch(error){if(view===S.viewSeq&&actor===S.current?.id)toast(error.message,true);}
    };
    panel?.append(button);
  }
  const pendingButton=$('#reg-liquidation-pending');
  if(pendingButton&&!pendingButton.disabled)pendingButton.onclick=()=>registryLifecycleForm(d,'pending').catch(e=>toast(e.message,true));
  const lifecycleButton=$('#reg-lifecycle');if(lifecycleButton)lifecycleButton.onclick=()=>registryLifecycleForm(d).catch(e=>toast(e.message,true));
  if(d.state==='CANCELLED'){$('#reg-book').onclick=()=>showLogbook(d.device_id);return;}
  if(d.legacy_asset_id)$('#reg-cmms').onclick=()=>{S.requestId=null;showAsset(d.legacy_asset_id)};
  $('#reg-maintenance').onclick=()=>registryNavigation(()=>showMaintenanceDevice(d.device_id),'Bảo trì, bảo dưỡng');
  if($('#reg-certification'))$('#reg-certification').onclick=async()=>{
    const stamp=sessionStamp(),view=S.viewSeq;
    try{
      await loadPageAssets('certification');
      if(sessionMatches(stamp)&&view===S.viewSeq)await showCertification(d.device_id);
    }catch(error){if(sessionMatches(stamp)&&view===S.viewSeq)toast(error.message,true);}
  };
  const openDepartment=async(report=false)=>{
    const stamp=sessionStamp(),view=S.viewSeq;
    try{await loadPageAssets('department');}
    catch(error){if(sessionMatches(stamp)&&view===S.viewSeq)toast(error.message,true);return;}
    if(!sessionMatches(stamp)||view!==S.viewSeq)return;
    closeNavigationDialogs();S.viewSeq=(S.viewSeq||0)+1;const navigation=S.viewSeq;
    S.page='department';S.registryId=null;S.assetId=null;S.bookId=null;D.detail=null;if(report)D.offset=0;
    history.pushState({},'',localPath('/tai-khoa/?device='+encodeURIComponent(d.device_id)));await render();
    if(!report||!sessionMatches(stamp)||S.page!=='department'||S.viewSeq!==navigation+1||D.detail?.device_id!==d.device_id)return;
    if(departmentAllowed(D.detail,'report'))departmentOpen('report',D.detail);
    else toast('Chưa thể báo hỏng cho thiết bị này; xem quyền và lý do trong chi tiết tại khoa.',true);
  };
  $('#reg-department').onclick=()=>openDepartment();
  if($('#reg-report'))$('#reg-report').onclick=()=>openDepartment(true);
  $('#reg-book').onclick=()=>showLogbook(d.device_id);
}
async function registryOpenAsset(id,push=true){
  const view=S.viewSeq=(S.viewSeq||0)+1,actor=S.current?.id;
  const d=await api('/api/asset/'+encodeURIComponent(id));if(view!==S.viewSeq||actor!==S.current?.id)return;
  if(d.device_id)return registryDetail(d.device_id,push);
  S.page='registry';S.registryId=null;S.legacyAssetId=id;S.assetId=null;S.bookId=null;S.requestId=null;R.detail=null;
  if(push)rememberPage('registry',{legacyAssetId:id});
  document.querySelectorAll('.nav').forEach(n=>n.classList.toggle('active',n.dataset.page==='registry'));$('#crumb').textContent='Danh mục tài sản / hồ sơ cũ';
  const a=d.asset;
  $('#main').innerHTML='<button id="legacy-back" class="link-button">← Danh mục tài sản</button>'+head(a.name,'Hồ sơ cũ chưa liên kết device_id · giữ nguyên dữ liệu và lịch sử')+`<section class="panel panel-body"><h2>Thông tin chung</h2><dl class="detail-grid">${assetCodeItem('Mã tài sản nguyên văn',assetCode(a))}${assetCodeItem('Mã BHXH độc lập',assetBhxhCode(a))}${detailItem('Cơ sở',a.site)}${detailItem('Đơn vị sử dụng',a.using_department_name)}${detailItem('Model',a.model)}${detailItem('Serial',a.serial)}${detailItem('Asset_ID · khóa hồ sơ cũ',a.id)}</dl><p>Trạng thái xử lý ${badge(a.sim_state)}</p><p class="warning-box">Chưa có liên kết hồ sơ danh mục; không suy ra trạng thái chốt hồ sơ hoặc quyền sử dụng. Liên kết cần đối soát theo thẩm quyền, không tự tạo khi tra cứu.</p><button id="legacy-repair" class="btn secondary">Mở hồ sơ sửa chữa / tài liệu / lịch sử</button>${can('export')?'<button id="legacy-export" class="btn secondary">Xuất hồ sơ cũ</button>':''}</section>`;
  $('#legacy-back').onclick=()=>go('registry');$('#legacy-repair').onclick=()=>showAsset(id);if($('#legacy-export'))$('#legacy-export').onclick=()=>download('/api/export/'+encodeURIComponent(id),'ho-so-sua-chua.zip');
}

const dialog=document.createElement('dialog');dialog.id='registry-dialog';dialog.innerHTML='<form id="registry-form"><div class="dialog-head"><div><small>PHÂN HỆ TÀI SẢN</small><h2 id="registry-title"></h2></div><button type="button" id="registry-close" class="icon-button" aria-label="Đóng hồ sơ tài sản">×</button></div><div id="registry-fields"></div><label class="ack"><input name="simulation_ack" type="checkbox" required> Xác nhận ghi dữ liệu theo phạm vi hiện tại.</label><p id="registry-error" class="form-error" role="alert"></p><div class="dialog-foot"><button type="button" id="registry-cancel" class="btn secondary">Hủy</button><button class="btn primary" type="submit">Lưu dữ liệu</button></div></form>';document.body.append(dialog);
function registryDialogCurrent(p){return R.pendingModal===p&&p.actor===S.current?.id&&p.view===S.viewSeq&&dialog.open}
function closeRegistryDialog(silent=false){if(R.pendingModal?.busy&&silent!==true)toast('Thao tác đã gửi; đóng biểu mẫu không hủy yêu cầu đang xử lý.');if(typeof workspaceClose==='function'){if(silent===true)workspaceForget(dialog);workspaceClose(dialog);}else dialog.close();R.pendingModal=null;}
function regModal(action,title,fields,contextVersion){
  if(R.pendingModal?.busy)return;
  dialog.dataset.uiAction=action;
  const workspaceId=JSON.stringify([action,R.editing?.device_id,R.editing?.revision,R.detail?.device_id,R.detail?.revision,R.preview?.batch_id,R.catalogKind,R.catalogEditing?.id,R.catalogEditing?.revision,R.detail?.finance?.revision,contextVersion]);
  const restored=typeof workspaceRestore==='function'?workspaceRestore(dialog,workspaceId,$('#registry-form')):null;
  if(restored){R.pendingModal=restored;R.action=action;R.formKey=restored.key;restored.view=S.viewSeq;restored.flow={...sessionStamp(),isCurrent:()=>registryDialogCurrent(restored)};workspaceOpen(dialog,restored.workspaceKind);return;}
  R.action=action;R.formKey=crypto.randomUUID();
  R.pendingModal={action,key:R.formKey,actor:S.current?.id,view:S.viewSeq,busy:false,editing:R.editing,detail:R.detail,preview:R.preview,catalogKind:R.catalogKind,catalogEditing:R.catalogEditing,catalogPreview:R.catalogPreview};
  const pending=R.pendingModal;pending.flow={...sessionStamp(),isCurrent:()=>registryDialogCurrent(pending)};
  $('#registry-title').textContent=title;$('#registry-fields').innerHTML=fields;$('#registry-error').textContent='';
  const form=$('#registry-form');form.reset();form.querySelector('[type=submit]').disabled=false;
  const readOnly=action==='import-ledger';form.querySelector('[type=submit]').hidden=readOnly;form.querySelector('.ack').hidden=readOnly;form.elements.simulation_ack.required=!readOnly;$('#registry-cancel').textContent=readOnly?'Đóng':'Đóng / giữ nội dung';
  $('#registry-close').onclick=$('#registry-cancel').onclick=closeRegistryDialog;
  dialog.querySelector('.dialog-head small').textContent=contextLabel('DỮ LIỆU VẬN HÀNH','PHÂN HỆ TÀI SẢN · MÔ PHỎNG');
  const ack=form.elements.simulation_ack;ack.nextSibling.textContent=contextLabel(action==='catalog-preview'?' Tôi xác nhận tải và lưu nguồn trong hệ thống vận hành để xem trước; chưa ghi đơn vị hoặc nhân sự.':action==='preview'?' Tôi xác nhận tải và lưu nguồn trong hệ thống vận hành để xem trước; chưa nhập hồ sơ thiết bị.':' Tôi xác nhận ghi thao tác này vào dữ liệu vận hành theo đúng phạm vi và căn cứ nguồn.',' Tôi xác nhận ghi dữ liệu trong môi trường kiểm thử riêng, không dùng làm quyết định lâm sàng.');
  form.querySelector('[type=submit]').textContent=action==='cancel-draft'?'Xác nhận hủy nháp':action==='restore-draft'?'Xác nhận khôi phục':['preview','catalog-preview'].includes(action)?'Lưu nguồn và xem trước':['commit','catalog-commit'].includes(action)?'Nhập các dòng đã chọn':contextLabel('Lưu dữ liệu','Lưu trong bản thử');
  if(typeof workspaceOpen==='function'){pending.workspaceKind=['save','link','upload','preview','commit','catalog-preview','catalog-commit','finance-save','lifecycle'].includes(action)?'wide':'dialog';workspaceHold(dialog,workspaceId,pending,form);workspaceOpen(dialog,pending.workspaceKind);}else dialog.showModal();
}
$('#registry-close').onclick=$('#registry-cancel').onclick=closeRegistryDialog;
dialog.addEventListener('cancel',()=>{if(typeof workspaceKeep==='function')workspaceKeep(dialog);R.pendingModal=null;});
$('#actor')?.addEventListener('change',closeRegistryDialog);
window.addEventListener('popstate',closeRegistryDialog);
function registryForm(d=null,inspectionGroup=''){if(d?.state==='CANCELLED')return;R.editing=d;const x=d?.data||{};regModal('save',d?'Sửa hồ sơ · bản chốt cũ giữ nguyên':'Thêm hồ sơ nháp',`<p id="quantity-policy-note" class="mini-info">Số lượng mỗi hồ sơ cố định 1. Số lượng nguồn khác 1 giữ để đối soát qua Excel; không nhân bản máy hoặc chia/nhân giá trị tài chính. Hai mã lưu nguyên văn; bỏ trống vẫn lưu nháp. Sửa mã làm mất hiệu lực xác minh mã đó. Không tự cấp Mã tài sản hoặc Mã BHXH.</p><div class="registry-fields-grid">${['asset_code','bhxh_code','device_name','site','model','serial_number','manufacturer','country_of_origin','standard_device_name','standard_name_source_ref','device_unit','device_quantity','commissioned_year','managing_department_id','using_department_id','responsible_person_id','device_location','operating_condition','formation_source','source_ref','verification_ref','notes'].map(k=>rf(k,x[k]??'',k==='commissioned_year'?'number':'text',k==='device_name')).join('')}</div><label class="check-field"><input type="checkbox" name="asset_code_verified" ${x.asset_code_verified?'checked':''}> ${contextLabel('Đã đối chiếu Mã tài sản theo căn cứ nguồn','Đã đối chiếu Mã tài sản trong kịch bản mô phỏng')}</label><label class="check-field"><input type="checkbox" name="bhxh_code_verified" ${x.bhxh_code_verified?'checked':''}> ${contextLabel('Đã đối chiếu Mã BHXH theo căn cứ nguồn','Đã đối chiếu Mã BHXH trong kịch bản mô phỏng')}</label>${compositionEditor(x)}${!d&&can('cert_manage')&&R.filterOptions.inspection_types?.length?`<label class="field">Loại kiểm định đã đối chiếu <select name="inspection_type" ${inspectionGroup?'required':''}><option value="">Chưa xác định / không chọn</option>${(R.filterOptions.inspection_types||[]).filter(t=>!inspectionGroup||t.group===inspectionGroup).map(t=>`<option value="${esc(t.value)}">${esc(t.value)} - ${esc(({radiation:"Kiểm định thiết bị bức xạ",medical:"Kiểm định về an toàn và tính năng kỹ thuật thiết bị y tế",measuring:"Kiểm định phương tiện đo",safety:"Kiểm định kỹ thuật an toàn lao động"})[t.group]||t.group)}</option>`).join('')}</select></label><p class="mini-info">Chỉ chọn sau khi đối chiếu loại; tên thiết bị phải trùng tên đã chọn. Phạm vi, căn cứ pháp luật và chứng chỉ vẫn cần xác nhận riêng.</p>${rf('inspection_basis','','text',!!inspectionGroup,'Căn cứ lựa chọn nhóm kiểm định')}`:''}${rf('reason','','text',true,'Lý do tạo / sửa hồ sơ')}`);bindCompositionEditor($('#registry-form'));}
function registryLinkForm(){if(R.detail?.state==='CANCELLED')return;const kinds=['HO_SO','QUYET_DINH','BAN_GIAO','BAO_TRI','SUA_CHUA',...(R.detail?.certification?.inspection_groups?.length?['KIEM_DINH']:[]),'HIEU_CHUAN',...(can('finance_read')?['TAI_CHINH']:[])];regModal('link','Thêm tham chiếu · không thực hiện nghiệp vụ',`<p class="warning-box">Đây là liên kết để thu thập hồ sơ. Không phát hành quyết định, áp dụng bàn giao, thay người phụ trách hay xác nhận chứng nhận hợp lệ.</p><label class="field">Loại tham chiếu<select name="kind">${kinds.map(k=>`<option>${k}</option>`).join('')}</select></label>${rf('source_ref','','text',true)}${rf('document_number','','text',false,'Số văn bản do người nhập')}${rf('document_date','','date',false,'Ngày lập văn bản')}${['signed_at','handover_at','responsibility_effective_at','release_effective_at'].map(k=>rf(k,'','datetime-local',false,{signed_at:'Thời điểm ký',handover_at:'Thực bàn giao',responsibility_effective_at:'Hiệu lực trách nhiệm',release_effective_at:'Hiệu lực cho phép dùng'}[k])).join('')}${rf('certificate_expiry_date','','date',false,'Hạn chứng nhận theo nguồn')}${can('finance_read')?rf('value','','text',false,'Giá trị tham chiếu · thiếu giữ NULL')+rf('currency','','text',false,'Tiền tệ theo nguồn')+rf('as_of_date','','date',false,'Ngày chốt giá trị')+'<label class="field">Phạm vi giá trị<select name="value_scope"><option value="">Chưa rõ</option><option value="SOURCE_LINE">Theo dòng nguồn</option><option value="PER_DEVICE">Theo từng thiết bị</option></select></label>':''}${rf('notes','','text',false,'Ghi chú tham chiếu')}${compositionScopeFields(R.detail?.data)}`)}
const dossierFolderNames=[['DEVICE_PHOTO','Ảnh thật thiết bị'],['CO_CQ','CO, CQ'],['REPAIR_PHOTO','Ảnh sửa chữa'],['TECHNICAL','Hướng dẫn sử dụng & tài liệu kỹ thuật'],['OTHER','Tài liệu khác']];
function registryFileForm(){
  const d=R.detail;if(d?.state==='CANCELLED')return;
  const groups=d.document_folders?.folders.find(f=>f.id==='REPAIR_PHOTO')?.groups||[];
  regModal('upload','Tải tài liệu hoặc phiên bản mới',`<p class="mini-info">Chọn hoặc kéo thả nhiều tệp, tối đa 8 MiB mỗi tệp; PNG/JPEG/PDF/TXT/DOCX/XLSX. Mỗi tệp mới là tài liệu riêng. Bản gốc giữ nguyên và chỉ tải/xem khi kiểm tra hiện hành cho phép. Ngày chụp theo nguồn, giờ Việt Nam (UTC+7).</p><label class="field">Tài liệu<select name="document_id"><option value="">Tạo tài liệu riêng cho từng tệp</option>${d.documents.map(doc=>`<option value="${esc(doc.id)}">${esc(doc.title)} · phiên bản hiện tại ${doc.revision}</option>`).join('')}</select></label>${rf('title','','text',false,'Tên tài liệu khi tạo mới')}<label class="field">Thư mục<select name="dossier_folder">${dossierFolderNames.map(([id,name])=>`<option value="${id}" ${id==='OTHER'?'selected':''}>${esc(name)}</option>`).join('')}</select></label><div data-repair-folder hidden><label class="field">Phiếu sửa chữa<select name="repair_request_id"><option value="">Chọn phiếu đã có</option>${groups.map(g=>`<option value="${esc(g.request_id)}">Lần ${g.number} · ${esc(g.title)} · ${esc(g.request_id)}</option>`).join('')}</select></label>${rf('repair_group_title','','text',false,'Tên công việc bổ sung')}</div><label class="field">Phân loại / quyền<select name="classification"><option value="DOCUMENT">Tài liệu</option><option value="PHOTO">Ảnh</option>${can('finance_read')?'<option value="FINANCIAL">Tài chính · quyền riêng</option>':''}</select></label><label class="field dossier-drop">Chọn hoặc thả tệp vào đây<input type="file" name="file" accept=".png,.jpg,.jpeg,.pdf,.txt,.docx,.xlsx" multiple required><span data-upload-selection aria-live="polite"></span></label><div data-upload-progress aria-live="polite"></div>${rf('source_ref','','text',true)}${rf('document_date','','date',false,'Ngày tài liệu')}${rf('photo_captured_date','','date',false,'Ngày chụp theo nguồn · có thể chưa biết')}${rf('captured_at','','datetime-local',false,'Thời điểm chụp · UTC+7')}${rf('description','','text',false,'Mô tả / phạm vi nội dung')}`);
  const form=$('#registry-form'),select=form.elements.dossier_folder;
  const sync=()=>{const repair=select.value==='REPAIR_PHOTO';form.querySelector('[data-repair-folder]').hidden=!repair;form.elements.repair_request_id.required=repair;};
  select.onchange=sync;sync();
  const input=form.elements.file,zone=form.querySelector('.dossier-drop');
  input.onchange=()=>{if(R.pendingModal?.uploads)return;form.querySelector('[data-upload-selection]').textContent=[...input.files].map(f=>f.name).join(' · ');};
  zone.ondragover=e=>{e.preventDefault();};zone.ondrop=e=>{e.preventDefault();if(R.pendingModal?.uploads)return;input.files=e.dataTransfer.files;input.onchange();};
  form.elements.document_id.onchange=()=>{const doc=d.documents.find(x=>x.id===form.elements.document_id.value);if(!doc)return;const m={...(doc.versions.find(v=>v.metadata?.dossier_folder)?.metadata||doc.versions[0]?.metadata||{}),...(doc.folder_selection||{})};select.value=m.dossier_folder||'OTHER';form.elements.classification.value=doc.classification;form.elements.repair_request_id.value=m.repair_request_id||'';form.elements.repair_group_title.value=m.repair_group_title||'';sync();};
}
function renderDossierUploadProgress(p,form){
  const node=form.querySelector('[data-upload-progress]');if(!node)return;
  node.innerHTML='<ul>'+p.uploads.map((item,index)=>`<li>${esc(item.file.name)} · ${esc(item.done?'Đã nhận':item.skipped?'Đã bỏ khỏi đợt này':item.sending?'Đang gửi':item.error?'Chưa xác nhận: '+item.error:'Chưa gửi')}${item.canSkip&&!item.skipped?` <button type="button" class="btn secondary small" data-upload-skip="${index}">Bỏ tệp bị từ chối khỏi đợt này</button>`:''}</li>`).join('')+'</ul>';
  node.querySelectorAll('[data-upload-skip]').forEach(button=>button.onclick=()=>{if(p.busy)return;const item=p.uploads[Number(button.dataset.uploadSkip)];if(item.canSkip&&!item.uncertain){item.skipped=true;renderDossierUploadProgress(p,form);}});
}
async function submitDossierUploads(p,form,values,body,current){
  if(!p.uploads){
    const files=[...form.elements.file.files];
    if(!files.length)throw new Error('Chọn ít nhất một tệp.');
    if(values.document_id&&files.length!==1)throw new Error('Mỗi lần thêm phiên bản chỉ chọn một tệp cho đúng tài liệu.');
    const metadata={source_ref:values.source_ref,document_date:values.document_date||null,photo_captured_date:values.photo_captured_date||null,captured_at:utc7ISO(values.captured_at),description:values.description||null,dossier_folder:values.dossier_folder};
    if(values.dossier_folder==='REPAIR_PHOTO'){if(!values.repair_request_id)throw new Error('Chọn phiếu sửa chữa đã có.');metadata.repair_request_id=values.repair_request_id;metadata.repair_group_title=values.repair_group_title||null;}
    p.uploads=files.map(file=>{const payload={...body,request_key:crypto.randomUUID(),file_name:file.name,classification:values.classification,title:files.length===1?(values.title||file.name):file.name,metadata};if(values.document_id){const doc=p.detail.documents.find(d=>d.id===values.document_id);payload.document_id=doc.id;payload.expected_document_revision=doc.revision;}else payload.devices=[{device_id:p.detail.device_id,expected_revision:p.detail.revision}];return {file,payload,done:false};});
    for(const node of form.querySelectorAll('#registry-fields input,#registry-fields select'))node.disabled=true;
  }
  for(const item of p.uploads){
    if(!current())throw staleResponse();if(item.done||item.skipped)continue;
    if(!item.file.size||item.file.size>8*1024*1024){item.error='Tệp phải có nội dung và tối đa 8 MiB.';item.canSkip=!item.uncertain;renderDossierUploadProgress(p,form);continue;}
    item.sending=true;item.error=null;item.canSkip=false;renderDossierUploadProgress(p,form);
    try{await uploadAttachment(item.payload,item.file,p.flow);item.done=true;}
    catch(error){item.error=error.message;item.uncertain=!!item.uncertain||!error.status||error.status>=500;item.canSkip=!item.uncertain&&[400,413,415,422].includes(error.status);if(!current()||error.code==='STALE_RESPONSE'||[401,403,409,429].includes(error.status))throw error;}
    finally{item.sending=false;if(current())renderDossierUploadProgress(p,form);}
  }
  if(p.uploads.some(item=>!item.done&&!item.skipped))throw new Error('Một số tệp chưa được xác nhận; xem kết quả từng tệp bên trên.');
  if(current()){closeRegistryDialog(true);await registryDetail(p.detail.device_id,false);}
}
function registryImportForm(){regModal('preview','Xem trước Excel tài sản',`<p>Chọn tệp để đối chiếu từng dòng trước khi nhập. Khi cập nhật, nên xuất Excel từ ứng dụng để giữ đúng mã hồ sơ và phiên bản.</p><label class="field">Tệp Excel<input name="file" type="file" accept=".xlsx" required></label><p class="mini-info">Dòng thiếu mã được giữ nháp; trùng hoặc xung đột cần đối soát, không tự gộp. Số lượng nguồn được giữ nguyên; số lượng khác 1 cần xác nhận riêng.</p><details><summary>Hướng dẫn cấu trúc tệp và quy tắc đối soát</summary><p class="mini-info">Bảng Thanh_phan và Serial_thanh_phan giữ thành phần theo system_row trong cùng workbook; device_id phải khớp hệ thống. Không ghép theo tên hoặc mã. Bảng thành phần vắng hoặc không có dòng của hệ thống giữ cấu thành đã lưu. Sheet Nhap_thiet_bi (tiêu đề dòng 7) hoặc Thiet_bi/devices (dòng 1). Sheet Tai_chinh_tinh chỉ là bản tính để đối chiếu, không nhập hoặc xác nhận tài chính. Trong sheet Thiet_bi có thể thêm Nguyên giá, Giá trị khấu hao, Giá trị còn lại, Năm chốt tính. Các giá trị và công thức/cache được lưu riêng chưa xác nhận; cần quyền nhập và đọc tài chính theo từng dòng. Công thức thiếu cache là thiếu dữ liệu. Nguyên giá được xác nhận riêng tại hồ sơ. Xuất Excel từ ứng dụng để lấy device_id và expected_revision khi cập nhật. Hai cột mã cần kiểu Text. Thiết bị mới: để trống device_id và expected_revision, đặt asset_code_verified và bhxh_code_verified là boolean FALSE, device_quantity=1; dùng đúng ID khoa/người từ sheet Danh_muc. Cơ sở nhập theo nguồn, không giới hạn CS1/CS2 trong dữ liệu vận hành. Dòng thiếu mã được lưu nháp; trùng/xung đột giữ staging, không gộp. Số lượng nguồn giữ nguyên; hồ sơ luôn = 1. Số lượng khác 1, NULL có cột, 0, âm hoặc chữ cần xác nhận đưa vào đối soát.</p></details>`)}
function registryImportLedger(p){
  const receipt=p.committed||{},current=receipt.current_devices||[],original=receipt.results||[];
  regModal('import-ledger','Nguồn Excel này đã được nhập',`<p class="warning-box">Lần nhập trước đã hoàn tất. Xem trước lại không nhập mới hoặc tự khôi phục hồ sơ đã hủy. Muốn khôi phục, mở đúng hồ sơ và xác nhận riêng.</p>${current.length?`<h3>Trạng thái hồ sơ hiện tại</h3>${current.map(d=>`<div class="record"><button type="button" class="asset-link" data-ledger-device="${esc(d.device_id)}">${esc(d.device_id)}</button><p>${regState(d.state)} · phiên bản ${esc(d.revision)}</p><small>${d.status==='ALREADY_IMPORTED_CANCELLED'?'Đã nhập trước đó · hồ sơ hiện đã hủy nháp':'Đã nhập trước đó'}</small></div>`).join('')}`:''}<details><summary>Kết quả lần nhập gốc · không phải trạng thái hiện tại</summary><pre>${esc(JSON.stringify(displayRecordData(original),null,2))}</pre></details>${!current.length?original.filter(d=>d.device_id).map(d=>`<p><button type="button" class="asset-link" data-ledger-device="${esc(d.device_id)}">Mở hồ sơ ${esc(d.device_id)}</button></p>`).join(''):''}`);
  dialog.querySelectorAll('[data-ledger-device]').forEach(b=>b.onclick=()=>{closeRegistryDialog(true);registryDetail(b.dataset.ledgerDevice).catch(e=>toast(e.message,true))});
}

function registryDraftFinancePreview(f){if(!f)return 'Không có nguồn tài chính';return `<strong>Chưa xác nhận kế toán</strong><dl>${Object.entries(f.fields).map(([k,v])=>`<dt>${esc({original_cost:'Nguyên giá',accumulated_depreciation:'Giá trị khấu hao',remaining_value:'Giá trị còn lại',as_of_year:'Năm chốt tính'}[k])}</dt><dd>${esc(v.value??'Thiếu')} (${esc(v.status)})${v.missing_formula_cache?' · Công thức thiếu cache':''}</dd>`).join('')}</dl><p>Đối chiếu riêng: ${esc(f.reconciliation?.status)} · khấu hao ${esc(f.reconciliation?.accumulated_depreciation??'Thiếu')} · còn lại ${esc(f.reconciliation?.remaining_value??'Thiếu')}</p>${f.reconciliation?.differences?.length?'<p class="warning-box">Nguồn khác phép tính; giữ nguyên giá trị nguồn.</p>':''}<details><summary>Nguồn, công thức, cache và năm chốt</summary><pre>${esc(JSON.stringify(displayRecordData(f),null,2))}</pre></details>`}
function registryDraftFinancePanel(sources){if(!Array.isArray(sources)||!sources.length)return '';return `<section class="panel" id="reg-finance"><div class="panel-head"><h2>Tài chính · nguồn chưa xác nhận</h2></div><div class="panel-body"><p class="warning-box">Nguồn và cache chưa xác nhận kế toán. Phép tính đối chiếu riêng dùng năm đưa vào sử dụng, tỷ lệ 12,5%, tối đa 8 năm; không nhân/chia tiền theo số lượng. Giá trị nguồn được giữ nguyên.</p>${sources.map(f=>`<p>${esc(f.sheet)}!${esc(f.row)} · ${esc(f.batch_id)}</p>${f.status==='UNCONFIRMED'?registryDraftFinancePreview(f.values):`<pre>${esc(JSON.stringify(displayRecordData(f.values),null,2))}</pre>`}${f.current_reconciliation?`<p>Đối chiếu theo hồ sơ hiện tại: ${esc(f.current_reconciliation.status)} · khấu hao ${esc(f.current_reconciliation.accumulated_depreciation??'Thiếu')} · còn lại ${esc(f.current_reconciliation.remaining_value??'Thiếu')}</p>`:''}${f.commissioned_year_changed?'<p class="warning-box">Năm đưa vào sử dụng đã thay đổi sau nhập nguồn; phép tính hiện tại có thể thay đổi.</p>':''}`).join('')}</div></section>`}

function registryPreviewForm(p){if(p.import_state==='COMMITTED')return registryImportLedger(p);R.preview=p;regModal('commit','Đối soát trước nhập',`<p>${p.rows.length} dòng · ${esc(JSON.stringify(p.counts))}</p><p class="mini-info">Chỉ dòng được chọn và không xung đột mới nhập. Nguồn đã nhập là no-op. Tất cả bản mới/cập nhật được lưu nháp.</p><div class="registry-preview table-wrap"><table><thead><tr><th>CHỌN</th><th>DÒNG</th><th>MÃ TÀI SẢN</th><th>MÃ BHXH</th><th>SL NGUỒN → HỒ SƠ</th><th>TÀI CHÍNH NHÁP</th><th>KIỂM TRA</th></tr></thead><tbody>${p.rows.map(r=>`<tr><td><input type="checkbox" name="selected_row" value="${r.row}" ${r.status==='CONFLICT'?'disabled':'checked'} aria-label="Chọn dòng ${r.row}"></td><td>${r.row}</td><td>${raw(r.data.asset_code)}</td><td>${raw(r.data.bhxh_code)}</td><td>${esc(r.quantity_source?.raw_present?JSON.stringify(r.quantity_source.raw_value):'Không có cột')} → 1<small>${esc(quantityLabel(r.quantity_source?.status))}</small></td><td>${registryDraftFinancePreview(r.draft_finance)}</td><td>${esc(r.status)}<small>${[...r.problems,...(r.flags||[])].map(esc).join('; ')}</small></td></tr>`).join('')}</tbody></table></div>${p.rows.some(r=>r.status!=='CONFLICT'&&r.status!=='NO_OP_SOURCE_ALREADY_IMPORTED'&&r.quantity_source?.requires_ack)?'<label class="ack"><input name="quantity_reconciliation_ack" type="checkbox"> Tôi xác nhận đưa số lượng nguồn khác 1/không hợp lệ vào đối soát, giữ hồ sơ = 1; không tách máy hoặc tính lại tiền.</label>':''}`)}
// Catalog import is isolated from device import; the server owns the immutable preview.
function catalogImportForm(){
  if(!can('catalog_edit'))return;
  regModal('catalog-preview','Nhập Excel đơn vị & nhân sự · xem trước',`<p class="mini-info">Chọn workbook .xlsx tối đa 8 MiB. Xem trước và chọn từng dòng trước khi ghi danh mục. Tên trùng không được tự gộp; danh mục không tạo tài khoản hoặc cấp quyền.</p><p class="mini-info">Tiêu đề ở dòng 5. Sheet Don_vi: STT, Mã đơn vị, Tên khoa/phòng/trung tâm hoặc nhóm, Loại, Nhóm cơ cấu. Sheet Nhan_su: STT, Họ và tên, Chức vụ, Mã đơn vị, Khoa/phòng/trung tâm hoặc nhóm. Mã đơn vị dùng để liên kết; không tự suy ra từ tên.</p><label class="field">Workbook<input name="file" type="file" accept=".xlsx" required></label>`);
}
function catalogRowBlocked(row){return !!row.errors?.length||['CONFLICT','ERROR','BLOCKED','INVALID','IMPORTED'].includes(row.status)}
function catalogImportPreviewForm(preview){
  R.catalogPreview=preview;
  const rows=preview.rows||[],valid=rows.filter(r=>!catalogRowBlocked(r));
  const message=m=>typeof m==='string'?m:(m.message||m.code||JSON.stringify(m));
  regModal('catalog-commit','Đối soát đơn vị & nhân sự trước nhập',`<p><strong>${esc(preview.filename||'Workbook đã xem trước')}</strong></p><p>${rows.length} dòng · ${valid.length} dòng không có lỗi. Chỉ ghi những dòng được chọn.</p><p class="mini-info">Bỏ chọn để giữ lại ngoài đợt nhập. Khi chọn nhân sự thuộc đơn vị mới, cần chọn cả dòng đơn vị tương ứng. Với người trùng tên, phải xác nhận riêng từng dòng là người khác; không dùng chức vụ hoặc số thứ tự để suy ra danh tính.</p><div class="registry-preview table-wrap catalog-import-preview"><table><thead><tr><th>CHỌN</th><th>NGUỒN / LOẠI</th><th>NỘI DUNG</th><th>KIỂM TRA</th></tr></thead><tbody>${rows.map(r=>`<tr><td><input type="checkbox" name="catalog_selected" value="${esc(r.key)}" ${catalogRowBlocked(r)?'disabled':r.requires_review?'':'checked'} aria-label="Chọn ${esc(r.sheet)} dòng ${r.row}"></td><td>${esc(r.sheet)}!${esc(r.row)}<small>${r.kind==='person'?'Nhân sự':'Đơn vị'}</small></td><td>${esc(r.data?.name||'')}<small>${esc(r.data?.code||r.data?.title||'')}</small><small>${esc(r.data?.source_department_code||r.data?.department_code||r.data?.department_id||'')}</small><small>${esc(r.data?.source_department_name||r.department_name||'')}</small>${r.kind==='department'?`<small>Loại: ${esc(r.data?.unit_type||'')} · Nhóm cơ cấu: ${esc(r.data?.structure_group||'')}</small>`:''}${(r.existing_matches||[]).map(m=>`<small>Đã có: ${esc(m.name)} · ${esc(m.title||'')} · đơn vị ${esc(m.department_id||'chưa rõ')} · ID ${esc(m.id)}</small>`).join('')}${r.existing_id?`<small>ID: ${esc(r.existing_id)}</small>`:''}</td><td>${esc(r.status)}${(r.errors||[]).map(m=>`<small class="form-error">${esc(message(m))}</small>`).join('')}${(r.warnings||[]).map(m=>`<small>${esc(message(m))}</small>`).join('')}${r.requires_review&&!catalogRowBlocked(r)?`<label class="check-field"><input type="checkbox" name="catalog_reviewed" value="${esc(r.key)}"> Tôi đã đối chiếu và xác nhận đây là người khác, cần tạo bản ghi riêng.</label>`:''}</td></tr>`).join('')}</tbody></table></div>${rf('reason','','text',true,'Lý do và căn cứ nhập danh mục')}<label class="check-field"><input name="catalog_commit_confirm" type="checkbox" required> Tôi xác nhận nhập các dòng đã chọn và đã kiểm tra lỗi, cảnh báo.</label><p class="mini-info">Hủy trước khi gửi sẽ không ghi danh mục. Sau khi gửi, đóng cửa sổ không hủy yêu cầu. Nếu mất kết nối, giữ biểu mẫu và gửi lại để kiểm tra đúng yêu cầu, tránh nhập lặp.</p>`);
}
function catalogCommitPayload(p,form,body){
  if(p.commitBody)return p.commitBody;
  if(!form.elements.catalog_commit_confirm.checked)throw new Error('Cần xác nhận nhập các dòng đã chọn.');
  const selected=[...form.querySelectorAll('[name=catalog_selected]:checked')].filter(n=>!n.disabled).map(n=>n.value);
  const reviewed=[...form.querySelectorAll('[name=catalog_reviewed]:checked')].map(n=>n.value);
  if(!selected.length)throw new Error('Chọn ít nhất một dòng không có lỗi.');
  const rows=p.catalogPreview.rows;
  if(selected.some(key=>!rows.some(r=>r.key===key&&!catalogRowBlocked(r))))throw new Error('Dòng được chọn không hợp lệ.');
  if(rows.some(r=>selected.includes(r.key)&&r.requires_review&&!reviewed.includes(r.key)))throw new Error('Xác nhận riêng từng người trùng tên đã chọn.');
  const reason=form.elements.reason.value.trim();if(!reason)throw new Error('Nhập lý do và căn cứ nhập danh mục.');
  p.commitBody={...body,preview_id:p.catalogPreview.preview_id,selected_keys:selected,reviewed_keys:reviewed.filter(key=>selected.includes(key)),reason};
  // Freeze the request after first submission: retries must use the same key AND payload.
  for(const node of form.querySelectorAll('#registry-fields input,#registry-fields textarea,#registry-fields select'))node.disabled=true;
  return p.commitBody;
}
function fileBase64(file){return new Promise((resolve,reject)=>{const reader=new FileReader();reader.onload=()=>resolve(String(reader.result).split(',')[1]);reader.onerror=reject;reader.readAsDataURL(file)})}
$('#registry-form').addEventListener('submit',async e=>{
  e.preventDefault();const p=R.pendingModal,form=e.target;
  if(!p||p.action==='import-ledger'||p.busy||!registryDialogCurrent(p)||!form.reportValidity())return;
  const values=Object.fromEntries(new FormData(form)),body={simulation_ack:form.elements.simulation_ack.checked,request_key:p.key},button=form.querySelector('[type=submit]');
  if(!body.simulation_ack)return;p.busy=true;button.disabled=true;
  const current=()=>registryDialogCurrent(p);let result;
  try{
    if(p.action==='lifecycle'){
      const action=values.lifecycle_action,fields={basis:values.basis,evidence:[...form.elements.lifecycle_evidence.selectedOptions].map(o=>{const [document_id,version_id]=o.value.split('|');return {document_id,version_id}})};
      if(action==='classify')fields.technical=values.technical;
      for(const key of ['custody_location','custodian','decision_ref','handover_ref','accounting_ref'])if(values[key])fields[key]=values[key];
      result=await api('/api/registry/lifecycle-action/'+action,{...body,device_id:p.detail.device_id,expected_revision:p.detail.revision,expected_lifecycle_revision:p.lifecycleRevision,reason:values.reason,fields});
      if(current()){closeRegistryDialog(true);await registryDetail(p.detail.device_id,false)}
    }else if(p.action==='finance-save'){
      result=await api('/api/registry/finance-save',registryFinancePayload(p,form,body));
      if(current()){closeRegistryDialog(true);await registryDetail(p.detail.device_id,false)}
    }else if(p.action==='save'){
      body.data={};for(const k of Object.keys(labels)){const input=form.elements.namedItem(k);if(input)body.data[k]=input.value===''?null:input.value}
      Object.assign(body.data,readComposition(form));
      body.data.commissioned_year=body.data.commissioned_year==null?null:Number(body.data.commissioned_year);
      for(const k of ['asset_code_verified','bhxh_code_verified'])body.data[k]=form.elements[k].checked;
      body.reason=values.reason;if(p.editing){body.device_id=p.editing.device_id;body.expected_revision=p.editing.revision}else if(values.inspection_type){body.inspection_type=values.inspection_type;body.inspection_basis=values.inspection_basis}
      result=await api('/api/registry/save',body);if(current()){closeRegistryDialog(true);await registryDetail(result.device_id)}
    }else if(['cancel-draft','restore-draft'].includes(p.action)){
      result=await api('/api/registry/'+p.action,registryCancellationPayload(p,form,body));
      if(current()){closeRegistryDialog(true);await registryDetail(p.detail.device_id,false)}
    }else if(p.action==='confirm'){
      Object.assign(body,{device_id:p.detail.device_id,expected_revision:p.detail.revision,expected_hash:p.detail.data_hash,reason:values.reason});
      result=await api('/api/registry/confirm',body);if(current()){closeRegistryDialog(true);await registryDetail(result.device_id)}
    }else if(p.action==='link'){
      body.device_id=p.detail.device_id;body.expected_revision=p.detail.revision;body.kind=values.kind;body.reference={};
      for(const [k,v] of Object.entries(values))if(!['kind','simulation_ack'].includes(k))body.reference[k]=v===''?null:['signed_at','handover_at','responsibility_effective_at','release_effective_at'].includes(k)?utc7ISO(v):v;
      delete body.reference.composition_scope_kind;delete body.reference.composition_scope_id;const selection=readCompositionScope(form);if(selection){body.reference.operation_scope=selection;if(selection.kind==='COMPONENTS')body.reference.component_ids=selection.component_ids;}
      result=await api('/api/registry/link',body);if(current()){closeRegistryDialog(true);await registryDetail(body.device_id,false)}
    }else if(p.action==='upload'){
      await submitDossierUploads(p,form,values,body,current);
    }else if(p.action==='preview'){
      const file=form.elements.file.files[0];if(file.size>8*1024*1024)throw new Error('Workbook tối đa 8 MiB');
      Object.assign(body,{file_name:file.name,base64:await fileBase64(file)});if(!current())return;
      result=await api('/api/registry/import-preview',body);if(current()){closeRegistryDialog(true);registryPreviewForm(result)}
    }else if(p.action==='commit'){
      body.batch_id=p.preview.batch_id;body.quantity_reconciliation_ack=form.elements.quantity_reconciliation_ack?.checked===true;body.selected_rows=[...form.querySelectorAll('[name=selected_row]:checked')].map(x=>Number(x.value));
      result=await api('/api/registry/import-commit',body);if(current()){closeRegistryDialog(true);S.registryId=null;await registryPage()}
    }else if(p.action==='catalog-preview'){
      const file=form.elements.file.files[0];
      if(!file||!/\.xlsx$/i.test(file.name))throw new Error('Chọn tệp Excel .xlsx.');
      if(file.size>8*1024*1024)throw new Error('Workbook tối đa 8 MiB.');
      const encoded=await fileBase64(file);if(!current())return;
      Object.assign(body,{filename:file.name,content_base64:encoded});
      result=await api('/api/registry/catalog-import-preview',body);
      if(current()){closeRegistryDialog(true);catalogImportPreviewForm(result)}
    }else if(p.action==='catalog-commit'){
      result=await api('/api/registry/catalog-import-commit',catalogCommitPayload(p,form,body));
      if(current()){closeRegistryDialog(true);await catalogPage()}
    }else if(p.action==='catalog'){
      body.kind=p.catalogKind;body.reason=values.reason;body.selectable=form.elements.selectable.checked;body.different_person_ack=form.elements.different_person_ack?.checked===true;
      body.data={name:values.name,title:values.title||null,code:p.catalogKind==='department'?(values.code||null):null,department_id:values.department_id||null,notes:values.notes||null,effective_at:values.effective_at||null};
      if(p.catalogKind==='department'){body.data.unit_type=values.unit_type||null;body.data.structure_group=values.structure_group||null;}
      if(p.catalogEditing){body.id=p.catalogEditing.id;body.expected_revision=p.catalogEditing.revision}
      result=await api('/api/registry/catalog-save',body);if(current()){closeRegistryDialog(true);await catalogPage()}
    }
    if(p.actor===S.current?.id)toast(p.action==='upload'?'Đã nhận '+p.uploads.filter(x=>x.done).length+' tệp; '+p.uploads.filter(x=>x.skipped).length+' tệp bỏ khỏi đợt này.':['preview','catalog-preview'].includes(p.action)?contextLabel('Đã lưu nguồn để xem trước; chưa nhập dữ liệu.','Đã lưu nguồn kiểm thử để xem trước; chưa nhập hồ sơ.'):contextLabel('Đã ghi vào dữ liệu vận hành; lịch sử và nguồn được giữ nguyên.','Đã lưu trên bản thử; lịch sử và nguồn được giữ nguyên.'));
  }catch(error){if(current())$('#registry-error').textContent=error.message+(p.uploads?' Đã nhận '+p.uploads.filter(x=>x.done).length+'/'+p.uploads.length+' tệp. Gửi lại sẽ kiểm tra đúng yêu cầu đã gửi.':'');else if(p.actor===S.current?.id)toast('Thao tác '+p.action+' chưa xác nhận hoàn tất: '+error.message,true)}
  finally{p.busy=false;if(R.pendingModal===p)button.disabled=false;}
});
async function catalogPage(){
  const view=S.viewSeq=(S.viewSeq||0)+1,actor=S.current?.id;if(R.catalogActor!==actor){R.catalogActor=actor;R.catalogFilters={};R.catalogOffset=0;}
  const f=R.catalogFilters||{},[page,catalogs]=await queryLoad('cat',async()=>[await api('/api/registry/catalog-page?'+new URLSearchParams({...f,limit:50,offset:R.catalogOffset||0})),await api('/api/registry/catalogs')]);if(view!==S.viewSeq||actor!==S.current?.id)return;
  R.catalogs=catalogs;if(R.catalogOffset&&R.catalogOffset>=page.total){R.catalogOffset=0;return catalogPage();}
  const departments=catalogs.filter(c=>c.kind==='department'),people=catalogs.filter(c=>c.kind==='person');
  $('#main').innerHTML=head('Đơn vị & nhân sự',`${departments.length} đơn vị/nhóm và ${people.length} nhân sự trong quyền xem trước lọc; danh mục không cấp tài khoản/quyền.`,can('catalog_edit')?'<div class="actions"><button id="cat-import" class="btn secondary">Nhập Excel · xem trước</button><button id="cat-department" class="btn secondary">＋ Đơn vị</button><button id="cat-person" class="btn primary">＋ Nhân sự</button></div>':'')+`<section class="panel panel-body"><form id="cat-filter" class="query-filters">${queryField('q','Tìm mã, tên, chức danh hoặc ID',f.q).replace('name="q"','name="q" id="cat-search"')}${querySelect('kind','Loại danh mục',[{value:'department',label:'Đơn vị/nhóm'},{value:'person',label:'Nhân sự'}],f.kind)}${querySelect('selectable','Khả năng chọn mới',[{value:'1',label:'Có thể chọn mới'},{value:'0',label:'Đã ngừng chọn mới'}],f.selectable)}<div class="actions"><button class="btn secondary">Lọc</button><button type="button" class="btn secondary" id="cat-clear">Xóa lọc</button></div><details class="query-advanced"><summary>Lọc khoa, cơ cấu và mốc hiệu lực nguồn</summary><div>${querySelect('department_id','Nhân sự thuộc khoa/đơn vị',page.departments,f.department_id)}${querySelect('unit_type','Loại đơn vị theo nguồn',page.filter_options?.unit_type||[],f.unit_type)}${querySelect('structure_group','Nhóm cơ cấu theo nguồn',page.filter_options?.structure_group||[],f.structure_group)}${queryField('effective_from','Mốc hiệu lực được cung cấp từ',f.effective_from,'date')}${queryField('effective_to','Mốc hiệu lực được cung cấp đến',f.effective_to,'date')}</div><p class="mini-info">Mốc hiệu lực là ngày được cung cấp trong danh mục; không suy ra hiệu lực tài khoản hoặc quyền ứng dụng.</p></details></form></section><section class="panel">${queryPager(page,'cat')}<div class="table-wrap"><table><thead><tr><th>LOẠI</th><th>MÃ / ID</th><th>TÊN / CHỨC DANH</th><th>ĐƠN VỊ</th><th>CHỌN MỚI</th><th>THAO TÁC</th></tr></thead><tbody id="cat-rows">${page.rows.map(c=>`<tr data-cat-row><td>${c.kind==='person'?'Nhân sự':'Đơn vị/nhóm'}</td><td>${raw(c.code)}<small class="code">${esc(c.id)}</small></td><td>${esc(c.name)}<small>${esc(c.kind==='department'?[c.data.unit_type,c.data.structure_group].filter(Boolean).join(' · '):(c.data.title??''))}</small></td><td>${esc(catalogs.find(x=>x.id===c.department_id)?.name??c.data.source_department_name??'')}</td><td>${c.selectable?'Có thể chọn':'Đã ngừng'}</td><td>${can('catalog_edit')?`<button class="btn secondary small" data-cat-edit="${esc(c.id)}">Sửa</button>`:''}</td></tr>`).join('')||queryEmpty(6)}</tbody></table></div></section>`;
  $('#cat-filter').onsubmit=e=>{e.preventDefault();R.catalogFilters=queryValues(e.target);R.catalogOffset=0;catalogPage().catch(e=>toast(e.message,true));};$('#cat-clear').onclick=()=>{R.catalogFilters={};R.catalogOffset=0;catalogPage().catch(e=>toast(e.message,true));};queryBindPager(page,'cat',offset=>{R.catalogOffset=offset;catalogPage().catch(e=>toast(e.message,true));},can('catalog_edit')&&['/api/registry/catalog-export',f,'don-vi-nhan-su']);
  if($('#cat-import'))$('#cat-import').onclick=()=>catalogImportForm();if($('#cat-department'))$('#cat-department').onclick=()=>catalogForm('department');if($('#cat-person'))$('#cat-person').onclick=()=>catalogForm('person');document.querySelectorAll('[data-cat-edit]').forEach(b=>b.onclick=()=>{const c=catalogs.find(c=>c.id===b.dataset.catEdit);catalogForm(c.kind,c);});
}
function catalogForm(kind,c=null){R.catalogKind=kind;R.catalogEditing=c;const data=c?.data||{};regModal('catalog',kind==='person'?'Nhân sự · danh tính riêng, không cấp quyền':'Đơn vị · mã do người nhập',rf('name',c?.name??'','text',true,'Tên theo nguồn')+(kind==='department'?rf('code',c?.code??'','text',!c,'Mã đơn vị nguyên văn; không tự cấp mã')+rf('unit_type',data.unit_type??'','text',false,'Loại theo nguồn')+rf('structure_group',data.structure_group??'','text',false,'Nhóm cơ cấu theo nguồn'):rf('title',data.title??'','text',false,'Chức vụ nguyên văn')+`<label class="field">Đơn vị/nhóm<select name="department_id"><option value="">Chưa liên kết</option>${options('department',c?.department_id,true)}</select></label>`)+rf('effective_at',data.effective_at??'','date',false,'Mốc hiệu lực được cung cấp · không bù quá khứ')+rf('notes',data.notes??'')+`<label class="check-field"><input name="selectable" type="checkbox" ${c?.selectable===0?'':'checked'}> Cho phép chọn mới</label>`+(kind==='person'?'<label class="check-field"><input name="different_person_ack" type="checkbox"> Nếu tên trùng, tôi xác nhận đây là cá nhân khác sau đối chiếu</label>':'')+rf('reason','','text',true,'Lý do thay đổi và nguồn'))}

function attachmentReady(v){return (v.usable??(v.safety==='CLEAN'))&&['READY','PRESERVED','NO_BENEFIT'].includes(v.process_status)}
function lifecycleNotice(state){return state?.operational_blocker?`<p class="warning-box" role="status">${esc(state.operational_blocker)}</p>`:''}
const attachmentStatuses={CHECKING:'Đang kiểm tra',PROCESSING:'Đang xử lý',READY:'Sẵn sàng tải bản gốc',PRESERVED:'Đã giữ bản gốc',NO_BENEFIT:'Đã giữ bản gốc',QUARANTINE:'Cách ly · chưa được tải',ERROR:'Có lỗi · giữ nguồn để đối soát'};
function attachmentVersion(v){
  const ready=attachmentReady(v),url=APP_MOUNT+'/api/registry/file/'+encodeURIComponent(v.id);
  return `<p><strong data-file-status="${esc(v.id)}" data-process="${esc(v.process_status)}">${esc(attachmentStatuses[v.process_status]||v.process_status)}</strong> · ${esc(v.file_name)}${ready?` · <a data-original href="${url}">↓ Tải xuống</a>${(!v.validation_policy&&(v.mime==='application/pdf'||v.mime?.startsWith('image/')))?` · <a data-open-original href="${url}?inline=1" target="_blank" rel="noopener">Xem trước / bản gốc</a>`:''}`:''}</p>${v.validation_policy?'<p class="mini-info">Đã kiểm tra định dạng và nội dung; chưa quét mã độc.</p>':!ready?'<p class="mini-info">Chưa xác nhận an toàn; chờ kiểm tra trước khi xem/tải.</p>':''}`;
}
function attachmentHistory(doc,deviceId,editable){return `<p>Mã tài liệu: ${esc(doc.id)} · ${esc(doc.classification)}</p>${doc.versions.map(v=>`<section class="record"><h4>Phiên bản ${v.revision}</h4>${attachmentVersion(v)}<p>Người tải: ${esc(v.presentation?.actor?.label||'Chưa có tên người tải')} · ${esc(recordTime(v.uploaded_at))}</p><p class="mono file-hash">SHA-256: ${esc(v.source_sha||v.file_sha256)}</p><dl class="detail-grid">${detailItem('Mã phiên bản',v.id)}${detailItem('MIME',v.mime)}${detailItem('Chính sách lưu',v.storage_policy)}${detailItem('Căn cứ trạng thái tệp',v.storage_reason)}${Object.entries(v.metadata||{}).map(([k,value])=>detailItem(k,value)).join('')}</dl>${editable&&can('files_write')&&['QUARANTINE','ERROR'].includes(v.process_status)?`<button class="btn secondary small" data-file-retry="${esc(v.id)}">Kiểm tra lại</button>`:''}</section>`).join('')}${editable&&can('files_write')?`<button class="btn secondary small" data-doc-unlink="${esc(doc.id)}" data-device="${esc(deviceId)}">Bỏ liên kết khỏi hồ sơ này · vẫn giữ bản gốc</button>`:''}`;}
function attachmentRecords(documents,deviceId,editable=false){
  return documents.map(doc=>{const latest=doc.versions.find(v=>v.revision===doc.revision);return `<article class="record dossier-file" data-attachment-document="${esc(doc.id)}"><h3>${esc(doc.title)}</h3>${latest?attachmentVersion(latest):'<p>Chưa đủ thông tin phiên bản hiện tại.</p>'}${latest&&attachmentReady(latest)&&latest.mime?.startsWith('image/')?`<a data-preview href="${APP_MOUNT}/api/registry/preview/${encodeURIComponent(latest.id)}?kind=view" target="_blank" rel="noopener"><img loading="lazy" class="asset-photo" data-thumb-src="${APP_MOUNT}/api/registry/preview/${encodeURIComponent(latest.id)}?kind=thumb" src="${APP_MOUNT}/api/registry/preview/${encodeURIComponent(latest.id)}?kind=thumb" alt="Ảnh xem trước: ${esc(doc.title)}"></a><small class="source-note">Ảnh xem trước chỉ giúp tìm tệp; đối chiếu Model/Serial bằng bản gốc.</small>`:''}${latest?`<small>${Number(latest.size_bytes).toLocaleString('vi')} bytes · ${esc(recordTime(latest.uploaded_at))}</small>`:''}<details ${doc.history_loaded===false?`data-document-history="${esc(doc.id)}"`:''}><summary>Chi tiết/Lịch sử · ${doc.version_count??doc.versions.length} phiên bản</summary><div data-document-history-body>${doc.history_loaded===false?'Mở để tải các phiên bản được phép xem.':attachmentHistory(doc,deviceId,editable)}</div></details></article>`;}).join('')||'<p class="mini-info">Chưa có tệp trong phạm vi quyền hiện tại.</p>';
}
function dossierFolders(d){
  const folders=d.document_folders?.folders||dossierFolderNames.map(([id,name])=>({id,name,document_ids:id==='OTHER'?d.documents.map(x=>x.id):[]}));
  return `<div class="dossier-folders">${folders.map(f=>`<details class="dossier-folder" data-dossier-folder="${f.id}"><summary>${esc(f.name)} <small>· ${f.document_ids.length} tệp được phép xem</small></summary><div data-folder-body></div></details>`).join('')}</div><p class="mini-info">Tệp cũ chưa rõ nhóm nằm trong Tài liệu khác. Số tệp tính theo tài liệu riêng, không theo số phiên bản.</p>`;
}
function bindDossierFolders(d){
  const folders=d.document_folders?.folders||dossierFolderNames.map(([id,name])=>({id,name,document_ids:id==='OTHER'?d.documents.map(x=>x.id):[]})),byId=new Map(d.documents.map(doc=>[doc.id,doc]));
  const records=ids=>attachmentRecords(ids.map(id=>byId.get(id)).filter(Boolean),d.device_id,d.state!=='CANCELLED');
  const bind=()=>bindAttachmentActions(d.device_id,()=>registryDetail(d.device_id,false));
  document.querySelectorAll('[data-dossier-folder]').forEach(node=>{const f=folders.find(f=>f.id===node.dataset.dossierFolder);let loaded=false;node.ontoggle=()=>{if(!node.open||loaded)return;loaded=true;const box=node.querySelector('[data-folder-body]');
    box.innerHTML=f.id==='REPAIR_PHOTO'?`${(f.groups||[]).map(g=>`<details class="dossier-repair" data-repair-request="${esc(g.request_id)}"><summary>Ảnh Sửa chữa lần ${g.number}${g.job_title?' · '+esc(g.job_title):''} <small>· ${g.document_ids.length} tệp</small></summary><div data-repair-body></div></details>`).join('')}${f.unresolved_document_ids?.length?'<p class="warning-box">Chưa đủ căn cứ gắn các tệp sau vào một phiếu sửa chữa; chưa đánh số nhóm.</p>'+records(f.unresolved_document_ids):''}${!f.document_ids.length&&!f.groups?.length?records([]):''}`:records(f.document_ids);
    box.querySelectorAll('[data-repair-request]').forEach(group=>{const g=f.groups.find(g=>g.request_id===group.dataset.repairRequest);let shown=false;group.ontoggle=()=>{if(!group.open||shown)return;shown=true;group.querySelector('[data-repair-body]').innerHTML=`<p class="mini-info">${esc(g.title)} · ${esc(g.request_id)}</p>`+records(g.document_ids);bind();};});bind();
  };});
}
function dossierReferences(d){
  const groups=d.document_folders?.folders.find(f=>f.id==='REPAIR_PHOTO')?.groups||[];
  const kinds={HO_SO:'Hồ sơ',QUYET_DINH:'Quyết định',BAN_GIAO:'Bàn giao',BAO_TRI:'Bảo trì',SUA_CHUA:'Sửa chữa',KIEM_DINH:'Kiểm định',HIEU_CHUAN:'Hiệu chuẩn',TAI_CHINH:'Tài chính'};
  return `<p>${groups.length} phiếu sửa chữa đã có căn cứ</p>${d.document_folders?.unconfirmed_request_count?`<p class="warning-box">${d.document_folders.unconfirmed_request_count} phiếu chưa đủ căn cứ xác định là sửa chữa; chưa tính vào số lần.</p>`:''}<p class="mini-info">${esc(d.document_folders?.count_basis||'Chưa đủ căn cứ xác định số lần sửa chữa.')}</p>${groups.map(g=>`<details class="record dossier-reference"><summary>Sửa chữa lần ${g.number} · ${esc(g.job_title||g.title)}</summary><p>${esc(g.request_id)} · ${esc(g.status)} · ${esc(recordTime(g.created_at))}</p>${d.legacy_asset_id?`<button class="btn secondary small" data-dossier-repair="${esc(g.request_id)}">Mở hồ sơ liên quan</button>`:''}</details>`).join('')}${d.links.filter(l=>!['REPAIR_ATTACHMENT','REPAIR_ATTACHMENT_UNLINK'].includes(l.reference?.relation)).map(l=>`<details class="record dossier-reference"><summary>${esc(kinds[l.kind]||l.kind)} · ${esc(l.reference.document_number||l.reference.source_ref||'Tham chiếu')}</summary><dl class="detail-grid">${Object.entries(displayRecordData(l.reference)).map(([k,v])=>detailItem(k,typeof v==='object'?JSON.stringify(v):v)).join('')}</dl><small>Bản thiết bị ${l.device_revision} · ${esc(recordTime(l.at))}</small></details>`).join('')}`;
}
async function uploadAttachment(body,file,flow=null){if(flow&&!flowCurrent(flow))throw staleResponse();return guardedRequest('/api/registry/upload-stream',{method:'POST',headers:{'Content-Type':'application/octet-stream','X-CSRF-Token':S.csrf,'X-Attachment-Metadata':encodeURIComponent(JSON.stringify(S.operational?operationalPayload(body):body))},body:file},60000,flow)}
function bindAttachmentPreviews(){
  document.querySelectorAll('.dossier-file img[data-thumb-src]').forEach(img=>{if(img.dataset.previewBound)return;img.dataset.previewBound='1';let retries=0;const stamp=sessionStamp(),view=S.viewSeq,current=()=>view===S.viewSeq&&sessionMatches(stamp)&&img.isConnected;
    const button=document.createElement('button');button.type='button';button.className='btn secondary small';button.textContent='Thử lại ảnh xem trước';button.hidden=true;img.closest('a').after(button);
    const retry=()=>{if(!current())return;button.hidden=true;img.hidden=false;img.src=img.dataset.thumbSrc;};
    img.onload=()=>{if(current()){button.hidden=true;img.hidden=false;}};
    img.onerror=()=>{if(!current())return;if(retries<2){retries++;setTimeout(retry,400*retries);}else{img.hidden=true;button.hidden=false;}};
    button.onclick=()=>{retries=0;retry();};
  });
}
function bindAttachmentControls(refresh){document.querySelectorAll('[data-doc-unlink]').forEach(b=>b.onclick=async()=>{const reason=prompt('Lý do bỏ liên kết (bản gốc vẫn được giữ):');if(!reason)return;try{await api('/api/registry/unlink',{simulation_ack:true,request_key:crypto.randomUUID(),document_id:b.dataset.docUnlink,device_id:b.dataset.device,reason});await refresh()}catch(e){toast(e.message,true)}});document.querySelectorAll('[data-file-retry]').forEach(b=>b.onclick=async()=>{try{await api('/api/registry/retry-file',{simulation_ack:true,request_key:crypto.randomUUID(),version_id:b.dataset.fileRetry});await refresh()}catch(e){toast(e.message,true)}});}
let attachmentPollTimer;
function bindAttachmentActions(id,refresh){bindAttachmentPreviews();if(attachmentPollTimer)clearTimeout(attachmentPollTimer);bindStorageMetrics();document.querySelectorAll('[data-document-history]').forEach(node=>{if(node.dataset.historyBound)return;node.dataset.historyBound='1';let busy=false,loaded=false;const view=S.viewSeq,actor=S.current?.id;node.ontoggle=async()=>{if(!node.open||busy||loaded)return;busy=true;try{const doc=await api('/api/registry/document-history/'+encodeURIComponent(node.dataset.documentHistory)+'?device_id='+encodeURIComponent(id));if(view!==S.viewSeq||actor!==S.current?.id)return;node.querySelector('[data-document-history-body]').innerHTML=attachmentHistory(doc,id,R.detail?.state!=='CANCELLED');loaded=true;bindAttachmentControls(refresh);}catch(error){if(view===S.viewSeq&&actor===S.current?.id)node.querySelector('[data-document-history-body]').textContent=error.message;}finally{busy=false;}};});bindAttachmentControls(refresh);document.querySelectorAll('[data-dossier-repair]').forEach(b=>b.onclick=()=>{S.requestId=b.dataset.dossierRepair;showAsset(R.detail.legacy_asset_id);});const view=S.viewSeq,actor=S.current?.id;const pending=[...new Map([...document.querySelectorAll('[data-file-status]')].filter(n=>['CHECKING','PROCESSING'].includes(n.dataset.process)).map(n=>[n.dataset.fileStatus,n])).values()];if(pending.length)attachmentPollTimer=setTimeout(async()=>{if(view!==S.viewSeq||actor!==S.current?.id)return;try{const statuses=[];for(const n of pending){if(view!==S.viewSeq||actor!==S.current?.id)return;statuses.push(await api('/api/registry/file-status/'+encodeURIComponent(n.dataset.fileStatus)));}if(view===S.viewSeq&&actor===S.current?.id){if(statuses.some(v=>!['CHECKING','PROCESSING'].includes(v.status)))await refresh();else bindAttachmentActions(id,refresh)}}catch(e){if(view===S.viewSeq&&actor===S.current?.id)toast(e.message,true)}},5000)}

function bindStorageMetrics(){const button=$('#reg-storage-metrics');if(button)button.onclick=async()=>{try{const m=await api('/api/registry/storage-metrics');const fields=[['Bytes gốc theo các lần tải',m.source_upload_bytes],['Bytes gốc duy nhất',m.unique_source_bytes],['Bytes tránh lưu trùng',m.dedup_avoided_bytes],['Bytes tiết kiệm nén lưu trữ',m.unique_compression_saved_bytes],['Bytes bản gốc đang lưu',m.original_stored_bytes],['Bytes ảnh xem trước',m.cache_bytes],['Bytes staging và ứng viên',m.staging_and_candidate_bytes],['Tổng bytes sau xử lý và vùng tạm/cache',m.total_after_including_temp_cache_bytes]];const box=$('#storage-metrics');box.hidden=false;box.innerHTML='<p class="mini-info">Số byte của tệp trong phạm vi quyền; chưa đo block đĩa vật lý. Nguồn giữ lại sau bỏ liên kết vẫn tính trong tổng của quản trị toàn bộ.</p><dl class="detail-grid">'+fields.map(([name,value])=>detailItem(name,Number(value).toLocaleString('vi'))).join('')+'</dl>'}catch(e){toast(e.message,true)}}}

async function registryLifecycleForm(d,requestedAction=null){
  const view=S.viewSeq,actor=S.current?.id;
  const lc=await api('/api/registry/lifecycle/'+encodeURIComponent(d.device_id));
  if(view!==S.viewSeq||actor!==S.current?.id||R.detail?.device_id!==d.device_id)return;
  const labels={classify:'Ghi nhận tình trạng kỹ thuật',irreparable:'Xác nhận không sửa được',reassess:'Đánh giá lại kết luận',pending:'Chuyển vào Kho thanh lý',withdraw:'Rút chờ thanh lý · vẫn dừng sử dụng',dispose:'Ghi nhận đã hoàn tất thanh lý'};
  if(!lc.allowed_actions.length||(requestedAction&&!lc.allowed_actions.includes(requestedAction))){toast('Quyền hoặc trạng thái hiện hành chưa cho phép cập nhật.',true);return;}
  const documents=d.documents.some(doc=>doc.history_loaded===false)?(await api('/api/registry/device/'+encodeURIComponent(d.device_id))).documents:d.documents;
  if(view!==S.viewSeq||actor!==S.current?.id||R.detail?.device_id!==d.device_id)return;
  const evidence=documents.flatMap(doc=>doc.versions.filter(attachmentReady).map(v=>`<option value="${esc(doc.id+'|'+v.id)}">${esc(doc.title)} · phiên bản ${esc(v.revision)}</option>`));
  if(requestedAction==='pending'&&!evidence.length){toast('Hãy gắn tài liệu đề xuất hoặc quyết định đã kiểm tra vào hồ sơ trước khi chuyển kho.',true);return;}
  const directPending=requestedAction==='pending';
  const actionField=directPending?'<input type="hidden" name="lifecycle_action" value="pending">':`<label class="field">Thao tác<select name="lifecycle_action">${lc.allowed_actions.map(a=>`<option value="${a}">${labels[a]}</option>`).join('')}</select></label>`;
  const title=directPending?'Chuyển kho chờ thanh lý':'Cập nhật tình trạng / thanh lý';
  regModal('lifecycle',title,`<p><strong>${esc(d.data.device_name)}</strong> · ${esc(lc.label)}</p><p class="warning-box">Một hồ sơ thiết bị dùng chung. Mọi cập nhật cần bằng chứng và đúng quyền. Hoạt động hoặc rút chờ thanh lý không tự cho phép sử dụng.</p>${actionField}<label class="field" data-lifecycle-fields="classify">Tình trạng kỹ thuật<select name="technical"><option value="UNKNOWN">Chưa đủ căn cứ</option><option value="ACTIVE">Hoạt động</option><option value="REPAIR">Hỏng đang sửa</option></select></label>${['custody_location','custodian','decision_ref','handover_ref','accounting_ref'].map(k=>`<div data-lifecycle-fields="${k==='custody_location'||k==='custodian'?'pending':k==='decision_ref'?'pending withdraw dispose':'dispose'}">${rf(k,'','text',false,{custody_location:'Vị trí bảo quản thực tế',custodian:'Người / đơn vị bảo quản',decision_ref:'Căn cứ quyết định',handover_ref:'Căn cứ bàn giao hoàn tất',accounting_ref:'Căn cứ ghi giảm'}[k])}</div>`).join('')}${rf('basis','','text',true,'Căn cứ phân loại / xử lý')}<label class="field">Bằng chứng đã kiểm tra · chọn tối đa 10<select name="lifecycle_evidence" multiple required>${evidence.join('')}</select></label>${rf('reason','','text',true,'Lý do cập nhật')}`,directPending?'pending:'+lc.revision:lc.revision);
  R.pendingModal.lifecycleRevision=lc.revision;
  const form=$('#registry-form'),choice=form.elements.lifecycle_action;
  const update=()=>form.querySelectorAll('[data-lifecycle-fields]').forEach(n=>{const visible=n.dataset.lifecycleFields.split(' ').includes(choice.value);n.hidden=!visible;n.querySelectorAll('input,select').forEach(x=>{x.disabled=!visible;x.required=visible;});});
  choice.onchange=update;update();
}
