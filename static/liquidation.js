'use strict';
const L={filters:{},offset:0};
async function liquidationPage(){
  const view=S.viewSeq=(S.viewSeq||0)+1,actor=S.current?.id;
  if(L.actor&&L.actor!==actor){L.filters={};L.offset=0;}L.actor=actor;
  const {liquidationView,...filters}=L.filters;
  const disposed=liquidationView==='disposed';
  const title=disposed?'Tài sản đã thanh lý':titles.liquidation;
  const statusLabel=disposed?'đã thanh lý':'chờ thanh lý';
  const query=new URLSearchParams({...filters,offset:L.offset,limit:50});
  const endpoint=disposed?'/api/liquidation/disposed':'/api/liquidation/devices';
  const [page,options]=await queryLoad('liquidation',async()=>[await api(endpoint+'?'+query),await api('/api/registry/filter-options')]);
  if(view!==S.viewSeq||actor!==S.current?.id||S.page!=='liquidation')return;
  if(L.offset&&L.offset>=page.total){L.offset=0;return liquidationPage();}
  rememberPage('liquidation',{liquidationFilters:{...L.filters},liquidationOffset:L.offset},true,'/kho-cho-thanh-ly/');
  $('#main').innerHTML=head(title,'Dùng chung hồ sơ thiết bị · Dừng sử dụng và mọi nghiệp vụ vận hành')+`
    <div class="actions" aria-label="Danh sách thanh lý"><button type="button" id="liquidation-pending-view" class="btn ${disposed?'secondary':'primary'}" aria-pressed="${!disposed}">Chờ thanh lý</button><button type="button" id="liquidation-disposed-view" class="btn ${disposed?'primary':'secondary'}" aria-pressed="${disposed}">Tài sản đã thanh lý</button></div>
    <p class="warning-box">${disposed?'Tra cứu tài sản đã hoàn tất thanh lý theo hồ sơ lưu trên hệ thống.':'Chờ thanh lý chưa phải đã thanh lý. Chỉ tra cứu, bảo quản và xử lý hồ sơ theo quyền; rút khỏi kho không tự cho phép sử dụng.'}</p>
    <form id="liquidation-filters" class="query-filters">${queryField('q','Tìm mã/tên/model/serial/vị trí thiết bị',filters.q)}${disposed?'':queryField('custody_location','Vị trí bảo quản trong kho',filters.custody_location)+queryField('custodian','Người/đơn vị bảo quản',filters.custodian)}<div class="actions"><button class="btn secondary">Lọc danh sách</button><button class="btn secondary" type="button" id="liquidation-reset">Xóa lọc</button></div><details class="query-advanced"><summary>Lọc cơ sở / đơn vị sử dụng</summary><div>${querySelect('site','Cơ sở theo hồ sơ',options.site||[],filters.site)}${querySelect('using_department_id','Đơn vị sử dụng theo hồ sơ',options.using_department_id||[],filters.using_department_id)}</div></details></form>
    <p>${page.total.toLocaleString('vi')} hồ sơ ${statusLabel} theo bộ lọc trong quyền xem.</p>${queryPager(page,'liquidation')}
    <section class="panel"><div class="table-wrap"><table><thead><tr><th>Mã / thiết bị</th><th>Cơ sở / đơn vị theo hồ sơ</th>${disposed?'<th>Quyết định</th><th>Bàn giao</th><th>Ghi giảm</th>':'<th>Tình trạng kỹ thuật</th><th>Vị trí bảo quản</th><th>Người / đơn vị bảo quản</th>'}<th>Hồ sơ</th></tr></thead><tbody>${page.rows.map(d=>`<tr><td>${raw(d.data.asset_code)}<small>${esc(d.data.device_name)}</small><small>${esc(d.data.model)} · ${esc(d.data.serial_number)}</small></td><td>${esc(d.data.site)}<small>${esc(d.filter_details.using_department_id.label)}</small></td>${disposed?`<td>${esc(d.lifecycle.decision_ref||'Chưa có')}</td><td>${esc(d.lifecycle.handover_ref||'Chưa có')}</td><td>${esc(d.lifecycle.accounting_ref||'Chưa có')}</td>`:`<td>${esc({UNKNOWN:'Chưa đủ căn cứ',ACTIVE:'Hoạt động',REPAIR:'Hỏng đang sửa',IRREPARABLE:'Hỏng không sửa được'}[d.lifecycle.technical])}<small>Dừng sử dụng</small></td><td>${esc(d.lifecycle.custody_location||'Chưa xác nhận')}</td><td>${esc(d.lifecycle.custodian||'Chưa xác nhận')}</td>`}<td><button class="btn secondary" data-liquidation-device="${esc(d.device_id)}">${disposed?'Xem hồ sơ':'Hồ sơ / xử lý thanh lý'}</button></td></tr>`).join('')||`<tr><td colspan="6">Không có hồ sơ ${statusLabel} phù hợp trong phạm vi quyền hiện tại.</td></tr>`}</tbody></table></div></section>
    <p class="mini-info">Mở hồ sơ để xem căn cứ, tệp gốc, lịch sử, Sổ/QR và thao tác được phép.</p>`;
  const load=(next,viewName=liquidationView)=>{L.filters={...next,liquidationView:viewName};L.offset=0;return liquidationPage().catch(e=>toast(e.message,true));};
  $('#liquidation-pending-view').onclick=()=>load({},'pending');
  $('#liquidation-disposed-view').onclick=()=>load({},'disposed');
  $('#liquidation-filters').onsubmit=e=>{e.preventDefault();return load(Object.fromEntries([...new FormData(e.currentTarget)].filter(([,v])=>v!=='')))};
  $('#liquidation-reset').onclick=()=>load({});
  $('#liquidation-prev').onclick=()=>{L.offset=Math.max(0,L.offset-50);liquidationPage().catch(e=>toast(e.message,true))};
  $('#liquidation-next').onclick=()=>{if(page.next_offset===null)return;L.offset=page.next_offset;liquidationPage().catch(e=>toast(e.message,true))};
  queryBindPager(page,'liquidation',offset=>{L.offset=offset;liquidationPage().catch(e=>toast(e.message,true));},can('registry_export')&&['/api/liquidation/export',{...filters,lifecycle_category:disposed?'DISPOSED':'PENDING'},disposed?'tai-san-da-thanh-ly':'kho-cho-thanh-ly']);
  document.querySelectorAll('[data-liquidation-device]').forEach(b=>b.onclick=()=>{R.returnPage='liquidation';registryDetail(b.dataset.liquidationDevice).catch(e=>toast(e.message,true))});
}
