"""Explicit format/content validation policy. It never asserts malware safety."""
import hashlib
import json

from .db import audit, connect, js, now

POLICY = 'format-content-no-malware-v1'
META_KEY = 'file_processing_policy_v1'
READY = {'READY', 'PRESERVED', 'NO_BENEFIT'}
SCANNER_WAIT = {'MALWARE_SCANNER_UNAVAILABLE', 'MALWARE_SCANNER_ERROR_OR_TIMEOUT', 'WINDOWS_SCANNER_UNAVAILABLE',
                'WINDOWS_SCANNER_BUSY', 'WAITING_FOR_SCANNER', 'WAITING_FOR_CURRENT_SCANNER',
                'WAITING_FOR_SAFETY_CHECK', 'SERVER_SCANNER_ERROR_OR_TIMEOUT',
                'WINDOWS_SCANNER_TIMEOUT', 'SCANNER_TIMEOUT', 'SCANNER_VERSION_CHANGED',
                'SCAN_PROOF_NOT_CURRENT', 'RETRY_LIMIT'}


class NoMalwareScanner:
    tag = None
    available = False

    def scan(self, path):
        raise RuntimeError('Content-only policy must not invoke a malware scanner')


def get(row, key, default=None):
    try:
        return row[key]
    except (TypeError, KeyError, IndexError):
        return default


def descriptor(config):
    return {'mode': 'content-only', 'policy': POLICY, 'tenant': config.tenant,
            'rules': {'max_upload_bytes': config.max_upload_bytes,
                      'max_pixels': config.max_pixels, 'max_pdf_pages': config.max_pdf_pages}}


def proof(job, policy):
    return {'policy': POLICY, 'version_id': job['version_id'],
            'sha256': job['source_sha'], 'bytes': job['source_bytes'],
            'rules_sha256': hashlib.sha256(js(policy).encode()).hexdigest(),
            'checked_at': now(), 'result': 'PASSED', 'malware_scan': 'NOT_PERFORMED'}


def validated(row, policy):
    try:
        info = json.loads(row['details_json'])['content_validation']
        version = get(row, 'version_id', get(row, 'id'))
        return (policy['mode'] == 'content-only' and policy['policy'] == POLICY
                and info['policy'] == POLICY and info['result'] == 'PASSED'
                and info['malware_scan'] == 'NOT_PERFORMED'
                and info['version_id'] == version
                and info['sha256'] == row['source_sha']
                and type(info['bytes']) is int and info['bytes'] == row['source_bytes']
                and 0 < info['bytes'] <= policy['rules']['max_upload_bytes']
                and info['rules_sha256'] == hashlib.sha256(js(policy).encode()).hexdigest())
    except (TypeError, ValueError, KeyError, IndexError):
        return False


def recorded_policy(connection):
    row = connection.execute('SELECT value FROM storage_meta WHERE key=?', (META_KEY,)).fetchone()
    try:
        value = json.loads(row[0]) if row else None
        return value if value and value['policy'] == POLICY and value['mode'] == 'content-only' else None
    except (TypeError, ValueError, KeyError):
        return None


def rejected(connection, row):
    """A new policy cannot erase a known threat or a version's integrity failure."""
    if not row:
        return False
    version = get(row, 'version_id', get(row, 'id'))
    if row['safety'] == 'INFECTED':
        return True
    # Known infected content cannot be uploaded again under another version/ACL.
    known = connection.execute('''SELECT 1 FROM storage_attachments a
        WHERE a.source_sha=? AND a.source_bytes=? AND (a.safety='INFECTED' OR EXISTS(
          SELECT 1 FROM audit x WHERE x.entity_id=a.version_id
          AND x.action IN ('FILE_PROCESS','FILE_SHARED_ORIGINAL_RECHECK')
          AND json_extract(CASE WHEN json_valid(x.after_json) THEN x.after_json ELSE '{}' END,'$.safety')='INFECTED')) LIMIT 1''',
        (row['source_sha'], row['source_bytes'])).fetchone()
    if known:
        return True
    if row['status'] == 'QUARANTINE' and get(row,'reason') not in SCANNER_WAIT:
        return True
    for event in connection.execute("SELECT action,after_json FROM audit WHERE entity_id=? AND action IN ('FILE_QUARANTINE','FILE_PROCESS_FAILURE')", (version,)):
        try:
            reason = json.loads(event['after_json'] or '{}').get('reason', '')
        except (TypeError, ValueError):
            return True
        if any(word in reason for word in ('CORRUPT', 'HASH_MISMATCH', 'SIZE_MISMATCH', 'INTEGRITY')):
            return True
    return False


def ready(connection, row, policy):
    return bool(row and row['status'] in READY and validated(row, policy)
                and not rejected(connection, row))


def record_policy(connection, config):
    value = descriptor(config)
    encoded = js(value)
    old = connection.execute('SELECT value FROM storage_meta WHERE key=?', (META_KEY,)).fetchone()
    if not old or old[0] != encoded:
        connection.execute('INSERT INTO storage_meta VALUES(?,?) ON CONFLICT(key) DO UPDATE SET value=excluded.value', (META_KEY, encoded))
        audit(connection, 'SYSTEM_FILE_PROCESSING', 'FILE_PROCESSING_POLICY', config.tenant,
              json.loads(old[0]) if old else None, value)
    return value


def queue_legacy(storage):
    """Retain old DB blobs; queue the same version without a browser re-upload."""
    from .storage import hash_file, safe_name
    from .service import Error
    with connect(storage.db_path) as connection:
        row=connection.execute('''SELECT v.id AS version_id,v.file_name,v.file_sha256,
            f.rowid AS content_rowid,f.size_bytes,f.mime FROM document_versions v
            JOIN file_contents f ON f.sha256=v.file_sha256
            LEFT JOIN storage_attachments a ON a.version_id=v.id
            LEFT JOIN storage_meta m ON m.key='content_legacy_block:'||v.id
            WHERE a.version_id IS NULL AND m.key IS NULL ORDER BY v.uploaded_at,v.id LIMIT 1''').fetchone()
    if not row:return False
    def blocked(reason):
        with connect(storage.db_path) as c:
            c.execute('BEGIN IMMEDIATE')
            key='content_legacy_block:'+row['version_id']
            if not c.execute('SELECT 1 FROM storage_meta WHERE key=?',(key,)).fetchone():
                c.execute('INSERT INTO storage_meta VALUES(?,?)',(key,reason))
                audit(c,'SYSTEM_FILE_PROCESSING','FILE_LEGACY_CONTENT_BLOCKED',row['version_id'],None,{'reason':reason})
        return True
    try:
        _,mime=safe_name(row['file_name'])
        if not 0<row['size_bytes']<=storage.config.max_upload_bytes:return blocked('LEGACY_CONTENT_SIZE_LIMIT')
        with storage._scratch(row['size_bytes']) as scratch:
            with connect(storage.db_path) as c,c.blobopen('file_contents','content',row['content_rowid'],readonly=True) as source,scratch.open('xb') as target:
                left=row['size_bytes']
                while left:
                    block=source.read(min(65536,left))
                    if not block:return blocked('LEGACY_CONTENT_SIZE_MISMATCH')
                    target.write(block);left-=len(block)
                if source.read(1):return blocked('LEGACY_CONTENT_SIZE_MISMATCH')
            if hash_file(scratch)!=(row['file_sha256'],row['size_bytes']):return blocked('LEGACY_CONTENT_HASH_MISMATCH')
            with scratch.open('rb') as source:stage=storage.stage(source,row['size_bytes'],row['file_name'])
        try:
            with connect(storage.db_path) as c:
                c.execute('BEGIN IMMEDIATE')
                if not c.execute('SELECT 1 FROM storage_attachments WHERE version_id=?',(row['version_id'],)).fetchone():
                    storage.attach(c,row['version_id'],stage,mime,'TENANT_ORIGINAL_V1')
                    audit(c,'SYSTEM_FILE_PROCESSING','FILE_LEGACY_CONTENT_QUEUED',row['version_id'],{'legacy_db_blob':row['file_sha256']},{'same_version':True,'policy':POLICY,'malware_scan_performed':False})
        finally:storage.discard_unbound(stage['upload_id'])
    except Error as error:
        if error.status in (429,507):return False
        return blocked('LEGACY_CONTENT_FORMAT_INVALID')
    return True
