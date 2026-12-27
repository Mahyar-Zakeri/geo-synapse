# SPDX-License-Identifier: MIT
"""Local synthetic OSM fixtures only."""
import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from app.services.import_footways import build_draft, main
from app.services.network_service import analyze_network


NODES = """
<node id="1" lat="35" lon="51"/>
<node id="2" lat="35" lon="51.0001"/>
<node id="3" lat="35" lon="51.0002"/>
<node id="4" lat="35" lon="51.0003"/>
<node id="5" lat="35" lon="51.0004"/>
<node id="6" lat="35.0001" lon="51.0003"/>
<node id="7" lat="34.9999" lon="51.0002"/>
<node id="8" lat="35.0001" lon="51.0002"/>
<node id="9" lat="35.0002" lon="51.0003"><tag k="barrier" v="gate"/></node>
"""


def way(wid, refs, kind='footway', **tags):
    children = ''.join(f'<nd ref="{ref}"/>' for ref in refs)
    children += ''.join(f'<tag k="{k}" v="{v}"/>' for k, v in tags.items())
    return f'<way id="{wid}">{children}<tag k="highway" v="{kind}"/></way>'


class FootwayImportTests(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.path = Path(folder.name) / 'sample.osm'

    def write(self, content):
        self.path.write_text(f'<osm version="0.6">{NODES}{content}</osm>', encoding='utf-8')

    def test_cli_splits_shared_nodes_and_entrances_but_not_drawing_intersections(self):
        self.write(way(10, [1, 2, 3, 4, 5], **{'name:fa': 'مسیر'}) + way(11, [4, 6], 'steps')
                   + way(12, [7, 8], 'pedestrian'))
        output = self.path.with_suffix('.json')
        with patch('sys.argv', ['import_footways', str(self.path), '--station-id', 'DEMO', '--entrance', '2',
                                '--entrance', '5', '--output', str(output)]):
            main()
        draft = json.loads(output.read_text(encoding='utf-8'))
        self.assertEqual(draft['entrances'], ['2', '5'])
        self.assertEqual(len(draft['corridors']), 5)
        bend = draft['corridors'][1]
        self.assertEqual((bend['from_node'], bend['to_node'], len(bend['vertices'])), ('2', '4', 3))
        self.assertEqual(bend['street_name'], 'مسیر')
        self.assertTrue(bend['route_id'].endswith('/way/10'))
        with self.assertRaisesRegex(ValueError, 'review_required'):
            analyze_network(draft)
        self.assertEqual(draft.pop('review_required')['omitted_ways'], {})
        summary, layers = analyze_network(draft)
        self.assertEqual(summary['disconnected_segments'], ['OSM_W12_0'])
        self.assertIn('OpenStreetMap contributors', layers[100]['features'][0]['properties']['attribution'])
        self.assertIsNone(summary['scenarios'][0]['station_score'])

    def test_omits_ambiguous_and_restricted_ways(self):
        self.write(way(10, [1, 2]) + way(11, [2, 3], foot='no') + way(12, [2, 3], access='private')
                   + way(13, [2, 3], oneway='-1') + way(14, [2, 3], **{'oneway:foot': 'yes'})
                   + way(15, [2, 3], 'residential') + way(16, [2, 9]) + way(17, [2, 999])
                   + way(18, [2, 3], 'pedestrian', area='yes') + way(19, [2, 3], 'steps', conveying='up')
                   + way(20, [2, 3], **{'access:conditional': 'no @ night'}) + way(21, [2, 3])
                   + '<relation id="70"><tag k="type" v="restriction"/><member type="way" ref="21"/></relation>')
        draft = build_draft(self.path, 'DEMO', ['1'])
        self.assertEqual(len(draft['corridors']), 1)
        self.assertEqual(set(draft['review_required']['omitted_ways']), {str(wid) for wid in range(11, 22)})
        with self.assertRaisesRegex(ValueError, 'entrances'):
            build_draft(self.path, 'DEMO', ['3'])

    def test_refuses_bad_inputs(self):
        for xml in ['<osmChange/>', '<!DOCTYPE osm><osm/>', '<osm><node id="1" lat="nan" lon="0"/></osm>',
                    f'<osm>{NODES}{way(10, [1, 2])}{way(10, [2, 3])}</osm>']:
            self.path.write_text(xml, encoding='utf-8')
            with self.subTest(xml=xml), self.assertRaises(ValueError):
                build_draft(self.path, 'DEMO', ['1'])
