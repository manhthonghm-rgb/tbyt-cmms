"""HTTP security checks use isolated synthetic accounts, never real credentials."""
import json
import secrets
import shutil
import tempfile
import threading
import unittest
from datetime import datetime, timedelta, timezone
from http.cookiejar import CookieJar
from http.server import ThreadingHTTPServer
from pathlib import Path
from urllib.error import HTTPError
from urllib.request import Request, build_opener, HTTPCookieProcessor

import app
from cmms.auth import Auth, active_grants
from cmms.clean import create_empty
from cmms.db import connect, js
from cmms.storage import Storage, StorageConfig


class AccountHTTPTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.fixture = tempfile.TemporaryDirectory(prefix='ACCOUNT_HTTP_QA_')
        cls.base_db = Path(cls.fixture.name)/'template.sqlite3'
        cls.password = secrets.token_urlsafe(32)
        create_empty(cls.base_db, operational=True)
        cls.admin = Auth(cls.base_db).bootstrap_admin('qa-admin', 'Synthetic administrator', cls.password)['actor_id']
        with connect(cls.base_db) as c:
            for rid,kind,name,dep in [('DEP-QA','department','Synthetic department',None),('PER-QA','person','Synthetic person','DEP-QA')]:
                c.execute('INSERT INTO catalog_records VALUES(?,?,?,?,?,?,1,1)',(rid,kind,'QA' if kind=='department' else None,name,dep,js({'name':name,'department_id':dep})))
    @classmethod
    def tearDownClass(cls):
        cls.fixture.cleanup()
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(prefix='ACCOUNT_HTTP_QA_');self.addCleanup(self.temp.cleanup)
        self.db = Path(self.temp.name)/'db.sqlite3';shutil.copyfile(self.base_db,self.db)
        self.server=ThreadingHTTPServer(('127.0.0.1',0),app.make_handler(self.db,storage=Storage(self.db,StorageConfig(tenant='clean-candidate'))))
        threading.Thread(target=self.server.serve_forever,daemon=True).start()
        self.addCleanup(self.server.server_close);self.addCleanup(self.server.shutdown)
        self.base=f'http://127.0.0.1:{self.server.server_port}'
        self.client=build_opener(HTTPCookieProcessor(CookieJar()))
    def call(self,path,data=None,csrf=None,headers=None):
        h={'Content-Type':'application/json',**(headers or {})}
        if csrf:h['X-CSRF-Token']=csrf
        try:
            with self.client.open(Request(self.base+path,json.dumps(data).encode() if data is not None else None,h),timeout=20) as r:
                content=r.read()
                return r.status,json.loads(content) if r.headers.get_content_type()=='application/json' else content,dict(r.headers)
        except HTTPError as e:
            try:return e.code,json.load(e),dict(e.headers)
            finally:e.close()
    def login(self):
        status,boot,_=self.call('/api/bootstrap');self.assertEqual(status,200)
        status,b,_=self.call('/api/session',{'username':'qa-admin','password':self.password},boot['csrf']);self.assertEqual(status,200)
        return b['csrf']
    def pending(self,csrf):
        status,p,_=self.call('/api/auth/bulk/preview',{'source':'catalog','rows':[{'person_id':'PER-QA','department_id':'DEP-QA','username':'qa-person'}],'operational_ack':True},csrf)
        self.assertEqual(status,200,p)
        body={'preview_id':p['preview_id'],'expected_revision':p['revision'],'expected_fingerprint':p['fingerprint'],'selected_rows':[p['rows'][0]['key']],'reason':'Synthetic test','request_key':secrets.token_hex(16),'operational_ack':True}
        status,result,_=self.call('/api/auth/bulk/commit',body,csrf);self.assertEqual(status,200,result)
        return result['results'][0]['actor_id']
    def test_bulk_routes_auth_csrf_stale_session_and_foreign_origin(self):
        self.assertEqual(self.call('/api/auth/bulk/catalog')[0],401)
        self.assertEqual(self.call('/api/auth/bulk/template')[0],401)
        csrf=self.login()
        body={'source':'catalog','rows':[],'operational_ack':True}
        self.assertEqual(self.call('/api/auth/bulk/preview',body,'wrong')[0],403)
        self.assertEqual(self.call('/api/auth/bulk/preview',body,csrf,{'Origin':'https://foreign.invalid'})[0],403)
        self.assertEqual(self.call('/api/auth/bulk/preview',body,csrf,{'Host':'foreign.invalid'})[0],403)
        with connect(self.db) as c:c.execute('UPDATE auth_sessions SET created=created-601 WHERE actor_id=?',(self.admin,))
        self.assertEqual(self.call('/api/auth/bulk/preview',body,csrf)[0],403)
        with connect(self.db) as c:self.assertFalse(c.execute("SELECT 1 FROM sqlite_master WHERE name='auth_account_provisioning'").fetchone())
    def test_end_to_end_pending_activation_never_creates_grants_or_session(self):
        csrf=self.login();aid=self.pending(csrf)
        status,accounts,_=self.call('/api/auth/accounts');self.assertEqual(status,200)
        user=next(u for u in accounts['users'] if u['id']==aid)
        self.assertEqual(user['account_status'],'pending_activation');self.assertEqual(user['effective_grant_count'],0)
        self.assertNotIn('password_hash',json.dumps(accounts));self.assertNotIn('token_hash',json.dumps(accounts))
        payload={'actor_id':aid,'expected_revision':1,'request_key':secrets.token_hex(16),'reason':'Synthetic delivery','operational_ack':True}
        status,issued,_=self.call('/api/auth/activation/issue',payload,csrf);self.assertEqual(status,200,issued)
        status,replay,_=self.call('/api/auth/activation/issue',payload,csrf);self.assertEqual(status,200);self.assertNotIn('code',replay)
        own_password=secrets.token_urlsafe(32)
        self.assertEqual(self.call('/api/auth/activate',{'code':issued['code'],'password':own_password},csrf)[0],403)
        self.call('/api/logout',{},csrf)
        _,anonymous,_=self.call('/api/bootstrap')
        self.assertEqual(self.call('/api/auth/activate',{'code':issued['code'],'password':own_password},'wrong')[0],403)
        status,activated,headers=self.call('/api/auth/activate',{'code':issued['code'],'password':own_password},anonymous['csrf'])
        self.assertEqual(status,200,activated);self.assertTrue(activated['login_required']);self.assertIn('Max-Age=0',headers['Set-Cookie'])
        self.assertEqual(self.call('/api/auth/accounts')[0],401)
        with connect(self.db) as c:
            self.assertEqual(c.execute('SELECT COUNT(*) FROM department_grants WHERE actor_id=?',(aid,)).fetchone()[0],0)
            self.assertEqual(c.execute('SELECT COUNT(*) FROM actor_identities WHERE actor_id=?',(aid,)).fetchone()[0],0)
            self.assertEqual(c.execute('SELECT COUNT(*) FROM auth_sessions WHERE actor_id=?',(aid,)).fetchone()[0],0)
            stored=' '.join(str(tuple(r)) for r in c.execute('SELECT * FROM audit'))+' '.join(str(tuple(r)) for r in c.execute('SELECT * FROM mutation_receipts'))
            self.assertNotIn(issued['code'],stored);self.assertNotIn(own_password,stored)
        csrf=self.login();_,accounts,_=self.call('/api/auth/accounts')
        self.assertEqual(next(u for u in accounts['users'] if u['id']==aid)['account_status'],'no_effective_grants')
    def test_activation_http_rejects_secret_url_foreign_origin_and_large_payload(self):
        _,boot,_=self.call('/api/bootstrap')
        body={'code':secrets.token_urlsafe(32),'password':secrets.token_urlsafe(32)}
        self.assertEqual(self.call('/api/auth/activate',body,boot['csrf'],{'Origin':'https://foreign.invalid'})[0],403)
        self.assertEqual(self.call('/api/auth/activate',body,boot['csrf'],{'Host':'foreign.invalid'})[0],403)
        self.assertEqual(self.call('/api/auth/activate',None)[0],401)
        self.assertEqual(self.call('/api/auth/activate',{**body,'password':'x'*5000},boot['csrf'])[0],413)
        self.assertEqual(self.call('/api/auth/activate',{**body,'role':'admin'},boot['csrf'])[0],400)
        self.assertEqual(self.call('/api/auth/activate',body,boot['csrf'])[0],400)

    def test_activation_then_refreshed_anonymous_challenge_allows_first_login(self):
        csrf=self.login();aid=self.pending(csrf)
        # A separate explicit grant fixture is independent of activation.
        # This test needs an already-effective grant, not a sub-second clock race.
        grant_time=datetime.now(timezone.utc).replace(microsecond=0)
        grant={'actor_id':aid,'role':'viewer','department_id':'*','valid_from':(grant_time-timedelta(minutes=1)).isoformat(),'valid_to':(grant_time+timedelta(hours=1)).isoformat(),'request_key':secrets.token_hex(16),'operational_ack':True}
        status,_,_=self.call('/api/auth/action/grant',grant,csrf);self.assertEqual(status,200)
        payload={'actor_id':aid,'expected_revision':1,'request_key':secrets.token_hex(16),'reason':'Synthetic owner delivery','operational_ack':True}
        status,issued,_=self.call('/api/auth/activation/issue',payload,csrf);self.assertEqual(status,200)
        self.call('/api/logout',{},csrf);_,before,_=self.call('/api/bootstrap')
        own_password=secrets.token_urlsafe(32)
        status,_,_=self.call('/api/auth/activate',{'code':issued['code'],'password':own_password},before['csrf']);self.assertEqual(status,200)
        _,after,_=self.call('/api/bootstrap');self.assertNotEqual(before['csrf'],after['csrf'])
        status,login,_=self.call('/api/session',{'username':'qa-person','password':own_password},after['csrf'])
        self.assertEqual(status,200,login);self.assertEqual(login['current']['id'],aid)
        with connect(self.db) as c:self.assertEqual(c.execute('SELECT COUNT(*) FROM department_grants WHERE actor_id=?',(aid,)).fetchone()[0],1)

    def test_future_and_expired_grants_are_not_active(self):
        csrf=self.login();aid=self.pending(csrf)
        instant=datetime.now(timezone.utc).replace(microsecond=0)
        start=instant+timedelta(minutes=10);end=start+timedelta(minutes=10)
        grant={'actor_id':aid,'role':'viewer','department_id':'*','valid_from':start.isoformat(),'valid_to':end.isoformat(),'request_key':secrets.token_hex(16),'operational_ack':True}
        status,_,_=self.call('/api/auth/action/grant',grant,csrf);self.assertEqual(status,200)
        with connect(self.db) as c:
            self.assertEqual(active_grants(c,aid,instant.isoformat()),[])
            self.assertEqual(active_grants(c,aid,(start-timedelta(microseconds=1)).isoformat()),[])
            effective=active_grants(c,aid,start.isoformat())
            self.assertEqual(len(effective),1);self.assertEqual(effective[0]['permissions'],['read'])
            self.assertEqual(active_grants(c,aid,end.isoformat()),[])
