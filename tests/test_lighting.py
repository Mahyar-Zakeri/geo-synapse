# SPDX-License-Identifier: MIT
"""Synthetic forms exercise the optional module without writing study records."""
import csv
from io import BytesIO
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from zipfile import ZipFile

from PIL import Image

from app.services import lighting_audit as audit


class LightingTests(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(TemporaryDirectory()))
        self.zip = self.root / 'fixed.zip'
        self.forms = self.root / 'sheets'
        self.write_bundle()
        audit.prepare(self.zip, self.forms)
        self.key = json.loads((self.forms / 'private-view-key.json').read_text())

    def write_bundle(self, pilot=False, corrupt=False, identical=False, extra=False):
        views = []
        with ZipFile(self.zip, 'w') as zipfile:
            for i, (point, pano) in enumerate([('A', 'a'), ('A', 'b'), ('B', 'b'), ('C', None),
                                                ('D', ''), ('E', None), ('F', None)]):
                raw = BytesIO()
                Image.new('RGB', (12, 12), color=(0 if identical else i * 30, 0, 0)).save(raw, 'JPEG')
                path = f'images/IMG_{i}.jpg'
                zipfile.writestr(path, b'altered' if corrupt else raw.getvalue())
                views.append(dict(image_id=f'IMG_{i}', point_id=point, panorama_id=pano, path=path,
                                  sha256=audit.digest(raw.getvalue())))
            manifest = dict(version=1, station_id='test', images=views, models=list(audit.MODELS))
            if pilot:
                manifest['dataset_split'] = 'pilot'
            if extra:
                zipfile.writestr('extra.jpg', b'')
            zipfile.writestr(audit.MANIFEST, json.dumps(manifest))

    def edit(self, path, transform):
        with path.open(encoding='utf-8-sig', newline='') as file:
            reader = csv.DictReader(file)
            rows = list(reader)
        transform(rows)
        with path.open('w', encoding='utf-8', newline='') as file:
            writer = csv.DictWriter(file, fieldnames=reader.fieldnames)
            writer.writeheader()
            writer.writerows(rows)

    def fill(self):
        for n, (panel, slot, fields, path) in enumerate(audit._sheets(self.forms)):
            def transform(rows):
                for row in rows:
                    i = int(self.key[row['view_alias']][-5])
                    s = max(i - 1, 1)
                    row.update(rater_alias=f'R0000{n}', consent='yes')
                    for field in fields:
                        row[field] = str(6 - s if panel == 'CITIZEN' else s)
                    if panel == 'FEATURES' and slot == '1':
                        row['visible_fixtures'] = 'NA' if i == 1 else '3'
            self.edit(path, transform)

    def test_cli_blank_keeps_unanswered_and_preserves_archive(self):
        original = self.zip.read_bytes()
        dest = self.root / 'result.json'
        new = self.root / 'new'
        audit.main(['prepare', str(self.zip), str(new)])
        audit.main(['report', str(self.zip), str(new), str(dest)])
        result = json.loads(dest.read_text())
        self.assertEqual(original, self.zip.read_bytes())
        self.assertEqual(len(list(new.glob('*.csv'))), 9)
        self.assertEqual(result['panels']['FEATURES']['visible_fixtures']['blank'], 21)
        self.assertEqual(result['clusters'], 5)
        self.assertIsNone(result['associations']['CITIZEN']['visible_fixtures']['paired']['rho'])
        for sheet in new.glob('*.csv'):
            self.assertNotIn('IMG_', sheet.read_text())
        with self.assertRaises(FileExistsError):
            audit.prepare(self.zip, new)

    def test_panel_medians_blinding_grouping_and_missingness(self):
        self.fill()
        result = audit.audit(self.zip, self.forms)
        self.assertNotIn('R0000', json.dumps(result))
        self.assertEqual(result['clusters'], 5)
        fixtures = result['panels']['FEATURES']['visible_fixtures']
        self.assertEqual((fixtures['blank'], fixtures['unjudgeable'], fixtures['complete_views']), (0, 1, 6))
        for group, expected in [('CITIZEN', -1), ('URBAN_EXPERT', 1)]:
            rows = result['associations'][group]
            self.assertEqual(set(rows), set(audit.FEATURES))
            self.assertEqual(rows['vegetation_greenery']['paired']['paired_views'], 7)
            self.assertEqual(rows['vegetation_greenery']['complete_case']['paired_views'], 6)
            # The unanswered bridge A/b still links A/a and B/b before pairing.
            self.assertEqual(rows['visible_fixtures']['paired']['paired_clusters'], 5)
            for field in audit.FEATURES:
                self.assertAlmostEqual(rows[field]['paired']['rho'], expected)
                self.assertAlmostEqual(rows[field]['complete_case']['rho'], expected)

    def test_constant_outcome_returns_no_statistic(self):
        self.fill()
        for path in self.forms.glob('CITIZEN-*.csv'):
            self.edit(path, lambda rows: [row.update(overall_visual_quality='3') for row in rows])
        pair = audit.audit(self.zip, self.forms)['associations']['CITIZEN']['visible_fixtures']['paired']
        self.assertEqual(pair['status'], 'constant_ranks')
        self.assertIsNone(pair['rho'])

    def test_validate_aliases_panel_slots_consent_and_scores(self):
        self.fill()
        src = self.forms / 'CITIZEN-1.csv'
        raw = src.read_bytes()
        for mutate in [
            lambda r: [row.update(rater_alias='r00000') for row in r],
            lambda r: r[0].update(rater_alias='RNEW001'),
            lambda r: r[0].update(consent=''),
            lambda r: r[0].update(overall_visual_quality='1.0'),
            lambda r: r[0].update(overall_visual_quality='0'),
            lambda r: r[0].update(view_alias=r[1]['view_alias']),
            lambda r: r[0].update(panel='FEATURES'),
            lambda r: r[0].update(slot='2'),
            lambda r: r[0].update(protocol='other'),
            lambda r: r[0].update(cohort_id='other'),
            lambda r: r.pop(),
        ]:
            src.write_bytes(raw)
            self.edit(src, mutate)
            with self.subTest(mutate=mutate), self.assertRaises(ValueError):
                audit.audit(self.zip, self.forms)
        src.unlink()
        with self.assertRaises(ValueError):
            audit.audit(self.zip, self.forms)

    def test_reject_modified_inputs_pilot_and_mismatched_key(self):
        (self.forms / 'private-view-key.json').write_text('{}')
        with self.assertRaisesRegex(ValueError, 'coordinator key'):
            audit.audit(self.zip, self.forms)
        for option in ('pilot', 'corrupt', 'identical', 'extra'):
            self.write_bundle(**{option: True})
            with self.subTest(option=option), self.assertRaises(ValueError):
                audit.prepare(self.zip, self.root / 'bad')
