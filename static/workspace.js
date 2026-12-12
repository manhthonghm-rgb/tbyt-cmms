'use strict';
// Presentation only: move live nodes, never serialize a payload or invoke a writer.
const workspaceState={drafts:new Map(),draft:new WeakMap(),views:new Map(),borrowed:new Map(),seq:0};
function workspaceKey(key){return JSON.stringify([APP_MOUNT,S.current?.id,key]);}
function workspaceKeep(node){
  const d=workspaceState.draft.get(node);if(!d||d.root.querySelector('input[type=password]'))return;
  workspaceState.drafts.set(d.key,{...d,children:[...d.root.childNodes]});
}
function workspaceHold(node,key,state,root=node){workspaceState.draft.set(node,{key:workspaceKey(key),state,root});}
function workspaceRestore(node,key,root=node){
  const d=workspaceState.drafts.get(workspaceKey(key));if(!d){
    // A cached body must not remain the live body that another record overwrites.
    if(workspaceState.draft.has(node)&&root!==node)root.replaceChildren(...[...root.childNodes].map(child=>child.cloneNode(true)));
    return null;
  }
  root.replaceChildren(...d.children);workspaceState.draft.set(node,{...d,root});return d.state;
}
function workspaceForget(node){const d=workspaceState.draft.get(node);if(d)workspaceState.drafts.delete(d.key);workspaceState.draft.delete(node);}
function workspaceLayout(node){
  const root=node.querySelector(':scope > form')||node;
  if(!root.querySelector(':scope > .workspace-body')){
    const body=document.createElement('div');body.className='workspace-body';
    const head=root.querySelector(':scope > .dialog-head'),foot=root.querySelector(':scope > .dialog-foot');
    for(const child of [...root.childNodes])if(child!==head&&child!==foot)body.append(child);
    if(head)head.after(body);else root.prepend(body);
  }
  const heading=node.querySelector('.dialog-head h2');
  if(heading){if(!heading.id)heading.id='workspace-title-'+(++workspaceState.seq);node.setAttribute('aria-labelledby',heading.id);heading.tabIndex=-1;}
  const head=node.querySelector('.dialog-head');
  if(head&&!head.querySelector('button')){const close=document.createElement('button');close.type='button';close.className='icon-button';close.setAttribute('aria-label','Đóng cửa sổ, giữ nội dung đang nhập');close.textContent='×';close.onclick=()=>workspaceClose(node);head.append(close);}
}
function workspaceOpen(node,kind='dialog'){
  workspaceLayout(node);node.classList.add('workspace-window');node.dataset.workspace=kind;
  if(!node.workspaceBound){
    node.workspaceBound=true;
    node.addEventListener('keydown',event=>{
      if(event.key!=='Tab')return;
      const controls=[...node.querySelectorAll('button,a[href],input,select,textarea,[tabindex]')].filter(n=>n.tabIndex>=0&&!n.matches(':disabled')&&n.getClientRects().length);
      const first=controls[0],last=controls.at(-1),active=document.activeElement;
      if(event.shiftKey&&(active===first||!controls.includes(active))){event.preventDefault();last?.focus();}
      else if(!event.shiftKey&&(active===last||!controls.includes(active))){event.preventDefault();first?.focus();}
    });
    node.addEventListener('cancel',()=>workspaceKeep(node));
    node.addEventListener('close',()=>{if(!node.open)workspaceFinish(node);});
  }
  if(!node.open){
    if(kind!=='dialog')for(const [other]of workspaceState.views)if(other!==node&&other.open&&other.dataset.workspace!=='dialog')workspaceClose(other);
    workspaceState.views.set(node,{opener:document.activeElement,x:scrollX,y:scrollY,page:S.page,url:location.href,historyState:history.state});node.showModal();
    if(kind!=='dialog')node.querySelector('.dialog-head h2')?.focus({preventScroll:true});
  }
}
function workspaceFinish(node){
      const view=workspaceState.views.get(node);workspaceState.views.delete(node);
      const borrowed=workspaceState.borrowed.get(node);if(borrowed){workspaceState.borrowed.delete(node);borrowed.restore();}
      if(view&&view.page===S.page){if(view.opener?.isConnected)view.opener.focus({preventScroll:true});window.scrollTo(view.x,view.y);}
}
function workspaceClose(node){workspaceKeep(node);if(node.open)node.close();workspaceFinish(node);}
function workspaceCloseAll(){for(const node of [...workspaceState.views.keys()].reverse())workspaceClose(node);}
function workspaceReset(){workspaceCloseAll();workspaceState.drafts.clear();workspaceState.draft=new WeakMap();}
function workspaceBorrow(content,title,opener,{detail=false,onClose,kind}={}){
  const id=detail?'workspace-detail-dialog':'workspace-action-dialog';let node=document.getElementById(id);
  if(!node){node=document.createElement('dialog');node.id=id;document.body.append(node);}
  if(node.open)return;
  const marker=document.createComment('workspace return position');content.before(marker);
  const wasHidden=content.hidden,wasSource=content.classList.contains('workspace-source');content.hidden=false;content.classList.remove('workspace-source');
  if(content.tagName==='DETAILS')content.open=true;
  node.replaceChildren();const head=document.createElement('header');head.className='dialog-head';const h=document.createElement('h2');h.textContent=title;head.append(h);
  const body=document.createElement('div');body.className='workspace-body';body.append(content);node.append(head,body);
  let observer;
  if(!detail){
    const foot=document.createElement('footer');foot.className='dialog-foot';const cancel=document.createElement('button');cancel.type='button';cancel.className='btn secondary';cancel.textContent='Đóng / giữ nội dung';cancel.onclick=()=>workspaceClose(node);
    const submit=document.createElement('button');submit.className='btn primary';submit.type='submit';foot.append(cancel,submit);node.append(foot);content.classList.add('workspace-borrowed');
    const sync=()=>{
      const forms=content.tagName==='FORM'?[content]:[...content.querySelectorAll('form')];
      const form=forms.filter(f=>f.getClientRects().length&&!f.hidden).at(-1),button=form?.querySelector('button.primary:not([type=button]),button:not([type])');
      submit.hidden=!button;if(!button)return;
      if(submit.textContent!==button.textContent)submit.textContent=button.textContent;submit.disabled=button.disabled;submit.setAttribute('form',form.id);
    };
    observer=new MutationObserver(sync);observer.observe(content,{subtree:true,childList:true,attributes:true,attributeFilter:['hidden','disabled','open']});node.workspaceSync=sync;
  }
  workspaceState.borrowed.set(node,{restore:()=>{observer?.disconnect();content.classList.remove('workspace-borrowed');content.hidden=wasHidden;if(wasSource)content.classList.add('workspace-source');if(marker.isConnected){marker.replaceWith(content);}else content.remove();content.querySelectorAll('input[type=password]').forEach(n=>n.value='');onClose?.();}});
  workspaceOpen(node,detail?'drawer':kind||(content.querySelectorAll('input,select,textarea').length>8?'wide':'dialog'));if(opener)workspaceState.views.get(node).opener=opener;node.workspaceSync?.();
}
function workspaceLaunch(content,title,toolbar){
  if(content.dataset.workspaceLaunch)return;content.dataset.workspaceLaunch='true';content.classList.add('workspace-source');
  const parent=content.parentElement,section=parent.tagName==='SECTION'?parent:parent.parentElement;
  if(section?.tagName==='SECTION'&&section.children.length===1&&(parent===section||parent.children.length===1))section.classList.add('workspace-source-panel');
  const button=document.createElement('button');button.type='button';button.className='btn secondary';button.textContent=title;button.dataset.workspaceLaunch=content.id||title;
  content.workspaceLauncher=button;button.onclick=()=>workspaceBorrow(content,title,button);(toolbar||content.parentNode).insertBefore(button,toolbar?null:content);
}
function workspaceUnlaunch(content){content.workspaceLauncher?.remove();delete content.workspaceLauncher;delete content.dataset.workspaceLaunch;content.classList.remove('workspace-source');}
function workspaceAccountActions(){
  const main=document.getElementById('main');if(!main||S.page!=='accounts')return;
  let toolbar=document.getElementById('account-workspace-actions');if(!toolbar){toolbar=document.createElement('div');toolbar.id='account-workspace-actions';toolbar.className='actions workspace-launches';main.querySelector('.page-head').after(toolbar);}
  main.querySelectorAll('section > .panel-body > details,#account-bulk-start > details').forEach(content=>workspaceLaunch(content,content.querySelector('summary').textContent,toolbar));
}
function workspacePolicyActions(){
  const main=document.getElementById('main');if(!main||S.page!=='policies')return;
  const toolbar=document.createElement('div');toolbar.className='actions workspace-launches';main.querySelector('.page-head').after(toolbar);
  for(const [id,title]of [['policy-propose','Soạn đề xuất có nguồn'],['policy-approve','Quyết định theo thẩm quyền'],['policy-source-upload','Tải tài liệu nguồn']]){const form=document.getElementById(id);if(form)workspaceLaunch(form,title,toolbar);}
}
function workspaceNotice(form,text){let node=form.querySelector('.workspace-status');if(!node){node=document.createElement('p');node.className='workspace-status mini-info';node.setAttribute('role','status');form.prepend(node);}node.textContent=text;node.scrollIntoView({block:'nearest'});}
function workspaceBack(event){
  const top=[...workspaceState.views.keys()].filter(n=>n.open).at(-1);if(!top)return false;
  // Back first closes the current workspace, retaining its page and live draft.
  const view=workspaceState.views.get(top);event.stopImmediatePropagation();history.pushState(view.historyState,'',view.url);workspaceClose(top);return true;
}
document.getElementById('actor')?.addEventListener('change',()=>{workspaceCloseAll();workspaceState.drafts.clear();},true);
