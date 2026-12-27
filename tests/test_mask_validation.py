# SPDX-License-Identifier: MIT
import io
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch
from zipfile import ZipFile

import numpy as np
from PIL import Image

from app.models.evaluation import PROMPT_LEVELS
from app.services.benchmark_service import MODELS, digest
from app.services.mask_validation import GREEN, evaluate, freeze, main, pp_mobileseg_spec


def png(path, values):
    Image.fromarray(np.asarray([values], dtype=np.uint8)).save(path)
    return digest(path.read_bytes())


class MaskValidationTests(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.bundle = self.root / 'pilot.zip'
        self.truth = self.root / 'reference'
        self.pred = self.root / 'predictions'
        self.truth.mkdir()
        self.pred.mkdir()
        self.args = self.bundle, self.truth, self.pred, [1]
        self.meta = dict(source='unit test', license='MIT', protocol='synthetic')
        self.prov = self.pred / 'provenance.json'
        self.ref = self.truth / 'reference.json'
        model = pp_mobileseg_spec()
        model.update(labels=['other', 'plant'], name='simulated', sha256='f' * 64, license='MIT')
        self.prediction = dict(version=1, station_id='demo', images={}, model=model, runtime={'device': 'mock'})
        images = []
        with ZipFile(self.bundle, 'w') as archive:
            for iid, ref, prediction in [('a', [0, 1, 1, 0, 255], [0, 1, 0, 1, 1]),
                                          ('b', [1, 1], [0, 0]), ('c', [0], [0]), ('d', [255], [1])]:
                stream = io.BytesIO()
                Image.new('RGB', (len(ref), 1)).save(stream, 'JPEG')
                data = stream.getvalue()
                key = f'images/{iid}.jpg'
                images.append(dict(image_id=iid, path=key, sha256=digest(data)))
                archive.writestr(key, data)
                png(self.truth / f'{iid}.png', ref)
                sha = png(self.pred / f'{iid}.png', prediction)
                self.prediction['images'][iid] = dict(image_sha256=digest(data), mask_sha256=sha,
                                                       width=len(ref), height=1)
            raw = json.dumps(dict(version=1, dataset_split='pilot', station_id='demo', models=list(MODELS),
                                  prompts=dict.fromkeys(PROMPT_LEVELS, 'fixture'), images=images)).encode()
            archive.writestr('validation-manifest.json', raw)
            self.prediction['cohort_id'] = digest(raw)
        self.prov.write_text(json.dumps(self.prediction), encoding='utf-8')

    def seal(self, subset=False):
        doc = freeze(self.bundle, self.truth, allow_subset=subset, **self.meta)
        self.ref.write_text(json.dumps(doc), encoding='utf-8')

    def test_cli_and_distinct_pooled_and_image_estimands(self):
        main(['freeze', str(self.bundle), str(self.truth), '--license', 'MIT',
              '--source', 'test', '--protocol', 'synthetic'])
        out = self.root / 'metrics.json'
        main(['evaluate', *map(str, self.args[:3]), '--vegetation', '1', '--output', str(out)])
        data = json.loads(out.read_bytes())
        self.assertEqual(data['reference_manifest_sha256'], digest(self.ref.read_bytes()))
        self.assertEqual(data['prediction_manifest_sha256'], digest(self.prov.read_bytes()))
        a, c, d = (data['images'][i] for i in 'acd')
        self.assertEqual([a[k] for k in ('tp', 'fp', 'fn', 'tn', 'void')], [1] * 5)
        self.assertEqual(a['dice'], .5)
        self.assertEqual(a['gvi_error_pp'], 0)
        self.assertIsNone(c['iou'])
        self.assertEqual(c['predicted_gvi_percent'], 0)
        self.assertIsNone(d['predicted_gvi_percent'])
        self.assertEqual(data['pooled_pixels']['iou'], 1 / 5)
        self.assertAlmostEqual(data['pooled_pixels']['gvi_error_pp'], -200 / 7)
        self.assertEqual(data['equal_images']['mean_iou'], 1 / 6)
        self.assertAlmostEqual(data['equal_images']['gvi_mae_pp'], 100 / 3)
        self.assertEqual(data['equal_images']['images_with_valid_pixels'], 3)
        self.assertEqual(data['equal_images']['images_with_nonempty_union'], 2)

    def test_subset_is_explicit_and_void_does_not_show_perfect_score(self):
        for key in 'abc':
            (self.truth / f'{key}.png').unlink()
        with self.assertRaisesRegex(ValueError, 'matching'):
            self.seal()
        self.seal(subset=True)
        data = evaluate(*self.args)
        self.assertEqual(data['unannotated'], list('abc'))
        self.assertIsNone(data['equal_images']['gvi_mae_pp'])
        self.assertIsNone(data['pooled_pixels']['dice'])
        self.assertEqual(data['pooled_pixels']['void'], 1)

    def test_changed_reference_or_prediction_fails(self):
        self.seal()
        png(self.truth / 'c.png', [1])
        with self.assertRaisesRegex(ValueError, 'since freezing'):
            evaluate(*self.args)
        self.seal()
        png(self.pred / 'a.png', [0] * 5)
        with self.assertRaisesRegex(ValueError, 'checksum'):
            evaluate(*self.args)

    def test_provenance_checks_model_image_and_cohort(self):
        self.seal()
        for ids in ([], [2], [-1], [True]):
            with self.assertRaisesRegex(ValueError, 'vegetation IDs'):
                evaluate(*self.args[:3], ids)
        self.prediction['images']['a']['image_sha256'] = '0' * 64
        self.prov.write_text(json.dumps(self.prediction), encoding='utf-8')
        with self.assertRaisesRegex(ValueError, 'different image'):
            evaluate(*self.args)
        self.prediction['cohort_id'] = '0' * 64
        self.prov.write_text(json.dumps(self.prediction), encoding='utf-8')
        with self.assertRaisesRegex(ValueError, 'same pilot'):
            evaluate(*self.args)

    def test_bad_labels_and_geometry_fail_closed(self):
        self.seal()
        self.prediction['images']['a']['mask_sha256'] = png(self.pred / 'a.png', [0, 0, 1, 1, 2])
        self.prov.write_text(json.dumps(self.prediction), encoding='utf-8')
        with self.assertRaisesRegex(ValueError, 'unknown class'):
            evaluate(*self.args)
        png(self.truth / 'a.png', [0, 1, 2, 1, 1])
        with self.assertRaisesRegex(ValueError, 'Reference values'):
            self.seal()
        png(self.truth / 'a.png', [1, 0])
        with self.assertRaisesRegex(ValueError, 'size'):
            self.seal()

    def test_spec_has_reviewed_class_order_and_is_never_overwritten(self):
        path = self.root / 'spec.json'
        main(['spec', str(path)])
        model = json.loads(path.read_bytes())
        self.assertEqual(len(model['labels']), 150)
        self.assertEqual([model['labels'][i] for i in GREEN], ['tree', 'grass', 'plant', 'flower', 'palm'])
        with self.assertRaises(SystemExit), patch('sys.stderr', new=io.StringIO()):
            main(['spec', str(path)])
        self.assertEqual(json.loads(path.read_bytes()), model)

    def test_control_rejects_reordered_or_unpinned_sources_before_creating_files(self):
        from scripts.prepare_mask_check import prepare
        output = self.root / 'sample'
        for name in ('vegann', 'tehran'):
            with self.assertRaisesRegex(ValueError, 'checksums'):
                prepare(name, [b'arbitrary file'], output)
            self.assertFalse(output.exists())
