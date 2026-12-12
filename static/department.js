'use strict';
const D={selected:new Map(),filters:{q:'',department_id:'',group:'',location:'',site:'',as_of:''},detail:null,detailId:null,detailSeq:0,faultSeq:0,offset:0,drafts:new Map(),dialog:null,actor:null,monthly:null,month:null};
const departmentDialog=document.createElement('dialog');departmentDialog.id='department-dialog';departmentDialog.setAttribute('aria-labelledby','dept-dialog-title');departmentDialog.setAttribute('aria-describedby','dept-dialog-summary');document.body.append(departmentDialog);
$('#actor')?.addEventListener('change',()=>{departmentDialog.close();D.dialog=null;D.selected.clear();D.detail=null;D.monthly=null;D.month=null;},true);
const departmentNames={enquiry:'Đề nghị tại khoa',enquiry_update:'Tiếp nhận / xử lý đề nghị',notes_proposal:'Đề nghị sửa ghi chú',notes_applied:'Đã áp dụng ghi chú',status_question:'Hỏi tiến độ hoặc kết quả',problem:'Báo hỏng',correction:'Đính chính',resolved:'Đối soát và liên kết máy',unidentified:'Máy chưa xác định',void:'Hủy hiệu lực ghi nhận',normal:'Bình thường',report:'Báo hỏng',repair_report:'Báo hỏng',support:'Đề nghị hỗ trợ',classify_fault:'Phân loại lượt báo',inspection_result:'Ghi kết quả kiểm tra',inspection_receipt:'Khoa xác nhận kết quả',inspection_decision:'Quyết định sử dụng sau kiểm tra',inspection_reopen:'Đối soát lại phiếu kiểm tra đã đóng',fault_pending:'Chờ kỹ thuật phân loại',fault_classified:'Đã phân loại lượt báo',supplement:'Bổ sung phiếu',feedback:'Phản hồi',correct:'Đính chính',custody:'Nhận máy để bảo quản',resolve:'Đối soát và liên kết máy',void_report:'Hủy hiệu lực báo nhầm sơ bộ',request_voided:'Đã hủy hiệu lực báo nhầm sơ bộ'};
const departmentAllowed=(row,action)=>!row?.historical_read_only&&(action==='notes_proposal'?row?.notes_proposal_allowed===true:Array.isArray(row?.allowed_actions)&&row.allowed_actions.includes(action));
function departmentReasons(row,actions=['normal','report','supplement','feedback','correct','custody']){
  const reasons=actions.flatMap(action=>[...new Set((row?.blocked_reasons?.[action]||[]).map(r=>r.message))].map(message=>`<small class="form-error"><b>${esc(departmentNames[action]||action)}:</b> ${esc(message)}</small>`));
  if(row?.certification_unavailable)reasons.push(`<small class="form-error"><b>Kiểm định:</b> ${esc(row.certification_unavailable)}</small>`);
  return reasons.join('');
}
const departmentKey=(action,id)=>[S.current?.id,action,id||'unknown'].join(':');
function departmentReset(){D.monthly=null;D.month=null;D.selected.clear();D.detail=null;D.actor=S.current?.id;D.filters={q:'',department_id:'',group:'',location:'',site:'',as_of:''};D.offset=0;departmentDialog.close();D.dialog=null;}
async function departmentPage(){
  if(typeof workspaceClose==='function'){const drawer=$('#workspace-detail-dialog');if(drawer?.open)workspaceClose(drawer);}
  D.monthly=null;
  const view=S.viewSeq=(S.viewSeq||0)+1,actor=S.current?.id;
  if(D.actor!==actor)departmentReset();
  const response=await queryLoad('dept',()=>api('/api/department/devices?'+new URLSearchParams({...D.filters,limit:50,offset:D.offset})));if(view!==S.viewSeq||actor!==S.current?.id)return;
  if(D.offset&&D.offset>=response.total){D.offset=0;return departmentPage();}
  D.response=response;if(typeof C!=='undefined')C.today=response.today;
  if(D.detail&&!response.rows.some(r=>r.device_id===D.detail.device_id))D.detail=null;
  const previousTable=document.querySelector('.department-list-table');
  const oldRows=previousTable?.renderedDepartmentRows;
  const rowMarkup=r=>`<tr><td><input type="checkbox" data-dept-select="${esc(r.device_id)}" aria-label="Chọn ${esc(r.data.device_name)}" ${D.selected.has(r.device_id)?'checked':''} ${response.historical_read_only||!departmentAllowed(r,'normal')?'disabled':''}></td><td><button class="asset-link" data-dept-detail="${esc(r.device_id)}">${esc(r.data.device_name)}</button><small>Mã tài sản: ${esc(r.data.asset_code??'Chưa xác nhận')} · Mã BHXH: ${esc(r.data.bhxh_code??'Chưa xác nhận')}</small><small>Serial: ${esc(r.data.serial_number)}</small></td><td>${esc(r.using_department_name||'Chưa có tên đơn vị')}<small>${esc(r.data.device_location)}</small></td><td><span class="device-status ${esc(r.group)}">${esc(r.group_label)}</span>${typeof certLink==='function'?certLink(r.certification,r.device_id,r.inspection_groups):''}<small>${r.observation?(r.observation.kind==='handover'?'Khoa tiếp nhận sau sửa: ':'Khoa ghi: ')+esc(departmentActor(r.observation))+' · '+esc(recordTime(r.observation.occurred_at)):'Chưa có ghi nhận hợp lệ hôm nay'}</small>${r.orders.map(w=>`<small>WO ${esc(w.id)} · ${esc(w.status)} · ${esc(w.presentation?.assignee?.label||(w.assigned_to?'Chưa có tên tài khoản':'Chưa phân công'))}${w.wait?' · '+esc(w.wait.reason)+' · '+esc(recordTime(w.wait.next_at)):''}</small>`).join('')}${r.restrictions.map(x=>`<p class="form-error">Hạn chế: ${esc(x.reason)}</p>`).join('')}${r.warnings.map(x=>`<small>${esc(x.label||'Cảnh báo / phản hồi')}: ${esc(x.description)}</small>`).join('')}</td><td>${!response.historical_read_only?`<button class="btn primary small" data-dept-normal="${esc(r.device_id)}" ${!departmentAllowed(r,'normal')?'disabled':''}>Bình thường</button>${departmentAllowed(r,'report')?`<button class="btn secondary small" data-dept-report="${esc(r.device_id)}">Báo hỏng</button>`:''}`:''}<button class="btn secondary small" data-dept-detail="${esc(r.device_id)}">Xem xử lý</button>${r.enquiry_count?`<small>${esc(r.enquiry_count)} đề nghị đang chờ / đang xử lý; mở Xem xử lý.</small>`:''}${departmentReasons(r,['normal','report'])}</td></tr>`;
  $('#main').innerHTML=head('Thiết bị tại khoa',contextLabel('Ngày ','KIỂM THỬ · Ngày ')+(response.today||'Chưa xác định')+' · Múi giờ '+(response.timezone||'Chưa xác nhận'))+
    `<div class="stats">${Object.entries(response.counts).map(([k,n])=>`<button class="stat device-status ${esc(k)}" data-dept-group="${k}" aria-pressed="${D.filters.group===k}"><span>${esc({repair:'Đang sửa chữa',problem:'Có phiếu chờ xử lý hoặc có hạn chế sử dụng',normal:'Bình thường hôm nay',missing:'Chưa cập nhật hôm nay',unknown:'Chưa xác định theo chính sách'}[k])}</span><strong class="stat-number">${n}</strong></button>`).join('')}</div>`+
    `<section class="panel"><div class="panel-body"><div class="actions"><label>Tìm tên/mã/serial <input id="dept-query" value="${esc(D.filters.q)}"></label><label>Khoa <select id="dept-filter"><option value="">Phạm vi được cấp</option>${response.departments.map(d=>`<option value="${esc(d.id)}" ${d.id===D.filters.department_id?'selected':''}>${esc(d.name)}</option>`).join('')}</select></label><label>Cơ sở <select id="dept-site"><option value="">Phạm vi được cấp</option>${(response.sites||[]).map(site=>`<option value="${esc(site)}" ${site===D.filters.site?'selected':''}>${esc(site)}</option>`).join('')}</select></label><details class="query-advanced"><summary>Vị trí / xem lịch sử</summary><div><label>Vị trí thiết bị <input id="dept-location" value="${esc(D.filters.location)}"></label><label>Xem lịch sử (UTC+7) <input id="dept-as-of" type="datetime-local" step="1" value="${esc(utc7Input(D.filters.as_of))}"></label></div></details><button class="btn secondary" id="dept-refresh">Lọc / làm mới</button><button class="btn secondary" id="dept-clear">Xóa lọc</button><button class="btn secondary" id="dept-monthly">Sổ tháng</button><button class="btn secondary" id="dept-all-groups">Tất cả nhóm</button><button class="btn secondary" id="dept-enquiries">Đề nghị đang chờ / đang xử lý</button>${response.permissions.includes('department_export')?'<button class="btn secondary" id="dept-export">Xuất Excel toàn bộ kết quả lọc</button>':''}</div>${response.policy_blocked_reason?`<p class="warning-box">${esc(response.policy_blocked_reason.message)}</p>`:''}<p>Chọn tường minh các máy thực tế đang hoạt động bình thường. Không chứa thông tin định danh người bệnh.</p><p class="warning-box">${contextLabel('Nút Bình thường ghi nhận tình trạng hôm nay vào dữ liệu vận hành. Tiếp nhận sau sửa được thực hiện trong đúng phiếu xử lý.','Các thao tác ghi nhận tại khoa dùng dữ liệu kiểm thử, không dùng làm quyết định lâm sàng.')}</p><div class="actions">${!response.historical_read_only&&(response.rows.some(r=>departmentAllowed(r,'normal'))||D.selected.size)?'<button id="dept-batch" class="btn primary">Xác nhận nhóm đã chọn</button>':''}${!response.historical_read_only&&response.can_report_unidentified?'<button id="dept-unknown" class="btn secondary">Báo máy chưa xác định</button>':''}<span id="dept-selected"></span></div><p id="dept-result" role="status"></p></div>
    ${queryPager(response,'dept')}<div class="table-wrap"><table class="department-list-table"><thead><tr><th>Chọn</th><th>Thiết bị / mã</th><th>Khoa / vị trí</th><th>Tình trạng và nguồn</th><th>Thao tác</th></tr></thead><tbody>${response.rows.length?'':queryEmpty(5)}</tbody></table></div></section>
    ${response.unidentified.length?`<section class="panel panel-body"><h2>Chờ đối soát thiết bị / tài sản · ${response.unidentified.length} yêu cầu</h2><p>Người được cấp quyền đối soát liên kết xử lý bước này. Đối soát không thay kiểm tra sau sửa hoặc quyết định sử dụng lại.</p>${response.unidentified.map(r=>`<article class="record"><p>${esc(r.id)} · ${esc(r.label)}${r.device_id?' · '+esc(r.device_id):''} · ${esc(r.symptom)}</p><div class="actions">${!response.historical_read_only&&departmentAllowed(r,'resolve')&&(response.resolve_devices||response.rows).some(d=>departmentAllowed(d,'resolve')&&(!r.device_id||d.device_id===r.device_id))?` <button data-dept-resolve="${esc(r.id)}">Đối soát và liên kết</button>`:''}${departmentHandoverButton(r,response.historical_read_only)}</div>${departmentReasons(r,['resolve'])}</article>`).join('')}</section>`:''}<section id="dept-detail" class="panel"></section>`;
  function filter(){D.filters.q=$('#dept-query').value;D.filters.department_id=$('#dept-filter').value;D.filters.location=$('#dept-location').value;D.filters.site=$('#dept-site').value;D.filters.as_of=utc7ISO($('#dept-as-of').value)||'';D.selected.clear();D.offset=0;return departmentPage();}
  $('#dept-monthly').onclick=()=>departmentMonthlyPage().catch(e=>toast(e.message,true));
  $('#dept-refresh').onclick=()=>filter().catch(e=>toast(e.message,true));$('#dept-query').onkeydown=e=>{if(e.key==='Enter')filter();};$('#dept-filter').onchange=filter;
  document.querySelectorAll('[data-dept-group]').forEach(n=>n.onclick=()=>{D.filters.group=n.dataset.deptGroup;D.offset=0;departmentPage();});$('#dept-enquiries').onclick=()=>{D.filters.enquiries='open';D.filters.group='';D.offset=0;D.selected.clear();departmentPage();};$('#dept-all-groups').onclick=()=>{D.filters.group='';delete D.filters.enquiries;D.offset=0;departmentPage();};
  const table=document.querySelector('.department-list-table');
  // Only reuse detached templates generated for the same actor and identical fresh markup.
  // The editable controls and event handlers in the live row are always new.
  const rendered=new Map(), fragment=document.createDocumentFragment();
  const template=document.createElement('template');
  for(const row of response.rows){
    const html=rowMarkup(row), old=oldRows?.actor===actor?oldRows.rows.get(row.device_id):null;
    let pristine=old?.html===html?old.pristine:null;
    if(!pristine){
      template.innerHTML=html;
      pristine=template.content.firstElementChild;
    }
    fragment.append(pristine.cloneNode(true));
    rendered.set(row.device_id,{html,pristine});
  }
  table.tBodies[0].append(fragment);
  table.renderedDepartmentRows={actor,rows:rendered};
  const pageRows=new Map(response.rows.map(row=>[row.device_id,row]));
  table.onchange=event=>{
    const box=event.target.closest('[data-dept-select]');
    if(!box)return;
    const row=pageRows.get(box.dataset.deptSelect);
    if(box.checked)D.selected.set(row.device_id,{device_id:row.device_id,expected_version:row.version,name:row.data.device_name,request_key:crypto.randomUUID()});
    else D.selected.delete(row.device_id);
    departmentSelection();
  };
  table.onclick=async event=>{
    const button=event.target.closest('[data-dept-detail],[data-dept-normal],[data-dept-report]');
    if(!button||button.disabled)return;
    if(button.hasAttribute('data-dept-detail'))return departmentDetail(button.dataset.deptDetail);
    if(button.hasAttribute('data-dept-normal'))return departmentNormal(pageRows.get(button.dataset.deptNormal),button);
    const detail=await departmentDetail(button.dataset.deptReport);
    if(detail)departmentOpen('report',detail);
  };
  if($('#dept-batch'))$('#dept-batch').onclick=departmentBatch;
  if($('#dept-unknown'))$('#dept-unknown').onclick=()=>departmentOpen('report',null);
  if($('#dept-export'))$('#dept-export').onclick=()=>download('/api/department/export?'+new URLSearchParams({...D.filters,format:'xlsx'}),'thiet-bi-tai-khoa.xlsx');
  document.querySelectorAll('[data-dept-resolve]').forEach(n=>n.onclick=()=>departmentOpen('resolve',null,n.dataset.deptResolve));
  $('#dept-clear').onclick=()=>{D.filters={q:'',department_id:'',group:'',location:'',site:'',as_of:''};D.offset=0;D.selected.clear();departmentPage().catch(e=>toast(e.message,true));};queryBindPager(response,'dept',offset=>{D.offset=offset;departmentPage().catch(e=>toast(e.message,true));});
  departmentSelection();if(typeof bindCertLinks==='function')bindCertLinks();
  const deep=new URLSearchParams(location.search).get('device');if(deep&&!D.detail)await departmentDetail(deep,false);else if(D.detail)await departmentDetail(D.detail.device_id,false);
}
function departmentMonthlyReport(report){
  const pages=Math.max(1,Math.ceil(report.rows.length/12)),[year,month]=report.month.split('-');
  const generated=recordTime(report.generated_at);
  return Array.from({length:pages},(_,page)=>`<section class="department-monthly-report">
    <div class="monthly-heading"><b>${esc(document.querySelector('.workspace-brand-full').textContent.toUpperCase())}</b><span>Trang ${page+1}/${pages}${contextLabel('',' · KIỂM THỬ')}</span></div>
    <h2>SỔ THEO DÕI TÌNH TRẠNG THIẾT BỊ Y TẾ</h2>
    <p class="monthly-meta"><b>Khoa/đơn vị: ${esc(report.department.name)}</b> · Cơ sở: ${esc(report.sites.join(', '))}<br>Tháng ${esc(month)} năm ${esc(year)} · Lập lúc ${esc(generated)} · Giờ hiển thị UTC+7 · Múi giờ chốt ngày theo dõi ${esc(report.timezone||'Chưa xác nhận')}</p>
    <div class="table-wrap"><table class="department-monthly-table"><caption class="sr-only">${esc(report.department.name)} · tháng ${esc(report.month)} · trang ${page+1}</caption><thead><tr><th scope="col">STT</th><th scope="col">Tên thiết bị / mã quản lý</th>${Array.from({length:31},(_,i)=>`<th scope="col" title="${esc(report.dates[i]||'Không có ngày này trong tháng')}" class="${i<report.dates.length?'':'monthly-unavailable'}">${i+1}</th>`).join('')}</tr></thead><tbody>
    ${report.rows.slice(page*12,page*12+12).map((row,i)=>`<tr><td>${page*12+i+1}</td><th scope="row"><button class="asset-link" data-monthly-device="${esc(row.device_id)}">${esc(row.data.device_name)}</button><small>Mã: ${esc(row.data.asset_code||row.device_id)}</small></th>${Array.from({length:31},(_,day)=>{const cell=row.cells[day];return `<td class="${cell?'':'monthly-unavailable'}">${cell?.viewable?`<button class="monthly-state ${esc(cell.group)}" data-monthly-id="${esc(row.device_id)}" data-monthly-date="${esc(cell.date)}" title="${esc(cell.date+' · '+cell.label)}" aria-label="${esc(row.data.device_name+' · '+cell.date+' · '+cell.label)}">${esc(cell.code)}</button>`:`<span title="${esc(cell?.label||'Không có ngày này trong tháng')}">${esc(cell?.code||'')}</span>`}</td>`}).join('')}</tr>`).join('')||'<tr><td colspan="33">Không có thiết bị trong khoảng quản lý có hồ sơ và phạm vi được cấp.</td></tr>'}
    </tbody></table></div>
    <p class="monthly-legend">${Object.entries(report.legend).map(([code,label])=>`<b>${esc(code)}</b>: ${esc(label)}`).join(' · ')}</p>
    <p class="monthly-basis">${esc(report.basis)} Bình thường là tình trạng được ghi nhận, không phải số lần sử dụng hoặc quyết định cho phép sử dụng lại.</p>
    <div class="monthly-signatures"><span>NGƯỜI THEO DÕI<br><small>(Ký, ghi rõ họ tên)</small></span><span>PHỤ TRÁCH KHOA/ĐƠN VỊ<br><small>(Ký, ghi rõ họ tên)</small></span></div>
  </section>`).join('');
}
async function departmentMonthlyPage(print=false){
  const view=S.viewSeq=(S.viewSeq||0)+1,actor=S.current?.id;D.monthly=null;departmentDialog.close();
  const departments=D.response?.departments||[];D.month=D.month||D.response?.today?.slice(0,7)||'';
  if(!departments.some(d=>d.id===D.filters.department_id))D.filters.department_id=departments[0]?.id||'';
  $('#main').innerHTML=head('Sổ theo dõi tháng','Chọn khoa và tháng; bấm vào ô để xem trạng thái cùng lịch sử đã ghi.')+`<section class="panel panel-body"><div class="actions"><label>Khoa/đơn vị <select id="monthly-department">${departments.map(d=>`<option value="${esc(d.id)}" ${d.id===D.filters.department_id?'selected':''}>${esc(d.name)}</option>`).join('')}</select></label><label>Tháng <input id="monthly-month" type="month" value="${esc(D.month)}" required></label><button id="monthly-show" class="btn primary">Xem tháng</button><button id="monthly-back" class="btn secondary">Về thiết bị tại khoa</button><span id="monthly-print-slot"></span></div><p id="monthly-message" role="status">Đang đọc lịch sử…</p></section><div id="monthly-pages"></div>`;
  $('#monthly-back').onclick=()=>departmentPage().catch(e=>toast(e.message,true));
  $('#monthly-show').onclick=()=>{D.month=$('#monthly-month').value;D.filters.department_id=$('#monthly-department').value;departmentMonthlyPage().catch(e=>toast(e.message,true));};
  const query=new URLSearchParams({month:D.month,department_id:D.filters.department_id});
  try{
    const report=await api('/api/department/month?'+query);if(view!==S.viewSeq||actor!==S.current?.id||S.page!=='department')return;
    D.monthly=report;$('#monthly-pages').innerHTML=departmentMonthlyReport(report);$('#monthly-message').textContent=report.policy_blocked_reason?.message||'Sổ chỉ đọc dữ liệu hiện có. Muốn ghi nhận hoặc báo hỏng, trở về Thiết bị tại khoa.';
    document.querySelectorAll('[data-monthly-date]').forEach(n=>n.onclick=()=>departmentMonthlyCell(n.dataset.monthlyId,n.dataset.monthlyDate).catch(e=>toast(e.message,true)));
    document.querySelectorAll('[data-monthly-device]').forEach(n=>n.onclick=()=>{const row=report.rows.find(r=>r.device_id===n.dataset.monthlyDevice),cell=[...row.cells].reverse().find(c=>c.viewable);if(cell)return departmentMonthlyCell(row.device_id,cell.date).catch(e=>toast(e.message,true));toast('Chưa có ngày được phép xem cho thiết bị này.',true);});
    if(report.can_print){$('#monthly-print-slot').innerHTML='<button id="monthly-print" class="btn secondary">In A4 ngang / lưu PDF</button>';$('#monthly-print').onclick=()=>departmentMonthlyPage(true).catch(e=>toast(e.message,true));}
    if(!S.read_only&&report.can_print){
      const button=document.createElement('button');button.id='monthly-xlsx-export';
      button.type='button';button.className='btn secondary';button.textContent='Xuất Excel';
      $('#monthly-print-slot').append(button);
      bindListExcel(button,['/api/department/month-export',Object.fromEntries(query),'so-theo-doi-thang'],report.rows.length);
    }
    if(print){if(!report.can_print)throw new Error('Quyền in hiện tại không cho phép xuất sổ này.');document.body.classList.add('printing-department-month');try{window.print();}finally{document.body.classList.remove('printing-department-month');}}
  }catch(error){if(view!==S.viewSeq||actor!==S.current?.id||S.page!=='department')return;D.monthly=null;$('#monthly-pages').innerHTML='';$('#monthly-print-slot').innerHTML='';$('#monthly-message').setAttribute('role','alert');$('#monthly-message').textContent=error.message;}
}
function departmentActor(row){return row?.presentation?.actor?.label||'Chưa có tên tài khoản';}
async function departmentMonthlyCell(id,date){
  const report=D.monthly,actor=S.current?.id,view=S.viewSeq;if(!report)return;
  const cell=report.rows.find(r=>r.device_id===id)?.cells.find(c=>c.date===date);if(!cell?.viewable)return;
  const result=await api('/api/department/month?'+new URLSearchParams({month:report.month,department_id:report.department.id,date,device_id:id}));
  if(actor!==S.current?.id||view!==S.viewSeq||S.page!=='department'||D.monthly!==report)return;
  const d=result.rows[0].cells[0].detail;
  departmentDialog.innerHTML=`<header class="dialog-head"><h2 id="dept-dialog-title">${esc(d.data.device_name)}</h2></header><div class="department-dialog-body"><p id="dept-dialog-summary">Ngày ${esc(date)} · ${esc(result.rows[0].cells[0].label)} · Chỉ xem ${d.as_of?'cuối ngày':'tại thời điểm xem'}</p><p>Mã: ${esc(d.data.asset_code||'Chưa có mã')} · ID: ${esc(id)}</p><h3>Ghi nhận tại khoa</h3><p>${d.observation?esc(departmentActor(d.observation)+' · '+recordTime(d.observation.occurred_at)):'Chưa có xác nhận bình thường hợp lệ trong ngày.'}</p><h3>Phiếu và lệnh xử lý</h3>${d.requests.map(r=>`<p>${esc(r.id)} · ${esc(stateLabel(r.status))} · ${esc(r.symptom)}</p>${departmentIntake(r)}`).join('')||'<p>Chưa có phiếu.</p>'}${d.orders.map(w=>`<p>WO ${esc(w.id)} · ${esc(stateLabel(w.status))}</p>`).join('')}<h3>Hạn chế sử dụng</h3>${d.restrictions.map(r=>`<p class="form-error">${esc(r.reason)}</p>`).join('')||'<p>Không có hạn chế được ghi nhận trong nguồn trạng thái này.</p>'}<h3>Lịch sử đã ghi</h3>${d.events.map(e=>`<article class="record"><b>${esc(departmentNames[e.kind]||e.kind)} · ${esc(departmentActor(e))}</b><p>${esc(e.payload.description||departmentNames[e.payload.result]||e.payload.result||e.reason||'')}</p><small>${esc(e.id)} · Khoa lúc ghi: ${esc(e.department_id)}<br>Sự việc: ${esc(recordTime(e.occurred_at||'Chưa xác nhận'))} · Nhập: ${esc(recordTime(e.recorded_at))}</small></article>`).join('')||'<p>Chưa có ghi nhận.</p>'}</div><footer class="dialog-foot"><button id="monthly-close" class="btn secondary" autofocus>Đóng</button></footer>`;
  if(typeof workspaceOpen==='function')workspaceOpen(departmentDialog);else departmentDialog.showModal();$('#monthly-close').onclick=()=>departmentDialog.close();
}

function departmentSelection(){if($('#dept-selected'))$('#dept-selected').textContent='Đã chọn '+D.selected.size+' máy: '+[...D.selected.values()].map(r=>r.name).join(', ');}
async function departmentNormal(row,button){
  const actor=S.current.id;button.disabled=true;
  const key=departmentKey('normal',row.device_id);let p=D.drafts.get(key);
  if(!p){p={request_key:crypto.randomUUID(),simulation_ack:true,device_id:row.device_id,expected_version:row.version};D.drafts.set(key,p);}
  try{await api('/api/department/action/normal',p);D.drafts.delete(key);D.selected.delete(row.device_id);if(S.current?.id===actor){await departmentPage();toast('Đã ghi nhận bình thường tại thời điểm bấm.');}}
  catch(e){if(e.status===409)D.drafts.delete(key);toast(e.message+' Nội dung chưa gửi được giữ.',true);button.disabled=e.status===403||e.status===409;if(button.disabled)D.selected.delete(row.device_id);}
}
async function departmentBatch(){
  if(!D.selected.size){toast('Chọn từng máy thực tế đang hoạt động bình thường.',true);return;}
  departmentDialog.innerHTML=`<form id="dept-batch-form"><header class="dialog-head"><h2 id="dept-dialog-title">Xác nhận ${D.selected.size} máy bình thường</h2></header><div class="department-dialog-body"><p id="dept-dialog-summary">${[...D.selected.values()].map(r=>esc(r.name)+' · '+esc(r.device_id)).join('<br>')}</p><p>Đây là nhóm chọn tường minh, gồm các máy đang bị ẩn bởi bộ lọc nếu đã chọn.</p><p class="warning-box">${contextLabel('Xác nhận sẽ ghi tình trạng bình thường của các máy đã chọn vào dữ liệu vận hành. Tiếp nhận sau sửa được thực hiện trong đúng phiếu xử lý.','Xác nhận nhóm sẽ ghi dữ liệu kiểm thử, không dùng làm quyết định lâm sàng.')}</p><p id="dept-batch-error" role="alert" class="form-error"></p></div><footer class="dialog-foot"><button type="button" class="btn secondary" data-dept-cancel autofocus>Hủy</button><button type="submit" class="btn primary">Xác nhận ${D.selected.size} máy bình thường</button></footer></form>`;
  const p={actor:S.current?.id};D.dialog=p;p.flow=sessionFlow(D,p,departmentDialog);
  if(typeof workspaceOpen==='function')workspaceOpen(departmentDialog);else departmentDialog.showModal();departmentDialog.querySelector('[data-dept-cancel]').onclick=()=>departmentDialog.close();
  const payload={simulation_ack:true,request_key:crypto.randomUUID(),items:[...D.selected.values()].map(({name,...r})=>r)};let busy=false;
  $('#dept-batch-form').onsubmit=async e=>{e.preventDefault();if(busy||!flowCurrent(p.flow))return;busy=true;
    try{const r=await api('/api/department/batch',payload,p.flow);if(!flowCurrent(p.flow))return;const errors=[];for(const item of r.results){if(item.ok)D.selected.delete(item.device_id);else errors.push(item.device_id+': '+item.error);}departmentDialog.close();D.dialog=null;await departmentPage();if(!sessionMatches(p.flow)||S.page!=='department')return;const resultNode=$('#dept-result');if(resultNode)resultNode.textContent=r.results.filter(x=>x.ok).length+' máy đã lưu. '+errors.join(' · ');}
    catch(error){if(!flowCurrent(p.flow))return;const errorNode=$('#dept-batch-error');if(errorNode)errorNode.textContent=error.message+' Nội dung đang được giữ; có thể thử lại.';}
    finally{busy=false;}
  };
}
async function departmentDetail(id,push=true){
  const opener=document.activeElement,stamp=sessionStamp(),view=S.viewSeq,request=++D.detailSeq,asOf=D.filters.as_of;D.detailId=id;D.detail=null;
  const current=()=>sessionMatches(stamp)&&view===S.viewSeq&&request===D.detailSeq&&D.detailId===id&&D.filters.as_of===asOf&&S.page==='department';
  $('#dept-detail').innerHTML='<div class="panel-body" role="status">Đang mở đúng thiết bị đã chọn…</div>';
  let d;try{d=await api('/api/department/device/'+encodeURIComponent(id)+(asOf?'?as_of='+encodeURIComponent(asOf):''));}catch(error){if(!current())return;$('#dept-detail').innerHTML=`<div class="panel-body form-error" role="alert">${esc(error.message)}</div>`;throw error;}
  if(!current())return;
  if(d.device_id!==id){$('#dept-detail').innerHTML='<div class="panel-body form-error" role="alert">Hồ sơ trả về không khớp thiết bị đã chọn.</div>';throw new Error('Hồ sơ trả về không khớp thiết bị đã chọn.');}
  D.detail=d;if(push)history.pushState({},'',localPath('/tai-khoa/?device='+encodeURIComponent(id)));
  $('#dept-detail').innerHTML=`<div class="panel-body"><h2>${esc(d.data.device_name)}</h2><p><span class="device-status ${esc(d.group)}">${esc(d.group_label)}</span>${d.historical_read_only?' · LỊCH SỬ tại '+esc(recordTime(d.as_of))+' · chỉ xem':''}</p><div class="actions">${departmentAllowed(d,'report')?'<button data-dept-action="report">Báo hỏng</button><button data-dept-action="support">Đề nghị hỗ trợ</button>':''}${departmentAllowed(d,'notes_proposal')?'<button data-dept-action="notes_proposal">Đề nghị sửa ghi chú</button>':''}${departmentAllowed(d,'correct')?'<button data-dept-action="correct">Đính chính</button>':''}<button id="dept-book">Hồ sơ / Sổ / QR</button></div>${departmentReasons(d)}${departmentNotesPanel(d)}${faultReviewPanel(d)}${departmentEnquiriesPanel(d)}<h3>Phiếu chung · Tiến độ và quyền sử dụng riêng</h3>${d.requests.map(r=>`<article class="record"><b>${esc(r.id)} · ${esc(r.status==='VOIDED'?'Đã hủy hiệu lực':r.status)}</b>${r.void?`<p>Hủy bởi ${esc(departmentActor(r.void))} · ${esc(recordTime(r.void.recorded_at))}<br>Lý do: ${esc(r.void.reason)}</p>${r.void.entry_error?`<p class="warning-box">Lịch sử phiếu nhập nhầm đã hủy hiệu lực; chưa xác nhận an toàn. Cờ gốc: kiểm tra chuyên biệt, có dấu hiệu mất an toàn. Căn cứ xác nhận nhập nhầm: ${esc(r.void.entry_error.authorization_ref)}. Không thay đổi quyền sử dụng.</p>`:''}`:r.pending_reconciliation?'<p>Chờ đối soát liên kết tài sản; người có quyền đối soát cần xác nhận đúng máy trước khi mở hồ sơ sửa chữa. Chưa đủ căn cứ quyết định sử dụng lại.</p>':''}${r.void_blocked_reason?`<p class="form-error">${esc(r.void_blocked_reason)}</p>`:''}${departmentIntake(r)}<p>${esc(r.symptom)}</p><small>Thời điểm sự việc: ${esc(recordTime(r.occurred_at??'Chưa xác nhận'))} · Giờ nhập: ${esc(recordTime(r.created_at))}</small><div class="actions"><button data-dept-process="${esc(r.id)}" ${!r.asset_id?'disabled':''}>Xem xử lý</button>${departmentHandoverButton(r,d.historical_read_only,d.orders)}${!['DONG','VOIDED'].includes(r.status)&&departmentAllowed(d,'supplement')?`<button data-dept-supplement="${esc(r.id)}">Bổ sung phiếu</button>`:''}${r.status!=='VOIDED'&&departmentAllowed(d,'feedback')?`<button data-dept-feedback="${esc(r.id)}">Phản hồi</button>`:''}${r.status!=='VOIDED'&&departmentAllowed(d,'custody')?`<button data-dept-custody="${esc(r.id)}">Nhận máy để bảo quản</button>`:''}${r.can_void_report?`<button data-dept-void-report="${esc(r.id)}">${r.void_policy?'Hủy phiếu chuyên biệt/an toàn nhập nhầm':'Hủy hiệu lực báo nhầm sơ bộ'}</button>`:''}</div></article>`).join('')}<h3>Tiếp nhận sau sửa và quyền sử dụng</h3><p>Chọn Xem xử lý ở đúng phiếu để vào Báo hỏng &amp; sửa chữa. Kỹ thuật xác nhận kết quả sửa chữa thực tế; khoa chỉ xác nhận máy hoạt động bình thường và đồng ý tiếp nhận, hoặc còn vấn đề/chưa tiếp nhận.</p><p>Luồng hai bên dùng xác nhận của kỹ thuật và tiếp nhận của khoa. Nếu hồ sơ yêu cầu kiểm tra chuyên biệt, công việc kiểm tra và quyết định sử dụng tương ứng được hiển thị trong đúng phiếu, theo quyền tại khoa/cơ sở. Trạng thái sử dụng phải theo hồ sơ xử lý và các hạn chế hiện hành.</p>${d.decisions.length?`<h3>Quyết định riêng đã ghi</h3>${d.decisions.map(r=>`<p>${esc(r.decision)} · ${esc(departmentActor(r))} · ${esc(recordTime(r.recorded_at))} · ${esc(r.rationale)}</p>`).join('')}`:''}<h3>Nhật ký bất biến</h3>${d.events.map(e=>`<article class="record"><b>${esc(departmentNames[e.kind]||e.kind)} · ${esc(departmentActor(e))}</b><p>${esc(e.payload.description||e.payload.result||e.reason||'')}</p>${(e.photos||[]).map(f=>`<a href="/api/registry/file/${encodeURIComponent(f.version_id)}" download>${esc(f.title)}</a>`).join(' ')}<small>${esc(e.id)} · Khoa lúc ghi: ${esc(e.department_id)} · Sự việc: ${esc(recordTime(e.occurred_at??'Chưa xác nhận'))} · Nhập: ${esc(recordTime(e.recorded_at))}${e.predecessor_id?' · Đính chính '+esc(e.predecessor_id):''}</small></article>`).join('')}</div>`;
  bindFaultReview(d);
  document.querySelectorAll('[data-dept-enquiry]').forEach(n=>n.onclick=()=>departmentOpen('enquiry_update',d,n.dataset.deptEnquiry));
  document.querySelectorAll('[data-dept-apply-notes]').forEach(n=>n.onclick=()=>departmentApplyNotes(n.dataset.deptApplyNotes,n));
  document.querySelectorAll('[data-dept-action]').forEach(n=>n.onclick=()=>departmentOpen(n.dataset.deptAction,d));
  for(const kind of ['supplement','feedback','custody'])document.querySelectorAll('[data-dept-'+kind+']').forEach(n=>n.onclick=()=>departmentOpen(kind,d,n.dataset['dept'+kind[0].toUpperCase()+kind.slice(1)]));
  document.querySelectorAll('[data-dept-handover]:not(:disabled)').forEach(n=>n.onclick=()=>departmentHandover(d,n.dataset.deptHandover).catch(e=>toast(e.message,true)));
  document.querySelectorAll('[data-dept-void-report]').forEach(n=>n.onclick=()=>departmentOpen('void_report',d,n.dataset.deptVoidReport));
  document.querySelectorAll('[data-dept-process]').forEach(n=>n.onclick=()=>{const request=d.requests.find(r=>r.id===n.dataset.deptProcess);if(!request?.asset_id){toast('Phiếu chưa có liên kết tài sản sửa chữa',true);return}if(typeof workspaceCloseAll==='function')workspaceCloseAll();S.requestId=request.id;showAsset(request.asset_id);});$('#dept-book').onclick=()=>{if(typeof workspaceCloseAll==='function')workspaceCloseAll();showLogbook(id);};
  if(typeof workspaceBorrow==='function')workspaceBorrow($('#dept-detail'),'Chi tiết thiết bị tại khoa',opener,{detail:true,onClose:()=>{D.detail=null;D.detailId=null;D.detailSeq++;if(S.page==='department'&&new URLSearchParams(location.search).has('device'))history.replaceState(history.state,'',localPath('/tai-khoa/'));}});
  return d;
}
function departmentNotesPanel(d){
  const rows=d.notes_proposals||[];if(!rows.length)return '';
  return '<h3>Đề nghị sửa ghi chú</h3>'+rows.map(p=>`<article class="record"><p>Ghi chú gốc: ${esc(p.payload.old_notes??'')}</p><p>Ghi chú đề nghị: ${esc(p.payload.requested_changes.notes)}</p><small>${esc(departmentActor(p))} · Giờ gửi: ${esc(recordTime(p.recorded_at))} · ${esc(p.id)}</small><p>${p.applied_event_id?'Đã áp dụng · '+esc(p.applied_event_id):'Chưa áp dụng'}</p>${p.can_apply?`<button data-dept-apply-notes="${esc(p.id)}">Áp dụng ghi chú đề nghị</button>`:''}</article>`).join('');
}
const departmentRequestTypes={problem:'Máy có sự cố / dấu hiệu mất an toàn',support:'Đề nghị hỗ trợ',safety:'Dấu hiệu mất an toàn',special_check:'Kiểm tra chuyên biệt',schedule:'Bố trí lịch',master_change:'Sửa dữ liệu chuẩn',replacement:'Bố trí máy thay thế',other:'Hỗ trợ khác'};
const departmentRequestStates={NEW:'Chờ nhận việc',IN_PROGRESS:'Đang thực hiện',AWAITING_RECEIPT:'Chờ khoa xác nhận',COMPLETED:'Đã đóng · khoa đã xác nhận',REJECTED:'Đề nghị không thực hiện · gửi khoa xác nhận',ESCALATED:'Đã chuyển phiếu sự cố',CONFIRMED:'Khoa đồng ý kết quả · đóng đề nghị',RETURNED:'Khoa chưa đồng ý · trả lại xử lý'};
const departmentChangeFields={model:'Model',serial_number:'Serial',manufacturer:'Hãng sản xuất',country_of_origin:'Xuất xứ',commissioned_year:'Năm đưa vào sử dụng',asset_code:'Mã tài sản',bhxh_code:'Mã BHXH',device_location:'Vị trí thiết bị'};
function departmentEnquiriesPanel(d){
  if(!d.enquiries?.length)return '';
  return '<h3>Đề nghị hỗ trợ · nhận việc → thực hiện → khoa xác nhận → đóng</h3><p>Giữ tình trạng máy khi gửi đề nghị. Chỉ ghi bình thường khi khoa xác nhận thực tế và không còn hạn chế khác.</p>'+d.enquiries.map(r=>`<article class="record"><b>Đề nghị hỗ trợ · ${esc(departmentRequestStates[r.status])}</b><p>${esc(r.payload.description)}</p><small>${esc(departmentActor(r))} · ${esc(recordTime(r.recorded_at))} · ${esc(r.id)}</small>${r.work?.work_kind?`<p>Công việc: ${esc(departmentRequestTypes[r.work.work_kind])}</p>`:''}${r.work?.change_field?`<p>${esc(departmentChangeFields[r.work.change_field])}: ${esc(r.work.old_value??'Chưa có')} → ${esc(r.work.proposed_value)}<br>Căn cứ: ${esc(r.work.source_ref)}</p>`:''}${r.updates.map(u=>`<p>${esc(departmentRequestStates[u.payload.status])} · ${esc(departmentActor(u))} · ${esc(recordTime(u.recorded_at))}<br>${esc(u.payload.description)}${u.payload.scheduled_on?'<br>Lịch đã thống nhất: '+esc(u.payload.scheduled_on):''}${u.payload.registry_revision?'<br>Phiên bản danh mục đã đối chiếu: '+esc(u.payload.registry_revision):''}${u.payload.replacement_asset_code?'<br>Máy thay thế: '+esc(u.payload.replacement_asset_code):''}${u.payload.result_ref?'<br>Căn cứ kết quả: '+esc(u.payload.result_ref):''}${u.payload.normal_confirmed?'<br>Khoa đã xác nhận máy hoạt động bình thường.':''}</p>`).join('')}${r.can_process&&['NEW','IN_PROGRESS'].includes(r.status)?`<button data-dept-enquiry="${esc(r.id)}">${r.status==='NEW'?'Nhận việc hỗ trợ':'Ghi công việc / kết quả'}</button>`:''}${r.can_receive?`<button data-dept-enquiry="${esc(r.id)}">Khoa xác nhận kết quả</button>`:''}</article>`).join('');
}

async function openRepairFault(action,deviceId,ref=null){
  const view=S.viewSeq,stamp=sessionStamp(),seq=++D.faultSeq;
  const current=()=>S.page==='orders'&&view===S.viewSeq&&seq===D.faultSeq&&sessionMatches(stamp);
  let d;
  try{d=await api('/api/department/device/'+encodeURIComponent(deviceId));}
  catch(error){if(current())throw error;return;}
  if(!current())return;
  if(d.device_id!==deviceId)throw new Error('Hồ sơ trả về không khớp thiết bị đã chọn.');
  if(action==='classify_fault'&&(!(d.events||[]).some(e=>e.id===ref&&e.kind==='fault_pending')||
      d.events.some(e=>e.kind==='fault_classified'&&e.predecessor_id===ref))){
    throw new Error('Lượt báo đã thay đổi. Tải lại danh sách để đối chiếu.');
  }
  departmentOpen(action,d,ref);
}
function faultFields(action,d,ref,basis=inspectionBasis(action,d,ref)){
  const text=(name,label)=>'<label class="field">'+label+'<textarea name="'+name+'" required maxlength="10000" rows="5" autofocus></textarea></label>';
  const source=action==='classify_fault'?(d.events||[]).find(e=>e.id===ref):null;
  const candidates=['report','repair_report','classify_fault'].includes(action)?(d?.requests||[]):[];
  const options=candidates.filter(r=>!['DONG','VOIDED'].includes(r.status)||(r.status==='DONG'&&source&&!source.payload.safety&&!source.payload.requires_specialized&&
    (source.payload.candidate_request_ids?.includes(r.id)??(r.created_at<=source.recorded_at)))).map(r=>'<option value="'+esc(r.id)+'">'+esc(r.id+' · '+r.symptom+(r.status==='DONG'?' · phiếu đã đóng, đối chiếu lịch sử':''))+'</option>').join('');
  const pick=options?'<label class="field">Phiếu cùng sự việc (nếu biết)<select name="target_request_id"><option value="">Để kỹ thuật phân loại</option>'+options+'</select></label>':'';
  if(action==='support')return text('description','Nội dung đề nghị hỗ trợ')+'<input type="hidden" name="category" value="support">';
  if(action==='classify_fault')return pick+'<label class="check-field"><input type="checkbox" name="separate"><span>Xác nhận sự cố riêng, lập phiếu mới</span></label>'+text('reason','Căn cứ phân loại');
  if(action==='inspection_reopen')return text('description','Lý do mở lại đúng phiếu để kiểm tra hiện trạng');
  if(action==='inspection_decision'){
    return '<input type="hidden" name="receipt_id" value="'+esc(basis?.id||'')+'"><label class="field">Quyết định<select required name="decision"><option value="">Chọn quyết định</option><option value="return">Giữ dừng sử dụng, trả kỹ thuật</option><option value="allow">Cho phép sử dụng lại sau kiểm tra</option></select></label>'+text('description','Căn cứ quyết định và hiện trạng đã xác minh')+'<label class="check-field"><input type="checkbox" name="prior_hold_verified"><span>Với phiếu cũ thiếu dữ liệu, đã đối soát hồ sơ gốc và xác minh các hạn chế trước khi báo</span></label>';
  }
  if(action==='inspection_result')return '<label class="field">Kết quả kiểm tra<select name="outcome" required><option value="">Chọn kết quả</option><option value="FOLLOW_UP">Chưa đủ căn cứ – hẹn kiểm tra lại</option><option value="NO_REPAIR">Đã kiểm tra – không cần sửa</option><option value="REPAIR">Cần sửa chữa</option></select></label>'+text('description','Việc đã kiểm tra, kết quả và căn cứ')+'<label class="field">Mốc kiểm tra lại khi chưa đủ căn cứ<input type="datetime-local" name="next_at"></label>';
  if(action==='inspection_receipt'){
    return '<p>'+esc(basis?.payload.description||'Chưa có kết quả')+'</p><input type="hidden" name="result_id" value="'+esc(basis?.id||'')+'"><label class="field">Phản hồi của khoa<select required name="receipt"><option value="">Chọn phản hồi</option><option value="accept">Đã nhận kết quả</option><option value="return">Máy còn hiện tượng – trả kỹ thuật</option></select></label>'+text('description','Ý kiến của khoa');
  }
  const scope=d?.data?.record_kind==='SYSTEM'?compositionScopeFields(d.data).replace('name="composition_scope_kind" required','name="composition_scope_kind"').replace('Chọn rõ phạm vi','Chưa xác định – báo sơ bộ'):'';
  return text('description','Hiện tượng quan sát được (bắt buộc)')+pick+'<label class="field">Ảnh hưởng (nếu biết)<input name="impact" maxlength="2000"></label><label class="field">Giờ phát hiện (nếu biết)<input name="occurred_at" type="datetime-local" step="1"></label><label class="check-field"><input type="checkbox" name="safety"><span>Có dấu hiệu mất an toàn</span></label>'+scope+(d?.record_state==='CONFIRMED'&&can('repair_files_write')?'<label class="field">Ảnh hiện tượng (nếu có, tối đa 8 MiB)<input type="file" data-fault-photo accept="image/png,image/jpeg"></label>':'');
}
function inspectionBasis(action,d,ref){
  const kind=action==='inspection_decision'?'inspection_receipt':action==='inspection_receipt'?'inspection_result':null;
  if(!kind)return null;
  const events=d?.events||[];
  for(let i=events.length-1;i>=0;i--){
    const e=events[i];
    if(e.kind===kind&&e.payload.wo_id===ref)return e;
  }
  return null;
}
function faultPhotoRecovery(form,saved,status){
  const photo=saved.photo;
  if(!saved.pending||!photo)return;
  const input=form.querySelector('[data-fault-photo]'),skip=form.querySelector('[data-fault-photo-skip]');
  if(input)input.disabled=false;
  if(skip){skip.disabled=!photo.receipt;skip.closest?.('label')?.toggleAttribute('hidden',!photo.receipt);}
  const receipt=photo.receipt;
  const note=receipt?'Đã lưu '+(receipt.request_id||receipt.event_id)+'. ':'Chưa xác nhận lượt báo. ';
  if(status)status.textContent=note+'Ảnh chưa được xác nhận. Chọn lại đúng ảnh '+photo.name+' nếu cần. Hệ thống kiểm tra biên nhận trước khi gửi lại.'+
    (saved.localSaveFailed?' Trình duyệt chưa lưu được nội dung khôi phục. Giữ cửa sổ này mở.':'');
  if(receipt)form.querySelector('[type="submit"]').textContent='Tiếp tục với lượt báo đã lưu';
}
async function uploadFaultPhoto(dialog,file,firstAttempt){
  const {saved,flow}=dialog,photo=saved.photo,reply=photo.receipt,context=reply.photo_context;
  if(!context||context.device_id!==saved.pending.device_id||context.request_id!==reply.request_id||context.stage!=='report'){
    throw new Error('Chưa xác nhận đúng thiết bị và lượt báo để gắn ảnh. Cần đối soát nhật ký.');
  }
  const deviceId=encodeURIComponent(context.device_id);
  // A lost response can follow a committed upload. Recover its receipt first.
  if(photo.sent){
    const found=await api('/api/registry/upload-result/'+encodeURIComponent(photo.key)+'?device_id='+deviceId,undefined,flow);
    if(!flowCurrent(flow))return;
    if(found.upload){
      if(!found.upload.version_id||found.upload.sha256!==photo.digest)throw new Error('Biên nhận ảnh không khớp. Cần đối soát nhật ký.');
      return;
    }
  }
  if(!file)throw new Error('Chọn lại đúng ảnh '+photo.name+' để gửi trên lượt báo này.');
  if(!firstAttempt&&await workFileDigest(file)!==photo.digest)throw new Error('Nội dung ảnh không khớp. Chọn lại đúng ảnh '+photo.name+'.');
  if(!flowCurrent(flow))return;
  const device=await api('/api/registry/device/'+deviceId,undefined,flow);
  if(!flowCurrent(flow))return;
  const body={request_key:photo.key,simulation_ack:true,
    file_name:photo.name,title:photo.name,classification:'PHOTO',metadata:{source_ref:'Ảnh hiện tượng tại khoa'},
    devices:[{device_id:context.device_id,expected_revision:device.revision}],repair_context:context};
  photo.sent=true;workDraftKeep(saved);
  const result=await uploadAttachment(body,file,flow);
  if(!result?.version_id||result.sha256!==photo.digest)throw new Error('Chưa xác minh được biên nhận ảnh.');
}
function normalizeFaultFields(dialog,row,form,values){
  const action=dialog.action;
  if(['report','repair_report'].includes(action)){
    values.category='problem';values.intake='fault';
    if(!values.occurred_at)delete values.occurred_at;
    if(row){values.source_department_id=row.data.using_department_id;values.source_site=row.data.site;values.device_revision=row.device_revision;}
    if(form.elements.composition_scope_kind?.value)values.operation_scope=readCompositionScope(form);
    delete values.composition_scope_kind;delete values.composition_scope_id;
  }
  if(action==='classify_fault'){
    values.event_id=dialog.rid;values.separate=form.elements.separate.checked;
    if(!!values.target_request_id===values.separate)throw new Error('Chọn đúng một phương án phân loại.');
  }
  if(['inspection_result','inspection_receipt','inspection_decision','inspection_reopen'].includes(action)){
    const wo=row.orders.find(w=>w.id===dialog.rid);values.wo_id=wo.id;values.revision=wo.revision;
    if(values.next_at)values.next_at=utc7ISO(values.next_at);
    if(action==='inspection_decision')values.prior_hold_verified=form.elements.prior_hold_verified.checked;
    if(action==='inspection_receipt'){values.accepted=values.receipt==='accept';delete values.receipt;}
  }
}
function faultOrderTools(w){
  if(!w)return '';
  if(can('release')&&w.status==='CHO_QUYET_DINH_KIEM_TRA')return '<button data-fault-operation="inspection_decision" data-fault-ref="'+esc(w.id)+'">Quyết định sử dụng sau kiểm tra</button>';
  if(can('assign')&&w.inspection_reopen_available)return '<button data-fault-operation="inspection_reopen" data-fault-ref="'+esc(w.id)+'">Mở lại phiếu kiểm tra để đối soát</button>';
  if(can('finish')&&['DA_GIAO','CHO_THEO_DOI'].includes(w.status))return '<button data-fault-operation="inspection_result" data-fault-ref="'+esc(w.id)+'">Ghi kết quả kiểm tra tại máy</button>';
  if(can('department_receive')&&w.status==='CHO_XAC_NHAN_KET_QUA')return '<button data-fault-operation="inspection_receipt" data-fault-ref="'+esc(w.id)+'">Khoa xác nhận kết quả kiểm tra</button>';
  return '';
}
function faultReviewPanel(d){
  if(d.historical_read_only)return '';
  const events=d.events||[],bySource=new Map(events.filter(e=>e.kind==='fault_classified').map(e=>[e.predecessor_id,e]));
  const rows=events.filter(e=>['fault_pending','inspection_result','inspection_receipt','inspection_decision','inspection_reopen'].includes(e.kind));
  return rows.map(e=>'<article class="record"><strong>'+esc(departmentNames[e.kind])+' · '+esc(e.id)+'</strong><p>'+esc(e.payload.description)+'</p>'+(e.kind==='inspection_result'&&e.payload.outcome==='FOLLOW_UP'&&e.payload.next_at?'<p>Hẹn kiểm tra lại · '+esc(recordTime(e.payload.next_at))+'</p>':'')+'<small>'+esc(recordTime(e.recorded_at))+' · '+esc(bySource.get(e.id)?.request_id||e.request_id||'Chờ phân loại')+'</small>'+(e.kind==='fault_pending'&&!bySource.has(e.id)&&can('assign')?'<button data-fault-operation="classify_fault" data-fault-ref="'+esc(e.id)+'">Phân loại</button>':'')+'</article>').join('')+(d.orders||[]).map(faultOrderTools).join('');
}
function bindFaultReview(d){
  document.querySelectorAll('#dept-detail [data-fault-operation]').forEach(b=>b.onclick=()=>departmentOpen(b.dataset.faultOperation,d,b.dataset.faultRef));
}
async function renderFaultQueue(view,actor){
  const r=await api('/api/department/fault-queue');
  if(S.viewSeq!==view||S.current?.id!==actor||S.page!=='orders'||!r.rows.length)return;
  const section=document.createElement('section');section.className='panel panel-body';
  section.innerHTML='<h2>Báo hỏng chờ kỹ thuật phân loại</h2>'+r.rows.map(e=>'<article><b>'+esc(e.name)+'</b> · '+esc(e.id)+'<p>'+esc(e.description)+(e.safety?' · Có dấu hiệu mất an toàn':'')+'</p>'+(can('assign')?'<button data-fault-ref="'+esc(e.id)+'" data-device="'+esc(e.device_id)+'">Phân loại lượt báo</button>':'')+'</article>').join('');
  $('#main').append(section);section.querySelectorAll('button').forEach(b=>b.onclick=()=>openRepairFault('classify_fault',b.dataset.device,b.dataset.faultRef).catch(e=>toast(e.message,true)));
}

function departmentProposalFields(){return '<p id="dept-request-effect" class="warning-box" role="status">Chọn loại yêu cầu để xem cách xử lý.</p>';}
function departmentEnquiryFields(r){
  const p=r.work||r.payload,receiving=r.status==='AWAITING_RECEIPT',kind=p.work_kind;
  const choices=receiving?['CONFIRMED','RETURNED','ESCALATED']:r.status==='NEW'?['IN_PROGRESS']:['IN_PROGRESS','COMPLETED','REJECTED','ESCALATED'];
  const completion=p.work_kind==='schedule'?'<label class="field">Ngày đã thống nhất<input name="scheduled_on" type="date"></label><p>Đây là lịch đã thống nhất; kết quả thực hiện bảo trì / kiểm định / hiệu chuẩn được ghi riêng trong phân hệ tương ứng.</p>':kind==='master_change'?'<label class="field">Phiên bản danh mục đã sửa<input name="registry_revision" type="number" min="1" step="1"></label><p>Sửa tại Danh mục tài sản trước; hệ thống đối chiếu phiên bản hiện hành với nội dung đã nhận việc.</p>':kind==='replacement'?'<label class="field">Mã tài sản máy thay thế<input name="replacement_asset_code" maxlength="120"></label><label class="check-field"><input type="checkbox" name="replacement_verified"><span>Đã đối chiếu máy thay thế và căn cứ bàn giao; không dùng đề nghị để tự cấp quyền sử dụng hoặc điều chuyển.</span></label>':kind==='special_check'?'<label class="field">Kết quả kiểm tra<select name="check_result"><option value="">Chọn kết quả</option><option value="PASSED">Đạt theo hồ sơ kiểm tra</option><option value="FAILED">Không đạt · chuyển phiếu sự cố</option><option value="INCONCLUSIVE">Chưa kết luận · tiếp tục đánh giá</option></select></label>':'';
  return `<p>${esc(departmentRequestStates[r.status])}</p><label class="field">Bước xử lý<select name="status">${choices.map(k=>`<option value="${k}">${esc(k==='COMPLETED'?'Đã thực hiện · gửi khoa xác nhận':departmentRequestStates[k])}</option>`).join('')}</select></label>${receiving?'<div data-enquiry-receipt><label class="check-field"><input type="checkbox" name="department_confirmed"><span>Khoa đã đối chiếu và đồng ý kết quả thực hiện</span></label><label class="field">Tình trạng máy khi khoa xác nhận<select name="receipt_machine_state"><option value="">Chọn theo thực tế</option><option value="normal">Máy hoạt động bình thường</option><option value="unchanged">Giữ hiện trạng / hạn chế khác của máy</option></select></label></div>':`<p>Người nhận phải ghi kết quả thực hiện, sau đó khoa xác nhận mới đóng. Chuyển phiếu sự cố sẽ hạn chế sử dụng máy.</p>${!kind?`<label class="field">Công việc cần thực hiện<select name="work_kind"><option value="">Chọn công việc thuộc quyền</option>${(r.work_choices||[]).map(k=>`<option value="${k}">${esc(departmentRequestTypes[k])}</option>`).join('')}</select></label><div data-work-kind="schedule"><label class="field">Loại lịch<select name="work_type"><option value="">Chọn loại lịch</option><option value="maintenance">Bảo trì</option><option value="inspection">Kiểm định</option><option value="calibration">Hiệu chuẩn</option></select></label></div><div data-work-kind="master_change"><label class="field">Trường dữ liệu cần sửa<select name="change_field"><option value="">Chọn trường</option>${Object.entries(departmentChangeFields).map(([k,v])=>`<option value="${k}">${esc(v)}</option>`).join('')}</select></label><label class="field">Giá trị cần sửa<input name="proposed_value" maxlength="500"></label><label class="field">Căn cứ đối chiếu<input name="proposal_source" maxlength="2000"></label></div>`:''}<div data-enquiry-completion><label class="field">Căn cứ kết quả / số hồ sơ<input name="result_ref" maxlength="2000"></label>${completion}</div>`}`;
}
function departmentRequestFields(form,action){
  if(action==='report'){
    if(!form.elements.category)return;
    const category=form.elements.category.value,clinical=category==='problem',effect=form.querySelector('#dept-request-effect');
    if(effect)effect.textContent=clinical?'Tạo phiếu sự cố; máy đã liên kết sẽ dừng sử dụng để kỹ thuật tiếp nhận đánh giá.':category==='support'?'Tạo đề nghị hỗ trợ; giữ nguyên tình trạng sử dụng. Người nhận phải thực hiện và gửi kết quả cho khoa xác nhận.':'Chọn loại yêu cầu trước khi gửi.';
    if(form.elements.different){form.elements.different.required=clinical;const label=form.elements.different.closest('label');if(label)label.hidden=!clinical;}
  }
  if(action==='enquiry_update'){
    const status=form.elements.status.value;
    const toggle=(selector,active)=>{const box=form.querySelector(selector);if(box){box.hidden=!active;box.querySelectorAll('input,select').forEach(f=>{f.disabled=!active;f.required=active;});}};
    toggle('[data-enquiry-completion]',status==='COMPLETED');toggle('[data-enquiry-receipt]',status==='CONFIRMED');
    if(form.elements.work_kind)form.elements.work_kind.required=true;
    form.querySelectorAll('[data-work-kind]').forEach(box=>{const active=status==='IN_PROGRESS'&&form.elements.work_kind?.value===box.dataset.workKind;box.hidden=!active;box.querySelectorAll('input,select').forEach(f=>{f.disabled=!active;f.required=active;});});
  }
}
async function departmentApplyNotes(id,button){
  const d=D.detail,proposal=d?.notes_proposals?.find(p=>p.id===id);if(!proposal?.can_apply)return;
  const actor=S.current?.id,key=departmentKey('notes_apply',id),saved=D.drafts.get(key)||{pending:null,busy:false};D.drafts.set(key,saved);
  if(saved.busy)return;saved.busy=true;button.disabled=true;
  const current=()=>S.current?.id===actor&&S.page==='department'&&D.detail===d;
  try{
    if(!saved.pending){const registry=await api('/api/registry/device/'+encodeURIComponent(d.device_id));if(!current())return;
      saved.pending={device_id:d.device_id,expected_revision:registry.revision,data:{notes:proposal.payload.requested_changes.notes},notes_proposal_id:id,reason:'Áp dụng đề nghị sửa ghi chú '+id,request_key:crypto.randomUUID(),simulation_ack:true};}
    await api('/api/registry/save',saved.pending);if(!current())return;D.drafts.delete(key);await departmentDetail(d.device_id,false);toast('Đã áp dụng ghi chú; không thay đổi trạng thái sử dụng máy.');
  }catch(error){if(!current())return;if(error.status&&error.status<500)saved.pending=null;toast(error.message+' Nội dung đề nghị vẫn được giữ.',true);}
  finally{saved.busy=false;if(current())button.disabled=false;}
}
function departmentHandoverButton(request,historical=false,orders=[]){
  const order=orders.find(w=>w.request_id===request.id),reason=historical?'Hồ sơ lịch sử chỉ xem.':request.status==='VOIDED'?'Phiếu đã hủy hiệu lực.':!request.asset_id?'Cần đối soát và liên kết đúng tài sản trước khi tiếp nhận sau sửa.':order?.status==='DONG'?'Hồ sơ đã đóng; xem bản tiếp nhận đã lưu.':order?.status!=='CHO_BAN_GIAO'?'Chưa đến bước bàn giao sau sửa.':!can('handover')?'Tài khoản chưa có quyền tiếp nhận sau sửa.':'';
  return `<button class="btn secondary small" data-dept-handover="${esc(request.id)}" ${reason?'disabled':''}>Xác nhận bàn giao sau sửa</button>${reason?`<small>${esc(reason)}</small>`:''}`;
}
async function departmentHandover(detail,rid){
  const request=detail.requests.find(r=>r.id===rid);
  if(S.page!=='department'||D.detail!==detail||detail.historical_read_only||!request?.asset_id)return;
  const stamp=sessionStamp();if(typeof workspaceCloseAll==='function')workspaceCloseAll();
  S.requestId=rid;const opening=showAsset(request.asset_id),view=S.viewSeq;await opening;
  if(!sessionMatches(stamp)||view!==S.viewSeq||S.page!=='orders'||S.assetId!==request.asset_id||S.requestId!==rid||S.detail?.selected_request_id!==rid)return;
  const option=S.detail.actions.find(a=>a.action==='handover');
  if(option?.enabled)openAction('handover',option.entity_id,option.revision);
  else toast(option?.reason||'Hồ sơ chưa đủ điều kiện tiếp nhận sau sửa.',true);
}
function departmentIntake(request){return request.intake?`<p>Người tiếp nhận xử lý: ${esc(departmentActor(request.intake))}<br>Thời điểm tiếp nhận: ${esc(recordTime(request.intake.recorded_at))}</p>`:'<p>Chưa có người xác nhận tiếp nhận.</p>'; }
function departmentOpen(action,detail,rid=null){
  const special=action==='void_report'&&detail?.requests.find(r=>r.id===rid)?.void_policy==='SPECIAL_CHECK_PRELIMINARY_ENTRY_ERROR_VOID_V1';
  // Keep drafts separate across requests on the same device. Only recover a legacy
  // pending submission when its saved body proves which request it belongs to.
  let key=departmentKey(action,rid?rid+(special?':special':''):detail?.device_id);
  if(rid&&detail&&['supplement','feedback','custody'].includes(action)){
    const legacy=departmentKey(action,detail.device_id),pending=workDraftOpen('department',legacy).pending;
    if(pending?.request_id===rid&&pending.device_id===detail.device_id)key=legacy;
  }
  // A reopened work order can have a different result or receipt. Never carry
  // the previous confirmation or hidden event ID into a new decision.
  const basis=inspectionBasis(action,detail,rid);
  if(basis){
    const field=action==='inspection_decision'?'receipt_id':'result_id';
    const old=workDraftOpen('department',key);
    if((old.pending||old.values)[field]!==basis.id)key=departmentKey(action,rid+':'+basis.id);
  }
  const saved=workDraftOpen('department',key);
  D.drafts.set(key,saved);D.dialog={action,special,detail,rid,key,saved,actor:S.current.id,busy:false};D.dialog.flow=sessionFlow(D,D.dialog,departmentDialog);
  const departments=D.response?.departments||[];
  let fields=action==='notes_proposal'?`<label class="field">Ghi chú đề nghị<textarea name="proposed_notes" rows="5" maxlength="10000" autofocus>${esc(detail?.data.notes??'')}</textarea></label><p>Chỉ sửa ghi chú. Không tạo phiếu sửa chữa, dừng máy hoặc thay đổi quyền sử dụng.</p>`:action==='void_report'?`<p>Phiếu: ${esc(rid)}</p><p class="warning-box">Chỉ hủy hiệu lực báo nhầm sơ bộ, giữ nguyên phiếu và lịch sử. Không xác nhận máy bình thường hoặc cho phép sử dụng. Khôi phục hồ sơ nháp sau này không kích hoạt lại phiếu.</p><label class="field">Lý do báo nhầm<textarea name="reason" rows="5" maxlength="2000" required autofocus></textarea></label><label class="check-field"><input type="checkbox" name="confirmed" required><span>Tôi xác nhận phiếu này được ghi nhầm và đề nghị hủy hiệu lực.</span></label>`:action==='correct'?`<label class="field">Ghi nhận gốc <select name="predecessor_id" required>${(detail.events||[]).filter(e=>['normal','correction'].includes(e.kind)).map(e=>`<option value="${esc(e.id)}">${esc(e.kind+' · '+e.id)}</option>`).join('')}</select></label><label class="field">Lý do <textarea name="reason" rows="5" required autofocus></textarea></label><label class="field">Kết quả <select name="result"><option value="void">Hủy hiệu lực ghi nhận sai, giữ bản gốc</option><option value="normal">Đính chính thời điểm bình thường</option></select></label>`:
    `<label class="field">${action==='resolve'?'Lý do đối soát đúng máy':action==='report'?'Nội dung cần hỗ trợ (bắt buộc)':'Hiện tượng / ý kiến thực tế'}<textarea name="${action==='resolve'?'reason':'description'}" rows="5" maxlength="10000" required autofocus></textarea></label>`;
  if(action==='enquiry_update')fields+=departmentEnquiryFields(detail.enquiries.find(r=>r.id===rid));
  if(action==='custody')fields+='<p class="warning-box">Chỉ nhận máy để bảo quản; phiếu xử lý và trạng thái sử dụng giữ nguyên. Khi sửa xong, mở Xem xử lý để xác nhận máy hoạt động bình thường và đồng ý tiếp nhận.</p>';
  if(special)fields+=`<p class="warning-box">Cờ gốc được giữ nguyên: Kiểm tra chuyên biệt · Có dấu hiệu mất an toàn. Chỉ hủy hiệu lực toàn bộ phiếu nhập nhầm; không kết luận thiết bị an toàn, không cho phép sử dụng hoặc gỡ hạn chế khác.</p><label class="field">Căn cứ xác nhận toàn bộ phiếu nhập nhầm<textarea name="authorization_ref" rows="3" maxlength="2000" required></textarea></label><label class="check-field"><input type="checkbox" name="confirmed_entire_safety_report" required><span>Tôi xác nhận toàn bộ phiếu, kể cả dấu hiệu mất an toàn, được nhập nhầm.</span></label>`;
  if(['report','repair_report','support','classify_fault','inspection_result','inspection_receipt','inspection_decision','inspection_reopen'].includes(action))fields=faultFields(action,detail,rid,basis);
  if(saved.photo||fields.includes('data-fault-photo'))fields+='<label class="check-field" hidden><input type="checkbox" data-fault-photo-skip><span>Giữ lượt báo đã lưu, ngừng gửi lại ảnh. Tôi sẽ đối chiếu ảnh trong nhật ký.</span></label>';
  if(!detail)fields+=`<label class="field">Khoa <select name="department_id" required>${departments.map(d=>`<option value="${esc(d.id)}">${esc(d.name)}</option>`).join('')}</select></label>`;
  if(['supplement','feedback'].includes(action))fields+='<label class="check-field"><input type="checkbox" name="safety"><span>Có dấu hiệu mất an toàn, cần kỹ thuật đánh giá</span></label>';
  if(action==='feedback')fields+='<label class="field">Loại phản hồi<select name="feedback_kind"><option value="fault">Máy còn lỗi hoặc lỗi tái diễn</option><option value="question">Hỏi tiến độ hoặc kết quả</option></select></label>';
  if(S.operational&&!detail&&action==='report')fields+='<label class="field">Cơ sở của máy chưa xác định<input name="site" required></label>';
  if(action==='resolve')fields+=`<label class="field">Thiết bị đã đối soát <select name="device_id" required>${(D.response.resolve_devices||D.response.rows).filter(r=>{const linked=D.response.unidentified.find(x=>x.id===rid)?.device_id;return departmentAllowed(r,'resolve')&&(!linked||r.device_id===linked);}).map(r=>`<option value="${esc(r.device_id)}">${esc(r.data.device_name+' · '+r.data.asset_code)}</option>`).join('')}</select></label>`;
  if(!['custody','resolve','void_report','notes_proposal','enquiry_update','report','repair_report','classify_fault','inspection_result','inspection_receipt','inspection_decision','inspection_reopen','support'].includes(action))fields+='<label class="field">Thời điểm sự việc (nếu biết)<input name="occurred_at" type="datetime-local" step="1" aria-describedby="dept-occurred-help"><small id="dept-occurred-help">Giờ Việt Nam (UTC+7); bỏ trống nếu chưa xác nhận.</small></label>';
  departmentDialog.innerHTML=`<form id="dept-form"><header class="dialog-head"><h2 id="dept-dialog-title">${esc(special?'Hủy phiếu chuyên biệt/an toàn nhập nhầm':departmentNames[action])}${contextLabel('',' · KIỂM THỬ')}</h2></header><div class="department-dialog-body"><p id="dept-dialog-summary">${esc(detail?.data.device_name||'Chờ xác định thiết bị')}${rid?' · '+esc(rid):''}</p>${fields}<p class="warning-box">${contextLabel('Gửi biểu mẫu sẽ ghi vào dữ liệu vận hành và liên kết với hồ sơ chung trong phạm vi quyền.','Gửi biểu mẫu sẽ ghi dữ liệu kiểm thử.')}</p><p>Không nhập thông tin định danh người bệnh.${action==='notes_proposal'?' Đề nghị được lưu riêng; người có quyền sửa hồ sơ áp dụng đúng nội dung.':action==='void_report'?' Đây là hủy hiệu lực dữ liệu nhập nhầm, giữ lịch sử và không xác nhận an toàn.':' Báo hỏng hoặc dấu hiệu mất an toàn đi vào xử lý kỹ thuật. Đề nghị không có dấu hiệu mất an toàn được theo dõi riêng, giữ nguyên tình trạng sử dụng máy.'}</p><p id="dept-form-error" role="alert" class="form-error"></p></div><footer class="dialog-foot"><button type="button" class="btn secondary" data-dept-cancel>Hủy / giữ nội dung chưa gửi</button><button type="submit" class="btn primary">Gửi</button></footer></form>`;
  const form=$('#dept-form'),opening=D.dialog;for(const [name,value]of Object.entries(saved.values)){const n=form.elements.namedItem(name);if(n){if(n.type==='checkbox')n.checked=value===true;else if(n.type==='datetime-local')restoreTimeInput(n,value,saved);else n.value=value;}}
  const status=document.createElement('p');status.id='dept-draft-status';status.setAttribute('role','status');form.querySelector('.department-dialog-body').append(status);
  form.oninput=()=>{if(D.dialog!==opening||opening.busy||saved.pending)return;saved.values=captureTimeInputs(form,Object.fromEntries(new FormData(form)),saved);for(const name of ['safety','different','confirmed','confirmed_entire_safety_report','department_confirmed','separate','prior_hold_verified'])if(form.elements.namedItem(name))saved.values[name]=form.elements.namedItem(name).checked;workDraftKeep(saved);status.textContent=workDraftNotice(saved);};form.onchange=()=>{departmentRequestFields(form,action);form.oninput();};departmentRequestFields(form,action);
  if(timeDraftNotice(saved))$('#dept-form-error').textContent=timeDraftNotice(saved);
  departmentDialog.querySelector('[data-dept-cancel]').onclick=()=>departmentDialog.close();form.onsubmit=departmentSubmit;workDraftLock(form,saved);status.textContent=workDraftNotice(saved);if(saved.pending)form.querySelector('[type="submit"]').textContent='Gửi lại đúng yêu cầu';faultPhotoRecovery(form,saved,status);if(typeof workspaceOpen==='function')workspaceOpen(departmentDialog);else departmentDialog.showModal();
}
async function departmentSubmit(e){
  e.preventDefault();const dialog=D.dialog;if(!dialog||dialog.busy||!flowCurrent(dialog.flow))return;const current=()=>flowCurrent(dialog.flow);dialog.busy=true;
  const form=e.target,saved=dialog.saved,submit=form.querySelector('[type="submit"]');let attempt;
  try{
    let p=saved.pending;
    if(!p){
      const values=Object.fromEntries(new FormData(form));saved.values=captureTimeInputs(form,{...values},saved);for(const name of ['safety','different','confirmed','confirmed_entire_safety_report','department_confirmed','separate','prior_hold_verified'])if(form.elements.namedItem(name))saved.values[name]=form.elements.namedItem(name).checked;
      if(form.elements.safety)values.safety=form.elements.safety.checked||values.category==='safety';if(form.elements.different)values.mode='different';delete values.different;
      if(dialog.action==='notes_proposal'){values.requested_changes={notes:values.proposed_notes};values.safety=false;delete values.proposed_notes;}
      if(dialog.action==='void_report'){values.confirmed=form.elements.confirmed.checked;if(dialog.special){values.void_policy='SPECIAL_CHECK_PRELIMINARY_ENTRY_ERROR_VOID_V1';values.confirmed_entire_safety_report=form.elements.confirmed_entire_safety_report.checked;}}
      if(dialog.action==='enquiry_update'){values.enquiry_id=dialog.rid;values.department_receipt=dialog.detail.enquiries.find(r=>r.id===dialog.rid).status==='AWAITING_RECEIPT';values.revision=dialog.detail.enquiries.find(r=>r.id===dialog.rid).revision;if(values.registry_revision)values.registry_revision=Number(values.registry_revision);values.replacement_verified=form.elements.replacement_verified?.checked===true;values.department_confirmed=form.elements.department_confirmed?.checked===true;values.normal_confirmed=values.receipt_machine_state==='normal';delete values.receipt_machine_state;}
      const row=dialog.detail||(D.response.resolve_devices||D.response.rows).find(r=>r.device_id===values.device_id);
      if(values.occurred_at)values.occurred_at=utc7ISO(values.occurred_at);
      normalizeFaultFields(dialog,row,form,values);
      p={...values,simulation_ack:true,request_key:crypto.randomUUID(),...(row?{device_id:row.device_id,expected_version:row.version}:{}),...(dialog.rid&&!['enquiry_update','inspection_result','inspection_receipt','inspection_decision','inspection_reopen','classify_fault'].includes(dialog.action)?{request_id:dialog.rid}:{}),...(dialog.action==='void_report'?{expected_revision:row.requests.find(r=>r.id===dialog.rid).revision}:{})};
    }
    const file=form.querySelector('[data-fault-photo]')?.files?.[0];
    const skipPhoto=saved.photo?.receipt&&form.querySelector('[data-fault-photo-skip]')?.checked===true;
    workDraftLock(form,saved,true);if(submit)submit.disabled=true;
    if(!saved.pending){
      delete saved.photo;
      if(file){
        let digest;
        try{
          if(!file.size)throw new Error('Ảnh rỗng.');
          digest=await workFileDigest(file);
        }catch(error){
          if(!current())return;
          form.querySelector('[data-fault-photo]').value='';
          workDraftKeep(saved);
          $('#dept-form-error').textContent='Chưa gửi báo hỏng. '+(file.size>8*1024*1024?'Ảnh vượt 8 MiB.':'Không đọc được ảnh.')+' Nhấn Gửi để báo ngay không kèm ảnh hoặc chọn ảnh khác.';
          return;
        }
        if(!current())return;
        // Store only the identity of the attachment. Never save image bytes in the browser draft.
        saved.photo={name:file.name,key:crypto.randomUUID(),digest};
      }
    }
    attempt=workDraftAttempt(saved,p);
    const reply=saved.photo?.receipt||await api('/api/department/action/'+(dialog.action==='support'?'report':dialog.action),attempt.body,dialog.flow);
    if(!current())return;
    if(saved.photo&&!skipPhoto){
      saved.photo.receipt=reply;workDraftKeep(saved);
      try{await uploadFaultPhoto(dialog,file,!attempt.wasUncertain);}
      catch(error){
        if(!current())return;
        $('#dept-form-error').textContent='Đã lưu '+(reply.request_id||reply.event_id)+'. Ảnh chưa được xác nhận. '+error.message;
        return;
      }
    }
    if(!current())return;workDraftDone(saved);D.drafts.delete(dialog.key);departmentDialog.close();D.dialog=null;if(S.page==='orders'){if(dialog.action==='classify_fault')await ordersPage();else if(S.assetId)await showAsset(S.assetId,false);else await ordersPage();}else await departmentPage();if(reply?.event_id&&['report','repair_report','classify_fault','support'].includes(dialog.action)){toast((reply.request_id?'Đã ghi vào phiếu '+reply.request_id:dialog.action==='support'?'Đã gửi đề nghị '+reply.event_id:'Đã nhận – chờ kỹ thuật phân loại · '+reply.event_id));return;}toast(dialog.action==='custody'?'Đã ghi nhận nhận máy để bảo quản; chưa xác nhận máy bình thường.':'Đã lưu và liên thông vào hồ sơ chung.');
  }catch(error){
    if(!current())return;if(attempt)workDraftFailed(saved,error,attempt.wasUncertain);
    if(!saved.pending&&saved.photo){delete saved.photo;workDraftKeep(saved);}
    dialog.blocked=!saved.pending&&(error.status===403||error.status===409);
    const errorNode=$('#dept-form-error');if(errorNode)errorNode.textContent=error.message+' '+(saved.pending?'Chưa xác định kết quả. Giữ nguyên nội dung; gửi lại đúng yêu cầu có thể hoàn tất lượt đã gửi, không lập yêu cầu mới.':dialog.blocked?'Nội dung đang được giữ. Đóng và mở lại đúng hồ sơ để đối chiếu phiên bản và quyền hiện hành.':'Chưa lưu được; nội dung đang được giữ để sửa.');
  }finally{
    dialog.busy=false;if(current()){workDraftLock(form,saved);if(submit){submit.disabled=!!dialog.blocked;submit.textContent=saved.pending?'Gửi lại đúng yêu cầu':'Gửi';}const status=$('#dept-draft-status');if(status)status.textContent=workDraftNotice(saved);if(saved.photo)faultPhotoRecovery(form,saved,status);}
  }
}
