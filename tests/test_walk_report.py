# SPDX-License-Identifier: MIT
"""Synthetic connected paths with independent graph nodes at the same coordinates."""
import json
import tempfile
import unittest
from contextlib import redirect_stderr
from io import StringIO
from pathlib import Path
from unittest.mock import patch

from app.models.evaluation import PROMPT_LEVELS
from app.prompts.rubrics import INDICES_METADATA
from app.services.benchmark_service import MODELS
from app.services.sampling_service import haversine_distance
from app.services.walk_report import analyze_walk, main, render_html

EXAMPLE = Path(__file__).resolve().parents[1] / 'docs/examples/network.json'
CONDITION = dict(model=MODELS[0], level='EXPERT')
GATE, CORNER, END, BRIDGE = [35, 51], [35.0005, 51], [35.001, 51], [35.0005, 51.0005]
A = haversine_distance(*GATE, *CORNER)
B = haversine_distance(*END, *CORNER)
C = haversine_distance(*CORNER, *BRIDGE)


def fixture(spans):
    rows = [dict(image_id=str(i), segment_id=s, start_m=a, end_m=b) for i, (s, a, b, _) in enumerate(spans)]
    network = dict(station_id='test', entrances=['entry', 'overpass'], cohort_id='fixture', assignments=rows,
                   corridors=[dict(segment_id='A', from_node='entry', to_node='junction', vertices=[GATE, CORNER]),
                              dict(segment_id='B', from_node='end', to_node='junction', vertices=[END, CORNER]),
                              dict(segment_id='C', from_node='overpass', to_node='exit', vertices=[CORNER, BRIDGE])])

    def rating(value):
        data = {key: dict(score=value, is_judgeable=True, reason='test') for key in INDICES_METADATA}
        return dict(data, overall_quality=value, visual_evidence_summary='test')

    ids = [r['image_id'] for r in rows]
    scores = {m: {i: {p: rating(v) for p in PROMPT_LEVELS}
                  for i, (_, _, _, v) in zip(ids, spans)} for m in MODELS}
    report = dict(manifest=dict(station_id='test', dataset_split='pilot', version=1, models=list(MODELS),
                                images=[dict(image_id=i) for i in ids]),
                  cohort_id='fixture', scores=scores, identities={m: dict(digest='abc', runtime='test') for m in MODELS},
                  indicators={'overall_quality': {'common_image_ids': ids}})
    return network, report


class WalkReportTests(unittest.TestCase):
    def test_component_uses_shared_node_ids_and_respects_clipping(self):
        data, report = fixture([('B', 0, B, 2), ('C', 0, C, 1), ('A', 0, A, 2)])
        summary, layers = analyze_walk(data, report, minimum_m=60, **CONDITION)
        first, second, _ = summary['scenarios']
        path, bridge = first['components']
        self.assertEqual(path['segment_ids'], ['A', 'B'])
        self.assertAlmostEqual(path['length_m'], 100)
        self.assertAlmostEqual(second['components'][0]['length_m'], A + B)
        self.assertEqual(bridge['segment_ids'], ['C'])
        self.assertFalse(bridge['candidate'])
        self.assertEqual([s['candidate_count'] for s in first['sensitivity']], [0, 1, 1])
        self.assertEqual([p['properties']['review_class'] for p in layers[100]['features']],
                         ['candidate', 'candidate', 'short'])
        data['corridors'].reverse()
        shuffled, _ = analyze_walk(data, report, minimum_m=60, **CONDITION)
        self.assertEqual(first['components'], shuffled['scenarios'][0]['components'])

    def test_intervals_merge_without_duplicate_length_but_no_bridge_over_gaps(self):
        spans = [('A', 0, 30, 1), ('A', 10, 35, 2), ('A', 35.01, A, 2), ('B', 0, B, 4), ('C', 0, C, 4)]
        summary, layers = analyze_walk(*fixture(spans), minimum_m=25, **CONDITION)
        first = summary['scenarios'][0]
        self.assertAlmostEqual(first['missing_m'], .01)
        left, right = first['components']
        self.assertEqual(left['length_m'], 35)
        self.assertAlmostEqual(left['observed_mean'], (10 + 20 * 1.5 + 5 * 2) / 35)
        self.assertFalse(right['candidate'])
        self.assertAlmostEqual(first['sensitivity'][1]['low_m'], A - .01)
        features = [f['properties'] for f in layers[100]['features']]
        self.assertEqual([p['candidate'] for p in features], [True, True, True, None, False, False, False])

    def test_only_observed_mean_when_coverage_below_floor(self):
        summary, layers = analyze_walk(*fixture([('A', 0, A, 1)]), **CONDITION)
        for row in summary['scenarios']:
            self.assertEqual(row['status'], 'low_coverage')
            self.assertEqual(row['observed_mean'], 1)
            for key in ['components', 'sensitivity', 'station_score']:
                self.assertIsNone(row[key])
            self.assertTrue(all(f['properties']['candidate'] is None for f in layers[row['radius_m']]['features']))
        self.assertEqual(layers[100]['features'][0]['properties']['review_class'], 'withheld')

    def test_no_low_spans_is_distinct_from_unknown(self):
        summary, _ = analyze_walk(*fixture([('A', 0, A, 5), ('B', 0, B, 4), ('C', 0, C, 3)]),
                                  coverage_floor=1, **CONDITION)
        for row in summary['scenarios']:
            self.assertEqual(row['components'], [])
            self.assertEqual(row['sensitivity'][1]['candidate_count'], 0)

    def test_html_escapes_metadata_and_has_no_external_assets(self):
        data, report = fixture([('A', 0, A, 1), ('B', 0, B, 3), ('C', 0, C, 2)])
        data['attribution'] = data['corridors'][0]['street_name'] = '</title><script>alert("X")</script>'
        html = render_html(*analyze_walk(data, report, **CONDITION))
        self.assertEqual(html.count('<svg '), 3)
        self.assertIn('&lt;script&gt;', html)
        self.assertIn("default-src 'none'", html)
        self.assertNotIn('<script', html)
        self.assertNotIn('https://', html)
        self.assertIn('100-1', html)

    def test_bad_options(self):
        data = json.loads(EXAMPLE.read_text(encoding='utf-8'))
        for options in (dict(threshold=0), dict(alternatives=[6]), dict(alternatives=[float('nan')]),
                        dict(coverage_floor=1.5), dict(coverage_floor=0), dict(minimum_m=float('inf')),
                        dict(minimum_m=0)):
            with self.subTest(options=options), self.assertRaises(ValueError):
                analyze_walk(data, **options)

    def test_unrated_cli_and_no_overwrite(self):
        with tempfile.TemporaryDirectory() as root:
            output = Path(root) / 'report'
            with patch('sys.argv', ['walk_report', str(EXAMPLE), '--output', str(output)]):
                main()
                with self.assertRaises(SystemExit), redirect_stderr(StringIO()):
                    main()
            self.assertTrue((output / 'report.html').exists())
            summary = json.loads((output / 'summary.json').read_text(encoding='utf-8'))
            self.assertEqual(summary['disconnected_segments'], ['C'])
            for row in summary['scenarios']:
                radius = row['radius_m']
                self.assertAlmostEqual(row['missing_m'], radius)
                self.assertEqual(row['status'], 'unrated')
                self.assertIsNone(row['station_score'])
                self.assertIsNone(row['sensitivity'])
                layer = json.loads((output / f'walk-{radius}m.geojson').read_text(encoding='utf-8'))
                self.assertTrue(all(p['properties']['review_class'] == 'unrated' for p in layer['features']))
