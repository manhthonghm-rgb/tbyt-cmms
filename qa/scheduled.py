"""Exercise real scheduled export on an isolated native test image."""
import hashlib,http.client,io,json,os,secrets,shutil,sys,threading,time,zipfile
from datetime import datetime,timedelta,timezone
from pathlib import Path
from cmms.auth import Auth
from cmms.clean import create_empty
from cmms.backup_automation import write_private
from cmms.db import connect,verify_audit
from deploy import runtime as rt
if not Path('/.dockerenv').is_file() or sys.flags.optimize or any(rt.DATA.parent.iterdir()):
    raise SystemExit('Use an empty disposable Docker volume and Python assertions')
if {p.name for p in Path('/sys/class/net').iterdir()} != {'lo'}:
    raise SystemExit('Use --network none')
os.umask(0o077)
db=rt.DATA/'cmms.sqlite3'
assert not db.exists()
create_empty(db,tenant='cmms-operational',operational=True)
actor=Auth(db).bootstrap_admin('qa-scheduler','Demo QA',secrets.token_urlsafe(30)+'A7!')['actor_id']
secret=secrets.token_urlsafe(32)
now=datetime.now(timezone.utc)
settings={'version':1,'enabled':True,'actor_id':actor,'starts_on':str((now-timedelta(days=2)).date()),'machines':[{'id':'QA-SCHEDULER','actor_id':actor,'enabled':True,'token_sha256':hashlib.sha256(secret.encode()).hexdigest(),'expires_at':(now+timedelta(minutes=15)).isoformat()}]}
rt.prepare(True)
cfg=rt.AV/'schedule.json'
write_private(cfg,settings)
for f in Path('/prior/scanner/signatures').glob('*.cvd*'):
    shutil.copyfile(f,rt.AV/'signatures'/f.name)
s=rt.Runtime(threading.Event(),backup_export=True,backup_automation_config=cfg)
def get(path):
    c=http.client.HTTPConnection('127.0.0.1',10000,timeout=30)
    try:
        c.request('GET',path,headers={'Authorization':'Bearer '+secret})
        res=c.getresponse()
        return res.status,res.read(),res.getheader('X-Content-SHA256')
    finally:c.close()
try:
    s.start_daemon()
    assert s.current_backup_generation()
    s.start_backup_control()
    args=[sys.executable,'-B',str(rt.ROOT/'web.py'),'--data-root',str(rt.DATA),'--port','10000','--storage-config',str(rt.ROOT/'deploy/clamd.storage.json'),'--receipt',str(rt.AV/'receipt.json'),'--enable-verified-backup-export','--backup-automation-config',str(cfg)]
    s.web=rt.launch(args)
    for i in range(45):
        assert s.web.poll() is None,'web exited'
        time.sleep(1)
        try:status,body,_=get('/api/backup-automation/index')
        except ConnectionRefusedError:continue
        assert status==200,status
        items=json.loads(body)['items']
        if items:break
    else:raise RuntimeError('No scheduled file')
    item=items[0]
    assert item['download_url'].startswith('/api/backup-automation/file/')
    status,raw,digest=get(item['download_url'])
    assert status==200 and digest==hashlib.sha256(raw).hexdigest()==item['sha256'] and len(raw)==item['bytes']
    with zipfile.ZipFile(io.BytesIO(raw)) as z:assert z.testzip() is None
    print('scheduled_download=200 sha256_ok=true crc_ok=true bytes='+str(len(raw)))
    settings['machines'][0]['enabled']=False
    write_private(cfg,settings)
    status,_,_=get(item['download_url'])
    assert status==401,status
    with connect(db) as c:assert verify_audit(c)['valid']
    print('revoked_download=401 audit_ok=true SCHEDULED_HTTP_PASS')
finally:
    s.stop.set()
    s.close()
