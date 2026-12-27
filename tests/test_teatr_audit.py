# SPDX-License-Identifier: MIT
import csv
import json
import math
from pathlib import Path
import tempfile
import unittest

from app.services.teatr_audit import SNAPSHOT, RECHECK, audit, export
from app.services.network_service import analyze_network
from app.services.sampling_service import haversine_distance


class TeatrAuditTests(unittest.TestCase):
    def test_stops_agree_and_unconnected_gate_is_explicit(self):
        summary, _, _, entrances, draft = audit()
        self.assertEqual(len(entrances['features']), 8)
        self.assertEqual(len(summary['entrances']), 7)
        self.assertEqual({f['properties']['entrance'] for f in entrances['features']
                          if not f['properties']['included']}, {RECHECK})
        self.assertEqual(sum(summary['omissions'].values()) + summary['retained_ways'], 70)
        self.assertEqual(summary['segments'], 92)
        self.assertEqual(len(summary['disconnected_segments']), 40)
        self.assertIn('review_required', draft)
        with self.assertRaises(ValueError):
            analyze_network(draft)

    def test_distances_confirmed_by_independent_relaxation(self):
        summary, layers, _, _, draft = audit()
        # Relax every undirected edge until convergence, independent of Dijkstra.
        graph, best = [], {}
        for e in draft['corridors']:
            a, b = e['from_node'], e['to_node']
            length = sum(haversine_distance(*x, *y) for x, y in zip(e['vertices'], e['vertices'][1:]))
            graph.append((a, b, length))
            best[a] = best[b] = math.inf
        best.update(dict.fromkeys(draft['entrances'], 0))
        for _ in range(len(best)):
            for a, b, length in graph:
                best[b] = min(best[b], best[a] + length)
                best[a] = min(best[a], best[b] + length)
        for row, expected in zip(summary['scenarios'], [719.28724, 1345.83146, 2096.44117], strict=True):
            r = row['radius_m']
            reachable = sum(min(length, max(0, r-best[a]) + max(0, r-best[b])) for a, b, length in graph)
            self.assertAlmostEqual(row['reachable_m'], reachable)
            self.assertAlmostEqual(reachable, expected, places=4)
            self.assertAlmostEqual(row['missing_lit_m'], reachable)
            self.assertIsNone(row['station_score'])
            self.assertEqual(row['coverage'], 0)
            self.assertTrue(all(f['properties']['osm_lit'] is None and f['properties']['score'] is None
                                for f in layers[r]['features']))

    def test_sampling_covers_each_clipped_interval_once(self):
        summary, _, plan, _, _ = audit()
        ids = set()
        total = 0
        for feature in plan['features']:
            p = feature['properties']
            ids.add(p['target_id'])
            width = p['end_m'] - p['start_m']
            self.assertTrue(0 < width <= 25.000001)
            total += width
            x, y = feature['geometry']['coordinates']
            self.assertTrue(51.40095 < x < 51.4098 and 35.6976 < y < 35.7049)
        self.assertEqual(len(ids), 112)
        self.assertAlmostEqual(total, summary['scenarios'][-1]['reachable_m'])

    def test_field_sheet_contains_no_observations_or_assumed_permissions(self):
        with tempfile.TemporaryDirectory() as folder:
            out = Path(folder) / 'exports'
            export(out)
            with (out / 'fieldwork.csv').open(encoding='utf-8-sig', newline='') as f:
                rows = list(csv.DictReader(f))
            points = json.loads((out / 'targets.geojson').read_bytes())['features']
            self.assertEqual(len({r['target_id'] for r in rows}), 112)
            for row, point in zip(rows, points, strict=True):
                self.assertEqual(row['target_id'], point['properties']['target_id'])
                self.assertEqual(row['status'], 'verify_before_capture')
                self.assertEqual(int(row['mapped_crossing']), point['properties']['crossing'])
                self.assertAlmostEqual(float(row['planned_lon']), point['geometry']['coordinates'][0])
                self.assertAlmostEqual(float(row['planned_lat']), point['geometry']['coordinates'][1])
                self.assertIn('ODbL', row['attribution'])
                for key in ('actual_lat', 'actual_lon', 'visible_start_m', 'visible_end_m',
                            'image_id', 'visit_date', 'rights_confirmed', 'privacy_checked'):
                    self.assertEqual(row[key], '')

    def test_frozen_snapshot_and_export(self):
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder)
            edited = path / 'edited.xml'
            edited.write_bytes(SNAPSHOT.read_bytes() + b' ')
            with self.assertRaisesRegex(ValueError, 'pinned'):
                audit(edited)
            export(path/'result')
            self.assertIn('تئاتر شهر', (path/'result/report.html').read_text(encoding='utf-8'))
            self.assertEqual(len(json.loads((path/'result/targets.geojson').read_bytes())['features']), 112)
            with self.assertRaises(FileExistsError):
                export(path/'result')
