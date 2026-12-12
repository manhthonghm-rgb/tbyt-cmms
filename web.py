"""One Windows/Render entrypoint. Setup requires a human interactive console."""
import argparse
import getpass
import json
import os
import signal
import sys
import threading
from cmms.deployment import OperationalHTTPServer as ThreadingHTTPServer
from pathlib import Path

import app
from cmms.auth import Auth,SecurityConfig,guard
from cmms.clean import create_empty
from cmms.db import connect
from cmms.storage import Storage,StorageConfig,worker_loop

ROOT=Path(__file__).resolve().parent

def trusted_console():
    if not sys.stdin.isatty():return False
    if os.name=='nt':
        # Windows NUL reports isatty=True but cannot receive a human secret.
        import ctypes,msvcrt
        mode=ctypes.c_uint()
        return bool(ctypes.windll.kernel32.GetConsoleMode(ctypes.c_void_p(msvcrt.get_osfhandle(sys.stdin.fileno())),ctypes.byref(mode)))
    return True

def serve_application(server,stop,worker,grace_seconds):
    def request_shutdown(*_):
        stop.set()
        raise KeyboardInterrupt
    previous={}
    if threading.current_thread() is threading.main_thread():
        previous={sig:signal.signal(sig,request_shutdown) for sig in (signal.SIGTERM,signal.SIGINT)}
    try:server.serve_forever()
    except KeyboardInterrupt:pass
    finally:
        stop.set();server.server_close();worker.join(timeout=grace_seconds)
        for sig,handler in previous.items():signal.signal(sig,handler)

def main():
    p=argparse.ArgumentParser(description='Clean local-account CMMS; no auto-setup or seed')
    p.add_argument('--data-root',type=Path,default=Path(os.environ.get('CMMS_DATA_ROOT',ROOT/'data')))
    p.add_argument('--port',type=int,default=int(os.environ.get('PORT','0')))
    p.add_argument('--origin',default=os.environ.get('CMMS_PUBLIC_ORIGIN'))
    p.add_argument('--proxy-cidrs',default=os.environ.get('CMMS_TRUSTED_PROXY_CIDRS',''))
    p.add_argument('--security-mode',choices=('verified_proxy','render_platform'),default=os.environ.get('CMMS_SECURITY_MODE','verified_proxy'))
    p.add_argument('--render-service-id',default=os.environ.get('CMMS_RENDER_SERVICE_ID'))
    p.add_argument('--render-legacy-redirect',action='store_true',help='Custom Render origin only: body-free safe GET navigation from the old onrender host')
    p.add_argument('--enable-inspection',action='store_true',help='Require verified inspection schema, mapping and audited activation; never migrate at startup')
    p.add_argument('--enable-verified-backup-export',action='store_true',help='Require the live owned runtime supervisor and fixed backup scan profile')
    p.add_argument('--backup-automation-config',type=Path,help='Explicit private config for daily 17:00 Asia/Ho_Chi_Minh backups and read-only machine downloads')
    p.add_argument('--initialize',action='store_true')
    p.add_argument('--sealed-start',action='store_true',help='Render liveness only; never activates the application')
    p.add_argument('--initialize-if-missing',action='store_true',help='SEALED only: create an empty schema on the mounted disk')
    p.add_argument('--bootstrap-admin',action='store_true')
    p.add_argument('--grant-owner-admin',action='store_true',help='Trusted console only: enroll the existing admin into explicit owner capabilities')
    p.add_argument('--owner-actor-id')
    p.add_argument('--owner-account-revision',type=int)
    p.add_argument('--owner-authorization-ref')
    p.add_argument('--owner-authorized-at')
    p.add_argument('--owner-declaration')
    p.add_argument('--owner-request-key')
    p.add_argument('--owner-valid-to')
    p.add_argument('--storage-config',type=Path)
    p.add_argument('--shutdown-grace-seconds',type=int,default=2)
    p.add_argument('--receipt',type=Path,default=ROOT/'.runtime/operational-candidate.json')
    a=p.parse_args()
    if not 0<=a.shutdown_grace_seconds<=60:p.error('Shutdown grace must be between 0 and 60 seconds')
    if a.enable_verified_backup_export and (a.sealed_start or a.initialize or a.initialize_if_missing or a.bootstrap_admin or a.grant_owner_admin):p.error('Backup export is operational runtime only')
    if a.backup_automation_config and not a.enable_verified_backup_export:p.error('Automatic backup requires --enable-verified-backup-export')
    owner_fields=(a.owner_actor_id,a.owner_account_revision,a.owner_authorization_ref,a.owner_authorized_at,a.owner_declaration,a.owner_request_key,a.owner_valid_to)
    if any(x is not None for x in owner_fields) and not a.grant_owner_admin:p.error('Owner enrollment fields require the explicit --grant-owner-admin command')
    if a.grant_owner_admin and (a.sealed_start or a.initialize or a.initialize_if_missing or a.bootstrap_admin or a.storage_config):
        p.error('Owner enrollment is a separate trusted-console action, never startup or bootstrap')
    if a.initialize_if_missing and not a.sealed_start:p.error('--initialize-if-missing requires --sealed-start')
    if a.sealed_start:
        if a.initialize or a.bootstrap_admin or a.storage_config or a.render_legacy_redirect:
            p.error('SEALED startup cannot initialize separately, bootstrap accounts, start storage, or redirect domains')
        if not 0<=a.port<=65535:p.error('Port must be between 0 and 65535')
        from cmms.deployment import prepare_database,SealedHTTPServer
        try:
            prepare_database(a.data_root,initialize_if_missing=a.initialize_if_missing)
            server=SealedHTTPServer(('0.0.0.0',a.port))
        except (ValueError,OSError) as e:p.error(str(e))
        print(json.dumps({'mode':'SEALED','port':server.server_port,'operational_release_activated':False}),flush=True)
        try:server.serve_forever()
        finally:server.server_close()
        return
    if a.initialize and a.bootstrap_admin:p.error('Initialization and operator bootstrap are separate explicit steps')
    data=a.data_root.resolve();db=data/'cmms.sqlite3'
    try:security=SecurityConfig(a.origin,[x for x in a.proxy_cidrs.split(',') if x],mode=a.security_mode,expected_service_id=a.render_service_id,render_legacy_redirect=a.render_legacy_redirect)
    except ValueError as e:p.error(str(e))
    if security.mode=='render_platform':
        if a.initialize:p.error('Render initialization requires the separate explicit SEALED first-boot mode')
        from cmms.deployment import validate_data_root
        try:validate_data_root(a.data_root)
        except (ValueError,OSError) as e:p.error(str(e))
        if db.is_symlink():p.error('Render operational database must not be a symlink')
    if security.public:
        if '--data-root' not in sys.argv and not os.environ.get('CMMS_DATA_ROOT'):p.error('Public runtime requires an explicitly configured persistent data root')
        if not a.data_root.is_absolute() or data.is_relative_to(ROOT):p.error('Public data root must be absolute and outside the code checkout')
    if a.initialize:
        print(json.dumps(create_empty(db,tenant='cmms-operational',operational=True)));return
    if not db.is_file():p.error('Database absent; explicit --initialize required for a NEW path')
    with connect(db) as c:
        c.execute('PRAGMA query_only=ON');guard(c)
        if c.execute("SELECT 1 FROM registry_meta WHERE key='test_fixture_only'").fetchone():p.error('Temporary test fixtures cannot be served by the operational entrypoint')
    auth=Auth(db)
    if a.grant_owner_admin:
        if not trusted_console():p.error('Owner enrollment requires your interactive trusted console; no pipe or web enrollment')
        from cmms.owner import enrollment_plan,enroll_owner
        from cmms.service import Error
        payload={'username':'admin','actor_id':a.owner_actor_id,'expected_revision':a.owner_account_revision,
                 'authorization_ref':a.owner_authorization_ref,'authorized_at':a.owner_authorized_at,
                 'declaration':a.owner_declaration,'request_key':a.owner_request_key,'valid_to':a.owner_valid_to}
        try:
            plan=enrollment_plan(db,payload)
            print(json.dumps(plan,ensure_ascii=False,indent=2))
            print('USER_ATTESTED capabilities only. No professional identity, policy approval, inspection result or safe-file status is created.')
            expected='GRANT OWNER ADMIN '+a.owner_actor_id
            if input('Type '+expected+' to confirm: ')!=expected:p.error('Confirmation did not match; no change made')
            print(json.dumps(enroll_owner(db,payload),ensure_ascii=False));return
        except Error as e:p.error(str(e))
    if a.bootstrap_admin:
        if not trusted_console():p.error('Bootstrap requires your interactive trusted console; no pipe/argument/environment passwords')
        if auth.configured():p.error('Bootstrap already consumed; use authenticated account administration')
        print('Create the first technical administrator. No clinical decision permission is granted.')
        username=input('Username: ');name=input('Display name: ')
        password=getpass.getpass('Password (15–256 characters): ')
        confirmation=getpass.getpass('Repeat password: ')
        if password!=confirmation:p.error('Passwords do not match; no account created')
        result=auth.bootstrap_admin(username,name,password)
        del password,confirmation
        print(json.dumps(result));return
    config=StorageConfig.load(a.storage_config) if a.storage_config else StorageConfig(tenant='cmms-operational',compression_enabled=False)
    store=Storage(db,config)
    if config.scanner_mode!='content-only' and store.scanner.tag not in ('clamav-local-v1','defender-outbound-v1','clamd-server-v1'):p.error('Explicit file-processing policy required')
    backup_scanner=None
    if a.enable_verified_backup_export:
        from deploy.runtime import SOCKET,backup_generation_reader
        from cmms.backup_export import BackupScanner
        generation=backup_generation_reader()
        if not generation():p.error('Verified backup export requires the live trusted runtime supervisor')
        backup_scanner=BackupScanner(unix_socket=str(SOCKET),runtime_generation=generation)
    if a.backup_automation_config is not None:os.umask(0o077)
    handler=app.make_handler(db,root=ROOT,storage=store,security_config=security,inspection_enabled=a.enable_inspection,backup_scanner=backup_scanner,backup_automation_config=a.backup_automation_config)
    bind='0.0.0.0' if security.public or (os.getenv('CMMS_CONTAINER')=='local' and Path('/.dockerenv').is_file()) else '127.0.0.1'
    server=ThreadingHTTPServer((bind,a.port),handler);server.daemon_threads=True
    stop=threading.Event();worker=threading.Thread(target=worker_loop,args=(store,stop),daemon=True)
    worker.start()
    schedule_worker=None
    if a.backup_automation_config is not None and handler.backup_automation is not None:
        schedule_worker=threading.Thread(target=handler.backup_automation.run,args=(stop,),name='cmms-backup-schedule',daemon=True)
        schedule_worker.start()
    with connect(db) as c:
        c.execute('PRAGMA query_only=ON');c.execute('BEGIN');release=app.lifecycle_release_status(c)
    receipt={'port':server.server_port,'url':security.base(server.server_port),'db':str(db),'storage':str(store.root),'backups':str(data/'backups'),'version':app.VERSION,'mode':'OPERATIONAL' if release['operational_release_activated'] else 'OPERATIONAL_PREPARATION','operator_setup_complete':auth.configured(),'scanner_available':store.scanner.available,'file_processing_mode':config.scanner_mode,'malware_scan_performed':False if config.scanner_mode=='content-only' else None,**app.SOURCE_PROVENANCE,**release}
    a.receipt.parent.mkdir(parents=True,exist_ok=True);a.receipt.write_text(json.dumps(receipt,indent=2),'utf8')
    print(json.dumps(receipt),flush=True)
    try:serve_application(server,stop,worker,a.shutdown_grace_seconds)
    finally:
        stop.set()
        if schedule_worker is not None:schedule_worker.join(timeout=a.shutdown_grace_seconds)

if __name__=='__main__':main()
