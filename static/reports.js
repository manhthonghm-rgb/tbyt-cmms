'use strict';

const REPORT_TEMPLATES = [
  {id:'utilization',code:'BC01',label:'Thực trạng sử dụng thiết bị'},
  {id:'repairs',code:'BC02',label:'Báo hỏng và sửa chữa'},
  {id:'maintenance',code:'BC03',label:'Bảo trì, bảo dưỡng'},
  {id:'timing',code:'BC04',label:'Thời gian thực hiện công việc'},
  {id:'reliability',code:'BC05',label:'Khoảng cách báo hỏng và thời gian dừng máy'},
  {id:'issues',code:'BC06',label:'Vấn đề cần theo dõi'},
  {id:'improvement',code:'BC07',label:'Khắc phục và đề xuất cải tiến'}
];
const REPORT_SUMMARY = {id:'summary',code:'BCTH',label:'Tổng hợp bảy nhóm'};
const ReportsView = {actor:null,epoch:null,filters:null,offset:0,seq:0,busy:false,printing:false,response:null};
const reportsTemplate = id => id==='summary'?REPORT_SUMMARY:REPORT_TEMPLATES.find(template=>template.id===id);

function reportsDefaults(now=new Date()){
  const parts=new Intl.DateTimeFormat('en-CA',{timeZone:'Asia/Ho_Chi_Minh',year:'numeric',month:'2-digit',day:'2-digit'}).formatToParts(now);
  const value=type=>parts.find(part=>part.type===type).value;
  const today=value('year')+'-'+value('month')+'-'+value('day');
  return {report:'summary',from:today.slice(0,7)+'-01',to:today,site:'',department_id:'',q:''};
}
function reportsReset(){
  ReportsView.actor=null;ReportsView.epoch=null;ReportsView.filters=null;ReportsView.offset=0;
  ReportsView.seq++;ReportsView.busy=false;ReportsView.printing=false;ReportsView.response=null;
  document.getElementById('reports-print-pages')?.remove();
  document.body.classList.remove('printing-reports');
}
function reportsRemember(){
  rememberPage('reports',{reportsActor:ReportsView.actor,reportsEpoch:ReportsView.epoch,reportsFilters:{...ReportsView.filters},reportsOffset:ReportsView.offset});
}
function reportsFilters(values){
  const defaults=reportsDefaults(),result={};
  for(const key of Object.keys(defaults))result[key]=typeof values?.[key]==='string'?values[key]:defaults[key];
  if(!reportsTemplate(result.report))result.report='summary';
  return result;
}
function reportsParams(filters=ReportsView.filters,paged=false){
  return new URLSearchParams({...filters,...(paged?{offset:ReportsView.offset,limit:50}:{})});
}
function reportsCell(value,key=''){
  if(value===null||value===undefined||typeof value==='number'&&!Number.isFinite(value))return 'Chưa đủ dữ liệu';
  if(typeof value==='number')return value.toLocaleString('vi-VN',{maximumFractionDigits:6});
  if(typeof value==='boolean')return value?'Có':'Không';
  if(typeof value!=='string')return 'Chưa đủ dữ liệu';
  const timeField=typeof key==='string'&&(key.endsWith('_at')||key.endsWith('_on')||['deadline','from','to'].includes(key));
  if(timeField&&/^\d{4}-\d{2}-\d{2}$/.test(value))return value.split('-').reverse().join('/');
  if(timeField&&/^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}/.test(value)&&!Number.isNaN(Date.parse(value)))return recordTime(value);
  return value;
}
function reportsSource(row){
  if(row.record_id)return {href:'/bao-tri/?record='+encodeURIComponent(row.record_id),label:'Mở hồ sơ bảo trì'};
  if(row.asset_id&&row.request_id)return {href:'/sua-chua/'+encodeURIComponent(row.asset_id)+'?request_id='+encodeURIComponent(row.request_id),label:'Mở phiếu sửa chữa'};
  if(row.device_id)return {device:row.device_id,label:'Mở hồ sơ thiết bị'};
  return null;
}
function reportsTable(result,print=false){
  const columns=result.columns,sourceColumn=!print&&result.rows.some(row=>reportsSource(row));
  return `<div class="reports-table-wrap"><table class="reports-table"><caption>${esc(result.title)} · ${esc(reportsCell(result.total))} dòng trong phạm vi đã chọn</caption><thead><tr><th scope="col" class="reports-number-column">STT</th>${columns.map(column=>`<th scope="col">${esc(column.label)}</th>`).join('')}${sourceColumn?'<th scope="col">Hồ sơ nguồn</th>':''}</tr></thead><tbody>${result.rows.map((row,index)=>{
    const source=sourceColumn?reportsSource(row):null;
    return `<tr><td class="reports-number-column">${(print?0:result.offset||0)+index+1}</td>${columns.map(column=>`<td>${esc(reportsCell(Object.hasOwn(row,column.key)?row[column.key]:null,column.key))}</td>`).join('')}${sourceColumn?`<td>${source?.device?`<button type="button" class="reports-source" data-reports-device="${esc(source.device)}">${esc(source.label)}</button>`:source?`<a class="reports-source" href="${esc(localPath(source.href))}">${esc(source.label)}</a>`:'—'}</td>`:''}</tr>`;
  }).join('')||`<tr><td colspan="${columns.length+1+(sourceColumn?1:0)}"><p class="reports-empty">Không có hồ sơ phù hợp với bộ lọc trong phạm vi được phép xem.</p></td></tr>`}</tbody></table></div>`;
}
function reportsSummaryTable(result,print=false){
  return `<div class="reports-table-wrap reports-summary-wrap"><table class="reports-table reports-summary-table"><caption>Tổng hợp đủ bảy nhóm trong kỳ và phạm vi đã chọn</caption><thead><tr><th scope="col">Nội dung</th><th scope="col">Kết quả theo dữ liệu hiện có</th></tr></thead><tbody>${result.rows.map((row,index)=>`<tr data-summary-group="${esc(result.sections[index].report)}"><th scope="row"><span>${esc(reportsCell(row.content))}</span>${print?'':`<button type="button" class="reports-source reports-detail-link" data-reports-report="${esc(result.sections[index].report)}">Xem chi tiết<span class="reports-sr-only"> ${esc(result.sections[index].title)}</span></button>`}</th><td>${esc(reportsCell(row.result))}</td></tr>`).join('')}</tbody></table></div>`;
}
function reportsPreparation(){
  return `<div class="reports-preparation"><section><h3>II. Vấn đề ưu tiên</h3><p class="reports-placeholder">[Nêu vấn đề, hồ sơ làm căn cứ, ảnh hưởng; nguyên nhân đã xác định hoặc phần cần xác minh; phương án đề xuất, lý do lựa chọn và rủi ro nếu chậm.]</p></section><section><h3>III. Kế hoạch và kiến nghị</h3><p class="reports-placeholder">[Quyết định hoặc công việc cần thực hiện; phạm vi và thẩm quyền; đơn vị chủ trì, phối hợp; thời hạn có căn cứ; kinh phí, nguồn và trạng thái dự toán; sản phẩm, chỉ tiêu hiệu quả, người kiểm tra và thời điểm kiểm tra.]</p></section><p class="reports-completion-note">Nhận định và kế hoạch chưa được hoàn thiện hoặc phê duyệt trong bản tổng hợp này. Đơn vị bổ sung các phần trong ngoặc vuông tại tệp Word, đối chiếu hồ sơ nguồn trước khi trình.</p></div>`;
}
function reportsScope(result,filters=ReportsView.filters){
  const department=(result.options?.departments||[]).find(item=>(item.id||'__MISSING__')===filters.department_id);
  const departmentName=department?.name||(filters.department_id==='__MISSING__'?'Chưa liên kết khoa':filters.department_id);
  return [filters.site||'Tất cả cơ sở được phép',filters.department_id?departmentName:'Tất cả khoa được phép',filters.q?'Tìm kiếm: '+filters.q:''].filter(Boolean).join(' · ');
}
function reportsMetrics(result){
  return `<dl class="reports-metrics">${result.metrics.map(metric=>`<div class="reports-metric ${metric.value===null||metric.value===undefined?'is-missing':''}"><dt>${esc(metric.label)}</dt><dd>${esc(reportsCell(metric.value))}${metric.value!==null&&metric.value!==undefined&&metric.unit?` <small>${esc(metric.unit)}</small>`:''}<span class="reports-metric-definition">${esc(metric.definition||'')}</span></dd></div>`).join('')}</dl>`;
}
function reportsOptions(options,value,empty){
  const label=id=>id==='__MISSING__'?'Chưa liên kết khoa':id;
  const entries=options.map(item=>typeof item==='string'?{id:item,name:label(item)}:{id:item.id||'__MISSING__',name:item.name||label(item.id)||'Chưa liên kết khoa'});
  const retained=value&&!entries.some(item=>item.id===value);
  return `<option value="">${esc(empty)}</option>${retained?`<option selected value="${esc(value)}">Đang lọc: ${esc(label(value))}</option>`:''}${entries.map(item=>`<option value="${esc(item.id)}" ${item.id===value?'selected':''}>${esc(item.name)}</option>`).join('')}`;
}
function reportsFilterForm(result){
  const f=ReportsView.filters,options=result?.options||{sites:[],departments:[]};
  return `<form id="reports-filters" class="reports-filters" aria-label="Chọn mẫu và phạm vi báo cáo"><label class="reports-template-field">Mẫu báo cáo<select name="report" id="reports-template"><option value="summary" ${f.report==='summary'?'selected':''}>Tổng hợp bảy nhóm</option><optgroup label="Báo cáo chi tiết">${REPORT_TEMPLATES.map(item=>`<option value="${item.id}" ${item.id===f.report?'selected':''}>${item.code} · ${esc(item.label)}</option>`).join('')}</optgroup></select></label><label>Từ ngày (bắt buộc)<input name="from" type="date" value="${esc(f.from)}" required></label><label>Đến ngày (bắt buộc)<input name="to" type="date" value="${esc(f.to)}" required></label><label>Cơ sở<select name="site">${reportsOptions(options.sites||[],f.site,'Tất cả cơ sở được phép')}</select></label><label>Khoa sử dụng<select name="department_id">${reportsOptions(options.departments||[],f.department_id,'Tất cả khoa được phép')}</select></label><label class="reports-search-field">Tìm thiết bị hoặc hồ sơ<input name="q" type="search" value="${esc(f.q)}" placeholder="Mã máy, tên, model hoặc mã hồ sơ" maxlength="200" autocomplete="off"></label><div class="reports-filter-actions"><button type="submit" class="btn primary">Xem báo cáo</button><button type="button" class="btn secondary" id="reports-reset">Xóa bộ lọc</button></div><p class="reports-filter-note">Kỳ báo cáo theo ngày Việt Nam (UTC+7). Mỗi mẫu ghi rõ chỉ tiêu theo kỳ hoặc tại thời điểm trích xuất.</p></form>`;
}
function reportsNotes(result){
  const missing=result.missing_metrics||[];
  const sections=result.report==='summary'?`<details><summary>Căn cứ theo từng nhóm</summary>${result.sections.map(section=>`<div class="reports-section-basis"><h4>${esc(section.title)}</h4><p>${esc(section.basis||'')}</p><ul>${(section.notes||[]).map(note=>`<li>${esc(note)}</li>`).join('')}</ul>${(section.missing_metrics||[]).map(item=>`<p><strong>${esc(item.label)}:</strong> ${esc(item.reason)}</p>`).join('')}</div>`).join('')}</details>`:'';
  return `<section class="reports-method"><details><summary>Phạm vi và cách tính</summary><p>${esc(result.basis||'')}</p><ul>${(result.notes||[]).map(note=>`<li>${esc(note)}</li>`).join('')}</ul></details>${missing.length?`<details class="reports-missing"><summary>Chỉ tiêu chưa đủ dữ liệu (${missing.length})</summary><dl>${missing.map(item=>`<div><dt>${esc(item.label)}</dt><dd>${esc(item.reason)}</dd></div>`).join('')}</dl></details>`:''}${sections}</section>`;
}
function reportsDocument(result,filters){
  const template=reportsTemplate(result.report),summary=result.report==='summary';
  const heading=`<header class="reports-print-heading">${summary?'<p>[CƠ QUAN CHỦ QUẢN]</p><p>[ĐƠN VỊ BÁO CÁO]</p>':''}<h1>${esc(result.title)}</h1><p>Mẫu quản trị nội bộ · ${esc(template?.code||'')} · Phiên bản ${esc(result.report_version||'')}</p><p>Kỳ báo cáo: ${esc(reportsCell(result.period?.from,'from'))} – ${esc(reportsCell(result.period?.to,'to'))}</p><p>${esc(reportsScope(result,filters))}</p><p>Trích xuất: ${esc(recordTime(result.generated_at))} · ${esc(result.timezone||'UTC+7')}</p></header>`;
  if(summary)return `<article class="reports-print-document reports-print-summary-document">${heading}<p>${esc(result.basis||'')}</p><h2>I. Tình hình quản lý và sử dụng thiết bị y tế</h2>${reportsSummaryTable(result,true)}<section class="reports-print-notes"><h2>Giới hạn số liệu</h2><ul>${(result.notes||[]).map(note=>`<li>${esc(note)}</li>`).join('')}</ul></section>${reportsPreparation()}<div class="reports-print-recipient"><p><strong>Nơi nhận:</strong> [Cơ quan, người nhận báo cáo]</p><p><strong>[CHỨC VỤ NGƯỜI KÝ CÓ THẨM QUYỀN]</strong><br>[Họ và tên]</p></div></article>`;
  return `<article class="reports-print-document">${heading}<p class="reports-print-limit">Bản chi tiết theo bộ lọc; số liệu và tình trạng hồ sơ không thay thế kết luận chuyên môn hoặc quyết định phê duyệt.</p><section class="reports-print-summary"><h2>I. Tổng hợp</h2>${reportsMetrics(result)}<p>${esc(result.basis||'')}</p></section><section><h2>II. Chi tiết</h2>${reportsTable(result,true)}</section><section class="reports-print-notes"><h2>III. Phạm vi dữ liệu</h2><ul>${(result.notes||[]).map(note=>`<li>${esc(note)}</li>`).join('')}</ul>${(result.missing_metrics||[]).map(item=>`<p><strong>${esc(item.label)}:</strong> ${esc(item.reason)}</p>`).join('')}</section></article>`;
}
function reportsValidate(result,report){
  if(!result||result.report!==report||!Array.isArray(result.rows)||!Array.isArray(result.columns)||!Array.isArray(result.metrics)||!Number.isSafeInteger(result.total)||result.total<0)throw new Error('Nội dung báo cáo chưa đầy đủ. Vui lòng tải lại.');
  if(report==='summary'&&(result.total!==7||result.rows.length!==7||!Array.isArray(result.sections)||result.sections.length!==7||result.sections.some((section,index)=>section?.report!==REPORT_TEMPLATES[index].id||!Array.isArray(section.metrics)||!Array.isArray(section.notes)||!Array.isArray(section.missing_metrics))))throw new Error('Báo cáo tổng hợp chưa đủ bảy nhóm hoặc thiếu căn cứ dữ liệu. Vui lòng tải lại.');
  return result;
}
async function reportsPrint(){
  if(ReportsView.printing||ReportsView.busy||S.read_only||!can('registry_export'))return;
  const stamp=sessionStamp(),view=S.viewSeq,seq=ReportsView.seq,filters={...ReportsView.filters};
  const current=()=>sessionMatches(stamp)&&view===S.viewSeq&&seq===ReportsView.seq&&S.page==='reports';
  const button=$('#reports-print'),status=$('#reports-export-status');
  ReportsView.printing=true;button.disabled=true;status.textContent='Đang chuẩn bị toàn bộ báo cáo để in…';
  try{
    const result=reportsValidate(await api('/api/reports/print?'+reportsParams(filters)),filters.report);
    if(!current())return;
    if(result.rows.length!==result.total)throw new Error('Bản in chưa đủ các dòng trong phạm vi đã chọn. Vui lòng thử lại hoặc thu hẹp phạm vi.');
    const slot=document.getElementById('reports-print-pages');
    slot.innerHTML=reportsDocument(result,filters);
    status.textContent='Đã chuẩn bị '+reportsCell(result.total)+' dòng cho bản in.';
    document.body.classList.add('printing-reports');
    try{window.print();}finally{document.body.classList.remove('printing-reports');slot.innerHTML='';}
  }catch(error){if(current()){status.textContent=error.message;status.setAttribute('role','alert');}}
  finally{if(current()){ReportsView.printing=false;button.disabled=false;}}
}
function reportsBind(result=null){
  const form=$('#reports-filters');
  const apply=()=>{if(ReportsView.busy)return;ReportsView.filters=reportsFilters(Object.fromEntries(new FormData(form)));ReportsView.offset=0;reportsRemember();return reportsPage();};
  form.onsubmit=event=>{event.preventDefault();return apply();};
  $('#reports-template').onchange=apply;
  $('#reports-reset').onclick=()=>{if(ReportsView.busy)return;const report=ReportsView.filters.report;ReportsView.filters={...reportsDefaults(),report};ReportsView.offset=0;reportsRemember();return reportsPage();};
  $('#reports-refresh').onclick=()=>{if(!ReportsView.busy)return reportsPage();};
  if(!result)return;
  if(result.report!=='summary'){
    $('#reports-prev').onclick=()=>{if(ReportsView.busy||ReportsView.offset===0)return;ReportsView.offset=Math.max(0,ReportsView.offset-(result.limit||50));reportsRemember();return reportsPage();};
    $('#reports-next').onclick=()=>{if(ReportsView.busy||result.offset+result.rows.length>=result.total)return;ReportsView.offset=(result.offset||0)+(result.limit||50);reportsRemember();return reportsPage();};
  }
  document.querySelectorAll('[data-reports-report]').forEach(button=>button.onclick=()=>{
    if(ReportsView.busy||!REPORT_TEMPLATES.some(template=>template.id===button.dataset.reportsReport))return;
    ReportsView.filters={...ReportsView.filters,report:button.dataset.reportsReport};ReportsView.offset=0;reportsRemember();return reportsPage();
  });
  document.querySelectorAll('[data-reports-device]').forEach(button=>button.onclick=()=>registryDetail(button.dataset.reportsDevice).catch(error=>toast(error.message,true)));
  if(!S.read_only&&can('registry_export')){
    const filters={...ReportsView.filters};
    bindListExcel($('#reports-excel'),['/api/reports/export',filters,'bao-cao-'+filters.report+'-'+filters.from+'-'+filters.to],result.total);
    if(result.report==='summary')bindDownload($('#reports-word'),'/api/reports/export?'+new URLSearchParams({...filters,format:'docx'}),'bao-cao-tong-hop-'+filters.from+'-'+filters.to+'.docx');
    $('#reports-print').onclick=reportsPrint;
  }
}
function reportsBody(result){
  if(result.report==='summary')return `${result.sections.some(section=>section.missing_metrics.length)?'<p class="reports-data-warning" role="note">Một số chỉ tiêu chưa đủ dữ liệu. Giữ nguyên trạng thái chưa xác định; xem lý do tại “Căn cứ theo từng nhóm”.</p>':''}<section class="reports-detail reports-summary"><div class="reports-detail-heading"><h3>I. Tình hình quản lý và sử dụng thiết bị y tế</h3><p>Đủ 7 nhóm trong cùng phạm vi</p></div>${reportsSummaryTable(result)}</section>${reportsPreparation()}${reportsNotes(result)}`;
  return `${reportsMetrics(result)}<section class="reports-detail"><div class="reports-detail-heading"><h3>Chi tiết báo cáo</h3><p role="status">Hiển thị ${result.rows.length?(result.offset||0)+1:0}–${result.rows.length?(result.offset||0)+result.rows.length:0} / <strong>${esc(reportsCell(result.total))}</strong> dòng</p></div>${reportsTable(result)}<nav class="reports-pagination" aria-label="Phân trang báo cáo"><button type="button" class="btn secondary" id="reports-prev" ${result.offset?'':'disabled'}>Trang trước</button><span>Trang ${Math.floor((result.offset||0)/(result.limit||50))+1} / ${Math.max(1,Math.ceil(result.total/(result.limit||50)))}</span><button type="button" class="btn secondary" id="reports-next" ${(result.offset||0)+result.rows.length<result.total?'':'disabled'}>Trang sau</button></nav></section>${reportsNotes(result)}`;
}
async function reportsPage(){
  if(typeof cancelDownloads==='function')cancelDownloads();
  const stamp=sessionStamp(),actor=S.current?.id,view=S.viewSeq=(S.viewSeq||0)+1;
  if(ReportsView.actor!==actor||ReportsView.epoch!==stamp.epoch){reportsReset();ReportsView.actor=actor;ReportsView.epoch=stamp.epoch;ReportsView.filters=reportsDefaults();}
  const saved=history.state;
  if(saved?.cmmsPage==='reports'&&saved.reportsActor===actor&&saved.reportsEpoch===stamp.epoch){
    ReportsView.filters=reportsFilters(saved.reportsFilters);ReportsView.offset=Number.isSafeInteger(saved.reportsOffset)&&saved.reportsOffset>=0?saved.reportsOffset:0;
  }
  if(ReportsView.filters.report==='summary')ReportsView.offset=0;
  const seq=++ReportsView.seq,filters={...ReportsView.filters};
  const current=()=>sessionMatches(stamp)&&actor===S.current?.id&&view===S.viewSeq&&seq===ReportsView.seq&&S.page==='reports';
  ReportsView.busy=true;ReportsView.printing=false;ReportsView.response=null;
  const heading=`<header class="reports-heading"><div><p class="reports-eyebrow">THEO DÕI VÀ CẢI TIẾN</p><h1>Báo cáo</h1><p>Tổng hợp bảy nhóm, tra cứu chi tiết và xuất báo cáo theo kỳ.</p></div><button type="button" id="reports-refresh" class="btn secondary">Làm mới</button></header>`;
  $('#main').innerHTML=`<div class="reports-screen">${heading}<section class="reports-loading" aria-busy="true" role="status"><span class="reports-loading-mark" aria-hidden="true"></span>Đang tổng hợp báo cáo theo kỳ và phạm vi của bạn…</section></div>`;
  try{
    const result=reportsValidate(await api('/api/reports?'+reportsParams(filters,true)),filters.report);
    if(!current())return;
    if(ReportsView.offset&&ReportsView.offset>=result.total){ReportsView.offset=0;reportsRemember();return reportsPage();}
    ReportsView.response=result;ReportsView.offset=result.offset||0;ReportsView.busy=false;
    const template=reportsTemplate(result.report),allowed=!S.read_only&&can('registry_export');
    const outputs=allowed?`<div class="reports-output-actions">${result.report==='summary'?'<button type="button" id="reports-word" class="btn primary" title="Xuất Word tổng hợp theo bộ lọc đã áp dụng">Word tổng hợp</button>':''}<button type="button" id="reports-excel" class="btn secondary">Xuất Excel</button><button type="button" id="reports-print" class="btn secondary">In / Lưu PDF</button><span id="reports-export-status" role="status" aria-live="polite"></span></div>`:'';
    $('#main').innerHTML=`<div class="reports-screen">${heading}<section class="reports-filter-panel">${reportsFilterForm(result)}</section><section class="reports-content" aria-labelledby="reports-title"><header class="reports-result-heading"><div><p class="reports-template-code">${esc(template.code)} · MẪU QUẢN TRỊ NỘI BỘ</p><h2 id="reports-title">${esc(result.title)}</h2><p>${esc(reportsScope(result))}</p><p>Kỳ báo cáo: ${esc(reportsCell(result.period?.from,'from'))} – ${esc(reportsCell(result.period?.to,'to'))}</p><p class="reports-generated">Trích xuất ${esc(recordTime(result.generated_at))} · ${esc(result.timezone||'UTC+7')}</p>${allowed?'<p class="reports-export-note">Xuất tệp sẽ cập nhật số liệu tại thời điểm xuất.</p>':''}</div>${outputs}</header><p class="reports-basis">${esc(result.basis||'')}</p>${reportsBody(result)}</section></div><section id="reports-print-pages" class="reports-print"></section><p class="reports-manual-print">Để in đầy đủ báo cáo theo bộ lọc và quyền xuất, trở về màn hình và chọn “In / Lưu PDF”.</p>`;
    reportsBind(result);
  }catch(error){
    if(!current())return;
    ReportsView.busy=false;ReportsView.response=null;
    $('#main').innerHTML=`<div class="reports-screen">${heading}<section class="reports-filter-panel">${reportsFilterForm(null)}</section><section class="reports-error" role="alert"><h2>${error.status===403?'Phạm vi truy cập đã thay đổi':'Chưa tải được báo cáo'}</h2><p>${esc(error.message)}</p><p>Kiểm tra bộ lọc hoặc bấm Làm mới để thử lại.</p></section></div>`;
    reportsBind();
  }
}
