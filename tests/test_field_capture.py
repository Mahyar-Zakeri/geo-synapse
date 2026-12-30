# SPDX-License-Identifier: MIT
"""No network or real field data; exercise capture and approval via the API."""
import io
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from fastapi.testclient import TestClient
from PIL import Image, ImageDraw

from app.config import Settings
from app.main import create_app
from app.services.field_capture import approved_views, capture_slot


def photo(i):
    picture = Image.new('RGB', (404, 330), (50, (i * 31) % 256, 120))
    ImageDraw.Draw(picture).polygon([(i, 0), (402, 250), (20, 330)], 'white')
    output = io.BytesIO()
    picture.save(output, 'PNG')
    return output.getvalue()


def files(keys, numbers):
    return {key: (key + '.png', photo(i), 'image/png') for key, i in zip(keys.split(), numbers)}


def shots(angles, pano='fixture', start=10):
    return [dict(heading=h, panorama_id=pano, image_bytes=photo(start + i),
                 source_url='https://www.google.com/maps/fixture') for i, h in enumerate(angles)]


class FieldCaptureTests(unittest.TestCase):
    def setUp(self):
        tmp = self.enterContext(tempfile.TemporaryDirectory())
        app = create_app(Settings(data_dir=Path(tmp), stations_file=Path(tmp) / 'stations'))
        self.client = self.enterContext(TestClient(app))
        self.service = app.state.collection
        self.registry = self.service.registry
        self.sid = 'A'
        self.pid, self.url = self.point(self.sid)
        self.cardinals = files('north east south west', (1, 2, 3, 4))
        self.trio = files('left center right', (5, 1, 6))
        self.qc = dict(sidewalk_visible=True, location_verified=True, privacy_checked=True, rights_confirmed=True)

    def point(self, sid):
        self.registry.create_station(sid, sid, 35.71, 51.4)
        point = self.registry.add_custom_point(sid, 35.71, 51.4)
        point['field_route'] = dict(revision='init')
        self.registry.save_custom_points(sid, [point])
        return point['point_id'], f"/api/stations/{sid}/points/{point['point_id']}/field"

    def preview(self):
        result = self.client.post(self.url + '/preview-upload', files=self.cardinals)
        result.raise_for_status()
        self.assertEqual(result.headers['cache-control'], 'no-store')
        self.assertEqual([v['heading'] for v in result.json()['previews']], [0, 90, 180, 270])
        return result.json()['preview_id']

    def upload(self, token, images=None, url=None, **options):
        data = dict(heading=0, attribution='fixture', license_note='fixture', preview_id=token)
        data.update(options)
        return self.client.post((url or self.url) + '/capture-upload', data=data, files=images or self.trio)

    def test_four_then_three_then_explicit_approval(self):
        self.assertEqual(self.client.get(self.url).json()['stage'], 'preview')
        self.assertEqual(self.upload('missing').status_code, 422)
        self.assertEqual(self.client.post(self.url + '/preview-upload',
                                         files=files('north east south', (1, 2, 3))).status_code, 422)
        self.assertEqual(self.client.post(self.url + '/preview-upload',
                                         files=files('north east south west', (1, 2, 3, 3))).status_code, 409)
        token = self.preview()
        self.assertFalse(self.service.repo.images())
        self.assertEqual(self.upload(token, heading=25).status_code, 422)
        self.assertEqual(self.upload(token, heading=90).status_code, 422)
        self.assertEqual(self.upload(token, images=files('left center right', (5, 1, 5))).status_code, 409)
        self.assertEqual(self.upload(token, image_latitude=36, image_longitude=51.4).status_code, 422)
        self.assertFalse(self.service.repo.images())
        pending = self.upload(token).json()
        self.assertEqual(pending['stage'], 'review')
        self.assertEqual([v['azimuth_heading'] for v in pending['images']], [315, 0, 45])
        self.assertEqual([v['field_route']['revision'] for v in pending['images']], ['init'] * 3)
        self.assertEqual(pending, self.client.get(self.url).json())
        self.assertEqual(self.upload(token).status_code, 422)
        self.assertFalse(self.client.get('/api/stations/A/points/' + self.pid + '/field-results').is_success)
        with self.assertRaises(ValueError):
            approved_views(self.service, self.sid, self.pid)
        ids = [im['image_id'] for im in pending['images']]
        single = '/api/images/' + ids[0]
        self.assertEqual(self.client.post(single + '/review', json=dict(self.qc, status='ACCEPTED')).status_code, 409)
        self.assertEqual(self.client.delete(single).status_code, 409)
        self.assertEqual(self.client.post(single + '/evaluate-prompts').status_code, 422)
        body = dict(self.qc, image_ids=ids, dataset_split='validation')
        for change in (dict(image_ids=ids[:2]), dict(privacy_checked=False), dict(sidewalk_absent=True),
                       dict(image_ids=ids[:2] + [ids[1]]), dict(location_verified=False)):
            self.assertEqual(self.client.post(self.url + '/approve', json=dict(body, **change)).status_code, 422)
        self.assertEqual(self.client.get(self.url).json()['stage'], 'review')
        result = self.client.post(self.url + '/approve', json=body)
        result.raise_for_status()
        self.assertEqual(result.json()['stage'], 'approved')
        self.assertEqual(len(approved_views(self.service, self.sid, self.pid)), 3)
        self.assertEqual(self.service.points(self.sid)[0]['status'], 'COMPLETE')
        self.assertEqual(self.client.request('DELETE', self.url + '/draft', json={'image_ids': ids}).status_code, 422)
        self.assertEqual(self.client.post(self.url + '/approve', json=body).status_code, 422)
        self.assertEqual(self.client.get('/api/stations/A/points/' + self.pid + '/field-results').status_code, 200)
        self.assertEqual([i['dataset_split'] for i in self.service.images()], ['validation'] * 3)

    def test_stale_preview_wrong_source_other_point_and_busy(self):
        token = self.preview()
        sid2, url = self.point('B')
        self.assertEqual(self.upload(token, url=url).status_code, 422)
        self.assertEqual(self.client.post(self.url + '/capture',
                                          json=dict(preview_id=token, heading=0)).status_code, 422)
        with capture_slot(self.service, self.sid, self.pid):
            self.assertEqual(self.upload(token).status_code, 409)
        self.assertEqual(self.upload(token, url=url).status_code, 422)
        point = self.registry.point(self.sid, self.pid)
        with self.assertRaises(ValueError):
            self.service.register(photo(10), point, 'FIELD_PHOTO', 0, '', 35.71, 51.4, 'fixture', 'fixture')
        point['field_route']['revision'] = 'regenerated'
        self.registry.save_custom_points(self.sid, [point])
        self.assertEqual(self.upload(token).status_code, 422)
        self.assertFalse(self.service.repo.images())

    def test_tamper_and_retake_preserve_integrity(self):
        pending = self.upload(self.preview()).json()['images']
        ids = [im['image_id'] for im in pending]
        path = self.service.settings.upload_dir / pending[1]['file_name']
        path.write_bytes(b'tampered')
        self.assertEqual(self.client.post(self.url + '/approve', json=dict(self.qc, image_ids=ids)).status_code, 422)
        self.assertEqual(self.client.request('DELETE', self.url + '/draft', json={'image_ids': ids}).status_code, 200)
        self.assertFalse(list(path.parent.iterdir()))
        self.assertFalse(self.service.repo.images())
        pending = self.upload(self.preview()).json()['images']
        self.assertEqual(self.client.request('DELETE', self.url + '/draft', json={'image_ids': ids}).status_code, 422)
        new_ids = [im['image_id'] for im in pending]
        self.client.post(self.url + '/approve', json=dict(
            self.qc, image_ids=new_ids, sidewalk_visible=False, sidewalk_absent=True)).raise_for_status()
        (path.parent / pending[2]['file_name']).unlink()
        with self.assertRaises(ValueError):
            approved_views(self.service, self.sid, self.pid)

    def test_duplicate_image_pixels_and_saved_jpeg_across_stations(self):
        pending = self.upload(self.preview()).json()['images']
        _, url = self.point('B')
        self.assertEqual(self.client.post(url + '/preview-upload', files=self.cardinals).status_code, 409)
        reused_compass = files('north east south west', (20, 21, 3, 23))
        self.assertEqual(self.client.post(url + '/preview-upload', files=reused_compass).status_code, 409)
        other = self.registry.add_custom_point('B', 35.71, 51.4001)
        with self.assertRaises(ValueError):
            self.service.register(photo(3), other, 'FIELD_PHOTO', 0, '', 35.71, 51.4001, 'fixture', 'fixture')
        distinct = files('north east south west', (20, 21, 22, 23))
        token = self.client.post(url + '/preview-upload', files=distinct).json()['preview_id']
        self.assertEqual(self.upload(token, files('left center right', (30, 20, 3)), url).status_code, 409)
        photos = files('left center right', (30, 20, 6))
        self.assertEqual(self.upload(token, photos, url).status_code, 409)
        photos['right'] = ('again.jpg', self.client.get(pending[2]['file_url']).content, 'image/jpeg')
        self.assertEqual(self.upload(token, photos, url).status_code, 409)
        self.assertEqual(len(self.service.repo.images()), 3)
        self.assertEqual(len(list(self.service.settings.upload_dir.iterdir())), 3)

    def test_write_failure_rolls_back_files_and_rows(self):
        token = self.preview()
        original = Path.open

        def fail_second(path, mode='r', *args, **kwargs):
            if mode == 'xb' and list(path.parent.glob('*.jpg')):
                raise OSError('test')
            return original(path, mode, *args, **kwargs)

        with patch.object(Path, 'open', fail_second), self.assertRaises(OSError):
            self.upload(token)
        self.assertFalse(self.service.repo.images())
        self.assertFalse(list(self.service.settings.upload_dir.iterdir()))
        self.upload(token).raise_for_status()

    def test_provider_requires_all_four_and_three_and_one_panorama(self):
        _, url = self.point('B')
        with patch('app.api.field_capture.capture_google_cardinal_directions') as google, \
                patch('app.api.field_capture.capture_directed_views') as directed:
            google.return_value = (shots([0, 90, 180]), {})
            self.assertEqual(self.client.post(self.url + '/preview').status_code, 502)
            google.return_value = (shots([0, 90, 180, 270]), {})
            token = self.client.post(self.url + '/preview').json()['preview_id']
            body = dict(preview_id=token, heading=270)
            directed.return_value = (shots([225, 270]), {})
            self.assertEqual(self.client.post(self.url + '/capture', json=body).status_code, 502)
            directed.return_value = (shots([225, 270, 315], pano='other', start=21), {})
            self.assertEqual(self.client.post(self.url + '/capture', json=body).status_code, 422)
            self.assertFalse(self.service.repo.images())
            directed.return_value = (shots([315, 270, 225], start=21), {})
            good = self.client.post(self.url + '/capture', json=body)
            good.raise_for_status()
            directed.assert_awaited_with(35.71, 51.4, (225, 270, 315), 'fixture', 80)
            self.assertEqual([i['azimuth_heading'] for i in good.json()['images']], [225, 270, 315])
            google.return_value = (shots([0, 90, 180, 270], start=31), {})
            self.assertEqual(self.client.post(url + '/preview').status_code, 409)
            ids = [i['image_id'] for i in good.json()['images']]
            self.client.request('DELETE', self.url + '/draft', json=dict(image_ids=ids)).raise_for_status()
            self.assertFalse(self.service.repo.checks(self.sid))
            self.client.post(url + '/preview').raise_for_status()
