"""Signed, short-lived anonymous CSRF challenges, not account credentials.

Issuance stores no per-request state. Only successful login consumes a proof;
that record shares the login transaction and expires with the signed challenge.
"""
import base64
import hashlib
import hmac
import math
import re
import secrets
import sqlite3
import struct

from .service import Error

PREFIX = 'ac1.'
LIFETIME = 600
_TOKEN = re.compile(r'ac1\.[A-Za-z0-9_-]{54}\.[A-Za-z0-9_-]{43}\Z')
_LEGACY = re.compile(r'[A-Za-z0-9_-]{43}\Z')
_SIGN = b'cmms-anonymous-challenge-v1\x00'
_CSRF = b'cmms-anonymous-csrf-v1\x00'
_TABLES = {'auth_anonymous_state', 'auth_anonymous_consumed'}


def _encode(raw):
    return base64.urlsafe_b64encode(raw).rstrip(b'=').decode('ascii')


def _instant(value):
    if not isinstance(value, (int, float)) or isinstance(value, bool) or not math.isfinite(value) or not 0 <= value <= 253402300799:
        raise Error('Anonymous challenge clock unavailable', 503)
    return value


def _state(c, create=False):
    """Never commits the caller. A partial/corrupt installation fails closed."""
    try:
        present = {r[0] for r in c.execute("SELECT name FROM sqlite_master WHERE type='table' AND name IN (?,?)", tuple(sorted(_TABLES)))}
        if not present and create:
            if not c.in_transaction:
                c.execute('BEGIN IMMEDIATE')
            # Another connection may have initialized while we waited for the writer.
            present = {r[0] for r in c.execute("SELECT name FROM sqlite_master WHERE type='table' AND name IN (?,?)", tuple(sorted(_TABLES)))}
            if not present:
                c.execute('CREATE TABLE auth_anonymous_state(id INTEGER PRIMARY KEY CHECK(id=1),secret BLOB NOT NULL,retired_before REAL NOT NULL)')
                c.execute('CREATE TABLE auth_anonymous_consumed(token_hash TEXT PRIMARY KEY,expires REAL NOT NULL)')
                c.execute('CREATE INDEX auth_anonymous_consumed_expiry ON auth_anonymous_consumed(expires)')
                c.execute('INSERT INTO auth_anonymous_state VALUES(1,?,0)', (secrets.token_bytes(32),))
                present = _TABLES
        if not present:
            return None
        if present != _TABLES:
            raise Error('Anonymous challenge state unavailable', 503)
        rows = c.execute('SELECT id,secret,retired_before FROM auth_anonymous_state LIMIT 2').fetchall()
        if len(rows) != 1 or rows[0][0] != 1 or not isinstance(rows[0][1], bytes) or len(rows[0][1]) != 32:
            raise Error('Anonymous challenge state unavailable', 503)
        retired = rows[0][2]
        if not isinstance(retired, (int, float)) or not math.isfinite(retired) or not 0 <= retired <= 253402300799:
            raise Error('Anonymous challenge state unavailable', 503)
        # Verify the consumption schema before returning an issuing key.
        c.execute('SELECT token_hash,expires FROM auth_anonymous_consumed LIMIT 0')
        return rows[0][1], retired
    except sqlite3.DatabaseError as error:
        raise Error('Anonymous challenge state unavailable', 503) from error


def issue(c, instant):
    instant = _instant(instant)
    secret, retired = _state(c, create=True)
    if math.floor(instant * 1000) / 1000 + LIFETIME <= retired:
        raise Error('Anonymous challenge clock unavailable', 503)
    raw = struct.pack('>Q', math.floor(instant * 1000)) + secrets.token_bytes(32)
    token = PREFIX + _encode(raw) + '.' + _encode(hmac.digest(secret, _SIGN + raw, 'sha256'))
    return token, _session(token, raw, secret)


def _session(token, raw, secret):
    created = struct.unpack('>Q', raw[:8])[0] / 1000
    return {'token_hash': hashlib.sha256(token.encode('ascii')).hexdigest(), 'actor_id': None,
            'csrf': _encode(hmac.digest(secret, _CSRF + raw, 'sha256')),
            'created': created, 'last_seen': created, 'expires': created + LIFETIME, 'user_revision': None}


def verify(c, token, instant):
    instant = _instant(instant)
    if not isinstance(token, str) or len(token) != 102 or not _TOKEN.fullmatch(token):
        return None
    _, payload, tag = token.split('.')
    raw = base64.b64decode(payload + '==', altchars=b'-_', validate=True)
    signature = base64.b64decode(tag + '=', altchars=b'-_', validate=True)
    if _encode(raw) != payload or _encode(signature) != tag:
        return None
    created = struct.unpack('>Q', raw[:8])[0] / 1000
    if not created <= instant < created + LIFETIME:
        return None
    state = _state(c)
    if state is None:
        return None
    secret, retired = state
    if created + LIFETIME <= retired or not hmac.compare_digest(signature, hmac.digest(secret, _SIGN + raw, 'sha256')):
        return None
    current = _session(token, raw, secret)
    if c.execute('SELECT 1 FROM auth_anonymous_consumed WHERE token_hash=?', (current['token_hash'],)).fetchone():
        return None
    return current


def require(c, token, csrf, instant):
    """Shared login/activation check; signed cookies never fall back to DB proof."""
    instant = _instant(instant)
    row = None
    if isinstance(token, str) and token.startswith(PREFIX):
        row = verify(c, token, instant)
    elif isinstance(token, str) and _LEGACY.fullmatch(token):
        row = c.execute('SELECT * FROM auth_sessions WHERE token_hash=?',
                        (hashlib.sha256(token.encode('ascii')).hexdigest(),)).fetchone()
    if (not row or row['actor_id'] is not None or row['expires'] <= instant or
            not isinstance(csrf, str) or len(csrf) != 43 or not hmac.compare_digest(
                csrf.encode('utf-8', errors='replace'), row['csrf'].encode('utf-8'))):
        raise Error('Session CSRF check failed', 403)
    return row


def consume(c, token, csrf, instant):
    if not c.in_transaction:
        raise Error('Anonymous consumption requires a transaction', 503)
    row = require(c, token, csrf, instant)
    if token.startswith(PREFIX):
        removed = c.execute('DELETE FROM auth_anonymous_consumed WHERE expires<=?', (instant,)).rowcount
        if removed:
            # Deleted consumption hashes must never revive after clock rollback.
            # Only already-expired proofs retire; no bootstrap writes are needed.
            c.execute('UPDATE auth_anonymous_state SET retired_before=MAX(retired_before,?) WHERE id=1', (instant,))
        c.execute('INSERT INTO auth_anonymous_consumed VALUES(?,?)', (row['token_hash'], row['expires']))
    else:
        c.execute('DELETE FROM auth_sessions WHERE token_hash=?', (row['token_hash'],))


def invalidate(c):
    """Restore hook: call beside session deletion, inside the restore transaction.

    Legacy snapshots stay lazy. Rotating an existing key invalidates proofs from
    the snapshot and current database without copying either database's key.
    """
    if _state(c) is None:
        return
    if not c.in_transaction:
        c.execute('BEGIN IMMEDIATE')
    _state(c)
    c.execute('UPDATE auth_anonymous_state SET secret=?,retired_before=0 WHERE id=1', (secrets.token_bytes(32),))
    c.execute('DELETE FROM auth_anonymous_consumed')
