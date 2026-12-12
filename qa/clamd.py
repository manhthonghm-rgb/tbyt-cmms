"""Require a real isolated ClamD, current definitions and a harmless QA hash."""
from datetime import datetime, timezone
from hashlib import sha256
import json
import unittest

from cmms.server_scanner import ClamDScanner
from cmms.db import connect, verify_audit
from tests.test_storage_http import RoutesTests as _Routes
from tests.test_server_scanner import formats

MARK = b'Synthetic signature for the CMMS Community regression test.'

class RealScanner(unittest.TestCase):
    setUp = _Routes.setUp
    close_server = _Routes.close_server
    request = _Routes.request
    login = _Routes.login
    upload = _Routes.upload

    def test_live_scanner(self):
        scanner = ClamDScanner(host='127.0.0.1')
        self.storage.scanner = scanner
        self.assertTrue(scanner.refresh_health())
        context = scanner.current_evidence
        stamp = datetime.fromisoformat(context['signature_updated_at'])
        age = (datetime.now(timezone.utc)-stamp).total_seconds()
        print('engine',context['engine_version'],'database',context['signature_version'],
              'signature_age_hours',round(age/3600,2),flush=True)
        self.assertTrue(0 <= age <= 72*3600)
        for ext,raw in formats().items():
            item,_ = self.upload(name='qa.'+ext,data=raw)
            path = '/api/registry/file/'+item['version_id']
            self.assertEqual(self.request(path)[0],423)
            self.storage.drain()
            state = json.loads(self.request('/api/registry/file-status/'+item['version_id'])[1])
            self.assertEqual(state['safety'],'CLEAN',ext)
            status,blob,_ = self.request(path)
            self.assertEqual(status,200)
            self.assertEqual(sha256(blob).digest(),sha256(raw).digest())
            print('passed',ext,flush=True)
        held,_ = self.upload(data=MARK)
        self.storage.drain()
        token=held['version_id']
        status=json.loads(self.request('/api/registry/file-status/'+token)[1])
        self.assertEqual(status['safety'],'INFECTED')
        self.assertEqual(self.request('/api/registry/file/'+token)[0],423)
        print('positive_control=blocked',flush=True)
        self.storage.scanner=ClamDScanner(unix_socket='/tmp/absent-cmms-scanner.sock')
        queued,_=self.upload(data=b'Synthetic file during scanner outage.')
        self.assertEqual(self.storage.drain(),0)
        path='/api/registry/file/'+queued['version_id']
        self.assertEqual(self.request(path)[0],423)
        self.storage.scanner=scanner
        self.storage.drain()
        self.assertEqual(self.request(path)[0],200)
        with connect(self.db) as c:
            self.assertTrue(verify_audit(c)['valid'])
        print('outage=held recovery=clean audit=ok',flush=True)

if __name__=='__main__':
    suite=unittest.defaultTestLoader.loadTestsFromTestCase(RealScanner)
    raise SystemExit(not unittest.TextTestRunner().run(suite).wasSuccessful())
