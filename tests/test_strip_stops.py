# SPDX-License-Identifier: MIT
"""Verify the reviewed public ODbL stop fixture without contacting map services."""
import hashlib
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from xml.etree import ElementTree as ET

from app.services.stop_audit import audit
from scripts.strip_stops import LICENSE, build, strip, without_input_hashes


STOPS = Path(__file__).resolve().parents[1] / 'docs/open-data/stops'


class StopFixtureTests(unittest.TestCase):
    def test_offline_snapshot_reproduces_raw_audit_except_file_hashes(self):
        result = audit(STOPS / 'selected.csv', STOPS)
        self.assertEqual(len(result['candidates']), 10)
        self.assertEqual(sum(r['walk_ways'] for r in result['candidates']), 150)
        self.assertTrue(all(r['field_verified'] is False for r in result['candidates']))
        # Sorted, UTF-8 JSON from the 2026-12-27 unfiltered API responses.
        canonical = json.dumps(without_input_hashes(result), sort_keys=True).encode()
        self.assertEqual(hashlib.sha256(canonical).hexdigest(),
                         'abf2a0b3ea2b6f9778ce9af89c9d23b43eb4f298f5443ece88d361e403beab3c')

    def test_idempotent_rebuild_and_strict_attributes(self):
        allowed = {'node': {'id', 'lat', 'lon'}, 'tag': {'k', 'v'}, 'nd': {'ref'},
                   'relation': {'id'}, 'way': {'id'}, 'member': {'type', 'ref', 'role'},
                   'bounds': {'minlat', 'minlon', 'maxlat', 'maxlon'}}
        with TemporaryDirectory() as temp:
            dest = Path(temp) / 'subset'
            build(STOPS / 'selected.csv', STOPS, dest)
            for file in STOPS.glob('*.osm'):
                raw = file.read_bytes().replace(b'\r\n', b'\n')
                self.assertEqual(raw, (dest / file.name).read_bytes())
                root = ET.fromstring(raw)
                self.assertEqual(root.get('license'), LICENSE)
                self.assertEqual(root.get('upload'), 'never')
                for element in list(root.iter())[1:]:
                    self.assertEqual(set(element.attrib), allowed[element.tag])
                for t in root.iter('tag'):
                    self.assertIn(t.get('k'), {'highway', 'railway', 'route', 'station', 'name', 'name:fa',
                                               'subway', 'public_transport', 'bus', 'ref'})
            with self.assertRaises(FileExistsError):
                build(STOPS / 'selected.csv', STOPS, dest)

    def test_drop_metadata_unrelated_features_and_contacts(self):
        raw = b'''<osm><bounds minlat="34" minlon="50" maxlat="36" maxlon="52"/>
        <node id="1" lat="35" lon="51" uid="999" user="private" changeset="34">
        <tag k="railway" v="subway_entrance"/><tag k="contact:phone" v="private"/></node>
        <node id="2" lat="35" lon="51"><tag k="name" v="private"/></node></osm>'''
        filtered = strip(raw, 'metro')
        self.assertIn(b'subway_entrance', filtered)
        for token in (b'private', b'phone', b'uid=', b'changeset=', b'user=', b'id="2"'):
            self.assertNotIn(token, filtered)
        with self.assertRaises(ValueError):
            strip(b'<!DOCTYPE osm>' + raw, 'metro')
