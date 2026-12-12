"""Explicit Render runtime. No bootstrap, migration, mapping or activation at startup."""
import argparse
import hashlib
import json
import os
import re
from pathlib import Path
import signal
import secrets
import struct
import socket
import sqlite3
import stat
import subprocess
import sys
import threading
import time

ROOT = Path(__file__).resolve().parents[1]
DATA = Path('/var/data/cmms')
AV = Path('/var/data/scanner')
SOCKET = AV / 'clamd.sock'
MEMORY_REQUIRED = 2147483600
UPDATE_INTERVAL = 2 * 3600


def event(status):
    print(json.dumps({'runtime': status, 'at_unix_ns': time.time_ns()}), flush=True)


def web_command(port, inspection, backup_export=False, backup_automation_config=None):
    command = [sys.executable, '-B', str(ROOT / 'web.py'), '--security-mode', 'render_platform',
        '--render-service-id', os.environ['CMMS_APPROVED_SERVICE_ID'], '--data-root', str(DATA),
        '--port', str(port), '--origin', os.environ['CMMS_CUSTOM_ORIGIN'], '--render-legacy-redirect',
        '--storage-config', str(ROOT / 'deploy/clamd.storage.json'),
        '--receipt', str(AV / 'operational-receipt.json'), '--shutdown-grace-seconds', '25']
    if inspection:
        command.append('--enable-inspection')
    if backup_export:
        command.append('--enable-verified-backup-export')
    if backup_automation_config is not None:
        if not backup_export:raise ValueError('Automatic backup requires verified export')
        command.extend(['--backup-automation-config',str(backup_automation_config)])
    return command


def private_directory(path):
    if path.is_symlink():
        raise ValueError('UNSAFE_RUNTIME_DIRECTORY')
    path.mkdir(mode=0o700, exist_ok=True)
    if not path.is_dir() or path.resolve() != path or path.stat().st_uid != os.getuid():
        raise ValueError('RUNTIME_DIRECTORY_NOT_OWNED')
    path.chmod(0o700)


def clamd_config(backup_export=False):
    return '\n'.join([
        'Foreground yes', 'DatabaseDirectory ' + str(AV / 'signatures'),
        'TemporaryDirectory ' + str(AV / 'tmp'), 'LocalSocket ' + str(SOCKET),
        'LocalSocketMode 600', 'FixStaleSocket yes', 'LogFile ' + str(AV / 'clamd.log'),
        'LogFileMaxSize 2M', 'LogRotate yes', 'LogTime yes', 'LogClean no',
        'ConcurrentDatabaseReload no', 'ExitOnOOM yes', 'MaxThreads 2', 'MaxQueue 8',
        'StreamMaxLength 320M' if backup_export else 'StreamMaxLength 8M', 'ReadTimeout 30', 'CommandReadTimeout 5',
        # A cold full-archive scan on one CPU can exceed 90s. Keep a finite
        # native timeout inside the verified-export client deadline.
        'MaxScanTime 240000' if backup_export else 'MaxScanTime 25000', 'MaxScanSize 960M' if backup_export else 'MaxScanSize 32M',
        'MaxFileSize 320M' if backup_export else 'MaxFileSize 8M',
        'MaxRecursion 17', 'MaxFiles 10000', 'AlertExceedsMax yes',
        'ScanPE yes', 'ScanELF yes', 'ScanOLE2 yes', 'ScanPDF yes', 'ScanSWF yes',
        'ScanXMLDOCS yes', 'ScanHWP3 yes', 'ScanHTML yes', 'ScanArchive yes',
        'ScanMail yes', 'ScanImage yes', 'AlertEncryptedDoc yes', 'AlertEncryptedArchive yes',
    ]) + '\n'


def prepare(backup_export=False):
    if os.getuid() != 1000 or os.getgid() != 1000:
        raise ValueError('NONROOT_UID_1000_REQUIRED')
    memory = (Path('/sys/fs/cgroup') / 'memory.max').read_text().strip()
    if not memory.isdigit() or abs(int(memory) - MEMORY_REQUIRED) > 4096:
        raise ValueError('TWO_GIB_CGROUP_REQUIRED')
    db = DATA / 'cmms.sqlite3'
    if (DATA.is_symlink() or DATA.resolve() != DATA or db.is_symlink()
            or not db.is_file() or not os.access(db, os.R_OK | os.W_OK)
            or not os.access(DATA, os.W_OK)):
        raise ValueError('EXISTING_WRITABLE_DATA_ROOT_REQUIRED')
    private_directory(AV)
    private_directory(AV / 'signatures')
    private_directory(AV / 'tmp')
    os.environ['TMPDIR'] = str(AV / 'tmp')
    clamd = clamd_config(backup_export)
    freshclam = '\n'.join([
        'DatabaseDirectory ' + str(AV / 'signatures'), 'DatabaseMirror database.clamav.net',
        'TestDatabases yes', 'ScriptedUpdates yes', 'MaxAttempts 1',
        'ConnectTimeout 30', 'ReceiveTimeout 60',
    ]) + '\n'
    for name, content in [('clamd.conf', clamd), ('freshclam.conf', freshclam)]:
        dest = AV / name
        if dest.is_symlink():
            raise ValueError('UNSAFE_RUNTIME_CONFIG')
        dest.write_text(content, encoding='utf8')
        dest.chmod(0o600)


def owned_metadata(path, kind):
    info = path.lstat()
    if (not kind(info.st_mode) or info.st_uid != os.getuid()
            or info.st_mode & 0o077 or path.resolve() != path):
        raise ValueError('UNSAFE_BACKUP_RUNTIME_PATH')
    return info


def backup_generation_reader():
    """Linux-only live supervisor proof; no environment/socket-only activation."""
    supervisor_pid = os.getppid()
    def read():
        try:
            owned_metadata(AV, stat.S_ISDIR)
            owned_metadata(AV / 'backup-runtime.sock', stat.S_ISSOCK)
            with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as channel:
                channel.settimeout(1)
                channel.connect(str(AV / 'backup-runtime.sock'))
                pid, uid, _ = struct.unpack('3i', channel.getsockopt(socket.SOL_SOCKET, socket.SO_PEERCRED, 12))
                if pid != supervisor_pid or uid != os.getuid():
                    return None
                value = channel.recv(65).decode('ascii')
                return value if len(value) == 64 and all(c in '0123456789abcdef' for c in value) else None
        except (OSError, ValueError, AttributeError, UnicodeError):
            return None
    return read


def release_signature_cache(stage, stop=None):
    """Advise only owned signature pages, without changing signature or hospital bytes."""
    def check_stop():
        if stop is not None and stop.is_set():
            raise RuntimeError('SHUTDOWN_REQUESTED')
    check_stop()
    folder = AV / 'signatures'
    if folder.is_symlink() or folder.resolve() != folder or folder.stat().st_uid != os.getuid():
        raise ValueError('UNSAFE_SIGNATURE_DIRECTORY')
    if not hasattr(os, 'posix_fadvise') or not hasattr(os, 'O_NOFOLLOW'):
        raise RuntimeError('SIGNATURE_CACHE_ADVICE_UNAVAILABLE')
    checked = []
    for path in sorted(folder.iterdir()):
        check_stop()
        if path.suffix not in ('.cvd', '.cld', '.dat'):
            continue
        metadata = path.lstat()
        if (not stat.S_ISREG(metadata.st_mode) or metadata.st_uid != os.getuid()
                or metadata.st_nlink != 1):
            raise ValueError('UNSAFE_SIGNATURE_FILE')
        with os.fdopen(os.open(path, os.O_RDONLY | os.O_NOFOLLOW), 'rb') as source:
            before = os.fstat(source.fileno())
            if (not stat.S_ISREG(before.st_mode) or before.st_uid != os.getuid()
                    or before.st_nlink != 1 or path.resolve().parent != folder
                    or (metadata.st_dev, metadata.st_ino) != (before.st_dev, before.st_ino)):
                raise ValueError('UNSAFE_SIGNATURE_FILE')
            os.fsync(source.fileno())
            digests = []
            # Hash in bounded chunks, advising consumed pages after each pass.
            for _ in range(2):
                source.seek(0)
                digest = hashlib.sha256()
                offset = 0
                for block in iter(lambda: source.read(65536), b''):
                    check_stop()
                    digest.update(block)
                    os.posix_fadvise(source.fileno(), offset, len(block), os.POSIX_FADV_DONTNEED)
                    offset += len(block)
                os.posix_fadvise(source.fileno(), 0, 0, os.POSIX_FADV_DONTNEED)
                digests.append(digest.hexdigest())
            after = os.fstat(source.fileno())
            if (digests[0] != digests[1] or (before.st_dev, before.st_ino, before.st_size, before.st_mtime_ns)
                    != (after.st_dev, after.st_ino, after.st_size, after.st_mtime_ns)):
                raise ValueError('SIGNATURE_CHANGED_DURING_CACHE_ADVICE')
            checked.append({'file': path.name, 'bytes': before.st_size,
                'before_sha256': digests[0], 'after_sha256': digests[1]})
    if not any(item['file'].startswith('main.') for item in checked) or not any(item['file'].startswith('daily.') for item in checked):
        raise ValueError('FULL_SIGNATURE_DATABASES_REQUIRED')
    receipt = {'stage': stage, 'recorded_at_unix_ns': time.time_ns(),
        'advice_issued': True, 'cache_release_guaranteed': False,
        'signature_bytes_unchanged': True, 'hospital_data_accessed': False, 'files': checked}
    check_stop()
    (AV / 'signature-cache-advice.json').write_text(json.dumps(receipt, indent=2), encoding='utf8')
    event('SIGNATURE_CACHE_ADVICE_ISSUED')
    return receipt


def launch(command, output=None):
    return subprocess.Popen(command, cwd=ROOT, stdout=output, stderr=output, start_new_session=True)


def stop_process(process, seconds=30):
    if process is None or process.poll() is not None:
        return
    try:
        os.killpg(process.pid, signal.SIGTERM)
    except ProcessLookupError:
        process.wait(timeout=1)
        return
    try:
        process.wait(timeout=seconds)
    except subprocess.TimeoutExpired:
        try:
            os.killpg(process.pid, signal.SIGKILL)
        except ProcessLookupError:
            pass
        process.wait(timeout=1)


def daemon_command(command):
    with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as channel:
        channel.settimeout(2)
        channel.connect(str(SOCKET))
        channel.sendall(b'z' + command.encode('ascii') + b'\0')
        reply = bytearray()
        while len(reply) <= 1024:
            block = channel.recv(1025 - len(reply))
            if not block:
                break
            reply.extend(block)
            if reply.endswith(b'\0') and b'\0' not in reply[:-1]:
                return reply[:-1].decode('ascii')
    raise ValueError('INVALID_DAEMON_REPLY')


class Runtime:
    def __init__(self, stop, refresh=None, backup_export=False, backup_automation_config=None):
        self.stop = stop
        self.refresh = refresh if refresh is not None else threading.Event()
        self.web = self.daemon = self.updater = None
        self.daemon_log = None
        self.backup_export = backup_export
        self.backup_automation_config = backup_automation_config
        self.generation = None
        self.backup_socket = self.backup_thread = None
        self.generation_lock = threading.Lock()
        self.daemon_socket_identity = None

    def invalidate_backup(self):
        with self.generation_lock:
            self.generation = None

    def current_backup_generation(self):
        with self.generation_lock:
            try:
                if (not self.backup_export or self.stop.is_set()
                        or not self.generation
                        or self.daemon is None or self.daemon.poll() is not None):
                    return None
                owned_metadata(AV, stat.S_ISDIR)
                owned_metadata(AV / 'clamd.conf', stat.S_ISREG)
                if (AV / 'clamd.conf').read_text(encoding='utf8') != clamd_config(True):
                    return None
                info = owned_metadata(SOCKET, stat.S_ISSOCK)
                if (info.st_dev, info.st_ino) != self.daemon_socket_identity:
                    return None
                # PING alone could hit a stale socket while the new child loads.
                with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as channel:
                    channel.settimeout(1)
                    channel.connect(str(SOCKET))
                    pid, uid, _ = struct.unpack('3i', channel.getsockopt(socket.SOL_SOCKET, socket.SO_PEERCRED, 12))
                    if pid != self.daemon.pid or uid != os.getuid():
                        return None
                return self.generation
            except (OSError, ValueError):
                return None

    def serve_backup_generation(self):
        while not self.stop.is_set():
            try:
                channel, _ = self.backup_socket.accept()
            except socket.timeout:
                continue
            except OSError:
                return
            with channel:
                try:
                    channel.settimeout(1)
                    channel.sendall((self.current_backup_generation() or '').encode('ascii'))
                except OSError:
                    pass

    def start_backup_control(self):
        if not self.backup_export:
            return
        path = AV / 'backup-runtime.sock'
        if path.exists() or path.is_symlink():
            owned_metadata(path, stat.S_ISSOCK)
            path.unlink()
        self.backup_socket = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        self.backup_socket.bind(str(path))
        path.chmod(0o600)
        self.backup_socket.listen(8)
        self.backup_socket.settimeout(0.5)
        self.backup_thread = threading.Thread(target=self.serve_backup_generation, daemon=True)
        self.backup_thread.start()

    def healthy(self):
        sys.path.insert(0, str(ROOT))
        from cmms.server_scanner import ClamDScanner
        return ClamDScanner(unix_socket=str(SOCKET)).refresh_health()

    def wait_ready(self, timeout=240):
        deadline = time.monotonic() + timeout
        while not self.stop.is_set() and time.monotonic() < deadline:
            if self.daemon.poll() is not None:
                raise RuntimeError('DAEMON_EXITED')
            try:
                if daemon_command('PING') == 'PONG' and self.healthy():
                    event('SCANNER_CONTEXT_READY')
                    return True
            except (OSError, ValueError):
                pass
            self.stop.wait(0.5)
        raise RuntimeError('DAEMON_NOT_READY')

    def update(self):
        if self.stop.is_set():
            raise RuntimeError('SHUTDOWN_REQUESTED')
        with (AV / 'freshclam-console.log').open('w') as log:
            self.updater = launch(['freshclam', '--config-file=' + str(AV / 'freshclam.conf'), '--stdout'], log)
            event('FRESHCLAM_STARTED')
            deadline = time.monotonic() + 300
            while self.updater.poll() is None and not self.stop.is_set() and time.monotonic() < deadline:
                if self.web is not None and self.web.poll() is not None:
                    raise RuntimeError('WEB_EXITED')
                if self.daemon is not None and self.daemon.poll() is not None:
                    raise RuntimeError('DAEMON_EXITED')
                self.stop.wait(0.5)
            if self.updater.poll() is None:
                stop_process(self.updater, 2)
                if self.updater.poll() is None:
                    raise RuntimeError('UPDATER_NOT_REAPED')
                if self.stop.is_set():
                    raise RuntimeError('SHUTDOWN_REQUESTED')
                if self.web is not None and self.web.poll() is not None:
                    raise RuntimeError('WEB_EXITED')
                if self.daemon is not None and self.daemon.poll() is not None:
                    raise RuntimeError('DAEMON_EXITED')
                # Periodic updates may revalidate existing signatures; startup still requires success.
                event('FRESHCLAM_FAILED')
                return False
            event('FRESHCLAM_COMPLETED' if self.updater.returncode == 0 else 'FRESHCLAM_FAILED')
            return self.updater.returncode == 0

    def start_daemon(self):
        self.invalidate_backup()
        if self.stop.is_set():
            raise RuntimeError('SHUTDOWN_REQUESTED')
        if self.daemon_log is not None:
            self.daemon_log.close()
        self.daemon_log = (AV / 'clamd-console.log').open('w')
        self.daemon = launch(['clamd', '--config-file=' + str(AV / 'clamd.conf')], self.daemon_log)
        self.wait_ready()
        release_signature_cache('after-daemon-load', stop=self.stop)
        if self.backup_export:
            info = owned_metadata(SOCKET, stat.S_ISSOCK)
            with self.generation_lock:
                self.daemon_socket_identity = (info.st_dev, info.st_ino)
                self.generation = secrets.token_hex(32)
            if not self.current_backup_generation():
                self.invalidate_backup()
                raise RuntimeError('BACKUP_PROFILE_NOT_READY')
        return True

    def refresh_signatures(self):
        self.invalidate_backup()
        stop_process(self.daemon, 5)
        self.daemon = None
        event('SEQUENTIAL_DAEMON_STOPPED')
        updated = self.update()
        release_signature_cache('after-signature-update', stop=self.stop)
        self.start_daemon()
        if not updated:
            event('SIGNATURE_UPDATE_FAILED_CURRENT_CONTEXT_REVERIFIED')
        else:
            event('SEQUENTIAL_SIGNATURE_REFRESH_VERIFIED')

    def run(self, port, inspection):
        if not self.update():
            raise RuntimeError('INITIAL_SIGNATURE_UPDATE_FAILED')
        release_signature_cache('after-initial-update', stop=self.stop)
        self.start_daemon()
        self.start_backup_control()
        self.web = launch(web_command(port, inspection, self.backup_export, self.backup_automation_config))
        event('WEB_AND_SCANNER_STARTED')
        update_at = time.monotonic() + UPDATE_INTERVAL
        while not self.stop.wait(1):
            if self.web.poll() is not None or self.daemon.poll() is not None:
                raise RuntimeError('RUNTIME_CHILD_EXITED')
            if self.refresh.is_set() or time.monotonic() >= update_at:
                self.refresh.clear()
                self.refresh_signatures()
                update_at = time.monotonic() + UPDATE_INTERVAL

    def close(self):
        self.invalidate_backup()
        if self.backup_socket is not None:
            self.backup_socket.close()
            if self.backup_thread is not None:
                self.backup_thread.join(timeout=2)
            try:
                (AV / 'backup-runtime.sock').unlink(missing_ok=True)
            except OSError:
                event('BACKUP_CONTROL_CLEANUP_FAILED')
        # Persistent-disk services have a fixed 30-second shutdown window.
        stop_process(self.web, 10)
        stop_process(self.updater, 2)
        stop_process(self.daemon, 5)
        if self.daemon_log is not None:
            self.daemon_log.close()


def prepare_parts(backup_config):
    if str(ROOT) not in sys.path:
        sys.path.insert(0,str(ROOT))
    from cmms.parts_release import prepare_parts_release
    from cmms.service import Error
    try:
        outcome = prepare_parts_release(DATA/'cmms.sqlite3',backup_config,os.environ.get('RENDER_GIT_COMMIT'))
    except (OSError,ValueError,sqlite3.Error,Error) as err:
        # Older routes remain available if the additive release cannot be safely installed.
        os.environ['CMMS_PARTS_RELEASE_HOLD'] = '1'
        status = str(err)
        event(status if re.fullmatch(r'PARTS_RELEASE_[A-Z_]+',status) else 'PARTS_RELEASE_HELD')
    else:
        os.environ.pop('CMMS_PARTS_RELEASE_HOLD',None)
        event('PARTS_RELEASE_'+outcome)


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('mode', choices=('maintenance', 'operational'), nargs='?', default='maintenance')
    parser.add_argument('--enable-inspection', action='store_true')
    parser.add_argument('--enable-verified-backup-export', action='store_true')
    parser.add_argument('--backup-automation-config',type=Path)
    args = parser.parse_args(argv)
    if args.backup_automation_config and (args.mode != 'operational' or not args.enable_verified_backup_export):
        parser.error('Automatic backup requires operational verified export')
    port = int(os.environ.get('PORT', '10000'))
    if not 1 <= port <= 65535 or args.mode == 'maintenance' and (args.enable_inspection or args.enable_verified_backup_export):
        parser.error('Invalid port or maintenance inspection flag')
    os.environ['TZ'] = 'UTC'
    os.umask(0o077)
    stop = threading.Event()
    refresh = threading.Event()
    for sig in (signal.SIGTERM, signal.SIGINT):
        signal.signal(sig, lambda *_: stop.set())
    if hasattr(signal, 'SIGUSR1'):
        signal.signal(signal.SIGUSR1, lambda *_: refresh.set() if args.mode == 'operational' else None)
    runtime = Runtime(stop, refresh, args.enable_verified_backup_export, args.backup_automation_config)
    try:
        if args.mode == 'maintenance':
            runtime.web = launch([sys.executable, '-B', str(ROOT / 'ops/maintenance.py'), '--serve', '--host', '0.0.0.0', '--port', str(port)])
            while not stop.wait(0.5):
                if runtime.web.poll() is not None:
                    return runtime.web.returncode or 1
            return 0
        prepare(args.enable_verified_backup_export)
        prepare_parts(args.backup_automation_config)
        runtime.run(port, args.enable_inspection)
        return 0
    except (OSError, ValueError, RuntimeError):
        event('FAILED_CLOSED')
        return 1
    finally:
        runtime.close()


if __name__ == '__main__':
    raise SystemExit(main())
