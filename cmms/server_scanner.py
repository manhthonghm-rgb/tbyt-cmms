"""Bounded server-owned ClamD client. No user machine, paths or browser credentials."""
from contextlib import nullcontext
from datetime import datetime, timezone
from email.utils import parsedate_to_datetime
import hashlib
import ipaddress
from pathlib import Path
import re
import secrets
import socket
import struct
import threading
import time

from .file_limits import MAX_FILE_BYTES
from .scan_verdict import AttestedScanner, PROOF_POLICY


class ClamDScanner(AttestedScanner):
    tag = 'clamd-server-v1'
    max_file_bytes = MAX_FILE_BYTES
    max_signature_age = None

    def __init__(self, *, unix_socket=None, host=None, port=3310, timeout=30):
        if bool(unix_socket)==bool(host):raise ValueError('Configure one server ClamD socket')
        if unix_socket and (not Path(unix_socket).is_absolute() or '\x00' in unix_socket):raise ValueError('Absolute ClamD socket required')
        # ClamD TCP has no authentication: this initial deployment supports only co-location.
        if host and not ipaddress.ip_address(host).is_loopback:raise ValueError('ClamD TCP must be loopback; use a local Unix socket on the server')
        if type(port) is not int or not 1<=port<=65535 or not 0<timeout<=30:raise ValueError('Invalid ClamD limit')
        self.unix_socket=unix_socket;self.host=host;self.port=port;self.timeout=timeout
        self.current_evidence=None;self.last_seen=float('-inf');self.last_probe=float('-inf')
        self.probe_lock=threading.Lock()

    @property
    def context_binding(self):return self.unix_socket or f'{self.host}:{self.port}'

    @property
    def available(self):
        try:return time.monotonic()-self.last_seen<30 and bool(self.validate_context(self.current_evidence))
        except (ValueError,TypeError,KeyError):return False

    def _socket(self,deadline):
        remaining=deadline-time.monotonic()
        if remaining<=0:raise TimeoutError('ClamD deadline')
        if self.unix_socket:
            sock=socket.socket(socket.AF_UNIX,socket.SOCK_STREAM)
            try:sock.settimeout(remaining);sock.connect(self.unix_socket)
            except BaseException:sock.close();raise
            return sock
        return socket.create_connection((self.host,self.port),timeout=remaining)

    @staticmethod
    def _reply(sock,deadline):
        reply=bytearray()
        while len(reply)<=1024:
            remaining=deadline-time.monotonic()
            if remaining<=0:raise TimeoutError('ClamD deadline')
            sock.settimeout(remaining);block=sock.recv(1025-len(reply))
            if not block:break
            reply.extend(block)
        if len(reply)>1024 or not reply.endswith(b'\0') or b'\0' in reply[:-1]:raise ValueError('Invalid ClamD reply')
        return reply[:-1].decode('ascii')

    def _version(self,deadline):
        with self._socket(deadline) as sock:
            sock.sendall(b'zVERSION\0');value=self._reply(sock,deadline)
        match=re.fullmatch(r'ClamAV (\d+(?:\.\d+){1,3})/(\d{1,12})/([^/]{1,80})',value)
        if not match:raise ValueError('ClamD version required')
        # Deployment contract: daemon TZ=UTC. VERSION's ctime has no timezone.
        updated=parsedate_to_datetime(match[3]+' +0000')
        return self.validate_context({'engine_version':match[1],'signature_version':match[2],
            'signature_updated_at':updated.astimezone(timezone.utc).isoformat(),
            'checked_at':datetime.now(timezone.utc).isoformat(),
            'service_enabled':True,'antivirus_enabled':True})

    def refresh_health(self):
        if time.monotonic()-self.last_probe<10:return self.available
        with self.probe_lock:
            if time.monotonic()-self.last_probe<10:return self.available
            self.last_probe=time.monotonic()
            try:
                proof=self._version(time.monotonic()+min(2,self.timeout))
                self.record_context(proof);self.current_evidence=proof;self.last_seen=time.monotonic()
            except (OSError,ValueError,TypeError,KeyError,OverflowError):
                self.last_seen = float('-inf')
        return self.available

    def scan(self,path):
        return self._scan(Path(path))

    def scan_file(self, source, *, timeout):
        """Scan a borrowed, seekable stream without closing it."""
        source.seek(0)
        return self._scan(source, timeout=timeout)

    def _scan(self, path_or_source, *, timeout=None):
        deadline=time.monotonic()+(self.timeout if timeout is None else timeout)
        try:
            before=self._version(deadline);digest=hashlib.sha256();size=0
            source_context = path_or_source.open('rb') if isinstance(path_or_source, Path) else nullcontext(path_or_source)
            with source_context as source,self._socket(deadline) as sock:
                sock.sendall(b'zINSTREAM\0')
                for block in iter(lambda:source.read(65536),b''):
                    size+=len(block)
                    if size>self.max_file_bytes:raise ValueError('ClamD source limit')
                    remaining=deadline-time.monotonic()
                    if remaining<=0:raise TimeoutError('ClamD deadline')
                    sock.settimeout(remaining);sock.sendall(struct.pack('!I',len(block))+block);digest.update(block)
                if not size:raise ValueError('ClamD empty source')
                sock.sendall(b'\0\0\0\0');reply=self._reply(sock,deadline)
            after=self._version(deadline)
            self.record_context(after);self.current_evidence=after;self.last_seen=time.monotonic()
            if any(before[k]!=after[k] for k in ('engine_version','signature_version','signature_updated_at')):
                return {'safety':'UNVERIFIED','reason':'SERVER_SCANNER_CONTEXT_CHANGED'}
            if re.fullmatch(r'stream: [\x20-\x7e]{1,200} FOUND',reply):return {'safety':'INFECTED','reason':'CLAMD_THREAT_FOUND'}
            if reply!='stream: OK':raise ValueError('ClamD did not confirm safety')
            # The worker also compares this exact streamed hash/length with the immutable staged version.
            proof={**after,'policy':PROOF_POLICY,'job_id':secrets.token_hex(32),'scanner':self.tag,
                'sha256':digest.hexdigest(),'bytes':size,'exit_code':0,'unchanged':True}
            return {'safety':'CLEAN','reason':'CLAMD_NO_THREATS','evidence':proof}
        except (OSError,ValueError,TypeError,KeyError,OverflowError):
            self.last_seen=float('-inf')
            return {'safety':'UNVERIFIED','reason':'SERVER_SCANNER_ERROR_OR_TIMEOUT'}
