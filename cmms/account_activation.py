"""Explicit, one-use activation for accounts provisioned without credentials.

Raw codes exist only in the first issue/reissue response. Neither receipts nor
audits contain codes, password material, or code hashes. Provisioning is not an
identity attestation or a permission grant.
"""
import hashlib
import json
import math
import re
import secrets
from datetime import datetime, timezone

from . import auth
from .db import audit, connect, js, now
from .registry_schema import fingerprint
from .service import Error, identifier, required


UNUSABLE_PASSWORD_HASH = '!pending_activation'
MAX_TTL_SECONDS = 24 * 60 * 60
FAILURE = 'Activation code is invalid or unavailable'
_CODE = re.compile(r'[A-Za-z0-9_-]{43}\Z')
_SCHEMA = (
    '''CREATE TABLE IF NOT EXISTS auth_account_provisioning(
        actor_id TEXT PRIMARY KEY REFERENCES auth_users(actor_id),
        person_id TEXT UNIQUE NOT NULL REFERENCES catalog_records(id),
        department_id TEXT NOT NULL REFERENCES catalog_records(id),
        state TEXT NOT NULL CHECK(state IN ('pending_activation','activated')),
        created_at TEXT NOT NULL,
        created_by TEXT NOT NULL REFERENCES actors(id),
        activated_at TEXT
    )''',
    '''CREATE TABLE IF NOT EXISTS auth_activation_tokens(
        token_hash TEXT PRIMARY KEY,
        actor_id TEXT NOT NULL REFERENCES auth_users(actor_id),
        user_revision INTEGER NOT NULL,
        issued_at REAL NOT NULL,
        expires_at REAL NOT NULL CHECK(expires_at > issued_at AND expires_at <= issued_at + 86400),
        issued_by TEXT NOT NULL REFERENCES actors(id),
        revoked_at REAL,
        revoked_reason TEXT,
        consumed_at REAL
    )''',
    '''CREATE UNIQUE INDEX IF NOT EXISTS auth_activation_one_live_token
        ON auth_activation_tokens(actor_id)
        WHERE revoked_at IS NULL AND consumed_at IS NULL''',
)


def _has_table(c, name):
    return bool(auth._authority_read(c, 'SELECT 1 FROM sqlite_master WHERE type=? AND name=?',
                                     ('table', name)))


def ensure_schema(c):
    """Add tables only inside an explicitly requested management operation.

    Individual executes deliberately preserve the caller's transaction; using
    executescript here would commit a partially completed bulk operation.
    """
    auth.guard(c)
    for statement in _SCHEMA:
        c.execute(statement)


def is_pending(c, actor_id):
    if not _has_table(c, 'auth_account_provisioning'):
        return False
    return bool(auth._authority_read(c, '''SELECT 1 FROM auth_account_provisioning
        WHERE actor_id=? AND state='pending_activation' ''', (actor_id,)))


def revoke_tokens(c, actor_id, reason, instant=None):
    """Transaction-local hook for lock, password, expiry, and restore changes."""
    if not _has_table(c, 'auth_activation_tokens'):
        return 0
    instant = datetime.now(timezone.utc).timestamp() if instant is None else instant
    return c.execute('''UPDATE auth_activation_tokens SET revoked_at=?,revoked_reason=?
        WHERE actor_id=? AND revoked_at IS NULL AND consumed_at IS NULL''',
        (instant, reason, actor_id)).rowcount


def _account_valid(row, instant):
    if not row or not row['active'] or not row['actor_active']:
        return False
    if not row['valid_until']:
        return True
    try:
        expiry = datetime.fromisoformat(row['valid_until'])
        return expiry.tzinfo is not None and expiry.timestamp() > instant
    except (ValueError, TypeError, OverflowError):
        return False


class AccountActivation:
    def __init__(self, authentication):
        self.auth = authentication
        self.db_path = authentication.db_path
        self.clock = authentication.clock

    def _instant(self):
        instant = self.clock()
        if not isinstance(instant, (int, float)) or not math.isfinite(instant):
            raise Error('Activation service clock unavailable', 503)
        return instant

    @staticmethod
    def _account(c, actor_id):
        return c.execute('''SELECT u.*,a.active actor_active,p.state
            FROM auth_users u JOIN actors a ON a.id=u.actor_id
            JOIN auth_account_provisioning p ON p.actor_id=u.actor_id
            WHERE u.actor_id=?''', (actor_id,)).fetchone()

    def manage(self, operator, action, payload):
        if action not in ('issue', 'reissue', 'revoke'):
            raise Error('Unknown activation operation', 404)
        if not isinstance(payload, dict):
            raise Error('Activation payload required')
        allowed = {'actor_id', 'expected_revision', 'request_key', 'reason',
                   'operational_ack', 'simulation_ack', 'ttl_seconds'}
        if set(payload) - allowed:
            raise Error('Unexpected activation fields')
        aid = identifier(payload.get('actor_id'), 'actor_id')
        key = identifier(payload.get('request_key'), 'request_key')
        required(payload, 'reason')
        if type(payload.get('expected_revision')) is not int or payload['expected_revision'] < 1:
            raise Error('Exact current account revision required')
        ttl = payload.get('ttl_seconds', MAX_TTL_SECONDS)
        if type(ttl) is not int or not 1 <= ttl <= MAX_TTL_SECONDS:
            raise Error('Activation lifetime must be 1–86400 seconds')
        if action == 'revoke' and 'ttl_seconds' in payload:
            raise Error('Revocation does not accept an activation lifetime')
        digest = fingerprint(['AUTH_ACTIVATION_' + action, payload])
        with connect(self.db_path) as c:
            c.execute('BEGIN IMMEDIATE')
            auth.actor(c, operator, 'auth_manage')
            if not auth.has_global_permission(c, operator, 'auth_manage'):
                raise Error('Global account administration grant required', 403)
            auth.check_write(c, payload)
            from .owner import protect_owner_account
            protect_owner_account(c, operator, aid)
            ensure_schema(c)
            receipt = c.execute('''SELECT * FROM mutation_receipts
                WHERE actor_id=? AND request_key=?''', (operator, key)).fetchone()
            if receipt:
                if receipt['request_hash'] != digest:
                    raise Error('Request key already used for different account payload', 409)
                # Idempotence never reproduces a secret, including after expiry,
                # revocation, consumption, or a lost first HTTP response.
                return {**json.loads(receipt['result_json']), 'replayed': True}
            target = self._account(c, aid)
            if not target or target['state'] != 'pending_activation':
                raise Error('A pending account must be explicitly selected', 409)
            if target['revision'] != payload['expected_revision']:
                raise Error('Account changed; reload before writing', 409)
            instant = self._instant()
            if action != 'revoke' and not _account_valid(target, instant):
                raise Error('Pending account is locked or expired', 409)
            existing = c.execute('''SELECT 1 FROM auth_activation_tokens
                WHERE actor_id=? AND revoked_at IS NULL AND consumed_at IS NULL
                AND expires_at>? AND user_revision=?''',
                (aid, instant, target['revision'])).fetchone()
            if action == 'issue' and existing:
                raise Error('A code is already outstanding; explicitly reissue or revoke it', 409)
            # Also clears expired or revision-invalid records before replacing
            # the unique live-token slot. No secret survives in a receipt.
            revoked = revoke_tokens(c, aid, 'admin_' + action, instant)
            revision = target['revision'] + 1
            c.execute('UPDATE auth_users SET revision=? WHERE actor_id=?', (revision, aid))
            c.execute('DELETE FROM auth_sessions WHERE actor_id=?', (aid,))
            result = {'actor_id': aid, 'action': action, 'state': 'pending_activation',
                      'revision': revision}
            code = None
            if action == 'revoke':
                result.update(revoked=True, revoked_count=revoked)
            else:
                code = secrets.token_urlsafe(32)
                expires = instant + ttl
                c.execute('''INSERT INTO auth_activation_tokens
                    (token_hash,actor_id,user_revision,issued_at,expires_at,issued_by)
                    VALUES(?,?,?,?,?,?)''',
                    (auth.Auth.token_hash(code), aid, revision, instant, expires, operator))
                result.update(activation_expires_at=datetime.fromtimestamp(expires, timezone.utc).isoformat(),
                              code_omitted=True)
            audit(c, operator, 'AUTH_ACTIVATION_' + action.upper(), aid, None,
                  {**result, 'reason': payload['reason']})
            c.execute('INSERT INTO mutation_receipts VALUES(?,?,?,?,?)',
                      (operator, key, digest, js(result), now()))
            if code is not None:
                return {**result, 'code_omitted': False, 'code': code}
            return result

    def _anonymous_session(self, c, token, csrf, instant):
        auth.anonymous_challenge.require(c, token, csrf, instant)

    def _rate_limit(self, c, code, peer, instant):
        # Separate peer and code buckets stop rotating codes and distributed
        # guessing respectively. Prefixes cannot collide with login limits.
        buckets = (('activation:peer:' + hashlib.sha256(str(peer).encode()).hexdigest(), 30),
                   ('activation:code:' + hashlib.sha256(code.encode(errors='replace')).hexdigest(), 5))
        for bucket, limit in buckets:
            row = c.execute('SELECT * FROM auth_attempts WHERE bucket=?', (bucket,)).fetchone()
            if row and row['window_start'] + 900 > instant:
                if row['attempts'] >= limit:
                    raise Error('Too many activation attempts; try later', 429)
                c.execute('UPDATE auth_attempts SET attempts=attempts+1 WHERE bucket=?', (bucket,))
            else:
                c.execute('INSERT OR REPLACE INTO auth_attempts VALUES(?,?,1)', (bucket, instant))

    def activate(self, session_token, csrf, code, password, peer):
        # CSRF and persistent throttling are committed independently so invalid
        # codes/passwords and the final transaction rollback cannot reset limits.
        safe_code = code if isinstance(code, str) and len(code) <= 256 else ''
        with connect(self.db_path) as c:
            c.execute('BEGIN IMMEDIATE')
            auth.guard(c)
            instant = self._instant()
            self._anonymous_session(c, session_token, csrf, instant)
            self._rate_limit(c, safe_code, peer, instant)
        if not _CODE.fullmatch(safe_code):
            raise Error(FAILURE, 400)
        # The same expensive hash runs for unknown, expired, locked, revoked,
        # revision-invalid and previously consumed well-formed codes.
        try:
            encoded = auth.hash_password(password)
        except UnicodeError:
            raise Error('Password must contain valid Unicode text')
        code_hash = auth.Auth.token_hash(safe_code)
        with connect(self.db_path) as c:
            c.execute('BEGIN IMMEDIATE')
            auth.guard(c)
            instant = self._instant()
            self._anonymous_session(c, session_token, csrf, instant)
            if not _has_table(c, 'auth_activation_tokens') or not _has_table(c, 'auth_account_provisioning'):
                raise Error(FAILURE, 400)
            token = c.execute('SELECT * FROM auth_activation_tokens WHERE token_hash=?',
                              (code_hash,)).fetchone()
            target = self._account(c, token['actor_id']) if token else None
            if (not token or token['revoked_at'] is not None or token['consumed_at'] is not None
                    or token['expires_at'] <= instant or token['issued_at'] > instant
                    or not _account_valid(target, instant) or target['state'] != 'pending_activation'
                    or target['revision'] != token['user_revision']):
                raise Error(FAILURE, 400)
            aid = target['actor_id']
            consumed = c.execute('''UPDATE auth_activation_tokens SET consumed_at=?
                WHERE token_hash=? AND consumed_at IS NULL AND revoked_at IS NULL''',
                (instant, code_hash)).rowcount
            if consumed != 1:
                raise Error(FAILURE, 400)
            c.execute('''UPDATE auth_users SET password_hash=?,revision=revision+1
                WHERE actor_id=?''', (encoded, aid))
            c.execute('''UPDATE auth_account_provisioning SET state='activated',activated_at=?
                WHERE actor_id=?''', (datetime.fromtimestamp(instant, timezone.utc).isoformat(), aid))
            revoke_tokens(c, aid, 'activated', instant)
            c.execute('DELETE FROM auth_sessions WHERE actor_id=?', (aid,))
            auth.clear_login_attempts(c, target['username'])
            audit(c, aid, 'AUTH_ACCOUNT_ACTIVATED', aid, None,
                  {'activated': True, 'grants_created': False, 'session_created': False})
            return {'activated': True, 'login_required': True}
