"""Activation security checks using only isolated, synthetic operational DBs."""
import json
import secrets
import shutil
import tempfile
import threading
import time
import unittest
from datetime import datetime, timezone
from pathlib import Path
from unittest.mock import patch

from cmms import auth
from cmms.account_activation import (AccountActivation, FAILURE, MAX_TTL_SECONDS,
                                     UNUSABLE_PASSWORD_HASH, ensure_schema,
                                     is_pending, revoke_tokens)
from cmms.clean import create_empty
from cmms.db import connect, js, now, verify_audit
from cmms.service import Error


class AccountActivationTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.base = tempfile.TemporaryDirectory(prefix='CMMS_ACTIVATION_FIXTURE_')
        cls.template = Path(cls.base.name) / 'template.sqlite3'
        create_empty(cls.template, operational=True)
        cls.password = secrets.token_urlsafe(32)
        cls.admin = auth.Auth(cls.template).bootstrap_admin(
            'qa-activation-admin', 'QA synthetic administrator', cls.password)['actor_id']
        with connect(cls.template) as c:
            cls.encoded = c.execute('SELECT password_hash FROM auth_users').fetchone()[0]

    @classmethod
    def tearDownClass(cls):
        cls.base.cleanup()

    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(prefix='CMMS_ACTIVATION_FIXTURE_')
        self.addCleanup(self.temp.cleanup)
        self.db = Path(self.temp.name) / 'cmms.sqlite3'
        shutil.copyfile(self.template, self.db)
        self.instant = time.time()
        self.auth = auth.Auth(self.db, clock=lambda: self.instant)
        self.activation = AccountActivation(self.auth)
        self.aid = 'QA-PENDING'
        with connect(self.db) as c:
            ensure_schema(c)
            c.execute('''INSERT INTO catalog_records(id,kind,name,data_json)
                         VALUES('QA-DEP','department','QA department','{}')''')
            c.execute('''INSERT INTO catalog_records(id,kind,name,department_id,data_json)
                         VALUES('QA-PERSON','person','QA person','QA-DEP','{}')''')
            c.execute('INSERT INTO actors VALUES(?,?,?,?,?,1,0)',
                      (self.aid, 'QA synthetic pending person', 'viewer', None, None))
            c.execute('INSERT INTO auth_users VALUES(?,?,?,1,NULL,1)',
                      (self.aid, 'qa-pending-person', UNUSABLE_PASSWORD_HASH))
            c.execute('''INSERT INTO auth_account_provisioning VALUES(?,?,?,
                         'pending_activation',?,?,NULL)''',
                      (self.aid, 'QA-PERSON', 'QA-DEP', now(), self.admin))
        self.token, self.session = self.auth.challenge(None)

    def fails(self, fn, status, message=None):
        with self.assertRaises(Error) as raised:
            fn()
        self.assertEqual(raised.exception.status, status)
        if message is not None:
            self.assertEqual(str(raised.exception), message)

    def payload(self, **changes):
        with connect(self.db) as c:
            revision = c.execute('SELECT revision FROM auth_users WHERE actor_id=?',
                                 (self.aid,)).fetchone()[0]
        return {'actor_id': self.aid, 'expected_revision': revision,
                'request_key': 'QA-' + secrets.token_hex(8),
                'reason': 'QA explicit issue to selected synthetic person',
                'operational_ack': True, **changes}

    def issue(self, **changes):
        return self.activation.manage(self.admin, 'issue', self.payload(**changes))

    def activate(self, code, password=None, **changes):
        data = {'session_token': self.token, 'csrf': self.session['csrf'],
                'code': code, 'password': self.password if password is None else password,
                'peer': '127.0.0.1', **changes}
        return self.activation.activate(**data)

    def test_schema_is_lazy_idempotent_and_preserves_outer_transaction(self):
        pristine = Path(self.temp.name) / 'pristine.sqlite3'
        report = create_empty(pristine, operational=True)
        self.assertEqual(report['tables'], 60)
        with connect(pristine) as c:
            self.assertFalse(is_pending(c, 'QA-ABSENT'))
            self.assertEqual(revoke_tokens(c, 'QA-ABSENT', 'QA'), 0)
            c.execute('BEGIN IMMEDIATE')
            ensure_schema(c)
            ensure_schema(c)
            c.execute("INSERT INTO registry_meta VALUES('qa-uncommitted','1')")
            c.rollback()
            self.assertFalse(c.execute("SELECT 1 FROM sqlite_master WHERE name='auth_account_provisioning'").fetchone())
            self.assertFalse(c.execute("SELECT 1 FROM registry_meta WHERE key='qa-uncommitted'").fetchone())

    def test_issue_stores_hash_only_and_replay_never_reproduces_secret(self):
        payload = self.payload()
        first = self.activation.manage(self.admin, 'issue', payload)
        self.assertRegex(first['code'], r'^[A-Za-z0-9_-]{43}$')
        self.assertFalse(first['code_omitted'])
        self.assertEqual(first['revision'], 2)
        replay = AccountActivation(self.auth).manage(self.admin, 'issue', payload)
        self.assertNotIn('code', replay)
        self.assertTrue(replay['code_omitted'])
        self.assertTrue(replay['replayed'])
        with connect(self.db) as c:
            row = c.execute('SELECT * FROM auth_activation_tokens').fetchone()
            self.assertEqual(row['token_hash'], auth.Auth.token_hash(first['code']))
            self.assertLessEqual(row['expires_at'] - row['issued_at'], MAX_TTL_SECONDS)
            for table in ('audit', 'mutation_receipts', 'auth_activation_tokens'):
                content = json.dumps([dict(r) for r in c.execute('SELECT * FROM ' + table)])
                self.assertNotIn(first['code'], content)
                self.assertNotIn(self.password, content)
            self.assertTrue(verify_audit(c)['valid'])
            self.assertEqual(c.execute('SELECT count(*) FROM auth_activation_tokens').fetchone()[0], 1)

    def test_admin_exact_ack_reason_target_revision_and_payload_required(self):
        for changes in ({'operational_ack': False}, {'simulation_ack': True},
                        {'reason': ''}, {'reason': None}, {'expected_revision': True},
                        {'expected_revision': 0}, {'password': self.password},
                        {'code': secrets.token_urlsafe(32)}):
            with self.subTest(fields=list(changes)):
                self.fails(lambda: self.issue(**changes), 422)
        self.fails(lambda: self.issue(expected_revision=99), 409)
        self.fails(lambda: self.issue(actor_id=self.admin), 409)
        self.fails(lambda: self.issue(actor_id='QA-MISSING'), 409)
        self.fails(lambda: self.activation.manage(self.admin, 'other', self.payload()), 404)
        self.fails(lambda: self.activation.manage(self.admin, 'issue', []), 422)

    def test_admin_authority_rechecked_even_on_receipt_replay(self):
        payload = self.payload()
        self.activation.manage(self.admin, 'issue', payload)
        with connect(self.db) as c:
            c.execute('UPDATE department_grants SET revoked=1 WHERE actor_id=?', (self.admin,))
        self.fails(lambda: self.activation.manage(self.admin, 'issue', payload), 403)

    def test_request_key_cannot_be_reused_with_other_payload(self):
        payload = self.payload()
        self.activation.manage(self.admin, 'issue', payload)
        self.fails(lambda: self.activation.manage(self.admin, 'issue',
                                                 {**payload, 'reason': 'Changed purpose'}), 409)
        self.fails(lambda: self.activation.manage(self.admin, 'reissue', payload), 409)

    def test_scoped_account_management_is_not_global_authority(self):
        with connect(self.db) as c:
            c.execute("UPDATE department_grants SET department_id='QA-DEP' WHERE actor_id=?", (self.admin,))
        self.fails(self.issue, 403)

    def test_site_scoped_account_management_is_not_global_authority(self):
        with connect(self.db) as c:
            c.execute("UPDATE auth_grant_details SET site='QA-SITE'")
        self.fails(self.issue, 403)

    def test_ttl_is_finite_positive_integer_and_bounded(self):
        for value in (None, True, 0, -1, 86401, 1.5, float('inf'), float('nan'), '3600'):
            with self.subTest(value_type=type(value).__name__):
                self.fails(lambda: self.issue(ttl_seconds=value), 422)
        result = self.issue(ttl_seconds=1)
        self.assertAlmostEqual(datetime.fromisoformat(result['activation_expires_at']).timestamp(),
                               self.instant + 1, places=5)

    def test_existing_code_requires_explicit_reissue(self):
        first = self.issue()
        self.fails(self.issue, 409)
        replacement = self.activation.manage(self.admin, 'reissue', self.payload())
        self.assertNotEqual(first['code'], replacement['code'])
        self.assertEqual(replacement['revision'], 3)
        with patch.object(auth, 'hash_password', return_value=self.encoded):
            self.fails(lambda: self.activate(first['code']), 400, FAILURE)
        self.assertTrue(self.activate(replacement['code'])['activated'])

    def test_revoke_invalidates_and_is_idempotent_without_secret(self):
        issued = self.issue()
        payload = self.payload()
        result = self.activation.manage(self.admin, 'revoke', payload)
        self.assertTrue(result['revoked'])
        self.assertEqual(result['revoked_count'], 1)
        self.assertNotIn('code', result)
        self.assertTrue(self.activation.manage(self.admin, 'revoke', payload)['replayed'])
        with patch.object(auth, 'hash_password', return_value=self.encoded):
            self.fails(lambda: self.activate(issued['code']), 400, FAILURE)

    def test_revocation_hook_is_transaction_local_and_does_not_change_pending_state(self):
        issued = self.issue()
        with connect(self.db) as c:
            self.assertEqual(revoke_tokens(c, self.aid, 'password'), 1)
            self.assertTrue(is_pending(c, self.aid))
        with patch.object(auth, 'hash_password', return_value=self.encoded):
            self.fails(lambda: self.activate(issued['code']), 400, FAILURE)

    def test_locked_and_expired_pending_accounts_cannot_issue_but_can_revoke(self):
        for column, value in (('active', 0), ('valid_until', '2000-01-01T00:00:00+00:00')):
            with connect(self.db) as c:
                c.execute('UPDATE auth_users SET ' + column + '=? WHERE actor_id=?', (value, self.aid))
            self.fails(self.issue, 409)
            self.assertTrue(self.activation.manage(self.admin, 'revoke', self.payload())['revoked'])
            with connect(self.db) as c:
                c.execute('UPDATE auth_users SET active=1,valid_until=NULL WHERE actor_id=?', (self.aid,))
        with connect(self.db) as c:
            c.execute('UPDATE actors SET active=0 WHERE id=?', (self.aid,))
        self.fails(self.issue, 409)

    def test_activation_sets_scrypt_and_state_without_grants_identity_or_session(self):
        issued = self.issue()
        password = ' QA Unicode mật khẩu dài 2026 '
        result = self.activate(issued['code'], password)
        self.assertEqual(result, {'activated': True, 'login_required': True})
        with connect(self.db) as c:
            row = c.execute('SELECT * FROM auth_users WHERE actor_id=?', (self.aid,)).fetchone()
            self.assertTrue(row['password_hash'].startswith('scrypt$131072$8$1$'))
            self.assertTrue(auth.verify_password(password, row['password_hash']))
            self.assertFalse(auth.verify_password(password.strip(), row['password_hash']))
            self.assertEqual(row['revision'], 3)
            self.assertFalse(is_pending(c, self.aid))
            self.assertEqual(c.execute('SELECT state FROM auth_account_provisioning').fetchone()[0], 'activated')
            self.assertEqual(c.execute('SELECT count(*) FROM department_grants WHERE actor_id=?', (self.aid,)).fetchone()[0], 0)
            self.assertEqual(c.execute('SELECT count(*) FROM actor_identities WHERE actor_id=?', (self.aid,)).fetchone()[0], 0)
            self.assertEqual(c.execute('SELECT count(*) FROM auth_sessions WHERE actor_id=?', (self.aid,)).fetchone()[0], 0)
            self.assertTrue(verify_audit(c)['valid'])
        self.assertIsNone(self.auth.session(self.token, False)['actor_id'])
        self.fails(self.issue, 409)

    def test_activation_is_one_use_and_receipt_cannot_recover_consumed_secret(self):
        payload = self.payload()
        issued = self.activation.manage(self.admin, 'issue', payload)
        self.activate(issued['code'])
        with patch.object(auth, 'hash_password', return_value=self.encoded):
            self.fails(lambda: self.activate(issued['code']), 400, FAILURE)
        self.assertNotIn('code', self.activation.manage(self.admin, 'issue', payload))

    def test_current_anonymous_csrf_is_mandatory(self):
        issued = self.issue()
        for changes in ({'session_token': None}, {'session_token': secrets.token_urlsafe(32)},
                        {'csrf': None}, {'csrf': 'incorrect'}, {'csrf': 'không phải mã'}):
            with self.subTest(fields=list(changes)):
                self.fails(lambda: self.activate(issued['code'], **changes), 403)
        signed_token, signed = self.auth.login(self.token, self.session['csrf'],
                                              'qa-activation-admin', self.password, '127.0.0.1')
        self.fails(lambda: self.activate(issued['code'], session_token=signed_token,
                                        csrf=signed['csrf']), 403)

    def test_expired_anonymous_session_is_rejected(self):
        issued = self.issue()
        self.instant += 601
        self.fails(lambda: self.activate(issued['code']), 403)

    def test_password_policy_does_not_consume_token(self):
        issued = self.issue()
        for value in ('x' * 14, 'x' * 257, None, 123):
            self.fails(lambda: self.activation.activate(self.token, self.session['csrf'],
                                                        issued['code'], value, '127.0.0.1'), 422)
        self.assertTrue(self.activate(issued['code'], 'x' * 15)['activated'])

    def test_maximum_length_password_is_accepted(self):
        issued = self.issue()
        self.assertTrue(self.activate(issued['code'], '界' * 256)['activated'])

    def test_malformed_code_and_unicode_fail_closed_without_consumption(self):
        issued = self.issue()
        for value in (None, 'x' * 42, 'x' * 44, 'x' * 257, '\ud800'):
            self.fails(lambda: self.activate(value), 400, FAILURE)
        self.fails(lambda: self.activate(issued['code'], '\ud800' * 15), 422)
        with connect(self.db) as c:
            self.assertTrue(is_pending(c, self.aid))
            self.assertIsNone(c.execute('SELECT consumed_at FROM auth_activation_tokens').fetchone()[0])

    def test_hash_busy_does_not_consume_code(self):
        issued = self.issue()
        with patch.object(auth, 'hash_password', side_effect=Error('Authentication busy; try again shortly', 429)):
            self.fails(lambda: self.activate(issued['code']), 429)
        self.assertTrue(self.activate(issued['code'])['activated'])

    def test_pending_blocks_actor_session_and_login_even_with_grant_and_hash(self):
        with connect(self.db) as c:
            c.execute('INSERT INTO department_grants VALUES(?,?,?,?,?,?,0)',
                      ('QA-PREASSIGNED-GRANT', self.aid, 'QA-DEP', js(['read']), now(), None))
            c.execute('INSERT INTO auth_grant_details VALUES(?,?,?,?)',
                      ('QA-PREASSIGNED-GRANT', 'viewer', None, None))
            # A historical/manual password or preassigned grant must never
            # bypass the explicit pending state.
            c.execute('UPDATE auth_users SET password_hash=? WHERE actor_id=?', (self.encoded, self.aid))
            forged_token, _ = self.auth.issue(c, self.aid, 1)
            self.fails(lambda: auth.actor(c, self.aid), 403)
        self.assertIsNone(self.auth.session(forged_token, False))
        self.fails(lambda: self.auth.session(forged_token), 401)
        with patch.object(auth, 'derive', wraps=auth.derive) as derived:
            self.fails(lambda: self.auth.login(self.token, self.session['csrf'],
                                               'qa-pending-person', self.password, '127.0.0.1'), 401)
            self.assertEqual(derived.call_count, 1)

    def test_pending_password_action_is_rejected_before_hashing(self):
        self.issue()
        with patch.object(auth, 'hash_password', side_effect=AssertionError('Pending reset must not hash')):
            self.fails(lambda: self.auth.manage(self.admin, 'password',
                                                self.payload(password=self.password)), 409)
        with connect(self.db) as c:
            self.assertEqual(c.execute('SELECT password_hash FROM auth_users WHERE actor_id=?',
                                       (self.aid,)).fetchone()[0], UNUSABLE_PASSWORD_HASH)
            self.assertTrue(is_pending(c, self.aid))

    def test_enable_unlocks_but_cannot_bypass_pending_activation(self):
        issued = self.issue()
        self.auth.manage(self.admin, 'disable', self.payload())
        self.auth.manage(self.admin, 'enable', self.payload())
        with connect(self.db) as c:
            target = c.execute('SELECT * FROM auth_users WHERE actor_id=?', (self.aid,)).fetchone()
            self.assertEqual(target['active'], 1)
            self.assertEqual(target['password_hash'], UNUSABLE_PASSWORD_HASH)
            self.assertTrue(is_pending(c, self.aid))
            self.assertEqual(c.execute('SELECT revoked_reason FROM auth_activation_tokens').fetchone()[0],
                             'account_disable')
        with patch.object(auth, 'hash_password', return_value=self.encoded):
            self.fails(lambda: self.activate(issued['code']), 400, FAILURE)
        self.fails(lambda: self.auth.login(self.token, self.session['csrf'],
                                           'qa-pending-person', self.password, '127.0.0.1'), 401)

    def test_expiry_change_revokes_outstanding_code(self):
        issued = self.issue()
        expires = datetime.fromtimestamp(time.time() + 7200, timezone.utc).isoformat()
        self.auth.manage(self.admin, 'expiry', self.payload(valid_until=expires))
        with connect(self.db) as c:
            self.assertEqual(c.execute('SELECT revoked_reason FROM auth_activation_tokens').fetchone()[0],
                             'account_expiry')
            self.assertTrue(is_pending(c, self.aid))
        with patch.object(auth, 'hash_password', return_value=self.encoded):
            self.fails(lambda: self.activate(issued['code']), 400, FAILURE)

    def test_existing_active_password_reset_revokes_any_stale_activation_token(self):
        self.issue()
        # Existing activated accounts retain the existing reset path. A token
        # left by historical data cannot survive any credential mutation.
        with connect(self.db) as c:
            c.execute("UPDATE auth_account_provisioning SET state='activated'")
        new_password = secrets.token_urlsafe(32)
        self.auth.manage(self.admin, 'password', self.payload(password=new_password))
        with connect(self.db) as c:
            self.assertEqual(c.execute('SELECT revoked_reason FROM auth_activation_tokens').fetchone()[0],
                             'account_password')
            row = c.execute('SELECT password_hash FROM auth_users WHERE actor_id=?', (self.aid,)).fetchone()
            self.assertTrue(auth.verify_password(new_password, row[0]))

    def test_unknown_expired_locked_and_changed_codes_fail_generically(self):
        issued = self.issue(ttl_seconds=100)
        with patch.object(auth, 'hash_password', return_value=self.encoded) as hashed:
            self.fails(lambda: self.activate(secrets.token_urlsafe(32)), 400, FAILURE)
            with connect(self.db) as c:
                c.execute('UPDATE auth_users SET active=0 WHERE actor_id=?', (self.aid,))
            self.fails(lambda: self.activate(issued['code']), 400, FAILURE)
            with connect(self.db) as c:
                c.execute('UPDATE auth_users SET active=1,revision=revision+1 WHERE actor_id=?', (self.aid,))
            self.fails(lambda: self.activate(issued['code']), 400, FAILURE)
            with connect(self.db) as c:
                c.execute('UPDATE auth_users SET revision=revision-1 WHERE actor_id=?', (self.aid,))
            self.instant += 100
            self.fails(lambda: self.activate(issued['code']), 400, FAILURE)
            self.assertEqual(hashed.call_count, 4)

    def test_nonpending_account_cannot_be_activated_even_with_live_token(self):
        issued = self.issue()
        with connect(self.db) as c:
            c.execute("UPDATE auth_account_provisioning SET state='activated'")
        with patch.object(auth, 'hash_password', return_value=self.encoded):
            self.fails(lambda: self.activate(issued['code']), 400, FAILURE)

    def test_code_limit_persists_across_instances(self):
        unknown = secrets.token_urlsafe(32)
        with patch.object(auth, 'hash_password', return_value=self.encoded):
            for _ in range(5):
                self.fails(lambda: self.activate(unknown), 400, FAILURE)
            replacement = AccountActivation(auth.Auth(self.db, clock=lambda: self.instant))
            self.fails(lambda: replacement.activate(self.token, self.session['csrf'], unknown,
                                                    self.password, '127.0.0.2'), 429)
        with connect(self.db) as c:
            self.assertNotIn(unknown, js([dict(r) for r in c.execute('SELECT * FROM auth_attempts')]))

    def test_peer_limit_prevents_rotating_codes_and_expires(self):
        with patch.object(auth, 'hash_password', return_value=self.encoded):
            for _ in range(30):
                self.fails(lambda: self.activate(secrets.token_urlsafe(32)), 400, FAILURE)
            self.fails(lambda: self.activate(secrets.token_urlsafe(32)), 429)
            self.instant += 901
            self.token, self.session = self.auth.challenge(None)
            self.fails(lambda: self.activate(secrets.token_urlsafe(32)), 400, FAILURE)

    def test_expired_code_can_be_replaced_by_explicit_issue(self):
        first = self.issue(ttl_seconds=1)
        self.instant += 2
        second = self.issue()
        self.assertNotEqual(first['code'], second['code'])

    def test_revision_change_during_hash_is_checked_before_consume(self):
        issued = self.issue()
        def change_revision(_):
            with connect(self.db) as c:
                c.execute('UPDATE auth_users SET revision=revision+1 WHERE actor_id=?', (self.aid,))
            return self.encoded
        with patch.object(auth, 'hash_password', side_effect=change_revision):
            self.fails(lambda: self.activate(issued['code']), 400, FAILURE)
        with connect(self.db) as c:
            self.assertIsNone(c.execute('SELECT consumed_at FROM auth_activation_tokens').fetchone()[0])
            self.assertTrue(is_pending(c, self.aid))

    def test_session_revocation_during_hash_is_checked_before_consume(self):
        issued = self.issue()
        def revoke_session(_):
            with connect(self.db) as c:
                c.execute('DELETE FROM auth_sessions')
                auth.anonymous_challenge.invalidate(c)
            return self.encoded
        with patch.object(auth, 'hash_password', side_effect=revoke_session):
            self.fails(lambda: self.activate(issued['code']), 403)
        with connect(self.db) as c:
            self.assertTrue(is_pending(c, self.aid))

    def test_two_concurrent_consumers_have_exactly_one_success(self):
        issued = self.issue()
        barrier = threading.Barrier(2)
        results = []
        errors = []
        def derive_after_barrier(_):
            barrier.wait(timeout=10)
            return self.encoded
        def consume():
            try:
                results.append(self.activate(issued['code']))
            except Error as exc:
                errors.append((exc.status, str(exc)))
        with patch.object(auth, 'hash_password', side_effect=derive_after_barrier):
            workers = [threading.Thread(target=consume) for _ in range(2)]
            for worker in workers:
                worker.start()
            for worker in workers:
                worker.join(timeout=15)
            self.assertTrue(all(not worker.is_alive() for worker in workers))
        self.assertEqual(len(results), 1)
        self.assertEqual(errors, [(400, FAILURE)])
        with connect(self.db) as c:
            self.assertEqual(c.execute("SELECT count(*) FROM audit WHERE action='AUTH_ACCOUNT_ACTIVATED'").fetchone()[0], 1)

    def test_concurrent_login_consumption_blocks_activation_before_code_consumption(self):
        issued = self.issue()
        def consume_challenge(_):
            self.auth.login(self.token, self.session['csrf'], 'qa-activation-admin',
                            self.password, '192.0.2.1')
            return self.encoded
        with patch.object(auth, 'hash_password', side_effect=consume_challenge):
            self.fails(lambda: self.activate(issued['code']), 403)
        with connect(self.db) as c:
            self.assertTrue(is_pending(c, self.aid))
            self.assertIsNone(c.execute('SELECT consumed_at FROM auth_activation_tokens').fetchone()[0])
        self.token, self.session = self.auth.challenge(None)
        self.assertTrue(self.activate(issued['code'])['activated'])

    def test_legacy_anonymous_challenge_remains_valid_for_activation(self):
        issued = self.issue()
        self.token, csrf = secrets.token_urlsafe(32), secrets.token_urlsafe(32)
        self.session = {'csrf': csrf}
        with connect(self.db) as c:
            c.execute('INSERT INTO auth_sessions VALUES(?,NULL,?,?,?,?,NULL)',
                      (auth.Auth.token_hash(self.token), csrf, self.instant, self.instant, self.instant+600))
        self.assertTrue(self.activate(issued['code'])['activated'])


if __name__ == '__main__':
    unittest.main()
