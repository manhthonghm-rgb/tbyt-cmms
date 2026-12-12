"""Versioned, additive contracts schema. Never called by app startup or GET."""
import hashlib
import json
from pathlib import Path
import re
import sqlite3

from .contracts import SCHEMA, TABLES, fixture_path_allowed
from .db import audit, connect, js, verify_audit
from .service import Error

VERSION = '1'
KEY = 'contracts_schema_version'
TRIGGERS = ''.join(f"CREATE TRIGGER {table}_no_{op.lower()} BEFORE {op} ON {table} BEGIN SELECT RAISE(ABORT,'contract history is append only'); END;\n" for table in TABLES for op in ('UPDATE', 'DELETE'))


def statements():
    pending = ''
    for line in (SCHEMA + TRIGGERS).splitlines():
        pending += line + '\n'
        if sqlite3.complete_statement(pending):
            yield pending.strip(); pending = ''
    if pending.strip():
        raise Error('Schema hợp đồng chưa đầy đủ', 409)


def normalized(sql):
    parts = re.split(r"('(?:''|[^'])*')", sql.strip().rstrip(';'))
    return ''.join(p if i % 2 else re.sub(r'\s+', ' ', p).lower() for i, p in enumerate(parts)).strip()


def verify_schema(c, require_version=True):
    for sql in statements():
        name = sql.split()[2]
        row = c.execute('SELECT sql FROM sqlite_master WHERE name=?', (name,)).fetchone()
        if not row or normalized(row[0]) != normalized(sql):
            raise Error('Schema hợp đồng thiếu hoặc khác migration: ' + name, 409)
    value = c.execute('SELECT value FROM registry_meta WHERE key=?', (KEY,)).fetchone()
    if require_version and (not value or value[0] != VERSION):
        raise Error('Migration hợp đồng chưa hoàn tất', 409)


def install_schema(c):
    """Caller owns one transaction; partial/different schemas are not repaired."""
    present = {r[0] for r in c.execute("SELECT name FROM sqlite_master WHERE type='table' AND name LIKE 'cw_%'")}
    value = c.execute('SELECT value FROM registry_meta WHERE key=?', (KEY,)).fetchone()
    if present:
        if present != set(TABLES):
            raise Error('Schema hợp đồng dở dang hoặc không nhận diện', 409)
        verify_schema(c, require_version=False)
    elif value:
        raise Error('Version hợp đồng có nhưng thiếu bảng', 409)
    else:
        for sql in statements():
            c.execute(sql)
    if value and value[0] != VERSION:
        raise Error('Version hợp đồng không được hỗ trợ', 409)
    c.execute('INSERT OR IGNORE INTO registry_meta VALUES(?,?)', (KEY, VERSION))
    verify_schema(c)
    if c.execute('PRAGMA foreign_key_check').fetchone():
        raise Error('Migration hợp đồng lỗi liên kết', 409)
    return {'status': 'ALREADY_APPLIED' if value else 'APPLIED', 'schema_version': VERSION, 'records_inferred': 0, 'rights_granted': 0}


def database_fingerprint(c):
    """Compare every stored value without copying source data into the receipt."""
    schema = c.execute("SELECT type,name,tbl_name,sql FROM sqlite_master WHERE name NOT LIKE 'sqlite_%' ORDER BY type,name").fetchall()
    result = {'schema': hashlib.sha256(js([tuple(r) for r in schema]).encode()).hexdigest(), 'tables': {}}
    for row in c.execute("SELECT name FROM sqlite_master WHERE type='table' AND name NOT LIKE 'sqlite_%' ORDER BY name"):
        name = row[0]; hashes = []
        for record in c.execute('SELECT * FROM "' + name.replace('"', '""') + '"'):
            values = [{'blob_sha256': hashlib.sha256(x).hexdigest(), 'bytes': len(x)} if isinstance(x, bytes) else x for x in record]
            hashes.append(hashlib.sha256(js(values).encode()).hexdigest())
        result['tables'][name] = {'count': len(hashes), 'sha256': hashlib.sha256(''.join(sorted(hashes)).encode()).hexdigest()}
    return result


def migrate_fixture(path):
    path = Path(path).resolve()
    if not path.is_file() or not fixture_path_allowed(path):
        raise Error('Migration thử chỉ nhận DB giả hợp đồng tách biệt', 403)
    with connect(path) as c:
        c.execute('BEGIN IMMEDIATE')
        marker = c.execute("SELECT value FROM registry_meta WHERE key='test_fixture_only'").fetchone()
        if not marker or marker[0] != 'OPERATIONAL_AUTH_FIXTURE_V1':
            raise Error('Thiếu marker fixture; không migration', 403)
        for row in c.execute('SELECT data_json FROM registry_devices'):
            if not str(json.loads(row[0]).get('device_name', '')).startswith('QA '):
                raise Error('Có dữ liệu ngoài QA; không migration fixture', 403)
        return install_schema(c)


def migrate_production(path, backup_dir, actor_id, authorization_ref, release_ref):
    from .auth import actor
    from .backup import backup_database
    from .lifecycle_migration import require_production_base, verify_backup_bundle
    from .storage import hash_file
    path, folder = Path(path), Path(backup_dir)
    if not path.is_absolute() or path.is_symlink() or not path.is_file() or not folder.is_absolute() or folder.is_symlink():
        raise Error('Cần DB hiện hữu và thư mục backup tuyệt đối, không symlink', 403)
    if any(not isinstance(x, str) or not x.strip() or len(x) > 1000 for x in (actor_id, authorization_ref, release_ref)):
        raise Error('Cần tài khoản backup và căn cứ release rõ ràng', 422)
    path, folder = path.resolve(), folder.resolve()
    with connect(path) as c:
        c.execute('PRAGMA query_only=ON'); require_production_base(c); actor(c, actor_id, 'backup')
        if c.execute('SELECT 1 FROM registry_meta WHERE key=?', (KEY,)).fetchone():
            verify_schema(c)
            return {'status': 'ALREADY_APPLIED', 'schema_version': VERSION, 'records_inferred': 0, 'rights_granted': 0}
        if c.execute('PRAGMA integrity_check').fetchone()[0] != 'ok' or c.execute('PRAGMA foreign_key_check').fetchone() or not verify_audit(c)['valid']:
            raise Error('DB không toàn vẹn trước migration', 409)
    backup = backup_database(path, folder, actor_id)
    snapshot = folder / backup['file']; bundle = folder / backup['bundle']
    verify_backup_bundle(bundle, snapshot, backup)
    with connect(snapshot) as c:
        c.execute('PRAGMA query_only=ON'); expected = database_fingerprint(c)
    with connect(path) as c:
        c.execute('BEGIN IMMEDIATE'); require_production_base(c); actor(c, actor_id, 'backup')
        if database_fingerprint(c) != expected:
            raise Error('DB có delta sau backup; cần backup mới trước migration', 409)
        result = install_schema(c)
        proof = {'schema_version': VERSION, 'authorization_ref': authorization_ref, 'release_ref': release_ref,
                 'backup_file': str(snapshot), 'backup_sha256': backup['sha256'], 'backup_bundle_sha256': hash_file(bundle)[0]}
        audit(c, actor_id, 'CW_SCHEMA_MIGRATE', KEY, None, proof)
        c.execute("INSERT INTO registry_meta VALUES('contracts_migration',?)", (js(proof),))
    return {**result, 'backup': backup, 'proof': proof, 'activation_changed': False}


if __name__ == '__main__':
    import argparse
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument('--db', type=Path, required=True)
    p.add_argument('--production', action='store_true')
    p.add_argument('--backup-dir', type=Path)
    p.add_argument('--actor-id'); p.add_argument('--authorization-ref'); p.add_argument('--release-ref')
    a = p.parse_args()
    if a.production and not a.backup_dir:
        p.error('--production requires --backup-dir')
    result = migrate_production(a.db, a.backup_dir, a.actor_id, a.authorization_ref, a.release_ref) if a.production else migrate_fixture(a.db)
    print(json.dumps(result, ensure_ascii=False))
