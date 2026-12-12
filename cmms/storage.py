"""Attachment bytes for the existing registry. Originals are never reformatted.

One database is one tenant. New canonical bytes are shared within that tenant; document ACLs remain independent.
The filesystem is private; only Registry can authorize a document/version route.
"""
import contextlib
import gzip
import hashlib
import io
import json
import logging
import os
import re
import shutil
import sqlite3
import subprocess
import sys
import tempfile
import threading
import time
import uuid
import zlib
from dataclasses import asdict, dataclass
from pathlib import Path

from .db import audit, connect, js, now
from .scan_verdict import AttestedScanner, CONTEXT_KEY, scan_context
from .service import Error
from .file_limits import MAX_FILE_BYTES

CHUNK = 65536
TOOL_SLOTS = threading.BoundedSemaphore(2)
POLICY = 'PRESERVE_ORIGINAL'
TERMINAL = {'READY', 'PRESERVED', 'NO_BENEFIT', 'QUARANTINE', 'ERROR'}
MIMES = {'png': 'image/png', 'jpg': 'image/jpeg', 'jpeg': 'image/jpeg',
         'pdf': 'application/pdf', 'txt': 'text/plain; charset=utf-8',
         'docx': 'application/vnd.openxmlformats-officedocument.wordprocessingml.document',
         'xlsx': 'application/vnd.openxmlformats-officedocument.spreadsheetml.sheet'}

SCHEMA = '''
CREATE TABLE IF NOT EXISTS storage_meta(key TEXT PRIMARY KEY,value TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS storage_uploads(
 id TEXT PRIMARY KEY,temp_key TEXT NOT NULL UNIQUE,source_sha TEXT,source_bytes INTEGER,
 reserved_bytes INTEGER NOT NULL,version_id TEXT UNIQUE REFERENCES document_versions(id),at REAL NOT NULL);
CREATE TABLE IF NOT EXISTS storage_blobs(
 id TEXT PRIMARY KEY,tenant TEXT NOT NULL,scope TEXT NOT NULL,source_sha TEXT NOT NULL,
 source_bytes INTEGER NOT NULL CHECK(source_bytes>0),storage_key TEXT NOT NULL UNIQUE,
 encoding TEXT NOT NULL CHECK(encoding IN ('raw','gzip')),stored_bytes INTEGER NOT NULL,
 stored_sha TEXT NOT NULL,verification TEXT NOT NULL,created_at TEXT NOT NULL,
 UNIQUE(tenant,scope,source_sha,source_bytes));
CREATE TABLE IF NOT EXISTS storage_attachments(
 version_id TEXT PRIMARY KEY REFERENCES document_versions(id),tenant TEXT NOT NULL,
 scope TEXT NOT NULL,source_sha TEXT NOT NULL,source_bytes INTEGER NOT NULL,mime TEXT NOT NULL,
 upload_id TEXT NOT NULL REFERENCES storage_uploads(id),blob_id TEXT REFERENCES storage_blobs(id),
 policy TEXT NOT NULL DEFAULT 'PRESERVE_ORIGINAL',status TEXT NOT NULL,safety TEXT NOT NULL,
 reason TEXT NOT NULL,scan_tag TEXT,details_json TEXT NOT NULL DEFAULT '{}',elapsed_ms INTEGER);
CREATE TABLE IF NOT EXISTS storage_jobs(
 version_id TEXT PRIMARY KEY REFERENCES storage_attachments(version_id),state TEXT NOT NULL,
 lease_owner TEXT,lease_until REAL NOT NULL DEFAULT 0,attempts INTEGER NOT NULL DEFAULT 0,
 last_error TEXT,publication_key TEXT,started_at REAL,finished_at REAL);
CREATE TABLE IF NOT EXISTS document_unlinks(
 document_id TEXT NOT NULL,device_id TEXT NOT NULL,actor_id TEXT NOT NULL,at TEXT NOT NULL,reason TEXT NOT NULL,
 PRIMARY KEY(document_id,device_id),
 FOREIGN KEY(document_id,device_id) REFERENCES document_asset_links(document_id,device_id));
CREATE TABLE IF NOT EXISTS storage_cache(
 id TEXT PRIMARY KEY,blob_id TEXT NOT NULL REFERENCES storage_blobs(id),kind TEXT NOT NULL,
 config_version TEXT NOT NULL,storage_key TEXT NOT NULL UNIQUE,state TEXT NOT NULL,
 size_bytes INTEGER NOT NULL DEFAULT 0,sha256 TEXT,expires REAL NOT NULL,
 lease_until REAL NOT NULL DEFAULT 0,owner TEXT,reserved_bytes INTEGER NOT NULL DEFAULT 0,
 UNIQUE(blob_id,kind,config_version));
CREATE TABLE IF NOT EXISTS storage_cache_reads(
 id TEXT PRIMARY KEY,cache_id TEXT NOT NULL REFERENCES storage_cache(id),expires REAL NOT NULL);
CREATE TABLE IF NOT EXISTS storage_scratch(
 id TEXT PRIMARY KEY,storage_key TEXT NOT NULL UNIQUE,reserved_bytes INTEGER NOT NULL,expires REAL NOT NULL);
CREATE TRIGGER IF NOT EXISTS storage_blob_no_update BEFORE UPDATE ON storage_blobs
 BEGIN SELECT RAISE(ABORT,'original blob metadata immutable'); END;
CREATE TRIGGER IF NOT EXISTS storage_blob_no_delete BEFORE DELETE ON storage_blobs
 BEGIN SELECT RAISE(ABORT,'original retained; no GC authority'); END;
CREATE TRIGGER IF NOT EXISTS document_unlink_no_update BEFORE UPDATE ON document_unlinks
 BEGIN SELECT RAISE(ABORT,'unlink history immutable'); END;
CREATE TRIGGER IF NOT EXISTS document_unlink_no_delete BEFORE DELETE ON document_unlinks
 BEGIN SELECT RAISE(ABORT,'unlink history immutable'); END;
'''


@dataclass(frozen=True)
class StorageConfig:
    tenant: str = 'local-pilot'
    max_upload_bytes: int = MAX_FILE_BYTES
    max_pixels: int = 16000000
    max_pdf_pages: int = 200
    memory_mb: int = 512
    tool_timeout: int = 30
    lease_seconds: int = 180
    max_attempts: int = 3
    compression_enabled: bool = True
    min_saved_bytes: int = 100
    min_saved_ratio: float = .05
    replacement_enabled: bool = False
    format_optimizers_enabled: bool = False
    preview_enabled: bool = True
    preview_thumb: int = 256
    preview_view: int = 1024
    preview_version: str = 'png-navigation-v1'
    cache_quota_bytes: int = 50 * 1024 * 1024
    cache_ttl_seconds: int = 300
    temp_quota_bytes: int = 256 * 1024 * 1024
    scanner_executable: str | None = None
    scanner_mode: str = 'legacy'
    clamd_socket: str | None = None
    clamd_host: str | None = None
    clamd_port: int = 3310

    def __post_init__(self):
        if not re.fullmatch(r'[A-Za-z0-9_-]{1,64}', self.tenant):
            raise ValueError('Tenant must be a fixed server configuration')
        if self.replacement_enabled or self.format_optimizers_enabled:
            raise ValueError('Format replacement has no approved/tested policy; must remain OFF')
        for field in ('compression_enabled','preview_enabled','replacement_enabled','format_optimizers_enabled'):
            if type(getattr(self,field)) is not bool:raise ValueError('Boolean required: '+field)
        caps = {'max_upload_bytes': (1,MAX_FILE_BYTES), 'max_pixels': (1,16000000),
                'max_pdf_pages': (1,200), 'memory_mb': (128,512), 'tool_timeout': (1,30),
                'lease_seconds': (90,600), 'max_attempts': (1,5), 'preview_thumb': (32,256),
                'preview_view': (256,1024), 'cache_ttl_seconds': (1,3600),
                'cache_quota_bytes': (1,100*1024*1024), 'temp_quota_bytes': (1024,512*1024*1024)}
        for field,(low,high) in caps.items():
            val=getattr(self,field)
            if type(val) is not int or not low <= val <= high:raise ValueError('Limit invalid: '+field)
        if not 0 <= self.min_saved_ratio < 1 or self.min_saved_bytes < 0:raise ValueError('Benefit threshold invalid')
        if not re.fullmatch(r'[A-Za-z0-9_-]{1,64}',self.preview_version):raise ValueError('Invalid preview version')
        if self.scanner_executable and not Path(self.scanner_executable).is_absolute():
            raise ValueError('Scanner must be a trusted absolute executable path')
        if self.scanner_mode not in ('legacy','server-clamd','content-only'):raise ValueError('Invalid server scanner mode')
        if self.scanner_mode=='server-clamd':
            from .server_scanner import ClamDScanner
            ClamDScanner(unix_socket=self.clamd_socket,host=self.clamd_host,port=self.clamd_port,timeout=self.tool_timeout)
        elif self.clamd_socket or self.clamd_host:raise ValueError('Explicit server-clamd mode required')
        if self.scanner_mode=='content-only' and self.scanner_executable:raise ValueError('Content-only mode cannot configure a malware scanner')

    @classmethod
    def load(cls,path=None):
        return cls(**json.loads(Path(path).read_text('utf-8'))) if path else cls()


def initialize_storage(db_path, config=None):
    config=config or StorageConfig()
    with connect(db_path) as c:
        c.executescript(SCHEMA)
        c.execute('BEGIN IMMEDIATE')
        old=c.execute("SELECT value FROM storage_meta WHERE key='tenant'").fetchone()
        if old and old[0] != config.tenant:raise ValueError('Database tenant is immutable; use a separate DB')
        c.execute("INSERT OR IGNORE INTO storage_meta VALUES('tenant',?)",(config.tenant,))
        c.execute("INSERT OR IGNORE INTO storage_meta VALUES('schema','1')")


def hash_file(path):
    h=hashlib.sha256(); size=0
    with Path(path).open('rb') as f:
        for block in iter(lambda:f.read(CHUNK),b''):h.update(block);size+=len(block)
    return h.hexdigest(),size


def safe_name(name):
    if not isinstance(name,str) or not 1 <= len(name) <= 180 or re.search(r'[\\/:*?"<>|\x00-\x1f\x7f]',name) or name.endswith(('.', ' ')):
        raise Error('Tên tệp không an toàn')
    if name.split('.')[0].upper() in {'CON','PRN','AUX','NUL',*[f'COM{i}' for i in range(1,10)],*[f'LPT{i}' for i in range(1,10)]}:
        raise Error('Tên tệp không an toàn')
    extension=name.rsplit('.',1)[-1].lower()
    if extension not in MIMES:raise Error('Chỉ hỗ trợ PNG/JPEG/PDF/TXT/DOCX/XLSX trong pilot',415)
    return extension,MIMES[extension]


def byte_range(header,size):
    if header is None:return 0,size-1,200
    match=re.fullmatch(r'bytes=(\d*)-(\d*)',header)
    if not match or not any(match.groups()):raise Error('Range không hợp lệ hoặc nhiều khoảng chưa được hỗ trợ',416)
    a,b=match.groups()
    try:
        if not a:
            if int(b)<=0:raise Error('Range không hợp lệ',416)
            start=max(0,size-int(b));end=size-1
        else:
            start=int(a);end=min(int(b),size-1) if b else size-1
    except ValueError:raise Error('Range không hợp lệ',416) from None
    if start>=size or end<start:raise Error('Range vượt nội dung',416)
    return start,end,206


def run_json_tool(args,timeout):
    """Bounded output file, not capture pipes. Concurrent Windows pipe EOF can remain inherited.

    No stdin inheritance; no communicate() collecting a potentially unbounded buffer after timeout.
    All workers are our trusted argv program and emit at most a small fixed JSON result.
    """
    if not TOOL_SLOTS.acquire(timeout=timeout):raise Error('Công cụ đang bận; thử lại',429)
    try:
        with tempfile.TemporaryFile(mode='w+b') as output:
            result=subprocess.run(args,stdin=subprocess.DEVNULL,stdout=output,stderr=subprocess.DEVNULL,
                                  timeout=timeout,check=False,close_fds=True)
            output.seek(0);data=output.read(8193)
            if len(data)>8192:raise ValueError('TOOL_OUTPUT_LIMIT')
            return result.returncode,json.loads(data)
    finally:TOOL_SLOTS.release()


class Scanner:
    """Only the configured local ClamAV executable. No public clean/mock switch."""
    def __init__(self,config):self.config=config;self.tag='clamav-local-v1'
    @property
    def available(self):
        p=self.config.scanner_executable
        return bool(p and Path(p).is_file())
    def scan(self,path):
        if not self.available:return {'safety':'UNVERIFIED','reason':'MALWARE_SCANNER_UNAVAILABLE'}
        command=[str(Path(__file__).with_name('storage_worker.py')), 'scan',str(path),
                 str(self.config.memory_mb),self.config.scanner_executable]
        try:
            code,out=run_json_tool([sys.executable,'-X','utf8','-B',*command],self.config.tool_timeout)
            if code!=0 or out.get('safety') not in {'CLEAN','INFECTED','UNVERIFIED'}:raise ValueError()
            return out
        except (OSError,ValueError,subprocess.TimeoutExpired):
            return {'safety':'UNVERIFIED','reason':'MALWARE_SCANNER_ERROR_OR_TIMEOUT'}


class Content:
    """Already verified, bounded file reader. Owns its scratch/lease until close."""
    def __init__(self,stream,size,name,mime,cleanup=None,pulse=None):
        self.stream=stream;self.size=size;self.name=name;self.mime=mime;self.cleanup=cleanup;self.pulse=pulse;self.next_pulse=0
    def chunks(self,start=0,end=None):
        end=self.size-1 if end is None else end
        self.stream.seek(start)
        remaining=end-start+1
        while remaining:
            # Configured leases are at least 90s; per-chunk writes starve concurrent DB readers.
            if self.pulse and time.monotonic()>=self.next_pulse:
                self.pulse();self.next_pulse=time.monotonic()+30
            b=self.stream.read(min(CHUNK,remaining))
            if not b:raise OSError('Verified content changed during response')
            remaining-=len(b);yield b
    def close(self):
        try:self.stream.close()
        finally:
            if self.cleanup:self.cleanup();self.cleanup=None
    def __enter__(self):return self
    def __exit__(self,*_):self.close()


class Storage:
    def __init__(self,db_path,config=None,scanner=None,root=None,hook=None,read_only=False):
        self.db_path=Path(db_path).resolve();self.config=config or StorageConfig();self.read_only=read_only
        self.root=Path(root).resolve() if root else self.db_path.with_suffix('.attachments')
        from .windows_scanner import WindowsScanner
        key=os.environ.get('CMMS_WINDOWS_SCANNER_KEY')
        self.content_only=self.config.scanner_mode=='content-only'
        if self.content_only:
            from .content_policy import NoMalwareScanner
            if scanner is not None:raise ValueError('Content-only mode cannot inject a scanner')
            self.scanner=NoMalwareScanner()
        elif scanner is not None:self.scanner=scanner
        elif self.config.scanner_mode=='server-clamd':
            from .server_scanner import ClamDScanner
            self.scanner=ClamDScanner(unix_socket=self.config.clamd_socket,host=self.config.clamd_host,port=self.config.clamd_port,timeout=self.config.tool_timeout)
        else:self.scanner=WindowsScanner(key) if key else Scanner(self.config)
        self.hook=hook or (lambda _:None)
        self.upload_slots=threading.BoundedSemaphore(2)
        self.read_slots=threading.BoundedSemaphore(2)
        self.stream_slots=threading.BoundedSemaphore(20)
        self.request_slots=threading.BoundedSemaphore(2)
        self.prefer_recheck=False
        connection=contextlib.closing(sqlite3.connect(self.db_path.as_uri()+'?mode=ro',uri=True)) if read_only else connect(self.db_path)
        with connection as c:
            self.has_schema=bool(c.execute("SELECT 1 FROM sqlite_master WHERE name='storage_meta'").fetchone())
            row=c.execute("SELECT value FROM storage_meta WHERE key='tenant'").fetchone() if self.has_schema else None
            if row and row[0]!=self.config.tenant:raise ValueError('Database tenant does not match server configuration')
            if not row and not read_only:raise ValueError('Initialize storage explicitly in an isolated DB first')
            if self.content_only:
                from .content_policy import descriptor,record_policy
                self.content_policy=descriptor(self.config)
                if not read_only:record_policy(c,self.config)

    def path(self,key):
        if not isinstance(key,str) or not re.fullmatch(r'(staging|objects|cache|scratch)/[A-Za-z0-9_./-]+',key) or '..' in key.split('/'):
            raise ValueError('Invalid internal storage key')
        dest=(self.root/key).resolve()
        if not dest.is_relative_to(self.root):raise ValueError('Storage path escaped root')
        return dest

    @staticmethod
    def scope(classification,sites):
        # Document ACLs remain in Registry; canonical bytes never grant access.
        return 'TENANT_ORIGINAL_V1'

    def _temp_used(self,c):
        return c.execute('SELECT COALESCE(SUM(reserved_bytes),0) FROM storage_uploads').fetchone()[0]+c.execute('SELECT COALESCE(SUM(reserved_bytes),0) FROM storage_scratch').fetchone()[0]

    def _scan(self,path):
        try:
            if not self.scanner.available:return {'safety':'UNVERIFIED','reason':'MALWARE_SCANNER_UNAVAILABLE'}
            if isinstance(self.scanner,AttestedScanner):
                digest,size=hash_file(path)
                with connect(self.db_path) as c:
                    rows=c.execute("SELECT * FROM storage_attachments WHERE tenant=? AND source_sha=? AND source_bytes=? AND safety='CLEAN' AND status IN ('READY','PRESERVED','NO_BENEFIT')",(self.config.tenant,digest,size)).fetchall()
                for row in rows:
                    if self.scan_is_current(row):return {'safety':'CLEAN','reason':'SCAN_PROOF_REUSED','evidence':json.loads(row['details_json'])['malware_scan']}
            result=self.scanner.scan(path)
            if not isinstance(result,dict) or result.get('safety') not in {'CLEAN','INFECTED','UNVERIFIED'}:raise ValueError()
            return {'safety':result['safety'],'reason':result.get('reason','SCAN_UNVERIFIED'),**({'evidence':result['evidence']} if 'evidence' in result else {})}
        except Exception:return {'safety':'UNVERIFIED','reason':'MALWARE_SCANNER_ERROR_OR_TIMEOUT'}

    @property
    def scanner(self):return self._scanner

    @scanner.setter
    def scanner(self,value):
        self._scanner=value
        if isinstance(value,AttestedScanner):value.context_recorder=self._record_scan_context

    def _record_scan_context(self,proof):
        if self.read_only:return
        encoded=self.scanner.seal_context(proof,self.config.tenant)
        with connect(self.db_path) as c:
            c.execute('BEGIN IMMEDIATE')
            row=c.execute('SELECT value FROM storage_meta WHERE key=?',(CONTEXT_KEY,)).fetchone()
            old=self.scanner.open_context(row[0],self.config.tenant) if row else None
            if old:
                if old['checked_at']>proof['checked_at']:return
                if all(old[k]==proof[k] for k in ('engine_version','signature_version','signature_updated_at')):return
            c.execute('INSERT INTO storage_meta(key,value) VALUES(?,?) ON CONFLICT(key) DO UPDATE SET value=excluded.value',(CONTEXT_KEY,encoded))
            audit(c,'SIM-QUAN-TRI','FILE_SCANNER_CONTEXT',self.config.tenant,None,{'scanner':self.scanner.tag,'engine_version':proof['engine_version'],'signature_version':proof['signature_version'],'signature_updated_at':proof['signature_updated_at']})

    def scan_is_current(self,attachment,conn=None):
        if not isinstance(self.scanner,AttestedScanner):return True
        try:
            if conn is None:
                with connect(self.db_path) as c:return self.scan_is_current(attachment,c)
            row=conn.execute('SELECT value FROM storage_meta WHERE key=?',(CONTEXT_KEY,)).fetchone()
            context=self.scanner.open_context(row[0],self.config.tenant) if row else None
            proof=json.loads(attachment['details_json']).get('malware_scan',{})
            return attachment['scan_tag']==self.scanner.tag and self.scanner.verifies_original(proof,attachment['source_sha'],attachment['source_bytes'],context=context or {})
        except (KeyError,TypeError,ValueError,IndexError):return False

    def evidence_ready(self,attachment,conn=None):
        if self.content_only:
            from .content_policy import ready
            if conn is None:
                with connect(self.db_path) as c:return self.evidence_ready(attachment,c)
            return ready(conn,attachment,self.content_policy)
        if not attachment or attachment['safety']!='CLEAN' or attachment['status'] not in ('READY','PRESERVED','NO_BENEFIT'):return False
        return self.scan_is_current(attachment,conn) if isinstance(self.scanner,AttestedScanner) else self.scanner.available

    def attachment_status(self,attachment,conn=None):
        if self.content_only:
            from .content_policy import POLICY
            usable=self.evidence_ready(attachment,conn)
            result={k:attachment[k] for k in ('status','safety','reason','policy','elapsed_ms')} if attachment is not None else {'status':'CHECKING','safety':'UNVERIFIED','reason':'LEGACY_CONTENT_VALIDATION_PENDING','policy':'PRESERVE_ORIGINAL'}
            from .content_policy import get
            version=get(attachment,'version_id',get(attachment,'id'))
            if version and get(attachment,'details_json') is None:
                if conn is None:
                    with connect(self.db_path) as c:return self.attachment_status(attachment,c)
                blocked=conn.execute('SELECT value FROM storage_meta WHERE key=?',('content_legacy_block:'+version,)).fetchone()
                if blocked:result.update(status='QUARANTINE',reason=blocked[0])
            result.update(usable=usable,validation_policy=POLICY,content_validation='PASSED' if usable else 'PENDING',malware_scan='NOT_PERFORMED')
            if not usable and result['status'] in ('READY','PRESERVED','NO_BENEFIT'):result.update(status='CHECKING',reason='CONTENT_VALIDATION_PENDING')
            return result
        if attachment is None:return {'status':'PRESERVED','safety':'UNVERIFIED','reason':'LEGACY_REQUIRES_LIVE_SCAN','policy':'PRESERVE_ORIGINAL'}
        result={k:attachment[k] for k in ('status','safety','reason','policy','elapsed_ms')}
        if isinstance(self.scanner,AttestedScanner):
            if attachment['safety']=='CLEAN' and not self.evidence_ready(attachment,conn):
                result.update(status='CHECKING',safety='UNVERIFIED',reason='SCAN_PROOF_NOT_CURRENT')
            elif attachment['status'] in ('CHECKING','PROCESSING') and not self.scanner.available:
                result.update(safety='UNVERIFIED',reason='MALWARE_SCANNER_UNAVAILABLE')
        elif not self.scanner.available:
            result.update(status='QUARANTINE',safety='UNVERIFIED',reason='MALWARE_SCANNER_UNAVAILABLE')
        return result

    def stage(self,stream,length,name):
        safe_name(name)
        limit=min(self.config.max_upload_bytes,MAX_FILE_BYTES)
        if type(length) is not int or not 0 < length <= limit:
            raise Error('Kích thước tệp vượt giới hạn cấu hình',413)
        if not self.upload_slots.acquire(False):raise Error('Đang nhận tối đa 2 tệp; thử lại',429)
        uid=uuid.uuid4().hex;key='staging/'+uid+'.source';file=self.path(key)
        try:
            with connect(self.db_path) as c:
                c.execute('BEGIN IMMEDIATE')
                reserve=length*2+CHUNK
                if self._temp_used(c)+reserve>self.config.temp_quota_bytes:raise Error('Hết hạn mức vùng tạm; quản trị cần đối soát',507)
                if c.execute('SELECT COUNT(*) FROM storage_uploads WHERE version_id IS NULL AND at>?',(time.time()-self.config.lease_seconds,)).fetchone()[0]>=2:raise Error('Đang nhận tối đa 2 tệp',429)
                c.execute('INSERT INTO storage_uploads VALUES(?,?,?,?,?,?,?)',(uid,key,None,None,reserve,None,time.time()))
            file.parent.mkdir(parents=True,exist_ok=True)
            h=hashlib.sha256();left=length
            with file.open('xb') as f:
                while left:
                    b=stream.read(min(CHUNK,left))
                    if not b:raise Error('Tệp gửi bị gián đoạn',400)
                    f.write(b);h.update(b);left-=len(b)
                f.flush();os.fsync(f.fileno())
            with connect(self.db_path) as c:c.execute('UPDATE storage_uploads SET source_sha=?,source_bytes=? WHERE id=?',(h.hexdigest(),length,uid))
            self.hook('staged')
            return {'upload_id':uid,'source_sha':h.hexdigest(),'source_bytes':length,'temp_key':key}
        except BaseException:
            # Only an uncommitted incoming upload may be removed. Published originals never enter this path.
            file.unlink(missing_ok=True)
            with connect(self.db_path) as c:c.execute('DELETE FROM storage_uploads WHERE id=? AND version_id IS NULL',(uid,))
            raise
        finally:self.upload_slots.release()

    def discard_unbound(self,uid):
        with connect(self.db_path) as c:
            c.execute('BEGIN IMMEDIATE')
            row=c.execute('SELECT * FROM storage_uploads WHERE id=? AND version_id IS NULL',(uid,)).fetchone()
            if row:
                self.path(row['temp_key']).unlink(missing_ok=True)
                c.execute('DELETE FROM storage_uploads WHERE id=?',(uid,))

    def attach(self,c,version_id,stage,mime,scope):
        c.execute('UPDATE storage_uploads SET version_id=? WHERE id=? AND version_id IS NULL',(version_id,stage['upload_id']))
        c.execute('INSERT INTO storage_attachments(version_id,tenant,scope,source_sha,source_bytes,mime,upload_id,status,safety,reason) VALUES(?,?,?,?,?,?,?,?,?,?)',
                  (version_id,self.config.tenant,scope,stage['source_sha'],stage['source_bytes'],mime,stage['upload_id'],'CHECKING','UNVERIFIED','WAITING_FOR_CONTENT_VALIDATION' if self.content_only else 'WAITING_FOR_SAFETY_CHECK'))
        c.execute("INSERT INTO storage_jobs(version_id,state) VALUES(?,'QUEUED')",(version_id,))

    def _parse(self,path,name,preview=None):
        args=[sys.executable,'-X','utf8','-B',str(Path(__file__).with_name('storage_worker.py')),
              'preview' if preview else 'inspect',str(path),str(self.config.memory_mb),name,
              str(self.config.max_pixels),str(self.config.max_pdf_pages)]
        if preview:args.extend([str(preview[0]),str(preview[1])])
        try:
            code,out=run_json_tool(args,self.config.tool_timeout)
            if code or not isinstance(out,dict) or not out.get('ok'):raise ValueError(out.get('reason','INVALID_CONTENT'))
            return out
        except subprocess.TimeoutExpired:raise Error('TOOL_TIMEOUT',422)
        except (OSError,ValueError) as exc:raise Error(str(exc) if isinstance(exc,ValueError) else 'TOOL_UNAVAILABLE',422)

    def _claim_content(self):
        from .content_policy import rejected,validated,SCANNER_WAIT
        owner=uuid.uuid4().hex;t=time.time()
        with connect(self.db_path) as c:
            c.execute('BEGIN IMMEDIATE')
            if c.execute("SELECT count(*) FROM storage_jobs WHERE state='RUNNING' AND lease_until>=?",(t,)).fetchone()[0]>=2:return None
            rows=c.execute('''SELECT j.*,a.*,v.file_name,u.temp_key,b.storage_key AS canonical_key,
                b.encoding AS canonical_encoding,b.stored_sha,b.stored_bytes
                FROM storage_jobs j JOIN storage_attachments a USING(version_id)
                JOIN document_versions v ON v.id=j.version_id JOIN storage_uploads u ON u.id=a.upload_id
                LEFT JOIN storage_blobs b ON b.id=a.blob_id
                WHERE j.state<>'RUNNING' OR j.lease_until<? ORDER BY u.at''',(t,)).fetchall()
            for row in rows:
                if rejected(c,row):
                    if row['state'] in ('QUEUED','RUNNING'):
                        c.execute("UPDATE storage_jobs SET state='FAILED',lease_until=0,last_error='KNOWN_REJECTED_ORIGINAL' WHERE version_id=?",(row['version_id'],))
                        if row['status']!='QUARANTINE':c.execute("UPDATE storage_attachments SET status='QUARANTINE',reason='KNOWN_REJECTED_ORIGINAL' WHERE version_id=?",(row['version_id'],))
                        audit(c,'SYSTEM_FILE_PROCESSING','FILE_CONTENT_BLOCKED',row['version_id'],None,{'reason':'KNOWN_REJECTED_ORIGINAL'})
                    continue
                if row['state']=='DONE' and validated(row,self.content_policy):continue
                if row['state']=='FAILED' and row['reason'] not in SCANNER_WAIT:continue
                transition=row['state'] in ('DONE','FAILED')
                attempts=0 if transition else row['attempts']
                if attempts>=self.config.max_attempts:continue
                c.execute("UPDATE storage_jobs SET state='RUNNING',lease_owner=?,lease_until=?,attempts=?,started_at=?,last_error=NULL WHERE version_id=?",(owner,t+self.config.lease_seconds,attempts+1,t,row['version_id']))
                c.execute("UPDATE storage_attachments SET status='CHECKING' WHERE version_id=?",(row['version_id'],))
                if transition:audit(c,'SYSTEM_FILE_PROCESSING','FILE_CONTENT_REVALIDATION',row['version_id'],{'status':row['status'],'safety':row['safety'],'scan_tag':row['scan_tag'],'reason':row['reason']},{'policy':self.content_policy,'malware_scan_performed':False})
                return {**dict(row),'owner':owner,'recheck':bool(row['blob_id'])}
        return None

    def _revalidate_content(self,job,start):
        from .content_policy import proof
        source=self.path(job['canonical_key'])
        if hash_file(source)!=(job['stored_sha'],job['stored_bytes']):raise Error('CANONICAL_STORED_CORRUPT',409)
        self._verify_encoded(source,job['canonical_encoding'],job['source_sha'],job['source_bytes'])
        if job['canonical_encoding']=='raw':info=self._parse(source,job['file_name'])
        else:
            with self._scratch(job['source_bytes']) as scratch:
                with gzip.open(source,'rb') as src,scratch.open('xb') as dst:
                    left=job['source_bytes']
                    while left:
                        block=src.read(min(CHUNK,left))
                        if not block:raise Error('DECODE_SIZE_MISMATCH',409)
                        dst.write(block);left-=len(block)
                    if src.read(1):raise Error('DECODE_SIZE_MISMATCH',409)
                if hash_file(scratch)!=(job['source_sha'],job['source_bytes']):raise Error('DECODE_HASH_MISMATCH',409)
                info=self._parse(scratch,job['file_name'])
        self._verify_encoded(source,job['canonical_encoding'],job['source_sha'],job['source_bytes'])
        info={**json.loads(job['details_json']),**info,'content_validation':proof(job,self.content_policy)}
        with connect(self.db_path) as c:
            c.execute('BEGIN IMMEDIATE')
            self._finish_rows(c,job,'PRESERVED','NOT_SCANNED','CONTENT_VALIDATED_NO_MALWARE_SCAN',info,start)
        return True

    def claim(self):
        if self.content_only:return self._claim_content()
        refresh=getattr(self.scanner,'refresh_health',None)
        if refresh:refresh()  # Network/profile persistence occurs before any SQLite writer transaction.
        windows=isinstance(self.scanner,AttestedScanner)
        if windows and not self.scanner.available:return None
        owner=uuid.uuid4().hex;t=time.time()
        with connect(self.db_path) as c:
            c.execute('BEGIN IMMEDIATE')
            if c.execute("SELECT count(*) FROM storage_jobs WHERE state='RUNNING' AND lease_until>=?",(t,)).fetchone()[0]>=(1 if windows else 2):return None
            query="SELECT j.*,a.*,v.file_name,u.temp_key,b.storage_key AS canonical_key,b.encoding AS canonical_encoding,b.stored_sha,b.stored_bytes FROM storage_jobs j JOIN storage_attachments a USING(version_id) JOIN document_versions v ON v.id=j.version_id JOIN storage_uploads u ON u.id=a.upload_id LEFT JOIN storage_blobs b ON b.id=a.blob_id WHERE j.state='QUEUED' OR (j.state='RUNNING' AND j.lease_until<?) ORDER BY u.at LIMIT 1"
            row=c.execute(query,(t,)).fetchone()
            if windows and (not row or self.prefer_recheck):
                current=self.scanner.current_evidence
                old=c.execute("SELECT a.version_id FROM storage_attachments a JOIN storage_jobs j USING(version_id) JOIN storage_blobs b ON b.id=a.blob_id WHERE j.state='DONE' AND a.safety='CLEAN' AND (COALESCE(a.scan_tag,'')<>? OR COALESCE(json_extract(CASE WHEN json_valid(a.details_json) THEN a.details_json ELSE '{}' END,'$.malware_scan.engine_version'),'')<>? OR COALESCE(json_extract(CASE WHEN json_valid(a.details_json) THEN a.details_json ELSE '{}' END,'$.malware_scan.signature_version'),'')<>?) LIMIT 1",(self.scanner.tag,current['engine_version'],current['signature_version'])).fetchone()
                if old:
                    c.execute("UPDATE storage_jobs SET state='QUEUED',attempts=0,lease_until=0 WHERE version_id=?",(old[0],))
                    c.execute("UPDATE storage_attachments SET status='CHECKING',reason='SCANNER_VERSION_CHANGED' WHERE version_id=?",(old[0],))
                    audit(c,'SIM-QUAN-TRI','FILE_RECHECK_QUEUED',old[0],None,{'reason':'SCANNER_VERSION_CHANGED'})
                    row=c.execute(query,(t,)).fetchone()
            if not row:return None
            if row['attempts']>=self.config.max_attempts:
                c.execute("UPDATE storage_jobs SET state='FAILED',last_error='RETRY_LIMIT' WHERE version_id=?",(row['version_id'],))
                c.execute("UPDATE storage_attachments SET status='ERROR',reason='RETRY_LIMIT' WHERE version_id=?",(row['version_id'],))
                audit(c,'SIM-QUAN-TRI','FILE_RETRY_LIMIT',row['version_id'],None,{'status':'ERROR','reason':'RETRY_LIMIT'})
                return None
            c.execute("UPDATE storage_jobs SET state='RUNNING',lease_owner=?,lease_until=?,attempts=attempts+1,started_at=? WHERE version_id=?",(owner,t+self.config.lease_seconds,t,row['version_id']))
            c.execute("UPDATE storage_attachments SET status='CHECKING' WHERE version_id=?",(row['version_id'],))
            recheck=bool(row['blob_id'] and row['reason']=='SCANNER_VERSION_CHANGED')
            self.prefer_recheck=not recheck
            return {**dict(row),'owner':owner,'recheck':recheck}

    def _recheck_original(self,job,start):
        source=self.path(job['canonical_key'])
        if hash_file(source)!=(job['stored_sha'],job['stored_bytes']):
            self.quarantine(job['version_id'],'CANONICAL_STORED_CORRUPT');raise Error('CANONICAL_STORED_CORRUPT',409)
        self._verify_encoded(source,job['canonical_encoding'],job['source_sha'],job['source_bytes'])
        if job['canonical_encoding']=='raw':scan=self._scan(source)
        else:
            # One-time server recheck of retained gzip originals; never ask the user to upload again.
            with self._scratch(job['source_bytes']) as scratch:
                with gzip.open(source,'rb') as src,scratch.open('xb') as dst:
                    left=job['source_bytes']
                    while left:
                        block=src.read(min(CHUNK,left))
                        if not block:raise Error('DECODE_SIZE_MISMATCH',409)
                        dst.write(block);left-=len(block)
                    if src.read(1):raise Error('DECODE_SIZE_MISMATCH',409)
                if hash_file(scratch)!=(job['source_sha'],job['source_bytes']):raise Error('DECODE_HASH_MISMATCH',409)
                self._parse(scratch,job['file_name']);scan=self._scan(scratch)
        if scan.get('reason') in {'WINDOWS_SCANNER_TIMEOUT','SERVER_SCANNER_ERROR_OR_TIMEOUT'}:raise Error('SCANNER_TIMEOUT',503)
        if scan.get('reason') in {'MALWARE_SCANNER_UNAVAILABLE','WINDOWS_SCANNER_BUSY','WINDOWS_SCANNER_UNAVAILABLE','WINDOWS_SCANNER_CONTEXT_CHANGED','SERVER_SCANNER_CONTEXT_CHANGED'} or scan.get('safety')=='CLEAN' and not self.scanner.verifies_original(scan.get('evidence',{}),job['source_sha'],job['source_bytes']):
            with connect(self.db_path) as c:
                c.execute('BEGIN IMMEDIATE');self._owned(c,job)
                c.execute("UPDATE storage_jobs SET state='QUEUED',attempts=attempts-1,lease_until=0,last_error='WAITING_FOR_CURRENT_SCANNER' WHERE version_id=?",(job['version_id'],))
            return False
        try:details=json.loads(job['details_json'])
        except (TypeError,ValueError):raise Error('STORED_METADATA_REQUIRES_RECONCILIATION',409) from None
        if 'evidence' in scan:details['malware_scan']=scan['evidence']
        with connect(self.db_path) as c:
            c.execute('BEGIN IMMEDIATE')
            clean=scan.get('safety')=='CLEAN'
            self._finish_rows(c,job,'PRESERVED' if clean else 'QUARANTINE',scan.get('safety','UNVERIFIED'),scan.get('reason','SCAN_UNVERIFIED'),details,start)
        return True

    def _owned(self,c,job):
        r=c.execute('SELECT * FROM storage_jobs WHERE version_id=?',(job['version_id'],)).fetchone()
        if not r or r['lease_owner']!=job['owner'] or r['state']!='RUNNING' or r['lease_until']<time.time():raise Error('JOB_LEASE_LOST',409)

    def _compress(self,source,candidate):
        with source.open('rb') as src,candidate.open('xb') as dst:
            with gzip.GzipFile(filename='',mode='wb',fileobj=dst,mtime=0,compresslevel=6) as zipped:
                shutil.copyfileobj(src,zipped,CHUNK)
            dst.flush();os.fsync(dst.fileno())

    def _verify_encoded(self,file,encoding,expected_sha,expected_bytes):
        h=hashlib.sha256();size=0
        opener=gzip.open if encoding=='gzip' else open
        with opener(file,'rb') as f:
            for block in iter(lambda:f.read(CHUNK),b''):
                size+=len(block)
                if size>expected_bytes:raise Error('DECODE_SIZE_MISMATCH',409)
                h.update(block)
        if size!=expected_bytes or h.hexdigest()!=expected_sha:raise Error('DECODE_HASH_MISMATCH',409)

    def run_one(self):
        job=self.claim()
        if not job:
            if self.content_only:
                from .content_policy import queue_legacy
                return queue_legacy(self)
            return False
        start=time.monotonic();source=self.path(job['temp_key']);candidate=self.path('staging/'+job['upload_id']+'.gzip')
        try:
            self.hook('claimed')
            if job['recheck']:
                return self._revalidate_content(job,start) if self.content_only else self._recheck_original(job,start)
            if hash_file(source)!=(job['source_sha'],job['source_bytes']):raise Error('STAGED_SOURCE_CORRUPT',409)
            info=self._parse(source,job['file_name'])
            scan={'safety':'NOT_SCANNED'} if self.content_only else self._scan(source)
            if self.content_only:
                from .content_policy import proof
                prior=json.loads(job['details_json']);info={**prior,**info,'content_validation':proof(job,self.content_policy)}
            if 'evidence' in scan:info['malware_scan']=scan['evidence']
            self.hook('scanned')
            if scan.get('reason') in {'WINDOWS_SCANNER_TIMEOUT','SERVER_SCANNER_ERROR_OR_TIMEOUT'}:raise Error('SCANNER_TIMEOUT',503)
            if isinstance(self.scanner,AttestedScanner) and (scan.get('reason') in {'MALWARE_SCANNER_UNAVAILABLE','WINDOWS_SCANNER_BUSY','WINDOWS_SCANNER_UNAVAILABLE','WINDOWS_SCANNER_CONTEXT_CHANGED','SERVER_SCANNER_CONTEXT_CHANGED'} or scan.get('safety')=='CLEAN' and not self.scanner.verifies_original(scan.get('evidence',{}),job['source_sha'],job['source_bytes'])):
                with connect(self.db_path) as c:
                    c.execute('BEGIN IMMEDIATE');self._owned(c,job)
                    c.execute("UPDATE storage_jobs SET state='QUEUED',attempts=attempts-1,lease_until=0,last_error=? WHERE version_id=?",(scan['reason'],job['version_id']))
                    c.execute("UPDATE storage_attachments SET status='CHECKING',reason='WAITING_FOR_SCANNER' WHERE version_id=?",(job['version_id'],))
                return False
            if not self.content_only and scan.get('safety')!='CLEAN':
                self._finish(job,'QUARANTINE',scan.get('safety','UNVERIFIED'),scan.get('reason','SCAN_UNVERIFIED'),info,start)
                return True
            with connect(self.db_path) as c:
                c.execute('BEGIN IMMEDIATE');self._owned(c,job)
                c.execute("UPDATE storage_attachments SET status='PROCESSING' WHERE version_id=?",(job['version_id'],))
            encoding='raw';chosen=source;reason='ORIGINAL_BYTES_PRESERVED';status='PRESERVED'
            info['policy']=POLICY;info['format_replacement']='OFF';info['stdlib_gzip']=sys.version.split()[0]
            info['zlib_runtime']=zlib.ZLIB_RUNTIME_VERSION
            if self.config.compression_enabled and not isinstance(self.scanner,AttestedScanner):
                candidate.unlink(missing_ok=True)  # This exact unpublished candidate only; never a canonical key.
                try:
                    self._compress(source,candidate)
                    saved=job['source_bytes']-candidate.stat().st_size
                    info['candidate_bytes']=candidate.stat().st_size
                    if saved>=self.config.min_saved_bytes and saved/job['source_bytes']>=self.config.min_saved_ratio:
                        self._verify_encoded(candidate,'gzip',job['source_sha'],job['source_bytes'])
                        chosen=candidate;encoding='gzip';status='READY';reason='GZIP_BYTE_ROUNDTRIP_VERIFIED'
                    else:status='NO_BENEFIT';reason='GZIP_NO_BENEFIT'
                except OSError as exc:
                    if getattr(exc,'errno',None)==28:raise
                    reason='GZIP_FAILED_ORIGINAL_PRESERVED'
                except Exception:reason='GZIP_UNVERIFIED_ORIGINAL_PRESERVED'
            self._verify_encoded(chosen,encoding,job['source_sha'],job['source_bytes'])
            # Opaque composite key preserves scope isolation and avoids Windows MAX_PATH overflow.
            object_key=hashlib.sha256(js([self.config.tenant,job['scope'],job['source_sha'],job['source_bytes']]).encode()).hexdigest()
            key=f'objects/{object_key[:2]}/{object_key}.{encoding}'
            with connect(self.db_path) as c:
                c.execute('BEGIN IMMEDIATE');self._owned(c,job)
                c.execute('UPDATE storage_jobs SET publication_key=? WHERE version_id=?',(key,job['version_id']))
            self.hook('publication_intent')
            with connect(self.db_path) as c:
                c.execute('BEGIN IMMEDIATE');self._owned(c,job)
                existing=c.execute('SELECT * FROM storage_blobs WHERE tenant=? AND source_sha=? AND source_bytes=? ORDER BY created_at,id LIMIT 1',(self.config.tenant,job['source_sha'],job['source_bytes'])).fetchone()
                if existing:
                    if hash_file(self.path(existing['storage_key']))!=(existing['stored_sha'],existing['stored_bytes']):raise Error('CANONICAL_STORED_CORRUPT',409)
                    self._verify_encoded(self.path(existing['storage_key']),existing['encoding'],job['source_sha'],job['source_bytes'])
                    blob_id=existing['id'];encoding=existing['encoding']
                else:
                    target=self.path(key);target.parent.mkdir(parents=True,exist_ok=True)
                    if target.exists():self._verify_encoded(target,encoding,job['source_sha'],job['source_bytes'])
                    else:
                        publish=target.parent/('publishing-'+uuid.uuid4().hex)
                        with chosen.open('rb') as src,publish.open('xb') as dst:
                            shutil.copyfileobj(src,dst,CHUNK);dst.flush();os.fsync(dst.fileno())
                        os.replace(publish,target)
                    self.hook('published')
                    stored_sha,stored_bytes=hash_file(target);blob_id='BLB-'+uuid.uuid4().hex
                    c.execute('INSERT INTO storage_blobs VALUES(?,?,?,?,?,?,?,?,?,?,?)',(blob_id,self.config.tenant,job['scope'],job['source_sha'],job['source_bytes'],key,encoding,stored_bytes,stored_sha,'SHA256_AND_SIZE_BYTE_ROUNDTRIP',now()))
                self._finish_rows(c,job,status,'NOT_SCANNED' if self.content_only else 'CLEAN','CONTENT_VALIDATED_NO_MALWARE_SCAN' if self.content_only else reason,info,start,blob_id)
            self.hook('committed')
            # After DB reference + verified immutable publication. This is staging cleanup, not original GC.
            source.unlink(missing_ok=True);candidate.unlink(missing_ok=True)
            with connect(self.db_path) as c:c.execute('UPDATE storage_uploads SET reserved_bytes=0 WHERE id=?',(job['upload_id'],))
            return True
        except Exception as exc:
            reason=str(exc) if isinstance(exc,Error) else type(exc).__name__
            retry=isinstance(exc,OSError) or reason in {'JOB_LEASE_LOST','SCANNER_TIMEOUT'}
            with connect(self.db_path) as c:
                c.execute('BEGIN IMMEDIATE')
                row=c.execute('SELECT * FROM storage_jobs WHERE version_id=?',(job['version_id'],)).fetchone()
                if row and row['lease_owner']==job['owner']:
                    c.execute('UPDATE storage_jobs SET state=?,last_error=?,lease_until=0 WHERE version_id=?',('QUEUED' if retry and row['attempts']<self.config.max_attempts else 'FAILED',reason,job['version_id']))
                    if self.content_only:c.execute('UPDATE storage_attachments SET status=?,reason=? WHERE version_id=?',('ERROR' if retry else 'QUARANTINE',reason,job['version_id']))
                    else:c.execute('UPDATE storage_attachments SET status=?,safety=?,reason=? WHERE version_id=?',('ERROR' if retry else 'QUARANTINE','UNVERIFIED','SCANNER_VERSION_CHANGED' if job['recheck'] and retry else reason,job['version_id']))
                    audit(c,'SIM-QUAN-TRI','FILE_PROCESS_FAILURE',job['version_id'],None,{'reason':reason,'retry':retry})
            return True

    def _finish_rows(self,c,job,status,safety,reason,details,start,blob_id=None):
        self._owned(c,job)
        elapsed=round((time.monotonic()-start)*1000)
        scan_tag=self.scanner.tag
        if self.content_only:
            from .content_policy import rejected
            if rejected(c,job):raise Error('KNOWN_REJECTED_ORIGINAL',423)
            scan_tag=job['scan_tag']
            safety=job['safety'] if scan_tag or 'malware_scan' in details else 'NOT_SCANNED'
        c.execute('UPDATE storage_attachments SET blob_id=COALESCE(?,blob_id),status=?,safety=?,reason=?,scan_tag=?,details_json=?,elapsed_ms=? WHERE version_id=?',
                  (blob_id,status,safety,reason,scan_tag,js(details),elapsed,job['version_id']))
        c.execute("UPDATE storage_jobs SET state='DONE',lease_until=0,finished_at=?,last_error=NULL WHERE version_id=?",(time.time(),job['version_id']))
        audit(c,'SIM-QUAN-TRI','FILE_PROCESS',job['version_id'],None,{'status':status,'safety':safety,'policy':POLICY,'reason':reason,'elapsed_ms':elapsed,**({'content_validation':details['content_validation'],'malware_scan_performed':False} if self.content_only else {'malware_scan':details['malware_scan']} if 'malware_scan' in details else {})})
        original=blob_id or job['blob_id']
        if isinstance(self.scanner,AttestedScanner) and original:
            clean=safety=='CLEAN';proof=details.get('malware_scan',{})
            rows=c.execute("SELECT a.* FROM storage_attachments a JOIN storage_jobs j USING(version_id) WHERE a.blob_id=? AND a.version_id<>? AND (j.state='DONE' AND a.safety='CLEAN' OR ?=0)",(original,job['version_id'],int(clean))).fetchall()
            for row in rows:
                info=json.loads(row['details_json']);info['malware_scan']=proof
                c.execute('UPDATE storage_attachments SET status=?,safety=?,reason=?,scan_tag=?,details_json=? WHERE version_id=?',(row['status'] if clean else 'QUARANTINE',safety,reason,self.scanner.tag,js(info),row['version_id']))
                audit(c,'SIM-QUAN-TRI','FILE_SHARED_ORIGINAL_RECHECK',row['version_id'],None,{'source_sha':job['source_sha'],'safety':safety,'malware_scan':proof})

    def _finish(self,job,status,safety,reason,details,start):
        with connect(self.db_path) as c:
            c.execute('BEGIN IMMEDIATE');self._finish_rows(c,job,status,safety,reason,details,start)

    def drain(self,limit=100):
        self.recover_completed_staging()
        count=0
        while count<limit and self.run_one():count+=1
        return count

    def recover_completed_staging(self):
        """Only DONE clean attachments with a verified canonical source can lose redundant staging."""
        with connect(self.db_path) as c:
            c.execute('BEGIN IMMEDIATE')
            rows=c.execute("SELECT a.*,u.temp_key,b.storage_key,b.encoding,b.stored_sha,b.stored_bytes FROM storage_attachments a JOIN storage_uploads u ON u.id=a.upload_id JOIN storage_jobs j USING(version_id) JOIN storage_blobs b ON b.id=a.blob_id WHERE j.state='DONE' AND u.reserved_bytes>0").fetchall()
            for row in rows:
                if self.content_only:
                    if not self.evidence_ready(row,c):continue
                elif row['safety']!='CLEAN':continue
                p=self.path(row['storage_key'])
                if hash_file(p)!=(row['stored_sha'],row['stored_bytes']):continue
                self._verify_encoded(p,row['encoding'],row['source_sha'],row['source_bytes'])
                stage=self.path(row['temp_key'])
                if stage.is_file() and hash_file(stage)!=(row['source_sha'],row['source_bytes']):continue
                stage.unlink(missing_ok=True);self.path('staging/'+row['upload_id']+'.gzip').unlink(missing_ok=True)
                c.execute('UPDATE storage_uploads SET reserved_bytes=0 WHERE id=?',(row['upload_id'],))
            # Expired read scratch is a disposable decoded copy, never an upload/original namespace.
            for row in c.execute('SELECT * FROM storage_scratch WHERE expires<?',(time.time(),)).fetchall():
                if not row['storage_key'].startswith('scratch/'):raise ValueError('Invalid scratch namespace')
                self.path(row['storage_key']).unlink(missing_ok=True)
                c.execute('DELETE FROM storage_scratch WHERE id=?',(row['id'],))

    def restage_retained(self,c,version_id):
        """Admin retry only, within Registry transaction. Restaging never implies a CLEAN scan."""
        row=c.execute('SELECT a.*,u.temp_key,b.storage_key,b.encoding,b.stored_sha,b.stored_bytes FROM storage_attachments a JOIN storage_uploads u ON u.id=a.upload_id LEFT JOIN storage_blobs b ON b.id=a.blob_id WHERE a.version_id=?',(version_id,)).fetchone()
        if not row:raise Error('Không tìm thấy tệp',404)
        if self.content_only:
            from .content_policy import rejected
            if rejected(c,row):raise Error('Tệp có kết quả cách ly hoặc lỗi toàn vẹn; không tự giải phóng khi đổi chính sách',423)
        stage=self.path(row['temp_key'])
        if stage.is_file():return
        if not row['storage_key']:raise Error('Không còn nguồn staging để thử lại',409)
        reserve=row['source_bytes']*2+CHUNK
        if self._temp_used(c)+reserve>self.config.temp_quota_bytes:raise Error('Hết hạn mức staging để thử lại',507)
        source=self.path(row['storage_key'])
        if hash_file(source)!=(row['stored_sha'],row['stored_bytes']):raise Error('CANONICAL_STORED_CORRUPT',409)
        self._verify_encoded(source,row['encoding'],row['source_sha'],row['source_bytes'])
        stage.parent.mkdir(parents=True,exist_ok=True)
        opener=gzip.open if row['encoding']=='gzip' else open
        with opener(source,'rb') as src,stage.open('xb') as dst:
            shutil.copyfileobj(src,dst,CHUNK);dst.flush();os.fsync(dst.fileno())
        c.execute('UPDATE storage_uploads SET reserved_bytes=? WHERE id=?',(reserve,row['upload_id']))

    def retry(self,version_id):
        with connect(self.db_path) as c:
            c.execute('BEGIN IMMEDIATE')
            row=c.execute('SELECT a.*,u.temp_key FROM storage_attachments a JOIN storage_uploads u ON u.id=a.upload_id WHERE a.version_id=?',(version_id,)).fetchone()
            if not row or not self.path(row['temp_key']).is_file():raise Error('Không còn nguồn staging để thử lại; không phục dựng từ suy đoán',409)
            if self.content_only:
                from .content_policy import rejected
                if rejected(c,row):raise Error('KNOWN_REJECTED_ORIGINAL',423)
            if c.execute('SELECT state FROM storage_jobs WHERE version_id=?',(version_id,)).fetchone()[0]=='RUNNING':raise Error('Tệp đang được xử lý',409)
            c.execute("UPDATE storage_jobs SET state='QUEUED',attempts=0,lease_until=0 WHERE version_id=?",(version_id,))
            if self.content_only:c.execute("UPDATE storage_attachments SET status='CHECKING',reason='ADMIN_RETRY' WHERE version_id=?",(version_id,))
            else:c.execute("UPDATE storage_attachments SET status='CHECKING',safety='UNVERIFIED',reason='ADMIN_RETRY' WHERE version_id=?",(version_id,))

    def quarantine(self,version_id,reason):
        with connect(self.db_path) as c:
            c.execute('BEGIN IMMEDIATE')
            rows=c.execute('SELECT version_id,status,reason FROM storage_attachments WHERE version_id=? OR blob_id=(SELECT blob_id FROM storage_attachments WHERE version_id=?)',(version_id,version_id)).fetchall()
            for row in rows:
                if row['status']!='QUARANTINE' or row['reason']!=reason:
                    if self.content_only:c.execute("UPDATE storage_attachments SET status='QUARANTINE',reason=? WHERE version_id=?",(reason,row['version_id']))
                    else:c.execute("UPDATE storage_attachments SET status='QUARANTINE',safety='UNVERIFIED',reason=? WHERE version_id=?",(reason,row['version_id']))
                    audit(c,'SIM-QUAN-TRI','FILE_QUARANTINE',row['version_id'],None,{'reason':reason})

    @contextlib.contextmanager
    def _scratch(self,size):
        sid=uuid.uuid4().hex;key='scratch/'+sid+'.source';path=self.path(key)
        try:
            with connect(self.db_path) as c:
                # This is resource admission, before any source byte is opened.
                # A busy writer must not become a slow, unhandled download 500.
                c.execute('PRAGMA busy_timeout=5000')
                c.execute('BEGIN IMMEDIATE')
                if self._temp_used(c)+size>self.config.temp_quota_bytes:raise Error('Vùng tạm đã đầy',507)
                if c.execute('SELECT count(*) FROM storage_scratch WHERE expires>?',(time.time(),)).fetchone()[0]>=2:raise Error('Đang đọc tối đa 2 tệp',429)
                c.execute('INSERT INTO storage_scratch VALUES(?,?,?,?)',(sid,key,size,time.time()+self.config.lease_seconds))
        except sqlite3.OperationalError as error:
            if getattr(error,'sqlite_errorcode',0)&255 not in (sqlite3.SQLITE_BUSY,sqlite3.SQLITE_LOCKED):raise
            raise Error('Đang giữ chỗ vùng tạm đọc tệp; thử lại',429) from error
        path.parent.mkdir(parents=True,exist_ok=True)
        try:yield path
        finally:
            path.unlink(missing_ok=True)
            with connect(self.db_path) as c:c.execute('DELETE FROM storage_scratch WHERE id=?',(sid,))

    def open_original(self,row):
        """Registry authorizes the document before any byte is opened."""
        if self.content_only or not isinstance(self.scanner,AttestedScanner):return self._open_original_checked(row)
        with connect(self.db_path) as c:
            a=c.execute('SELECT a.*,b.storage_key,b.encoding,b.stored_sha,b.stored_bytes FROM storage_attachments a LEFT JOIN storage_blobs b ON b.id=a.blob_id WHERE a.version_id=?',(row['id'],)).fetchone()
        # Gzip retains bounded decoding; a matching server proof avoids another AV scan on each read.
        if not a or a['encoding']!='raw':return self._open_original_checked(row)
        if a['tenant']!=self.config.tenant:raise Error('Không tìm thấy tệp',404)
        try:proof=json.loads(a['details_json']).get('malware_scan',{})
        except (ValueError,TypeError):raise Error('Bằng chứng quét không hợp lệ; tệp được giữ để đối soát',423)
        if (a['safety']!='CLEAN' or a['status'] not in {'READY','PRESERVED','NO_BENEFIT'}
                or not self.scan_is_current(a)):
            raise Error('Tệp đang chờ kiểm tra an toàn; chưa được mở',423)
        if not self.stream_slots.acquire(timeout=5):raise Error('Đang mở tối đa 20 tệp; thử lại',429)
        stream=None
        try:
            if not self.read_slots.acquire(timeout=5):raise Error('Đang kiểm tra toàn vẹn tệp; thử lại',429)
            try:
                stream=self.path(a['storage_key']).open('rb');h=hashlib.sha256();size=0
                for block in iter(lambda:stream.read(CHUNK),b''):
                    size+=len(block)
                    if size>a['source_bytes']:raise Error('ORIGINAL_INTEGRITY_FAILED',409)
                    h.update(block)
                if (h.hexdigest(),size)!=(a['source_sha'],a['source_bytes']) or (h.hexdigest(),size)!=(a['stored_sha'],a['stored_bytes']):raise Error('ORIGINAL_INTEGRITY_FAILED',409)
                if not self.scan_is_current(a):raise Error('Máy quét hoặc chữ ký đã đổi; tệp chờ kiểm tra lại',423)
                stream.seek(0)
            finally:self.read_slots.release()
            return Content(stream,size,row['file_name'],a['mime'],self.stream_slots.release)
        except BaseException as exc:
            if stream:stream.close()
            self.stream_slots.release()
            if isinstance(exc,OSError) or isinstance(exc,Error) and exc.status==409:self.quarantine(row['id'],'ORIGINAL_INTEGRITY_FAILED')
            if isinstance(exc,OSError):raise Error('Không đọc được bản gốc; tệp bị chặn để đối soát',409) from None
            raise

    def _open_original_checked(self,row):
        """Legacy compatibility: preserve full parse and scan checks."""
        vid=row['id']
        with connect(self.db_path) as c:
            checked=c.execute('SELECT * FROM storage_attachments WHERE version_id=?',(vid,)).fetchone()
        attested=isinstance(self.scanner,AttestedScanner) and self.evidence_ready(checked)
        if not self.content_only and not self.scanner.available and not attested:
            if isinstance(self.scanner,AttestedScanner):raise Error('Tệp đang chờ kiểm tra an toàn; bản gốc được giữ nguyên',423)
            self.quarantine(vid,'MALWARE_SCANNER_UNAVAILABLE')
            raise Error('Tệp cách ly: chưa có bộ quét mã độc khả dụng',423)
        if not self.read_slots.acquire(timeout=5):raise Error('Đang đọc tối đa 2 tệp; thử lại',429)
        ctx=None
        try:
            with connect(self.db_path) as c:
                attachment=c.execute('SELECT a.*,b.storage_key,b.encoding,b.stored_sha,b.stored_bytes FROM storage_attachments a LEFT JOIN storage_blobs b ON b.id=a.blob_id WHERE a.version_id=?',(vid,)).fetchone()
                if attachment:
                    if attachment['tenant']!=self.config.tenant:raise Error('Không tìm thấy tệp',404)
                    if (not self.evidence_ready(attachment,c) if self.content_only else attachment['safety']!='CLEAN' or attachment['status'] not in {'READY','PRESERVED','NO_BENEFIT'}):
                        raise Error('Tệp đang kiểm tra, cách ly hoặc lỗi; chưa được tải',423)
                    sha=attachment['source_sha'];size=attachment['source_bytes'];mime=attachment['mime']
                else:
                    if self.content_only:raise Error('Tệp cũ đang chờ kiểm tra nội dung; chưa được tải',423)
                    legacy=c.execute('SELECT rowid,sha256,mime,size_bytes FROM file_contents WHERE sha256=?',(row['file_sha256'],)).fetchone()
                    if not legacy:raise Error('Không tìm thấy nội dung',404)
                    sha=legacy['sha256'];size=legacy['size_bytes'];mime=legacy['mime']
            if not 0<size<=64*1024*1024:raise Error('Tệp vượt giới hạn đọc an toàn',413)
            ctx=self._scratch(size);scratch=ctx.__enter__()
            h=hashlib.sha256();actual=0
            with scratch.open('xb') as dst:
                if attachment:
                    path=self.path(attachment['storage_key'])
                    if hash_file(path)!=(attachment['stored_sha'],attachment['stored_bytes']):raise Error('STORED_FILE_CORRUPT',409)
                    opener=gzip.open if attachment['encoding']=='gzip' else open
                    src=opener(path,'rb');closer=src.close
                else:
                    db=connect(self.db_path);src=db.blobopen('file_contents','content',legacy['rowid'],readonly=True)
                    closer=lambda:(src.close(),db.close())
                try:
                    for b in iter(lambda:src.read(CHUNK),b''):
                        actual+=len(b)
                        if actual>size:raise Error('DECODE_SIZE_MISMATCH',409)
                        dst.write(b);h.update(b)
                finally:closer()
            if actual!=size or h.hexdigest()!=sha:raise Error('DECODE_HASH_MISMATCH',409)
            if self.content_only:
                if not self.evidence_ready(attachment):raise Error('Tệp chờ kiểm tra nội dung; bản gốc được giữ nguyên',423)
            elif attested:
                if not self.evidence_ready(attachment):raise Error('Bằng chứng quét đã đổi; tệp chờ kiểm tra lại',423)
            else:
                # Legacy has no trusted proof; retain full inspection and live scan.
                self._parse(scratch,row['file_name'])
                result=self._scan(scratch)
                if result.get('safety')!='CLEAN' or not self.scanner.available:
                    reason=result.get('reason','SCAN_UNVERIFIED');self.quarantine(vid,reason)
                    raise Error('Tệp cách ly: bộ quét chưa xác nhận an toàn',423)
            def cleanup():
                try:ctx.__exit__(None,None,None)
                finally:self.read_slots.release()
            def pulse():
                with connect(self.db_path) as c:c.execute('UPDATE storage_scratch SET expires=? WHERE storage_key=?',(time.time()+self.config.lease_seconds,scratch.relative_to(self.root).as_posix()))
            return Content(scratch.open('rb'),size,row['file_name'],mime,cleanup,pulse)
        except BaseException as exc:
            if isinstance(exc,Error) and exc.status in {409,422}:self.quarantine(vid,'ORIGINAL_INTEGRITY_OR_PARSER_FAILED')
            elif isinstance(exc,OSError):self.quarantine(vid,'ORIGINAL_READ_ERROR')
            try:
                if ctx:ctx.__exit__(None,None,None)
            finally:self.read_slots.release()
            if isinstance(exc,OSError):raise Error('Không đọc được bản gốc; tệp đã bị chặn để đối soát',409) from None
            raise

    def cache_gc(self,c=None):
        if c is None:
            with connect(self.db_path) as conn:
                conn.execute('BEGIN IMMEDIATE');return self.cache_gc(conn)
        t=time.time();c.execute('DELETE FROM storage_cache_reads WHERE expires<?',(t,))
        rows=c.execute('SELECT * FROM storage_cache WHERE expires<? AND lease_until<? AND NOT EXISTS(SELECT 1 FROM storage_cache_reads WHERE cache_id=storage_cache.id)',(t,t)).fetchall()
        for row in rows:
            self.path(row['storage_key']).unlink(missing_ok=True)
            self.path(row['storage_key']+'.building').unlink(missing_ok=True)
            c.execute('DELETE FROM storage_cache WHERE id=?',(row['id'],))
        return len(rows)

    def open_preview(self,row,kind='thumb'):
        if not self.config.preview_enabled or kind not in {'thumb','view'}:raise Error('Xem trước chưa được bật hoặc loại không hợp lệ',404)
        original=self.open_original(row)  # Includes live ACL via caller + live malware rescan BEFORE cache hit.
        try:
            if not original.mime.startswith('image/'):raise Error('PDF/Office preview chưa được bật; dùng tải bản gốc',415)
            with connect(self.db_path) as c:
                blob=c.execute('SELECT blob_id FROM storage_attachments WHERE version_id=?',(row['id'],)).fetchone()
            if not blob or not blob[0]:raise Error('Tệp cũ giữ nguyên; preview chưa chuyển đổi',409)
            config_version=self.config.preview_version+'-'+str(self.config.preview_thumb)+'-'+str(self.config.preview_view)
            cid=hashlib.sha256(js([blob[0],kind,config_version]).encode()).hexdigest()
            owner=uuid.uuid4().hex;key='cache/'+cid+'.png';path=self.path(key);build=self.path(key+'.building')
            size=self.config.preview_thumb if kind=='thumb' else self.config.preview_view
            reserve=size*size*4+CHUNK
            with connect(self.db_path) as c:
                c.execute('BEGIN IMMEDIATE');self.cache_gc(c)
                total=c.execute('SELECT COALESCE(SUM(size_bytes+reserved_bytes),0) FROM storage_cache').fetchone()[0]
                hit=c.execute('SELECT * FROM storage_cache WHERE id=?',(cid,)).fetchone()
                # A lowered quota also blocks hits until admin TTL cleanup/inventory resolves overage.
                if total>self.config.cache_quota_bytes:raise Error('Cache vượt hạn mức hiện hành',507)
                if hit and hit['state']=='READY' and hit['expires']>time.time():pass
                elif hit:raise Error('Xem trước đang tạo hoặc chờ hết lease; thử lại',429)
                else:
                    if total+reserve>self.config.cache_quota_bytes:raise Error('Hết hạn mức cache xem trước',507)
                    if c.execute("SELECT count(*) FROM storage_cache WHERE state='BUILDING' AND lease_until>?",(time.time(),)).fetchone()[0]>=2:raise Error('Đang tạo tối đa 2 bản xem trước',429)
                    c.execute('INSERT INTO storage_cache(id,blob_id,kind,config_version,storage_key,state,expires,lease_until,owner,reserved_bytes) VALUES(?,?,?,?,?,?,?,?,?,?)',
                              (cid,blob[0],kind,config_version,key,'BUILDING',time.time()+self.config.lease_seconds,time.time()+self.config.lease_seconds,owner,reserve))
            if not hit:
                try:
                    path.parent.mkdir(parents=True,exist_ok=True)
                    self._parse(Path(original.stream.name),row['file_name'],(build,size))
                    self.hook('preview_built')
                    sha,bytes_=hash_file(build)
                    if bytes_>reserve:raise Error('Preview vượt reservation',507)
                    with connect(self.db_path) as c:
                        c.execute('BEGIN IMMEDIATE')
                        current=c.execute('SELECT * FROM storage_cache WHERE id=?',(cid,)).fetchone()
                        if not current or current['owner']!=owner or current['lease_until']<time.time():raise Error('PREVIEW_LEASE_LOST',409)
                        total=c.execute('SELECT COALESCE(SUM(size_bytes+reserved_bytes),0) FROM storage_cache WHERE id<>?',(cid,)).fetchone()[0]
                        if total+bytes_>self.config.cache_quota_bytes:raise Error('Hết hạn mức cache xem trước',507)
                        os.replace(build,path)
                        c.execute("UPDATE storage_cache SET state='READY',size_bytes=?,sha256=?,reserved_bytes=0,lease_until=0,expires=? WHERE id=?",(bytes_,sha,time.time()+self.config.cache_ttl_seconds,cid))
                except BaseException:
                    build.unlink(missing_ok=True)
                    with connect(self.db_path) as c:c.execute("DELETE FROM storage_cache WHERE id=? AND state='BUILDING' AND owner=?",(cid,owner))
                    raise
            lease=uuid.uuid4().hex
            with connect(self.db_path) as c:
                c.execute('BEGIN IMMEDIATE')
                current=c.execute("SELECT * FROM storage_cache WHERE id=? AND state='READY'",(cid,)).fetchone()
                if not current or current['expires']<time.time():raise Error('Preview đã hết hạn',409)
                if hash_file(path)!=(current['sha256'],current['size_bytes']):raise Error('PREVIEW_CORRUPT',409)
                c.execute('INSERT INTO storage_cache_reads VALUES(?,?,?)',(lease,cid,time.time()+self.config.lease_seconds))
                stream=path.open('rb')
            def cleanup():
                with connect(self.db_path) as c:c.execute('DELETE FROM storage_cache_reads WHERE id=?',(lease,))
            def pulse():
                with connect(self.db_path) as c:c.execute('UPDATE storage_cache_reads SET expires=? WHERE id=?',(time.time()+self.config.lease_seconds,lease))
            return Content(stream,current['size_bytes'],'preview-navigation.png','image/png',cleanup,pulse)
        finally:original.close()

    def metrics(self,version_ids,global_admin=False):
        with connect(self.db_path) as c:
            rows=[dict(r) for r in c.execute('SELECT * FROM storage_attachments WHERE tenant=?',(self.config.tenant,)) if r['version_id'] in version_ids]
            blob_ids={r['blob_id'] for r in rows if r['blob_id']}
            blobs=[dict(r) for r in c.execute('SELECT * FROM storage_blobs WHERE tenant=?',(self.config.tenant,)) if r['id'] in blob_ids]
            logical=sum(r['source_bytes'] for r in rows);published=sum(r['source_bytes'] for r in rows if r['blob_id'])
            unique=sum(b['source_bytes'] for b in blobs);stored=sum(b['stored_bytes'] for b in blobs)
            cache_rows=[r for r in c.execute('SELECT * FROM storage_cache') if r['blob_id'] in blob_ids]
            cache_reserved=sum(r['reserved_bytes'] for r in cache_rows)
            cache=sum(r['size_bytes'] for r in cache_rows)
            for r in cache_rows:
                build=self.path(r['storage_key']+'.building')
                if build.is_file():cache+=build.stat().st_size
            temps=0
            for r in rows:
                u=c.execute('SELECT * FROM storage_uploads WHERE id=?',(r['upload_id'],)).fetchone()
                for key in (u['temp_key'],'staging/'+u['id']+'.gzip'):
                    p=self.path(key)
                    if p.is_file():temps+=p.stat().st_size
            scratch=unbound=unreferenced=0
            if global_admin:
                for r in c.execute('SELECT * FROM storage_scratch'):
                    p=self.path(r['storage_key'])
                    if p.is_file():scratch+=p.stat().st_size
                for r in c.execute('SELECT * FROM storage_uploads WHERE version_id IS NULL'):
                    p=self.path(r['temp_key'])
                    if p.is_file():unbound+=p.stat().st_size
                known={r[0] for r in c.execute('SELECT storage_key FROM storage_blobs')}
                objects=self.root/'objects'
                if objects.exists():unreferenced=sum(p.stat().st_size for p in objects.rglob('*') if p.is_file() and p.relative_to(self.root).as_posix() not in known)
            return {'measure':'logical file bytes; not allocated disk blocks',
                    'scope':'ALL_RECORDS_INCLUDING_RETAINED' if global_admin else 'CURRENT_AUTHORIZED_DOCUMENT_VERSIONS',
                    'source_upload_bytes':logical,
                    'published_reference_bytes':published,'unique_source_bytes':unique,'original_stored_bytes':stored,
                    'dedup_avoided_bytes':published-unique,'unique_compression_saved_bytes':unique-stored,
                    'cache_bytes':cache,'cache_reserved_bytes':cache_reserved,'cache_including_reservation_bytes':cache+cache_reserved,
                    'staging_and_candidate_bytes':temps,'active_read_scratch_bytes':scratch,
                    'unbound_incoming_bytes':unbound,'unreferenced_object_bytes_review_only':unreferenced,
                    'total_before_bytes':logical,'total_after_including_temp_cache_bytes':stored+cache+temps+scratch+unbound+unreferenced,
                    'status_counts':{s:sum(r['status']==s for r in rows) for s in sorted(TERMINAL|{'CHECKING','PROCESSING'})},
                    'process_ms':sum(r['elapsed_ms'] or 0 for r in rows),'replacement_enabled':False}

    def inventory(self,checkpoint=None,limit=None,resume=False,evaluate=False):
        """Read-only batch survey. Does not initialize, migrate, scan-clean or convert."""
        db_sha=hash_file(self.db_path)[0]
        if limit is not None and (type(limit) is not int or not 1<=limit<=1000):raise ValueError('Inventory batch limit must be 1–1000')
        target=Path(checkpoint).resolve() if checkpoint else None
        if target and (target==self.db_path or target.is_relative_to(self.root)):raise ValueError('Checkpoint must be outside DB/storage')
        if resume:
            if not target or not target.is_file():raise ValueError('Resume needs an existing checkpoint')
            report=json.loads(target.read_text('utf-8'))
            if report.get('database_sha')!=db_sha or report.get('evaluate')!=evaluate:raise ValueError('DB/config changed; restart inventory rather than reuse stale checkpoint')
        else:
            report={'mode':'DRY_RUN_READ_ONLY','database_sha':db_sha,'replacement_enabled':False,'missing':[],'corrupt':[],
                    'orphans':[],'legacy':[],'blobs':[],'checkpoint':None,'conversion':'NOT_AUTHORIZED',
                    'staging':[],'lossless_eligible':'NO_APPROVED_FORMAT_POLICY_EVALUATION_ONLY','evaluate':evaluate,'complete':False,'processed':[]}
        done=set(report['processed']);batch=0;total=0
        uri=self.db_path.as_uri()+'?mode=ro'
        with contextlib.closing(sqlite3.connect(uri,uri=True)) as c:
            c.row_factory=sqlite3.Row;c.execute('BEGIN');known=set()
            for b in c.execute('SELECT * FROM storage_blobs ORDER BY id') if self.has_schema else []:
                known.add(b['storage_key']);p=self.path(b['storage_key'])
                token='blob:'+b['id'];total+=1
                if token in done:
                    if not p.is_file() or hash_file(p)!=(b['stored_sha'],b['stored_bytes']):raise ValueError('Previously checked file changed; restart inventory')
                    continue
                if limit is not None and batch>=limit:continue
                if not p.is_file():report['missing'].append(b['id'])
                else:
                    try:
                        if hash_file(p)!=(b['stored_sha'],b['stored_bytes']):raise ValueError()
                        self._verify_encoded(p,b['encoding'],b['source_sha'],b['source_bytes'])
                    except Exception:report['corrupt'].append(b['id'])
                entry={'id':b['id'],'source_bytes':b['source_bytes'],'stored_bytes':b['stored_bytes'],'encoding':b['encoding']}
                if evaluate and p.is_file() and b['id'] not in report['corrupt']:
                    opener=gzip.open if b['encoding']=='gzip' else open
                    with opener(p,'rb') as src:entry['gzip_estimate_bytes']=self._gzip_estimate(src)
                report['blobs'].append(entry);done.add(token);batch+=1
                report['checkpoint']=token
            for f in c.execute('SELECT rowid,sha256,size_bytes FROM file_contents ORDER BY sha256'):
                token='legacy:'+f['sha256'];total+=1
                if token in done or (limit is not None and batch>=limit):continue
                with c.blobopen('file_contents','content',f['rowid'],readonly=True) as content:
                    h=hashlib.sha256();size=0
                    for block in iter(lambda:content.read(CHUNK),b''):h.update(block);size+=len(block)
                valid=h.hexdigest()==f['sha256'] and size==f['size_bytes']
                refs=c.execute('SELECT count(*) FROM document_versions WHERE file_sha256=?',(f['sha256'],)).fetchone()[0]
                entry={'sha256':f['sha256'],'source_bytes':size,'hash_valid':valid,'references':refs,'safety':'UNVERIFIED','conversion':'OFF','existing_dedup_avoided_bytes':max(0,refs-1)*size}
                if evaluate and valid:
                    with c.blobopen('file_contents','content',f['rowid'],readonly=True) as content:entry['gzip_estimate_bytes']=self._gzip_estimate(content)
                    entry['potential_unique_compression_bytes']=max(0,size-entry['gzip_estimate_bytes'])
                report['legacy'].append(entry);done.add(token);batch+=1;report['checkpoint']=token
                if not valid:report['corrupt'].append('legacy:'+f['sha256'])
            if self.has_schema:
                for row in c.execute('SELECT u.*,a.blob_id FROM storage_uploads u LEFT JOIN storage_attachments a ON a.upload_id=u.id'):
                    known.update((row['temp_key'],'staging/'+row['id']+'.gzip'));p=self.path(row['temp_key'])
                    if not row['version_id']:continue  # An incoming body is unverified; never promote/convert it.
                    if not p.is_file() and row['blob_id']:continue  # Clean publication no longer requires redundant staging.
                    token='staging:'+row['id'];total+=1
                    if token in done:
                        if not p.is_file() or hash_file(p)!=(row['source_sha'],row['source_bytes']):raise ValueError('Previously checked staging changed; restart inventory')
                        continue
                    if limit is not None and batch>=limit:continue
                    valid=p.is_file() and hash_file(p)==(row['source_sha'],row['source_bytes'])
                    report['staging'].append({'version_id':row['version_id'],'hash_valid':valid,'safety':'UNCHANGED_NO_PROMOTION'})
                    if not p.is_file():report['missing'].append(token)
                    elif not valid:report['corrupt'].append(token)
                    done.add(token);batch+=1;report['checkpoint']=token
                for row in c.execute('SELECT storage_key FROM storage_cache'):known.update((row[0],row[0]+'.building'))
                for row in c.execute('SELECT storage_key FROM storage_scratch'):known.add(row[0])
        if self.root.exists():
            report['orphans']=[p.relative_to(self.root).as_posix() for p in self.root.rglob('*') if p.is_file() and p.relative_to(self.root).as_posix() not in known]
        if hash_file(self.db_path)[0]!=db_sha:raise ValueError('DB changed during dry-run; start a new checkpoint')
        report['processed']=sorted(done);report['complete']=len(done)==total;report['batch_processed']=batch
        report['orphans_action']='REVIEW_ONLY_MAY_INCLUDE_INFLIGHT_NO_DELETE'
        if target:
            target.parent.mkdir(parents=True,exist_ok=True);target.write_text(json.dumps(report,ensure_ascii=False,indent=2),'utf-8')
        return report

    @staticmethod
    def _gzip_estimate(stream):
        compressor=zlib.compressobj(6,wbits=31);size=0
        for b in iter(lambda:stream.read(CHUNK),b''):size+=len(compressor.compress(b))
        return size+len(compressor.flush())


def worker_loop(storage,stop):
    """The durable queue survives this disposable thread/server. At most one worker per server."""
    try:storage.recover_completed_staging()
    except (OSError,Error,sqlite3.OperationalError):pass  # Retained originals are never promoted on recovery errors.
    while not stop.is_set():
        try:
            worked=storage.run_one()
            from .service import Service
            Service(storage.db_path,storage).reconcile_pending()
        except (OSError,sqlite3.OperationalError) as exc:
            logging.getLogger(__name__).warning('Attachment worker will retry after %s',type(exc).__name__)
            stop.wait(.5);continue
        if not worked:stop.wait(.5)
