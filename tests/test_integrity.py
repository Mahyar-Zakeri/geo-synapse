# SPDX-License-Identifier: MIT
"""Exercise frozen bytes and single-pass Ollama identity checks with local fixtures."""
from contextlib import redirect_stdout
from io import BytesIO, StringIO
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from fastapi.testclient import TestClient
from PIL import Image, ImageDraw
import requests

from app.config import Settings
from app.main import create_app
from app.prompts.rubrics import INDICES_METADATA
from app.services.benchmark_service import MODELS
from app.services.visual_evidence import greenery_associations
from app.static.research import run_validation_scores as runner


class IntegrityTests(unittest.TestCase):
    def setUp(self):
        self.work = Path(self.enterContext(tempfile.TemporaryDirectory()))
        app = create_app(Settings(data_dir=self.work, ai_backend='disabled'))
        self.client = self.enterContext(TestClient(app))
        service = app.state.collection
        sid = 'TEH_METRO_VALIASR'
        self.api = f'/api/stations/{sid}'
        point = service.registry.add_custom_point(sid, 35.7, 51.4)
        scene = Image.new('RGB', (400, 400), 'blue')
        ImageDraw.Draw(scene).rectangle((10, 20, 250, 170), fill='yellow')
        data = BytesIO()
        scene.save(data, 'PNG')
        view, _ = service.register(data.getvalue(), point, 'FIELD_PHOTO', 90, '',
                                   point['latitude'], point['longitude'], 'fixture', 'fixture')
        self.photo = service.settings.upload_dir / view['file_name']
        self.iid = view['image_id']
        self.identity = {m: {'digest': m, 'runtime': 'fixture'} for m in MODELS}
        self.bundle = self.work / 'bundle.zip'
        self.output = self.work / 'scores.json'
        self.enterContext(redirect_stdout(StringIO()))

    def freeze(self, split='validation'):
        review = dict(status='ACCEPTED', sidewalk_visible=True, location_verified=True,
                      privacy_checked=True, rights_confirmed=True, dataset_split=split)
        self.client.post(f'/api/images/{self.iid}/review', json=review).raise_for_status()
        response = self.client.post(self.api + '/' + split + '-bundle')
        response.raise_for_status()
        self.bundle.write_bytes(response.content)
        self.cohort = response.headers['X-Cohort-Id']
        self.compare = self.api + '/' + split + '-comparison'
        self.submission = dict(version=1, cohort_id=self.cohort, identities=self.identity,
                               predictions={m: {} for m in MODELS})

    def test_frozen_files_must_exist_and_match_the_stored_bytes(self):
        self.freeze()
        params = {'cohort_id': self.cohort}

        def verify(status):
            for path in ('/survey-images', '/panel-status'):
                self.assertEqual(self.client.get(self.api + path, params=params).status_code, status)
            self.assertEqual(self.client.get(self.api + '/survey-images').status_code, status)
            self.assertEqual(self.client.post(self.compare, json=self.submission).status_code, status)

        verify(200)
        original = self.photo.read_bytes()
        self.photo.write_bytes(bytes(len(original)))
        verify(422)
        self.photo.unlink()
        verify(422)
        self.photo.write_bytes(original)
        verify(200)

    def test_pilot_comparison_checks_live_bytes_too(self):
        self.freeze('pilot')
        self.assertEqual(self.client.post(self.compare, json=self.submission).status_code, 200)
        self.photo.unlink()
        self.assertEqual(self.client.post(self.compare, json=self.submission).status_code, 422)

    def setup_runner(self, final):
        self.freeze()
        score = {k: dict(score=3, is_judgeable=True, reason='آزمون') for k in INDICES_METADATA}
        score.update(overall_quality=3, visual_evidence_summary='آزمون')
        self.enterContext(patch.object(runner, 'identities', side_effect=[
            self.identity, final, self.identity, self.identity]))
        self.evaluate = self.enterContext(patch.object(runner, 'evaluate', return_value=score))

    def assert_rejected(self, status):
        invalid = json.loads(self.output.read_bytes())
        self.assertEqual(invalid['identity_check'], status)
        self.assertEqual(self.client.post(self.compare, json=invalid).status_code, 422)
        with self.assertRaisesRegex(ValueError, 'identity check'):
            greenery_associations({}, invalid)

    def test_single_pass_drift_is_permanently_invalid_even_after_model_is_restored(self):
        self.setup_runner({m: {'digest': 'changed', 'runtime': 'fixture'} for m in MODELS})
        with self.assertRaisesRegex(ValueError, 'changed'):
            runner.run(self.bundle, self.output)
        self.assert_rejected('invalid')
        with self.assertRaisesRegex(ValueError, 'Invalidated'):
            runner.run(self.bundle, self.output)
        self.assertEqual(self.evaluate.call_count, 6)
        self.assert_rejected('invalid')

    def test_legacy_batch_is_readable_but_cannot_gain_retroactive_verification(self):
        self.setup_runner(self.identity)
        saved = runner.run(self.bundle, self.output)
        result = self.client.post(self.compare, json=saved).json()
        self.assertEqual(result['identity_check'], 'verified')
        self.assertEqual(result['response_review']['missing_overall'], 0)
        saved = json.loads(self.output.read_bytes())
        saved.pop('identity_check')
        next(iter(saved['predictions'].values()))[self.iid]['BASE']['overall_quality'] = None
        self.output.write_text(json.dumps(saved))
        for document in (saved, runner.run(self.bundle, self.output)):
            result = self.client.post(self.compare, json=document).json()
            self.assertEqual(result['identity_check'], 'legacy_unknown')
            self.assertEqual(result['response_review']['missing_overall'], 1)
        self.assertEqual(self.evaluate.call_count, 6)

    def test_outage_after_last_response_requires_verification_and_allows_resume(self):
        self.setup_runner(requests.Timeout('offline'))
        with self.assertRaises(requests.Timeout):
            runner.run(self.bundle, self.output)
        self.assert_rejected('pending')
        verified = runner.run(self.bundle, self.output)
        self.assertEqual(verified['identity_check'], 'verified')
        self.assertEqual(self.evaluate.call_count, 6)
        self.assertEqual(self.client.post(self.compare, json=verified).status_code, 200)
        stats = greenery_associations({self.iid: {'gvi_percent': 10}}, verified)
        self.assertEqual(stats['sample_count'], 1)
