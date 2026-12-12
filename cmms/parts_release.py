"""Install the additive parts schema as part of the authorized Render release."""
import json
from pathlib import Path
import re

from .auth import has_global_permission
from .backup import backup_database, backup_space_status
from .backup_automation import pairs_unique, read_private
from .contracts_migration import database_fingerprint
from .db import audit, connect, js, verify_audit
from .lifecycle_migration import require_production, verify_backup_bundle
from .parts_schema import KEY, VERSION, enabled, install
from .service import Error


def prepare_parts_release(db, config, commit):
    db = Path(db)
    if not db.is_absolute() or not db.is_file() or db.resolve()!=db:
        raise Error('PARTS_RELEASE_DATABASE_INVALID',409)
    with connect(db) as conn:
        conn.execute('BEGIN')
        require_production(conn)
        if enabled(conn):
            install(conn)
            return 'ALREADY_INSTALLED'
    if not re.fullmatch(r'[0-9a-f]{40}',commit or ''):
        raise Error('PARTS_RELEASE_MISSING_COMMIT',409)
    folder = db.parent/'parts-release-backup'
    path = Path(config) if config else None
    if not path or not path.is_absolute() or not path.is_relative_to(db.parent) or path.resolve()!=path:
        raise Error('PARTS_RELEASE_BACKUP_CONFIG_INVALID',409)
    raw = read_private(path,64*1024)
    policy = json.loads(raw,object_pairs_hook=pairs_unique)
    actor_id = policy.get('actor_id') if isinstance(policy,dict) else None
    if not isinstance(actor_id,str) or not actor_id or policy.get('enabled') is not True:
        raise Error('PARTS_RELEASE_BACKUP_NOT_AUTHORIZED',403)
    if folder.is_symlink() or folder.resolve()!=folder:
        raise Error('PARTS_RELEASE_BACKUP_PATH_INVALID',409)
    with connect(db) as conn:
        conn.execute('BEGIN')
        require_production(conn)
        if not has_global_permission(conn,actor_id,'backup'):
            raise Error('PARTS_RELEASE_GLOBAL_BACKUP_REQUIRED',403)
        if conn.execute('PRAGMA quick_check').fetchone()[0]!='ok' or conn.execute('PRAGMA foreign_key_check').fetchone():
            raise Error('PARTS_RELEASE_DATABASE_INTEGRITY',409)
        verify_audit(conn)
        space = backup_space_status(conn,folder)
        if space['free_bytes']<space['required_free_bytes']:
            raise Error('PARTS_RELEASE_BACKUP_SPACE',503)
    folder.mkdir(mode=0o700,exist_ok=True)
    backup = backup_database(db,folder,actor_id)
    snapshot,bundle = folder/backup['file'],folder/backup['bundle']
    verify_backup_bundle(bundle,snapshot,backup)
    with connect(snapshot) as saved:
        saved.execute('PRAGMA query_only=ON')
        if saved.execute('PRAGMA quick_check').fetchone()[0]!='ok':
            raise Error('PARTS_RELEASE_BACKUP_INTEGRITY',409)
        expected = database_fingerprint(saved)
    with connect(db) as conn:
        conn.execute('BEGIN IMMEDIATE')
        require_production(conn)
        if read_private(path,64*1024)!=raw or not has_global_permission(conn,actor_id,'backup'):
            raise Error('PARTS_RELEASE_BACKUP_AUTHORITY_CHANGED',403)
        if database_fingerprint(conn)!=expected:
            raise Error('PARTS_RELEASE_DATABASE_CHANGED',409)
        if not install(conn):
            raise Error('PARTS_RELEASE_SCHEMA_CHANGED',409)
        if conn.execute('PRAGMA foreign_key_check').fetchone():
            raise Error('PARTS_RELEASE_FOREIGN_KEY_CHECK',409)
        proof = {'schema_version':VERSION,'release_commit':commit,
                 'backup_sha256':backup['sha256'],'backup_file':snapshot.name,
                 'business_records_changed':0,'permissions_granted':0}
        audit(conn,actor_id,'PARTS_SCHEMA_RELEASE',KEY,None,proof)
        conn.execute('INSERT INTO registry_meta VALUES(?,?)',(f'parts_release_proof_v{VERSION}',js(proof)))
    return 'INSTALLED'
