# SPDX-License-Identifier: MIT
"""Synthetic OSM snippets, including unrelated transit nodes and stop areas."""
import csv
import json
import tempfile
import unittest
from pathlib import Path

from app.services.stop_audit import audit, audit_one


def xml(*items):
    return ('<osm><bounds minlat="34.99" maxlat="35.01" minlon="50.99" maxlon="51.01"/>'
            + ''.join(items) + '</osm>').encode()


def node(key, lat=35, **tags):
    body = ''.join(f'<tag k="{k}" v="{v}"/>' for k, v in tags.items())
    return f'<node id="{key}" lat="{lat}" lon="51" user="not-published">{body}</node>'


def member(ref, role):
    return f'<member type="node" ref="{ref}" role="{role}"/>'


BUS = dict(mode='brt', candidate_id='brt-0123456789abcdef', source_ids='["2108"]', lines='110',
           name_fa='مترو صادقیه', lat=35, lon=51, status='selected')
METRO = dict(BUS, mode='metro', candidate_id='metro-0123456789abcdef', name_fa='آهنگ')
BUS_TAGS = dict(highway='bus_stop', public_transport='platform', ref='2108', name='متروصادقيه')
PLATFORM = node(1, **BUS_TAGS)
ROUTE = ('<relation id="12"><tag k="route" v="bus"/><tag k="ref" v="110;910"/>'
         + member(1, 'platform') + '</relation>')
WALK = '<way id="9"><nd ref="1"/><nd ref="3"/><tag k="highway" v="footway"/></way>'
RAIL = node(2, railway='station', station='subway', name='آهنگ')
AREA = ('<relation id="7"><tag k="public_transport" v="stop_area"/>'
        + member(2, 'station') + member(1, 'entrance') + member(4, 'entrance') + '</relation>')


class StopAuditTests(unittest.TestCase):
    def test_exact_bus_platform_name_code_route_and_explicit_node(self):
        other = node(8, **dict(BUS_TAGS, ref='2107'))
        result = audit_one(BUS, xml(PLATFORM, other, node(3, lat=35.001), WALK, ROUTE))
        self.assertEqual(result['platforms_on_walk_ways'], 1)
        self.assertEqual(result['corroborated_platforms'], 1)
        self.assertEqual(result['other_same_name_platforms'][0]['other_ref'], '2107')
        self.assertNotIn('not-published', json.dumps(result))
        self.assertFalse(result['field_verified'])

    def test_nearby_bus_name_or_non_matching_route_does_not_confirm_brt(self):
        for variant, route, status in (
            (node(1, **dict(BUS_TAGS, ref='11')), ROUTE, 'missing_ref'),
            (node(1, **dict(BUS_TAGS, public_transport='stop_position')), ROUTE, 'missing_ref'),
            (node(1, **dict(BUS_TAGS, name='دیگر')), ROUTE, 'name_review'),
            (PLATFORM, ROUTE.replace('110;910', '1110;910'), 'route_review'),
            (PLATFORM, ROUTE.replace('platform', 'stop'), 'route_review'),
            (PLATFORM + node(2, **BUS_TAGS), ROUTE, 'duplicate_ref')):
            with self.subTest(status=status):
                result = audit_one(BUS, xml(variant, route))
                self.assertEqual(result['platform_checks'][0]['state'], status)
                self.assertEqual(result['unresolved_lines'], ['110'])
                self.assertEqual(result['corroborated_platforms'], 0)

    def test_metro_does_not_snap_or_count_off_extract_members(self):
        gate = node(1, railway='subway_entrance')
        raw = xml(RAIL, gate, node(3), node(4, lat=35.2, railway='subway_entrance'), AREA,
                  WALK.replace('ref="1"', 'ref="2"'))
        result = audit_one(METRO, raw)
        self.assertEqual(result['linked_entrances'], 1)
        self.assertEqual(result['linked_on_walk_ways'], 0)
        self.assertEqual(result['unresolved_entrance_members'], ['4'])
        self.assertEqual(result['walk_ways'], 1)
        self.assertIsNone(audit_one(dict(METRO, name_fa='نام دیگر'), raw)['unique_exact_node'])

    def test_nearby_gate_is_not_an_explicit_role(self):
        raw = xml(RAIL, node(1, railway='subway_entrance'), node(3, lat=35.001), WALK,
                  AREA.replace('role="entrance"', 'role=""'))
        result = audit_one(METRO, raw)
        self.assertEqual(result['linked_entrances'], 0)
        self.assertEqual(result['entrances_on_walk_ways'], 1)
        self.assertEqual(result['entrances'][0]['stop_area_roles'], {'7': ''})

    def test_bounds_and_dtd(self):
        with self.assertRaises(ValueError):
            audit_one(dict(METRO, lat=33), xml())
        with self.assertRaises(ValueError):
            audit_one(METRO, b'<!DOCTYPE osm>' + xml())

    def test_only_selected_rows_are_read_and_paths_are_constrained(self):
        with tempfile.TemporaryDirectory() as tmp:
            folder = Path(tmp)
            (folder / (BUS['candidate_id'] + '.osm')).write_bytes(xml(PLATFORM, ROUTE))
            source = folder / 'candidates.csv'
            with source.open('w', encoding='utf-8-sig', newline='') as handle:
                writer = csv.DictWriter(handle, fieldnames=BUS)
                writer.writeheader()
                writer.writerows([BUS, dict(METRO, status='reserve')])
            self.assertEqual(audit(source, folder)['totals']['corroborated_platforms'], 1)
            with source.open('a', encoding='utf-8', newline='') as handle:
                csv.DictWriter(handle, fieldnames=BUS).writerow(dict(BUS, candidate_id='../escape'))
            with self.assertRaises(ValueError):
                audit(source, folder)
