'use strict';
// All displayed instants and datetime-local inputs use Vietnam time, independent of browser settings.
function timeHasOffset(value){return typeof value==='string'&&value.includes('T')&&/(?:[zZ]|[+-]\d\d(?::?\d\d)?)$/.test(value);}
function normalizedOffset(value){return value.replace(/([+-]\d\d)$/, '$1:00');}
function validWallTime(value){
  const wall=value.replace(/(?:[zZ]|[+-]\d\d(?::?\d\d)?)$/,''),m=/^(\d{4}-\d\d-\d\d)T(\d\d):(\d\d)(?::(\d\d)(?:\.\d{1,9})?)?$/.exec(wall);
  if(!m||+m[2]>23||+m[3]>59||+(m[4]||0)>59)return false;
  const date=new Date(m[1]+'T00:00:00Z');return Number.isFinite(date.getTime())&&date.toISOString().slice(0,10)===m[1];
}
function recordTime(value){
  if(typeof value!=='string'||!/^\d{4}-\d\d-\d\dT\d\d:\d\d/.test(value))return value;
  if(value.endsWith(' (chưa rõ múi giờ)'))return value;
  if(!timeHasOffset(value))return value+' (chưa rõ múi giờ)';
  if(!validWallTime(value))return value;
  const instant=new Date(normalizedOffset(value));if(!Number.isFinite(instant.getTime()))return value;
  const formatter = recordTime.formatter ??= new Intl.DateTimeFormat('vi-VN', {
    timeZone:'Asia/Ho_Chi_Minh', day:'2-digit', month:'2-digit', year:'numeric',
    hour:'2-digit', minute:'2-digit', second:'2-digit', hourCycle:'h23'
  });
  return formatter.format(instant)+' (UTC+07:00)';
}
function displayRecordData(value,key=''){
  if(Array.isArray(value))return value.map(v=>displayRecordData(v,key));
  if(value&&typeof value==='object')return Object.fromEntries(Object.entries(value).map(([k,v])=>[k,displayRecordData(v,k)]));
  return ['at','time','as_of','valid_from','valid_to','valid_until'].includes(key)||/_at$|_on$/.test(key)?recordTime(value):value;
}
function utc7Input(value){
  if(!timeHasOffset(value)||!validWallTime(value))return '';
  const instant=new Date(normalizedOffset(value));return Number.isFinite(instant.getTime())?new Date(instant.getTime()+7*3600000).toISOString().slice(0,19):'';
}
function utc7ISO(value){
  if(!value)return null;
  const zoned=timeHasOffset(value);
  if(!validWallTime(value))throw Error('Ngày giờ UTC+7 không hợp lệ.');
  const instant=new Date(zoned?normalizedOffset(value):value+'+07:00');
  if(!Number.isFinite(instant.getTime()))throw Error('Ngày giờ UTC+7 không hợp lệ.');
  if(!zoned&&utc7Input(instant.toISOString()).slice(0,Math.min(value.length,19))!==value.slice(0,19))throw Error('Ngày giờ UTC+7 không hợp lệ.');
  return instant.toISOString();
}
function captureTimeInputs(form,values,saved={}){
  for(const node of form.querySelectorAll('input[type=datetime-local]')){
    if(node.type!=='datetime-local'||!Object.hasOwn(values,node.name))continue;
    values[node.name]=node.value?utc7ISO(node.value):'';
    if(node.value&&saved.legacy_times)delete saved.legacy_times[node.name];
  }
  saved.time_input_zone='Asia/Ho_Chi_Minh';return values;
}
function restoreTimeInput(node,value,saved={}){
  if(!value){node.value='';return;}
  if(timeHasOffset(value)){node.value=utc7Input(value);return;}
  if(saved.time_input_zone==='Asia/Ho_Chi_Minh'){node.value=value;return;}
  // Older browser drafts recorded wall time without the browser zone. Keep, never reinterpret it.
  saved.legacy_times??={};saved.legacy_times[node.name]=value;node.value='';
}
function timeDraftNotice(saved){
  const originals=Object.values(saved.legacy_times||{});
  return originals.length?'Bản nháp cũ có thời gian chưa rõ múi giờ. Giá trị gốc được giữ: '+originals.join('; ')+'. Chỉ nhập lại theo UTC+7 khi có căn cứ.':'';
}
