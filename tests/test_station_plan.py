# SPDX-License-Identifier: MIT
import csv
import hashlib
import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from app.services import station_plan as sp


def frame():
    return [dict(type=mode, name_fa=f'نام {i}', id=str(i), line='1',
                 lat=35.60 + 0.15 * (i // 4), lon=51.25 + 0.10 * (i % 4))
            for mode in sp.MODES for i in range(8)]


class StationPlanTests(unittest.TestCase):
    def test_frame_inventory_never_merges_modes(self):
        rows = frame()
        actual = sp.inventory(rows + [rows[0]])
        self.assertEqual(actual['unique_coordinates'], 8)
        self.assertEqual(actual['shared_coordinates'], 8)
        self.assertEqual(actual['same_mode_coordinate_repeats'], 1)
        output = sp.plan(rows + [rows[0]])
        self.assertEqual(len(output['candidates']), 16)
        self.assertEqual(output['excluded'][0]['reason'], 'repeat')
        self.assertTrue(output['selected_pairs_within_600m'])
        with self.assertRaisesRegex(ValueError, 'conflicting'):
            sp.plan(rows + [dict(rows[0], name_fa='نام جدید')])

    def test_stable_sampling_and_quota(self):
        rows = frame()
        result = sp.plan(rows)
        self.assertEqual(result, sp.plan(rows[::-1]))
        for mode in sp.MODES:
            info = result['modes'][mode]
            self.assertEqual(info['selected'], 5)
            self.assertEqual(info['counts'], dict.fromkeys(('NW', 'NE', 'SW', 'SE'), 2))
            self.assertEqual(sorted(info['quotas'].values()), [1, 1, 1, 2])
            self.assertEqual(len(info['precision_scenarios_srs']), 6)
            sample = [r for r in result['candidates'] if r['mode'] == mode and r['status'] == 'selected']
            self.assertEqual(sum(1 / r['selection_probability'] for r in sample), 8)
            self.assertTrue(all(r['nearest_selected_m'] == 0 for r in sample))
        for bad in (0, 3, 9, True):
            with self.assertRaises(ValueError):
                sp.plan(rows, per_mode=bad)

    def test_groups_do_not_chain_and_nearby_names_wait(self):
        base = frame()[0]
        group = [dict(base, id=str(i), name_fa=name, lat=35.6 + i * .0007)
                 for i, name in enumerate(['كيان', 'کی ان', 'کیان'])]
        self.assertEqual([len(g) for g in sp._clusters(group, 100)], [2, 1])
        out = sp.plan(frame() + [dict(base, id='other', name_fa='نام دیگر')], per_mode=4)
        held = [r for r in out['candidates'] if r['status'] == 'review_nearby']
        self.assertEqual(len(held), 2)
        self.assertTrue(all(r['selection_probability'] is None for r in held))

    def test_screening_and_invalid_values(self):
        rows = frame()
        result = sp.plan(rows + [dict(rows[0], id='pilot', lat=sp.PILOT[0], lon=sp.PILOT[1]),
                                 dict(rows[0], id='disabled', disabled=True),
                                 dict(rows[0], id='outside', lon=60)])
        self.assertCountEqual([r['reason'] for r in result['excluded']],
                              ['pilot_buffer', 'disabled_in_source', 'outside_window'])
        for field, value in [('type', 'taxi'), ('lat', True), ('lon', float('inf')), ('lat', float('nan'))]:
            with self.assertRaises(ValueError):
                sp.plan([dict(rows[0], **{field: value})] + rows[1:])
        for opts in ({'group_m': -1}, {'pilot_buffer_m': float('nan')}, {'bounds': (1, 1, 0, 0)}):
            with self.assertRaises(ValueError):
                sp.plan(rows, **opts)

    def test_snapshot_pins_and_service_filter(self):
        with tempfile.TemporaryDirectory() as folder:
            metro, bus = [Path(folder) / k for k in ('metro', 'bus')]
            metro.write_bytes(json.dumps({'m': dict(translations={'fa': 'تجریش'}, disabled=False,
                                                    latitude=35.6, longitude=51.4, lines=[1])}).encode())
            bus.write_bytes(json.dumps({str(line): dict(name='میدان', latitude='35.6', longitude='51.3',
                                                        positions=[dict(line=line)])
                                        for line in (100, 101, 110, 111, 121, 901)}).encode())
            pins = {p.name: ('org/test', 'sha', hashlib.sha256(p.read_bytes()).hexdigest())
                    for p in [metro, bus]}
            with patch.dict(sp.SNAPSHOTS, pins):
                rows, sources = sp.open_stations(metro, bus)
                self.assertEqual(sources['bus']['records'], 6)
                self.assertEqual([r['id'] for r in rows], ['m', '101', '110'])
                self.assertEqual(sources['bus']['daytime_brt_records'], 2)
                bus.write_bytes(b'{}')
                with self.assertRaisesRegex(ValueError, 'snapshot'):
                    sp.open_stations(metro, bus)

    def test_export_whitelists_columns_and_avoids_reuse(self):
        rows = frame()
        rows[0].update(name_fa='  =2+2', extra='never-export-me')
        report = dict(sp.plan(rows), sources={'dashboard': {}})
        with tempfile.TemporaryDirectory() as folder:
            dest = Path(folder) / 'run'
            sp.export(report, dest)
            with self.assertRaises(FileExistsError):
                sp.export(report, dest)
            with (dest / 'candidates.csv').open(encoding='utf-8-sig') as f:
                self.assertIn("'  =2+2", [r['name_fa'] for r in csv.DictReader(f)])
            data = json.loads((dest / 'candidates.geojson').read_bytes())
            for feature in data['features']:
                props = feature['properties']
                self.assertEqual(feature['geometry']['coordinates'], [props['lon'], props['lat']])
            for file in dest.iterdir():
                self.assertNotIn(b'never-export-me', file.read_bytes())
