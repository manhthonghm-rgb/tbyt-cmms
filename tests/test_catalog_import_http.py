"""Local-loopback HTTP tests with generated synthetic workbook content only."""
import http.client
import json
import threading
import unittest
from http.server import ThreadingHTTPServer

from app import ROOT, make_handler
from tests import test_catalog_import as backend
from tests.operational_fixtures import PASSWORD, body


class CatalogImportHTTPTests(unittest.TestCase):
    setUpClass = classmethod(backend.CatalogImportTests.setUpClass.__func__)
    tearDownClass = classmethod(backend.CatalogImportTests.tearDownClass.__func__)
    snapshot = backend.CatalogImportTests.snapshot

    def setUp(self):
        backend.CatalogImportTests.setUp(self)
        self.server=ThreadingHTTPServer(('127.0.0.1',0),make_handler(self.db,ROOT,self.storage))
        self.thread=threading.Thread(target=self.server.serve_forever,daemon=True); self.thread.start()
        self.addCleanup(self.close); self.sessions={}

    def close(self):
        self.server.shutdown(); self.server.server_close(); self.thread.join(2)

    def request(self,path,data=None,user=None,csrf=None):
        headers={}
        if user:
            if user not in self.sessions:
                status,result,h=self.request('/api/bootstrap'); self.assertEqual(status,200)
                cookie=h['Set-Cookie'].split(';')[0]
                connection=http.client.HTTPConnection('127.0.0.1',self.server.server_port,timeout=10)
                connection.request('POST','/api/session',json.dumps({'username':user,'password':PASSWORD}),
                    {'Cookie':cookie,'X-CSRF-Token':result['csrf'],'Content-Type':'application/json'})
                response=connection.getresponse(); raw=json.loads(response.read()); self.assertEqual(response.status,200,raw)
                self.sessions[user]=(response.getheader('Set-Cookie').split(';')[0],raw['csrf']); connection.close()
            headers['Cookie'],headers['X-CSRF-Token']=self.sessions[user]
        if csrf is not None:headers['X-CSRF-Token']=csrf
        if data is not None:headers['Content-Type']='application/json'; data=json.dumps(data).encode()
        connection=http.client.HTTPConnection('127.0.0.1',self.server.server_port,timeout=10)
        connection.request('POST' if data is not None else 'GET',path,data,headers)
        response=connection.getresponse(); raw=response.read(); status=response.status; h=dict(response.getheaders()); connection.close()
        return status,json.loads(raw),h

    def test_preview_commit_permissions_csrf_and_no_side_effects(self):
        source=body(**backend.workbook()); preview_path='/api/registry/catalog-import-preview'; commit_path='/api/registry/catalog-import-commit'
        before=self.snapshot()
        self.assertEqual(self.request(preview_path,source)[0],403)
        self.assertEqual(self.request(preview_path,source,user='qa-admin',csrf='WRONG')[0],403)
        self.assertEqual(self.request(preview_path,source,user='qa-reporter')[0],403)
        wrong_ack={**source,'operational_ack':False}
        self.assertEqual(self.request(preview_path,wrong_ack,user='qa-admin')[0],422)
        status,p,_=self.request(preview_path,source,user='qa-admin'); self.assertEqual(status,200,p)
        self.assertEqual(before,self.snapshot())
        payload=body(preview_id=p['preview_id'],selected_keys=['Don_vi:6','Nhan_su:6'],reviewed_keys=[],reason='QA HTTP ONLY')
        for user,csrf in [('qa-admin','WRONG'),('qa-reporter',None)]:
            self.assertEqual(self.request(commit_path,payload,user=user,csrf=csrf)[0],403)
        self.assertEqual(before,self.snapshot())
        status,result,_=self.request(commit_path,payload,user='qa-admin'); self.assertEqual(status,200,result)
        self.assertEqual(result['applied'],2); self.assertEqual(result['accounts_created'],0)
        status,repeated,_=self.request(commit_path,payload,user='qa-admin'); self.assertEqual(status,200); self.assertEqual(repeated,result)

    def test_overlapping_existing_unit_only_previews_fail_as_conflict(self):
        self.r.save_catalog(self.actor,body(kind='department',data={'code':'ĐD','name':'QA UNIT ĐD','unit_type':'QA TYPE','structure_group':'QA GROUP'},reason='QA'))
        source=backend.workbook(people=[]); previews=[]
        for _ in range(2):
            status,p,_=self.request('/api/registry/catalog-import-preview',body(**source),user='qa-admin')
            self.assertEqual(status,200); previews.append(p)
        for p,expected in zip(previews,(200,409)):
            status,result,_=self.request('/api/registry/catalog-import-commit',body(preview_id=p['preview_id'],selected_keys=['Don_vi:6'],reason='QA'),user='qa-admin')
            self.assertEqual(status,expected,result)

    def test_malformed_json_shapes_return_validation_not_internal_error(self):
        for path in ('/api/registry/catalog-import-preview','/api/registry/catalog-import-commit'):
            for payload in ([],42,'QA malformed'):
                status,result,_=self.request(path,payload,user='qa-admin')
                self.assertIn(status,(400,422),(path,payload,status,result))
        for selection in (None,{},'Don_vi:6',42,[None]):
            status,p,_=self.request('/api/registry/catalog-import-preview',body(**backend.workbook()),user='qa-admin'); self.assertEqual(status,200)
            status,result,_=self.request('/api/registry/catalog-import-commit',body(preview_id=p['preview_id'],selected_keys=selection,reason='QA'),user='qa-admin')
            self.assertIn(status,(400,422),(selection,status,result))


if __name__=='__main__':unittest.main()
