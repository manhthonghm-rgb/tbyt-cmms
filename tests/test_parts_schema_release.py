"""An additive release must keep existing data and require a verified backup."""
from pathlib import Path
from tempfile import TemporaryDirectory
import json
import unittest
from unittest.mock import patch

from cmms.db import audit, connect, initialize
from cmms.parts_release import prepare_parts_release
from cmms.parts_schema import KEY, SCHEMA_V1, SCHEMA_V2, VERSION, enabled, install
from cmms.registry_schema import SCHEMA
from cmms.service import Error


class PartsSchemaReleaseTests(unittest.TestCase):
    def setUp(self):
        directory = TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.root = Path(directory.name).resolve()
        self.db = self.root/'existing.sqlite3'
        initialize(self.db)
        with connect(self.db) as c:
            c.executescript(SCHEMA)
            c.execute("INSERT INTO registry_meta VALUES('qa_original','keep-me')")
            audit(c,'SIM-QUAN-TRI','QA-ORIGINAL','D-1',None,{'sentinel':'keep-me'})
        for name, value in (
            ('require_production',None),
            ('has_global_permission',True),
            ('read_private',b'{"actor_id":"SIM-QUAN-TRI","enabled":true}'),
        ):
            mock = patch('cmms.parts_release.'+name,return_value=value)
            mock.start()
            self.addCleanup(mock.stop)

    def prepare(self):
        return prepare_parts_release(self.db,self.root/'config.json','a'*40)

    def test_verified_snapshot_and_idempotent_additive_release(self):
        self.assertEqual(self.prepare(),'INSTALLED')
        self.assertEqual(self.prepare(),'ALREADY_INSTALLED')
        with connect(self.db) as c:
            self.assertTrue(enabled(c))
            self.assertEqual(c.execute("SELECT value FROM registry_meta WHERE key='qa_original'").fetchone()[0],'keep-me')
            proof = json.loads(c.execute('SELECT value FROM registry_meta WHERE key=?',
                                        (f'parts_release_proof_v{VERSION}',)).fetchone()[0])
            saved = self.root/'parts-release-backup'/proof['backup_file']
            self.assertTrue(saved.is_file())
            self.assertEqual(proof['release_commit'],'a'*40)
            self.assertEqual(c.execute("SELECT COUNT(*) FROM audit WHERE action='PARTS_SCHEMA_RELEASE'").fetchone()[0],1)
            self.assertEqual(c.execute('SELECT COUNT(*) FROM parts_catalog').fetchone()[0],0)
        with connect(saved) as before:
            self.assertFalse(enabled(before))
            self.assertEqual(before.execute("SELECT value FROM registry_meta WHERE key='qa_original'").fetchone()[0],'keep-me')

    def test_add_cycle_to_existing_live_schema_and_keep_its_prior_proof(self):
        with connect(self.db) as c:
            c.executescript(SCHEMA_V1)
            c.execute('INSERT INTO registry_meta VALUES(?,?)',(KEY,'1'))
            c.execute("INSERT INTO registry_meta VALUES('parts_release_proof','original-proof')")
            c.execute("INSERT INTO parts_catalog VALUES('OLD','001','Hạng mục','LINH_KIEN','chiếc',NULL,NULL,'001',NULL)")
        self.assertEqual(self.prepare(),'INSTALLED')
        self.assertEqual(self.prepare(),'ALREADY_INSTALLED')
        with connect(self.db) as c:
            self.assertTrue(enabled(c))
            self.assertEqual(tuple(c.execute('SELECT code,cycle_months FROM parts_catalog').fetchone()),('001',None))
            self.assertEqual(c.execute('SELECT COUNT(*) FROM part_applications').fetchone()[0],0)
            self.assertEqual(c.execute("SELECT value FROM registry_meta WHERE key='parts_release_proof'").fetchone()[0],
                             'original-proof')
            self.assertIsNone(c.execute('PRAGMA foreign_key_check').fetchone())
            self.assertEqual(c.execute("SELECT COUNT(*) FROM audit WHERE action='PARTS_SCHEMA_RELEASE'").fetchone()[0],1)

    def test_backup_failure_prevents_installation(self):
        with patch('cmms.parts_release.backup_database',side_effect=OSError('QA_FAIL')):
            with self.assertRaisesRegex(OSError,'QA_FAIL'):
                self.prepare()
        with connect(self.db) as c:
            self.assertFalse(enabled(c))
            self.assertIsNone(c.execute("SELECT 1 FROM sqlite_master WHERE name='parts_catalog'").fetchone())

    def test_add_deleted_state_keeps_catalogue_and_model_links_from_v2(self):
        with connect(self.db) as c:
            c.executescript(SCHEMA_V2)
            c.execute('INSERT INTO registry_meta VALUES(?,?)',(KEY,'2'))
            c.execute("INSERT INTO parts_catalog VALUES('OLD','001','Hạng mục','LINH_KIEN','chiếc',NULL,NULL,'001',NULL,6)")
            c.execute("INSERT INTO part_applications VALUES('OLD','hãng','mẫu','Hãng','Mẫu')")
        self.assertEqual(self.prepare(),'INSTALLED')
        self.assertEqual(self.prepare(),'ALREADY_INSTALLED')
        with connect(self.db) as c:
            self.assertEqual(tuple(c.execute('SELECT id,cycle_months,deleted_at FROM parts_catalog').fetchone()),
                             ('OLD',6,None))
            self.assertEqual(c.execute('SELECT model FROM part_applications WHERE part_id=?',('OLD',)).fetchone()[0],
                             'Mẫu')
            self.assertIsNone(c.execute('PRAGMA foreign_key_check').fetchone())

    def test_non_matching_schema_is_rejected(self):
        with connect(self.db) as c:
            c.execute('CREATE TABLE parts_catalog(id TEXT)')
        with self.assertRaises(Error):
            with connect(self.db) as c:
                c.execute('BEGIN IMMEDIATE')
                install(c)
        with connect(self.db) as c:
            self.assertFalse(enabled(c))
