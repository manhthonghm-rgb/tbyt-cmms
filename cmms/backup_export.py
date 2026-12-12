"""Bounded archival verification; a clean scan is not permission to open content."""
from contextlib import ExitStack, closing
import gzip
import hashlib
import io
import json
import os
import shutil
from pathlib import Path, PurePosixPath
import sqlite3
import tempfile
import time
import zipfile

from .backup import RESERVE_BYTES, _stream_exact, checked_backup_exclusions, quarantined_staging
from .db import verify_audit, connect, js
from .server_scanner import ClamDScanner

MAX_OBJECT = 64 * 1024 * 1024
SCHEDULED_STAGE_BYTES = MAX_OBJECT
MAX_BUNDLE = 320 * 1024 * 1024
MAX_TOTAL = 128 * 1024 * 1024
MAX_MANUAL_TOTAL = 3 * MAX_BUNDLE
# Large archives share the opt-in, supervised ClamD profile. Allow time
# for the transfer as well as the bounded 240-second native scan.
MANUAL_VERIFY_SECONDS = 405
MANUAL_SCAN_SECONDS = 260
MAX_OBJECTS = 4096
MAX_DEPTH = 8
TTL = 900
ASSURANCE = 'ARCHIVAL_MALWARE_SCREENED_NOT_SAFE_TO_OPEN'


class BackupAttachmentRestriction(ValueError):
    def __init__(self, detail):
        super().__init__('BACKUP_ATTACHMENT_RESTRICTION')
        self.detail = detail


class BackupScanner(ClamDScanner):
    tag = 'clamd-backup-v1'
    max_file_bytes = MAX_BUNDLE

    def __init__(self, *, runtime_generation=None, **kwargs):
        super().__init__(**kwargs)
        self.runtime_generation = runtime_generation

    def generation(self):
        value = self.runtime_generation() if self.runtime_generation else None
        if not isinstance(value, str) or not value:
            raise ValueError('BACKUP_RUNTIME_PROFILE_UNAVAILABLE')
        return value


def digest(data):
    return hashlib.sha256(data).hexdigest()


def bounded_read(handle, limit=MAX_OBJECT, *, error='BACKUP_OBJECT_LIMIT'):
    data = handle.read(limit + 1)
    if len(data) > limit:
        raise ValueError(error)
    return data


def safe_name(name):
    p = PurePosixPath(name)
    if not name or '\\' in name or '\x00' in name or p.is_absolute() or any(x in ('', '.', '..') for x in name.split('/')):
        raise ValueError('BACKUP_UNSAFE_MEMBER')


def stage_manual_bundle(path, staged, check_deadline):
    """Copy once in chunks, keeping the verified bytes private to this process."""
    from .backup import RESERVE_BYTES

    sha = hashlib.sha256()
    size = 0
    with path.open('rb') as source:
        expected_size = os.fstat(source.fileno()).st_size
        if expected_size > MAX_BUNDLE:
            raise ValueError('BACKUP_BUNDLE_SIZE_LIMIT')
        # The private copy and ClamD's INSTREAM spool both use the runtime disk.
        if shutil.disk_usage(tempfile.gettempdir()).free < 2 * expected_size + RESERVE_BYTES:
            raise ValueError('BACKUP_EXPORT_LOW_DISK_SPACE')
        while block := source.read(1024 * 1024):
            check_deadline()
            size += len(block)
            if size > MAX_BUNDLE:
                raise ValueError('BACKUP_BUNDLE_SIZE_LIMIT')
            staged.write(block)
            sha.update(block)
        if size != expected_size:
            raise ValueError('BACKUP_BUNDLE_SIZE_CHANGED')
    staged.flush()
    staged.seek(0)
    return sha.hexdigest(), size


def _scheduled_recovery(snapshot, manifest, exclusions, folder):
    """Derive an exact, reproducible recovery ZIP. Keep the full local snapshot untouched."""
    original = snapshot.with_suffix('.zip')
    target = folder / (snapshot.stem + '-recovery.sqlite3')
    info = manifest['storage']
    skipped = {r['key']: r for r in exclusions}
    kept = [r for r in info['files'] if r['key'] not in skipped]
    filtered = dict(info, directory=target.with_suffix('.files').name,
                    excluded_files=exclusions, files=kept)
    result = dict(manifest, file=target.name, bundle=target.with_suffix('.zip').name, storage=filtered)
    deadline = time.monotonic() + 120
    if shutil.disk_usage(folder).free < MAX_BUNDLE + RESERVE_BYTES:
        raise ValueError('BACKUP_EXPORT_LOW_DISK_SPACE')
    if original.stat().st_size > MAX_MANUAL_TOTAL:
        raise ValueError('BACKUP_BUNDLE_SIZE_LIMIT')
    with zipfile.ZipFile(original) as src:
        meta = snapshot.with_suffix('.manifest.json').name
        keys = [r['key'] for r in info['files']]
        expected = {snapshot.name, meta} | {info['directory'] + '/' + k for k in keys}
        if (len(expected) != len(keys)+2 or len(expected) != len(src.namelist())
                or set(src.namelist()) != expected or not skipped.keys() <= set(keys)
                or len(expected) > MAX_OBJECTS or info['directory'] != snapshot.with_suffix('.files').name):
            raise ValueError('BACKUP_MEMBER_SET_INVALID')
        size = 0
        for member in src.infolist():
            safe_name(member.filename)
            size += member.file_size
            if member.is_dir() or member.flag_bits & 1 or member.file_size > MAX_OBJECT or size > MAX_MANUAL_TOTAL:
                raise ValueError('BACKUP_MEMBER_INVALID')
        if json.loads(src.read(meta)) != manifest:
            raise ValueError('BACKUP_CREATED_MANIFEST_MISMATCH')
        # Fixed ZIP metadata keeps the receipt stable on revalidation. Check even
        # the quarantined input bytes without writing them to the export.
        with zipfile.ZipFile(target.with_suffix('.zip'), 'x') as out:
            def copy(name, dest, length, sha, compress=False):
                if time.monotonic() >= deadline:
                    raise ValueError('BACKUP_VERIFICATION_TIMEOUT')
                with ExitStack() as stack:
                    source = stack.enter_context(src.open(name))
                    writer = None
                    if dest is not None:
                        entry = zipfile.ZipInfo(dest)
                        if compress:
                            entry.compress_type = zipfile.ZIP_DEFLATED
                        writer = stack.enter_context(out.open(entry, 'w'))
                    if _stream_exact(source, writer, length)[0] != sha:
                        raise ValueError('BACKUP_PAYLOAD_DIGEST')
                if out.fp.tell() > MAX_BUNDLE:
                    raise ValueError('BACKUP_BUNDLE_SIZE_LIMIT')
            copy(snapshot.name, target.name, src.getinfo(snapshot.name).file_size, manifest['sha256'], True)
            out.writestr(zipfile.ZipInfo(target.with_suffix('.manifest.json').name), js(result).encode(),
                         compress_type=zipfile.ZIP_DEFLATED)
            for r in info['files']:
                key = r['key']
                dest = filtered['directory'] + '/' + key
                if key in skipped:
                    if (r['sha256'], r['bytes'], r['encoding']) != (skipped[key]['sha256'], skipped[key]['bytes'], 'raw'):
                        raise ValueError('BACKUP_INVALID_EXCLUSIONS')
                    dest = None
                copy(info['directory'] + '/' + key, dest, r['bytes'], r['sha256'])
    return target, result


def verify_scheduled(snapshot, scanner, storage, manifest, receipt=None):
    """Use the existing staged scanner for large exports. Never publish quarantined bytes."""
    snapshot = Path(snapshot)
    info = manifest.get('storage', {})
    if (manifest['file'] != snapshot.name or manifest['bundle'] != snapshot.with_suffix('.zip').name
            or 'excluded_files' in info or snapshot.name.endswith('-recovery.sqlite3')):
        raise ValueError('BACKUP_MANIFEST_NAMES')
    exclusions = []
    if any(r['key'].startswith('staging/') for r in info.get('files', [])):
        with snapshot.open('rb') as handle:
            if _stream_exact(handle, None, snapshot.stat().st_size)[0] != manifest['sha256']:
                raise ValueError('BACKUP_DATABASE_DIGEST')
        with closing(sqlite3.connect(snapshot.as_uri()+'?mode=ro&immutable=1', uri=True)) as conn:
            conn.row_factory = sqlite3.Row
            conn.execute('PRAGMA trusted_schema=OFF')
            conn.execute('PRAGMA query_only=ON')
            exclusions = quarantined_staging(conn, info['tenant'])
    if receipt is not None and receipt.get('recovery_excluded', 0) != len(exclusions):
        raise ValueError('BACKUP_COMPLETED_ARCHIVE_MISMATCH')
    with tempfile.TemporaryDirectory(prefix='cmms-verified-export-') as folder:
        if exclusions:
            snapshot, manifest = _scheduled_recovery(snapshot, manifest, exclusions, Path(folder))
        staged = bool(exclusions) or snapshot.with_suffix('.zip').stat().st_size > SCHEDULED_STAGE_BYTES
        verified = verify_export(snapshot, scanner, storage, expected_manifest=manifest,
                                 expected_archive=receipt, manual=staged)
        verified['recovery_excluded'] = len(exclusions)
        return verified


def verify_export(snapshot, scanner, storage=None, expected_manifest=None, *, expected_archive=None, manual=False):
    with ExitStack() as resources:
        snapshot = Path(snapshot)
        staged = resources.enter_context(tempfile.TemporaryFile(mode='w+b')) if manual else None
        export = _verify_export(snapshot, scanner, storage, expected_manifest, expected_archive, staged)
        resources.pop_all()
        return export


def _verify_export(snapshot, scanner, storage, expected_manifest, expected_archive, staged):
    """Acquire once, inspect and scan that value, return only those identical bytes."""
    if not isinstance(scanner, BackupScanner):
        raise ValueError('BACKUP_SCANNER_NOT_CONFIGURED')
    manual = staged is not None
    deadline = time.monotonic() + (MANUAL_VERIFY_SECONDS if manual else 120)
    generation = scanner.generation()
    def check_deadline():
        if time.monotonic() >= deadline:
            raise ValueError('BACKUP_VERIFICATION_TIMEOUT')
    total_limit = MAX_MANUAL_TOTAL if manual else MAX_TOTAL
    bundle_path = snapshot.with_suffix('.zip')
    if manual:
        bundle_sha, bundle_size = stage_manual_bundle(bundle_path, staged, check_deadline)
    else:
        with bundle_path.open('rb') as handle:
            bundle = bounded_read(handle, MAX_OBJECT)
        bundle_sha, bundle_size = digest(bundle), len(bundle)
    # Archival revalidation is available only to the automation reader using a
    # private COMPLETED receipt written after strict original verification.
    # Match held immutable bytes before trusting that historical guarantee.
    archived = expected_archive is not None
    if archived and (not isinstance(expected_archive, dict) or expected_manifest is None
                     or (bundle_sha, bundle_size) != (expected_archive.get('sha256'), expected_archive.get('bytes'))):
        raise ValueError('BACKUP_COMPLETED_ARCHIVE_MISMATCH')
    total = count = members_seen = 0
    attachment_guards = []
    excluded_hashes = set()
    evidence = None
    with tempfile.TemporaryDirectory(prefix='cmms-backup-scan-') as directory:
        scan_path = Path(directory) / 'object'
        def accept_proof(result, sha256, size):
            nonlocal evidence
            check_deadline()
            if scanner.generation() != generation:
                raise ValueError('BACKUP_RUNTIME_GENERATION_CHANGED')
            check_deadline()
            proof = result.get('evidence')
            if result.get('safety') != 'CLEAN' or not isinstance(proof, dict) or not scanner.verifies_original(proof, sha256, size):
                raise ValueError('BACKUP_SCAN_NOT_VERIFIED')
            context = tuple(proof[k] for k in ('engine_version', 'signature_version', 'signature_updated_at'))
            if evidence is not None and evidence != context:
                raise ValueError('BACKUP_SCANNER_CONTEXT_CHANGED')
            evidence = context

        def scan(data, depth=0, expand=True):
            nonlocal total, count, members_seen
            check_deadline()
            total += len(data); count += 1
            if len(data) > MAX_OBJECT or total > total_limit or count > MAX_OBJECTS or depth > MAX_DEPTH:
                raise ValueError('BACKUP_EXPANSION_LIMIT')
            if not data:
                return  # Empty objects have no bytes to scan.
            sha256 = digest(data)
            if sha256 in excluded_hashes:
                raise ValueError('BACKUP_EXCLUDED_PAYLOAD_PRESENT')
            scan_path.write_bytes(data)
            scanner.timeout = min(30, max(.001, deadline - time.monotonic()))
            accept_proof(scanner.scan(scan_path), sha256, len(data))
            if not expand:
                return
            if zipfile.is_zipfile(io.BytesIO(data)) or data.startswith((b'PK\x03\x04', b'PK\x05\x06', b'PK\x07\x08')):
                with zipfile.ZipFile(io.BytesIO(data)) as archive:
                    seen = set()
                    members = archive.infolist()
                    members_seen += len(members)
                    if members_seen > MAX_OBJECTS:
                        raise ValueError('BACKUP_MEMBER_LIMIT')
                    for member in members:
                        name = member.filename.rstrip('/') if member.is_dir() else member.filename
                        safe_name(name)
                        if name in seen or member.flag_bits & 1 or member.is_dir() and member.file_size != 0:
                            raise ValueError('BACKUP_ARCHIVE_AMBIGUOUS')
                        seen.add(name)
                        if member.file_size > MAX_OBJECT or member.file_size > total_limit - total:
                            raise ValueError('BACKUP_EXPANSION_LIMIT')
                        if not member.is_dir():
                            with archive.open(member) as handle:
                                scan(bounded_read(handle), depth + 1)
            elif data.startswith(b'\x1f\x8b'):
                with gzip.GzipFile(fileobj=io.BytesIO(data)) as handle:
                    scan(bounded_read(handle), depth + 1)
            elif data.startswith((b'Rar!', b'7z\xbc\xaf\x27\x1c', b'BZh', b'\xfd7zXZ')) or data[257:262] == b'ustar':
                raise ValueError('BACKUP_UNSUPPORTED_ARCHIVE')

        if manual:
            total, count = bundle_size, 1
            timeout = min(MANUAL_SCAN_SECONDS, deadline - time.monotonic())
            check_deadline()
            accept_proof(scanner.scan_file(staged, timeout=timeout), bundle_sha, bundle_size)
            archive_source = staged
        else:
            scan(bundle, expand=False)
            archive_source = io.BytesIO(bundle)
        with zipfile.ZipFile(archive_source) as archive:
            members = archive.infolist()
            names = [m.filename for m in members]
            if len(names) != len(set(names)) or len(names) > MAX_OBJECTS:
                raise ValueError('BACKUP_MEMBER_SET_INVALID')
            for member in members:
                safe_name(member.filename)
                if member.flag_bits & 1 or member.is_dir() or member.file_size > MAX_OBJECT:
                    raise ValueError('BACKUP_MEMBER_INVALID')
            def read(name):
                with archive.open(name) as handle:
                    return bounded_read(handle)
            manifest_name = snapshot.with_suffix('.manifest.json').name
            manifest_bytes = read(manifest_name)
            manifest = json.loads(manifest_bytes)
            if expected_manifest is not None and manifest != expected_manifest:
                raise ValueError('BACKUP_CREATED_MANIFEST_MISMATCH')
            if manifest['file'] != snapshot.name or manifest['bundle'] != snapshot.with_suffix('.zip').name:
                raise ValueError('BACKUP_MANIFEST_NAMES')
            database = read(snapshot.name)
            if digest(database) != manifest['sha256']:
                raise ValueError('BACKUP_DATABASE_DIGEST')
            scan(manifest_bytes); scan(database, expand=False)
            expected = {snapshot.name, manifest_name}
            storage_manifest = manifest.get('storage', {})
            recovery = 'excluded_files' in storage_manifest
            if recovery != snapshot.name.endswith('-recovery.sqlite3') or recovery and not manual:
                raise ValueError('BACKUP_INVALID_EXCLUSIONS')
            files = storage_manifest.get('files', [])
            directory_name = snapshot.with_suffix('.files').name
            if storage_manifest and storage_manifest.get('directory') != directory_name:
                raise ValueError('BACKUP_STORAGE_DIRECTORY')
            declared = {}
            for item in files:
                safe_name(item['key'])
                name = directory_name + '/' + item['key']
                if name in expected:
                    raise ValueError('BACKUP_DUPLICATE_PAYLOAD')
                expected.add(name)
                declared[item['key']] = (item['sha256'], item['bytes'], item['source_sha'], item['source_bytes'], item['encoding'])
            if set(names) != expected:
                raise ValueError('BACKUP_MEMBER_SET_INVALID')
            with closing(sqlite3.connect(':memory:')) as connection:
                connection.deserialize(database)
                connection.row_factory = sqlite3.Row
                connection.set_progress_handler(lambda: int(time.monotonic() >= deadline), 1000)
                connection.execute('PRAGMA query_only=ON')
                connection.execute('PRAGMA trusted_schema=OFF')
                if connection.execute('PRAGMA integrity_check').fetchone()[0] != 'ok' or connection.execute('PRAGMA foreign_key_check').fetchall():
                    raise ValueError('BACKUP_DATABASE_INTEGRITY')
                if verify_audit(connection) != manifest['audit']:
                    raise ValueError('BACKUP_AUDIT_MISMATCH')
                all_tables = connection.execute("SELECT name,sql FROM sqlite_master WHERE type='table'").fetchall()
                if any((r['sql'] or '').upper().startswith('CREATE VIRTUAL TABLE') for r in all_tables):
                    raise ValueError('BACKUP_VIRTUAL_TABLE_UNSUPPORTED')
                tables = [r['name'] for r in all_tables if not r['name'].startswith('sqlite_')]
                quote = lambda name: '"' + name.replace('"', '""') + '"'
                counts = {t: connection.execute('SELECT COUNT(*) FROM ' + quote(t)).fetchone()[0] for t in tables}
                if counts != manifest['counts'] or (connection.execute('PRAGMA user_version').fetchone()[0] or 1) != manifest['schema_version']:
                    raise ValueError('BACKUP_COUNTS_OR_SCHEMA')
                exclusions = checked_backup_exclusions(connection, storage_manifest, storage.config.tenant if storage else None)
                excluded_ids = {item['version_id'] for item in exclusions}
                excluded_keys = {item['key'] for item in exclusions}
                excluded_hashes.update(item['sha256'] for item in exclusions)
                if 'storage_attachments' in tables:
                    for row in connection.execute('SELECT * FROM storage_attachments'):
                        if storage is None or row['tenant'] != storage.config.tenant:
                            raise BackupAttachmentRestriction('STORAGE_SCOPE')
                        if row['version_id'] in excluded_ids:
                            continue
                        if row['safety'] == 'INFECTED' or row['status'] == 'QUARANTINE':
                            raise BackupAttachmentRestriction('QUARANTINE')
                        if row['safety'] != 'CLEAN' or row['status'] not in ('READY','PRESERVED','NO_BENEFIT'):
                            raise BackupAttachmentRestriction('REVIEW_PENDING')
                        if not row['scan_tag'] or not archived and not storage.evidence_ready(row,connection):
                            raise BackupAttachmentRestriction('SCAN_PROOF')
                        attachment_guards.append({k:row[k] for k in ('version_id','source_sha','source_bytes','tenant')})
                retained = {}
                if 'storage_blobs' in tables:
                    for b in connection.execute('SELECT * FROM storage_blobs'):
                        if (storage is None or b['tenant'] != storage.config.tenant or not connection.execute(
                                'SELECT 1 FROM storage_attachments WHERE blob_id=? AND tenant=? AND source_sha=? AND source_bytes=? LIMIT 1',
                                (b['id'],b['tenant'],b['source_sha'],b['source_bytes'])).fetchone()):
                            raise ValueError('BACKUP_BLOB_PROVENANCE_UNVERIFIED')
                        retained[b['storage_key']] = (b['stored_sha'], b['stored_bytes'], b['source_sha'], b['source_bytes'], b['encoding'])
                    for u in connection.execute('SELECT u.* FROM storage_uploads u JOIN storage_attachments a ON a.upload_id=u.id JOIN storage_jobs j ON j.version_id=a.version_id WHERE a.blob_id IS NULL'):
                        if u['temp_key'] not in excluded_keys:
                            retained[u['temp_key']] = (u['source_sha'], u['source_bytes'], u['source_sha'], u['source_bytes'], 'raw')
                if retained != declared:
                    raise ValueError('BACKUP_STORAGE_INVENTORY')
                # Scan every retained BLOB, not just currently linked attachments.
                for table in [r['name'] for r in all_tables]:
                    for column in connection.execute('PRAGMA table_xinfo(' + quote(table) + ')').fetchall():
                        col = quote(column['name'])
                        for row in connection.execute('SELECT ' + col + ' FROM ' + quote(table) + " WHERE typeof(" + col + ")='blob'"):
                            scan(row[0])
                for table in ('registry_imports', 'file_contents'):
                    if table in tables:
                        for row in connection.execute('SELECT * FROM ' + table):
                            if digest(row['content']) != row['sha256'] or table == 'file_contents' and len(row['content']) != row['size_bytes']:
                                raise ValueError('BACKUP_SOURCE_DIGEST')
            for item in files:
                data = read(directory_name + '/' + item['key'])
                if (digest(data), len(data)) != (item['sha256'], item['bytes']):
                    raise ValueError('BACKUP_PAYLOAD_DIGEST')
                scan(data, expand=False)
                if item['encoding'] == 'gzip':
                    with gzip.GzipFile(fileobj=io.BytesIO(data)) as handle:
                        original = bounded_read(handle)
                elif item['encoding'] == 'raw':
                    original = data
                else:
                    raise ValueError('BACKUP_ENCODING_UNSUPPORTED')
                if (digest(original), len(original)) != (item['source_sha'], item['source_bytes']):
                    raise ValueError('BACKUP_ORIGINAL_DIGEST')
                scan(original)
    check_deadline()
    return {**({'file': staged} if manual else {'data': bundle}), 'sha256': bundle_sha, 'bytes': bundle_size,
            'context': evidence, 'generation': generation, 'attachments': attachment_guards,
            'expires_at': time.time() + TTL, 'expires_monotonic': time.monotonic() + TTL, 'assurance': ASSURANCE}


def attachments_current(export, storage):
    if not export['attachments']:
        return True
    if storage is None:
        return False
    with connect(storage.db_path) as connection:
        for expected in export['attachments']:
            row = connection.execute('SELECT * FROM storage_attachments WHERE version_id=?',(expected['version_id'],)).fetchone()
            if (row is None or any(row[k] != v for k,v in expected.items()) or not row['scan_tag']
                    or row['safety'] != 'CLEAN' or row['status'] not in ('READY','PRESERVED','NO_BENEFIT')
                    or row['tenant'] != storage.config.tenant or not storage.evidence_ready(row,connection)):
                return False
    return True


def export_is_current(export, scanner, storage=None):
    try:
        if scanner.generation() != export['generation']:
            return False
    except (OSError, ValueError, TypeError):
        return False
    scanner.last_probe = float('-inf')  # Consumption requires a live check, not the upload health cache.
    if time.monotonic() >= export['expires_monotonic'] or time.time() >= export['expires_at'] or not scanner.refresh_health():
        return False
    if scanner.generation() != export['generation']:
        return False
    if not attachments_current(export, storage):
        return False
    context = scanner.current_evidence
    if export['context'] != tuple(context[k] for k in ('engine_version', 'signature_version', 'signature_updated_at')):
        return False
    if staged := export.get('file'):
        return not staged.closed and export['bytes'] == os.fstat(staged.fileno()).st_size
    return export['sha256'] == digest(export['data']) and export['bytes'] == len(export['data'])
