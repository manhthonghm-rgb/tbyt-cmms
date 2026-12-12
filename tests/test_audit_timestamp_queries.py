"""Exact audit-day membership on fresh synthetic ledgers, without SQLite date rounding."""
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from cmms.db import audit, connect, initialize
from cmms.service import Error, Service


class AuditTimestampQueries(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(prefix='CMMS_UI_FIXTURE_AUDIT_PRECISION_')
        self.addCleanup(self.tmp.cleanup)
        self.db = Path(self.tmp.name) / 'synthetic-audit.sqlite3'
        initialize(self.db)
        self.service = Service(self.db)

    def event(self, label, at, actor='SIM-QUAN-TRI', action='QA_EDGE'):
        with connect(self.db) as conn, patch('cmms.db.now', return_value=at):
            audit(conn, actor, action, label, None, {'synthetic_only': True})

    def filtered(self, **filters):
        return self.service.audit_log('SIM-QUAN-TRI', {
            'day_from': '2026-10-02', 'day_to': '2026-10-02', 'limit': '50', **filters,
        })

    def test_microseconds_before_midnight_keep_exact_ids_and_ledger(self):
        for index, at in enumerate([
            '2026-10-01T16:59:59.999999+00:00',
            '2026-10-01T17:00:00+00:00',
            '2026-10-02T16:59:59.999999+00:00',
            '2026-10-02T17:00:00+00:00',
        ]):
            self.event('QA-EDGE-' + str(index), at)
        with connect(self.db) as conn:
            before = [tuple(row) for row in conn.execute('SELECT * FROM audit ORDER BY seq')]
        page = self.filtered()
        self.assertEqual(page['total'], 2)
        self.assertEqual({row['entity_id'] for row in page['events']}, {'QA-EDGE-1', 'QA-EDGE-2'})
        self.assertTrue(page['verification']['valid'])
        with connect(self.db) as conn:
            self.assertEqual(before, [tuple(row) for row in conn.execute('SELECT * FROM audit ORDER BY seq')])

    def test_offsets_and_legacy_utc_keep_count_and_page_membership(self):
        instants = [
            '2026-10-01T23:59:59.999999+07:00',
            '2026-10-01T17:00:00Z',
            '2026-10-02T00:00:00+07:00',
            '2026-10-02T16:59:59.999999Z',
            '2026-10-03T00:00:00+07:00',
            '2026-10-01 17:00:00',
            '2026-10-02T13:59:59.999999-03:00',
        ]
        for index, at in enumerate(instants):
            self.event('QA-OFFSET-' + str(index), at)
        ids = []
        for offset in (0, 2, 4):
            page = self.filtered(limit='2', offset=str(offset))
            self.assertEqual(page['total'], 5)
            self.assertEqual(page['scope_total'], 7)
            self.assertEqual(page['verification']['events'], 7)
            ids.extend(row['entity_id'] for row in page['events'])
        self.assertEqual(ids, ['QA-OFFSET-' + str(i) for i in (6, 5, 3, 2, 1)])
        self.assertEqual(len(set(ids)), 5)

    def test_invalid_legacy_instant_is_preserved_but_not_in_date_range(self):
        self.event('QA-LEGACY', 'QA invalid source timestamp')
        self.event('QA-VALID', '2026-10-02T01:00:00+00:00')
        page = self.filtered()
        self.assertEqual([row['entity_id'] for row in page['events']], ['QA-VALID'])
        self.assertEqual((page['total'], page['scope_total']), (1, 2))
        all_rows = self.service.audit_log('SIM-QUAN-TRI')['events']
        self.assertEqual(all_rows[1]['at'], 'QA invalid source timestamp')
        self.assertTrue(page['verification']['valid'])

    def test_precision_filter_preserves_actor_action_search_and_permission(self):
        at = '2026-10-02T16:59:59.999999+00:00'
        self.event('QA-target', at)
        self.event('QA-other', at)
        self.event('QA-target-action', at, action='QA_OTHER')
        self.event('QA-target-actor', at, actor='SIM-KTV-01')
        page = self.filtered(actor_id='SIM-QUAN-TRI', action='QA_EDGE', q='target')
        self.assertEqual(page['total'], 1)
        self.assertEqual([row['entity_id'] for row in page['events']], ['QA-target'])
        with self.assertRaises(Error) as caught:
            self.service.audit_log('SIM-BAO-CS1', {'day_from': '2026-10-02'})
        self.assertEqual(caught.exception.status, 403)


if __name__ == '__main__':
    unittest.main()
