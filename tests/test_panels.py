# SPDX-License-Identifier: MIT
"""Independent synthetic panels and fixed photo cohorts, without any model or provider."""
import io
import json
import tempfile
import unittest
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

from fastapi.testclient import TestClient
from PIL import Image, ImageDraw

from app.config import Settings
from app.main import create_app
from app.prompts.rubrics import INDICES_METADATA
from app.services.benchmark_service import GROUPS, MODELS


def response(iid, code, group='CITIZEN'):
    ratings = {key: dict(is_judgeable=True, score=3, reason='fixture') for key in INDICES_METADATA}
    return dict(ratings, image_id=iid, evaluator_id=code, evaluator_type=group, consent=True,
                overall_quality=3, visual_evidence_summary='fixture')


class PanelTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.config = Settings(data_dir=Path(tmp.name), ai_backend='disabled')
        app = create_app(self.config)
        self.client = TestClient(app)
        self.addCleanup(self.client.close)
        self.service = app.state.collection
        self.repo = self.service.repo
        self.sid = 'TEH_METRO_VALIASR'
        self.base = f'/api/stations/{self.sid}'

    def photo(self, color='blue', split='validation', accept=True):
        point = self.service.registry.add_custom_point(self.sid, 35.7 + len(self.service.registry.points(self.sid)) / 1e5, 51.4)
        image = Image.new('RGB', (400, 400), color)
        ImageDraw.Draw(image).rectangle((30, 30, 200, 200), fill='white')
        out = io.BytesIO()
        image.save(out, 'PNG')
        record, _ = self.service.register(out.getvalue(), point, 'FIELD_PHOTO', 90, '',
                                          point['latitude'], point['longitude'], 'fixture', 'fixture')
        iid = record['image_id']
        if accept:
            self.accept(iid, split).raise_for_status()
        return iid

    def accept(self, iid, split, segment=''):
        return self.client.post(f'/api/images/{iid}/review', json=dict(status='ACCEPTED', sidewalk_visible=True,
            reviewed_segment_id=segment, location_verified=True, privacy_checked=True,
            rights_confirmed=True, dataset_split=split))

    def freeze(self, split='validation'):
        r = self.client.post(self.base + f'/{split}-bundle')
        r.raise_for_status()
        return r.headers['X-Cohort-Id']

    def status(self, cohort):
        return self.client.get(self.base + '/panel-status', params={'cohort_id': cohort})

    def send(self, body, cohort=None):
        return self.client.post('/api/evaluations/submit', json=body, params={'cohort_id': cohort} if cohort else {})

    def test_progress_counts_forms_and_judgeable_references_separately(self):
        iid = self.photo()
        cohort = self.freeze()
        self.assertEqual(self.status(cohort).json()['remaining'], 6)
        for group in GROUPS:
            for i in range(3):
                body = response(iid, f'private_{group}_{i}', group)
                if group == 'CITIZEN' and i == 1:
                    body['overall_quality'] = None
                self.send(body, cohort).raise_for_status()
        result = self.status(cohort)
        self.assertNotIn('private_', result.text)
        self.assertNotIn('visual_evidence_summary', result.text)
        status = result.json()
        self.assertTrue(status['collection_complete'])
        self.assertEqual(status['remaining'], 0)
        self.assertEqual(status['complete_images_both_groups'], 1)
        self.assertEqual(status['groups']['CITIZEN']['reference_images']['overall_quality'], 0)
        self.assertEqual(status['groups']['URBAN_EXPERT']['reference_images']['overall_quality'], 1)
        payload = dict(version=1, cohort_id=cohort, predictions={m: {} for m in MODELS},
                       identities={m: dict(digest=m, runtime='test') for m in MODELS})
        report = self.client.post(self.base + '/validation-comparison', json=payload).json()
        self.assertEqual(report['panel_status'], status)
        self.assertEqual(report['groups']['CITIZEN']['overall_quality']['reference_images'], 0)
        self.assertEqual(self.send(response(iid, 'extra'), cohort).status_code, 409)

    def test_anonymous_code_has_one_group_even_across_images(self):
        first, second = self.photo(), self.photo('red')
        self.send(response(first, 'code_a')).raise_for_status()
        self.assertEqual(self.send(response(first, 'CODE_A')).status_code, 409)
        self.assertEqual(self.send(response(second, 'CODE_A', 'URBAN_EXPERT')).status_code, 409)
        self.send(response(second, 'code_a')).raise_for_status()
        self.assertEqual(self.status(self.freeze()).json()['remaining'], 10)

    def test_two_raters_racing_for_the_last_slot(self):
        iid = self.photo()
        self.send(response(iid, 'first')).raise_for_status()
        self.send(response(iid, 'second')).raise_for_status()
        with ThreadPoolExecutor(max_workers=2) as pool:
            codes = list(pool.map(lambda code: self.send(response(iid, code)).status_code, ['third', 'fourth']))
        self.assertEqual(sorted(codes), [200, 409])
        self.assertEqual(len(self.repo.evaluations()), 3)

    def test_fixed_form_cannot_submit_changed_or_unlisted_views(self):
        first = self.photo()
        cohort = self.freeze()
        second = self.photo('red')
        self.assertEqual(self.send(response(second, 'rater'), cohort).status_code, 422)
        self.assertEqual(self.status(cohort).json()['image_count'], 1)
        self.accept(first, 'validation', 'changed').raise_for_status()
        self.assertEqual(self.send(response(first, 'rater'), cohort).status_code, 422)
        self.assertEqual(self.status(cohort).status_code, 422)
        self.assertFalse(self.repo.evaluations())

    def test_refuse_changed_image_bytes(self):
        iid = self.photo()
        cohort = self.freeze()
        (self.config.upload_dir / self.repo.image(iid)['file_name']).write_bytes(b'changed')
        self.assertEqual(self.send(response(iid, 'tester'), cohort).status_code, 422)

    def test_same_jpeg_after_deletion_cannot_switch_splits(self):
        first = self.photo(split='pilot')
        cohort = self.freeze('pilot')
        self.assertEqual(self.status(cohort).status_code, 422)
        self.repo.delete_image(first)
        other = self.photo(accept=False)
        self.assertEqual(self.accept(other, 'validation').status_code, 422)
        self.accept(other, 'pilot').raise_for_status()

    def test_overlap_with_frozen_panorama_across_stations(self):
        iid = self.photo(accept=False)
        old = dict(point_id='p', panorama_id='pano', sha256='other')
        self.repo.save_validation_cohort('frozen', 'elsewhere', dict(images=[old], dataset_split='pilot'))
        self.accept(iid, 'validation').raise_for_status()
        # Simulate a record that predates the early review checks.
        image = self.repo.image(iid)
        image.update(panorama_id='pano')
        with self.repo.connect() as db:
            db.execute('UPDATE images SET payload=? WHERE id=?', (json.dumps(image), iid))
        self.assertEqual(self.client.get(self.base + '/survey-images').status_code, 422)
        self.assertEqual(self.send(response(iid, 'tester')).status_code, 422)
        self.assertEqual(self.client.post(self.base + '/validation-bundle').status_code, 422)

    def test_conflicts_in_legacy_panels_are_flagged_without_changing_data(self):
        first, second = self.photo(), self.photo('red')
        cohort = self.freeze()
        self.send(response(first, 'tester')).raise_for_status()
        other = response(second, 'tester', 'URBAN_EXPERT')
        with self.repo.connect() as db:
            db.execute('INSERT INTO evaluations VALUES (?,?,?,?)', ('legacy', second, 'legacy', json.dumps(other)))
        self.assertEqual(self.status(cohort).status_code, 422)
        self.assertEqual(self.client.get(self.base + '/validation').status_code, 422)
        self.assertEqual(len(self.repo.evaluations()), 2)

    def test_direct_scores_preserve_reverse_split_independence(self):
        iid = self.photo()
        self.send(response(iid, 'tester')).raise_for_status()
        other = dict(point_id='other', sha256=self.repo.image(iid)['stored_sha256'])
        with self.assertRaises(ValueError):
            self.repo.save_validation_cohort('other', 'another', dict(images=[other], dataset_split='pilot'))
