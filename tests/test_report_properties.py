"""Generated functional properties for the public report payload and its presentation."""
from contextlib import ExitStack
from datetime import date, datetime, timedelta, timezone
from itertools import product
from random import Random
import unittest
from unittest.mock import patch

from cmms.report_exports import export_context
from cmms.reports import Reports, TITLES
from tests import test_reports


class ReportProperties(unittest.TestCase):
    def test_summary_displays_actual_percentages_including_zero_and_marks_absent_data(self):
        service = Reports(None)
        for metrics, expected in (([], 'Chưa đủ dữ liệu'), ([None], 'Chưa đủ dữ liệu'),
                                  ([0], '0%'), ([0.0], '0.0%'), ([33.33], '33.33%'), ([100], '100%')):
            with self.subTest(metrics=metrics), ExitStack() as group:
                for name in TITLES:
                    data = [{'id': 'pm_on_time_rate', 'value': val} for val in metrics] if name == 'maintenance' else []
                    group.enter_context(patch.object(service, '_' + name, return_value=([], data, [], [], [], '')))
                rows, *_ = service._summary({})
                self.assertEqual(len(rows), 7)
                self.assertTrue(rows[2]['result'].endswith('tỷ lệ có bằng chứng đúng hạn: ' + expected + '.'))
                self.assertIn('trung vị Chưa đủ dữ liệu giờ', rows[3]['result'])

    def test_missing_department_label_is_independent_of_unrelated_options(self):
        rng = Random(20261201)
        for size in (0, 1, 2, 7, 32):
            options = [{'id': 'D-' + str(i), 'name': 'Khoa ' + str(i)} for i in range(size)]
            for explicit, reverse in product((False, True), repeat=2):
                entries = list(options)
                rng.shuffle(entries)
                if explicit:
                    entries.insert(size // 2, {'id': '__MISSING__', 'name': 'Khoa đối soát'})
                if reverse:
                    entries.reverse()
                report = {'generated_at': '2026-01-01T00:00:00Z', 'options': {'departments': entries}}
                with self.subTest(size=size, explicit=explicit, reverse=reverse):
                    label = export_context(report, {'department_id': '__MISSING__'})['department']
                    self.assertEqual(label, 'Khoa đối soát' if explicit else 'Chưa liên kết khoa', 'PROPERTY: department label')
                    self.assertEqual(export_context(report, {'department_id': 'D-unknown'})['department'], 'D-unknown')

    def test_reliability_uses_adjacent_instants_across_offset_and_period_boundaries(self):
        service = Reports(None)
        rng = Random(116)
        zone = timezone(timedelta(hours=7))
        for day, count in product((date(2024, 2, 29), date(2026, 1, 1), date(2026, 12, 31)), (0, 1, 3, 17)):
            start = datetime.combine(day, datetime.min.time(), zone)
            epoch = datetime(1970, 1, 1, tzinfo=timezone.utc)
            lower = (start - epoch) // timedelta(microseconds=1)
            span = 86_400_000_000
            offsets = [-1, 0, 0, span-1, span] + [rng.randrange(-span*3, span*3) for _ in range(count)]
            records = []
            for i, offset in enumerate(offsets):
                origin_zone = timezone(timedelta(hours=rng.choice((-12, -5, 0, 7, 14))))
                instant = (start+timedelta(microseconds=offset)).astimezone(origin_zone)
                records.append((offset, f'Q-{i:03d}', instant.isoformat()))
            rng.shuffle(records)
            events = [{'row': {'device_id': 'D', 'created_at': stamp, 'request_id': key}} for _, key, stamp in records]
            events.append({'row': {'device_id': 'D', 'created_at': 'unknown', 'request_id': 'NO-TIME'}})
            ctx = {'bounds': (lower, lower+span), 'query': '', 'requests': events,
                   'device_rows': {'D': {'device_id': 'D'}, 'empty': {'device_id': 'empty'}}}
            rows, metrics, *_ = service._reliability(ctx)
            # Oracle works in integer offsets from local midnight, independently of ISO parsing.
            ordered = sorted(records)
            selected = [(n, entry) for n, entry in enumerate(ordered) if 0 <= entry[0] < span]
            pairs = [(ordered[n-1], entry) for n, entry in selected if n]
            with self.subTest(day=day, random_count=count):
                self.assertEqual(rows[0]['reports_in_period'], len(selected))
                self.assertEqual(rows[0]['intervals_count'], len(pairs))
                self.assertEqual(rows[0]['latest_report_at'], selected[-1][1][2])
                self.assertEqual(rows[0]['previous_report_at'], pairs[-1][0][2])
                self.assertEqual(rows[0]['last_interval_days'], round((pairs[-1][1][0]-pairs[-1][0][0])/span, 2))
                self.assertEqual(ctx['interval_sources']['D'], {entry[1] for pair in pairs for entry in pair})
                self.assertEqual(ctx['interval_sources']['empty'], set())
                self.assertIsNone(rows[1]['latest_report_at'])
                self.assertIsNone(next(m['value'] for m in metrics if m['id'] == 'mtbf'))


    def test_predecessor_and_export_sources_are_scoped_to_each_matching_device(self):
        epoch = datetime(1970, 1, 1, tzinfo=timezone.utc)
        groups = {'older-only': [-7, -1], 'new': [0], 'mixed': [-9000, -1, -1, 0, 9, 10],
                  'later': [10, 11], 'empty': []}
        records = []
        for device, offsets in groups.items():
            for i, offset in enumerate(offsets):
                records.append((device, offset, f'{device}-{i}', (epoch+timedelta(microseconds=offset)).isoformat()))
        for seed, query in product(range(7), ('', 'mixed')):
            Random(seed).shuffle(records)
            ctx = {'bounds': (0, 10), 'query': query,
                   'device_rows': {d: {'device_id': d} for d in groups},
                   'requests': [{'row': {'device_id': d, 'request_id': k, 'created_at': t}} for d, _, k, t in records]}
            rows, *_ = Reports(None)._reliability(ctx)
            visible = {d for d in groups if not query or d == query}
            with self.subTest(seed=seed, query=query):
                self.assertEqual({row['device_id'] for row in rows}, visible)
                self.assertEqual(set(ctx['interval_sources']), visible)
                for row in rows:
                    device = row['device_id']
                    history = sorted((n, k, t) for d, n, k, t in records if d == device)
                    cohort = [i for i, (n, _, _) in enumerate(history) if 0 <= n < 10]
                    sources = {history[i][1] for i in cohort} | {history[i-1][1] for i in cohort if i}
                    self.assertEqual(ctx['interval_sources'][device], sources)
                    self.assertEqual(row['reports_in_period'], len(cohort))
                    self.assertEqual(row['intervals_count'], sum(i > 0 for i in cohort))
                    last = cohort[-1] if cohort else None
                    self.assertEqual(row['latest_report_at'], history[last][2] if last is not None else None)
                    self.assertEqual(row['previous_report_at'], history[last-1][2] if last else None)


class ReportRangeProperties(unittest.TestCase):
    def test_detail_and_summary_repair_cohort_agree_with_generated_vietnam_days(self):
        # Use the existing synthetic database builder without inheriting/re-running its whole suite.
        fixture = test_reports.ReportsTests()
        test_reports.ReportsTests.setUpClass()
        self.addCleanup(test_reports.ReportsTests.doClassCleanups)
        fixture.setUp()
        self.addCleanup(fixture.doCleanups)
        rng = Random(20261201)
        for year, month, day in ((2024, 2, 29), (2025, 12, 31), (2026, 1, 1)):
            start = datetime(year, month, day, tzinfo=timezone(timedelta(hours=7)))
            for n, delta in enumerate((-1, 0, 1, 100, 86_399_999_999, 86_400_000_000)):
                request_id = f'PROP-{year}-{month}-{day}-{n}'
                instant = (start+timedelta(microseconds=delta)).astimezone(timezone(timedelta(hours=rng.choice((-8, 0, 7, 12)))))
                fixture.request(request_id, instant.isoformat())
        for year, month, day in ((2024, 2, 29), (2025, 12, 31), (2026, 1, 1)):
            key = date(year, month, day).isoformat()
            prefix = f'PROP-{year}-{month}-{day}-'
            filters = {'from': key, 'to': key, 'q': prefix}
            detail = fixture.read('repairs', **filters)
            summary = fixture.read('summary', **filters)
            expected_ids = {prefix+str(i) for i in (1, 2, 3, 4)}
            with self.subTest(day=key):
                self.assertEqual({r['request_id'] for r in detail['rows']}, expected_ids)
                section = next(s for s in summary['sections'] if s['report'] == 'repairs')
                self.assertEqual(section['metrics'], detail['metrics'])
                self.assertEqual(section['total'], detail['total'])
