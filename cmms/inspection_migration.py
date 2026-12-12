"""Explicit additive inspection migration, reviewed mapping and audited activation.

No startup migration, account grant, policy approval or certificate is inferred.
"""
import hashlib
import json
import re
import sqlite3
from functools import lru_cache
from pathlib import Path

from .auth import actor,operational
from .contracts_migration import database_fingerprint,normalized
from .db import audit,connect,js,now,verify_audit
from .department import scope_device
from .lifecycle_migration import require_production_base,verify_backup_bundle
from .owner import _connection
from .service import Error,new_id

VERSION='1'
KEY='inspection_schema_version'
ACTIVATION='inspection_operational_activation'
MODE='EXPLICIT_OPERATIONAL_INSPECTION_V1'
TABLES=('certification_group_assignments','inspection_objects','inspection_object_events')
GROUPS={'radiation','medical','measuring','safety'}

def _split(sql):
    pending=''
    for line in sql.splitlines():
        pending+=line+'\n'
        if sqlite3.complete_statement(pending):yield pending.strip();pending=''
    if pending.strip():raise Error('Inspection schema incomplete',409)

def statements():
    from .certification import GROUP_SCHEMA
    from .inspection_objects import SCHEMA as object_schema
    yield from _split(GROUP_SCHEMA)
    yield from _split(object_schema)
    for column in ('code','code_key','model','serial','inspection_type'):
        yield 'ALTER TABLE inspection_objects ADD COLUMN '+column+' TEXT'
    yield 'CREATE UNIQUE INDEX inspection_objects_code_key ON inspection_objects(code_key) WHERE code_key IS NOT NULL'
    for table in TABLES:
        message='certification history is append only' if table=='certification_group_assignments' else 'inspection objects are append only'
        for op in ('UPDATE','DELETE'):
            yield f"CREATE TRIGGER {table}_no_{op.lower()} BEFORE {op} ON {table} BEGIN SELECT RAISE(ABORT,'{message}'); END"

@lru_cache(maxsize=1)
def _expected():
    with sqlite3.connect(':memory:') as c:
        for sql in statements():c.execute(sql)
        return {r[0]:normalized(r[1]) for r in c.execute("SELECT name,sql FROM sqlite_master WHERE sql IS NOT NULL AND name NOT LIKE 'sqlite_%'")}

def verify_schema(c,require_version=True):
    expected=_expected()
    for name,sql in expected.items():
        row=c.execute('SELECT sql FROM sqlite_master WHERE name=?',(name,)).fetchone()
        if not row or normalized(row[0])!=sql:raise Error('Cấu trúc kiểm định thiếu hoặc khác dự kiến: '+name,409)
    related={r[0] for r in c.execute('SELECT name FROM sqlite_master WHERE tbl_name IN (?,?,?) AND sql IS NOT NULL',TABLES)}
    if related!=set(expected):raise Error('Cấu trúc kiểm định có thành phần chưa được đối soát',409)
    row=c.execute('SELECT value FROM registry_meta WHERE key=?',(KEY,)).fetchone()
    if require_version and (not row or row[0]!=VERSION):raise Error('Chưa hoàn tất nâng cấu trúc kiểm định',409)

def _base(c,actor_id,permission):
    require_production_base(c);value=actor(c,actor_id,permission)
    if c.execute('PRAGMA integrity_check').fetchone()[0]!='ok' or c.execute('PRAGMA foreign_key_check').fetchone():
        raise Error('Dữ liệu không toàn vẹn',409)
    verify_audit(c)
    return value

def _refs(authorization_ref,release_ref):
    if any(not isinstance(x,str) or not x.strip() or len(x)>1000 for x in (authorization_ref,release_ref)):
        raise Error('Cần căn cứ thực hiện và định danh đợt thay đổi',422)

def _backup(path,folder,actor_id):
    from .backup import backup_database
    from .storage import hash_file
    folder=Path(folder)
    if not folder.is_absolute() or folder.is_symlink() or folder.resolve()==path.parent:
        raise Error('Cần thư mục sao lưu riêng, tuyệt đối, không symlink',403)
    result=backup_database(path,folder,actor_id)
    snapshot=folder/result['file'];bundle=folder/result['bundle']
    verify_backup_bundle(bundle,snapshot,result)
    with _connection(snapshot,readonly=True) as c:expected=database_fingerprint(c)
    return expected,{'backup_file':str(snapshot),'backup_sha256':result['sha256'],'backup_bundle_sha256':hash_file(bundle)[0]}

def _path(path):
    path=Path(path)
    if not path.is_absolute() or path.is_symlink() or not path.is_file() or path.resolve()!=path:
        raise Error('Cần đường dẫn chuẩn tới CSDL hiện hữu',403)
    return path

def migrate(path,backup_dir,actor_id,authorization_ref,release_ref):
    path=_path(path);_refs(authorization_ref,release_ref)
    with _connection(path,readonly=True) as c:
        _base(c,actor_id,'backup')
        present={r[0] for r in c.execute("SELECT name FROM sqlite_master WHERE type='table' AND name IN (?,?,?)",TABLES)}
        version=c.execute('SELECT value FROM registry_meta WHERE key=?',(KEY,)).fetchone()
        if present:
            if present!=set(TABLES):raise Error('Cấu trúc kiểm định dở dang; dừng để đối soát',409)
            verify_schema(c,require_version=bool(version))
        elif version:raise Error('Có phiên bản nâng cấp nhưng thiếu bảng',409)
        if version:return {'status':'ALREADY_APPLIED','schema_version':VERSION,'rights_granted':0}
    expected,backup=_backup(path,backup_dir,actor_id)
    with connect(path) as c:
        c.execute('BEGIN IMMEDIATE');_base(c,actor_id,'backup')
        if database_fingerprint(c)!=expected:raise Error('Dữ liệu đổi sau sao lưu; cần đối soát và sao lưu mới',409)
        if not present:
            for sql in statements():c.execute(sql)
        c.execute('INSERT INTO registry_meta VALUES(?,?)',(KEY,VERSION));verify_schema(c)
        proof={'schema_version':VERSION,'authorization_ref':authorization_ref,'release_ref':release_ref,**backup}
        audit(c,actor_id,'INSPECTION_SCHEMA_MIGRATE',KEY,None,proof)
        c.execute("INSERT INTO registry_meta VALUES('inspection_schema_migration',?)",(js(proof),))
    return {'status':'ADOPTED' if present else 'APPLIED','schema_version':VERSION,'rights_granted':0,'certificates_created':0,**backup}

def migrate_profiles(path,backup_dir,actor_id,authorization_ref,release_ref):
    """Add metadata revisions explicitly after a verified, separate backup."""
    from .inspection_object_profiles import available,install,KEY as profile_key
    path=_path(path);_refs(authorization_ref,release_ref)
    with _connection(path,readonly=True) as c:
        _base(c,actor_id,'backup');actor(c,actor_id,'cert_manage');verify_schema(c)
        if available(c):return {'status':'ALREADY_APPLIED','schema_version':'1','rights_granted':0}
    expected,backup=_backup(path,backup_dir,actor_id)
    with connect(path) as c:
        c.execute('BEGIN IMMEDIATE');_base(c,actor_id,'backup');actor(c,actor_id,'cert_manage');verify_schema(c)
        if database_fingerprint(c)!=expected:raise Error('Dữ liệu đổi sau sao lưu; cần sao lưu mới trước nâng cấu trúc đính chính',409)
        result=install(c)
        proof={'schema_version':'1','authorization_ref':authorization_ref,'release_ref':release_ref,**backup}
        audit(c,actor_id,'INSPECTION_PROFILE_SCHEMA_MIGRATE',profile_key,None,proof)
        c.execute("INSERT INTO registry_meta VALUES('inspection_object_profile_schema_migration',?)",(js(proof),))
    return {**result,'rights_granted':0,'baseline_objects_rewritten':0,**backup}


def migrate_lifecycle(path,backup_dir,actor_id,authorization_ref,release_ref):
    """Add immutable evidence endings explicitly, without rebuilding existing tables."""
    from .inspection_object_lifecycle import available,install,KEY as lifecycle_key
    path=_path(path);_refs(authorization_ref,release_ref)
    with _connection(path,readonly=True) as c:
        _base(c,actor_id,'backup');actor(c,actor_id,'cert_manage');verify_schema(c)
        if available(c):return {'status':'ALREADY_APPLIED','schema_version':'1','rights_granted':0}
    expected,backup=_backup(path,backup_dir,actor_id)
    with connect(path) as c:
        c.execute('BEGIN IMMEDIATE');_base(c,actor_id,'backup');actor(c,actor_id,'cert_manage');verify_schema(c)
        if database_fingerprint(c)!=expected:raise Error('Dữ liệu đổi sau sao lưu; cần sao lưu mới trước nâng cấu trúc liên kết',409)
        result=install(c)
        proof={'schema_version':'1','authorization_ref':authorization_ref,'release_ref':release_ref,**backup}
        audit(c,actor_id,'INSPECTION_LIFECYCLE_SCHEMA_MIGRATE',lifecycle_key,None,proof)
        c.execute("INSERT INTO registry_meta VALUES('inspection_object_lifecycle_schema_migration',?)",(js(proof),))
    return {**result,'rights_granted':0,'baseline_objects_rewritten':0,'certificates_rewritten':0,**backup}


def _hash(value):return hashlib.sha256(js(value).encode()).hexdigest()

def prepare_plan(path,rows,source_ref):
    if not isinstance(rows,list) or not rows or len(rows)>10000 or not isinstance(source_ref,str) or not source_ref.strip() or len(source_ref)>1000:
        raise Error('Cần danh mục đã đối soát và nguồn ánh xạ',422)
    planned=[];seen=set()
    with _connection(_path(path),readonly=True) as c:
        require_production_base(c);verify_schema(c)
        for row in rows:
            did=row.get('device_id');group=row.get('proposed_group')
            if not isinstance(did,str) or did in seen or not isinstance(group,str) or group not in GROUPS:
                raise Error('Định danh trùng hoặc nhóm không hợp lệ',422)
            seen.add(did);record=c.execute('SELECT * FROM registry_devices WHERE device_id=?',(did,)).fetchone()
            from .registry_schema import fingerprint
            if (not record or record['state']=='CANCELLED' or type(row.get('expected_revision')) is not int
                or record['revision']!=row['expected_revision'] or fingerprint(json.loads(record['data_json']))!=row.get('expected_data_hash')):
                raise Error('Danh mục nguồn khác hồ sơ hiện tại; cần rà soát',409)
            revision=c.execute('SELECT COALESCE(MAX(revision),0) FROM certification_group_assignments WHERE device_id=?',(did,)).fetchone()[0]
            planned.append({'device_id':did,'group':group,'expected_revision':record['revision'],
                'expected_data_hash':row['expected_data_hash'],'expected_group_revision':revision,
                'basis':source_ref+'; '+str(row.get('source_sheet',''))+'!'+str(row.get('source_row',''))})
    plan={'version':VERSION,'source_ref':source_ref,'rows':sorted(planned,key=lambda r:r['device_id'])}
    return {**plan,'sha256':_hash(plan)}

def apply_plan(path,actor_id,plan):
    if not isinstance(plan,dict) or set(plan)!={'version','source_ref','rows','sha256'} or plan['version']!=VERSION:
        raise Error('Phương án ánh xạ không hợp lệ',422)
    value={k:v for k,v in plan.items() if k!='sha256'}
    if (not isinstance(plan['sha256'],str) or _hash(value)!=plan['sha256'] or not isinstance(plan['rows'],list) or not 0<len(plan['rows'])<=10000
        or not isinstance(plan['source_ref'],str) or not plan['source_ref'].strip() or len(plan['source_ref'])>1000):
        raise Error('Băm phương án ánh xạ không khớp',409)
    key='inspection_mapping:'+plan['sha256']
    with connect(_path(path)) as c:
        c.execute('BEGIN IMMEDIATE');principal=_base(c,actor_id,'cert_manage');verify_schema(c)
        cached=c.execute('SELECT value FROM registry_meta WHERE key=?',(key,)).fetchone();seen=set()
        from .registry_schema import fingerprint
        for row in plan['rows']:
            if (not isinstance(row,dict) or set(row)!={'device_id','group','expected_revision','expected_data_hash','expected_group_revision','basis'}
                or not isinstance(row['device_id'],str) or not isinstance(row['group'],str) or row['group'] not in GROUPS or row['device_id'] in seen
                or type(row['expected_revision']) is not int or row['expected_revision']<1
                or not isinstance(row['expected_data_hash'],str) or not re.fullmatch('[0-9a-f]{64}',row['expected_data_hash'])
                or type(row['expected_group_revision']) is not int or row['expected_group_revision']<0
                or not isinstance(row['basis'],str) or not row['basis'].strip() or len(row['basis'])>2000):
                raise Error('Dòng ánh xạ không hợp lệ',422)
            seen.add(row['device_id'])
            record=c.execute('SELECT * FROM registry_devices WHERE device_id=?',(row['device_id'],)).fetchone()
            if not record:raise Error('Thiết bị không còn tồn tại',409)
            data=json.loads(record['data_json']);scope_device(c,principal,data,'cert_manage')
            current=c.execute('SELECT revision,groups_json FROM certification_group_assignments WHERE device_id=? ORDER BY revision DESC LIMIT 1',(row['device_id'],)).fetchone()
            revision=current['revision'] if current else 0
            if (record['state']=='CANCELLED' or record['revision']!=row['expected_revision'] or fingerprint(data)!=row['expected_data_hash']
                or revision!=row['expected_group_revision']+bool(cached)
                or cached and json.loads(current['groups_json'])!=[row['group']]):
                raise Error('Hồ sơ hoặc nhóm đã đổi; không áp phương án cũ',409)
        if cached:return {'status':'ALREADY_APPLIED',**json.loads(cached[0])}
        for row in plan['rows']:
            c.execute('INSERT INTO certification_group_assignments VALUES(?,?,?,?,?,?,?)',
                (new_id('CERT-GROUP'),row['device_id'],row['expected_group_revision']+1,js([row['group']]),row['basis'],actor_id,now()))
        result={'plan_sha256':plan['sha256'],'devices':len(seen),'source_ref':plan['source_ref']}
        audit(c,actor_id,'INSPECTION_MAPPING_APPLY',key,None,result)
        c.execute('INSERT INTO registry_meta VALUES(?,?)',(key,js(result)))
        return {'status':'APPLIED',**result}

def require_enabled(c):
    path=require_production_base(c);verify_schema(c)
    row=c.execute('SELECT value FROM registry_meta WHERE key=?',(ACTIVATION,)).fetchone()
    try:
        value=json.loads(row[0]) if row else {};proof={k:v for k,v in value.items() if k not in ('audit_seq','audit_hash')}
        if (value.get('mode')!=MODE or value.get('schema_version')!=VERSION or value.get('enabled') is not True
            or value.get('database_path')!=path or not re.fullmatch('[0-9a-f]{64}',value.get('plan_sha256',''))
            or any(not isinstance(value.get(k),str) or not value[k].strip() for k in ('actor_id','authorization_ref','release_ref','backup_file','backup_sha256','backup_bundle_sha256','at'))):raise ValueError()
        event=c.execute('SELECT * FROM audit WHERE seq=?',(value.get('audit_seq'),)).fetchone()
        if (not event or event['action']!='INSPECTION_OPERATIONAL_ACTIVATE' or event['entity_id']!=ACTIVATION
            or event['actor_id']!=value['actor_id'] or event['event_hash']!=value.get('audit_hash') or event['after_json']!=js(proof)):raise ValueError()
        if not c.execute('SELECT 1 FROM registry_meta WHERE key=?',('inspection_mapping:'+value['plan_sha256'],)).fetchone():raise ValueError()
        return value
    except (ValueError,TypeError,AttributeError):raise Error('Chưa có kích hoạt kiểm định được đối soát',403)

def extensions_enabled(c):
    if not operational(c):return True
    fixture=c.execute("SELECT value FROM registry_meta WHERE key='test_fixture_only'").fetchone()
    if fixture and fixture[0]=='OPERATIONAL_AUTH_FIXTURE_V1':return True
    try:require_enabled(c);return True
    except Error:return False

def require_extensions(c):
    if not extensions_enabled(c):raise Error('Chức năng kiểm định mới chưa được kích hoạt',403)

def set_activation(path,backup_dir,actor_id,authorization_ref,release_ref,plan_sha256,enabled):
    path=_path(path);_refs(authorization_ref,release_ref)
    if type(enabled) is not bool or not isinstance(plan_sha256,str) or not re.fullmatch('[0-9a-f]{64}',plan_sha256):
        raise Error('Cần trạng thái và băm phương án rõ ràng',422)
    with _connection(path,readonly=True) as c:
        _base(c,actor_id,'backup');actor(c,actor_id,'cert_manage');verify_schema(c)
        if not c.execute('SELECT 1 FROM registry_meta WHERE key=?',('inspection_mapping:'+plan_sha256,)).fetchone():raise Error('Chưa áp phương án đã chốt',409)
        old=c.execute('SELECT value FROM registry_meta WHERE key=?',(ACTIVATION,)).fetchone()
        if old:
            value=json.loads(old[0])
            if value.get('enabled')==enabled and value.get('database_path')==str(path) and value.get('plan_sha256')==plan_sha256:
                if enabled:require_enabled(c)
                return {'status':'ALREADY_SET','enabled':enabled}
    expected,backup=_backup(path,backup_dir,actor_id)
    with connect(path) as c:
        c.execute('BEGIN IMMEDIATE');_base(c,actor_id,'backup');actor(c,actor_id,'cert_manage');verify_schema(c)
        if database_fingerprint(c)!=expected:raise Error('Dữ liệu đổi sau sao lưu; dừng kích hoạt',409)
        old=c.execute('SELECT value FROM registry_meta WHERE key=?',(ACTIVATION,)).fetchone()
        value={'mode':MODE,'schema_version':VERSION,'database_path':str(path),'actor_id':actor_id,'enabled':enabled,
            'authorization_ref':authorization_ref,'release_ref':release_ref,'plan_sha256':plan_sha256,'at':now(),**backup}
        audit(c,actor_id,'INSPECTION_OPERATIONAL_ACTIVATE',ACTIVATION,json.loads(old[0]) if old else None,value)
        event=c.execute('SELECT seq,event_hash FROM audit ORDER BY seq DESC LIMIT 1').fetchone()
        value.update(audit_seq=event['seq'],audit_hash=event['event_hash'])
        c.execute('INSERT OR REPLACE INTO registry_meta VALUES(?,?)',(ACTIVATION,js(value)))
        if enabled:require_enabled(c)
    return {'status':'SET','enabled':enabled,**backup}

if __name__=='__main__':
    import argparse
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument('action',choices=('migrate','profiles','lifecycle','plan','apply','activate','deactivate'))
    p.add_argument('--db',type=Path,required=True);p.add_argument('--actor-id')
    p.add_argument('--backup-dir',type=Path);p.add_argument('--authorization-ref');p.add_argument('--release-ref')
    p.add_argument('--plan',type=Path);p.add_argument('--source-ref');p.add_argument('--output',type=Path);p.add_argument('--plan-sha256')
    a=p.parse_args()
    if a.action=='plan':
        if not a.plan or not a.source_ref or not a.output:p.error('plan requires --plan reviewed-rows.json --source-ref --output NEW.json')
        source=json.loads(a.plan.read_text(encoding='utf-8-sig'))
        result=prepare_plan(a.db,source['rows'],a.source_ref)
        with a.output.open('x',encoding='utf-8') as f:json.dump(result,f,ensure_ascii=False,indent=2)
    elif a.action=='apply':
        if not a.actor_id or not a.plan:p.error('apply requires --actor-id and --plan')
        result=apply_plan(a.db,a.actor_id,json.loads(a.plan.read_text(encoding='utf-8-sig')))
    else:
        if not all((a.actor_id,a.backup_dir,a.authorization_ref,a.release_ref)):p.error('requires actor, backup directory and explicit authorization/release references')
        if a.action in ('migrate','profiles','lifecycle'):result={'migrate':migrate,'profiles':migrate_profiles,'lifecycle':migrate_lifecycle}[a.action](a.db,a.backup_dir,a.actor_id,a.authorization_ref,a.release_ref)
        else:
            if not a.plan_sha256:p.error('activation requires --plan-sha256')
            result=set_activation(a.db,a.backup_dir,a.actor_id,a.authorization_ref,a.release_ref,a.plan_sha256,a.action=='activate')
    print(json.dumps(result,ensure_ascii=False))
