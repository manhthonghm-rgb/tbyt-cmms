"""Opt-in daily snapshots and a read-only, narrowly scoped machine export surface.

No credential generation/enrollment. Config is an operator-owned file outside
snapshots; every use reloads it. Retention is forever, including interrupted work.
"""
import base64
from contextlib import contextmanager
from datetime import date, datetime, time as day_time, timedelta, timezone
import hashlib
import hmac
import json
import math
import os
from pathlib import Path
import re
import shutil
import stat
import tempfile
import threading
import time

from .auth import has_global_permission
from .backup import _backup_database, backup_space_status, RESERVE_BYTES
from .backup_export import MAX_BUNDLE, MAX_OBJECTS, export_is_current, verify_scheduled
from .db import audit, connect
from .service import Error

# Vietnam uses UTC+07 without DST. Avoid tzdata dependency on Windows.
ZONE = timezone(timedelta(hours=7), 'Asia/Ho_Chi_Minh')
NAME = re.compile(r'pilot-scheduled-(\d{4}-\d{2}-\d{2})(-recovery)?\.zip\Z')
HEX = re.compile(r'[0-9a-f]{64}\Z')
ATTEMPTS = 3
RETRY_SECONDS = 15 * 60
STATE_LIMIT = 8 * 1024 * 1024


def valid_date(value):
    if not isinstance(value, str) or not re.fullmatch(r'\d{4}-\d{2}-\d{2}', value):
        raise ValueError('AUTOMATION_INVALID_DATE')
    return date.fromisoformat(value)


def private_path(path, directory=False):
    path = Path(path)
    info = path.lstat()
    kind = stat.S_ISDIR if directory else stat.S_ISREG
    if (not path.is_absolute() or path.resolve() != path or not kind(info.st_mode)
            or os.name != 'posix' or info.st_uid != os.getuid() or info.st_mode & 0o077
            or not directory and info.st_nlink != 1):
        raise ValueError('AUTOMATION_UNSAFE_PRIVATE_PATH')
    return info


def pairs_unique(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise ValueError('AUTOMATION_DUPLICATE_JSON_KEY')
        result[key] = value
    return result


def read_private(path, limit):
    private_path(path.parent, directory=True)
    expected = private_path(path)
    with os.fdopen(os.open(path, os.O_RDONLY | os.O_NOFOLLOW), 'rb') as handle:
        actual = os.fstat(handle.fileno())
        if (expected.st_dev, expected.st_ino) != (actual.st_dev, actual.st_ino):
            raise ValueError('AUTOMATION_PATH_CHANGED')
        data = handle.read(limit + 1)
    if len(data) > limit:
        raise ValueError('AUTOMATION_FILE_LIMIT')
    return data


def write_private(path, value):
    private_path(path.parent, directory=True)
    if path.exists() or path.is_symlink():
        private_path(path)
    raw = json.dumps(value, ensure_ascii=True, allow_nan=False, separators=(',', ':')).encode()
    if len(raw) > STATE_LIMIT:
        raise ValueError('AUTOMATION_STATE_LIMIT')
    fd, temporary = tempfile.mkstemp(prefix='.state-', dir=path.parent)
    try:
        with os.fdopen(fd, 'wb') as handle:
            handle.write(raw); handle.flush(); os.fsync(handle.fileno())
        os.replace(temporary, path)
        directory = os.open(path.parent, os.O_RDONLY | os.O_DIRECTORY)
        try: os.fsync(directory)
        finally: os.close(directory)
    finally:
        if os.path.exists(temporary): os.unlink(temporary)


class BackupOperationLock:
    """One manual/scheduled/download operation per database, including processes."""
    def __init__(self, path):
        self.path = Path(path)
        self.thread = threading.Lock()
        self.fd = None

    def acquire(self, blocking=False):
        if not self.thread.acquire(blocking=blocking):
            return False
        try:
            self.path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
            parent = self.path.parent.lstat()
            if self.path.parent.resolve() != self.path.parent or not stat.S_ISDIR(parent.st_mode):
                raise ValueError('AUTOMATION_UNSAFE_BACKUP_DIRECTORY')
            if os.name == 'posix':
                import fcntl
                if parent.st_uid != os.getuid() or parent.st_mode & 0o022:
                    raise ValueError('AUTOMATION_UNSAFE_BACKUP_DIRECTORY')
                fd = os.open(self.path, os.O_RDWR | os.O_CREAT | os.O_NOFOLLOW, 0o600)
                try:
                    info = os.fstat(fd)
                    if not stat.S_ISREG(info.st_mode) or info.st_uid != os.getuid() or info.st_mode & 0o077 or info.st_nlink != 1:
                        raise ValueError('AUTOMATION_UNSAFE_LOCK')
                    fcntl.flock(fd, fcntl.LOCK_EX | (0 if blocking else fcntl.LOCK_NB))
                except BlockingIOError:
                    os.close(fd); self.thread.release(); return False
                except BaseException:
                    os.close(fd); raise
                self.fd = fd
            return True
        except BaseException:
            self.thread.release(); raise

    def release(self):
        if self.fd is not None:
            os.close(self.fd); self.fd = None
        self.thread.release()


class BackupAutomation:
    def __init__(self, db_path, backup_root, config_path, scanner, storage, operation_lock):
        self.db = Path(db_path).resolve()
        self.backups = Path(backup_root).absolute()
        self.config_path = Path(config_path).absolute()
        self.state_root = self.db.parent / 'backup-automation-state'
        self.state_path = self.state_root / 'schedule.json'
        self.scanner, self.storage, self.operation_lock = scanner, storage, operation_lock
        self.api_slot = threading.BoundedSemaphore(1)
        self.rate_lock = threading.Lock()
        self.rate = {}
        self.status_error = None
        if (not Path(config_path).is_absolute() or self.config_path.is_relative_to(self.backups)
                or self.config_path.is_relative_to(self.state_root) or self.config_path == self.db):
            raise ValueError('AUTOMATION_CONFIG_LOCATION')
        self.config()  # Fail startup closed on malformed/unsafe opt-in configuration.

    def config(self):
        raw = read_private(self.config_path, 64 * 1024)
        value = json.loads(raw, object_pairs_hook=pairs_unique)
        if (not isinstance(value, dict) or set(value) != {'version', 'enabled', 'actor_id', 'starts_on', 'machines'}
                or value['version'] != 1 or type(value['enabled']) is not bool
                or not isinstance(value['actor_id'], str) or not 1 <= len(value['actor_id']) <= 128
                or not isinstance(value['machines'], list) or len(value['machines']) > 16):
            raise ValueError('AUTOMATION_CONFIG_INVALID')
        valid_date(value['starts_on'])
        identities, digests = set(), set()
        for machine in value['machines']:
            if (not isinstance(machine, dict) or set(machine) != {'id', 'actor_id', 'enabled', 'token_sha256', 'expires_at'}
                    or not isinstance(machine['id'], str) or not re.fullmatch(r'[A-Za-z0-9_-]{1,64}', machine['id'])
                    or not isinstance(machine['actor_id'], str) or not 1 <= len(machine['actor_id']) <= 128
                    or type(machine['enabled']) is not bool or not isinstance(machine['token_sha256'], str)
                    or not HEX.fullmatch(machine['token_sha256']) or machine['id'] in identities
                    or machine['token_sha256'] in digests):
                raise ValueError('AUTOMATION_MACHINE_CONFIG_INVALID')
            expiry = datetime.fromisoformat(machine['expires_at'])
            if expiry.tzinfo is None or expiry.utcoffset() != timedelta(0):
                raise ValueError('AUTOMATION_EXPIRY_REQUIRES_UTC')
            identities.add(machine['id']); digests.add(machine['token_sha256'])
        return value, hashlib.sha256(raw).hexdigest()

    def authorize_actor(self, actor_id, connection=None):
        if connection is not None:
            if not has_global_permission(connection, actor_id, 'backup'):
                raise Error('AUTOMATION_GLOBAL_BACKUP_PERMISSION_REQUIRED', 403)
        else:
            with connect(self.db) as connection:
                self.authorize_actor(actor_id, connection)

    def current_config(self, fingerprint, actor_id):
        config, current = self.config()
        if current != fingerprint or not config['enabled']:
            raise Error('AUTOMATION_CONFIG_CHANGED', 403)
        self.authorize_actor(actor_id)
        return config

    def authenticate(self, headers):
        # Machine credentials never replace sessions or CSRF on ordinary routes.
        if (headers.get_all('Cookie', []) or headers.get_all('Origin', [])
                or any(key.lower().startswith('sec-fetch-') for key in headers)
                or headers.get_all('Range', []) or headers.get_all('Transfer-Encoding', [])
                or headers.get_all('Expect', []) or headers.get_all('Content-Length', []) not in ([], ['0'])):
            raise Error('AUTOMATION_MACHINE_REQUEST_REQUIRED', 403)
        auth = headers.get_all('Authorization', [])
        if len(auth) != 1 or not re.fullmatch(r'Bearer [A-Za-z0-9_-]{43}', auth[0]):
            raise Error('AUTOMATION_UNAUTHORIZED', 401)
        token = auth[0][7:]
        try:
            decoded = base64.urlsafe_b64decode(token + '=')
            if len(decoded) != 32 or base64.urlsafe_b64encode(decoded).decode().rstrip('=') != token:
                raise ValueError()
            config, fingerprint = self.config()
        except (OSError, ValueError, TypeError):
            raise Error('AUTOMATION_UNAUTHORIZED', 401)
        digest = hashlib.sha256(token.encode('ascii')).hexdigest()
        machine = next((m for m in config['machines'] if hmac.compare_digest(m['token_sha256'], digest)), None)
        if (not config['enabled'] or not machine or not machine['enabled']
                or datetime.now(timezone.utc) >= datetime.fromisoformat(machine['expires_at'])):
            raise Error('AUTOMATION_UNAUTHORIZED', 401)
        self.authorize_actor(machine['actor_id'])
        return machine, fingerprint

    def reauthenticate(self, headers, machine, fingerprint):
        current, version = self.authenticate(headers)
        if current != machine or version != fingerprint:
            raise Error('AUTOMATION_CONFIG_CHANGED', 403)

    @contextmanager
    def request(self, headers, kind):
        machine, fingerprint = self.authenticate(headers)
        with self.rate_lock:
            now = time.monotonic()
            # At most 16 configured identities; purge old config identities.
            self.rate = {key: value for key, value in self.rate.items() if value[0] > now - 60}
            key = (machine['id'], kind)
            start, count = self.rate.get(key, (now, 0))
            if count >= (6 if kind == 'file' else 30):
                raise Error('AUTOMATION_RATE_LIMIT', 429)
            self.rate[key] = (start, count + 1)
        if not self.api_slot.acquire(blocking=False):
            raise Error('AUTOMATION_BUSY', 429)
        try:
            yield machine, fingerprint
        finally:
            self.api_slot.release()

    def state(self, create=False):
        if not self.state_root.exists():
            if not create: return {'version': 1, 'days': {}}
            self.state_root.mkdir(mode=0o700)
            descriptor=os.open(self.state_root.parent,os.O_RDONLY|os.O_DIRECTORY)
            try:os.fsync(descriptor)
            finally:os.close(descriptor)
        private_path(self.state_root, directory=True)
        if not self.state_path.exists() and not self.state_path.is_symlink():
            # An erased journal cannot authorize existing deterministic artifacts.
            if any(self.backups.glob('pilot-scheduled-*')):
                raise ValueError('AUTOMATION_STATE_MISSING_WITH_ARTIFACTS')
            return {'version': 1, 'days': {}}
        state = json.loads(read_private(self.state_path, STATE_LIMIT), object_pairs_hook=pairs_unique)
        if not isinstance(state, dict) or set(state) != {'version', 'days'} or state['version'] != 1 or not isinstance(state['days'], dict):
            raise ValueError('AUTOMATION_STATE_INVALID')
        for day, item in state['days'].items():
            valid_date(day)
            if (not isinstance(item, dict) or item.get('state') not in ('CREATING', 'LOCAL_ONLY', 'COMPLETED', 'FAILED')
                    or type(item.get('attempts')) is not int or not 1 <= item['attempts'] <= ATTEMPTS
                    or not isinstance(item.get('actor_id'), str)
                    or type(item.get('retry_at')) not in (int, float) or not math.isfinite(item['retry_at'])):
                raise ValueError('AUTOMATION_STATE_INVALID')
            if 'attempt_day' in item:valid_date(item['attempt_day'])
            if item.get('manifest'):
                manifest = item['manifest']
                if manifest.get('file') != 'pilot-scheduled-' + day + '.sqlite3' or manifest.get('bundle') != 'pilot-scheduled-' + day + '.zip':
                    raise ValueError('AUTOMATION_STATE_NAMES')
            if item['state'] == 'COMPLETED':
                if (not item.get('manifest') or not HEX.fullmatch(item.get('sha256', ''))
                        or type(item.get('bytes')) is not int or not 1 <= item['bytes'] <= MAX_BUNDLE
                        or type(item.get('recovery_excluded',0)) is not int
                        or not 0 <= item.get('recovery_excluded',0) <= MAX_OBJECTS):
                    raise ValueError('AUTOMATION_STATE_RECEIPT')
        return state

    def save(self, state):
        write_private(self.state_path, state)

    def due_date(self, now):
        local = now.astimezone(ZONE)
        return local.date() - timedelta(days=1 if local.timetz().replace(tzinfo=None) < day_time(17) else 0)

    def space_status(self):
        with connect(self.db) as connection:
            return backup_space_status(connection,self.backups)

    def free_space(self):
        space = self.space_status()
        if space['free_bytes'] < space['required_free_bytes']:
            raise Error('AUTOMATION_LOW_DISK_SPACE', 503)

    def archive_paths(self, day):
        target = self.backups / ('pilot-scheduled-' + day + '.sqlite3')
        return target, [target, target.with_suffix('.manifest.json'), target.with_suffix('.zip'),
                        target.with_suffix('.zip.partial'), target.with_suffix('.files')]

    def safe_artifacts(self, day):
        target, paths = self.archive_paths(day)
        private_path(self.backups,directory=True)
        for path in paths:
            if path.exists() or path.is_symlink():
                info = path.lstat()
                if (path.resolve() != path or info.st_uid != os.getuid() or info.st_mode & 0o077
                        or not (stat.S_ISDIR(info.st_mode) if path.suffix == '.files' else stat.S_ISREG(info.st_mode))
                        or path.suffix != '.files' and info.st_nlink != 1):
                    raise ValueError('AUTOMATION_UNSAFE_ARTIFACT')
        return target

    def retained(self, day):
        return self.archive_paths(day)[0].with_suffix('.zip').is_file()

    def tick(self, now=None):
        now = now or datetime.now(timezone.utc)
        config, fingerprint = self.config()
        if not config['enabled']: return
        day = self.due_date(now).isoformat()
        if day < config['starts_on']: return
        if not self.operation_lock.acquire(blocking=False): return
        try:
            state = self.state(create=True)
            # Never create historical pretend snapshots or replay after a backwards
            # clock jump. One latest due day is recovered after a service outage.
            if state['days'] and day < max(state['days']):
                self.status_error = 'AUTOMATION_CLOCK_MOVED_BACKWARD'; return
            due = day
            def scan_budget_retry(key, receipt):
                # Only a retained archive exhausted during the earlier large-ZIP
                # migration can use this once. Never infer or override a verdict.
                return (key == due and receipt['state'] == 'LOCAL_ONLY'
                        and receipt.get('staged_retry') is True and not receipt.get('scan_budget_retry')
                        and receipt['attempts'] == ATTEMPTS and bool(receipt.get('manifest'))
                        and receipt.get('error') == 'BACKUP_SCAN_NOT_VERIFIED')
            def eligible(key, receipt):
                if receipt['state'] == 'COMPLETED' or now.timestamp() < receipt['retry_at']:
                    return False
                if receipt.get('manifest') and not self.retained(key):
                    return False  # An operator removed this archive. Never substitute a new snapshot.
                if scan_budget_retry(key, receipt):
                    return True
                if (key == due and receipt.get('error') == 'BACKUP_OBJECT_LIMIT'
                        and receipt.get('manifest') and not receipt.get('staged_retry')):
                    return True
                if key == due:
                    return receipt['attempts'] < ATTEMPTS
                # At most three retained days, three initial-verification retries
                # per day each. A scanner outage never creates extra snapshots.
                return (receipt['state'] == 'LOCAL_ONLY' and receipt.get('manifest')
                        and valid_date(key) >= valid_date(due)-timedelta(days=2)
                        and (receipt.get('attempt_day', key) < due or receipt['attempts'] < ATTEMPTS))
            item = state['days'].get(day)
            if item and not eligible(day,item):
                pending = [(key,value) for key,value in state['days'].items() if key < due and eligible(key,value)]
                if not pending:return
                day,item = min(pending,key=lambda pair:(pair[1]['retry_at'],pair[0]))
            if item and item.get('attempt_day',day) < due:
                item = dict(item,attempts=0)
            actor_id = config['actor_id']
            if item and item['actor_id'] != actor_id:
                self.status_error = 'AUTOMATION_SCHEDULE_ACTOR_CHANGED'; return
            item = dict(item or {'actor_id': actor_id, 'state': 'CREATING', 'attempts': 0})
            if scan_budget_retry(day, item):
                item.update(scan_budget_retry=True, attempts=ATTEMPTS-1)
            if (item.get('error') == 'BACKUP_OBJECT_LIMIT' and item.get('manifest')
                    and day == due and item['attempts'] == ATTEMPTS):
                # One bounded retry of the existing archive after upgrading the verifier.
                item.update(staged_retry=True, attempts=ATTEMPTS-1)
            item.update(attempts=item['attempts'] + 1, attempt_day=due, retry_at=now.timestamp() + RETRY_SECONDS)
            state['days'][day] = item
            self.save(state)  # Commit reservation before creating any artifact.
            try:
                self.current_config(fingerprint, actor_id)
                target = self.safe_artifacts(day)
                _, paths = self.archive_paths(day)
                if not item.get('manifest'):
                    if target.with_suffix('.zip').exists() and target.with_suffix('.manifest.json').exists():
                        # Recover a completed ZIP after death before journal commit.
                        manifest_path = target.with_suffix('.manifest.json')
                        if manifest_path.stat().st_size > STATE_LIMIT:
                            raise ValueError('AUTOMATION_MANIFEST_LIMIT')
                        item['manifest'] = json.loads(manifest_path.read_bytes(), object_pairs_hook=pairs_unique)
                        if item['manifest'].get('file') != target.name or item['manifest'].get('bundle') != target.with_suffix('.zip').name:
                            raise ValueError('AUTOMATION_MANIFEST_NAMES')
                    elif any(p.exists() or p.is_symlink() for p in paths):
                        item['attempts'] = ATTEMPTS
                        raise ValueError('AUTOMATION_INTERRUPTED_ARTIFACT_REVIEW_REQUIRED')
                    else:
                        self.free_space()
                        item['manifest'] = _backup_database(self.db, self.backups, actor_id, target)
                        for created in paths:
                            if created.is_dir():
                                for child in created.rglob('*'):
                                    if child.is_symlink():raise ValueError('AUTOMATION_UNSAFE_ARTIFACT')
                                    child.chmod(0o700 if child.is_dir() else 0o600)
                                created.chmod(0o700)
                            elif created.exists():created.chmod(0o600)
                        # Persist every retained recovery component and directory
                        # before publishing a durable local/verified receipt.
                        entries=[]
                        for created in paths:
                            if created.exists():
                                entries.extend(created.rglob('*') if created.is_dir() else [])
                                entries.append(created)
                        for entry in sorted(entries,key=lambda p:len(p.parts),reverse=True)+[self.backups]:
                            descriptor=os.open(entry,os.O_RDONLY|os.O_NOFOLLOW)
                            try:os.fsync(descriptor)
                            finally:os.close(descriptor)
                        self.safe_artifacts(day)
                item['state'] = 'LOCAL_ONLY'; item['error'] = 'AUTOMATION_EXPORT_PENDING'
                self.save(state)
                self.current_config(fingerprint, actor_id)
                verified = verify_scheduled(target, self.scanner, self.storage, item['manifest'])
                try:
                    self.current_config(fingerprint, actor_id)
                    if not export_is_current(verified, self.scanner, self.storage):
                        raise ValueError('AUTOMATION_EXPORT_NOT_CURRENT')
                    self.current_config(fingerprint, actor_id)
                    item.update(state='COMPLETED', sha256=verified['sha256'], bytes=verified['bytes'],
                                recovery_excluded=verified['recovery_excluded'], error=None)
                finally:
                    if 'file' in verified:
                        verified['file'].close()
                self.save(state)
                self.status_error = None
            except Exception as error:
                item['state'] = 'LOCAL_ONLY' if item.get('manifest') else 'FAILED'
                # Only static diagnostic codes, never paths, tokens or record data.
                code = str(error)
                if code == 'BACKUP_LOW_DISK_SPACE':code = 'AUTOMATION_LOW_DISK_SPACE'
                item['error'] = code if re.fullmatch(r'(?:AUTOMATION|BACKUP)_[A-Z_]+', code) else 'AUTOMATION_BACKUP_FAILED'
                self.save(state)
                self.status_error = item['error']
                print(json.dumps({'backup_automation': item['state'], 'scheduled_date': day, 'error': item['error']}), flush=True)
        finally:
            self.operation_lock.release()

    def run(self, stop):
        while not stop.is_set():
            try: self.tick()
            except Exception:
                self.status_error = 'AUTOMATION_CONFIG_OR_STATE_UNAVAILABLE'
                print(json.dumps({'backup_automation': 'BLOCKED', 'error': self.status_error}), flush=True)
            stop.wait(30)

    def status(self):
        try:
            config, _ = self.config()
            state = self.state()
            available = {day:item for day,item in state['days'].items()
                         if not item.get('manifest') or self.retained(day)}
            instant=datetime.now(timezone.utc)
            expiries=[datetime.fromisoformat(m['expires_at']) for m in config['machines'] if m['enabled']]
            return {'enabled': config['enabled'], 'schedule_timezone': 'Asia/Ho_Chi_Minh', 'schedule_time': '17:00',
                    'retention': 'FOREVER', 'catchup': 'LATEST_DUE_DAY_ONLY', 'error': self.status_error,
                    'total_days': len(state['days']),
                    'local_only_count': sum(item['state']=='LOCAL_ONLY' for item in available.values()),
                    'failed_count': sum(item['state']=='FAILED' for item in state['days'].values()),
                    'needs_review_count': sum(item['state']=='LOCAL_ONLY' and valid_date(day)<self.due_date(datetime.now(timezone.utc))-timedelta(days=2) for day,item in available.items()),
                    'last_success_date': max((day for day,item in available.items() if item['state']=='COMPLETED'),default=None),
                    'unavailable_count': len(state['days']) - len(available),
                    **self.space_status(),
                    'credential_expired': any(expiry<=instant for expiry in expiries),
                    'credential_expiry_warning': any(instant<expiry<=instant+timedelta(days=7) for expiry in expiries),
                    'days': [{'scheduled_date': day, **{key: item.get(key) for key in ('state', 'attempts', 'retry_at', 'error','recovery_excluded')}}
                             for day, item in sorted(available.items(), reverse=True)[:31]]}
        except Exception:
            return {'enabled': False, 'error': 'AUTOMATION_CONFIG_OR_STATE_UNAVAILABLE', 'days': []}

    def index(self, query):
        if set(query) - {'after', 'limit'} or any(len(values) != 1 for values in query.values()):
            raise Error('AUTOMATION_INVALID_QUERY', 400)
        after = query.get('after', [''])[0]
        try:
            if after: valid_date(after)
            limit = int(query.get('limit', ['100'])[0])
            if not 1 <= limit <= 100: raise ValueError()
        except (ValueError, TypeError):
            raise Error('AUTOMATION_INVALID_QUERY', 400)
        days = [(day, item) for day, item in sorted(self.state()['days'].items())
                if day > after and item['state'] == 'COMPLETED' and self.retained(day)]
        items = []
        for day, item in days[:limit]:
            filename = 'pilot-scheduled-' + day + ('-recovery.zip' if item.get('recovery_excluded') else '.zip')
            items.append({'scheduled_date': day, 'filename': filename, 'bytes': item['bytes'], 'sha256': item['sha256'],
                          'download_url': '/api/backup-automation/file/' + filename})
        return {'version': 1, 'schedule_timezone': 'Asia/Ho_Chi_Minh', 'schedule_time': '17:00', 'items': items,
                'next_after': items[-1]['scheduled_date'] if len(days) > limit else None}

    @contextmanager
    def download(self, name, headers, machine, fingerprint):
        match = NAME.fullmatch(name)
        if not match: raise Error('AUTOMATION_INVALID_FILENAME', 400)
        day = match[1]
        try: valid_date(day)
        except ValueError: raise Error('AUTOMATION_INVALID_FILENAME', 400)
        item = self.state()['days'].get(day)
        if (not item or item['state'] != 'COMPLETED' or not self.retained(day)
                or bool(match[2]) != bool(item.get('recovery_excluded'))):
            raise Error('AUTOMATION_SNAPSHOT_NOT_COMPLETED', 404)
        if not self.operation_lock.acquire(blocking=False):
            raise Error('AUTOMATION_BUSY', 429)
        verified = None
        try:
            target = self.safe_artifacts(day)
            try:
                verified = verify_scheduled(target, self.scanner, self.storage, item['manifest'], item)
                if (verified['sha256'], verified['bytes']) != (item['sha256'], item['bytes']):
                    raise ValueError('AUTOMATION_ARCHIVE_CHANGED')
                if not export_is_current(verified, self.scanner, self.storage):
                    raise ValueError('AUTOMATION_EXPORT_NOT_CURRENT')
            except Exception:
                raise Error('AUTOMATION_EXPORT_VERIFICATION_FAILED', 423)
            self.reauthenticate(headers, machine, fingerprint)
            with connect(self.db) as connection:
                connection.execute('BEGIN IMMEDIATE')
                self.authorize_actor(machine['actor_id'], connection)
                audit(connection, machine['actor_id'], 'BACKUP_DOWNLOAD_AUTHORIZED', name, None,
                      {'sha256': verified['sha256'], 'bytes': verified['bytes'], 'assurance': verified['assurance'], 'channel': 'SCHEDULED_MACHINE'})
            self.reauthenticate(headers, machine, fingerprint)
            if not export_is_current(verified, self.scanner, self.storage):
                raise Error('AUTOMATION_EXPORT_NOT_CURRENT', 423)
            self.reauthenticate(headers, machine, fingerprint)
            yield verified
        finally:
            if verified and 'file' in verified:
                verified['file'].close()
            self.operation_lock.release()
