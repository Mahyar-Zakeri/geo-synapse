# SPDX-License-Identifier: MIT
"""Field planning contract, using one public snapshot and synthetic geometries."""
import json
import unittest
from itertools import combinations
from unittest.mock import patch

import requests

from app.api.field_routes import RouteRequest
from app.services.field_routes import (MAX_OSM_BYTES, OSM_MAP, OVERPASS, _load_osm,
                                       ensure_spacing, plan_routes, snap_point)
from app.services.sampling_service import haversine_distance as distance

STATION = dict(station_id='TEST', center_lat=35, center_lon=51)
TEATR = dict(station_id='TEH_METRO_TEATR_SHAHR', center_lat=35.7012551, center_lon=51.4052694)


def feature(*points, **properties):
    geometry = (dict(type='Point', coordinates=points[0]) if len(points) == 1
                else dict(type='LineString', coordinates=list(points)))
    return dict(type='Feature', properties=properties, geometry=geometry)


def routes(*features, **options):
    data = dict(type='FeatureCollection', features=list(features))
    return plan_routes(STATION, source='geojson', network=data, **options)


class FieldRoutes(unittest.TestCase):
    def test_real_station_matches_reviewed_reachability(self):
        for radius, expected in ((100, 719.3), (200, 1345.8), (300, 2096.4)):
            plan = plan_routes(TEATR, radius_m=radius)
            summary = plan['summary']
            self.assertAlmostEqual(summary['reachable_m'], expected, places=1)
            self.assertEqual(summary['entrances'], 7)
            self.assertEqual(len(summary['entrance_lonlat']), 7)
            self.assertIn('OpenStreetMap', summary['attribution'])
            self.assertFalse(summary['approximate_entrance'])
            self.assertEqual(summary['disconnected'], 40)
            self.assertTrue(plan['samples'])
            for p in plan['samples']:
                self.assertIn(p['distance_m'], range(25, radius + 1, 25))
                snap = snap_point(plan['network'], p['latitude'], p['longitude'])
                self.assertLess(snap['snap_m'], 0.02)
                self.assertAlmostEqual(snap['distance_m'], p['distance_m'], delta=0.02)
            for p, q in combinations(plan['samples'], 2):
                self.assertGreaterEqual(distance(p['latitude'], p['longitude'],
                                                 q['latitude'], q['longitude']), 5)

    def test_no_unrelated_station_fallback(self):
        for station in (STATION, dict(TEATR, mode='brt'), dict(TEATR, center_lat=35.72)):
            with self.assertRaisesRegex(ValueError, 'محلی'):
                plan_routes(station)

    def test_manual_lines_clip_from_projected_station_and_filter_nearby(self):
        road = feature([50.998, 35.0001], [51.002, 35.0001], street_name='پیاده‌راه')
        plan = routes(road)
        summary = plan['summary']
        self.assertTrue(summary['approximate_entrance'])
        self.assertAlmostEqual(summary['snap_m'], 11.12)
        self.assertAlmostEqual(summary['reachable_m'], 200)
        self.assertEqual([p['distance_m'] for p in plan['samples']], [25, 25, 50, 50, 75, 75, 100, 100])
        self.assertTrue(all(p['street_name'] == 'پیاده‌راه' for p in plan['samples']))
        first = plan['samples'][0]
        updated = routes(road, points=[first])
        self.assertEqual(updated['summary']['skipped_nearby'], 1)
        self.assertNotIn(first, updated['samples'])

    def test_connected_bends_and_crossing_only_overpass(self):
        plan = routes(feature([51., 35.], entrance_id='entrance'),
                      feature([51, 35], [51, 35.0005], [51.002, 35.0005], segment_id='A'),
                      feature([51., 35.0005], [51., 35.0015], segment_id='B'),
                      feature([50.999, 35.0003], [51.001, 35.0003], segment_id='C'))
        summary = plan['summary']
        self.assertEqual(summary['disconnected'], 1)
        self.assertFalse(summary['approximate_entrance'])
        self.assertAlmostEqual(summary['reachable_m'], 200-distance(35, 51, 35.0005, 51))
        self.assertEqual([p['distance_m'] for p in plan['samples']], [25, 50, 75, 75, 100, 100])
        self.assertNotIn('C', {p['segment_id'] for p in plan['samples']})

    def test_two_enclosed_ends_cannot_snap_to_missing_middle(self):
        a, b = [50.9986, 35], [51.0014, 35]
        plan = routes(feature(a), feature(b), feature(a, b, segment_id='R'))
        self.assertEqual(len(plan['network']['features']), 2)
        self.assertAlmostEqual(plan['summary']['reachable_m'], 200)
        with self.assertRaises(ValueError):
            snap_point(plan['network'], 35, 51)
        result = snap_point(plan['network'], 35.00003, b[0])
        self.assertAlmostEqual(result['latitude'], 35)
        self.assertEqual(result['segment_id'], 'R')
        self.assertAlmostEqual(result['distance_m'], 0)
        self.assertAlmostEqual(result['offset_m'], distance(*a[::-1], *b[::-1]), places=3)

    def test_edit_excludes_only_self(self):
        points = [dict(point_id='P', latitude=35, longitude=51),
                  dict(point_id='Q', latitude=35.0002, longitude=51)]
        ensure_spacing(points, 35.000001, 51, ignore_id='P')
        for lat, ignore in ((35, None), (35.00019, 'P')):
            with self.assertRaises(ValueError):
                ensure_spacing(points, lat, 51, ignore_id=ignore)

    def test_minimum_step_survives_coordinate_rounding(self):
        result = routes(feature([51, 35], [51, 35.003]), step_m=5)
        self.assertEqual([p['distance_m'] for p in result['samples']], list(range(5, 101, 5)))
        for i, p in enumerate(result['samples']):
            ensure_spacing(result['samples'][:i], p['latitude'], p['longitude'])

    def test_invalid_and_detached_input(self):
        straight = feature([51, 35], [51.001, 35])
        for rows in ([], [straight, straight], [feature([51, 35.001]), straight],
                     [feature([51, 35.01], [51.001, 35.01])], [feature([51, 35], [51, 35])],
                     [feature([51, float('nan')], [51.001, 35])], [feature([51, True], [51, 35])]):
            with self.assertRaises(ValueError):
                routes(*rows)
        for options in (dict(radius_m=0), dict(step_m=4), dict(step_m=True), dict(source='geojson'),
                        dict(source='osm', network={}), dict(source='https://example.com')):
            with self.assertRaises(ValueError):
                RouteRequest(**options)
        with self.assertRaises(ValueError):
            plan_routes(STATION, source='geojson', network=dict(station_id='other'))

    @patch('app.services.field_routes.requests.post')
    def test_live_query_omits_restrictions_and_keeps_node_identity(self, post):
        nodes = [(51, 35), (51, 35.001), (51, 35.001), (51.001, 35.001), (51, 34.999)]
        elements = [dict(type='node', id=i, lon=x, lat=y) for i, (x, y) in enumerate(nodes, 1)]
        elements.extend([
            dict(type='way', id=1, nodes=[1, 2], tags={'highway': 'footway'}),
            dict(type='way', id=2, nodes=[3, 4], tags={'highway': 'steps'}),
            dict(type='way', id=3, nodes=[1, 5], tags={'highway': 'footway', 'access': 'private'}),
            dict(type='way', id=4, nodes=[1, 5], tags={'highway': 'footway'}),
            dict(type='way', id=5, nodes=[2, 3], tags={'highway': 'footway'}),
            dict(type='relation', tags={'type': 'restriction'}, members=[dict(type='way', ref=4)])])
        response = post.return_value.__enter__.return_value
        response.status_code = 200
        response.iter_content.return_value = [json.dumps(dict(elements=elements)).encode()]
        _load_osm.cache_clear()
        self.addCleanup(_load_osm.cache_clear)
        plan = plan_routes(STATION, source='osm', radius_m=200)
        self.assertEqual(plan['summary']['provider'], 'overpass')
        self.assertEqual(plan['summary']['disconnected'], 1)
        self.assertEqual(len(plan['network']['features']), 1)
        self.assertEqual(post.call_args.args, (OVERPASS,))
        self.assertFalse(post.call_args.kwargs['allow_redirects'])
        self.assertNotIn('TEST', post.call_args.kwargs['data']['data'])
        _load_osm.cache_clear()
        response.status_code = 429
        with self.assertRaisesRegex(ValueError, 'OSM'):
            plan_routes(STATION, source='osm')

    @patch('app.services.field_routes.requests.get')
    @patch('app.services.field_routes.requests.post')
    def test_bounded_map_fallback_rechecks_gate_membership_and_restrictions(self, post, get):
        gate = 2192231217
        elements = [
            dict(type='node', id=gate, lat=35.7014, lon=51.4053, tags={'railway': 'subway_entrance'}),
            dict(type='node', id=2, lat=35.7025, lon=51.4053),
            dict(type='node', id=3, lat=35.7002, lon=51.4053),
            dict(type='way', id=10, nodes=[gate, 2], tags={'highway': 'footway'}),
            dict(type='way', id=11, nodes=[gate, 3], tags={'highway': 'footway'}),
            dict(type='relation', tags={'type': 'route'}, members=[dict(type='way', ref=10)]),
            dict(type='relation', tags={'type': 'restriction'}, members=[dict(type='way', ref=11)])]
        elements.extend(dict(type='relation', id=i, tags={'public_transport': 'stop_area'},
                             members=[dict(type='node', ref=gate, role='entrance')])
                        for i in (7645440, 7645441))
        self.addCleanup(_load_osm.cache_clear)
        response = get.return_value.__enter__.return_value
        response.status_code = 200
        response.iter_content.return_value = [json.dumps(dict(elements=elements)).encode()]
        post.return_value.__enter__.return_value.status_code = 503
        for error in (None, requests.ConnectionError(), requests.Timeout()):
            _load_osm.cache_clear()
            post.side_effect = error
            plan = plan_routes(TEATR, source='osm')
            self.assertEqual(plan['summary']['provider'], 'osm_map')
            self.assertFalse(plan['summary']['approximate_entrance'])
            line, = plan['network']['features']
            self.assertEqual(line['properties']['segment_id'], 'OSM_W10')
            self.assertEqual(get.call_args.args, (OSM_MAP,))
            self.assertEqual(get.call_args.kwargs['params'], {'bbox': '51.40128,35.69801,51.40926,35.70450'})
            self.assertFalse(get.call_args.kwargs['allow_redirects'])
            self.assertTrue(plan_routes(dict(TEATR, transit='brt'), source='osm')['summary']['approximate_entrance'])
        _load_osm.cache_clear()
        response.iter_content.return_value = [json.dumps(dict(elements=elements[:-1])).encode()]
        self.assertTrue(plan_routes(TEATR, source='osm')['summary']['approximate_entrance'])
        _load_osm.cache_clear()
        response.iter_content.return_value = [b' ' * MAX_OSM_BYTES, b'{}']
        with self.assertRaisesRegex(ValueError, 'OSM'):
            plan_routes(TEATR, source='osm')

    @patch('app.services.field_routes.requests.get')
    @patch('app.services.field_routes.requests.post')
    def test_no_fallback_on_denial_rate_limit_or_malformed_response(self, post, get):
        _load_osm.cache_clear()
        self.addCleanup(_load_osm.cache_clear)
        response = post.return_value.__enter__.return_value
        response.iter_content.return_value = [b'not JSON']
        for status in (200, 302, 400, 403, 429):
            response.status_code = status
            with self.assertRaisesRegex(ValueError, 'OSM'):
                plan_routes(STATION, source='osm')
        get.assert_not_called()
