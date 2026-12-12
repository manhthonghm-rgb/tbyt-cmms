"""Local-only CMMS pilot. Python stdlib + openpyxl, no external service."""
import argparse
import base64
import hashlib
import gzip
from contextlib import ExitStack
import json
import os
import re
import secrets
import threading
import tempfile
import time
import zipfile
from collections import deque
from contextlib import contextmanager
from http.cookies import SimpleCookie
from http.server import BaseHTTPRequestHandler
from cmms.deployment import OperationalHTTPServer as ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, quote, unquote, urlparse

from cmms.backup import backup_database, restore_database
from cmms.db import connect, initialize
from cmms.importer import import_workbook
from cmms.service import Error, Service, export_html, export_form_html
from cmms.registry import Registry
from cmms.file_limits import MAX_JSON_BODY_BYTES,JSON_FILE_REQUEST_SLOTS
from cmms.registry_schema import initialize_registry
from cmms.logbook import Logbook,initialize_logbook
from cmms.storage import Storage, StorageConfig, Content, initialize_storage, byte_range, worker_loop

ROOT=Path(__file__).resolve().parent
VERSION='v0.13.34-standard-reports'
# Source artifact labels, environment variables and a local checkout cannot
# verify the installed deployment commit. Use deployment control-plane evidence.
INSTALLED_COMMIT=None
SOURCE_PROVENANCE={'source_commit':INSTALLED_COMMIT,'source_commit_status':'UNAVAILABLE'}
DEFAULT_SOURCE=ROOT/'sources/inventory.xlsx'
FINAL_SOURCE=ROOT/'sources/inventory.csv'

def lifecycle_release_status(c,operational_context=True):
    """Table presence and verified software release, never policy approval or permission to use a device.

    The caller supplies a fresh read-only snapshot; no status survives between requests.
    """
    from cmms.auth import operational
    from cmms.lifecycle import enabled
    from cmms.lifecycle_migration import require_production
    result={'lifecycle_installed':enabled(c),'operational_release_activated':False}
    if not operational_context or not operational(c) or not c.execute("SELECT 1 FROM registry_meta WHERE key='auth_setup_complete' AND value='1'").fetchone():return result
    try:require_production(c)
    except Error:return result
    result['operational_release_activated']=True
    return result

_LIST_READ_WAIT_SECONDS=8

class _FairReadGate:
    def __init__(self, limit):
        self._limit=limit;self._free=limit;self._lock=threading.Lock();self._waiters=deque()

    def _release_locked(self):
        if self._waiters:self._waiters.popleft().set()
        elif self._free<self._limit:self._free+=1
        else:raise ValueError('Read gate released too many times')

    def acquire(self, timeout):
        with self._lock:
            if self._free and not self._waiters:
                self._free-=1;return True
            event=threading.Event();self._waiters.append(event)
        try:
            if event.wait(timeout):return True
        except BaseException:
            with self._lock:
                if event.is_set():self._release_locked()
                else:self._waiters.remove(event)
            raise
        with self._lock:
            if event.is_set():return True
            self._waiters.remove(event);return False

    def release(self):
        with self._lock:self._release_locked()

class _QueuedReadGate(_FairReadGate):
    """Lend one read-only handle to successive requests already waiting for this slot."""
    def __init__(self, path):
        super().__init__(1)
        self.path = path
        self.reader = None
        self.identity = None

    def _close_reader(self):
        if self.reader is not None:
            self.reader.close()
            self.reader = None

    def _open_reader(self):
        return connect(self.path, check_same_thread=False)

    def _release_locked(self):
        if not self._waiters:
            self._close_reader()
        super()._release_locked()

    @contextmanager
    def connection(self):
        # Called only by the holder of this single slot. Each use starts a new transaction.
        identity = os.stat(self.path)
        if self.reader is None or not identity.st_ino or not os.path.samestat(self.identity, identity):
            self._close_reader()
            self.reader = self._open_reader()
            self.identity = identity
        try:
            yield self.reader
        except BaseException:
            self._close_reader()
            raise
        finally:
            if self.reader is not None and self.reader.in_transaction:
                self.reader.rollback()


class _DepartmentReadGate(_QueuedReadGate):
    def _open_reader(self):
        reader=super()._open_reader()
        # Keys are the exact registry JSON just read in the caller's transaction.
        # The cache vanishes when the last queued reader releases this handle.
        flat_records={}
        def decode_registry_data(raw):
            if not isinstance(raw,str) or len(raw)>16384:
                return json.loads(raw)
            cached=flat_records.get(raw)
            if cached is not None:
                return cached.copy()
            data=json.loads(raw)
            if isinstance(data,dict) and all(not isinstance(v,(dict,list)) for v in data.values()):
                if len(flat_records)>=256:
                    del flat_records[next(iter(flat_records))]
                flat_records[raw]=data.copy()
            return data
        reader.department_data_decoder=decode_registry_data
        return reader


class _PartsPreviewGate(_QueuedReadGate):
    def _open_reader(self):
        reader=super()._open_reader()
        reader.parts_snapshot=None
        return reader


def make_handler(db_path, root=ROOT, storage=None, mount='', cookie_name='pilot_session', catalog=False, read_only=False, test_tools=False, setup_pending=False, security_config=None, inspection_objects_trial=False, inspection_enabled=False, backup_scanner=None, backup_automation_config=None):
    mode='CLEAN_SETUP_PENDING' if setup_pending else 'SOURCE_REVIEW_COPY' if read_only else 'LOCAL_MO_PHONG'
    from cmms.auth import Auth,SecurityConfig,operational,guard
    with connect(db_path) as c:
        real=operational(c)
        if real:guard(c)
        fixture_context=real and bool(c.execute("SELECT 1 FROM registry_meta WHERE key='test_fixture_only'").fetchone())
    authentication=Auth(db_path) if real else None
    from cmms.account_bulk import AccountBulk
    from cmms.account_activation import AccountActivation
    account_bulk=AccountBulk(db_path) if real else None
    account_activation=AccountActivation(authentication) if real else None
    security_config=security_config or SecurityConfig()
    from cmms.inspection_migration import extensions_enabled,require_enabled
    if inspection_enabled:
        if not real or fixture_context or inspection_objects_trial:raise ValueError('Operational inspection needs a separate operational database')
        with connect(db_path) as c:require_enabled(c)
    def inspection_available():
        if not real:return True
        if inspection_objects_trial:return True
        if not inspection_enabled:return False
        with connect(db_path) as c:return extensions_enabled(c)
    def require_inspection():
        if not inspection_available():raise Error('Chức năng kiểm định mới chưa được kích hoạt tại môi trường này',403)
    if inspection_objects_trial:
        with connect(db_path) as c:
            marker=c.execute("SELECT value FROM registry_meta WHERE key='test_fixture_only'").fetchone()
            if not real or security_config.public or not marker or marker[0]!='OPERATIONAL_AUTH_FIXTURE_V1':
                raise ValueError('Inspection account trial requires a marked isolated loopback fixture')
            if not c.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='inspection_objects'").fetchone():
                raise ValueError('Initialize inspection account trial explicitly before serving')
    if real and (mount or test_tools or catalog or read_only):raise ValueError('Operational context cannot share a simulation/review handler')
    if real:
        mode='OPERATIONAL_PREPARATION'
        cookie_name='__Host-cmms' if security_config.public else 'cmms_session'
    backup_root=Path(db_path).resolve().parent/'backups' if real else root/'backups'
    if test_tools:
        if mount!='/kiem-thu' or read_only:raise ValueError('Interactive tools require a separate writable test mount')
        with connect(db_path) as c:
            c.execute('PRAGMA query_only=ON')
            marker=c.execute("SELECT value FROM registry_meta WHERE key='repair_demo_only'").fetchone()
            if not marker or marker[0]!='SYNTHETIC_REPAIR_V1':raise ValueError('Synthetic marker required')
            if c.execute("SELECT 1 FROM assets WHERE source_ref IS NULL OR source_ref<>'QA:repair'").fetchone():raise ValueError('Non-fixture source refused')
            if c.execute("SELECT 1 FROM actors WHERE simulation<>1 OR id NOT LIKE 'SIM-%'").fetchone():raise ValueError('Only test roles allowed')
        backup_root=Path(db_path).resolve().parent/'interactive-test-backups'
    storage=storage or Storage(db_path)
    if real:authentication.storage=storage
    service=Service(db_path,storage)
    registry=Registry(db_path,storage)
    json_file_slots=threading.BoundedSemaphore(JSON_FILE_REQUEST_SLOTS)
    # Bound CPU/SQLite-heavy projections; auth, writes and file streams stay free.
    read_slot=_FairReadGate(2)
    department_list_slot=_DepartmentReadGate(db_path)
    scoped_list_slot=_FairReadGate(1)
    export_slot=_FairReadGate(1)
    parts_preview_slot=_PartsPreviewGate(db_path)
    from cmms.assignment import Assignment, initialize as initialize_assignment
    if not read_only and not setup_pending and (not real or authentication.configured()):initialize_assignment(db_path)
    assignment=Assignment(registry)
    from cmms.department import Department
    department=Department(registry)
    from cmms.certification import Certification
    certification=Certification(registry)
    from cmms.inspection_objects import InspectionObjects
    inspection_objects=InspectionObjects(registry)
    from cmms.maintenance import Maintenance
    maintenance=Maintenance(registry)
    from cmms.reports import Reports
    reports=Reports(registry)
    from cmms.parts import Parts
    from cmms.parts_schema import available as parts_ready, require_available as require_parts_available
    parts=Parts(registry)
    parts.preview_connection=parts_preview_slot.connection
    def require_parts():
        with connect(db_path) as conn:
            require_parts_available(conn)
    logbook=Logbook(db_path,root,registry)
    from cmms.standard import Standard
    standard=Standard(registry,logbook)
    from cmms.contracts import Contracts,enabled as contracts_enabled
    contracts=Contracts(registry)
    sessions={}
    session_lock=threading.Lock()
    backup_jobs={}
    backup_lock=threading.Lock()
    from cmms.backup_export import BackupAttachmentRestriction,bounded_read,export_is_current,verify_export
    verified_backups={}
    manual_download_lock = threading.Lock()
    def discard_verified_backups():
        for _, export, timer in verified_backups.values():
            timer.cancel()
            export['file'].close()
        verified_backups.clear()

    def cache_verified_backup(name, actor_id, verified):
        def expire():
            with backup_lock:
                current = verified_backups.get(name)
                if current and current[1] is verified:
                    del verified_backups[name]
                    verified['file'].close()

        timer = threading.Timer(max(0, verified['expires_monotonic'] - time.monotonic()), expire)
        timer.daemon = True
        with backup_lock:
            discard_verified_backups()
            verified_backups[name] = (actor_id, verified, timer)
            timer.start()
    from cmms.backup_automation import BackupAutomation,BackupOperationLock
    export_lock=BackupOperationLock(backup_root/'.operation.lock')
    backup_automation=None
    if backup_automation_config is not None:
        if not real or backup_scanner is None:raise ValueError('Automatic backup requires operational verified export')
        backup_automation=BackupAutomation(db_path,backup_root,backup_automation_config,backup_scanner,storage,export_lock)
    def create_backup(actor_id, existing=None, *, recovery=False):
        if not export_lock.acquire(blocking=False):raise Error('Một bản sao lưu đang được xử lý; thử lại sau',429)
        try:
            result=dict(existing) if existing is not None else backup_database(db_path,backup_root,actor_id,recovery=recovery)
            if backup_scanner is not None:
                if existing is None:
                    with backup_lock:discard_verified_backups()
                verified = None
                try:
                    with connect(db_path) as conn:service.actor(conn,actor_id,'backup')
                    verified=verify_export(backup_root/result['file'],backup_scanner,storage,expected_manifest=result,manual=True)
                    with connect(db_path) as conn:service.actor(conn,actor_id,'backup')
                    name=result['bundle']
                    cache_verified_backup(name, actor_id, verified)
                    result['export']={k:verified[k] for k in ('sha256','bytes','expires_at','assurance')}
                    result['export']['url']='/api/backup-file/'+quote(name)
                    result['download_block_reason']=None
                except Exception as exc:
                    if verified is not None:
                        verified['file'].close()
                    reason=str(exc)
                    if not reason.startswith('BACKUP_') or len(reason)>80 or not reason.isascii() or not reason.replace('_','').isalpha() or not reason.isupper():
                        reason='BACKUP_EXPORT_VERIFICATION_FAILED'
                    result['download_block_reason']='BACKUP_EXPORT_VERIFICATION_FAILED'
                    detail = exc.detail if isinstance(exc, BackupAttachmentRestriction) else None
                    if detail in ('STORAGE_SCOPE','QUARANTINE','REVIEW_PENDING','SCAN_PROOF'):
                        result['download_block_detail'] = detail
                        reason += ' (' + detail + ')'
                    print('Backup export blocked:',reason,flush=True)
            elif test_tools or real:
                from cmms.backup import download_block_reason
                result['download_block_reason']=download_block_reason(backup_root/result['file'],storage)
            return result
        finally:export_lock.release()

    def read_saved_backup(actor_id, file):
        pattern = r'pilot-[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{6}_[0-9]{4}-[a-f0-9]{6}(?:-recovery)?[.](?:sqlite3|zip)'
        if not isinstance(file, str) or not re.fullmatch(pattern, file):
            raise Error('Tên bản sao lưu không hợp lệ.',400)
        snapshot = backup_root / Path(file).with_suffix('.sqlite3')
        with connect(db_path) as conn:
            service.actor(conn,actor_id,'backup')
            recorded = conn.execute(
                "SELECT 1 FROM audit WHERE action='SAO_LUU' AND entity_id=? AND actor_id=? LIMIT 1",
                (snapshot.name, actor_id)).fetchone()
        if not recorded or not snapshot.is_file() or not snapshot.with_suffix('.zip').is_file():
            raise Error('Không tìm thấy bản sao lưu hoàn tất của tài khoản này.',404)
        try:
            with snapshot.with_suffix('.manifest.json').open('rb') as source:
                manifest = json.loads(bounded_read(source))
        except (OSError,ValueError):
            raise Error('Không đọc được biên bản của bản sao lưu.',423) from None
        if not isinstance(manifest, dict) or manifest.get('file') != snapshot.name or manifest.get('bundle') != snapshot.with_suffix('.zip').name:
            raise Error('Biên bản bản sao lưu không khớp tên tệp.',423)
        return manifest

    def background_backup(actor_id, verify_job=None, saved_file=None, *, recovery=False):
        existing = None
        if saved_file is not None:
            if not real or backup_scanner is None:raise Error('Máy chủ chưa bật xác minh sao lưu.',423)
            existing = read_saved_backup(actor_id,saved_file)
        with backup_lock:
            if verify_job is not None:
                if backup_scanner is None:raise Error('Máy chủ chưa bật xác minh sao lưu.',423)
                job=backup_jobs.get(verify_job)
                if not job or job['actor']!=actor_id:
                    raise Error('Không tìm thấy lượt sao lưu để xác minh lại.',404)
                if job['state']=='RUNNING':return {'job_id':verify_job,'state':'RUNNING'}
                if job['state']!='DONE' or not job.get('result'):
                    raise Error('Lượt sao lưu chưa có bản đã lưu để xác minh lại.',409)
                existing = read_saved_backup(actor_id, job['result']['file'])
            for job_id,job in backup_jobs.items():
                if job['state']=='RUNNING':
                    if existing is None and job['actor']==actor_id and not job['verifying'] and job['recovery']==recovery:
                        return {'job_id':job_id,'state':'RUNNING'}
                    raise Error('Một bản sao lưu đang được xử lý; thử lại sau',429)
            if verify_job is None:
                # Retain only recent process-local receipts.
                for job_id in list(backup_jobs)[:-31]:backup_jobs.pop(job_id)
            job_id=verify_job or secrets.token_hex(16)
            backup_jobs[job_id]={'actor':actor_id,'state':'RUNNING','verifying':existing is not None,'recovery':recovery}
        def run():
            try:result={'state':'DONE','result':create_backup(actor_id,existing,recovery=recovery)}
            except Exception as exc:
                print('Backup error:',type(exc).__name__)
                if existing is not None:
                    result={'state':'DONE','result':{**existing,'download_block_reason':'BACKUP_EXPORT_RETRY_UNAVAILABLE'}}
                else:
                    result={'state':'FAILED','error':'Sao lưu chưa hoàn tất; dữ liệu gốc được giữ nguyên. Kiểm tra dung lượng và nhật ký.'}
            with backup_lock:backup_jobs[job_id].update(result)
        threading.Thread(target=run,name='cmms-backup',daemon=True).start()
        return {'job_id':job_id,'state':'RUNNING'}
    bootstrap_token=secrets.token_urlsafe(32)
    def bootstrap(actor_id=None):
        result=service.bootstrap(actor_id)
        if read_only:
            result['permissions']=[p for p in result['permissions'] if p in ('read','finance_read','files_read','registry_export','audit')]
        policies={};fixture=False
        with connect(db_path) as c:
            c.execute('PRAGMA query_only=ON');c.execute('BEGIN')
            release=lifecycle_release_status(c,real)
            contracts_available=contracts_enabled(c)
            parts_available=parts_ready(c)
            if real:
                current=result['current']
                if current:
                    from cmms.lifecycle import pending_transfer_authority
                    current['can_show_pending_transfer']=bool(not read_only and
                        pending_transfer_authority(c,actor_id))
                fixture=bool(c.execute("SELECT 1 FROM registry_meta WHERE key='test_fixture_only'").fetchone())
                for key in ('department_policy','repair_policy','certification_policy','maintenance_policy','lifecycle_policy'):
                    row=c.execute('SELECT value FROM registry_meta WHERE key=?',(key,)).fetchone()
                    value=json.loads(row[0]) if row else {}
                    policies[key]={'configured':bool(value.get('approved') and value.get('source_ref')),'revision':value.get('revision',0)}
        return {**result,**release,'contracts_enabled':contracts_available,'parts_enabled':parts_available,'read_only':read_only,'interactive_test_enabled':test_tools,'mode':'OPERATIONAL' if release['operational_release_activated'] else mode,'setup_pending':not authentication.configured() if real else setup_pending,'operational':real,'auth_required':bool(real and not actor_id),'policy_status':policies,'test_fixture':fixture,'inspection_objects_enabled':inspection_available(),'inspection_groups_enabled':inspection_available()}

    class Handler(BaseHTTPRequestHandler):
        protocol_version='HTTP/1.1'
        disable_nagle_algorithm=True

        def log_message(self,format,*args):
            # Omit user-supplied URLs/payloads, which can contain source data.
            pass

        def send(self,data,status=200,ctype='application/json; charset=utf-8',headers=None,compress=False):
            payload=(json.dumps(data,ensure_ascii=False,default=str).encode('utf-8') if data is None or isinstance(data,(dict,list)) else data.encode('utf-8') if isinstance(data,str) else data)
            # Opt-in private JSON only; never put a CSRF secret in a compressed body.
            if compress and status==200 and isinstance(data,(dict,list)) and not (isinstance(data,dict) and 'csrf' in data) and len(payload)>=1024 and self.accepts_gzip():
                payload=gzip.compress(payload,compresslevel=1,mtime=0)
                headers={**(headers or {}),'Content-Encoding':'gzip','Vary':'Accept-Encoding'}
            self.send_response(status)
            self.send_header('Content-Type',ctype)
            if status!=304:self.send_header('Content-Length',str(len(payload)))
            if status>=400:
                self.close_connection=True
                self.send_header('Connection','close')
            self.send_header('X-Content-Type-Options','nosniff')
            self.send_header('X-Frame-Options','DENY')
            if real and security_config.public:self.send_header('Strict-Transport-Security','max-age=31536000')
            self.send_header('Referrer-Policy','no-referrer')
            self.send_header('Content-Security-Policy',"default-src 'self'; script-src 'self'; style-src 'self'; img-src 'self' data:; media-src 'self' blob:; connect-src 'self'; frame-ancestors 'none'; object-src 'none'; base-uri 'none'; form-action 'self'")
            for k,v in {'Cache-Control':'no-store',**(headers or {})}.items():self.send_header(k,v)
            try:
                self.end_headers()
                if self.command!='HEAD':self.wfile.write(payload)
            except (ConnectionError,OSError):self.close_connection=True

        def send_list(self,operation,compress=True,*,projection=False,gate=None,department_read=False):
            # Single-device dossiers already share Logbook's stricter one-slot
            # gate. Do not reserve a bulk-list permit while waiting behind it.
            slot=gate if gate is not None else (registry._projection_lock if projection else read_slot)
            wait=registry.READ_QUEUE_SECONDS if projection else _LIST_READ_WAIT_SECONDS
            if department_read:
                if real and not self.cookie_token():self.session()
                deadline=time.monotonic()+wait
                if not department_list_slot.acquire(timeout=wait):
                    self.session(read_projection=True)
                    raise Error('Danh sách đang bận; vui lòng thử lại',503)
                wait=max(0,deadline-time.monotonic())
            try:
                # Parallel connection setup and activity writes can contend with
                # the department projection. Admit this route before those reads.
                # Keep the previous wait for repair and linked records. Department
                # never holds a shared permit while waiting behind another list.
                if not slot.acquire(timeout=None if slot is scoped_list_slot else wait):
                    if department_read:self.session(read_projection=True)
                    raise Error('Danh sách đang bận; vui lòng thử lại',503)
                try:
                    reader=department_list_slot.connection if department_read else None
                    current=self.session(read_projection=department_read,read_connection=reader)
                    result=operation(current['actor_id']) if department_read else operation()
                    self.session(read_projection=department_read,read_connection=reader)
                finally:
                    slot.release()
            finally:
                if department_read:department_list_slot.release()
            return self.send(result,compress=compress)

        def run_export(self,operation):
            if not export_slot.acquire(timeout=30):raise Error('Đang xuất nhiều tệp; vui lòng thử lại',503)
            try:
                self.session()
                result=operation()
                self.session()
                return result
            finally:export_slot.release()

        def send_list_excel(self, actor_id, permission, name, read):
            from cmms.list_excel import COLUMNS, MIME, check_scope, workbook

            def export():
                check_scope(service,actor_id,permission)
                rows,scope=read()
                additional=scope.pop('additional',())
                columns=scope.pop('columns',COLUMNS.get(name))
                verify=scope.pop('verify',None)
                check_scope(service,actor_id,permission,**scope)
                content=workbook(columns,rows,additional=additional)
                check_scope(service,actor_id,permission,**scope)
                if verify:verify(rows)
                return content

            return self.send(self.run_export(export),ctype=MIME,headers={
                'Content-Disposition':f'attachment; filename="{name}.xlsx"'})

        def accepts_gzip(self):
            qualities={}
            for item in ','.join(self.headers.get_all('Accept-Encoding',[])).lower().split(','):
                name,*parameters=item.strip().split(';');quality=1
                for parameter in parameters:
                    key,_,value=parameter.strip().partition('=')
                    if key=='q':
                        try:quality=float(value)
                        except ValueError:quality=0
                qualities[name.strip()]=quality
            return 0<qualities.get('gzip',qualities.get('*',0))<=1

        def send_static(self,content,ctype):
            compressed=ctype.startswith('text/') and self.accepts_gzip()
            tag='"'+hashlib.sha256(content).hexdigest()+('-gzip' if compressed else '')+'"'
            headers={'Cache-Control':'public, max-age=0, must-revalidate','ETag':tag,'Vary':'Accept-Encoding'}
            if self.headers.get('If-None-Match')==tag:return self.send(b'',304,ctype,headers)
            if compressed:
                content=gzip.compress(content,compresslevel=1,mtime=0);headers['Content-Encoding']='gzip'
            return self.send(content,ctype=ctype,headers=headers)

        def security(self):
            self.connection.settimeout(10)
            port=self.server.server_port
            if real:
                parts=self.raw_requestline.split(b' ')
                target=parts[1].decode('ascii',errors='replace') if len(parts)==3 and parts[2] in (b'HTTP/1.0\r\n',b'HTTP/1.1\r\n') else None
                return security_config.check(self.headers,self.client_address[0],port,method=self.command,target=target)
            hosts={f'127.0.0.1:{port}',f'localhost:{port}'}
            if self.headers.get('Host') not in hosts:
                raise Error('Chỉ chấp nhận địa chỉ loopback local',403)
            origin=self.headers.get('Origin')
            if origin and origin not in {f'http://{host}' for host in hosts}:
                raise Error('Nguồn yêu cầu không hợp lệ',403)

        def handle_expect_100(self):
            if real and security_config.render_legacy_redirect:
                try:self.security()
                except Error as exc:
                    self.send({'error':str(exc)},exc.status)
                    return False
            return super().handle_expect_100()

        def send_content(self,content,inline=False,preview=False,allow_range=True,verified_sha=None):
            with content:
                try:start,end,status=byte_range(self.headers.get('Range') if self.command=='GET' and allow_range else None,content.size)
                except Error as exc:
                    return self.send({'error':str(exc)},exc.status,headers={'Content-Range':f'bytes */{content.size}'})
                self.send_response(status)
                self.send_header('Content-Type',content.mime)
                self.send_header('Content-Length',str(end-start+1))
                self.send_header('Accept-Ranges','bytes' if allow_range else 'none')
                if verified_sha is not None:self.send_header('X-Content-SHA256',verified_sha)
                if real and security_config.public:self.send_header('Strict-Transport-Security','max-age=31536000')
                if status==206:self.send_header('Content-Range',f'bytes {start}-{end}/{content.size}')
                self.send_header('Cache-Control','private, no-store')
                self.send_header('X-Content-Type-Options','nosniff')
                self.send_header('Referrer-Policy','no-referrer')
                self.send_header('Content-Security-Policy',"default-src 'none'; frame-ancestors 'none'")
                disposition='inline' if inline else 'attachment'
                self.send_header('Content-Disposition',f"{disposition}; filename=\"file\"; filename*=UTF-8''{quote(content.name,safe='')}")
                if preview:self.send_header('X-Preview-Purpose','NAVIGATION_ONLY_NOT_ORIGINAL')
                self.end_headers()
                if self.command=='HEAD':return
                try:
                    for block in content.chunks(start,end):self.wfile.write(block)
                except (BrokenPipeError,ConnectionResetError,OSError):self.close_connection=True

        def cookie_token(self):
            cookie=SimpleCookie()
            try:cookie.load(self.headers.get('Cookie',''))
            except Exception:raise Error('Invalid session cookie',401)
            value=cookie.get(cookie_name)
            return value.value if value else None

        def auth_cookie(self,token,clear=False):
            return f'{cookie_name}={token}; HttpOnly; SameSite=Strict; Path=/'+('; Secure' if security_config.public else '')+('; Max-Age=0' if clear else '')

        def session(self,required=True,*,read_projection=False,read_connection=None):
            if real:
                token=self.cookie_token()
                if read_projection:return authentication.session(token,required,read_projection=True,read_connection=read_connection)
                return authentication.session(token,required)
            cookie=SimpleCookie()
            try:cookie.load(self.headers.get('Cookie',''))
            except Exception:raise Error('Phiên không hợp lệ',401)
            sid=cookie.get(cookie_name)
            with session_lock:
                current=sessions.get(sid.value) if sid else None
            if required and not current:raise Error('Chọn vai trò mô phỏng để bắt đầu',401)
            if current:
                with connect(db_path) as conn:service.actor(conn,current['actor_id'])
            return current

        def do_HEAD(self):
            if urlparse(self.path).path.startswith((mount+'/api/registry/file/',mount+'/api/export/')):return self.do_GET()
            self.send_response(405);self.send_header('Content-Length','0');self.send_header('Allow','GET');self.end_headers()

        def do_GET(self):
            try:
                redirect=self.security()
                if redirect:
                    self.close_connection=True
                    return self.send({'redirect':'canonical origin'},302,headers={'Location':redirect,'Connection':'close'})
                parsed=urlparse(self.path)
                path=parsed.path
                q=parse_qs(parsed.query)
                if path.startswith('/api/backup-automation/'):
                    if backup_automation is None:raise Error('AUTOMATION_DISABLED',404)
                    if self.path.startswith('//') or parsed.fragment or '%' in path:raise Error('AUTOMATION_INVALID_REQUEST',400)
                    kind='index' if path=='/api/backup-automation/index' else 'file'
                    with backup_automation.request(self.headers,kind) as (machine,fingerprint):
                        if kind=='index':
                            result=backup_automation.index(parse_qs(parsed.query,keep_blank_values=True))
                            backup_automation.reauthenticate(self.headers,machine,fingerprint)
                            return self.send(result)
                        if not path.startswith('/api/backup-automation/file/') or parsed.query:raise Error('AUTOMATION_INVALID_REQUEST',400)
                        with backup_automation.download(path.removeprefix('/api/backup-automation/file/'),self.headers,machine,fingerprint) as result:
                            backup_automation.reauthenticate(self.headers,machine,fingerprint)
                            if 'file' in result:
                                content=Content(result['file'],result['bytes'],path.rsplit('/',1)[1],'application/zip')
                                return self.send_content(content,allow_range=False,verified_sha=result['sha256'])
                            return self.send(result['data'],ctype='application/zip',headers={
                                'Content-Disposition':'attachment; filename="'+path.rsplit('/',1)[1]+'"',
                                'X-Content-SHA256':result['sha256'],'Accept-Ranges':'none'})
                if mount and not test_tools and path.startswith('/api/backup-file/'):
                    raise Error('Khu vực kiểm thử không truy cập sao lưu danh mục chính',403)
                if path in ['/', '/kho-cho-thanh-ly/','/liquidation.js','/ban-chuan/','/standard.js','/bao-tri/','/maintenance.js','/parts.js','/assignment.js','/work-drafts.js','/contracts.js','/workspace.js','/list-query.js','/kiem-dinh/','/certification.js','/radiation-workspace.js','/inspection-create.js','/tai-khoa/','/department.js','/time.js','/dashboard.js','/reports.js','/reports.css','/ui-polish.js','/app.js','/operational.js','/accounts.js','/forms.js','/registry.js','/composition.js','/repair.js','/logbook.js','/logbook-label.css','/style.css','/inspection-animate.css','/mark.svg'] or path.startswith(('/so-ly-lich/','/sua-chua/','/ban-chuan/')):
                    name='index.html' if path in ('/','/kho-cho-thanh-ly/','/ban-chuan/','/bao-tri/','/tai-khoa/','/kiem-dinh/') or path.startswith(('/so-ly-lich/','/sua-chua/','/ban-chuan/')) else path[1:]
                    ctype={'mark.svg':'image/svg+xml','index.html':'text/html; charset=utf-8','logbook-label.css':'text/css; charset=utf-8','style.css':'text/css; charset=utf-8','reports.css':'text/css; charset=utf-8','inspection-animate.css':'text/css; charset=utf-8'}.get(name,'text/javascript; charset=utf-8')
                    if name=='department.js':ctype='text/javascript; charset=utf-8'
                    content=(root/'static'/name).read_bytes()
                    if name=='index.html':
                        from cmms.branding import render
                        content=render(content)
                    if name=='index.html' and real:
                        content=content.replace(b'<script src="/app.js"></script>',b'<script src="/accounts.js"></script><script src="/operational.js"></script><script src="/app.js"></script>')
                        if not self.cookie_token():
                            content=content.replace(b'<!-- workspace-scripts-start -->',b'<template id="workspace-scripts">')
                            content=content.replace(b'<!-- workspace-scripts-end -->',b'</template>')
                    if name=='index.html' and (mount or catalog or fixture_context):
                        tools='<button disabled data-page="standard" class="nav"><span>↔</span> Hồ sơ liên thông</button><button disabled data-page="data" class="nav"><span>⇄</span> Dữ liệu &amp; đối soát</button>'
                        content=content.replace(b'<button disabled data-page="audit"',tools.encode()+b'<button disabled data-page="audit"')
                    if name=='index.html' and (mount or catalog):
                        if mount:
                            notice='KHU VỰC KIỂM THỬ RIÊNG · Dữ liệu giả lập. Scanner chưa xác minh: tệp chưa an toàn vẫn cách ly. <a href="/">Về danh mục chính</a>'
                            content=content.replace(b'href="/"',('href="'+mount+'/"').encode())
                        else:
                            notice='Thao tác thử dùng DB riêng. <a id="open-four-stages-test" href="/kiem-thu/">Mở quy trình bốn chặng KIỂM THỬ</a> · <a id="open-department-test" href="/kiem-thu/tai-khoa/">Thiết bị tại khoa KIỂM THỬ</a> · <a id="open-certification-test" href="/kiem-thu/kiem-dinh/">Kiểm định KIỂM THỬ</a> · <a id="open-maintenance-test" href="/kiem-thu/bao-tri/">Bảo trì, bảo dưỡng KIỂM THỬ</a>'
                        notice+=' · <a id="open-standard" href="'+mount+'/ban-chuan/">Hồ sơ thiết bị liên thông</a>'
                        if read_only:notice='BẢN SAO ĐỐI SOÁT NGUỒN — CHỈ ĐỌC. Chưa vận hành thật. <a href="/ban-chuan/">Hồ sơ liên thông</a> · <a href="/kiem-thu/ban-chuan/">KIỂM THỬ với dữ liệu giả riêng</a>'
                        content=content.replace(b'<body>',('<body><aside id="deployment-scope" class="warning-box">'+notice+'</aside>').encode())
                    return self.send(content,ctype=ctype) if name=='index.html' else self.send_static(content,ctype)
                if path=='/api/bootstrap':
                    if real:
                        if not authentication.configured():return self.send({**bootstrap(),'csrf':None})
                        issued,current=authentication.challenge(self.cookie_token())
                        return self.send({**bootstrap(current['actor_id']),'csrf':current['csrf']},headers={'Set-Cookie':self.auth_cookie(issued)} if issued else None)
                    session=self.session(False)
                    return self.send({**bootstrap(session['actor_id'] if session else None),
                                      'csrf':session['csrf'] if session else bootstrap_token,'mode':mode,'read_only':read_only})
                if path=='/api/health':
                    with connect(db_path) as c:
                        c.execute('PRAGMA query_only=ON');c.execute('BEGIN');release=lifecycle_release_status(c,real)
                    return self.send({'ok':True,'mode':'OPERATIONAL' if release['operational_release_activated'] else mode,'version':VERSION,**SOURCE_PROVENANCE,'repair_mount':mount,**release})
                if path=='/favicon.ico':return self.send(b'',status=204,ctype='image/x-icon')
                if path=='/api/department/devices':
                    filters={key:values[0] for key,values in q.items()}
                    return self.send_list(lambda actor:department.list(actor,filters,read_connection=department_list_slot.connection),department_read=True)
                session=self.session()
                actor_id=session['actor_id']
                if path=='/api/backup-schedule':
                    from cmms.auth import has_global_permission
                    with connect(db_path) as conn:
                        if not real or not has_global_permission(conn,actor_id,'backup'):raise Error('AUTOMATION_GLOBAL_BACKUP_PERMISSION_REQUIRED',403)
                    return self.send(backup_automation.status() if backup_automation else {
                        'enabled':False,'schedule_timezone':'Asia/Ho_Chi_Minh','schedule_time':'17:00',
                        'retention':'FOREVER','catchup':'LATEST_DUE_DAY_ONLY','error':None,'days':[],
                        'last_success_date':None,'free_bytes':None,'required_free_bytes':None,'credential_expiry_warning':False,'credential_expired':False})
                if real and path=='/api/auth/accounts':return self.send(authentication.accounts(actor_id),compress=True)
                if real and path=='/api/auth/bulk/catalog':return self.send(account_bulk.catalog(actor_id))
                if real and path=='/api/auth/bulk/template':
                    return self.send(account_bulk.template(actor_id),ctype='application/vnd.openxmlformats-officedocument.spreadsheetml.sheet',headers={'Content-Disposition':'attachment; filename="mau-tai-khoan.xlsx"'})
                if real and path=='/api/operational/policies':
                    from cmms.operational import policies
                    return self.send(policies(registry,actor_id))
                filters={k:v[0] for k,v in q.items()}
                if path=='/api/reports':
                    return self.send_list(lambda:reports.read(actor_id,filters))
                if path in ('/api/reports/export','/api/reports/print'):
                    if read_only:raise Error('Bản sao chỉ đọc không cho xuất báo cáo',403)
                    report_format=parse_qs(parsed.query,keep_blank_values=True).get('format',['xlsx'])[0]
                    if path.endswith('/export'):
                        if report_format not in ('xlsx','docx'):
                            raise Error('Chọn định dạng Excel hoặc Word cho báo cáo',400)
                        if report_format=='docx' and filters.get('report')!='summary':
                            raise Error('Word sử dụng mẫu báo cáo tổng hợp bảy nhóm',400)
                    from cmms.list_excel import MIME,check_scope
                    from cmms.report_exports import report_workbook,report_document
                    def export_report():
                        check_scope(service,actor_id,'registry_export')
                        result=reports.read(actor_id,filters,export=True)
                        scope={'device_ids':result.pop('export_device_ids',[]),
                               'asset_ids':result.pop('export_asset_ids',[]),
                               'scopes':result.pop('export_scopes',[])}
                        check_scope(service,actor_id,'registry_export',**scope)
                        if path.endswith('/print'):
                            payload=json.dumps(result,ensure_ascii=False,default=str).encode('utf-8')
                        else:
                            exporter=report_document if report_format=='docx' else report_workbook
                            payload=exporter(result,filters)
                        check_scope(service,actor_id,'registry_export',**scope)
                        return payload
                    content=self.run_export(export_report)
                    if path.endswith('/print'):return self.send(content)
                    ctype=('application/vnd.openxmlformats-officedocument.wordprocessingml.document'
                           if report_format=='docx' else MIME)
                    filename='bao-cao-tong-hop-tbyt.docx' if report_format=='docx' else 'bao-cao-tbyt.xlsx'
                    return self.send(content,ctype=ctype,headers={
                        'Content-Disposition':'attachment; filename="'+filename+'"'})
                if path in ('/api/contracts','/api/warranties'):
                    return self.send_list(lambda:contracts.list(actor_id,filters,'contracts' if path=='/api/contracts' else 'warranties'))
                if path=='/api/contracts/options':
                    result=contracts.options(actor_id);self.session();return self.send(result)
                if path.startswith('/api/contracts/detail/'):
                    result=contracts.contract_detail(actor_id,unquote(path.rsplit('/',1)[1]));self.session();return self.send(result)
                if path.startswith('/api/warranties/history/'):
                    result=contracts.history(actor_id,unquote(path.rsplit('/',1)[1]));self.session();return self.send(result)
                if path in ('/api/contracts/export','/api/warranties/export'):
                    kind='contracts' if path=='/api/contracts/export' else 'warranties';fmt=filters.get('format','json')
                    payload,ctype=contracts.export(actor_id,filters,kind,fmt);self.session()
                    return self.send(payload,ctype=ctype,headers={'Content-Disposition':'attachment; filename="'+kind+'.'+fmt+'"'})
                base=security_config.base(self.server.server_port) if real else f'http://127.0.0.1:{self.server.server_port}{mount}'
                if filters.get('format')=='xlsx':
                    from cmms.query import unpaged
                    selection=unpaged(filters)
                    if read_only and path in (
                        '/api/assignment/export','/api/repair/export','/api/maintenance/export','/api/certification/export',
                        '/api/standard/export','/api/liquidation/export','/api/logbook/list-export','/api/registry/catalog-export',
                        '/api/audit/export','/api/dashboard/export','/api/inspection-objects/export','/api/department/month-export',
                    ):raise Error('Bản sao chỉ đọc: dùng xuất JSON tại Hồ sơ liên thông',403)
                    if path=='/api/assignment/export':
                        def read():
                            from cmms.list_excel import SUPPORT
                            result=assignment.list(actor_id,selection,summary=True)
                            rows=result['rows']
                            support=result['support_requests']['rows']
                            return rows,{'asset_ids':[row['asset_id'] for row in rows if row['asset_id']],
                                         'device_ids':[row['device_id'] for row in support],
                                         'scopes':[{'site':row['site'],'using_department_id':row['department_id']} for row in support],
                                         'verify':lambda records:assignment.check_unidentified_export_scope(actor_id,records),
                                         'additional':(('Đề nghị hỗ trợ',SUPPORT,support),)}
                        return self.send_list_excel(actor_id,'registry_export','viec-nhom',read)
                    if path=='/api/repair/export':
                        def read():
                            rows=service.repair_page(actor_id,selection,export=True)['rows']
                            return rows,{'asset_ids':[row['request']['asset_id'] for row in rows],
                                         'scopes':[row['asset'] for row in rows]}
                        return self.send_list_excel(actor_id,'registry_export','bao-hong-sua-chua',read)
                    if path=='/api/maintenance/export':
                        def read():
                            rows=maintenance.list(actor_id,selection)['rows']
                            return rows,{'device_ids':[row['device_id'] for row in rows],
                                         'scopes':[row['device_snapshot']['data'] for row in rows]}
                        return self.send_list_excel(actor_id,'registry_export','bao-tri-bao-duong',read)
                    if path=='/api/certification/export':
                        if filters.get('inspection_group'):require_inspection()
                        def read():
                            rows=certification.list(actor_id,selection)['rows']
                            return rows,{'device_ids':[row['device_id'] for row in rows],
                                         'scopes':[row['data'] for row in rows]}
                        return self.send_list_excel(actor_id,'registry_export','kiem-dinh-kiem-thu',read)
                    if path=='/api/standard/export':
                        def read():
                            rows=standard.list(actor_id,selection,export=True)['devices']
                            return rows,{'device_ids':[row['device_id'] for row in rows],
                                         'scopes':[row['data'] for row in rows],'department_export':True}
                        return self.send_list_excel(actor_id,'registry_export','ho-so-lien-thong',read)
                    if path in ('/api/liquidation/export','/api/logbook/list-export'):
                        name='danh-muc-so-ly-lich'
                        if path=='/api/liquidation/export':
                            category=filters.get('lifecycle_category')
                            if category not in ('PENDING','DISPOSED'):raise Error('Chọn danh sách thanh lý cần xuất',400)
                            name='kho-cho-thanh-ly' if category=='PENDING' else 'tai-san-da-thanh-ly'
                        def read():
                            rows=registry.list(actor_id,selection)
                            return rows,{'device_ids':[row['device_id'] for row in rows],
                                         'scopes':[row['data'] for row in rows]}
                        return self.send_list_excel(actor_id,'registry_export',name,read)
                    if path=='/api/registry/catalog-export':
                        def read():
                            result=registry.catalog_page(actor_id,selection,export=True)
                            names={row['id']:row['name'] for row in result['departments']}
                            rows=[{**row,'department_name':names.get(row['department_id'])} for row in result['rows']]
                            return rows,{}
                        return self.send_list_excel(actor_id,'catalog_edit','don-vi-nhan-su',read)
                    if path=='/api/audit/export':
                        def read():
                            return service.audit_log(actor_id,selection,export=True)['events'],{}
                        return self.send_list_excel(actor_id,'audit','nhat-ky-thao-tac',read)
                    if path=='/api/dashboard/export':
                        from cmms.dashboard import Dashboard
                        if not filters.get('view'):raise Error('Chọn danh sách tại Tổng quan cần xuất',400)
                        def read():
                            result=Dashboard(registry,inspection_groups_enabled=inspection_available()).read(actor_id,selection,export=True)
                            detail=result['detail']
                            if detail['total'] is None:raise Error('Chưa có căn cứ để xuất danh sách Tổng quan này',409)
                            rows=detail['rows']
                            return rows,{'device_ids':[row['device_id'] for row in rows if row['device_id']],
                                         'scopes':result['export_scopes']}
                        return self.send_list_excel(actor_id,'registry_export','tong-quan',read)
                    if path=='/api/inspection-objects/export':
                        require_inspection()
                        def read():
                            from cmms.list_excel import inspection_fold
                            kind=selection.get('kind')
                            group=selection.get('group')
                            if group and (kind!='INSTRUMENT' or group not in ('measuring','safety')):
                                raise Error('Nhóm dụng cụ không hợp lệ',400)
                            q=inspection_fold(selection.get('q','').strip())
                            rows=[row for row in inspection_objects.list(actor_id,kind)
                                  if (not group or row['group_id']==group) and q in inspection_fold(
                                      ' '.join(str(row.get(k) or '') for k in ('name','code','model','serial','site')))]
                            return rows,{'scopes':[{'site':row['site'],'using_department_id':row['department_id']} for row in rows],
                                         'verify':lambda records:inspection_objects.check_export_scope(actor_id,records)}
                        return self.send_list_excel(actor_id,'registry_export','doi-tuong-kiem-dinh',read)
                    if path=='/api/department/month-export':
                        def read():
                            from cmms.list_excel import monthly_sheet
                            month=department.month(actor_id,{k:selection.get(k) for k in ('month','department_id')},export=True)
                            columns,rows=monthly_sheet(month)
                            return rows,{'columns':columns,'scopes':[{'site':site,'using_department_id':month['department']['id']}
                                                                    for site in month['sites']]}
                        return self.send_list_excel(actor_id,'department_export','so-theo-doi-thang',read)
                if path=='/api/assignment/pending-count':return self.send_list(lambda:assignment.list(actor_id,pending_count=True))
                if path=='/api/assignment/tasks':return self.send(assignment.list(actor_id,filters))
                if path=='/api/assignment/settings':return self.send(assignment.settings(actor_id))
                if path=='/api/assignment/route-existing':return self.send(assignment.route_existing_plan(actor_id, filters.get('request_id')))
                if path=='/api/standard/devices':return self.send_list(lambda:standard.list(actor_id,filters),compress=False,gate=scoped_list_slot)
                if path=='/api/standard/export':return self.send(standard.list(actor_id,filters,export=True),headers={'Content-Disposition':'attachment; filename="ho-so-lien-thong.json"'})
                if path.startswith('/api/standard/device/'):
                    return self.send(standard.detail(actor_id,unquote(path.rsplit('/',1)[1]),base))
                if read_only and (path=='/api/registry/export' or path.startswith(('/api/export/','/api/logbook/export/','/api/backup-file/'))):
                    raise Error('Bản sao chỉ đọc: dùng xuất JSON tại Hồ sơ liên thông',403)
                if path=='/api/parts/catalog':
                    require_parts()
                    return self.send(parts.catalog(actor_id))
                if path=='/api/parts/equipment':
                    require_parts()
                    return self.send_list(lambda:parts.equipment_options(actor_id,filters),projection=True)
                if path.startswith('/api/parts/device/'):
                    require_parts()
                    return self.send_list(lambda:parts.detail(actor_id,unquote(path.rsplit('/',1)[1])),projection=True)
                if path=='/api/maintenance/records':return self.send_list(lambda:maintenance.list(actor_id,filters))
                if path=='/api/maintenance/reminders':return self.send(maintenance.reminders(actor_id))
                if path.startswith('/api/maintenance/device/'):
                    return self.send(maintenance.detail(actor_id,unquote(path.rsplit('/',1)[1])))
                if path.startswith('/api/maintenance/record/'):
                    return self.send(maintenance.record(actor_id,unquote(path.rsplit('/',1)[1])))
                if path=='/api/certification/devices':
                    if filters.get('inspection_group'):require_inspection()
                    return self.send_list(lambda:certification.list(actor_id,filters))
                if path=='/api/certification/calendar':
                    result=certification.calendar(actor_id);self.session();return self.send(result)
                if path=='/api/inspection-objects':
                    require_inspection()
                    return self.send_list(lambda:inspection_objects.list(actor_id,filters.get('kind')))
                if path=='/api/inspection-objects/radiation-overview':
                    require_inspection()
                    result=inspection_objects.radiation_overview(actor_id);self.session();return self.send(result)
                if path.startswith('/api/inspection-objects/detail/'):
                    require_inspection()
                    result=inspection_objects.detail(actor_id,unquote(path.rsplit('/',1)[1]));self.session();return self.send(result)
                if path.startswith('/api/inspection-objects/file/'):
                    require_inspection()
                    return self.send_content(inspection_objects.open_file(actor_id,unquote(path.rsplit('/',1)[1])),inline=False)
                if path.startswith('/api/certification/device/'):
                    result=certification.detail(actor_id,unquote(path.rsplit('/',1)[1]),q.get('as_of',[None])[0]);self.session();return self.send(result)
                if path=='/api/certification/export':
                    if filters.get('inspection_group'):require_inspection()
                    result=self.run_export(lambda:certification.export(actor_id,filters))
                    return self.send(result,ctype='application/json; charset=utf-8',headers={'Content-Disposition':'attachment; filename="kiem-dinh-kiem-thu.json"'})
                if path=='/api/department/fault-queue':
                    from cmms.fault_actions import queue
                    return self.send(queue(department,actor_id))
                if path=='/api/department/month':return self.send(department.month(actor_id,filters))
                if path.startswith('/api/department/device/'):
                    return self.send(department.detail(actor_id,unquote(path.rsplit('/',1)[1]),q.get('as_of',[None])[0]))
                if path=='/api/department/export':
                    fmt=filters.get('format','json')
                    return self.send(self.run_export(lambda:department.export(actor_id,filters,fmt)),ctype='application/vnd.openxmlformats-officedocument.spreadsheetml.sheet' if fmt=='xlsx' else 'application/json; charset=utf-8',headers={'Content-Disposition':'attachment; filename="thiet-bi-tai-khoa.'+fmt+'"'})
                if path.startswith('/api/repair/template/'):
                    kind=unquote(path.rsplit('/',1)[1])
                    return self.send(service.blank_form(actor_id,kind),ctype='application/vnd.openxmlformats-officedocument.wordprocessingml.document',headers={'Content-Disposition':f'attachment; filename="{kind}-mau-de-xuat.docx"'})
                if path.startswith('/api/repair/form/'):
                    form=service.export_form(actor_id,unquote(path.rsplit('/',1)[1]),require_ready=q.get('format',['json'])[0]=='docx')
                    if q.get('format',['json'])[0]=='docx':
                        from cmms.forms import export_word
                        return self.send(export_word(form),ctype='application/vnd.openxmlformats-officedocument.wordprocessingml.document',headers={'Content-Disposition':f'attachment; filename="{form["id"]}.docx"'})
                    if q.get('format',['json'])[0]=='html':return self.send(export_form_html(form),ctype='text/html; charset=utf-8')
                    return self.send(form)
                if path.startswith('/api/logbook/device/'):
                    return self.send(logbook.detail(actor_id,unquote(path.rsplit('/',1)[1]),base))
                if path.startswith('/api/logbook/qr/'):
                    return self.send(logbook.qr(actor_id,unquote(path.rsplit('/',1)[1]),base),ctype='image/png')
                if path in ('/api/logbook/labels-pdf','/api/logbook/labels') or path.startswith('/api/logbook/label/'):
                    try:width,gap=float(q.get('paper_width_mm',['104'])[0]),float(q.get('gap_mm',['2'])[0])
                    except ValueError:raise Error('Khổ giấy và khe ngang phải là số',422)
                    # Repeated id values preserve opaque identifiers; retain ids for existing links.
                    ids=[unquote(path.rsplit('/',1)[1])] if path.startswith('/api/logbook/label/') else q.get('id',q.get('ids',[''])[0].split(','))
                    payload=logbook.labels_pdf(actor_id,ids,base,width,gap)
                    self.session()
                    return self.send(payload,ctype='application/pdf',headers={'Content-Disposition':'inline; filename="tem-QR-thiet-bi-50x70.pdf"'})
                if path.startswith('/api/logbook/export/'):
                    payload,ctype,name=logbook.export(actor_id,unquote(path.rsplit('/',1)[1]),base,q.get('format',['docx'])[0])
                    return self.send(payload,ctype=ctype,headers={'Content-Disposition':f'attachment; filename="{name}"'})
                if path.startswith('/api/registry/lifecycle/'):
                    from cmms.lifecycle import Lifecycle
                    return self.send(Lifecycle(registry).detail(actor_id,unquote(path.rsplit('/',1)[1])))
                if path=='/api/registry/devices':return self.send(registry.list(actor_id,filters,include_finance=True))
                if path=='/api/registry/page':return self.send_list(lambda:registry.page(actor_id,filters,include_finance=filters.get('include_finance')!='0'))
                if path in ('/api/liquidation/devices','/api/liquidation/disposed'):
                    category='DISPOSED' if path.endswith('/disposed') else 'PENDING'
                    return self.send_list(lambda:registry.page(actor_id,{**filters,'lifecycle_category':category}),compress=False)
                if path=='/api/registry/filter-options':
                    options=registry.filter_options(actor_id)
                    from cmms.inspection_types import DEVICE_TYPES
                    options['inspection_types']=[{'value':name,'group':group} for name,group in DEVICE_TYPES.items()] if inspection_available() else []
                    return self.send(options,compress=True)
                if path=='/api/registry/summary':return self.send(registry.summary(actor_id,filters))
                if path=='/api/registry/catalogs':return self.send(registry.catalogs(actor_id),compress=True)
                if path=='/api/registry/catalog-page':return self.send(registry.catalog_page(actor_id,filters),compress=True)
                if path=='/api/registry/storage-metrics':return self.send(registry.storage_metrics(actor_id))
                if path.startswith('/api/registry/upload-result/'):
                    return self.send(registry.upload_result(actor_id,unquote(path.rsplit('/',1)[1]),q.get('device_id',[''])[0]))
                if path.startswith('/api/registry/file-status/'):
                    return self.send(registry.file_status(actor_id,unquote(path.rsplit('/',1)[1])))
                if path.startswith('/api/registry/preview/'):
                    return self.send_content(registry.open_file(actor_id,unquote(path.rsplit('/',1)[1]),q.get('kind',['thumb'])[0]),inline=True,preview=True)
                if path.startswith('/api/registry/document-history/'):
                    return self.send(registry.document_history(actor_id,q.get('device_id',[None])[0],unquote(path.rsplit('/',1)[1])))
                if path.startswith('/api/registry/device-history/'):
                    return self.send(registry.detail(actor_id,unquote(path.rsplit('/',1)[1]),history_only=True))
                if path.startswith('/api/registry/device/'):
                    return self.send_list(lambda:registry.detail(actor_id,unquote(path.rsplit('/',1)[1]),q.get('as_of_year',[None])[0],include_finance=True,summary=q.get('summary',['0'])[0]=='1'),compress=False,projection=True)
                if path.startswith('/api/registry/lookup/'):
                    return self.send(registry.lookup(actor_id,unquote(path.rsplit('/',1)[1])))
                if path=='/api/registry/export':
                    payload,ctype,name=self.run_export(lambda:registry.export(actor_id,filters,q.get('format',['json'])[0]))
                    return self.send(payload,ctype=ctype,headers={'Content-Disposition':f'attachment; filename="{name}"'})
                if path.startswith('/api/registry/file/'):
                    content=registry.open_file(actor_id,unquote(path.rsplit('/',1)[1]))
                    inline=not (storage and storage.content_only) and q.get('inline',['0'])[0]=='1' and (content.mime.startswith('image/') or content.mime in ('text/plain','application/pdf'))
                    return self.send_content(content,inline=inline)
                if path=='/api/repair/draft':return self.send(service.draft(actor_id,q.get('action',[''])[0],q.get('entity_id',[''])[0]))
                if path=='/api/repair/requests':return self.send_list(lambda:service.repair_page(actor_id,filters),compress=False,gate=scoped_list_slot)
                if path=='/api/dashboard':
                    from cmms.dashboard import Dashboard
                    return self.send_list(lambda:Dashboard(registry,inspection_groups_enabled=inspection_available()).read(actor_id,filters))
                if path=='/api/overview':return self.send(service.overview(actor_id))
                if path=='/api/assets':return self.send(service.assets(actor_id,q.get('q',[''])[0],q.get('pilot',['1'])[0]!='0',q.get('legacy',['0'])[0]=='1'),compress=True)
                if path.startswith('/api/asset/'):
                    return self.send(service.detail(actor_id,unquote(path.rsplit('/',1)[1]),q.get('request_id',[None])[0]))
                if path=='/api/reconciliation':return self.send(service.import_report(actor_id))
                if path=='/api/audit':return self.send(service.audit_log(actor_id,filters))
                if path.startswith('/api/export/'):
                    asset_id=unquote(path.rsplit('/',1)[1])
                    data=service.export(actor_id,asset_id)
                    with tempfile.TemporaryFile(mode='w+b') as buffer:
                        evidence=set()
                        with zipfile.ZipFile(buffer,'w',zipfile.ZIP_DEFLATED) as archive:
                            archive.writestr('ho-so-mo-phong.json',json.dumps(data,ensure_ascii=False,indent=2))
                            archive.writestr('ho-so-mo-phong.html',export_html(data))
                            for record in data.get('forms',[]):
                                form=service.export_form(actor_id,record['id'])
                                archive.writestr('bieu-mau/'+form['id']+'.json',json.dumps(form,ensure_ascii=False,indent=2))
                                archive.writestr('bieu-mau/'+form['id']+'.html',export_form_html(form))
                                for f in form['files']:
                                    v=f['version']
                                    if v['id'] in evidence or not f['active']:continue
                                    if not v.get('usable',v['safety']=='CLEAN') or v['process_status'] not in ('READY','PRESERVED','NO_BENEFIT'):
                                        raise Error('Bằng chứng đang chờ kiểm tra, cách ly hoặc lỗi; chưa xuất hồ sơ',423)
                                    original=zipfile.ZipInfo('bang-chung/'+v['id']+'/'+v['file_name'],time.localtime()[:6])
                                    original.compress_type=zipfile.ZIP_STORED
                                    with registry.open_file(actor_id,v['id']) as content,archive.open(original,'w') as entry:
                                        for block in content.chunks():entry.write(block)
                                    evidence.add(v['id'])
                        with connect(db_path) as conn:
                            service.asset(conn,service.actor(conn,actor_id,'export'),asset_id,permission='export')
                        for version_id in evidence:
                            status=registry.file_status(actor_id,version_id)
                            if not status.get('usable',status['safety']=='CLEAN') or status['status'] not in ('READY','PRESERVED','NO_BENEFIT'):
                                raise Error('Nguồn bằng chứng đã đổi điều kiện an toàn; xuất lại sau kiểm tra',423)
                        current=service.detail(actor_id,asset_id)
                        if any(current[key]!=data[key] for key in ('asset','registry_data','requests','orders','inspections','releases','handovers','forms')):
                            raise Error('Hồ sơ đã đổi khi xuất; tải lại',409)
                        # Each generated ZIP has a new audit/time snapshot; it cannot resume an older ZIP.
                        return self.send_content(Content(buffer,buffer.tell(),f'ho-so-{asset_id}.zip','application/zip'),allow_range=False)
                if path.startswith('/api/backup-file/'):
                    with connect(db_path) as conn:service.actor(conn,actor_id,'backup')
                    name=unquote(path.rsplit('/',1)[1])
                    if not name.startswith('pilot-') or not name.endswith(('.sqlite3','.zip')) or Path(name).name!=name or '/' in name or '\\' in name:
                        raise Error('Tên bản sao lưu không hợp lệ',400)
                    if backup_scanner is not None:
                        if not manual_download_lock.acquire(blocking=False):
                            raise Error('Một bản sao lưu đang được tải; thử lại sau.',429)
                        try:
                            with ExitStack() as download:
                                if not export_lock.acquire(blocking=False):
                                    raise Error('Một bản sao lưu đang được xử lý; thử lại sau.',429)
                                try:
                                    with backup_lock:
                                        cached = verified_backups.get(name)
                                        if not cached or cached[0] != actor_id or not export_is_current(cached[1], backup_scanner, storage):
                                            raise Error('Gói sao lưu chưa xác minh hoặc đã hết hạn; hãy xác minh lại.',423)
                                        verified = cached[1]
                                        # The duplicate pins the private inode through this transfer.
                                        # Only one download may use its shared file offset at a time.
                                        stream = download.enter_context(os.fdopen(os.dup(verified['file'].fileno()),'rb'))
                                    self.session()
                                    from cmms.db import audit
                                    with connect(db_path) as conn:
                                        conn.execute('BEGIN IMMEDIATE')
                                        service.actor(conn,actor_id,'backup')
                                        audit(conn,actor_id,'BACKUP_DOWNLOAD_AUTHORIZED',name,None,{'sha256':verified['sha256'],'bytes':verified['bytes'],'assurance':verified['assurance']})
                                finally:
                                    export_lock.release()
                                return self.send_content(Content(stream,verified['bytes'],name,'application/zip'))
                        finally:
                            manual_download_lock.release()
                    file=backup_root/name
                    if not file.is_file():raise Error('Không tìm thấy sao lưu',404)
                    if test_tools or real:
                        from cmms.backup import download_block_reason
                        reason=download_block_reason(file.with_suffix('.sqlite3'),storage)
                        if reason:raise Error('Sao lưu được giữ local để phục hồi; chưa được tải vì chứa tệp chưa xác minh an toàn: '+reason,423)
                    if name.endswith('.sqlite3'):
                        manifest=json.loads(file.with_suffix('.manifest.json').read_text('utf-8'))
                        if manifest.get('storage'):raise Error('Bản sao lưu cần cả tệp; tải gói ZIP đã kiểm tra',409)
                    return self.send_content(Content(file.open('rb'),file.stat().st_size,name,'application/zip' if name.endswith('.zip') else 'application/octet-stream'))
                if path.startswith('/api/backup-status/'):
                    with connect(db_path) as conn:service.actor(conn,actor_id,'backup')
                    job_id=path.rsplit('/',1)[1]
                    with backup_lock:
                        job=backup_jobs.get(job_id)
                        if not job or job['actor']!=actor_id:raise Error('Không tìm thấy lượt sao lưu; máy chủ có thể đã khởi động lại. Kiểm tra bản sao lưu trước khi tạo lượt mới.',404)
                        receipt={k:v for k,v in job.items() if k not in ('actor','verifying')}
                    return self.send(receipt)
                raise Error('Không tìm thấy đường dẫn',404)
            except Error as exc:
                self.send({'error':str(exc)},exc.status,headers={'Retry-After':'1'} if exc.status==429 else None)
            except Exception as exc:
                print('GET error:',type(exc).__name__)
                if urlparse(self.path).path.startswith('/api/backup-automation/'):
                    return self.send({'error':'AUTOMATION_UNAVAILABLE'},503)
                self.send({'error':'Lỗi xử lý. Dữ liệu hiện có được giữ nguyên.'},500)

        def do_POST(self):
            file_slot=False
            try:
                self.security()
                path=urlparse(self.path).path
                if real and path in ('/api/scanner/poll','/api/scanner/result','/api/scanner/heartbeat'):
                    from cmms.windows_scanner import handle_exchange
                    return handle_exchange(self,storage.scanner,path.rsplit('/',1)[1])
                if read_only and path!='/api/session':raise Error('Bản sao nguồn chỉ đọc; thao tác thử tại khu vực KIỂM THỬ',403)
                if mount and (path=='/api/import' or (not test_tools and path in ('/api/registry/import-preview','/api/registry/import-commit','/api/registry/catalog-import-preview','/api/registry/catalog-import-commit','/api/backup'))):
                    raise Error('Khu vực kiểm thử riêng không nhập nguồn hoặc truy cập sao lưu chung',403)
                current=self.session(False)
                token=current['csrf'] if current else bootstrap_token
                if not secrets.compare_digest(self.headers.get('X-CSRF-Token',''),token):
                    raise Error('Thiếu hoặc sai mã bảo vệ phiên',403)
                if self.headers.get('Transfer-Encoding'):raise Error('Không hỗ trợ Transfer-Encoding cho upload',400)
                if len(self.headers.get_all('Content-Length',[]))!=1:raise Error('Cần đúng một Content-Length',400)
                if path=='/api/inspection-objects/upload-stream':
                    require_inspection()
                    current=self.session();actor_id=current['actor_id']
                    if self.headers.get('Content-Type')!='application/octet-stream':raise Error('Upload stream cần application/octet-stream',415)
                    raw=self.headers.get('X-Attachment-Metadata','')
                    if not raw or len(raw)>24000:raise Error('Metadata upload thiếu hoặc quá dài',400)
                    data=json.loads(unquote(raw,errors='strict'));length=int(self.headers.get('Content-Length','0'))
                    self.connection.settimeout(10)
                    return self.send(inspection_objects.upload_stream(actor_id,data,self.rfile,length),status=202)
                if path=='/api/registry/upload-stream':
                    current=self.session();actor_id=current['actor_id']
                    if self.headers.get('Content-Type')!='application/octet-stream':raise Error('Upload stream cần application/octet-stream',415)
                    raw=self.headers.get('X-Attachment-Metadata','')
                    if not raw or len(raw)>24000:raise Error('Metadata upload thiếu hoặc quá dài',400)
                    data=json.loads(unquote(raw,errors='strict'))
                    length=int(self.headers.get('Content-Length','0'))
                    self.connection.settimeout(10)
                    return self.send(registry.upload_stream(actor_id,data,self.rfile,length),status=202)
                if path=='/api/contracts/save-file':
                    current=self.session();actor_id=current['actor_id']
                    if self.headers.get('Content-Type')!='application/octet-stream':raise Error('Lưu hợp đồng có tệp cần binary stream',415)
                    length=int(self.headers.get('Content-Length','0'))
                    if length<=6:raise Error('Kích thước metadata/tệp không hợp lệ',413)
                    prefix=self.rfile.read(4)
                    if len(prefix)!=4:raise Error('Thiếu metadata hợp đồng',400)
                    metadata_length=int.from_bytes(prefix,'big')
                    if not 2<=metadata_length<=MAX_JSON_BODY_BYTES or length<=4+metadata_length:raise Error('Kích thước metadata/tệp không hợp lệ',413)
                    data=json.loads(self.rfile.read(metadata_length))
                    return self.send(contracts.save_file(actor_id,data,self.rfile,length-4-metadata_length))
                if self.headers.get('Content-Type','').split(';')[0]!='application/json':raise Error('Cần nội dung JSON',415)
                length=int(self.headers.get('Content-Length','0'))
                if length<=0 or length>MAX_JSON_BODY_BYTES:raise Error('Kích thước yêu cầu không hợp lệ',413)
                if real and path in ('/api/session','/api/auth/activate') and length>4096:raise Error('Login request too large',413)
                if path in ('/api/registry/upload','/api/registry/import-preview','/api/registry/catalog-import-preview','/api/auth/bulk/preview','/api/import'):
                    self.session()
                    if not json_file_slots.acquire(timeout=5):return self.send({'error':'Đang nhận tối đa 2 yêu cầu tệp JSON; thử lại'},429,headers={'Retry-After':'1'})
                    file_slot=True
                data=json.loads(self.rfile.read(length))
                if not isinstance(data,dict):raise Error('Dữ liệu yêu cầu phải là đối tượng JSON',400)
                if real and path=='/api/auth/activate':
                    if set(data)!={'code','password'}:raise Error('Only activation code and password are accepted',400)
                    result=account_activation.activate(self.cookie_token(),self.headers.get('X-CSRF-Token'),data.get('code'),data.get('password'),self.client_address[0])
                    return self.send(result,headers={'Set-Cookie':self.auth_cookie('',True)})
                if real and path=='/api/session':
                    if set(data)!={'username','password'}:raise Error('Only username/password login is accepted',400)
                    sid,new_session=authentication.login(self.cookie_token(),self.headers.get('X-CSRF-Token'),data.get('username'),data.get('password'),self.client_address[0])
                    result=bootstrap(new_session['actor_id']);headers={'Set-Cookie':self.auth_cookie(sid)}
                    if self.headers.get('X-CMMS-CSRF')=='header':
                        headers['X-CSRF-Token']=new_session['csrf']
                        return self.send(result,headers=headers,compress=True)
                    return self.send({**result,'csrf':new_session['csrf']},headers=headers)
                if path=='/api/session':
                    with connect(db_path) as conn:service.actor(conn,data.get('actor_id'))
                    sid=secrets.token_urlsafe(32)
                    new_session={'actor_id':data['actor_id'],'csrf':secrets.token_urlsafe(32)}
                    with session_lock:sessions[sid]=new_session
                    return self.send({**bootstrap(data['actor_id']),'csrf':new_session['csrf']},headers={'Set-Cookie':f'{cookie_name}={sid}; HttpOnly; SameSite=Strict; Path={mount}/'})
                if path=='/api/parts/preview':
                    actor_id=(current or self.session())['actor_id']
                    return self.send_list(lambda:parts.preview(actor_id,data),projection=True,gate=parts_preview_slot)
                current=self.session()
                actor_id=current['actor_id']
                if real and path=='/api/logout':
                    authentication.logout(self.cookie_token())
                    return self.send({'logged_out':True},headers={'Set-Cookie':self.auth_cookie('',True)})
                if real and path.startswith(('/api/auth/bulk/','/api/auth/activation/')):
                    if authentication.clock()-current['created']>600:raise Error('Sign in again before account administration',403)
                    if path=='/api/auth/bulk/preview':return self.send(account_bulk.preview(actor_id,data))
                    if path=='/api/auth/bulk/commit':return self.send(account_bulk.commit(actor_id,data))
                    if path.startswith('/api/auth/activation/'):
                        return self.send(account_activation.manage(actor_id,path.rsplit('/',1)[1],data))
                    raise Error('Unknown account operation',404)
                if real and path.startswith('/api/auth/action/'):
                    if authentication.clock()-current['created']>600:raise Error('Sign in again before account administration',403)
                    return self.send(authentication.manage(actor_id,path.rsplit('/',1)[1],data))
                if real and path=='/api/operational/policy':
                    from cmms.operational import save_policy
                    return self.send(save_policy(registry,actor_id,data))
                if path=='/api/assignment/settings':return self.send(assignment.save_settings(actor_id,data))
                if path.startswith('/api/assignment/action/'):return self.send(assignment.mutate(actor_id,path.rsplit('/',1)[1],data))
                if path.startswith('/api/parts/action/'):
                    require_parts()
                    return self.send(parts.mutate(actor_id,path.rsplit('/',1)[1],data))
                if path.startswith('/api/maintenance/action/'):return self.send(maintenance.mutate(actor_id,path.rsplit('/',1)[1],data))
                if path=='/api/contracts/result':return self.send(contracts.result(actor_id,data.get('request_key'),data))
                if path=='/api/contracts/save':return self.send(contracts.save_contract(actor_id,data))
                if path=='/api/warranties/save':return self.send(contracts.save_warranty(actor_id,data))
                if path=='/api/warranties/amend':return self.send(contracts.amend(actor_id,data))
                if path.startswith('/api/certification/action/'):
                    if path.endswith('/group'):require_inspection()
                    return self.send(certification.mutate(actor_id,path.rsplit('/',1)[1],data,require_group=bool(inspection_enabled or inspection_objects_trial)))
                if path=='/api/inspection-objects/amend':
                    require_inspection()
                    return self.send(inspection_objects.amend(actor_id,data))
                if path in ('/api/inspection-objects/end-link','/api/inspection-objects/replace-document'):
                    require_inspection()
                    return self.send(inspection_objects.end_link(actor_id,data) if path.endswith('/end-link') else inspection_objects.replace_document(actor_id,data))
                if path in ('/api/inspection-objects/create','/api/inspection-objects/attach'):
                    require_inspection()
                    return self.send(inspection_objects.create(actor_id,data) if path.endswith('/create') else inspection_objects.attach(actor_id,data))
                if path=='/api/department/batch':return self.send(department.batch(actor_id,data))
                if path.startswith('/api/department/action/'):
                    return self.send(department.mutate(actor_id,path.rsplit('/',1)[1],data))
                if path=='/api/repair/draft':return self.send(service.save_draft(actor_id,data))
                if path.startswith('/api/registry/lifecycle-action/'):
                    from cmms.lifecycle import Lifecycle
                    return self.send(Lifecycle(registry).mutate(actor_id,path.rsplit('/',1)[1],data))
                if path=='/api/logbook/save':return self.send(logbook.save(actor_id,data))
                if path=='/api/logbook/entry':return self.send(logbook.add_entry(actor_id,data))
                if path=='/api/registry/save' and data.get('inspection_type'):require_inspection()
                registry_routes={'/api/registry/cancel-draft':registry.cancel_draft,'/api/registry/restore-draft':registry.restore_draft,
                    '/api/registry/save':registry.save,'/api/registry/confirm':registry.confirm,
                    '/api/registry/finance-save':registry.save_finance,
                    '/api/registry/catalog-import-preview':registry.preview_catalog_import,
                    '/api/registry/catalog-import-commit':registry.commit_catalog_import,
                    '/api/registry/catalog-save':registry.save_catalog,'/api/registry/link':registry.add_link,
                    '/api/registry/upload':registry.upload,'/api/registry/unlink':registry.unlink_document,
                    '/api/registry/retry-file':registry.retry_file,'/api/registry/import-preview':registry.preview_import,
                    '/api/repair/unlink-file':registry.unlink_repair_file,
                    '/api/registry/import-commit':registry.commit_import}
                if path in registry_routes:return self.send(registry_routes[path](actor_id,data))
                if path.startswith('/api/action/'):
                    action=path.rsplit('/',1)[1]
                    from cmms.service import identifier
                    identifier(data.get('request_key'),'request_key')
                    return self.send(service.mutate(actor_id,action,data.get('entity_id'),data))
                if real and path=='/api/import':raise Error('Use shared-registry preview and confirmed import; legacy source importer is disabled',409)
                if path=='/api/import':
                    with connect(db_path) as conn:service.actor(conn,actor_id,'import')
                    if data.get('use_current_source'):
                        source=DEFAULT_SOURCE
                    else:
                        name=str(data.get('file_name','')).replace('\\','/').rsplit('/',1)[-1]
                        if not name.endswith('.xlsx') or not name or any(c in name for c in ':*?"<>|'):
                            raise Error('Chỉ nhận tên tệp .xlsx hợp lệ',400)
                        try:content=base64.b64decode(data.get('base64',''),validate=True)
                        except Exception:raise Error('Nội dung tệp không hợp lệ',400)
                        if not content.startswith(b'PK') or len(content)>8*1024*1024:raise Error('Tệp không phải xlsx hoặc quá 8 MiB',400)
                        source=root/'sources'/'imports'/hashlib.sha256(content).hexdigest()/name
                        source.parent.mkdir(parents=True,exist_ok=True)
                        source.write_bytes(content)
                    try:report=import_workbook(db_path,source,FINAL_SOURCE,actor_id)
                    except (ValueError,KeyError,zipfile.BadZipFile) as exc:raise Error(str(exc),422)
                    return self.send(report)
                if path=='/api/backup':
                    with connect(db_path) as conn:service.actor(conn,actor_id,'backup')
                    if 'recovery_only' in data:
                        if data['recovery_only'] is not True or 'verify_job_id' in data or 'verify_saved_file' in data:
                            raise Error('Yêu cầu tạo gói khôi phục không hợp lệ.',400)
                        if backup_scanner is None:
                            raise Error('Máy chủ chưa bật xác minh sao lưu.',423)
                        return self.send(background_backup(actor_id,recovery=True),202)
                    if 'verify_job_id' in data:
                        job_id=data['verify_job_id']
                        if not isinstance(job_id,str) or len(job_id)!=32 or any(c not in '0123456789abcdef' for c in job_id):
                            raise Error('Mã lượt sao lưu không hợp lệ.',400)
                        return self.send(background_backup(actor_id,job_id),202)
                    if 'verify_saved_file' in data:
                        file = data['verify_saved_file']
                        if not isinstance(file,str):
                            raise Error('Tên bản sao lưu không hợp lệ.',400)
                        return self.send(background_backup(actor_id,saved_file=file),202)
                    if data.get('background') is True:return self.send(background_backup(actor_id),202)
                    return self.send(create_backup(actor_id))
                raise Error('Không tìm thấy thao tác',404)
            except Error as exc:self.send({'error':str(exc)},exc.status,headers={'Retry-After':'1'} if exc.status==429 and file_slot else None)
            except (json.JSONDecodeError,ValueError,TypeError) as exc:self.send({'error':'Dữ liệu yêu cầu không hợp lệ'},400)
            except Exception as exc:
                print('POST error:',type(exc).__name__)
                self.send({'error':'Lỗi xử lý; thao tác chưa hoàn tất.'},500)
            finally:
                if file_slot:json_file_slots.release()
    Handler.backup_automation=backup_automation
    if real:
        from cmms.deployment import with_liveness
        return with_liveness(Handler)
    return Handler

def legacy_main():
    parser=argparse.ArgumentParser(description='CMMS TBYT kiểm thử local, vai trò mô phỏng')
    parser.add_argument('--db',default=str(ROOT/'data/storage-dev.sqlite3'))
    parser.add_argument('--port',type=int,default=8765)
    parser.add_argument('--import-source',type=Path)
    parser.add_argument('--repair-formulas',type=Path,help='Sửa provenance công thức mảng của batch trùng SHA, có sao lưu trước')
    parser.add_argument('--backup',action='store_true')
    parser.add_argument('--migrate-registry',action='store_true',help='Sao lưu rồi bổ sung hồ sơ tài sản hai mã độc lập')
    parser.add_argument('--migrate-storage',action='store_true',help='Bổ sung metadata storage trên DB thử riêng; không chuyển tệp BLOB cũ')
    parser.add_argument('--storage-config',type=Path)
    parser.add_argument('--storage-run-jobs',action='store_true')
    parser.add_argument('--storage-inventory',type=Path,help='Đối soát chỉ đọc, ghi checkpoint JSON riêng')
    parser.add_argument('--inventory-limit',type=int,default=100)
    parser.add_argument('--inventory-resume',action='store_true')
    parser.add_argument('--inventory-evaluate-gzip',action='store_true',help='Ước lượng gzip bằng stream; không ghi ứng viên hoặc chuyển tệp')
    parser.add_argument('--restore',type=Path)
    parser.add_argument('--to',type=Path)
    args=parser.parse_args()
    config=StorageConfig.load(args.storage_config)
    if args.storage_inventory:
        if not Path(args.db).is_file():parser.error('Inventory cần DB đã có; không tạo hoặc migration')
        print(json.dumps(Storage(args.db,config,read_only=True).inventory(args.storage_inventory,args.inventory_limit,args.inventory_resume,args.inventory_evaluate_gzip),ensure_ascii=True));return
    if args.restore:
        if not args.to:parser.error('--restore cần --to là tệp mới')
        if not Path(args.db).is_file():parser.error('Khôi phục cần --db hiện hành để giữ các quyền mô phỏng đã thu hồi')
        print(json.dumps(restore_database(args.restore,args.to,args.db),ensure_ascii=True))
        return
    initialize(args.db)
    if args.repair_formulas:
        from cmms.migration import repair_array_formula_provenance
        print(json.dumps(repair_array_formula_provenance(args.db,args.repair_formulas,ROOT/'backups'),ensure_ascii=True))
        return
    if args.import_source:
        report=import_workbook(args.db,args.import_source,FINAL_SOURCE)
        print(json.dumps({k:report[k] for k in ['catalog_count','pilot_count','duplicate_import','new_assets','updated_assets']},ensure_ascii=True))
        return
    if args.backup:
        print(json.dumps(backup_database(args.db,ROOT/'backups'),ensure_ascii=True))
        return
    with connect(args.db) as conn:
        empty=conn.execute('SELECT COUNT(*) FROM assets').fetchone()[0]==0
    if empty and DEFAULT_SOURCE.exists():
        import_workbook(args.db,DEFAULT_SOURCE,FINAL_SOURCE)
    with connect(args.db) as conn:
        registry_ready=conn.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='registry_devices'").fetchone()
    if not registry_ready:
        backup_dir=ROOT/'backups' if Path(args.db).resolve()==(ROOT/'data/pilot.sqlite3').resolve() else Path(args.db).resolve().parent/'backups'
        backup_database(args.db,backup_dir)
    migration=initialize_registry(args.db,FINAL_SOURCE)
    with connect(args.db) as conn:
        book_ready=conn.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='logbook_meta'").fetchone()
    if not book_ready:
        backup_dir=ROOT/'backups' if Path(args.db).resolve()==(ROOT/'data/pilot.sqlite3').resolve() else Path(args.db).resolve().parent/'backups'
        backup_database(args.db,backup_dir)
    initialize_logbook(args.db)
    if args.migrate_registry:
        print(json.dumps(migration,ensure_ascii=True));return
    with connect(args.db) as conn:
        storage_ready=conn.execute("SELECT 1 FROM sqlite_master WHERE name='storage_meta'").fetchone()
    if not storage_ready:
        if not args.migrate_storage:parser.error('DB chưa có storage; dùng --migrate-storage trên bản thử riêng đã sao lưu')
        backup_database(args.db,Path(args.db).resolve().parent/'backups')
        initialize_storage(args.db,config)
    storage=Storage(args.db,config)
    if args.storage_run_jobs:
        print(json.dumps({'processed':storage.drain()},ensure_ascii=True));return
    server=ThreadingHTTPServer(('127.0.0.1',args.port),make_handler(args.db,storage=storage))
    server.daemon_threads=True
    stop=threading.Event();worker=threading.Thread(target=worker_loop,args=(storage,stop),daemon=True);worker.start()
    print(f'CMMS pilot LOCAL: http://127.0.0.1:{args.port} (vai tro mo phong)',flush=True)
    try:server.serve_forever()
    except KeyboardInterrupt:pass
    finally:stop.set();server.server_close();worker.join(timeout=2)

def main():
    from web import main as clean_main
    clean_main()

if __name__=='__main__':main()
