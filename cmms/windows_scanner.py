"""Bounded, outbound Windows scanner bridge. Never imports an operator's CLEAN flag."""
import base64
import hashlib
import json
import re
import secrets
import threading
import time
from datetime import datetime, timezone
from pathlib import Path

from .service import Error
from .scan_verdict import AttestedScanner, SIGNATURE_MAX_AGE, PROOF_POLICY

MAX_BYTES = 8 * 1024 * 1024
HEARTBEAT_SECONDS = 30


def evidence(value, now=None):
    if not isinstance(value, dict):raise Error('Scanner evidence required', 422)
    now = time.time() if now is None else now
    result = {}
    for key in ('engine_version', 'signature_version'):
        val = value.get(key)
        if not isinstance(val, str) or not re.fullmatch(r'\d+(?:\.\d+){2,3}', val):raise Error('Scanner version invalid', 422)
        result[key] = val
    for key in ('checked_at', 'signature_updated_at'):
        try:
            stamp = datetime.fromisoformat(value[key])
            if stamp.tzinfo is None:raise ValueError()
            age = now - stamp.timestamp()
        except (KeyError, TypeError, ValueError):raise Error('Scanner timestamp invalid', 422)
        limit = 60 if key == 'checked_at' else SIGNATURE_MAX_AGE
        if not -60 <= age <= limit:raise Error('Scanner evidence expired', 422)
        result[key] = stamp.astimezone(timezone.utc).isoformat()
    if value.get('service_enabled') is not True or value.get('antivirus_enabled') is not True:raise Error('Scanner not enabled', 422)
    result.update(service_enabled=True, antivirus_enabled=True)
    return result


class WindowsScanner(AttestedScanner):
    tag = 'defender-outbound-v1'

    def __init__(self, key, timeout=45):
        if not isinstance(key, str) or not re.fullmatch('[0-9a-f]{64}', key):raise ValueError('Scanner key must contain 32 random bytes')
        self.key = key
        if not 0 < timeout <= 45:raise ValueError("Scanner deadline must be within 45 seconds")
        self.timeout = timeout
        self.condition = threading.Condition()
        self.exchange_lock = threading.Lock()
        self.jobs = {}
        self.last_seen = float('-inf')
        self.current_evidence = None

    @property
    def available(self):
        with self.condition:
            if time.monotonic() - self.last_seen >= HEARTBEAT_SECONDS or not self.current_evidence:return False
            try:evidence(self.current_evidence);return True
            except Error:return False

    def _remember_health(self, proof):
        self.last_seen = time.monotonic()
        if not self.current_evidence or proof['checked_at'] >= self.current_evidence['checked_at']:
            self.current_evidence = proof

    def authenticate(self, headers):
        values = headers.get_all('Authorization', [])
        if len(values) != 1 or not values[0].isascii() or not secrets.compare_digest(values[0], 'Bearer ' + self.key):raise Error('Scanner authentication required', 401)
        if headers.get('Cookie') or headers.get('Origin'):raise Error('Scanner cannot use browser sessions', 403)

    def exchange(self, action, data):
        with self.exchange_lock:
            response = self._exchange(action, data)
            with self.condition: selected = dict(self.current_evidence)
            # Persist the selected immutable profile outside the condition lock.
            # Readers may own a DB transaction; callbacks must not race each other.
            self.record_context(selected)
            return response

    def _exchange(self, action, data):
        if not isinstance(data, dict):raise Error('Scanner object required', 400)
        proof = evidence(data.get('evidence'))
        with self.condition:
            if action in ('poll', 'heartbeat'):
                if set(data) != {'evidence'}:raise Error('Unexpected scanner fields', 400)
                self._remember_health(proof)
                if action == 'heartbeat':return {'accepted': True}
                for jid, job in self.jobs.items():
                    if not job['claimed'] and job['deadline'] > time.monotonic():
                        job['claimed'] = True
                        job['claimed_versions'] = (proof['engine_version'],proof['signature_version'])
                        return {'job': {'id': jid, 'sha256': job['sha256'], 'bytes': len(job['raw']), 'base64': base64.b64encode(job['raw']).decode('ascii')}}
                return {'job': None}
            if action != 'result':raise Error('Scanner route not found', 404)
            required={'evidence', 'id', 'sha256', 'bytes', 'exit_code', 'unchanged'}
            if not required<=set(data) or set(data)-required-{'context_changed'}:raise Error('Unexpected scanner fields', 400)
            job = self.jobs.get(data.get('id')) if isinstance(data.get('id'), str) else None
            if not job or not job['claimed'] or job['result'] is not None or job['deadline'] <= time.monotonic():raise Error('Scanner job expired or consumed', 409)
            if data.get('sha256') != job['sha256'] or type(data.get('bytes')) is not int or data['bytes'] != len(job['raw']):raise Error('Scanner content does not match request', 409)
            if datetime.fromisoformat(proof['checked_at']).timestamp() < job['issued_at'] - 2:raise Error('Scanner evidence predates request', 409)
            if type(data.get('exit_code')) is not int or type(data.get('unchanged')) is not bool:raise Error('Scanner result invalid', 422)
            changed=data.get('context_changed',False)
            if type(changed) is not bool or changed and (data['exit_code']!=-1 or data['unchanged'] or job.get('claimed_versions')==(proof['engine_version'],proof['signature_version'])):raise Error('Scanner context change invalid',422)
            clean = data['exit_code'] == 0 and data['unchanged'] is True
            job['result'] = {'safety': 'CLEAN' if clean else 'UNVERIFIED',
                'reason': 'DEFENDER_NO_THREATS' if clean else 'WINDOWS_SCANNER_CONTEXT_CHANGED' if changed else 'DEFENDER_DID_NOT_CONFIRM_SAFETY',
                'evidence': {**proof, 'policy':PROOF_POLICY, 'job_id': data['id'], 'sha256': job['sha256'], 'bytes': len(job['raw']), 'exit_code': data['exit_code'], 'unchanged': data['unchanged'], 'scanner': self.tag}}
            self._remember_health(proof)
            self.condition.notify_all()
            return {'accepted': True}

    def scan(self, path):
        failure = {'safety': 'UNVERIFIED', 'reason': 'WINDOWS_SCANNER_UNAVAILABLE'}
        if not self.available:return failure
        with self.condition:
            if len(self.jobs) >= 2:return {'safety': 'UNVERIFIED', 'reason': 'WINDOWS_SCANNER_BUSY'}
            with Path(path).open('rb') as handle:raw = handle.read(MAX_BYTES + 1)
            if not 0 < len(raw) <= MAX_BYTES:return {'safety': 'UNVERIFIED', 'reason': 'WINDOWS_SCANNER_SIZE_LIMIT'}
            jid = secrets.token_hex(32)
            job = {'raw': raw, 'sha256': hashlib.sha256(raw).hexdigest(), 'issued_at': time.time(),
                'deadline': time.monotonic() + self.timeout, 'claimed': False, 'result': None}
            self.jobs[jid] = job
            try:
                while job['result'] is None:
                    remaining = job['deadline'] - time.monotonic()
                    if remaining <= 0:return {'safety': 'UNVERIFIED', 'reason': 'WINDOWS_SCANNER_TIMEOUT'}
                    self.condition.wait(remaining)
                return job['result']
            finally:del self.jobs[jid]


def handle_exchange(handler, scanner, action):
    if not isinstance(scanner, WindowsScanner):raise Error('Scanner bridge not configured', 404)
    scanner.authenticate(handler.headers)
    if handler.headers.get('Transfer-Encoding') or len(handler.headers.get_all('Content-Length', [])) != 1:raise Error('Scanner framing invalid', 400)
    if handler.headers.get('Content-Type') != 'application/json':raise Error('Scanner JSON required', 415)
    try:length = int(handler.headers['Content-Length'])
    except ValueError:raise Error('Scanner length invalid', 400)
    if not 0 < length <= 4096:raise Error('Scanner request too large', 413)
    try:data = json.loads(handler.rfile.read(length))
    except (ValueError, UnicodeError):raise Error('Scanner JSON invalid', 400)
    return handler.send(scanner.exchange(action, data))
