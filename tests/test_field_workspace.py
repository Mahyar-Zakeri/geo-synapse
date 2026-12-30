# SPDX-License-Identifier: MIT
"""Station confirmation, map interaction and persistence, without external traffic."""
import io
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from fastapi.testclient import TestClient
from PIL import Image, ImageDraw

from app.config import Settings
from app.main import create_app
from app.services.field_capture import capture_slot
from app.services.field_routes import plan_routes

BASE = '/api/stations/S1'
IDENTITY = dict(station_name_fa='ایستگاه آزمایشی', center_lat=35.0, center_lon=51.0)
CONFIRM = dict(IDENTITY, transit='brt', line='۱۰۱')
NETWORK = dict(type='FeatureCollection', features=[
    dict(type='Feature', properties=dict(segment_id='WALK', street_name='گذر'),
         geometry=dict(type='LineString', coordinates=[[51, 35], [51, 35.003]]))])


class FieldWorkspaceTests(unittest.TestCase):
    def setUp(self):
        tmp = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.config = Settings(data_dir=tmp, stations_file=tmp / 'stations',
                               google_api_key='', ai_backend='disabled')
        self.app = create_app(self.config)
        self.client = self.enterContext(TestClient(self.app))
        self.create()

    def create(self):
        self.client.post('/api/stations', json=dict(IDENTITY, station_id='S1')).raise_for_status()

    def workspace(self):
        result = self.client.get(BASE + '/field-workspace')
        result.raise_for_status()
        return result.json()

    def confirm(self):
        result = self.client.post(BASE + '/field-confirm', json=CONFIRM)
        result.raise_for_status()
        return result.json()['version']

    def plan(self, radius=100):
        body = dict(source='geojson', network=NETWORK, radius_m=radius, step_m=25,
                    version=self.confirm())
        response = self.client.post(BASE + '/field-routes', json=body)
        response.raise_for_status()
        return response.json()['version']

    def test_station_confirmation_origin_and_replanning(self):
        self.assertNotIn('confirmed', self.workspace())
        for change in (dict(station_name_fa='دیگر'), dict(center_lat=35.0001)):
            result = self.client.post(BASE + '/field-confirm', json=dict(CONFIRM, **change))
            self.assertEqual(result.status_code, 409)
        self.assertEqual(self.client.post(BASE + '/field-routes', json=dict(version='unknown')).status_code, 409)
        initial = self.confirm()
        self.assertEqual(self.confirm(), initial)
        self.assertEqual(self.client.post(BASE + '/field-samples', json=dict(version=initial)).status_code, 409)
        version = self.plan()
        self.assertNotEqual(version, initial)
        self.assertEqual(self.workspace()['confirmed'], CONFIRM)
        self.assertEqual(self.workspace()['points'], [])
        self.client.post(BASE + '/center', json=dict(center_lat=35.1, center_lon=51)).raise_for_status()
        self.assertNotIn('confirmed', self.workspace())
        self.assertEqual(self.client.post(BASE + '/field-samples', json=dict(version=version)).status_code, 409)

    def test_exactly_once_sample_commits_and_restart(self):
        v1 = self.plan()
        self.assertEqual(self.confirm(), v1)
        first = self.client.post(BASE + '/field-samples', json=dict(version=v1)).json()
        self.assertEqual(len(first['added']), 4)
        second = self.client.post(BASE + '/field-samples', json=dict(version=v1)).json()
        self.assertEqual(second, dict(added=[], skipped=4))
        v2 = self.plan(200)
        self.assertNotEqual(v1, v2)
        self.assertEqual(self.client.post(BASE + '/field-samples', json=dict(version=v1)).status_code, 409)
        self.assertEqual(self.workspace()['plan']['summary']['skipped_nearby'], 4)
        self.assertEqual(len(self.client.post(BASE + '/field-samples', json=dict(version=v2)).json()['added']), 4)
        state = self.workspace()
        self.assertEqual(len({p['point_id'] for p in state['points']}), 8)
        for p in state['points']:
            self.assertEqual(p['segment_id'], 'WALK')
            self.assertTrue(p['editable'])
            self.assertEqual(p['longitude'], 51)
        with TestClient(create_app(self.config)) as restarted:
            self.assertEqual(restarted.get(BASE + '/field-workspace').json(), state)
        self.assertEqual(self.client.post(BASE + '/center', json=IDENTITY).status_code, 409)
        self.assertEqual(self.client.post(BASE + '/field-confirm', json=dict(CONFIRM, transit='metro')).status_code, 409)

    def test_unreadable_points_cannot_be_replaced_by_sampling_or_editing(self):
        version = self.plan()
        path = self.app.state.collection.registry.custom_points_path('S1')
        for stored in (b'[{"point_id":', b'{}', b'[null]', b'\xff'):
            with self.subTest(stored=stored):
                path.write_bytes(stored)
                responses = [
                    self.client.post(BASE + '/field-samples', json=dict(version=version)),
                    self.client.post(BASE + '/field-points', json=dict(
                        version=version, latitude=35.0002, longitude=51)),
                    self.client.delete(BASE + '/custom-points'),
                ]
                self.assertEqual(path.read_bytes(), stored)
                for response in responses:
                    self.assertEqual(response.status_code, 503)
                    self.assertIn('نقاط', response.json()['detail'])
        path.write_bytes(b'[]')
        with patch.object(Path, 'read_text', side_effect=PermissionError):
            result = self.client.post(BASE + '/field-samples', json=dict(version=version))
        self.assertEqual(result.status_code, 503)
        self.assertEqual(path.read_bytes(), b'[]')
        self.client.post(BASE + '/field-samples', json=dict(version=version)).raise_for_status()
        self.assertEqual(len(self.workspace()['points']), 4)

    def test_click_drag_snap_spacing_revision_and_delete(self):
        url = BASE + '/field-points'
        click = dict(version=self.plan(), latitude=35.0002, longitude=51.00005)
        for change, status in ((dict(latitude=35.002), 422), (dict(longitude=51.0005), 422),
                               (dict(latitude=True), 422), (dict(version='stale'), 409)):
            self.assertEqual(self.client.post(url, json=dict(click, **change)).status_code, status)
        point = self.client.post(url, json=click).json()
        self.assertEqual(point['longitude'], 51)
        self.assertEqual(point['street_name'], 'گذر')
        self.assertEqual(self.client.post(url, json=dict(click, latitude=35.00021)).status_code, 422)
        other = self.client.post(url, json=dict(click, latitude=35.0006)).json()
        edit = url + '/' + point['point_id']
        old = point['field_route']['revision']
        drag = dict(click, revision=old, latitude=35.0004, street_name='گذر تازه')
        self.assertEqual(self.client.put(edit, json=dict(drag, latitude=other['latitude'])).status_code, 422)
        current = self.client.put(edit, json=drag).json()
        self.assertEqual(current['latitude'], 35.0004)
        self.assertEqual(current['street_name'], drag['street_name'])
        self.assertNotEqual(current['field_route']['revision'], old)
        self.assertEqual(self.client.put(edit, json=drag).status_code, 409)
        self.assertEqual(self.client.delete(edit, params={'revision': old}).status_code, 409)
        self.client.delete(edit, params={'revision': current['field_route']['revision']}).raise_for_status()
        self.assertEqual([p['point_id'] for p in self.workspace()['points']], [other['point_id']])

    def test_removed_sites_are_not_restored_by_bulk_sampling_but_allow_explicit_selection(self):
        version = self.plan()
        self.client.post(BASE + '/field-samples', json=dict(version=version)).raise_for_status()
        first = self.workspace()['points'][0]
        self.client.delete(BASE + '/field-points/' + first['point_id'],
                           params={'revision': first['revision']}).raise_for_status()
        for replan in (False, True):
            v = self.plan() if replan else version
            self.assertEqual(self.workspace()['plan']['samples'], [])
            result = self.client.post(BASE + '/field-samples', json=dict(version=v))
            self.assertEqual(result.json()['added'], [])
        self.client.post(BASE + '/field-points', json=dict(
            version=v, latitude=first['latitude'], longitude=first['longitude'])).raise_for_status()
        self.assertEqual(len(self.workspace()['points']), 4)

    def test_reject_plan_returning_after_station_changes(self):
        initial = self.confirm()

        def reconfigure(*args, **kwargs):
            self.client.post(BASE + '/field-confirm', json=dict(CONFIRM, line='۱۰۲')).raise_for_status()
            return plan_routes(*args, **kwargs)

        with patch('app.api.field_workspace.plan_routes', side_effect=reconfigure):
            late = self.client.post(BASE + '/field-routes', json=dict(
                source='geojson', version=initial, network=NETWORK))
            self.assertEqual(late.status_code, 409)
        self.assertEqual(self.workspace()['confirmed']['line'], '۱۰۲')
        self.assertIsNone(self.workspace()['plan'])

    def test_legacy_point_can_join_a_route_but_legacy_mutations_cannot_bypass_it(self):
        legacy = BASE + '/custom-points'
        original = self.client.post(legacy, json=dict(latitude=35.0003, longitude=51)).json()['point']
        version = self.plan()
        p, = self.workspace()['points']
        self.assertEqual(original['point_id'], p['point_id'])
        self.assertTrue(p['editable'])
        url = BASE + '/field-points/' + p['point_id']
        body = dict(version=version, revision=p['revision'], latitude=35.00035, longitude=51)
        self.client.put(url, json=body).raise_for_status()
        self.assertEqual(self.client.put(legacy + '/' + p['point_id'], json=body).status_code, 409)
        self.assertEqual(self.client.delete(legacy + '/' + p['point_id']).status_code, 409)
        self.assertEqual(self.client.delete(legacy).status_code, 409)
        self.assertEqual(self.client.get(BASE + '/points').json()['points'][0]['segment_id'], 'WALK')
        self.assertEqual(self.client.delete(BASE + '?expected_points=0&expected_images=0').status_code, 422)
        self.client.delete(BASE + '?expected_points=1&expected_images=0').raise_for_status()
        self.create()
        self.assertNotIn('confirmed', self.workspace())
        self.assertEqual(self.workspace()['points'], [])

    def test_capture_or_archived_observation_locks_geometry(self):
        service = self.app.state.collection
        version = self.plan()
        self.client.post(BASE + '/field-samples', json=dict(version=version)).raise_for_status()
        p = self.workspace()['points'][0]
        url = BASE + '/field-points/' + p['point_id']
        body = dict(version=version, revision=p['revision'], latitude=35.00034, longitude=51)
        with capture_slot(service, 'S1', p['point_id']):
            self.assertEqual(self.client.put(url, json=body).status_code, 409)
            self.assertEqual(self.client.delete(url, params={'revision': p['revision']}).status_code, 409)
        service.repo.add_check('S1', p['point_id'], 'GOOGLE_STREETVIEW', 'NO_COVERAGE', 'fixture')
        self.assertFalse(self.workspace()['points'][0]['editable'])
        self.assertEqual(self.client.put(url, json=body).status_code, 409)
        self.assertEqual(self.client.delete(url, params={'revision': p['revision']}).status_code, 409)

    def test_station_to_approved_view_to_independent_field_note(self):
        def files(**views):
            result = {}
            for name, i in views.items():
                picture = Image.new('RGB', (350, 350), (i * 30, 65, 98))
                ImageDraw.Draw(picture).ellipse((5, 5, i * 40, 250), fill='white')
                stream = io.BytesIO()
                picture.save(stream, 'PNG')
                result[name] = (name + '.png', stream.getvalue(), 'image/png')
            return result

        plan = self.plan()
        point = self.client.post(BASE + '/field-points',
                                 json=dict(version=plan, latitude=35.0004, longitude=51)).json()
        url = BASE + '/points/' + point['point_id']
        preview = self.client.post(url + '/field/preview-upload', files=files(north=1, east=2, south=3, west=4))
        preview.raise_for_status()
        data = dict(heading=90, preview_id=preview.json()['preview_id'], attribution='fixture', license_note='fixture')
        captured = self.client.post(url + '/field/capture-upload', data=data, files=files(left=5, center=2, right=6))
        captured.raise_for_status()
        images = captured.json()['images']
        self.assertEqual([i['azimuth_heading'] for i in images], [45, 90, 135])
        self.assertTrue(all(i['field_route']['plan_id'] == plan for i in images))
        self.assertEqual(self.client.get(url + '/field-results').status_code, 422)
        approval = dict(image_ids=[i['image_id'] for i in images], location_verified=True,
                        sidewalk_visible=True, privacy_checked=True, rights_confirmed=True)
        self.client.post(url + '/field/approve', json=approval).raise_for_status()
        report = self.client.get(url + '/field-results').json()
        self.assertEqual(report['records'], [])
        self.assertEqual(set(report['rubric']), {'physical', 'visual'})
        ratings = {item['key']: dict(score=value, is_judgeable=True, reason='شاهد آزمایشی')
                   for category, value in [('physical', 2), ('visual', 4)]
                   for item in report['rubric'][category]['indicators']}
        ratings.update(overall_quality=5, visual_evidence_summary='شرح مستقل آزمایشی')
        notes = url + '/field-notes/'
        self.assertEqual(self.client.post(notes + 'unknown', json=ratings).status_code, 422)
        target = notes + images[1]['image_id']
        self.client.post(target, json=ratings).raise_for_status()
        self.assertEqual(self.client.post(target, json=ratings).status_code, 409)
        record, = self.client.get(url + '/field-results').json()['records']
        self.assertEqual(record['scores']['physical']['mean'], 2)
        self.assertEqual(record['scores']['visual']['mean'], 4)
        self.assertEqual(record['scores']['overall_quality'], 5)
        self.assertFalse(self.app.state.collection.repo.evaluations('S1'))
