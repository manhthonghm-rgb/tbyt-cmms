'use strict';
// Keep simple list tables readable at narrow widths. Complex grids retain their scroll region.
(()=>{
  const owned=new WeakMap(),tracked=new Set(),prepared=new WeakSet();let serial=0,scheduled=false;
  const header=document.querySelector('.workspace-header');
  const resize=new ResizeObserver(entries=>{
    for(const entry of entries){
      if(entry.target===header && entry.borderBoxSize[0]?.blockSize){
        document.documentElement.style.setProperty('--workspace-header-height',entry.borderBoxSize[0].blockSize+'px');
      }
    }
    schedule();
  });
  if(header)resize.observe(header,{box:'border-box'});
  function prepare(table){
    if(prepared.has(table))return;
    prepared.add(table);
    const header=table.tHead?.rows;
    if(header?.length!==1||table.matches('.department-monthly-table,.inspection-table,.registry-list-table,.reports-table'))return;
    const headings=[...header[0].cells];
    if(headings.some(cell=>cell.colSpan!==1||cell.rowSpan!==1))return;
    const rows=[...table.tBodies].flatMap(body=>[...body.rows]);
    if(rows.some(row=>row.cells.length!==headings.length&&row.cells.length!==1))return;
    if(rows.some(row=>row.cells.length>1&&[...row.cells].some(cell=>cell.colSpan!==1||cell.rowSpan!==1)))return;
    const labels=headings.map(cell=>cell.textContent.trim());
    table.classList.add('ui-responsive-table');
    table.setAttribute('role','table');
    table.tHead.setAttribute('role','rowgroup');
    header[0].setAttribute('role','row');
    headings.forEach(cell=>cell.setAttribute('role','columnheader'));
    for(const body of table.tBodies)body.setAttribute('role','rowgroup');
    for(const row of rows){
      row.setAttribute('role','row');
      [...row.cells].forEach((cell,i)=>{
        cell.setAttribute('role',cell.tagName==='TH'?'rowheader':'cell');
        if(row.cells.length===headings.length&&cell.dataset.label!==labels[i])cell.dataset.label=labels[i];
      });
    }
  }
  function update(){
    scheduled=false;
    for(const wrap of tracked)if(!wrap.isConnected){resize.unobserve(wrap);tracked.delete(wrap);}
    for(const wrap of document.querySelectorAll('#main .table-wrap,#main .reports-table-wrap,dialog .table-wrap')){
      const table=wrap.querySelector('table');if(!table)continue;
      prepare(table);
      if(!tracked.has(wrap)){tracked.add(wrap);resize.observe(wrap);}
      const overflow=wrap.scrollWidth>wrap.clientWidth+1;wrap.classList.toggle('ui-table-overflow',overflow);
      let state=owned.get(wrap);
      if(overflow){
        if(!state){
          const hint=document.createElement('p');hint.className='ui-table-hint';hint.id='ui-table-hint-'+(++serial);
          hint.textContent='Cuộn ngang để xem đủ cột. Khi chọn bảng, dùng phím ← → để di chuyển.';
          state={hint,tab:wrap.getAttribute('tabindex'),role:wrap.getAttribute('role'),label:wrap.getAttribute('aria-label'),description:wrap.getAttribute('aria-describedby')};owned.set(wrap,state);
        }
        if(!state.hint.isConnected)wrap.before(state.hint);
        if(state.tab===null)wrap.tabIndex=0;
        if(state.role===null)wrap.setAttribute('role','region');
        if(state.label===null)wrap.setAttribute('aria-label',(table.caption?.textContent||wrap.closest('section')?.querySelector('h2')?.textContent||document.querySelector('#main h1')?.textContent||'Bảng dữ liệu').trim());
        wrap.setAttribute('aria-describedby',[state.description,state.hint.id].filter(Boolean).join(' '));
      }else if(state){
        state.hint.remove();
        for(const [name,value]of [['tabindex',state.tab],['role',state.role],['aria-label',state.label],['aria-describedby',state.description]])if(value===null)wrap.removeAttribute(name);else wrap.setAttribute(name,value);
        owned.delete(wrap);
      }
    }
  }
  function schedule(){if(!scheduled){scheduled=true;requestAnimationFrame(update);}}
  new MutationObserver(schedule).observe(document.body,{childList:true,subtree:true});
  window.addEventListener('resize',schedule,{passive:true});schedule();
})();
