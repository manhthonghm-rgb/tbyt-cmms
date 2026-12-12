"""Explicit, non-operational Render first boot. No application request routing.

SEALED liveness never establishes proxy trust or operational readiness. Startup
requires a dedicated mounted disk and a pristine, or fully verified, schema.
"""
import hashlib
import json
import os
import re
import socket
import socketserver
import sqlite3
import stat
import threading
import time
from pathlib import Path
from http.server import ThreadingHTTPServer

DISK_ROOT = Path('/var/data')
SCHEMA_SHA256 = '393d979aa7b6a8ae586438330b3f98dd2c0e6f386a668b05811d517bc5723a42'
REQUEST_TIMEOUT = 5.0
MAX_CONNECTIONS = 16
MAX_HEADER_BYTES = 8192
MAX_REQUEST_LINE = 2048
MAX_HEADERS = 64
HEALTH_BODY = b'{"ok":true,"mode":"SEALED","operational_release_activated":false}\n'
LIVENESS_BODY = b'{"ok":true,"operational_release_activated":false}\n'
OPERATIONAL_HEADER_TIMEOUT = 5.0
OPERATIONAL_MAX_CONNECTIONS = 32


def with_liveness(handler):
    """Narrow operational liveness exception, separate from application routing.

    Match the original wire target, not BaseHTTPRequestHandler's normalized
    path. All other requests retain the original security and auth handlers.
    """
    class LivenessHandler(handler):
        def handle_one_request(self):
            # A per-recv timeout alone is insufficient for slow trickles. This
            # bounded timer covers the entire request line and headers, then is
            # cancelled before the existing application reads an upload body.
            lock=threading.Lock()
            state={'done':False,'expired':False,'deadline':time.monotonic()+OPERATIONAL_HEADER_TIMEOUT}
            def expire():
                with lock:
                    if state['done']:return
                    state['done']=True
                    state['expired']=True
                    try:self.connection.shutdown(socket.SHUT_RDWR)
                    except OSError:pass
            timer=threading.Timer(OPERATIONAL_HEADER_TIMEOUT,expire)
            timer.daemon=True
            self._header_guard=(lock,state,timer)
            self.connection.settimeout(OPERATIONAL_HEADER_TIMEOUT)
            timer.start()
            try:return super().handle_one_request()
            finally:self._finish_headers()

        def _finish_headers(self):
            guard=getattr(self,'_header_guard',None)
            if guard:
                lock,state,timer=guard
                with lock:
                    allowed=not state['expired'] and time.monotonic()<state['deadline']
                    state['done']=True
                timer.cancel()
                self._header_guard=None
                return allowed
            return True

        def parse_request(self):
            try:parsed=super().parse_request()
            except BaseException:
                self._finish_headers()
                raise
            if not self._finish_headers():
                self.close_connection=True
                return False
            return parsed

        def _exact_liveness(self):
            return self.raw_requestline in (
                b'GET /healthz HTTP/1.0\r\n', b'GET /healthz HTTP/1.1\r\n')

        def _liveness_reply(self, status=200):
            self.close_connection=True
            self.connection.settimeout(1)
            body=LIVENESS_BODY if status==200 else b'Invalid liveness request\n'
            # No inherited application send(), session lookup, database, cookie,
            # source/version, address or framework Server/Date disclosure.
            self.send_response_only(status)
            self.send_header('Content-Type','application/json' if status==200 else 'text/plain')
            self.send_header('Content-Length',str(len(body)))
            self.send_header('Cache-Control','no-store')
            self.send_header('X-Content-Type-Options','nosniff')
            self.send_header('Connection','close')
            try:self.end_headers();self.wfile.write(body)
            except (ConnectionError,OSError):pass

        def handle_expect_100(self):
            if self._exact_liveness():
                self._liveness_reply(413)
                return False
            return super().handle_expect_100()

        def do_GET(self):
            if not self._exact_liveness():return super().do_GET()
            lengths=self.headers.get_all('Content-Length',[])
            if (len(lengths)>1 or (lengths and lengths!=['0'])
                    or self.headers.get_all('Transfer-Encoding',[])
                    or self.headers.get_all('Expect',[])):
                return self._liveness_reply(413)
            return self._liveness_reply()
    return LivenessHandler


class OperationalHTTPServer(ThreadingHTTPServer):
    """Bound accepted normal-mode connections, including idle/header readers."""
    daemon_threads=True
    block_on_close=False
    request_queue_size=OPERATIONAL_MAX_CONNECTIONS

    def __init__(self,address,handler):
        self._slots=threading.BoundedSemaphore(OPERATIONAL_MAX_CONNECTIONS)
        super().__init__(address,handler)

    def process_request(self,request,client_address):
        if not self._slots.acquire(blocking=False):
            self.shutdown_request(request)
            return
        try:super().process_request(request,client_address)
        except BaseException:
            self._slots.release()
            raise

    def process_request_thread(self,request,client_address):
        try:super().process_request_thread(request,client_address)
        finally:self._slots.release()

    def handle_error(self,request,client_address):
        pass  # Socket deadline/close races must not log request-derived data.


def _no_symlinks(path):
    for part in (path, *path.parents):
        if part.is_symlink():
            raise ValueError('SEALED paths must not contain symlinks')


def validate_data_root(data_root):
    """Check before mkdir/resolve; never fall back to the ephemeral filesystem."""
    data = Path(data_root)
    disk = Path(DISK_ROOT)
    if not data.is_absolute() or '..' in data.parts:
        raise ValueError('SEALED data root must be an absolute path without traversal')
    _no_symlinks(disk)
    _no_symlinks(data)
    if not disk.is_dir() or not os.path.ismount(disk):
        raise ValueError('SEALED requires the persistent disk mounted at /var/data')
    if data == disk or not data.is_relative_to(disk):
        raise ValueError('SEALED data root must be a dedicated directory below /var/data')
    if data.exists() and not data.is_dir():
        raise ValueError('SEALED data root is not a directory')
    if data.resolve() != data or disk.resolve() != disk:
        raise ValueError('SEALED data paths must be canonical and symlink-free')
    # An overlaid filesystem below the configured disk is not the verified disk.
    for part in (data, *data.parents):
        if part == disk:
            break
        if part.exists() and part.stat().st_dev != disk.stat().st_dev:
            raise ValueError('SEALED data root must stay on the mounted disk')
    return data


def _database_only(data):
    entries = list(data.iterdir())
    if len(entries) != 1 or entries[0].name != 'cmms.sqlite3':
        raise ValueError('SEALED data directory contains ambiguous files; no changes made')


def validate_database(db):
    """Read-only validation, with no repair, migration, checkpoint or reset.

    Sidecars and WAL databases are deliberately refused: recovering or ignoring
    them would not be an unambiguous, read-only validation of the stored state.
    """
    db = Path(db)
    _no_symlinks(db)
    try:
        before = db.stat()
    except OSError as exc:
        raise ValueError('SEALED database is missing or inaccessible') from exc
    if not stat.S_ISREG(before.st_mode) or before.st_nlink != 1:
        raise ValueError('SEALED database must be a regular file with no additional hard links')
    _database_only(db.parent)
    with db.open('rb') as f:
        header = f.read(100)
    if (len(header) != 100 or header[:16] != b'SQLite format 3\x00'
            or header[18:20] != b'\x01\x01'):
        raise ValueError('SEALED requires a valid rollback-mode SQLite database')
    try:
        # mode=ro prevents writes/create; sidecars are refused above. Do not use
        # immutable=1, which could silently ignore a journal requiring recovery.
        with sqlite3.connect(db.as_uri() + '?mode=ro', uri=True, timeout=1) as c:
            c.execute('PRAGMA query_only=ON')
            c.execute('PRAGMA trusted_schema=OFF')
            deadline = time.monotonic() + 30
            c.set_progress_handler(lambda: int(time.monotonic() > deadline), 1000)
            if c.execute('PRAGMA user_version').fetchone()[0] != 3:
                raise ValueError('SEALED schema version mismatch')
            rows = c.execute("SELECT type,name,tbl_name,sql FROM sqlite_master "
                             "WHERE name NOT GLOB 'sqlite_*' ORDER BY type,name").fetchall()
            digest = hashlib.sha256(json.dumps(rows, separators=(',', ':'),
                                                ensure_ascii=True).encode()).hexdigest()
            if digest != SCHEMA_SHA256:
                raise ValueError('SEALED schema definition mismatch')
            for table, expected in (
                ('registry_meta', {'clean_candidate_schema': '1',
                                   'runtime_mode': 'LOCAL_ACCOUNTS_V1',
                                   'quantity_policy': 'ONE_DEVICE_PER_DOSSIER_V1'}),
                ('logbook_meta', {'schema': '1'}),
                ('storage_meta', {'tenant': 'cmms-operational', 'schema': '1'}),
            ):
                metadata = dict(c.execute('SELECT key,value FROM ' + table))
                if any(metadata.get(k) != v for k, v in expected.items()):
                    raise ValueError('SEALED schema or tenant metadata mismatch')
                if any('fixture' in k or 'demo' in k or k.endswith('_only') for k in metadata):
                    raise ValueError('SEALED refuses synthetic database markers')
            if c.execute('SELECT 1 FROM actors WHERE simulation<>0 LIMIT 1').fetchone():
                raise ValueError('SEALED refuses simulated actors')
            if c.execute('PRAGMA integrity_check').fetchall() != [('ok',)]:
                raise ValueError('SEALED database integrity failure')
            if c.execute('PRAGMA foreign_key_check').fetchone():
                raise ValueError('SEALED database foreign-key failure')
    except sqlite3.Error as exc:
        raise ValueError('SEALED database cannot be verified read-only') from exc
    finally:
        if 'c' in locals():
            c.close()
    after = db.stat()
    if (before.st_dev, before.st_ino, before.st_size, before.st_mtime_ns) != (
            after.st_dev, after.st_ino, after.st_size, after.st_mtime_ns):
        raise ValueError('SEALED database changed during validation')
    _database_only(db.parent)


def prepare_database(data_root, initialize_if_missing=False):
    data = validate_data_root(data_root)
    if not data.exists():
        if not initialize_if_missing:
            raise ValueError('SEALED database absent; explicit --initialize-if-missing required')
        # All ancestors have already been checked. Refuse another startup that
        # races us to create the requested directory rather than sharing it.
        data.mkdir(parents=True, exist_ok=False)
    # Directory flock serializes cooperating SEALED starts without a lock file
    # that would make a pre-existing nonempty directory look safe to initialize.
    import fcntl
    fd = os.open(data, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        validate_data_root(data)
        db = data / 'cmms.sqlite3'
        if not db.exists():
            if not initialize_if_missing:
                raise ValueError('SEALED database absent; explicit --initialize-if-missing required')
            if any(data.iterdir()):
                raise ValueError('SEALED initialization requires an empty dedicated directory')
            from .clean import create_empty
            create_empty(db, tenant='cmms-operational', operational=True)
        validate_database(db)
        return db
    except OSError as exc:
        raise ValueError('SEALED disk or database preparation refused') from exc
    finally:
        os.close(fd)


class SealedHandler(socketserver.BaseRequestHandler):
    """One bounded request per socket; no auth, cookies, body parsing or logs."""
    def handle(self):
        try:
            self._handle()
        except (OSError, ValueError):
            pass  # Never log raw headers, paths, credentials or exception text.

    def _reply(self, status):
        body = HEALTH_BODY if status == 200 else b'SEALED\n'
        reasons = {200: 'OK', 400: 'Bad Request', 403: 'Forbidden',
                   405: 'Method Not Allowed', 413: 'Content Too Large',
                   414: 'URI Too Long', 431: 'Request Header Fields Too Large'}
        self.request.settimeout(1)
        self.request.sendall((
            f'HTTP/1.1 {status} {reasons[status]}\r\n'
            'Content-Type: application/json\r\n' if status == 200 else
            f'HTTP/1.1 {status} {reasons[status]}\r\nContent-Type: text/plain\r\n'
        ).encode() + (
            f'Content-Length: {len(body)}\r\nConnection: close\r\n'
            'Cache-Control: no-store\r\nX-Content-Type-Options: nosniff\r\n\r\n'
        ).encode() + body)

    def _handle(self):
        deadline = time.monotonic() + REQUEST_TIMEOUT
        raw = bytearray()
        while b'\r\n\r\n' not in raw:
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                return
            self.request.settimeout(remaining)
            chunk = self.request.recv(min(1024, MAX_HEADER_BYTES + 1 - len(raw)))
            if not chunk:
                return
            raw.extend(chunk)
            if b'\r\n' not in raw and len(raw) > MAX_REQUEST_LINE:
                return self._reply(414)
            if len(raw) > MAX_HEADER_BYTES:
                return self._reply(431)
        head, extra = bytes(raw).split(b'\r\n\r\n', 1)
        lines = head.split(b'\r\n')
        if len(lines[0]) > MAX_REQUEST_LINE:
            return self._reply(414)
        if len(lines) - 1 > MAX_HEADERS:
            return self._reply(431)
        if extra or any(b'\r' in line or b'\n' in line for line in lines):
            return self._reply(400)
        parts = lines[0].split(b' ')
        if len(parts) != 3 or parts[2] not in (b'HTTP/1.0', b'HTTP/1.1'):
            return self._reply(400)
        method, target, _ = parts
        headers = {}
        for line in lines[1:]:
            name, sep, value = line.partition(b':')
            if (not sep or not re.fullmatch(rb"[!#$%&'*+.^_`|~0-9A-Za-z-]+", name)
                    or any(n < 32 and n != 9 or n == 127 for n in value)):
                return self._reply(400)
            name = name.lower()
            if name in headers:
                return self._reply(400)
            headers[name] = value.strip(b' \t')
        if parts[2] == b'HTTP/1.1' and not headers.get(b'host'):
            return self._reply(400)
        if (b'transfer-encoding' in headers or b'expect' in headers
                or headers.get(b'content-length', b'0') != b'0'):
            return self._reply(413)
        if method != b'GET':
            return self._reply(405)
        return self._reply(200 if target == b'/healthz' else 403)


class SealedHTTPServer(socketserver.ThreadingMixIn, socketserver.TCPServer):
    allow_reuse_address = True
    daemon_threads = True
    block_on_close = False
    request_queue_size = MAX_CONNECTIONS

    def __init__(self, address):
        self._slots = threading.BoundedSemaphore(MAX_CONNECTIONS)
        super().__init__(address, SealedHandler)
        self.server_port = self.server_address[1]

    def process_request(self, request, client_address):
        if not self._slots.acquire(blocking=False):
            self.shutdown_request(request)
            return
        try:
            super().process_request(request, client_address)
        except BaseException:
            self._slots.release()
            raise

    def process_request_thread(self, request, client_address):
        try:
            super().process_request_thread(request, client_address)
        finally:
            self._slots.release()

    def handle_error(self, request, client_address):
        pass  # No request-derived logging, even on parser/connection errors.
