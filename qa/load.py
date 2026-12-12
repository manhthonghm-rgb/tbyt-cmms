"""Synthetic HTTP load on a new local server with no external clients."""
from concurrent.futures import ThreadPoolExecutor
from http.cookiejar import CookieJar
import json
import math
from pathlib import Path
from statistics import median
from tempfile import TemporaryDirectory
from threading import Barrier, Thread
from time import perf_counter
from urllib.error import HTTPError
from urllib.request import Request, build_opener, HTTPCookieProcessor, ProxyHandler

from app import make_handler
from cmms.db import connect, verify_audit
from cmms.deployment import OperationalHTTPServer
from demo.seed import PASSWORD, seed

ROUTES = ('/api/registry/page?include_finance=0','/api/dashboard?view=requests','/api/registry/summary')

def request(client, base, path, data=None, csrf=None):
    headers = {'Content-Type':'application/json'}
    if csrf:
        headers['X-CSRF-Token'] = csrf
    req = Request(base+path,json.dumps(data).encode() if data else None,headers)
    with client.open(req, timeout=30) as r:
        if r.status!=200 or 'no-store' not in r.headers.get('Cache-Control',''):
            raise ValueError((r.status,path,'Response protection'))
        return json.load(r)

def run(n, rounds=3):
    with TemporaryDirectory(prefix='CMMS_OP_FIXTURE_CONTRACTS_') as tmp:
        f=seed(Path(tmp))
        handler=make_handler(f['db'],storage=f['storage'],inspection_objects_trial=True)
        with OperationalHTTPServer(('127.0.0.1',0),handler) as server:
            base='http://127.0.0.1:'+str(server.server_port)
            thread=Thread(target=server.serve_forever,daemon=True)
            thread.start()
            try:
                clients=[]
                for i in range(n):
                    opener=build_opener(ProxyHandler({}),HTTPCookieProcessor(CookieJar()))
                    challenge=request(opener,base,'/api/bootstrap')
                    user='qa-reporter' if i%2 else 'qa-admin'
                    request(opener,base,'/api/session',{'username':user,'password':PASSWORD},challenge['csrf'])
                    clients.append(opener)
                barrier=Barrier(n,timeout=35)
                def worker(i):
                    values=[]
                    for j in range(rounds*len(ROUTES)):
                        path=ROUTES[(i+j)%len(ROUTES)]
                        barrier.wait()
                        start=perf_counter()
                        response=request(clients[i],base,path)
                        values.append((perf_counter()-start)*1000)
                        if not isinstance(response,dict) or not response or 'error' in response:
                            raise ValueError(path)
                        if path.startswith('/api/dashboard') and 'detail' not in response:
                            raise ValueError('Missing data')
                    return values
                start=perf_counter()
                with ThreadPoolExecutor(n) as pool:
                    times=sorted(t for row in pool.map(worker,range(n)) for t in row)
                elapsed=perf_counter()-start
                with connect(f['db']) as c:
                    if not verify_audit(c) or c.execute('PRAGMA foreign_key_check').fetchall():
                        raise ValueError('Integrity check failed')
                print(json.dumps({'sessions':n,'requests':len(times),'failures':0,
                    'median_ms':round(median(times),1),'p95_ms':round(times[math.ceil(.95*len(times))-1],1),
                    'max_ms':round(max(times),1),'elapsed_s':round(elapsed,2)}),flush=True)
            finally:
                server.shutdown()
                thread.join(5)

if __name__=='__main__':
    for n in (5,10):
        run(n)
