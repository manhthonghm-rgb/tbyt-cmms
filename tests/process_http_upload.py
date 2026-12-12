"""Independent HTTP upload process with a real overlap barrier, synthetic bytes only."""
import http.client
import json
import sys
import time
from pathlib import Path
from urllib.parse import quote

port,device,actor,index,coord=sys.argv[1:6];port=int(port);coord=Path(coord)
def request(path,body=None,headers=None):
    c=http.client.HTTPConnection('127.0.0.1',port,timeout=20)
    c.request('POST' if body is not None else 'GET',path,body=body,headers=headers or {})
    r=c.getresponse();data=r.read();values=dict(r.getheaders());c.close()
    if r.status>=400:raise RuntimeError(str(r.status)+data.decode())
    return json.loads(data),values
bootstrap,_=request('/api/bootstrap')
session,headers=request('/api/session',json.dumps({'actor_id':actor}),{'Content-Type':'application/json','X-CSRF-Token':bootstrap['csrf']})
meta={'simulation_ack':True,'request_key':'PROCESS-HTTP-'+index,'file_name':'process-'+index+'.txt',
      'classification':'DOCUMENT','title':'SYNTHETIC HTTP CONCURRENCY','metadata':{'source_ref':'MOCK_ONLY'},
      'devices':[{'device_id':device,'expected_revision':1}]}
size=2*1024*1024;c=http.client.HTTPConnection('127.0.0.1',port,timeout=20)
c.putrequest('POST','/api/registry/upload-stream')
for k,v in {'Content-Type':'application/octet-stream','X-CSRF-Token':session['csrf'],
            'Cookie':headers['Set-Cookie'].split(';')[0],'X-Attachment-Metadata':quote(json.dumps(meta)),
            'Content-Length':str(size)}.items():c.putheader(k,v)
c.endheaders();(coord/(index+'.ready')).write_text(str(time.time()),'ascii')
until=time.monotonic()+15
while not (coord/'go').exists():
    if time.monotonic()>until:raise TimeoutError('Synthetic HTTP barrier')
    time.sleep(.02)
for _ in range(size//16384):c.send(b'H'*16384);time.sleep(.002)
r=c.getresponse();data=r.read();c.close()
if r.status!=202:raise RuntimeError(str(r.status)+data.decode())
(coord/(index+'.result')).write_bytes(data)
