"""Offline exercise with two disposable hosts. Use only data generated here."""
import hashlib
import io
import json
from pathlib import Path
import shutil
import sys
import tempfile
import zipfile

from cmms.auth import Auth
from cmms.backup import backup_database, restore_database
from cmms.db import connect, audit, verify_audit
from cmms.storage import Storage, StorageConfig
from demo.seed import seed, body, IDS

DATA = b"Community synthetic attachment only.\n"
BASE = "CMMS_OP_FIXTURE_CONTRACTS_"

def digest(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()

def check(value, message):
    if not value:
        raise ValueError(message)

def snapshot(dest):
    dest.mkdir(exist_ok=False)
    with tempfile.TemporaryDirectory(prefix=BASE) as folder:
        root = Path(folder)
        f = seed(root)
        db, user = f['db'], f['admin']
        d = f['registry'].detail(user, f['device_id'])
        upload = body(file_name='sample.txt', title='QA', metadata={'source_ref':'Synthetic QA'},
                      devices=[dict(device_id=f['device_id'],expected_revision=d['revision'])])
        f['registry'].upload_stream(user, upload, io.BytesIO(DATA), len(DATA))
        with connect(db) as c:
            Auth(db).issue(c, user, 1)
        b = backup_database(db, root/'exports', user)
        check(len(b['storage']['files']) == 1, "Missing synthetic attachment")
        shutil.copyfile(root/'exports'/b['bundle'], dest/'snapshot.zip')
        # The rights checkpoint must reflect the last change, including revocations.
        with connect(db) as c:
            who = IDS['reporter']
            c.execute('UPDATE auth_users SET active=0,revision=revision+1 WHERE actor_id=?',(who,))
            c.execute('UPDATE actors SET active=0 WHERE id=?',(who,))
            c.execute('UPDATE department_grants SET revoked=1 WHERE actor_id=?',(who,))
            audit(c,user,'QA_REVOKE',who,None,{'active':False})
            verify_audit(c)
        with connect(db) as c, connect(dest/'latest.sqlite3') as mirror:
            c.backup(mirror)
        print("snapshot and final rights checkpoint ready")
    check(not root.exists(), "Disposable source still present")
    print("source_removed=true")
    for name in ('snapshot.zip','latest.sqlite3'):
        print(name, digest(dest/name))

def restore(source, zip_sha, rights_sha):
    # Both fingerprints must come from an independent trusted record.
    check(digest(source/'snapshot.zip') == zip_sha, "Wrong snapshot hash")
    check(digest(source/'latest.sqlite3') == rights_sha, "Wrong checkpoint hash")
    with tempfile.TemporaryDirectory(prefix=BASE) as folder:
        root = Path(folder)
        with zipfile.ZipFile(source/'snapshot.zip') as z:
            check(not z.testzip(), "Damaged archive")
            for item in z.infolist():
                path = (root/item.filename).resolve()
                check(path.is_relative_to(root) and item.file_size < 64*1024**2, "Unexpected archive")
            z.extractall(root)
        saved, = root.glob('*.sqlite3')
        new = root/'restored.sqlite3'
        rights = root/'authority.sqlite3'
        shutil.copyfile(source/'latest.sqlite3',rights)
        with connect(saved) as c:
            check(c.execute('SELECT active FROM auth_users WHERE actor_id=?',(IDS['reporter'],)).fetchone()[0] == 1,'Invalid baseline')
        with connect(rights) as c:
            check(verify_audit(c),'Broken rights checkpoint')
        try:
            restore_database(saved, root/'forbidden.sqlite3')
        except ValueError as exc:
            check('quyền' in str(exc) or 'authorization' in str(exc), "Wrong reason for refusal")
        else:
            raise AssertionError('Accepted stale privileges')
        check(not (root/'forbidden.sqlite3').exists(), "Published without a rights checkpoint")
        restore_database(saved, new, current_db=rights)
        with connect(new) as c:
            check(c.execute('PRAGMA integrity_check').fetchone()[0]=='ok','Database damage')
            check(not c.execute('PRAGMA foreign_key_check').fetchall(),'Missing relationship')
            check(verify_audit(c),'Audit chain mismatch')
            count = lambda table: c.execute('SELECT COUNT(*) FROM '+table).fetchone()[0]
            check(count('registry_devices') == 101 and count('requests') >= 8,'Lost records')
            check(count('auth_sessions') == 0,'Revived sessions')
            who = (IDS['reporter'],)
            check(c.execute('SELECT active FROM auth_users WHERE actor_id=?',who).fetchone()[0] == 0,'Revived account')
            check(c.execute('SELECT revoked FROM department_grants WHERE actor_id=?',who).fetchone()[0] == 1,'Revived rights')
            check(count('storage_attachments') == 1,'Wrong attachment count')
            check(count('storage_jobs') >= 1,'Missing recheck job')
            print(json.dumps({'devices':count('registry_devices'),'requests':count('requests'),
                              'sessions':0,'revoked':True,'audit':True,'fk_errors':0}))
        inv = Storage(new, StorageConfig(tenant='clean-candidate')).inventory()
        check(not any(inv[k] for k in ('missing','orphans','corrupt')),'File verification failed')
        blobs = list((new.with_suffix('.attachments')/'staging').rglob('*'))
        check(any(p.is_file() and p.read_bytes()==DATA for p in blobs),'Attachment bytes not restored')
        print("attachment_verified=true stale_authorization_refused=true")

if __name__ == '__main__':
    phase, directory, *args = sys.argv[1:]
    if phase == 'prepare':
        snapshot(Path(directory))
    elif phase == 'restore':
        restore(Path(directory), *args)
    else:
        raise SystemExit('Expected prepare or restore')
