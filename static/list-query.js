'use strict';
// All numbers come from the owning scoped server query; no client-side row cap.
function queryField(name,label,value='',type='text'){return `<label class="field">${esc(label)}<input name="${esc(name)}" type="${esc(type)}" value="${esc(value||'')}"></label>`;}
function querySelect(name,label,options,value='',empty='Tất cả trong phạm vi'){
  const entries=options.map(o=>typeof o==='string'?{value:o,label:o}:{value:o.value??o.id,label:o.label??o.name??o.id});
  const retained=value!==''&&value!==null&&value!==undefined&&!entries.some(o=>String(o.value)===String(value));
  return `<label class="field">${esc(label)}<select name="${esc(name)}"><option value="">${esc(empty)}</option>${retained?`<option value="${esc(value)}" selected>Đang lọc: ${esc(value)} · không còn trong lựa chọn hiện tại</option>`:''}${entries.map(o=>`<option value="${esc(o.value)}" ${String(value)===String(o.value)?'selected':''}>${esc(o.label)}</option>`).join('')}</select></label>`;
}
function queryValues(form){return Object.fromEntries([...new FormData(form)].filter(([,v])=>v!==''));}
function queryPager(page,prefix){
  const rows=page.rows||page.devices||[],total=page.total??page.count??rows.length,offset=page.offset||0,limit=page.limit||50;
  return `<div class="toolbar query-pager" aria-label="Phân trang"><p id="${prefix}-query-status" role="status"><strong>${Number(total).toLocaleString('vi')}</strong> kết quả theo bộ lọc và quyền${page.scoped_total===undefined?'':` / ${Number(page.scoped_total).toLocaleString('vi')} trong phạm vi trước lọc`} · Hiển thị ${rows.length?offset+1:0}–${rows.length?offset+rows.length:0}</p><button id="${prefix}-prev" class="btn secondary" ${offset?'':'disabled'}>Trang trước</button><span>Trang ${Math.floor(offset/limit)+1} / ${Math.max(1,Math.ceil(total/limit))}</span><button id="${prefix}-next" class="btn secondary" ${page.next_offset===null||page.next_offset===undefined?'disabled':''}>Trang sau</button></div>`;
}
function queryBindPager(page,prefix,change,excel){
  document.querySelectorAll('.query-advanced').forEach(group=>{if([...group.querySelectorAll('input,select')].some(n=>n.value))group.open=true;});
  const previous=document.getElementById(prefix+'-prev'),next=document.getElementById(prefix+'-next');
  if(previous)previous.onclick=()=>change(Math.max(0,(page.offset||0)-(page.limit||50)));
  if(next)next.onclick=()=>{if(page.next_offset!==null&&page.next_offset!==undefined)change(page.next_offset);};
  if(excel&&previous?.parentElement&&!S.read_only){
    const button=document.createElement('button');
    button.id=prefix+'-xlsx-export';
    button.type='button';button.className='btn secondary';button.textContent='Xuất Excel';
    previous.before(button);
    bindListExcel(button,excel,page.total??page.count??page.rows?.length);
  }
}
function bindListExcel(button,[url,filters,name],total){
  const path=()=>url+'?'+new URLSearchParams({...(typeof filters==='function'?filters():filters),format:'xlsx'});
  bindDownload(button,path,name+'.xlsx',{empty:total===0});
}
function queryEmpty(columns,text='Không có kết quả phù hợp trong phạm vi quyền hiện tại.'){return `<tr><td colspan="${columns}"><p class="empty mini">${esc(text)}</p></td></tr>`;}
async function queryLoad(prefix,operation){
  const view=S.viewSeq,actor=S.current?.id,main=document.getElementById('main');
  let status=document.getElementById(prefix+'-query-status');const hasPrevious=!!status;
  if(!status&&main){main.innerHTML='';status=document.createElement('p');status.id=prefix+'-query-status';main.prepend(status);}
  main?.setAttribute('aria-busy','true');if(status){status.setAttribute('role','status');status.textContent='Đang tải kết quả theo bộ lọc và quyền…';}
  for(const id of [prefix+'-prev',prefix+'-next',prefix+'-export',prefix+'-xlsx-export',...(prefix==='book'?['book-labels']:[])]){const n=document.getElementById(id);if(n)n.disabled=true;}
  try{return await operation();}
  catch(error){if(view===S.viewSeq&&actor===S.current?.id&&status?.isConnected){status.setAttribute('role','alert');status.textContent='Chưa tải được kết quả: '+error.message+(hasPrevious?' Đang giữ kết quả trước; thử lại hoặc xóa lọc.':' Chưa có kết quả cho màn hình này; mở lại menu để thử lại.')+' Chưa xuất dữ liệu từ truy vấn lỗi.';}throw error;}
  finally{if(view===S.viewSeq&&actor===S.current?.id)main?.setAttribute('aria-busy','false');}
}

function querySearchSelect(select){
  const options=[...select.querySelectorAll('option')].map(n=>({value:n.value,label:n.textContent,disabled:n.disabled}));
  if(options.length<=51)return;
  const label=document.createElement('label');label.className='field';label.textContent='Tìm thiết bị theo tên, mã hoặc serial';
  const search=document.createElement('input');search.type='search';search.disabled=select.disabled;search.setAttribute('autocomplete','off');label.append(search);select.closest('label').before(label);
  const status=document.createElement('p');status.className='mini-info';status.setAttribute('role','status');select.closest('label').after(status);
  const fold=value=>value.toLocaleLowerCase('vi').normalize('NFD').replace(/[\u0300-\u036f]/g,'').replaceAll('đ','d');
  for(const option of options)option.searchLabel=fold(option.label);
  search.oninput=()=>{
    if(select.disabled)return;
    const value=select.value,q=fold(search.value.trim()),matching=options.filter(o=>o.value&&o.searchLabel.includes(q));
    const visible=new Set(matching);
    select.innerHTML=options.filter(o=>!o.value||o.value===value||visible.has(o)).map(o=>'<option value="'+esc(o.value)+'" '+(o.disabled?'disabled':'')+'>'+esc(o.label)+'</option>').join('');select.value=value;
    status.textContent=matching.length+' thiết bị phù hợp. '+(value?'Giữ thiết bị đang chọn; đổi tại danh sách bên dưới.':'Chưa chọn thiết bị.');
  };
  search.oninput();
}
