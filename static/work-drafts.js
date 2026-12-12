'use strict';
// A browser recovery copy, never an authorization, medical result or file store.
const workDraftMemory=new Map();
const workDraftDisabled=new WeakMap();
function workDraftOpen(module,entity){
  if(!S.current?.id)throw new Error('Đăng nhập lại để mở nội dung đang nhập.');
  const key='cmms-work-draft-v1:'+JSON.stringify([typeof APP_MOUNT==='string'?APP_MOUNT:'',!!S.operational,!!S.test_fixture,S.current.id,S.current.site??'',module,entity]);
  if(workDraftMemory.has(key))return workDraftMemory.get(key);
  let value;
  try{value=JSON.parse(localStorage.getItem(key));}catch(_){}
  if(!value||typeof value!=='object'||Array.isArray(value)||value.version!==1)value={version:1,values:{},pending:null};
  Object.defineProperty(value,'draftKey',{value:key});workDraftMemory.set(key,value);return value;
}
function workDraftKeep(saved){
  workDraftMemory.set(saved.draftKey,saved);
  try{
    const raw=JSON.stringify(saved,(key,value)=>typeof File!=='undefined'&&value instanceof File?undefined:value);
    localStorage.setItem(saved.draftKey,raw);saved.localSaveFailed=false;return true;
  }catch(_){saved.localSaveFailed=true;return false;}
}
function workDraftDone(saved){
  workDraftMemory.delete(saved.draftKey);
  try{localStorage.removeItem(saved.draftKey);}catch(_){}
}
function workDraftAttempt(saved,body){
  const wasUncertain=!!saved.pending;
  if(!saved.pending)saved.pending=body;
  saved.uncertain=true;workDraftKeep(saved);
  return {body:saved.pending,wasUncertain};
}
function workDraftFailed(saved,error,wasUncertain){
  // A first, definite rejection did not commit. An older unknown result is
  // not disproved by a later permission/conflict error: keep that exact key.
  if(!wasUncertain&&error.status&&error.status<500){saved.pending=null;saved.uncertain=false;}
  workDraftKeep(saved);
}
function workDraftNotice(saved){
  return saved.localSaveFailed?'Trình duyệt chưa lưu được bản khôi phục; giữ cửa sổ này mở để không mất nội dung.':saved.pending?'Yêu cầu trước chưa xác định kết quả. Thử lại đúng nội dung đã gửi; hệ thống chống ghi trùng.':'Nội dung đang nhập được giữ trong trình duyệt này theo tài khoản hiện tại.';
}
function workDraftLock(form,saved,busy=false){
  for(const node of form.querySelectorAll('input,textarea,select')){
    if(!workDraftDisabled.has(node))workDraftDisabled.set(node,!!node.disabled);
    node.disabled=workDraftDisabled.get(node)||busy||!!saved.pending;
  }
}
async function workFileDigest(file){
  if(file.size>8*1024*1024)throw new Error('Tệp tối đa 8 MiB.');
  const bytes=await file.arrayBuffer();if(bytes.byteLength!==file.size)throw new Error('Đọc tệp chưa đầy đủ: '+file.name);
  return [...new Uint8Array(await crypto.subtle.digest('SHA-256',bytes))].map(n=>n.toString(16).padStart(2,'0')).join('');
}
async function workUpload(saved,file,metadata,flow,current){
  const digest=file?await workFileDigest(file):null;if(!current())return null;
  let upload=saved.upload;
  if(upload&&!upload.result){
    const query=new URLSearchParams({device_id:upload.metadata.devices[0].device_id});
    const found=await api('/api/registry/upload-result/'+encodeURIComponent(upload.metadata.request_key)+'?'+query,undefined,flow);
    if(!current())return null;if(found.upload){if(found.upload.sha256!==upload.digest)throw new Error('Mã kiểm tra tệp đã nhận không khớp bản đang khôi phục. Giữ nội dung để đối soát.');upload.result=found.upload;workDraftKeep(saved);}
  }
  if(file&&(!upload||upload.digest!==digest)){
    upload=saved.upload={file,digest,metadata:{...metadata,request_key:crypto.randomUUID()}};workDraftKeep(saved);
  }
  if(!upload)return null;
  if(upload.result)return upload.result;
  if(file&&upload.digest===digest)upload.file=file;
  if(!upload.file)throw new Error('Máy chủ chưa xác nhận nhận đủ tệp. Chọn lại đúng tệp để tiếp tục cùng mã upload; nội dung nhập vẫn được giữ.');
  workDraftKeep(saved);upload.result=await uploadAttachment(upload.metadata,upload.file,flow);
  if(!current())return null;workDraftKeep(saved);return upload.result;
}
