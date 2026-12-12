"""Consistent SQLite backup, verified recovery to a new destination only."""
import json
import hashlib
import shutil
import sqlite3
import os
import time
import uuid
import zipfile
from pathlib import Path

from .db import audit, connect, js, now, verify_audit
from .storage import Storage, StorageConfig, hash_file

_SQLITE_BACKUP_SECONDS=60
RESERVE_BYTES=256*1024*1024


def backup_space_status(connection,folder,*,recovery=False):
    """Conservative working-space estimate, not a quota or concurrent reservation."""
    size=connection.execute('PRAGMA page_count').fetchone()[0]*connection.execute('PRAGMA page_size').fetchone()[0]
    tables={row[0] for row in connection.execute("SELECT name FROM sqlite_master WHERE type='table'")}
    if 'storage_blobs' in tables:
        size+=connection.execute('SELECT COALESCE(SUM(stored_bytes),0) FROM storage_blobs').fetchone()[0]
    if 'storage_uploads' in tables:
        if recovery and {'storage_attachments','storage_jobs'} <= tables:
            # Count every bound staging row the snapshot could copy. Published
            # blobs already contribute their stored bytes above.
            size+=connection.execute("""SELECT COALESCE(SUM(u.source_bytes),0)
                FROM storage_uploads u JOIN storage_attachments a ON a.upload_id=u.id
                JOIN storage_jobs j ON j.version_id=a.version_id
                WHERE a.blob_id IS NULL""").fetchone()[0]
        else:
            # Preserve the conservative estimate for full and scheduled backups.
            size+=connection.execute('SELECT COALESCE(SUM(source_bytes),0) FROM storage_uploads WHERE version_id IS NOT NULL').fetchone()[0]
    destination=Path(folder).resolve()
    while not destination.exists() and destination.parent!=destination:destination=destination.parent
    return {'free_bytes':shutil.disk_usage(destination).free,
            'required_free_bytes':size*3+RESERVE_BYTES}


def _backup_audit(db_path,actor,name,deadline,folder,admission,*,recovery=False):
    from .service import Error
    # Roll back a busy reservation/commit before retrying. Authorization and
    # the audit head must be read again inside the new writer transaction.
    while True:
        remaining=deadline-time.monotonic()
        if remaining<=0:raise TimeoutError('SQLite backup deadline exceeded; no completed bundle')
        admission_busy=None
        try:
            with connect(db_path) as source:
                source.execute('PRAGMA busy_timeout='+str(max(1,min(250,int(remaining*1000)))))
                source.execute('BEGIN IMMEDIATE')
                from .auth import operational,actor as authorize_actor
                real=operational(source)
                if real:authorize_actor(source,actor,'backup')
                try:admission.acquire()
                except Error as error:
                    if error.args==('BACKUP_BUSY',) and error.status==429:admission_busy=error
                    raise
                # Recheck on each busy transaction retry, after authorization and
                # before committing a success audit or allocating snapshot payload.
                space=backup_space_status(source,folder,recovery=recovery)
                if space['free_bytes']<space['required_free_bytes']:
                    from .service import Error
                    raise Error('BACKUP_LOW_DISK_SPACE',503)
                audit(source,actor,'SAO_LUU',name,None,{'scope':'OPERATIONAL' if real else 'LOCAL_MO_PHONG'})
                source.commit()
            return real
        except (sqlite3.OperationalError,Error) as error:
            if isinstance(error,sqlite3.OperationalError):
                if getattr(error,'sqlite_errorcode',0)&255 not in (sqlite3.SQLITE_BUSY,sqlite3.SQLITE_LOCKED):raise
            elif error is not admission_busy:raise
            # The connection context has rolled back and closed before queuing.
            # Never sleep for OS admission while retaining a SQLite writer lock.
            remaining=deadline-time.monotonic()
            if remaining<=0:raise TimeoutError('SQLite backup deadline exceeded; no completed bundle') from error
            time.sleep(min(.01,remaining))

def _table_exists(c, name):
    return bool(c.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name=?",(name,)).fetchone())


def _restore_scan_context(dest,current):
    """Keep current scanner trust, including its absence; never revive snapshot trust."""
    from .scan_verdict import CONTEXT_KEY
    if not _table_exists(dest,'storage_meta'):return
    from .content_policy import META_KEY
    for key in (CONTEXT_KEY,META_KEY):
        dest.execute('DELETE FROM storage_meta WHERE key=?',(key,))
        if _table_exists(current,'storage_meta'):
            row=current.execute('SELECT value FROM storage_meta WHERE key=?',(key,)).fetchone()
            if row:dest.execute('INSERT INTO storage_meta VALUES(?,?)',(key,row[0]))


def _restore_provisioning_catalog(dest, current, record_id, kind, copied):
    """Copy current catalog dependencies without inventing identity verification."""
    if record_id in copied:
        if copied[record_id] != kind:raise ValueError('Conflicting provisioning catalog kinds')
        return
    record=current.execute('SELECT * FROM catalog_records WHERE id=? AND kind=?',(record_id,kind)).fetchone()
    if not record:raise ValueError('Current account provisioning catalog dependency is missing')
    existing=dest.execute('SELECT * FROM catalog_records WHERE id=?',(record_id,)).fetchone()
    if existing and existing['kind'] != kind:raise ValueError('Account provisioning catalog kind conflicts with snapshot')
    # Mark before traversing to reject malformed, cyclic department dependencies.
    copied[record_id]=None
    if record['department_id']:
        _restore_provisioning_catalog(dest,current,record['department_id'],'department',copied)
    versions=current.execute('SELECT * FROM catalog_versions WHERE record_id=?',(record_id,)).fetchall()
    for version in versions:
        old=dest.execute('SELECT * FROM catalog_versions WHERE record_id=? AND revision=?',(record_id,version['revision'])).fetchone()
        if old and tuple(old) != tuple(version):raise ValueError('Account provisioning catalog history conflicts with snapshot')
    if kind=='department' and record['code'] and dest.execute("SELECT 1 FROM catalog_records WHERE kind='department' AND code=? AND id<>?",(record['code'],record_id)).fetchone():
        raise ValueError('Account provisioning department code conflicts with snapshot')
    dest.execute("""INSERT INTO catalog_records VALUES(?,?,?,?,?,?,?,?) ON CONFLICT(id) DO UPDATE SET
        kind=excluded.kind,code=excluded.code,name=excluded.name,department_id=excluded.department_id,
        data_json=excluded.data_json,revision=excluded.revision,selectable=excluded.selectable""",tuple(record))
    for version in versions:dest.execute('INSERT OR IGNORE INTO catalog_versions VALUES(?,?,?,?)',tuple(version))
    for source in current.execute('SELECT * FROM catalog_sources WHERE record_id=?',(record_id,)):
        old=dest.execute('SELECT * FROM catalog_sources WHERE batch_sha=? AND kind=? AND source_row=?',tuple(source)[:3]).fetchone()
        if old and tuple(old) != tuple(source):raise ValueError('Account provisioning catalog source conflicts with snapshot')
        dest.execute('INSERT OR IGNORE INTO catalog_sources VALUES(?,?,?,?,?)',tuple(source))
    copied[record_id]=kind


def restore_current_accounts(dest, current):
    """Current credentials/provisioning win; no bearer token survives recovery."""
    from .account_activation import UNUSABLE_PASSWORD_HASH, ensure_schema
    snapshot_provisioned=set()
    if _table_exists(dest,'auth_account_provisioning'):
        snapshot_provisioned={r[0] for r in dest.execute('SELECT actor_id FROM auth_account_provisioning')}
    if _table_exists(dest,'auth_activation_tokens'):dest.execute('DELETE FROM auth_activation_tokens')
    if _table_exists(dest,'auth_account_provisioning'):dest.execute('DELETE FROM auth_account_provisioning')
    current_provisioned=[]
    if _table_exists(current,'auth_account_provisioning'):
        current_provisioned=current.execute('SELECT * FROM auth_account_provisioning').fetchall()
        ensure_schema(dest)
    users=current.execute('SELECT * FROM auth_users').fetchall()
    # Preserve referenced actor/account identities. REPLACE would delete them,
    # break foreign keys or silently cascade-delete dependent security state.
    dest.execute('UPDATE auth_users SET active=0,revision=revision+1')
    for user in users:
        collision=dest.execute('SELECT actor_id FROM auth_users WHERE username=? AND actor_id<>?',(user['username'],user['actor_id'])).fetchone()
        if collision:
            dest.execute('UPDATE auth_users SET username=? WHERE actor_id=?',('RESTORE-DISABLED:'+uuid.uuid4().hex,collision[0]))
    for user in users:
        live_actor=current.execute('SELECT * FROM actors WHERE id=?',(user['actor_id'],)).fetchone()
        if not live_actor:raise ValueError('Current account actor is missing')
        dest.execute("""INSERT INTO actors VALUES(?,?,?,?,?,?,?) ON CONFLICT(id) DO UPDATE SET
            name=excluded.name,role=excluded.role,site=excluded.site,authority_ref=excluded.authority_ref,
            active=excluded.active,simulation=excluded.simulation""",tuple(live_actor))
        dest.execute("""INSERT INTO auth_users VALUES(?,?,?,?,?,?) ON CONFLICT(actor_id) DO UPDATE SET
            username=excluded.username,password_hash=excluded.password_hash,active=excluded.active,
            valid_until=excluded.valid_until,revision=excluded.revision""",tuple(user))
    copied={};issues={};live_ids={user['actor_id'] for user in users}
    for provision in current_provisioned:
        aid=provision['actor_id']
        if aid not in live_ids:raise ValueError('Current account provisioning has no account')
        creator=current.execute('SELECT * FROM actors WHERE id=?',(provision['created_by'],)).fetchone()
        if not creator:raise ValueError('Current account provisioning creator is missing')
        if not dest.execute('SELECT 1 FROM actors WHERE id=?',(creator['id'],)).fetchone():
            dest.execute('INSERT INTO actors VALUES(?,?,?,?,?,?,?)',tuple(creator))
        _restore_provisioning_catalog(dest,current,provision['person_id'],'person',copied)
        _restore_provisioning_catalog(dest,current,provision['department_id'],'department',copied)
        dest.execute('INSERT INTO auth_account_provisioning VALUES(?,?,?,?,?,?,?)',tuple(provision))
        if provision['state']=='pending_activation':
            # Pending state is not an identity, permission, or usable password.
            dest.execute('UPDATE auth_users SET password_hash=? WHERE actor_id=?',(UNUSABLE_PASSWORD_HASH,aid))
    # Missing current provenance is never reconstructed from a stale snapshot.
    # Keep historical actors for references, but require explicit account recovery.
    missing=snapshot_provisioned-{r['actor_id'] for r in current_provisioned}
    for aid in sorted(missing):
        dest.execute('UPDATE auth_users SET active=0,password_hash=?,revision=revision+1 WHERE actor_id=?',(UNUSABLE_PASSWORD_HASH,aid))
        issues[aid]='CURRENT_ACCOUNT_PROVISIONING_MISSING'
    return issues


def restored_source_reason(dest,current,ref,info,current_db):
    """A source must remain the same safe version in both current state and snapshot."""
    did=ref.get('document_id');vid=ref.get('version_id')
    if not did or not vid:return 'SOURCE_REFERENCE_MISSING'
    old=dest.execute('SELECT * FROM document_versions WHERE id=? AND document_id=?',(vid,did)).fetchone()
    live=current.execute('SELECT * FROM document_versions WHERE id=? AND document_id=?',(vid,did)).fetchone()
    if not old or not live or tuple(old)!=tuple(live):return 'SOURCE_VERSION_NOT_IN_SNAPSHOT'
    def links(c):return {r[0] for r in c.execute('SELECT device_id FROM document_asset_links l WHERE document_id=? AND NOT EXISTS(SELECT 1 FROM document_unlinks u WHERE u.document_id=l.document_id AND u.device_id=l.device_id)',(did,))}
    from .policy_sources import is_source
    if is_source(dest,did) or is_source(current,did):
        # Shared sources intentionally have no device links; preserve their original scope.
        for c in (dest,current):
            doc=c.execute('SELECT classification FROM asset_documents WHERE id=?',(did,)).fetchone()
            if not is_source(c,did) or not doc or doc[0]!='DOCUMENT' or c.execute('SELECT 1 FROM document_asset_links WHERE document_id=?',(did,)).fetchone():return 'SOURCE_ASSOCIATIONS_CHANGED'
    elif not links(dest) or links(dest)!=links(current):return 'SOURCE_ASSOCIATIONS_CHANGED'
    original=dest.execute('SELECT * FROM storage_attachments WHERE version_id=?',(vid,)).fetchone()
    live_attachment=current.execute('SELECT * FROM storage_attachments WHERE version_id=?',(vid,)).fetchone()
    safe=lambda a:a and a['safety']=='CLEAN' and a['status'] in ('READY','PRESERVED','NO_BENEFIT') and a['scan_tag']
    from .content_policy import recorded_policy,ready
    content_policy=recorded_policy(current)
    if content_policy:
        safe=lambda a:ready(current,a,content_policy)
    if not safe(original) or not safe(live_attachment):
        if original:dest.execute("UPDATE storage_attachments SET safety='UNVERIFIED',status='QUARANTINE',reason='RESTORE_SOURCE_RECONCILIATION_REQUIRED' WHERE version_id=?",(vid,))
        return 'SOURCE_NOT_SAFE'
    blob=dest.execute('SELECT * FROM storage_blobs WHERE id=?',(original['blob_id'],)).fetchone()
    live_blob=current.execute('SELECT * FROM storage_blobs WHERE id=?',(live_attachment['blob_id'],)).fetchone()
    file=next((f for f in (info or {}).get('files',[]) if blob and f['key']==blob['storage_key']),None)
    if not blob or not live_blob or tuple(blob)!=tuple(live_blob) or not file or (file['sha256'],file['bytes'])!=(blob['stored_sha'],blob['stored_bytes']):return 'SOURCE_BYTES_NOT_IN_VERIFIED_BACKUP'
    try:
        store=Storage(current_db,StorageConfig(tenant=live_blob['tenant']),read_only=True)
        if hash_file(store.path(live_blob['storage_key']))!=(live_blob['stored_sha'],live_blob['stored_bytes']):return 'CURRENT_SOURCE_BYTES_CHANGED'
        store._verify_encoded(store.path(live_blob['storage_key']),live_blob['encoding'],live_blob['source_sha'],live_blob['source_bytes'])
    except (OSError,ValueError):return 'CURRENT_SOURCE_BYTES_UNAVAILABLE'
    return None

def restore_identity_dependencies(dest,current,info,current_db):
    """Preserve current master/profile; retain verification only with complete sources."""
    row=current.execute("SELECT value FROM registry_meta WHERE key='forms_person_profiles'").fetchone()
    from .auth import reconciliation_issues
    profiles=json.loads(row[0]) if row else {};issues=dict(reconciliation_issues(current,'identities'));copied={}
    for identity in current.execute('SELECT * FROM actor_identities'):
        aid,pid,verified=tuple(identity);profile=profiles.get(pid);reason=None
        person=current.execute("SELECT * FROM catalog_records WHERE id=? AND kind='person'",(pid,)).fetchone()
        records=[]
        if not person or not profile or any(not profile.get(k) for k in ('organization','department_id','source')):reason='PERSON_MASTER_OR_PROFILE_MISSING'
        else:
            for dep in sorted({person['department_id'],profile['department_id']}-{None}):
                record=current.execute("SELECT * FROM catalog_records WHERE id=? AND kind='department'",(dep,)).fetchone()
                if not record:reason='PERSON_DEPARTMENT_MISSING';break
                records.append(record)
            records.append(person)
        if not reason:
            for record in records:
                versions=current.execute('SELECT * FROM catalog_versions WHERE record_id=?',(record['id'],)).fetchall()
                conflict=any((old:=dest.execute('SELECT * FROM catalog_versions WHERE record_id=? AND revision=?',(v['record_id'],v['revision'])).fetchone()) and tuple(old)!=tuple(v) for v in versions)
                if conflict or (record['kind']=='department' and record['code'] and dest.execute('SELECT 1 FROM catalog_records WHERE code=? AND id<>?',(record['code'],record['id'])).fetchone()):reason='PERSON_CATALOG_CONFLICT';break
                dest.execute('INSERT INTO catalog_records VALUES(?,?,?,?,?,?,?,?) ON CONFLICT(id) DO UPDATE SET kind=excluded.kind,code=excluded.code,name=excluded.name,department_id=excluded.department_id,data_json=excluded.data_json,revision=excluded.revision,selectable=excluded.selectable',tuple(record))
                for v in versions:dest.execute('INSERT OR IGNORE INTO catalog_versions VALUES(?,?,?,?)',tuple(v))
                for source in current.execute('SELECT * FROM catalog_sources WHERE record_id=?',(record['id'],)):dest.execute('INSERT OR IGNORE INTO catalog_sources VALUES(?,?,?,?,?)',tuple(source))
            copied[pid]=profile
        if not reason and verified:
            ref=profile.get('identity_source')
            if not ref:
                event=current.execute("SELECT after_json FROM audit WHERE action='AUTH_IDENTITY' AND entity_id=? ORDER BY seq DESC LIMIT 1",(aid,)).fetchone()
                source=json.loads(event[0]) if event else {}
                if source.get('person_id')==pid:ref={k:source.get(k) for k in ('document_id','version_id')}
            reason=restored_source_reason(dest,current,ref or {},info,current_db)
            if ref:copied[pid]={**profile,'identity_source':ref}
        if not reason and not verified:reason='IDENTITY_NOT_VERIFIED'
        dest.execute('INSERT INTO actor_identities VALUES(?,?,?)',(aid,pid,int(bool(verified) and not reason)))
        if reason:issues[aid]=reason
    dest.execute("INSERT OR REPLACE INTO registry_meta VALUES('forms_person_profiles',?)",(js(copied),))
    return issues

def verified_defender_bundle(snapshot, manifest, storage, connection):
    """Attested scanners release only verified originals and exact snapshot metadata."""
    connection.row_factory=sqlite3.Row
    rows=connection.execute('SELECT a.*,b.storage_key,b.encoding,b.stored_sha,b.stored_bytes,u.temp_key FROM storage_attachments a LEFT JOIN storage_blobs b ON b.id=a.blob_id JOIN storage_uploads u ON u.id=a.upload_id').fetchall()
    allowed={}
    for row in rows:
        if storage.content_only:
            if row['tenant']!=storage.config.tenant or not storage.evidence_ready(row,connection):return 'BACKUP_CONTAINS_UNVERIFIED_FILES'
        elif (row['tenant']!=storage.config.tenant or row['safety']!='CLEAN'
                or row['status'] not in ('READY','PRESERVED','NO_BENEFIT')
                or row['scan_tag']!=storage.scanner.tag
                or not storage.evidence_ready(row,connection)):
            return 'BACKUP_CONTAINS_UNVERIFIED_FILES'
        if row['storage_key']:
            allowed[row['storage_key']]=(row['stored_sha'],row['stored_bytes'],row['source_sha'],row['source_bytes'],row['encoding'])
        allowed[row['temp_key']]=(row['source_sha'],row['source_bytes'],row['source_sha'],row['source_bytes'],'raw')
    expected={snapshot.name:(manifest['sha256'],snapshot.stat().st_size)}
    sidecar=snapshot.with_suffix('.manifest.json')
    expected[sidecar.name]=hash_file(sidecar)
    storage_info=manifest.get('storage',{})
    directory=storage_info.get('directory',snapshot.with_suffix('.files').name)
    if directory!=snapshot.with_suffix('.files').name:return 'BACKUP_INTEGRITY_UNVERIFIED'
    for file in storage_info.get('files',[]):
        if (file['sha256'],file['bytes'],file['source_sha'],file['source_bytes'],file['encoding'])!=allowed.get(file['key']):return 'BACKUP_CONTAINS_UNVERIFIED_FILES'
        name=directory+'/'+file['key']
        if name in expected:return 'BACKUP_INTEGRITY_UNVERIFIED'
        expected[name]=(file['sha256'],file['bytes'])
    try:
        with zipfile.ZipFile(snapshot.with_suffix('.zip')) as archive:
            members=archive.infolist()
            if len(members)!=len(expected) or {m.filename for m in members}!=set(expected):return 'BACKUP_INTEGRITY_UNVERIFIED'
            for member in members:
                digest,size=expected[member.filename]
                if member.flag_bits&1 or member.file_size!=size:return 'BACKUP_INTEGRITY_UNVERIFIED'
                h=hashlib.sha256();actual=0
                with archive.open(member) as handle:
                    for block in iter(lambda:handle.read(65536),b''):
                        actual+=len(block)
                        if actual>size:return 'BACKUP_INTEGRITY_UNVERIFIED'
                        h.update(block)
                if actual!=size or h.hexdigest()!=digest:return 'BACKUP_INTEGRITY_UNVERIFIED'
        # Snapshot proof and the current persisted profile must both agree. Liveness is separate.
        if any(not (storage.evidence_ready(row) if storage.content_only else storage.scan_is_current(row)) for row in rows):return 'BACKUP_CONTAINS_UNVERIFIED_FILES'
        return None
    except (OSError,ValueError,zipfile.BadZipFile,RuntimeError):return 'BACKUP_INTEGRITY_UNVERIFIED'


def download_block_reason(snapshot,storage):
    """Backups retain quarantine for recovery; HTTP must not release those bytes."""
    snapshot=Path(snapshot)
    manifest=json.loads(snapshot.with_suffix('.manifest.json').read_text('utf-8'))
    if hash_file(snapshot)[0]!=manifest['sha256']:return 'BACKUP_INTEGRITY_UNVERIFIED'
    c=sqlite3.connect(snapshot.resolve().as_uri()+'?mode=ro',uri=True)
    c.row_factory=sqlite3.Row
    try:
        tables={r[0] for r in c.execute("SELECT name FROM sqlite_master WHERE type='table'")}
        if 'file_contents' in tables and c.execute('SELECT COUNT(*) FROM file_contents').fetchone()[0]:
            if not storage.content_only:return 'LEGACY_FILE_CONTENT_UNVERIFIED'
            for original in c.execute('SELECT sha256,size_bytes FROM file_contents'):
                versions=c.execute('SELECT * FROM storage_attachments WHERE source_sha=? AND source_bytes=?',tuple(original)).fetchall()
                if not any(storage.evidence_ready(v,c) for v in versions):return 'LEGACY_FILE_CONTENT_UNVERIFIED'
        if 'auth_users' in tables and 'registry_imports' in tables and c.execute('SELECT COUNT(*) FROM registry_imports WHERE length(content)>0').fetchone()[0]:return 'IMPORT_SOURCE_BYTES_REQUIRE_SEPARATE_VERIFICATION'
        files=manifest.get('storage',{}).get('files',[])
        from .scan_verdict import AttestedScanner
        if storage.content_only or isinstance(storage.scanner,AttestedScanner):
            if 'storage_attachments' not in tables:return 'BACKUP_CONTAINS_UNVERIFIED_FILES'
            return verified_defender_bundle(snapshot,manifest,storage,c)
        if not files:return None
        if not storage.scanner.available:return 'MALWARE_SCANNER_UNAVAILABLE'
        if storage.scanner.tag!='clamav-local-v1':return 'MALWARE_SCANNER_UNAVAILABLE'
        if 'storage_attachments' not in tables or c.execute("SELECT COUNT(*) FROM storage_attachments WHERE safety<>'CLEAN' OR status NOT IN ('READY','PRESERVED','NO_BENEFIT') OR scan_tag IS NULL OR scan_tag<>'clamav-local-v1'").fetchone()[0]:
            return 'BACKUP_CONTAINS_UNVERIFIED_FILES'
        scan=storage._scan(snapshot.with_suffix('.zip'))
        if scan['safety']!='CLEAN':return scan['reason']
        return None
    finally:c.close()

def quarantined_staging(connection, tenant):
    """Metadata for rejected staged PDFs eligible to be left on the backup host."""
    rows = connection.execute("""
        SELECT a.version_id, u.temp_key AS key, a.source_sha AS sha256,
               a.source_bytes AS bytes, a.reason
        FROM storage_attachments a
        JOIN storage_uploads u ON u.id=a.upload_id AND u.version_id=a.version_id
        JOIN storage_jobs j ON j.version_id=a.version_id
        WHERE a.tenant=? AND a.blob_id IS NULL AND a.safety='UNVERIFIED'
          AND a.status='QUARANTINE' AND j.state='FAILED'
          AND a.reason IN ('PDF_OBJECT_LIMIT','PdfReadError') AND j.last_error=a.reason
          AND u.source_sha=a.source_sha AND u.source_bytes=a.source_bytes
          AND substr(u.temp_key,1,8)='staging/'
          AND NOT EXISTS (SELECT 1 FROM storage_attachments other
                          WHERE other.upload_id=a.upload_id AND other.version_id<>a.version_id)
        ORDER BY a.version_id
    """, (tenant,))
    return [dict(row) for row in rows]


def checked_backup_exclusions(connection, info, tenant):
    if 'excluded_files' not in info:
        return []
    exclusions = info['excluded_files']
    if not tenant or info.get('tenant') != tenant or not _table_exists(connection, 'storage_attachments'):
        raise ValueError('BACKUP_INVALID_EXCLUSIONS')
    if exclusions != quarantined_staging(connection, tenant):
        raise ValueError('BACKUP_INVALID_EXCLUSIONS')
    excluded_keys = {item['key'] for item in exclusions}
    excluded_hashes = {item['sha256'] for item in exclusions}
    if any(item['key'] in excluded_keys or item['source_sha'] in excluded_hashes
           for item in info['files']):
        raise ValueError('BACKUP_EXCLUDED_PAYLOAD_PRESENT')
    return exclusions


def backup_database(db_path, backup_dir, actor='SIM-QUAN-TRI', *, recovery=False):
    folder=Path(backup_dir).resolve();folder.mkdir(parents=True,exist_ok=True)
    suffix = '-recovery.sqlite3' if recovery else '.sqlite3'
    target=folder/('pilot-'+now().replace(':','').replace('+','_')+'-'+uuid.uuid4().hex[:6]+suffix)
    outputs=[target,target.with_suffix('.manifest.json'),target.with_suffix('.zip'),target.with_suffix('.zip.partial'),target.with_suffix('.files'),Path(str(target)+'-wal'),Path(str(target)+'-shm')]
    if any(p.exists() for p in outputs):raise FileExistsError('Backup destination already exists')
    try:return _backup_database(db_path,folder,actor,target,recovery=recovery)
    except BaseException:
        for p in outputs:
            if p.parent!=folder:raise ValueError('Unsafe partial backup cleanup')
            if p.is_dir():shutil.rmtree(p)
            else:p.unlink(missing_ok=True)
        raise


def _backup_database(db_path,folder,actor,target,*,recovery=False):
    from .backup_admission import BackupAdmission
    admission=BackupAdmission(db_path)
    try:return _admitted_backup(db_path,folder,actor,target,admission,recovery=recovery)
    finally:admission.release()


def _remaining_backup_space(snapshot,folder,allocated,*,recovery=False):
    # The snapshot/payload already consume disk. Keep the original conservative
    # working estimate, but reserve only what remains plus the safety margin.
    space=backup_space_status(snapshot,folder,recovery=recovery)
    required=max(RESERVE_BYTES,space['required_free_bytes']-allocated)
    if space['free_bytes']<required:
        from .service import Error
        raise Error('BACKUP_LOW_DISK_SPACE',503)
    return space


def _stream_exact(source,destination,expected_bytes):
    if type(expected_bytes) is not int or expected_bytes<0:
        raise ValueError('BACKUP_INVALID_PAYLOAD_SIZE')
    digest=hashlib.sha256();remaining=expected_bytes
    while True:
        block=source.read(min(64*1024,remaining+1))
        if not block:break
        if len(block)>remaining:raise ValueError('BACKUP_PAYLOAD_SIZE_MISMATCH')
        if destination is not None:destination.write(block)
        digest.update(block);remaining-=len(block)
    if remaining:raise ValueError('BACKUP_PAYLOAD_SIZE_MISMATCH')
    return digest.hexdigest(),expected_bytes


def _copy_exact(source,destination,expected_bytes,encoding='raw'):
    import gzip
    opener=gzip.open if encoding=='gzip' else open
    with opener(source,'rb') as src,destination.open('xb') as dst:
        return _stream_exact(src,dst,expected_bytes)


def _archive_exact(archive,source,name,expected_bytes,expected_sha,compression):
    info=zipfile.ZipInfo.from_file(source,arcname=name)
    info.compress_type=compression
    with source.open('rb') as src,archive.open(info,'w',force_zip64=True) as dst:
        digest,size=_stream_exact(src,dst,expected_bytes)
        if digest!=expected_sha:raise ValueError('BACKUP_PAYLOAD_HASH_MISMATCH')


def _admitted_backup(db_path,folder,actor,target,admission,*,recovery=False):
    name=target.name
    deadline=time.monotonic()+_SQLITE_BACKUP_SECONDS
    real=_backup_audit(db_path,actor,name,deadline,folder,admission,recovery=recovery)
    storage_info=None
    def progress(*_):
        if time.monotonic()>deadline:raise TimeoutError('SQLite backup deadline exceeded; no completed bundle')
    with connect(db_path) as source:
        source.execute('PRAGMA busy_timeout=250')
        # Pin only the estimate, not the whole copy: a long-lived read lock would
        # block ordinary writer commits in the default DELETE journal mode.
        source.execute('BEGIN')
        source.execute('SELECT name FROM sqlite_master LIMIT 1').fetchone()
        space=_remaining_backup_space(source,folder,0,recovery=recovery)
        initial_pages=source.execute('PRAGMA page_count').fetchone()[0]
        admitted_page_size=source.execute('PRAGMA page_size').fetchone()[0]
        # Spend only measured spare capacity, preserving three copies per new
        # page, the existing payload allowance, and the full safety reserve.
        spare_pages=(space['free_bytes']-space['required_free_bytes'])//(3*admitted_page_size)
        admitted_pages=min(4294967294,initial_pages+spare_pages)
        source.rollback()
        with connect(target) as dest:
            # The SQLite pager enforces this before allocating excess pages,
            # including growth/restarts between backup steps. A callback after
            # writing alone cannot provide that bound.
            dest.execute('PRAGMA page_size='+str(admitted_page_size))
            # Destination-only WAL pins its page size: backup refuses a changed
            # source page size rather than silently expanding the byte budget.
            # WAL plus checkpoint needs at most two DB copies (and page headers),
            # covered by the existing three-copy estimate and safety reserve.
            if dest.execute('PRAGMA journal_mode=WAL').fetchone()[0]!='wal':
                raise ValueError('BACKUP_SNAPSHOT_FINALIZE_FAILED')
            actual_limit=dest.execute('PRAGMA max_page_count='+str(admitted_pages)).fetchone()[0]
            # Older/build-specific SQLite limits may clamp down, never up past
            # our byte budget or below the already admitted database size.
            if not initial_pages<=actual_limit<=admitted_pages:
                raise ValueError('BACKUP_SNAPSHOT_CAPACITY_CHANGED')
            try:source.backup(dest,pages=128,sleep=.01,progress=progress)
            except sqlite3.OperationalError as error:
                if getattr(error,'sqlite_errorcode',0)&255 in (sqlite3.SQLITE_FULL,sqlite3.SQLITE_READONLY):
                    from .service import Error
                    raise Error('BACKUP_SNAPSHOT_CAPACITY_CHANGED',503) from error
                raise
            checkpoint=dest.execute('PRAGMA wal_checkpoint(TRUNCATE)').fetchone()
            if tuple(checkpoint)!=(0,0,0) or dest.execute('PRAGMA journal_mode=DELETE').fetchone()[0]!='delete':
                raise ValueError('BACKUP_SNAPSHOT_FINALIZE_FAILED')
    # Enumerate the completed snapshot. Canonical originals are immutable and retained forever.
    with connect(target) as snapshot:
        snapshot_bytes=target.stat().st_size
        _remaining_backup_space(snapshot,folder,snapshot_bytes,recovery=recovery)
        if _table_exists(snapshot,'storage_meta'):
            tenant=snapshot.execute("SELECT value FROM storage_meta WHERE key='tenant'").fetchone()[0]
            storage=Storage(db_path,StorageConfig(tenant=tenant),read_only=True)
            exclusions = quarantined_staging(snapshot, tenant) if recovery else []
            excluded_keys = {item['key'] for item in exclusions}
            files=[]
            payload_dir=target.with_suffix('.files');payload_dir.mkdir(exist_ok=False)
            for b in snapshot.execute('SELECT * FROM storage_blobs ORDER BY storage_key'):
                key=b['storage_key'];source_file=storage.path(key);dest_file=payload_dir/key;dest_file.parent.mkdir(parents=True,exist_ok=True)
                digest,size=_copy_exact(source_file,dest_file,b['stored_bytes'])
                if (digest,size)!=(b['stored_sha'],b['stored_bytes']):raise ValueError('Canonical stored file differs from snapshot hash')
                storage._verify_encoded(dest_file,b['encoding'],b['source_sha'],b['source_bytes'])
                files.append({'key':key,'sha256':digest,'bytes':size,'encoding':b['encoding'],'source_sha':b['source_sha'],'source_bytes':b['source_bytes']})
            for u in snapshot.execute('SELECT u.* FROM storage_uploads u JOIN storage_attachments a ON a.upload_id=u.id JOIN storage_jobs j ON j.version_id=a.version_id WHERE a.blob_id IS NULL ORDER BY u.temp_key'):
                if u['temp_key'] in excluded_keys:
                    continue
                key=u['temp_key'];source_file=storage.path(key);dest_file=payload_dir/key;dest_file.parent.mkdir(parents=True,exist_ok=True)
                try:digest,size=_copy_exact(source_file,dest_file,u['source_bytes'])
                except FileNotFoundError:
                    # Publication may remove staging after the snapshot; recover exactly its bytes, never its verdict.
                    with connect(db_path) as live:
                        b=live.execute('SELECT b.* FROM storage_attachments a JOIN storage_blobs b ON b.id=a.blob_id WHERE a.upload_id=? AND b.source_sha=? AND b.source_bytes=?',(u['id'],u['source_sha'],u['source_bytes'])).fetchone()
                    if not b:raise ValueError('Missing retained/quarantined source; backup incomplete')
                    original=storage.path(b['storage_key'])
                    with original.open('rb') as src:
                        if _stream_exact(src,None,b['stored_bytes'])!=(b['stored_sha'],b['stored_bytes']):raise ValueError('Published source corrupt during backup')
                    digest,size=_copy_exact(original,dest_file,u['source_bytes'],b['encoding'])
                if (digest,size)!=(u['source_sha'],u['source_bytes']):raise ValueError('Staging backup corrupt')
                files.append({'key':key,'sha256':digest,'bytes':size,'encoding':'raw','source_sha':u['source_sha'],'source_bytes':u['source_bytes']})
            storage_info={'schema':1,'tenant':tenant,'directory':payload_dir.name,'files':files,
                          'cache':'REBUILD_ON_RESTORE','legacy_conversion':'OFF','original_retention':'FOREVER'}
            if recovery:
                storage_info['excluded_files'] = exclusions
                checked_backup_exclusions(snapshot, storage_info, tenant)
    with connect(target) as dest:
        if dest.execute('PRAGMA integrity_check').fetchone()[0]!='ok':raise ValueError('Sao lưu không toàn vẹn')
        if dest.execute('PRAGMA foreign_key_check').fetchall():raise ValueError('Sao lưu lỗi liên kết')
        verification=verify_audit(dest)
        tables=[r[0] for r in dest.execute("SELECT name FROM sqlite_master WHERE type='table' AND name NOT LIKE 'sqlite_%' ORDER BY name")]
        counts={t:dest.execute('SELECT COUNT(*) FROM "'+t+'"').fetchone()[0] for t in tables}
        version=dest.execute('PRAGMA user_version').fetchone()[0] or 1
    manifest={'file':name,'sha256':hash_file(target)[0],'created_at':now(),'counts':counts,'audit':verification,'schema_version':version,'scope':'OPERATIONAL' if real else 'LOCAL_MO_PHONG'}
    if storage_info:manifest['storage']=storage_info
    manifest['bundle']=target.with_suffix('.zip').name
    manifest_bytes=js(manifest).encode('utf-8')
    target.with_suffix('.manifest.json').write_bytes(manifest_bytes)
    with connect(target) as snapshot:
        allocated=snapshot_bytes+sum(f['bytes'] for f in (storage_info or {}).get('files',[]))
        _remaining_backup_space(snapshot,folder,allocated,recovery=recovery)
    partial=target.with_suffix('.zip.partial')
    with zipfile.ZipFile(partial,'x',zipfile.ZIP_DEFLATED) as archive:
        _archive_exact(archive,target,target.name,snapshot_bytes,manifest['sha256'],zipfile.ZIP_DEFLATED)
        sidecar=target.with_suffix('.manifest.json')
        _archive_exact(archive,sidecar,sidecar.name,len(manifest_bytes),hashlib.sha256(manifest_bytes).hexdigest(),zipfile.ZIP_DEFLATED)
        if storage_info:
            for f in storage_info['files']:_archive_exact(archive,target.with_suffix('.files')/f['key'],storage_info['directory']+'/'+f['key'],f['bytes'],f['sha256'],zipfile.ZIP_STORED)
    with partial.open('ab') as handle:handle.flush();os.fsync(handle.fileno())
    os.replace(partial,target.with_suffix('.zip'))
    return manifest

def restore_database(backup_path, target_path, current_db=None):
    source_path=Path(backup_path).resolve()
    target=Path(target_path).resolve()
    if target.exists():raise ValueError('Khôi phục chỉ vào đường dẫn mới, không ghi đè dữ liệu hiện có')
    manifest=json.loads(source_path.with_suffix('.manifest.json').read_text(encoding='utf-8'))
    if hash_file(source_path)[0]!=manifest['sha256']:
        raise ValueError('Hash sao lưu không khớp manifest')
    info=manifest.get('storage');storage_target=target.with_suffix('.attachments')
    recovery = bool(info and 'excluded_files' in info)
    if recovery != source_path.name.endswith('-recovery.sqlite3'):
        raise ValueError('BACKUP_INVALID_EXCLUSIONS')
    if info and storage_target.exists():raise ValueError('Storage restore requires a new destination too')
    prepared=[]
    if info:
        payload_dir=(source_path.parent/info['directory']).resolve()
        if payload_dir.parent!=source_path.parent:raise ValueError('Unsafe backup directory')
        for f in info['files']:
            key=f['key']
            if not isinstance(key,str) or not __import__('re').fullmatch(r'(objects|staging)/[A-Za-z0-9_./-]+',key) or '..' in key.split('/'):raise ValueError('Unsafe backup key')
            file=(payload_dir/key).resolve()
            if not file.is_relative_to(payload_dir) or hash_file(file)!=(f['sha256'],f['bytes']):raise ValueError('Missing/corrupt attachment backup')
            prepared.append((file,key))
    temp=target.with_name(target.name+'.restoring-'+uuid.uuid4().hex)
    temp_storage=temp.with_name(temp.name+'.attachments')
    exclusions = []
    expected_missing = set()
    with connect(source_path) as source:
        if source.execute('PRAGMA integrity_check').fetchone()[0]!='ok':raise ValueError('Sao lưu hỏng')
        if source.execute('PRAGMA foreign_key_check').fetchall():raise ValueError('Sao lưu lỗi liên kết')
        verify_audit(source)
        if recovery:
            tenant = source.execute("SELECT value FROM storage_meta WHERE key='tenant'").fetchone()
            if tenant is None or info['tenant'] != tenant[0]:
                raise ValueError('BACKUP_INVALID_EXCLUSIONS')
            exclusions = checked_backup_exclusions(source, info, tenant[0])
            for item in exclusions:
                upload_id = source.execute('SELECT upload_id FROM storage_attachments WHERE version_id=?',
                                           (item['version_id'],)).fetchone()[0]
                expected_missing.add('staging:' + upload_id)
        target.parent.mkdir(parents=True,exist_ok=True)
        with connect(temp) as dest:
            source.backup(dest)
    # Restore may never resurrect a currently revoked simulated role.
    with connect(temp) as dest:
        revoked=[]
        if dest.execute("SELECT 1 FROM sqlite_master WHERE name='certification_records'").fetchone() and not current_db:
            raise ValueError('Phục hồi bản tích hợp cần DB quyền hiện tại; không khôi phục quyền từ bản sao cũ')
        if current_db:
            with connect(current_db) as current:
                revoked=[r[0] for r in current.execute('SELECT id FROM actors WHERE active=0')]
                # Current scope/authority wins over stale backup, including reassignment.
                for actor in current.execute('SELECT id,site,role,authority_ref,active FROM actors'):
                    dest.execute('UPDATE actors SET site=?,role=?,authority_ref=?,active=? WHERE id=?',(actor['site'],actor['role'],actor['authority_ref'],actor['active'],actor['id']))
                from .department import enabled as department_enabled
                if department_enabled(dest):
                    if dest.execute("SELECT 1 FROM sqlite_master WHERE name='auth_grant_details'").fetchone():dest.execute('DELETE FROM auth_grant_details')
                    dest.execute('DELETE FROM department_grants')
                    if department_enabled(current):
                        for grant in current.execute('SELECT * FROM department_grants'):
                            if dest.execute('SELECT 1 FROM actors WHERE id=?',(grant['actor_id'],)).fetchone():dest.execute('INSERT INTO department_grants VALUES(?,?,?,?,?,?,?)',tuple(grant))
                if dest.execute("SELECT 1 FROM sqlite_master WHERE name='repair_actor_roles'").fetchone():
                    dest.execute('DELETE FROM repair_actor_roles')
                    if current.execute("SELECT 1 FROM sqlite_master WHERE name='repair_actor_roles'").fetchone():
                        for role in current.execute('SELECT * FROM repair_actor_roles'):
                            if dest.execute('SELECT 1 FROM actors WHERE id=?',(role['actor_id'],)).fetchone():dest.execute('INSERT INTO repair_actor_roles VALUES(?,?)',tuple(role))
                if dest.execute("SELECT 1 FROM sqlite_master WHERE name='actor_identities'").fetchone():
                    dest.execute('DELETE FROM actor_identities')
                    if current.execute("SELECT 1 FROM sqlite_master WHERE name='actor_identities'").fetchone():
                        for identity in current.execute('SELECT * FROM actor_identities'):
                            if dest.execute('SELECT 1 FROM actors WHERE id=?',(identity['actor_id'],)).fetchone():dest.execute('INSERT INTO actor_identities VALUES(?,?,?)',tuple(identity))
                _restore_scan_context(dest,current)
            dest.executemany('UPDATE actors SET active=0 WHERE id=?',[(r,) for r in revoked])
        from .auth import operational
        if operational(dest):
            if not current_db:raise ValueError('Operational restore requires the current authorization database')
            with connect(current_db) as current:
                if not operational(current):raise ValueError('Operational/test restore contexts cannot be mixed')
                current.execute('BEGIN');verify_audit(current)
                _restore_scan_context(dest,current)
                # Security state comes from NOW, never from an old backup.
                dest.execute('DELETE FROM auth_sessions');dest.execute('DELETE FROM auth_attempts')
                from .anonymous_challenge import invalidate
                invalidate(dest)
                dest.execute('DELETE FROM auth_grant_details')
                dest.execute('DELETE FROM department_grants')
                account_issues=restore_current_accounts(dest,current)
                for grant in current.execute('SELECT * FROM department_grants'):
                    dest.execute('INSERT INTO department_grants VALUES(?,?,?,?,?,?,?)',tuple(grant))
                for detail in current.execute('SELECT * FROM auth_grant_details'):
                    dest.execute('INSERT INTO auth_grant_details VALUES(?,?,?,?)',tuple(detail))
                from .owner import restore_owner_binding
                restore_owner_binding(dest,current)
                # Insert identities after all current users/actors, including people
                # created after the snapshot. Never revive an old identity mapping.
                dest.execute('DELETE FROM actor_identities')
                identity_issues=restore_identity_dependencies(dest,current,info,current_db)
                # Clinical policy withdrawal/revision is current authority state too.
                # Absence now must remove an old approval, not restore it implicitly.
                from .operational import KEYS
                policy_keys=sorted(KEYS|{'draft:'+key for key in KEYS}|{'basic_record_accounts'})
                for key in policy_keys:
                    dest.execute('DELETE FROM registry_meta WHERE key=?',(key,))
                    row=current.execute('SELECT value FROM registry_meta WHERE key=?',(key,)).fetchone()
                    if row:dest.execute('INSERT INTO registry_meta VALUES(?,?)',(key,row[0]))
                from .auth import reconciliation_issues
                policy_issues=dict(reconciliation_issues(current,'policies'))
                for key in KEYS:
                    row=current.execute('SELECT value FROM registry_meta WHERE key=?',(key,)).fetchone()
                    value=json.loads(row[0]) if row else {}
                    if value.get('approved'):
                        ref={'document_id':value.get('source_document_id'),'version_id':value.get('source_version_id')}
                        reason=restored_source_reason(dest,current,ref,info,current_db)
                        if reason:policy_issues[key]=reason
                reconciliation={'identities':identity_issues,'policies':policy_issues,'accounts':account_issues}
                dest.execute("INSERT OR REPLACE INTO registry_meta VALUES('restore_reconciliation',?)",(js(reconciliation),))
            restore_actor='SYSTEM_OFFLINE_RESTORE'
            # An old snapshot cannot enable a new path or revive withdrawn software activation.
            dest.execute("DELETE FROM registry_meta WHERE key='inspection_operational_activation'")
        else:restore_actor='SIM-QUAN-TRI'
        restore_record = {'source_sha256':manifest['sha256'],'revoked_preserved':revoked,
                          'current_policies_preserved':operational(dest),
                          'requires_reconciliation':reconciliation if operational(dest) else {}}
        if recovery:
            restore_record['excluded_version_ids'] = [item['version_id'] for item in exclusions]
        audit(dest,restore_actor,'KHOI_PHUC',target.name,None,restore_record)
        verify_audit(dest)
        if dest.execute('PRAGMA foreign_key_check').fetchall():raise ValueError('Restored database has invalid dependencies')
        if info:
            dest.execute('DELETE FROM storage_cache_reads');dest.execute('DELETE FROM storage_cache')
            dest.execute('DELETE FROM storage_scratch')
            dest.execute("UPDATE storage_jobs SET state='QUEUED',lease_owner=NULL,lease_until=0 WHERE state='RUNNING'")
            # Unbound incoming bodies are not attachments; DB reservations have no released content.
            dest.execute('DELETE FROM storage_uploads WHERE version_id IS NULL')
    storage_reserved=False;prepared_identity=temp.stat()
    try:
        if info:
            storage_target.mkdir(mode=0o700,exist_ok=False);storage_reserved=True
            for file,key in prepared:
                p=storage_target/key;p.parent.mkdir(parents=True,exist_ok=True);shutil.copyfile(file,p)
            storage=Storage(temp,StorageConfig(tenant=info['tenant']),root=storage_target)
            check=storage.inventory()
            if set(check['missing']) != expected_missing or check['corrupt'] or recovery and check['orphans']:
                raise ValueError('Restored bytes did not verify')
        if target.exists():raise ValueError('Restore destination appeared; refusing overwrite')
        # POSIX rename replaces a competing file; link publishes exclusively.
        if os.name=='nt':os.rename(temp,target)
        else:os.link(temp,target)
    except BaseException as error:
        try:
            actual=target.lstat()
            published=(actual.st_dev,actual.st_ino)==(prepared_identity.st_dev,prepared_identity.st_ino)
        except FileNotFoundError:published=False
        # Retain only our reserved payload under its unique staging name.
        if storage_reserved and not published:storage_target.rename(temp_storage)
        if isinstance(error,FileExistsError):raise ValueError('Restore destination appeared; refusing overwrite') from error
        raise
    if os.name!='nt':temp.unlink()
    report = {'path':str(target),'counts':manifest['counts'],'revoked_preserved':revoked,'storage_files_verified':len(prepared),'cache':'REBUILD'}
    if recovery:
        report['excluded_files'] = exclusions
    return report
