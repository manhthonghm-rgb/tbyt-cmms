"""Add-only lifecycle migration with separate staging and explicit production gates."""
import json
import hashlib
import re
import sqlite3
import zipfile
from pathlib import Path

from .auth import guard
from .db import audit, connect, js, now, verify_audit
from .lifecycle import SCHEMA
from .service import Error

STAGING_MARKER='ISOLATED_OPERATIONAL_LIFECYCLE_STAGING_V1'
SCHEMA_VERSION='2'
PRODUCTION_KEY='lifecycle_production_activation'
PRODUCTION_MODE='EXPLICIT_OPERATIONAL_LIFECYCLE_V1'
BASE_INDEXES=(
    'CREATE INDEX registry_list_order ON registry_devices(recorded_at,device_id)',
    "CREATE INDEX registry_scope_codes ON registry_devices(json_extract(data_json,'$.site'),json_extract(data_json,'$.using_department_id'),json_extract(data_json,'$.bhxh_code'),json_type(data_json,'$.bhxh_code'))",
)
PERFORMANCE_INDEXES=(
    "CREATE INDEX registry_quantity_status ON registry_quantity_sources(json_extract(assessment_json,'$.status'),device_id)",
    "CREATE INDEX lifecycle_category ON lifecycle_events(CASE WHEN COALESCE(json_extract(payload_json,'$.disposition'),'MANAGED')<>'MANAGED' THEN json_extract(payload_json,'$.disposition') ELSE COALESCE(json_extract(payload_json,'$.technical'),'UNKNOWN') END,device_id,revision)",
)
INDEXES=(*BASE_INDEXES,*PERFORMANCE_INDEXES)

def statements():
    pending=''
    for line in SCHEMA.splitlines():
        pending+=line+'\n'
        if sqlite3.complete_statement(pending):
            yield pending.strip();pending=''
    if pending.strip():raise Error('Lifecycle schema incomplete',409)

def require_staging(c):
    guard(c)
    marker=c.execute("SELECT value FROM registry_meta WHERE key='lifecycle_staging_scope'").fetchone()
    fixture=c.execute("SELECT value FROM registry_meta WHERE key='test_fixture_only'").fetchone()
    if not marker or marker[0]!=STAGING_MARKER or not fixture or fixture[0]!='OPERATIONAL_AUTH_FIXTURE_V1':
        raise Error('DB staging riêng chưa được đánh dấu; từ chối ghi hoặc migration vận hành',403)
    paths=[str(row['file']).replace('\\','/').lower() for row in c.execute('PRAGMA database_list')]
    if any('/cmms/' in p or p.endswith('/cmms') for p in paths):
        raise Error('Từ chối đường dẫn dữ liệu vận hành',403)

def verify_schema(c,version=SCHEMA_VERSION):
    expected=[*statements(),*(BASE_INDEXES if version=='1' else INDEXES)]
    def normalize(sql):
        # JSON paths, status labels and quoted whitespace are case-sensitive schema content.
        parts=re.split(r"('(?:''|[^'])*')",sql.strip().rstrip(';'))
        return ''.join(part if i%2 else re.sub(r'\s+',' ',part).lower() for i,part in enumerate(parts)).strip()
    for sql in expected:
        name=sql.split()[2]
        row=c.execute('SELECT sql FROM sqlite_master WHERE name=?',(name,)).fetchone()
        if not row or normalize(row[0])!=normalize(sql):
            raise Error('Schema vòng đời thiếu hoặc khác bản migration: '+name,409)
    actual=c.execute("SELECT value FROM registry_meta WHERE key='lifecycle_schema_version'").fetchone()
    if not actual or actual[0]!=version:raise Error('Lifecycle migration chưa hoàn tất',409)

def require_production_base(c):
    guard(c)
    for row in c.execute('SELECT key FROM registry_meta'):
        key=row[0].lower()
        if 'fixture' in key or 'demo' in key or key.endswith('_only') or key in ('lifecycle_trial','lifecycle_staging_scope'):
            raise Error('DB kiểm thử không được kích hoạt thành DB vận hành',403)
    tenant=c.execute("SELECT value FROM storage_meta WHERE key='tenant'").fetchone()
    if not tenant or tenant[0]!='cmms-operational':raise Error('Tenant dữ liệu vận hành không khớp',403)
    paths=[row['file'] for row in c.execute('PRAGMA database_list') if row['name']=='main']
    if len(paths)!=1 or not paths[0]:raise Error('DB vận hành phải là tệp có sẵn',403)
    return str(Path(paths[0]).resolve())

def require_production(c):
    path=require_production_base(c)
    row=c.execute('SELECT value FROM registry_meta WHERE key=?',(PRODUCTION_KEY,)).fetchone()
    try:
        value=json.loads(row[0]) if row else {}
        proof={k:v for k,v in value.items() if k not in ('audit_seq','audit_hash')}
        if (value.get('mode')!=PRODUCTION_MODE or value.get('schema_version')!=SCHEMA_VERSION or value.get('database_path')!=path
            or any(not isinstance(value.get(k),str) or not value[k].strip() for k in ('actor_id','authorization_ref','release_ref','backup_file','backup_sha256','backup_bundle_sha256','activated_at'))
            or type(value.get('audit_seq'))!=int):raise ValueError('Invalid activation')
        event=c.execute('SELECT * FROM audit WHERE seq=?',(value['audit_seq'],)).fetchone()
        if (not event or event['action']!='LIFECYCLE_PRODUCTION_ACTIVATE' or event['entity_id']!=PRODUCTION_KEY
            or event['actor_id']!=value['actor_id'] or event['event_hash']!=value.get('audit_hash') or event['after_json']!=js(proof)):
            raise ValueError('Activation audit differs')
    except (ValueError,TypeError,AttributeError):raise Error('Vòng đời chưa có kích hoạt vận hành được đối soát',403)
    verify_schema(c)
    return value

def install_schema(c):
    """Caller owns the transaction and its environment/backup gate."""
    if c.execute("SELECT 1 FROM sqlite_master WHERE name='lifecycle_events'").fetchone():
        previous=c.execute("SELECT value FROM registry_meta WHERE key='lifecycle_schema_version'").fetchone()
        if previous and previous[0]=='1':
            verify_schema(c,'1')
            for sql in PERFORMANCE_INDEXES:
                if not c.execute('SELECT 1 FROM sqlite_master WHERE name=?',(sql.split()[2],)).fetchone():c.execute(sql)
            c.execute("UPDATE registry_meta SET value=? WHERE key='lifecycle_schema_version'",(SCHEMA_VERSION,))
            verify_schema(c)
            return {'status':'UPGRADED','from_schema_version':'1','schema_version':SCHEMA_VERSION,'records_inferred':0,'rights_granted':0}
        verify_schema(c)
        return {'status':'ALREADY_APPLIED','schema_version':SCHEMA_VERSION,'records_inferred':0,'rights_granted':0}
    for sql in statements():c.execute(sql)
    for sql in INDEXES:
        if not c.execute('SELECT 1 FROM sqlite_master WHERE name=?',(sql.split()[2],)).fetchone():c.execute(sql)
    c.execute("INSERT INTO registry_meta VALUES('lifecycle_schema_version',?)",(SCHEMA_VERSION,))
    verify_schema(c)
    if c.execute('PRAGMA foreign_key_check').fetchone():raise Error('Migration lỗi liên kết',409)
    return {'status':'APPLIED','schema_version':SCHEMA_VERSION,'records_inferred':0,'rights_granted':0}

def migrate(path):
    path=Path(path)
    if not path.is_file():raise Error('DB thử phải có sẵn; không tạo DB theo đường dẫn nhầm',404)
    with connect(path) as c:
        c.execute('BEGIN IMMEDIATE');require_staging(c)
        if c.execute('PRAGMA integrity_check').fetchone()[0]!='ok' or c.execute('PRAGMA foreign_key_check').fetchone():
            raise Error('DB không đạt kiểm tra toàn vẹn trước migration',409)
        return install_schema(c)

def verify_backup_bundle(bundle,snapshot,backup):
    from .storage import hash_file
    manifest=snapshot.with_suffix('.manifest.json')
    expected={snapshot.name:(backup['sha256'],snapshot.stat().st_size),manifest.name:hash_file(manifest)}
    info=backup.get('storage')
    if info:
        for file in info['files']:
            name=info['directory']+'/'+file['key']
            if name in expected:raise Error('Gói sao lưu có tên tệp trùng',409)
            expected[name]=(file['sha256'],file['bytes'])
    try:
        with zipfile.ZipFile(bundle) as archive:
            names=archive.namelist()
            if len(names)!=len(expected) or set(names)!=set(expected):
                raise Error('Gói sao lưu thiếu, trùng hoặc khác manifest',409)
            for name,(digest,size) in expected.items():
                entry_info=archive.getinfo(name)
                if entry_info.file_size!=size or entry_info.flag_bits&1:raise Error('Kích thước hoặc mã hóa gói sao lưu không hợp lệ',409)
            if json.loads(archive.read(manifest.name))!=backup:raise Error('Manifest trong gói sao lưu không khớp',409)
            for name,(digest,size) in expected.items():
                checksum=hashlib.sha256();count=0
                with archive.open(name) as entry:
                    for chunk in iter(lambda:entry.read(1024*1024),b''):
                        count+=len(chunk)
                        if count>size:raise Error('Gói sao lưu vượt kích thước manifest',409)
                        checksum.update(chunk)
                if count!=size or checksum.hexdigest()!=digest:raise Error('Bytes trong gói sao lưu khác manifest',409)
    except (zipfile.BadZipFile,KeyError,ValueError):raise Error('Gói sao lưu mới không toàn vẹn',409)

def migrate_production(path,backup_dir,actor_id,authorization_ref,release_ref):
    """Explicit trusted-console release; neither policy approval nor a grant operation."""
    from .auth import actor
    from .backup import backup_database
    from .storage import hash_file
    path=Path(path)
    if not path.is_absolute() or path.is_symlink() or not path.is_file():raise Error('DB vận hành phải là đường dẫn tuyệt đối tới tệp có sẵn',403)
    path=path.resolve();folder=Path(backup_dir)
    if not folder.is_absolute() or folder.is_symlink():raise Error('Thư mục sao lưu phải là đường dẫn tuyệt đối riêng',403)
    folder=folder.resolve()
    if any(not isinstance(v,str) or not v.strip() or len(v)>1000 for v in (actor_id,authorization_ref,release_ref)):
        raise Error('Cần tài khoản, căn cứ chấp thuận triển khai và định danh bản phát hành rõ ràng',422)
    with connect(path) as c:
        c.execute('PRAGMA query_only=ON');require_production_base(c);actor(c,actor_id,'backup');verify_audit(c)
        if c.execute('PRAGMA integrity_check').fetchone()[0]!='ok' or c.execute('PRAGMA foreign_key_check').fetchone():
            raise Error('DB không đạt kiểm tra toàn vẹn trước migration',409)
    backup=backup_database(path,folder,actor_id)
    snapshot=folder/backup['file'];bundle=folder/backup['bundle']
    if (snapshot.parent!=folder or bundle.parent!=folder or backup.get('scope')!='OPERATIONAL'
        or hash_file(snapshot)[0]!=backup['sha256'] or not bundle.is_file()):raise Error('Sao lưu mới không đạt đối soát',409)
    verify_backup_bundle(bundle,snapshot,backup)
    bundle_sha=hash_file(bundle)[0]
    with connect(snapshot) as c:
        c.execute('PRAGMA query_only=ON')
        if verify_audit(c)!=backup['audit']:raise Error('Nhật ký bản sao lưu không khớp',409)
    with connect(path) as c:
        c.execute('BEGIN IMMEDIATE');database_path=require_production_base(c);actor(c,actor_id,'backup')
        # A business mutation after the snapshot requires another fresh backup.
        if verify_audit(c)!=backup['audit']:raise Error('DB đã thay đổi sau sao lưu; chạy lại migration với bản sao lưu mới',409)
        result=install_schema(c)
        value={'mode':PRODUCTION_MODE,'schema_version':SCHEMA_VERSION,'database_path':database_path,'actor_id':actor_id,
               'authorization_ref':authorization_ref,'release_ref':release_ref,'backup_file':str(snapshot),'backup_sha256':backup['sha256'],
               'backup_bundle_sha256':bundle_sha,'activated_at':now()}
        old=c.execute('SELECT value FROM registry_meta WHERE key=?',(PRODUCTION_KEY,)).fetchone()
        audit(c,actor_id,'LIFECYCLE_PRODUCTION_ACTIVATE',PRODUCTION_KEY,json.loads(old[0]) if old else None,value)
        event=c.execute('SELECT seq,event_hash FROM audit ORDER BY seq DESC LIMIT 1').fetchone()
        value.update(audit_seq=event['seq'],audit_hash=event['event_hash'])
        c.execute('INSERT OR REPLACE INTO registry_meta VALUES(?,?)',(PRODUCTION_KEY,js(value)))
        require_production(c)
        return {**result,'activation':value,'backup':backup,'policy_approved':False}

if __name__=='__main__':
    import argparse
    parser=argparse.ArgumentParser(description='Staging migration, or explicit authorized production migration with a fresh backup.')
    parser.add_argument('--db',type=Path,required=True)
    parser.add_argument('--production',action='store_true',help='Explicit authorized production migration with a fresh verified backup')
    parser.add_argument('--backup-dir',type=Path)
    parser.add_argument('--actor-id')
    parser.add_argument('--authorization-ref')
    parser.add_argument('--release-ref')
    args=parser.parse_args()
    fields=(args.backup_dir,args.actor_id,args.authorization_ref,args.release_ref)
    if args.production and any(v is None for v in fields):parser.error('Production migration requires all backup, actor, authorization and release arguments')
    if not args.production and any(v is not None for v in fields):parser.error('Production arguments require --production')
    result=migrate_production(args.db,*fields) if args.production else migrate(args.db)
    print(json.dumps(result,ensure_ascii=False))
