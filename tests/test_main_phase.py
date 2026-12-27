# SPDX-License-Identifier: MIT
"""Separate main-study scoring through real API endpoints and offline mapping."""
import io
import json
import tempfile
import unittest
from unittest.mock import patch
from pathlib import Path
from zipfile import ZipFile

from fastapi.testclient import TestClient
from PIL import Image, ImageDraw

from app.config import Settings
from app.main import create_app
from app.models.evaluation import PROMPT_LEVELS
from app.prompts.rubrics import INDICES_METADATA
from app.services.benchmark_service import MODELS
from app.services.network_service import analyze_network
from app.services.walk_report import analyze_walk, render_html


def scores(cohort_id, iid):
    rating = {k: dict(score=2, is_judgeable=True, reason='آزمون') for k in INDICES_METADATA}
    rating.update(overall_quality=2, visual_evidence_summary='آزمون')
    return dict(version=1, cohort_id=cohort_id, identities={m: dict(digest=m, runtime='test') for m in MODELS},
                predictions={m: {iid: {p: rating for p in PROMPT_LEVELS}} for m in MODELS})


class MainPhaseTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        app = create_app(Settings(data_dir=Path(tmp.name), ai_backend='disabled'))
        self.client = TestClient(app)
        self.addCleanup(self.client.close)
        self.service = app.state.collection
        self.sid = 'TEH_METRO_VALIASR'
        self.base = f'/api/stations/{self.sid}'
        self.params = dict(model=MODELS[0], level='EXPERT')

    def photo(self, color='blue', split='main'):
        point = self.service.registry.add_custom_point(self.sid, 35.7 + len(self.service.registry.points(self.sid)) / 1e5, 51.4)
        image = Image.new('RGB', (400, 400), color)
        ImageDraw.Draw(image).rectangle((30, 30, 200, 200), fill='white')
        out = io.BytesIO()
        image.save(out, 'PNG')
        record, _ = self.service.register(out.getvalue(), point, 'FIELD_PHOTO', 90, '',
                                          point['latitude'], point['longitude'], 'fixture', 'fixture')
        iid = record['image_id']
        self.client.post(f'/api/images/{iid}/review', json=dict(status='ACCEPTED', sidewalk_visible=True,
            reviewed_segment_id='A', location_verified=True, privacy_checked=True, rights_confirmed=True,
            dataset_split=split)).raise_for_status()
        return iid

    def main_setup(self):
        iid = self.photo()
        bundle = self.client.post(self.base + '/main-bundle')
        bundle.raise_for_status()
        payload = scores(bundle.headers['X-Cohort-Id'], iid)
        network = dict(station_id=self.sid, dataset_split='main', cohort_id=payload['cohort_id'], entrances=['gate'],
                       corridors=[dict(segment_id='A', from_node='gate', to_node='end', vertices=[[35, 51], [35.001, 51]])],
                       assignments=[dict(image_id=iid, segment_id='A', start_m=0, end_m=100)])
        return network, payload

    def compare(self, payload):
        result = self.client.post(self.base + '/main-comparison', json=payload)
        result.raise_for_status()
        return result.json()

    def test_live_map_uses_only_checked_main_photos_after_validation(self):
        pilot = self.photo('red', 'pilot')
        validation = [self.photo((0, k, 0), 'validation') for k in (10, 50, 90, 130, 170)]
        corridor = dict(segment_id='A', street_name='test', length_meters=50,
                        start=[35.7, 51.4], end=[35.701, 51.4])
        report = dict(prompt_levels=PROMPT_LEVELS, groups={
            g: dict(overall_quality=dict(image_ids=validation)) for g in ('CITIZEN', 'URBAN_EXPERT')})
        station = dict(self.service.registry.station(self.sid), corridors=[corridor])
        self.enterContext(patch.object(self.service.registry, 'station', return_value=station))
        verify = self.enterContext(patch('app.api.routes.validation_report', return_value=report))

        def add(iid, score):
            view = self.service.repo.image(iid)
            self.service.repo.add_evaluations([dict(image_id=iid, dataset_split=view['dataset_split'],
                evaluator_type='MLLM_EXPERT', experiment_id='chosen', image_sha256=view['stored_sha256'],
                overall_quality=score)])
            return view

        def fetch():
            return self.client.get(self.base + '/spatial', params=dict(experiment_id='chosen', prompt_type='EXPERT'))

        for iid in [pilot, *validation]:
            add(iid, 5)
        self.assertIsNone(fetch().json()['station_weighted_quality']['station_score'])
        main = [add(self.photo((k, k, 190)), 2+k%2) for k in range(20)]
        result = fetch().json()
        self.assertCountEqual([r['image_id'] for r in verify.call_args.args[0]], validation)
        self.assertEqual(result['status'], 'OK')
        self.assertEqual(result['station_weighted_quality']['station_score'], 2.5)
        self.assertEqual(result['segments'][0]['valid_images_count'], 20)
        bands = result['spatial_sensitivity']['radii']
        self.assertEqual([b['radius_meters'] for b in bands], [100, 150, 200])
        for band in bands:
            self.assertCountEqual([p['point_id'] for p in band['local']], [v['point_id'] for v in main])
            self.assertTrue(all(p['longitude'] == 51.4 for p in band['local']))
        (self.service.settings.upload_dir / main[0]['file_name']).unlink()
        self.assertEqual(fetch().status_code, 422)

    def test_main_zip_only_includes_its_views_and_preserves_six_cells(self):
        self.photo('red', 'pilot')
        self.photo('green', 'validation')
        self.assertEqual(self.client.post(self.base + '/main-bundle').status_code, 422)
        iid = self.photo()
        bundle = self.client.post(self.base + '/main-bundle')
        with ZipFile(io.BytesIO(bundle.content)) as archive:
            manifest = json.loads(archive.read('validation-manifest.json'))
        self.assertEqual(manifest['dataset_split'], 'main')
        self.assertEqual([v['image_id'] for v in manifest['images']], [iid])
        layer = self.client.get(self.base + '/main-coverage').json()
        self.assertEqual(layer, manifest['coverage'])
        self.assertEqual(sum(f['properties']['images'] for f in layer['features']), 1)
        self.assertTrue(all(f['properties']['dataset_split'] == 'main' for f in layer['features']))
        result = self.compare(scores(bundle.headers['X-Cohort-Id'], iid))
        self.assertEqual(result['completed'], 6)
        self.assertEqual(result['dataset_split'], 'main')
        self.assertNotIn('groups', result)
        self.assertEqual(result['indicators']['overall_quality']['common_image_ids'], [iid])

    def test_wrong_endpoint_and_survey_blocked(self):
        _, payload = self.main_setup()
        for other in ('pilot', 'validation'):
            self.assertEqual(self.client.post(self.base + f'/{other}-comparison', json=payload).status_code, 422)
            self.assertEqual(self.client.post(self.base + '/main-comparison',
                                              json=dict(payload, dataset_split=other)).status_code, 422)
        for route in ('survey-images', 'panel-status'):
            self.assertEqual(self.client.get(self.base + '/' + route,
                                             params={'cohort_id': payload['cohort_id']}).status_code, 422)
        pilot = self.photo('green', 'pilot')
        cohort = self.client.post(self.base + '/pilot-bundle').headers['X-Cohort-Id']
        self.assertEqual(self.client.post(self.base + '/main-comparison', json=scores(cohort, pilot)).status_code, 422)

    def test_map_provenance_and_exclusion_of_incomplete_views(self):
        network, payload = self.main_setup()
        summary, layers = analyze_walk(network, self.compare(payload), **self.params)
        self.assertEqual(summary['dataset_split'], 'main')
        self.assertEqual(summary['scenarios'][0]['rated_m'], 100)
        self.assertEqual(layers[100]['features'][0]['properties']['dataset_split'], 'main')
        self.assertIn(' / main / ', render_html(summary, layers))
        iid = network['assignments'][0]['image_id']
        del payload['predictions'][MODELS[1]][iid]['BASE']
        summary, _ = analyze_network(network, self.compare(payload), **self.params)
        self.assertEqual(summary['scenarios'][0]['rated_m'], 0)
        self.assertIsNone(summary['scenarios'][0]['station_score'])

    def test_network_report_and_manifest_must_agree(self):
        network, payload = self.main_setup()
        report = self.compare(payload)
        for phase in ('pilot', 'validation', None):
            for bad in (dict(report, dataset_split=phase),
                        dict(report, manifest=dict(report['manifest'], dataset_split=phase))):
                with self.assertRaises(ValueError):
                    analyze_network(network, bad, **self.params)
            with self.assertRaises(ValueError):
                analyze_network(dict(network, dataset_split=phase), report, **self.params)
        del network['dataset_split']
        with self.assertRaises(ValueError):
            analyze_network(network, report, **self.params)

    def test_frozen_main_cannot_cross_to_another_phase(self):
        network, payload = self.main_setup()
        image = self.service.repo.image(network['assignments'][0]['image_id'])
        view = dict(point_id='other', sha256=image['stored_sha256'])
        for other in ('pilot', 'validation'):
            with self.assertRaises(ValueError):
                self.service.repo.save_validation_cohort('other', 'another', dict(dataset_split=other, images=[view]))

    def test_direct_main_and_preliminary_runs_protect_each_other(self):
        repo = self.service.repo
        for split, color in zip(('main', 'pilot', 'validation'), ('red', 'green', 'blue')):
            iid = self.photo(color, split)
            repo.add_evaluations([dict(image_id=iid, evaluator_type='MLLM_BASE', dataset_split=split)])
            view = dict(point_id='other', sha256=repo.image(iid)['stored_sha256'])
            for other in {'main', 'pilot', 'validation'} - {split}:
                with self.subTest(split=split, other=other), self.assertRaises(ValueError):
                    repo.save_validation_cohort('other', 'another', dict(dataset_split=other, images=[view]))
