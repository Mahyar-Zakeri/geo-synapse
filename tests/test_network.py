# SPDX-License-Identifier: MIT
"""Synthetic walking networks and dashboard pilot reports. No imagery is needed."""
import json
import tempfile
import unittest
from copy import deepcopy
from pathlib import Path
from unittest.mock import patch

from app.models.evaluation import PROMPT_LEVELS
from app.prompts.rubrics import INDICES_METADATA
from app.services.benchmark_service import MODELS
from app.services.network_service import analyze_network, main
from app.services.sampling_service import haversine_distance

EXAMPLE = Path(__file__).resolve().parents[1] / 'docs/examples/network.json'
CONDITION = dict(model=MODELS[0], level='EXPERT')


def rating(value):
    record = {key: dict(score=value, is_judgeable=value is not None, reason='test')
              for key in INDICES_METADATA}
    return dict(record, overall_quality=value, visual_evidence_summary='test')


def pilot(data):
    # Two overlapping views on A, one on B, one unreachable and one unjudgeable.
    assignments = [('A', 10, 50, 1), ('A', 30, 70, 5), ('B', 0, 80, 5), ('C', 0, 80, 1), ('A', 80, 100, 1)]
    data.update(cohort_id='sample', assignments=[
        dict(segment_id=segment, start_m=start, end_m=end, image_id=str(i))
        for i, (segment, start, end, _) in enumerate(assignments)
    ])
    scores = {name: {str(i): {level: rating(value) for level in PROMPT_LEVELS}
                     for i, (_, _, _, value) in enumerate(assignments)} for name in MODELS}
    scores[MODELS[1]]['4']['BASE']['overall_quality'] = None
    return dict(manifest=dict(station_id=data['station_id'], dataset_split='pilot', version=1, models=list(MODELS),
                              images=[dict(image_id=str(i)) for i in range(len(assignments))]),
                cohort_id='sample', scores=scores, identities={name: {'digest': 'test', 'runtime': 'fixture'} for name in MODELS},
                indicators={'overall_quality': {'common_image_ids': ['0', '1', '2', '3']},
                            'route_continuity': {'common_image_ids': ['0', '1', '2', '3', '4']}})


class NetworkTests(unittest.TestCase):
    def setUp(self):
        self.data = json.loads(EXAMPLE.read_text(encoding='utf-8'))

    def test_walk_distance_not_radius_and_no_invented_score(self):
        summary, layers = analyze_network(self.data)
        self.assertEqual(summary['disconnected_segments'], ['C'])
        for row in summary['scenarios']:
            self.assertAlmostEqual(row['reachable_m'], row['radius_m'])
            self.assertEqual(row['coverage'], 0)
            self.assertIsNone(row['station_score'])
        feature, = layers[100]['features']
        self.assertEqual(feature['properties']['segment_id'], 'A')
        coordinates = feature['geometry']['coordinates']
        self.assertEqual(coordinates[:2], [[51.0, 35.0], [51.0, 35.0005]])
        self.assertLess(coordinates[-1][0], 51.001)
        self.assertAlmostEqual(sum(haversine_distance(*a[::-1], *b[::-1])
                                   for a, b in zip(coordinates, coordinates[1:])), 100, places=5)

    def test_two_entrances_union_without_double_counting(self):
        self.data['entrances'] = ['gate', 'corner', 'end']
        summary, layers = analyze_network(self.data)
        first, second, third = summary['scenarios']
        a, b1, b2 = [f['properties'] for f in layers[100]['features']]
        self.assertLess(b1['end_m'], b2['start_m'])
        self.assertAlmostEqual(first['reachable_m'], a['length_m'] + 200)
        self.assertAlmostEqual(second['reachable_m'], third['reachable_m'])
        self.assertAlmostEqual(second['reachable_m'], a['length_m'] + b2['end_m'])

    def test_observed_intervals_weighted_once_and_clipped(self):
        report = pilot(self.data)
        summary, layers = analyze_network(self.data, report, **CONDITION)
        first, second, third = summary['scenarios']
        self.assertEqual(summary['paired_assigned_images'], 4)
        self.assertEqual([f['properties']['score'] for f in layers[100]['features']], [None, 1, 3, 5, None])
        self.assertEqual(first['rated_m'], 60)
        self.assertAlmostEqual(first['coverage'], .6)
        self.assertEqual(first['station_score'], 3)
        b = sum(f['properties']['length_m'] for f in layers[200]['features'] if f['properties']['segment_id'] == 'B')
        self.assertTrue(0 < b < 80)
        self.assertAlmostEqual(second['rated_m'], 60 + b)
        self.assertAlmostEqual(second['station_score'], (60 * 3 + b * 5) / (60 + b))
        self.assertEqual(third['rated_m'], 140)
        self.assertAlmostEqual(third['station_score'], (60 * 3 + 80 * 5) / 140)
        by_item, _ = analyze_network(self.data, report, indicator='route_continuity', **CONDITION)
        self.assertEqual(by_item['scenarios'][0]['rated_m'], 80)

    def test_missing_score_is_unrated_even_when_selected_condition_succeeded(self):
        report = pilot(self.data)
        del report['scores'][MODELS[1]]['0']['BASE']
        report['indicators']['overall_quality']['common_image_ids'].remove('0')
        summary, _ = analyze_network(self.data, report, **CONDITION)
        self.assertEqual(summary['scenarios'][0]['rated_m'], 40)
        self.assertEqual(summary['scenarios'][0]['station_score'], 5)

    def test_invalid_topology(self):
        for field, value in [('segment_id', 'A'), ('from_node', 'gate'), ('vertices', [[35, 51], [35, 51]]),
                             ('vertices', [[-91, 51], [35, 51]]), ('vertices', [[35, 51], [35, float('nan')]])]:
            with self.subTest(field=field), self.assertRaises(ValueError):
                network = deepcopy(self.data)
                network['corridors'][1][field] = value
                analyze_network(network)
        self.data['entrances'] = ['unknown']
        with self.assertRaises(ValueError):
            analyze_network(self.data)

    def test_rejects_stale_or_unreviewed_assignments(self):
        report = pilot(self.data)
        for field, value in [('image_id', 'missing'), ('image_id', '1'), ('segment_id', 'unknown'),
                             ('end_m', 200), ('end_m', 10), ('start_m', -1)]:
            with self.subTest(field=field), self.assertRaises(ValueError):
                network = deepcopy(self.data)
                network['assignments'][0][field] = value
                analyze_network(network, report, **CONDITION)
        for field in ('station_id', 'cohort_id'):
            with self.subTest(field=field), self.assertRaises(ValueError):
                analyze_network({**self.data, field: 'different'}, report, **CONDITION)
        report['indicators']['overall_quality']['common_image_ids'].append('4')
        with self.assertRaises(ValueError):
            analyze_network(self.data, report, **CONDITION)
        with self.assertRaises(ValueError):
            analyze_network(self.data)

    def test_respects_frozen_segment_review_and_accepts_legacy_views(self):
        report = pilot(self.data)
        images = report['manifest']['images']
        images[0]['reviewed_segment_id'] = 'A'
        images[1]['reviewed_segment_id'] = ' '
        images[2]['reviewed_segment_id'] = None
        analyze_network(self.data, report, **CONDITION)
        images[0]['reviewed_segment_id'] = 'B'
        with self.assertRaisesRegex(ValueError, 'reviewed segment'):
            analyze_network(self.data, report, **CONDITION)

    def test_cli_exports_layers_without_raw_ratings(self):
        report = pilot(self.data)
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            network_path, report_path, output = root / 'network.json', root / 'report.json', root / 'gis'
            network_path.write_text(json.dumps(self.data), encoding='utf-8')
            report_path.write_text(json.dumps(report), encoding='utf-8')
            with patch('sys.argv', ['network', str(network_path), '--report', str(report_path),
                                    '--model', MODELS[0], '--level', 'EXPERT', '--output', str(output)]):
                main()
            self.assertEqual(len(list(output.glob('*.geojson'))), 3)
            layer = (output / 'walk-100m.geojson').read_text(encoding='utf-8')
            self.assertEqual(json.loads(layer)['type'], 'FeatureCollection')
            self.assertNotIn('visual_evidence_summary', layer)
            self.assertEqual(json.loads((output / 'summary.json').read_text(encoding='utf-8'))['paired_images'], 4)
