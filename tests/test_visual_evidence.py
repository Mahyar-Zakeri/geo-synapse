# SPDX-License-Identifier: MIT
"""Offline examples only. No station photos, model weights or human records."""
from contextlib import redirect_stdout
from io import StringIO
import json
from pathlib import Path
import tempfile
import unittest

from PIL import Image

from app.models.evaluation import PROMPT_LEVELS
from app.services.visual_evidence import greenery_associations, main, mask_report, review_labels, review_report


def example_text():
    return dict(physical_fa='سطح پیاده‌رو دارای ناهمواری است. موتورسیکلت‌های پارک‌شده عرض مؤثر مسیر را کاهش داده‌اند.',
                visual_fa='پوشش گياهي محدودي دیده می‌شود.', evidence_image_ids=['i1'], unjudgeable_fa='')


def example_run():
    return dict(schema_version=1, station_id='S', bundle_point_count=2,
                run=dict(model={'name': 'test-model'}, manifest_sha256='abc', description_protocol=7),
                points={}, partial_points={'P': dict(point_id='P', views=[dict(image_id='i1')],
                                                      texts={'EXPERT': example_text()})})


class TextReviewTests(unittest.TestCase):
    def test_candidates_require_explicit_language(self):
        labels = review_labels(example_text())
        self.assertEqual({k for k, v in labels.items() if v['status'] == 'candidate'},
                         {'surface_damage', 'parked_motorcycle', 'narrow_width', 'sparse_greenery'})
        self.assertEqual(labels['obstruction']['status'], 'unknown')
        self.assertEqual(labels['ramp_issue']['status'], 'unknown')
        self.assertIn('گياهي', labels['sparse_greenery']['excerpts_fa'][0])
        self.assertIsNone(labels['surface_damage']['reviewer_decision'])

    def test_negation_uncertainty_conflict_and_missing_refs(self):
        for phrase in ('هیچ ناهمواری وجود ندارد.', 'مسیر باریک نیست.', 'سد معبر دیده نمی‌شود.',
                       'شاید رمپ مسدود باشد.', 'خط کشی ناقص است؟', 'خرابی کف مشاهده نشد.',
                       'سد معبر وجود دارد. سد معبر وجود ندارد.', 'کف بدون ناهمواری است.'):
            with self.subTest(phrase=phrase):
                labels = review_labels(dict(physical_fa=phrase, evidence_image_ids=['i']))
                self.assertTrue(all(row['status'] == 'unknown' for row in labels.values()))
        labels = review_labels({**example_text(), 'evidence_image_ids': []})
        self.assertTrue(all(row['status'] == 'unknown' for row in labels.values()))
        labels = review_labels({**example_text(), 'unjudgeable_fa': 'ناهمواری قابل تشخیص نیست.'})
        self.assertEqual(labels['surface_damage']['status'], 'unknown')

    def test_partial_results_keep_point_model_level_and_image_provenance(self):
        report = review_report(example_run())
        base, guided, expert = report['review']
        self.assertFalse(base['has_result'] or guided['has_result'])
        self.assertEqual(base['labels']['surface_damage']['status'], 'unknown')
        self.assertEqual((expert['station_id'], expert['point_id'], expert['model'], expert['level']),
                         ('S', 'P', 'test-model', 'EXPERT'))
        self.assertEqual(expert['evidence_image_ids'], ['i1'])
        self.assertEqual(report['bundle_point_count'], 2)

    def test_invalid_reference_fails(self):
        run = example_run()
        run['partial_points']['P']['views'] = []
        with self.assertRaisesRegex(ValueError, 'Unknown image'):
            review_report(run)


class MaskTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.directory = Path(tmp.name)

    def test_palette_and_grayscale_indices_ignore_ids_and_absent_coverage(self):
        mask = Image.new('P', (2, 2))
        mask.putpalette([0, 0, 0] * 256)
        mask.putdata([8, 9, 3, 255])
        mask.save(self.directory / 'v1.png')
        Image.new('L', (2, 1), 255).save(self.directory / 'v2.png')
        Image.new('L', (2, 1), 0).save(self.directory / 'v3.png')
        stdout = StringIO()
        with redirect_stdout(stdout):
            main(['gvi', str(self.directory), '--vegetation', '8', '9', '--ignore', '255'])
        masks = json.loads(stdout.getvalue())['images']
        self.assertAlmostEqual(masks['v1']['gvi_percent'], 200 / 3)
        self.assertEqual(masks['v1']['ignored_pixels'], 1)
        self.assertIsNone(masks['v2']['gvi_percent'])
        self.assertEqual(masks['v3']['gvi_percent'], 0)
        self.assertEqual(mask_report(self.directory, [8], [])['images']['v1']['gvi_percent'], 25)

    def test_invalid_masks_and_overlapping_or_invalid_ids_fail(self):
        with self.assertRaisesRegex(ValueError, 'No .png'):
            mask_report(self.directory, [0], [])
        Image.new('RGB', (2, 2), 'green').save(self.directory / 'color.png')
        with self.assertRaisesRegex(ValueError, 'palette'):
            mask_report(self.directory, [0], [])
        for vegetation, ignore in (([], []), ([8], [8]), ([256], []), ([1], [-1])):
            with self.assertRaisesRegex(ValueError, 'disjoint'):
                mask_report(self.directory, vegetation, ignore)

    def test_spearman_uses_paired_judgeable_images_and_reports_undefined(self):
        images = {str(i): {'gvi_percent': 10 * i} for i in range(1, 7)}
        scores = dict(version=1, identities={'A': {}, 'B': {}}, cohort_id='c', predictions={})
        for model in scores['identities']:
            scores['predictions'][model] = {
                iid: {level: {'vegetation_greenery': dict(is_judgeable=True, reason='synthetic',
                         score=min(int(iid), 5) if model == 'A' else 3)} for level in PROMPT_LEVELS}
                for iid in images}
        scores['predictions']['B']['6']['GUIDED']['vegetation_greenery'].update(is_judgeable=False, score=None)
        report = greenery_associations(images, scores)
        self.assertEqual(report['image_ids'], ['1', '2', '3', '4', '5'])
        self.assertAlmostEqual(report['spearman'][0]['rho'], 1)
        self.assertIsNone(report['spearman'][-1]['rho'])
        del scores['predictions']['B']['4']['BASE']
        report = greenery_associations(images, scores)
        self.assertEqual(report['sample_count'], 4)
        self.assertTrue(all(row['rho'] is None for row in report['spearman']))
