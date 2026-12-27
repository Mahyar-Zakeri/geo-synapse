# SPDX-License-Identifier: MIT
"""Independently check the sparse permutation engine with small generated arrangements."""
import json
import math
import unittest

import numpy as np

from app.services import spatial_service as spatial
from app.services.sampling_service import haversine_distance


def line(n, step=35):
    return [(35 + math.degrees(i * step / 6371000), 51) for i in range(n)]


class SpatialSensitivityTests(unittest.TestCase):
    def setUp(self):
        self.coords = line(24)
        self.x = [1 + i % 5 for i in range(24)]

    def test_against_direct_dense_definition(self):
        result = spatial.spatial_sensitivity(self.x, self.coords, permutations=99)
        self.assertEqual(result, spatial.spatial_sensitivity(self.x, self.coords, permutations=99))
        json.dumps(result, allow_nan=False)
        self.assertEqual([r['radius_meters'] for r in result['radii']], [100, 150, 200])
        self.assertEqual(result['local_family']['tested'], 72)
        self.assertFalse(result['local_family']['resolution_sufficient'])
        x = np.asarray(self.x)
        dev = x - x.mean()
        for r in result['radii']:
            w = np.array([[int(haversine_distance(*a, *b) <= r['radius_meters']) for b in self.coords]
                          for a in self.coords], dtype=float)
            k = w.sum(axis=1)
            gi = (w @ x - x.mean()*k) / (x.std() * np.sqrt(k*(len(x)-k)/(len(x)-1)))
            np.fill_diagonal(w, 0)
            w /= w.sum(axis=1, keepdims=True)
            expected = float(dev @ w @ dev / (dev @ dev))
            self.assertAlmostEqual(r['global']['morans_i'], expected)
            self.assertAlmostEqual(r['global']['expected_i'], -1 / 23)
            rng = np.random.default_rng(42)
            draws = [rng.permutation(dev) for _ in range(99)]
            expected_hits = sum(abs(a @ w @ a / (a @ a) + 1/23) >= abs(expected + 1/23) - 1e-12
                                for a in draws)
            self.assertAlmostEqual(r['global']['p_value'], (expected_hits + 1) / 100)
            for i, (row, z) in enumerate(zip(r['local'], gi)):
                test = w[i] > 0
                test[i] = True
                hits = sum(abs(a[test].sum()) >= abs(dev[test].sum()) - 1e-12 for a in draws)
                self.assertAlmostEqual(row['p_value'], (hits + 1) / 100)
                self.assertAlmostEqual(row['gi_z_score'], z)
                self.assertEqual(row['cluster_type'], 'RESOLUTION_LIMIT')
                self.assertGreaterEqual(row['adjusted_p_value'], row['p_value'])

    def test_isolates_excluded_even_from_permuted_population(self):
        primary = spatial.spatial_sensitivity(self.x, self.coords, permutations=199)['radii'][1]
        out = spatial.spatial_sensitivity(self.x + [1], self.coords + [(35.4, 51)], permutations=199)
        band = out['radii'][1]
        self.assertEqual(band['global']['isolated_points'], 1)
        self.assertEqual(band['global']['supported_count'], 24)
        for key in ('morans_i', 'p_value', 'adjusted_p_value'):
            self.assertEqual(band['global'][key], primary['global'][key])
        self.assertEqual(band['local'][:-1], primary['local'])
        self.assertEqual(band['local'][-1]['status'], 'ISOLATED')
        self.assertIsNone(band['local'][-1]['gi_z_score'])
        self.assertIsNone(band['local'][-1]['p_value'])

    def test_insufficient_support_and_degenerate_cases(self):
        for xs, coords, status in [
            ([], [], 'INSUFFICIENT_DATA'),
            (self.x, line(24, 300), 'NO_NEIGHBORS'),
            (self.x, line(24, 1), 'COMPLETE_GRAPH'),
            (self.x, line(19) + [(36+i*.01, 51) for i in range(5)],
             'INSUFFICIENT_SUPPORT'),
            (self.x, line(23) + [line(23)[2]], 'DUPLICATE_COORDINATES'),
            ([2]*24, line(24), 'CONSTANT_VALUES'),
        ]:
            out = spatial.spatial_sensitivity(xs, coords)
            self.assertEqual(out['status'], 'NO_INFERENCE')
            for band in out['radii']:
                self.assertEqual(band['global']['status'], status)
                self.assertIsNone(band['global']['p_value'])
                self.assertFalse(any(r['p_value'] is not None for r in band['local']))

    def test_all_neighbors_site_and_unavailable_band(self):
        # Some points cover the complete study at 150 m. At 200 m they all do.
        out = spatial.spatial_sensitivity(self.x, line(24, 8))
        self.assertEqual(out['global_family']['tested'], 2)
        self.assertTrue(out['local_family']['resolution_sufficient'])
        mid = out['radii'][1]['local']
        self.assertEqual(mid[12]['status'], 'ALL_NEIGHBORS')
        self.assertIsNone(mid[12]['adjusted_p_value'])
        self.assertEqual(mid[0]['status'], 'OK')
        self.assertEqual(out['local_family']['tested'],
                         sum(r['status']=='OK' for band in out['radii'] for r in band['local']))

    def test_step_down_correction_preserves_ties_and_skips_unsupported(self):
        rows = [dict(p_value=p) for p in (.04, .01, .01, None, .012)]
        self.assertEqual(spatial._holm(rows, 999)['tested'], 4)
        self.assertEqual([r.get('adjusted_p_value') for r in rows], [.04, .04, .04, None, .04])

    def test_invalid_pairs_are_rejected_before_computing(self):
        for args in [([True], [(1, 2)]), ([1], []), ([float('nan')], [(0, 0)]),
                     ([6], [(0, 0)]), ([3], [(0, 181)]), ([4], [(float('inf'), 1)]), ([1], [(0,)])]:
            with self.assertRaises(ValueError):
                spatial.spatial_sensitivity(*args)
        for opts in [dict(seed=-1), dict(permutations=0), dict(permutations=True), dict(radius_meters=-2)]:
            with self.assertRaises(ValueError):
                spatial.calculate_global_morans_i(self.x, self.coords, **opts)
