"""Fake credentials and accounts exist only in temporary isolated test DBs."""
import json
import secrets
import shutil
import os
import subprocess
import sys
import sqlite3
import tempfile
import threading
import time
import unittest
from datetime import datetime,timedelta,timezone
from email.message import Message
from http.cookiejar import CookieJar
from http.server import ThreadingHTTPServer
from pathlib import Path
from urllib.error import HTTPError
from urllib.request import Request,build_opener,HTTPCookieProcessor
from unittest.mock import patch

import app
from cmms.auth import Auth,SecurityConfig,actor,authorize_device,hash_password,permissions_for,verify_password
from cmms.clean import create_empty,empty_report
from cmms.db import Connection,connect,js,now
from cmms.service import Error,Service
from cmms.storage import Storage,StorageConfig

FAKE_PASSWORD=secrets.token_urlsafe(32)

class AuthenticationTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.base=tempfile.TemporaryDirectory(prefix='CMMS_AUTH_FIXTURE_')
        cls.template=Path(cls.base.name)/'template.sqlite3'
        create_empty(cls.template,operational=True)
        cls.admin=Auth(cls.template).bootstrap_admin('qa-admin','QA fixture administrator',FAKE_PASSWORD)['actor_id']
        with connect(cls.template) as c:c.execute("INSERT INTO registry_meta VALUES('test_fixture_only','OPERATIONAL_AUTH_FIXTURE_V1')")

    @classmethod
    def tearDownClass(cls):cls.base.cleanup()

    def setUp(self):
        self.temp=tempfile.TemporaryDirectory(prefix='CMMS_AUTH_FIXTURE_')
        self.addCleanup(self.temp.cleanup)
        self.db=Path(self.temp.name)/'cmms.sqlite3';shutil.copyfile(self.template,self.db)
        self.auth=Auth(self.db)

    def fails(self,fn,status):
        with self.assertRaises(Error) as caught:fn()
        self.assertEqual(caught.exception.status,status)

    def login(self):
        token,current=self.auth.challenge(None)
        return self.auth.login(token,current['csrf'],'qa-admin',FAKE_PASSWORD,'127.0.0.1')

    def timed_session(self):
        clock=[1000.0];auth=Auth(self.db,clock=lambda:clock[0])
        with connect(self.db) as c:
            revision=c.execute('SELECT revision FROM auth_users WHERE actor_id=?',(self.admin,)).fetchone()[0]
            token,issued=auth.issue(c,self.admin,revision)
        return auth,token,clock,issued

    def fixture_user(self,aid='QA-USER',role='reporter',department='QA-DEP',site='QA-SITE'):
        with connect(self.db) as c:
            encoded=c.execute('SELECT password_hash FROM auth_users LIMIT 1').fetchone()[0]
            c.execute('INSERT INTO actors VALUES(?,?,?,?,?,1,0)',(aid,'QA fake account','viewer',None,None))
            c.execute('INSERT INTO auth_users VALUES(?,?,?,1,NULL,1)',(aid,aid.lower(),encoded))
            c.execute('INSERT INTO department_grants VALUES(?,?,?,?,?,?,0)',('GRANT-'+aid,aid,department,js(permissions_for(role)),now(),None))
            c.execute('INSERT INTO auth_grant_details VALUES(?,?,?,?)',('GRANT-'+aid,role,site,'QA AUTHORITY ONLY'))
        return aid

    def test_bootstrap_grants_are_batched_and_revocation_is_fresh(self):
        from cmms.auth import active_grants
        for i in range(120):self.fixture_user('QA-ROSTER-'+str(i))
        with connect(self.db) as c:
            c.execute("UPDATE department_grants SET valid_to='2000-01-01T00:00:00+00:00' WHERE id='GRANT-QA-ROSTER-1'")
            c.execute("UPDATE department_grants SET revoked=1 WHERE id='GRANT-QA-ROSTER-2'")
            c.execute("UPDATE department_grants SET valid_from='2999-01-01T00:00:00+00:00' WHERE id='GRANT-QA-ROSTER-3'")
            expected={r['id']:active_grants(c,r['id']) for r in c.execute('SELECT id FROM actors WHERE active=1 AND simulation=0')}
        queries=[]
        def observed(path):
            c=connect(path);c.set_trace_callback(queries.append);return c
        with patch('cmms.service.connect',side_effect=observed):boot=Service(self.db).bootstrap(self.admin)
        roster={r['id']:r for r in boot['actors']}
        self.assertEqual(set(roster),{aid for aid,grants in expected.items() if grants or aid==self.admin})
        for aid,row in roster.items():
            self.assertEqual(row['permissions'],sorted({p for g in expected[aid] for p in g['permissions']}))
            self.assertEqual(row['roles'],sorted({g['role'] for g in expected[aid]}))
        self.assertLessEqual(sum('FROM department_grants g' in q for q in queries),3)
        with connect(self.db) as c:c.execute("UPDATE department_grants SET revoked=1 WHERE id='GRANT-QA-ROSTER-4'")
        self.assertNotIn('QA-ROSTER-4',{r['id'] for r in Service(self.db).bootstrap(self.admin)['actors']})
        self.assertEqual(Service(self.db).bootstrap()['actors'],[])

    def test_new_operational_schema_has_no_accounts_history_or_policy(self):
        path=Path(self.temp.name)/'pristine.sqlite3';result=create_empty(path,operational=True)
        self.assertEqual(result['business_rows'],0);self.assertEqual(result['tables'],60)
        self.assertFalse(Auth(path).configured())
        with connect(path) as c:
            self.assertFalse(c.execute("SELECT 1 FROM registry_meta WHERE key LIKE '%policy' AND key<>'quantity_policy'").fetchone())
            self.assertFalse(c.execute('SELECT 1 FROM actors').fetchone())
            self.assertFalse(c.execute('SELECT 1 FROM auth_sessions').fetchone())

    def test_password_is_salted_scrypt_and_unicode_space_preserved(self):
        value=' QA Unicode mật khẩu dài 2026 '
        a=hash_password(value);b=hash_password(value)
        self.assertNotEqual(a,b);self.assertTrue(a.startswith('scrypt$131072$8$1$'))
        self.assertTrue(verify_password(value,a));self.assertFalse(verify_password(value.strip(),a))
        self.fails(lambda:hash_password('short'),422)

    def test_bootstrap_cannot_repeat_or_grant_clinical_admin_rights(self):
        self.fails(lambda:self.auth.bootstrap_admin('other-admin','QA',FAKE_PASSWORD),409)
        with connect(self.db) as c:
            self.assertEqual(c.execute('SELECT count(*) FROM auth_users').fetchone()[0],1)
            for permission in ('release','check','policy_approve','cert_confirm'):
                self.fails(lambda p=permission:actor(c,self.admin,p),403)

    def test_login_rotates_session_and_stores_only_token_hash(self):
        old,pre=self.auth.challenge(None)
        token,current=self.auth.login(old,pre['csrf'],'qa-admin',FAKE_PASSWORD,'127.0.0.1')
        self.assertNotEqual(old,token);self.assertNotEqual(pre['csrf'],current['csrf'])
        self.assertIsNone(self.auth.session(old,False));self.assertEqual(self.auth.session(token)['actor_id'],self.admin)
        with connect(self.db) as c:
            row=dict(c.execute('SELECT * FROM auth_sessions').fetchone())
            self.assertNotEqual(row['token_hash'],token)
            for event in c.execute('SELECT before_json,after_json FROM audit'):
                self.assertNotIn(FAKE_PASSWORD,str(tuple(event)));self.assertNotIn(token,str(tuple(event)))

    def test_wrong_password_and_bruteforce_survive_new_auth_instance(self):
        token,pre=self.auth.challenge(None)
        for _ in range(5):self.fails(lambda:self.auth.login(token,pre['csrf'],'qa-admin','QA incorrect password','127.0.0.1'),401)
        self.fails(lambda:Auth(self.db).login(token,pre['csrf'],'qa-admin',FAKE_PASSWORD,'127.0.0.1'),429)

    def test_csrf_and_unissued_tokens_are_rejected(self):
        token,pre=self.auth.challenge(None)
        self.fails(lambda:self.auth.login(token,'wrong','qa-admin',FAKE_PASSWORD,'127.0.0.1'),403)
        self.fails(lambda:self.auth.login('a'*43,pre['csrf'],'qa-admin',FAKE_PASSWORD,'127.0.0.1'),403)

    def test_logout_idle_absolute_expiry_and_password_revision(self):
        token,current=self.login();self.auth.logout(token)
        self.fails(lambda:self.auth.session(token),401)
        token,current=self.login()
        with connect(self.db) as c:c.execute('UPDATE auth_sessions SET last_seen=last_seen-1801')
        self.fails(lambda:self.auth.session(token),401)
        token,current=self.login()
        with connect(self.db) as c:c.execute('UPDATE auth_users SET revision=revision+1')
        self.fails(lambda:self.auth.session(token),401)

    def test_session_touch_burst_reads_do_not_write_db(self):
        auth,token,clock,_=self.timed_session();before=self.db.read_bytes()
        for instant in (1000.1,1000.5,1000.999):
            clock[0]=instant;self.assertEqual(auth.session(token)['actor_id'],self.admin)
        self.assertEqual(self.db.read_bytes(),before)
        with connect(self.db) as c:self.assertEqual(c.execute('SELECT last_seen FROM auth_sessions').fetchone()[0],1000.0)

    def test_session_touch_threshold_keeps_absolute_expiry_and_creation(self):
        auth,token,clock,issued=self.timed_session();clock[0]=1001.0
        current=auth.session(token)
        self.assertEqual(current['expires'],issued['expires'])
        with connect(self.db) as c:
            row=c.execute('SELECT created,last_seen,expires FROM auth_sessions').fetchone()
        self.assertEqual(tuple(row),(1000.0,1001.0,issued['expires']))

    def test_session_touch_burst_rechecks_account_revision_and_grant_expiry(self):
        past=(datetime.now(timezone.utc)-timedelta(seconds=1)).isoformat()
        changes=(
            ('disabled','UPDATE auth_users SET active=0 WHERE actor_id=?',(self.admin,),
             'UPDATE auth_users SET active=1 WHERE actor_id=?'),
            ('password_revision','UPDATE auth_users SET revision=revision+1 WHERE actor_id=?',(self.admin,),
             'UPDATE auth_users SET revision=revision-1 WHERE actor_id=?'),
            ('account_expiry','UPDATE auth_users SET valid_until=? WHERE actor_id=?',(past,self.admin),
             'UPDATE auth_users SET valid_until=NULL WHERE actor_id=?'),
            ('grant_revoked','UPDATE department_grants SET revoked=1 WHERE actor_id=?',(self.admin,),
             'UPDATE department_grants SET revoked=0 WHERE actor_id=?'),
            ('grant_expiry','UPDATE department_grants SET valid_to=? WHERE actor_id=?',(past,self.admin),
             'UPDATE department_grants SET valid_to=NULL WHERE actor_id=?'),
        )
        for kind,change,params,restore in changes:
            with self.subTest(kind=kind):
                auth,token,clock,_=self.timed_session();clock[0]=1000.5
                self.assertEqual(auth.session(token)['actor_id'],self.admin)
                with connect(self.db) as c:c.execute(change,params)
                before=self.db.read_bytes()
                try:
                    self.fails(lambda:auth.session(token),401)
                    self.assertEqual(self.db.read_bytes(),before)
                finally:
                    with connect(self.db) as c:c.execute(restore,(self.admin,))

    def test_session_touch_older_clock_cannot_regress_activity(self):
        auth,token,clock,_=self.timed_session();clock[0]=1002.0;auth.session(token)
        before=self.db.read_bytes();clock[0]=1001.0
        self.assertEqual(auth.session(token)['actor_id'],self.admin)
        self.assertEqual(self.db.read_bytes(),before)
        with connect(self.db) as c:self.assertEqual(c.execute('SELECT last_seen FROM auth_sessions').fetchone()[0],1002.0)

    def test_session_touch_raced_older_read_cannot_overwrite_newer_stamp(self):
        auth,token,clock,_=self.timed_session();clock[0]=1001.5
        reached=threading.Event();resume=threading.Event();result={}
        original=Connection.execute
        def execute(conn,sql,*values,**kwargs):
            if threading.current_thread() is worker and sql.startswith('UPDATE auth_sessions SET last_seen'):
                reached.set()
                if not resume.wait(3):raise AssertionError('QA session writer did not resume')
            return original(conn,sql,*values,**kwargs)
        def request():
            try:result['session']=auth.session(token)
            except BaseException as error:result['error']=error
        worker=threading.Thread(target=request,daemon=True)
        with patch.object(Connection,'execute',execute):
            worker.start()
            try:
                self.assertTrue(reached.wait(3))
                with connect(self.db) as c:
                    c.execute('UPDATE auth_sessions SET last_seen=? WHERE token_hash=?',(1002.0,auth.token_hash(token)))
            finally:
                resume.set();worker.join(3)
        self.assertFalse(worker.is_alive());self.assertNotIn('error',result)
        self.assertEqual(result['session']['actor_id'],self.admin)
        with connect(self.db) as c:self.assertEqual(c.execute('SELECT last_seen FROM auth_sessions').fetchone()[0],1002.0)

    def test_session_touch_idle_limit_is_conservative_without_extension(self):
        auth,token,clock,_=self.timed_session();clock[0]=1000.9
        self.assertEqual(auth.session(token)['actor_id'],self.admin)
        before=self.db.read_bytes();clock[0]=2800.0
        self.fails(lambda:auth.session(token),401)
        self.assertIsNone(auth.session(token,False));self.assertEqual(self.db.read_bytes(),before)

    def test_session_touch_busy_writer_keeps_validated_read_and_does_not_extend_idle(self):
        auth,token,clock,_=self.timed_session();clock[0]=1001.0
        blocker=connect(self.db);blocker.execute('BEGIN IMMEDIATE')
        try:
            started=time.monotonic()
            self.assertEqual(auth.session(token)['actor_id'],self.admin)
            self.assertLess(time.monotonic()-started,1)
        finally:
            blocker.rollback();blocker.close()
        with connect(self.db) as c:
            self.assertEqual(c.execute('SELECT last_seen FROM auth_sessions').fetchone()[0],1000.0)

    def test_revoked_expired_account_and_department_site_not_unionable(self):
        aid=self.fixture_user()
        with connect(self.db) as c:
            current=actor(c,aid,'report')
            authorize_device(c,current,{'using_department_id':'QA-DEP','site':'QA-SITE'},'report')
            self.fails(lambda:authorize_device(c,current,{'using_department_id':'OTHER','site':'QA-SITE'},'report'),403)
            self.fails(lambda:authorize_device(c,current,{'using_department_id':'QA-DEP','site':'OTHER'},'report'),403)
            c.execute("UPDATE department_grants SET revoked=1 WHERE actor_id=?",(aid,))
            self.fails(lambda:actor(c,aid,'read'),403)
            c.execute('UPDATE department_grants SET revoked=0,valid_to=? WHERE actor_id=?',((datetime.now(timezone.utc)-timedelta(seconds=1)).isoformat(),aid))
            self.fails(lambda:actor(c,aid,'read'),403)

    def test_different_grants_cannot_borrow_department_and_site(self):
        aid=self.fixture_user()
        with connect(self.db) as c:
            c.execute('INSERT INTO department_grants VALUES(?,?,?,?,?,?,0)',('SECOND',aid,'QA-OTHER',js(['read']),now(),None))
            c.execute('INSERT INTO auth_grant_details VALUES(?,?,?,?)',('SECOND','viewer','QA-SECOND',None))
            current=actor(c,aid)
            self.fails(lambda:authorize_device(c,current,{'using_department_id':'QA-OTHER','site':'QA-SITE'}),403)

    def test_public_host_origin_tls_and_proxy_are_exact(self):
        self.assertRaises(ValueError,lambda:SecurityConfig('https://cmms.example.test'))
        self.assertRaises(ValueError,lambda:SecurityConfig('https://*.example.test',('127.0.0.1/32',)))
        config=SecurityConfig('https://cmms.example.test',('127.0.0.1/32',))
        h=Message();h['Host']='cmms.example.test';h['Origin']='https://cmms.example.test';h['X-Forwarded-Proto']='https'
        config.check(h,'127.0.0.1',9000)
        self.fails(lambda:config.check(h,'198.51.100.1',9000),403)
        h.replace_header('X-Forwarded-Proto','http');self.fails(lambda:config.check(h,'127.0.0.1',9000),403)
        h.replace_header('X-Forwarded-Proto','https');h.replace_header('Origin','https://attacker.example');self.fails(lambda:config.check(h,'127.0.0.1',9000),403)

    def test_operational_handler_refuses_test_mount_and_synthetic_actor(self):
        store=Storage(self.db,StorageConfig(tenant='clean-candidate'))
        self.assertRaises(ValueError,lambda:app.make_handler(self.db,storage=store,mount='/kiem-thu'))
        with connect(self.db) as c:c.execute('UPDATE actors SET simulation=1')
        self.fails(lambda:Service(self.db).bootstrap(self.admin),403)

    def test_http_login_rejects_role_picker_logout_and_unauthenticated_export(self):
        handler=app.make_handler(self.db,storage=Storage(self.db,StorageConfig(tenant='clean-candidate')))
        server=ThreadingHTTPServer(('127.0.0.1',0),handler)
        thread=threading.Thread(target=server.serve_forever,daemon=True);thread.start()
        self.addCleanup(server.server_close);self.addCleanup(server.shutdown)
        jar=CookieJar();client=build_opener(HTTPCookieProcessor(jar));base=f'http://127.0.0.1:{server.server_port}'
        with client.open(base+'/mark.svg') as logo:
            self.assertEqual(logo.headers.get_content_type(),'image/svg+xml')
            self.assertEqual(logo.read(4),b'<svg')
            self.assertIn("img-src 'self' data:",logo.headers['Content-Security-Policy'])
        def call(path,data=None,csrf=None):
            headers={'Content-Type':'application/json'}
            if csrf:headers['X-CSRF-Token']=csrf
            try:
                response=client.open(Request(base+path,json.dumps(data).encode() if data is not None else None,headers),timeout=10)
                return response.status,json.load(response),dict(response.headers)
            except HTTPError as error:return error.code,json.load(error),dict(error.headers)
        status,boot,_=call('/api/bootstrap');self.assertEqual(status,200);self.assertEqual(boot['actors'],[])
        self.assertEqual(call('/api/registry/export')[0],401)
        self.assertEqual(call('/api/session',{'actor_id':self.admin},boot['csrf'])[0],400)
        status,b,headers=call('/api/session',{'username':'qa-admin','password':FAKE_PASSWORD},boot['csrf'])
        self.assertEqual(status,200);self.assertTrue(b['operational']);self.assertIn('HttpOnly',headers['Set-Cookie']);self.assertIn('SameSite=Strict',headers['Set-Cookie'])
        self.assertEqual(call('/api/auth/accounts')[0],200)
        self.assertEqual(call('/api/logout',{},'wrong')[0],403)
        self.assertEqual(call('/api/logout',{},b['csrf'])[0],200)
        self.assertEqual(call('/api/auth/accounts')[0],401)

    def test_public_cookie_flags_and_hsts_on_explicit_trusted_ingress_fixture(self):
        config=SecurityConfig('https://cmms.example.test',('127.0.0.1/32',))
        server=ThreadingHTTPServer(('127.0.0.1',0),app.make_handler(self.db,storage=Storage(self.db,StorageConfig(tenant='clean-candidate')),security_config=config))
        threading.Thread(target=server.serve_forever,daemon=True).start()
        self.addCleanup(server.server_close);self.addCleanup(server.shutdown)
        # This loopback fixture checks proxy/header enforcement, not a real TLS deployment.
        response=build_opener().open(Request(f'http://127.0.0.1:{server.server_port}/api/bootstrap',headers={'Host':'cmms.example.test','Origin':'https://cmms.example.test','X-Forwarded-Proto':'https'}),timeout=10)
        cookie=response.headers['Set-Cookie']
        self.assertTrue(cookie.startswith('__Host-cmms='));self.assertIn('; Secure',cookie)
        self.assertIn('HttpOnly',cookie);self.assertIn('SameSite=Strict',cookie)
        self.assertEqual(response.headers['Strict-Transport-Security'],'max-age=31536000')

    def test_cli_public_data_root_and_noninteractive_bootstrap_fail_closed(self):
        root=Path(__file__).resolve().parents[1];environment=dict(os.environ);environment.pop('CMMS_DATA_ROOT',None)
        run=subprocess.run([sys.executable,'-B',str(root/'web.py'),'--origin','https://cmms.example.test','--proxy-cidrs','127.0.0.1/32','--initialize'],env=environment,capture_output=True,text=True,stdin=subprocess.DEVNULL)
        self.assertEqual(run.returncode,2);self.assertIn('explicitly configured persistent data root',run.stderr)
        fresh=Path(self.temp.name)/'human-setup';create_empty(fresh/'cmms.sqlite3',operational=True)
        run=subprocess.run([sys.executable,'-B',str(root/'web.py'),'--data-root',str(fresh),'--bootstrap-admin'],capture_output=True,text=True,stdin=subprocess.DEVNULL)
        self.assertEqual(run.returncode,2);self.assertIn('interactive trusted console',run.stderr)
        with connect(fresh/'cmms.sqlite3') as c:self.assertEqual(c.execute('SELECT count(*) FROM auth_users').fetchone()[0],0)

if __name__=='__main__':unittest.main()
