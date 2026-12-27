# SPDX-License-Identifier: MIT
"""Synthetic red and green tiles exercise the local segmentation workflow."""
import io
import json
from pathlib import Path
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch
from zipfile import ZipFile

import numpy as np
from PIL import Image

from app.models.evaluation import PROMPT_LEVELS
from app.services.benchmark_service import MODELS, digest
from app.services.segment_masks import _check_embedded, main, segment
from app.services.visual_evidence import mask_report


class SegmentTests(unittest.TestCase):
    def setUp(self):
        root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.model = root / 'example.onnx'
        self.config = root / 'spec.json'
        self.bundle = root / 'pilot.zip'
        self.output = root / 'masks'
        self.arguments = (self.bundle, self.model, self.config, self.output)
        self.write_model(b'fixture')
        self.make_bundle()

    def write_model(self, data):
        self.model.write_bytes(data)
        self.config.write_text(json.dumps(dict(name='synthetic', license='test', sha256=digest(data),
                                               width=2, height=2, labels=['red', 'green'],
                                               mean=[0, 0, 0], std=[1, 1, 1])), encoding='utf-8')

    def make_bundle(self, split='pilot', changed=False, first='i1'):
        images = []
        with ZipFile(self.bundle, 'w') as archive:
            for iid, color in ((first, 'red'), ('i2', 'lime')):
                buffer = io.BytesIO()
                Image.new('RGB', (6, 4), color).save(buffer, 'JPEG')
                path = f'images/{iid}.jpg'
                images.append(dict(image_id=iid, path=path, sha256=digest(buffer.getvalue())))
                archive.writestr(path, b'changed' if changed else buffer.getvalue())
            manifest = dict(version=1, station_id='S', dataset_split=split, models=list(MODELS),
                            prompts=dict.fromkeys(PROMPT_LEVELS, 'fixture'), images=images)
            raw = json.dumps(manifest).encode()
            archive.writestr('validation-manifest.json', raw)
            self.cohort = digest(raw)

    def check_gvi(self):
        report = json.loads((self.output / 'provenance.json').read_text(encoding='utf-8'))
        self.assertEqual(report['cohort_id'], self.cohort)
        self.assertEqual(report['model']['sha256'], digest(self.model.read_bytes()))
        masks = mask_report(self.output, [1], [])['images']
        self.assertEqual([masks[key]['gvi_percent'] for key in ('i1', 'i2')], [0, 100])
        for iid, mask in masks.items():
            self.assertEqual(mask['valid_pixels'], 24)
            self.assertEqual(mask['mask_sha256'], report['images'][iid]['mask_sha256'])

    def test_gvi_detects_changed_masks_or_mismatched_scores(self):
        from app.services.visual_evidence import main as gvi
        session = Mock()
        session.get_inputs.return_value = [SimpleNamespace(name='pixel_values')]
        session.run.side_effect = lambda _, feed: [feed['pixel_values'][:, :2]]
        with patch('app.services.segment_masks._session', return_value=(session, {})):
            segment(*self.arguments)
        self.assertEqual(mask_report(self.output, [1], [])['cohort_id'], self.cohort)
        with self.assertRaisesRegex(ValueError, 'labels'):
            mask_report(self.output, [8], [])
        scores = self.output / 'scores.json'
        scores.write_text('{"cohort_id":"different"}', encoding='utf-8')
        with patch('argparse.ArgumentParser.error', side_effect=ValueError) as error:
            with self.assertRaises(ValueError):
                gvi(['gvi', str(self.output), '--vegetation', '1', '--ignore', '--scores', str(scores)])
            self.assertIn('Different cohorts', error.call_args.args[0])
        Image.new('L', (6, 4), 1).save(self.output / 'i1.png')
        with self.assertRaisesRegex(ValueError, 'provenance'):
            mask_report(self.output, [1], [])

    def test_cli_with_stub_logits_and_no_overwrite(self):
        session = Mock()
        session.get_inputs.return_value = [SimpleNamespace(name='pixel_values')]
        session.run.side_effect = lambda _, feed: [feed['pixel_values'][:, :2]]
        with patch('app.services.segment_masks._session', return_value=(session, {})):
            main(list(map(str, self.arguments)))
        self.check_gvi()
        with self.assertRaises(FileExistsError):
            segment(*self.arguments)

    def test_invalid_inputs_fail_before_model_load(self):
        with patch('app.services.segment_masks._session') as load:
            for kwargs in ({'split': 'validation'}, {'changed': True}, {'first': '../outside'}):
                self.make_bundle(**kwargs)
                with self.assertRaises(ValueError):
                    segment(*self.arguments)
            self.make_bundle()
            self.model.write_bytes(b'unexpected model')
            with self.assertRaisesRegex(ValueError, 'checksum'):
                segment(*self.arguments)
            load.assert_not_called()
            self.assertFalse(self.output.exists())

    def test_invalid_second_prediction_leaves_no_partial_masks(self):
        session = Mock()
        session.get_inputs.return_value = [SimpleNamespace(name='rgb')]
        session.run.side_effect = [[np.zeros((1, 2, 2, 2), dtype=np.float32)],
                                   [np.full((1, 2, 2, 2), np.nan, dtype=np.float32)]]
        with patch('app.services.segment_masks._session', return_value=(session, {})):
            with self.assertRaisesRegex(ValueError, 'logits'):
                segment(*self.arguments)
        self.assertFalse(self.output.exists())

    def test_tiny_local_onnx_convolution(self):
        try:
            import onnx
            import onnxruntime  # noqa: F401
        except ImportError:
            self.skipTest('Install requirements-segmentation.txt for the CPU integration test.')
        helper = onnx.helper
        weights = onnx.numpy_helper.from_array(np.eye(2, 3, dtype=np.float32).reshape(2, 3, 1, 1), 'w')
        graph = helper.make_graph(
            [helper.make_node('Conv', ['rgb', 'w'], ['out'])], 'synthetic',
            [helper.make_tensor_value_info('rgb', onnx.TensorProto.FLOAT, [1, 3, 2, 2])],
            [helper.make_tensor_value_info('out', onnx.TensorProto.FLOAT, [1, 2, 2, 2])], [weights])
        model = helper.make_model(graph, opset_imports=[helper.make_opsetid('', 17)], ir_version=9)
        self.write_model(model.SerializeToString())
        segment(*self.arguments)
        self.check_gvi()
        model.graph.initializer[0].data_location = onnx.TensorProto.EXTERNAL
        with self.assertRaisesRegex(ValueError, 'embedded'):
            _check_embedded(model)
