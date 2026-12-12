"""Exercise the independent local install without shipping a database or account."""
import os
import secrets
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from cmms.auth import Auth
from cmms.branding import render
from cmms.clean import create_empty
from cmms.db import connect, verify_audit
from cmms.backup import backup_database, restore_database
from cmms.lifecycle_migration import migrate_production, require_production
from cmms.contracts_migration import migrate_production as contracts
from cmms.contracts import enabled
from demo.seed import seed
import app

class Community(unittest.TestCase):
    def test_empty_and_recovery(self):
        with tempfile.TemporaryDirectory() as folder:
            root=Path(folder)
            db=root/'cmms.sqlite3'
            report=create_empty(db,'cmms-operational',True)
            self.assertEqual(report['business_rows'],0)
            self.assertEqual(report['integrity'],'ok')
            with self.assertRaises(ValueError):create_empty(db)
            account=Auth(db).bootstrap_admin('test-admin','Synthetic administrator',secrets.token_urlsafe(32))
            who=account['actor_id']
            args=(db,root/'backups',who,'test approval','test release')
            migrate_production(*args)
            contracts(*args)
            with connect(db) as c:
                self.assertTrue(require_production(c))
                self.assertTrue(enabled(c))
                self.assertTrue(verify_audit(c))
            b=backup_database(db,root/'backups',who)
            target=root/'restored.sqlite3'
            restore_database(root/'backups'/b['file'],target,current_db=db)
            with connect(target) as c:
                self.assertEqual(c.execute('PRAGMA integrity_check').fetchone()[0],'ok')
                self.assertFalse(c.execute('PRAGMA foreign_key_check').fetchall())
                verify_audit(c)

    def test_disposable_sample(self):
        with tempfile.TemporaryDirectory(dir='/tmp',prefix='CMMS_OP_FIXTURE_CONTRACTS_') as folder:
            f=seed(Path(folder))
            with connect(f['db']) as c:
                self.assertEqual(101,c.execute('select count(*) from registry_devices').fetchone()[0])
                self.assertTrue(enabled(c))
                self.assertEqual(c.execute('PRAGMA integrity_check').fetchone()[0],'ok')
                self.assertFalse(c.execute('PRAGMA foreign_key_check').fetchall())
                self.assertFalse(app.lifecycle_release_status(c)['operational_release_activated'])
            app.make_handler(f['db'],storage=f['storage'],inspection_objects_trial=True)

    def test_display_only(self):
        with patch.dict(os.environ,{'CMMS_ORGANIZATION':'Unit <A> & "B"'}):
            self.assertEqual(render(b'__ORGANIZATION__'),b'Unit &lt;A&gt; &amp; &quot;B&quot;')
