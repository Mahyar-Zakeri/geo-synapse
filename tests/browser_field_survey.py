# SPDX-License-Identifier: MIT
"""Run with python tests/browser_field_survey.py after installing Chromium."""
import os
import socket
import sys
import tempfile
import threading
from pathlib import Path
from urllib.parse import parse_qs, urlencode, urlsplit

import requests
import uvicorn
from playwright.sync_api import sync_playwright

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from app.config import Settings
from app.main import create_app
from test_field_capture import files


def fixture(service, base, sid, split, offset):
    service.registry.create_station(sid, 'ایستگاه آزمایشی', 35.71, 51.4)
    point = service.registry.add_custom_point(sid, 35.71, 51.4)
    point['field_route'] = dict(revision='fixture')
    service.registry.save_custom_points(sid, [point])
    pid = point['point_id']
    url = f'{base}/api/stations/{sid}/points/{pid}/field'
    compass = files('north east south west', range(offset, offset + 4))
    token = requests.post(url + '/preview-upload', files=compass).json()['preview_id']
    frame = files('left center right', (offset + 4, offset, offset + 5))
    data = dict(heading=0, preview_id=token, attribution='fixture', license_note='fixture')
    views = requests.post(url + '/capture-upload', files=frame, data=data).json()['images']
    ids = [v['image_id'] for v in views]
    if split:
        approval = dict(location_verified=True, privacy_checked=True, rights_confirmed=True,
                        image_ids=ids, dataset_split=split, sidewalk_visible=True)
        requests.post(url + '/approve', json=approval).raise_for_status()
    return dict(station=sid, point=pid, image=ids[1], mode='validation' if split == 'validation' else 'note'), ids


def rate(page):
    page.locator('[name=overall_quality]').select_option('4')
    page.locator('[name=visual_evidence_summary]').fill('تصویر آزمایشی')
    rows = page.locator('[data-index]')
    for i, row in enumerate(rows.all()):
        row.locator('select').select_option('null' if i == 4 else '3')
        row.locator('input').fill('نمونهٔ آزمایشی')
    assert page.locator('#done').get_attribute('value') == '10'
    page.locator('#submit-survey').click()
    page.wait_for_function("document.querySelector('#notice').textContent.includes('ثبت شد')")


def run(base, service, page):
    errors, paths = [], []
    page.on('pageerror', lambda error: errors.append(str(error)))
    page.on('request', lambda request: paths.append(request.url))
    page.set_default_timeout(10000)
    survey = base + '/survey?'
    note, ids = fixture(service, base, 'A', 'pilot', 1)
    validation, blind_ids = fixture(service, base, 'B', 'validation', 10)
    pending, _ = fixture(service, base, 'C', None, 20)
    main, _ = fixture(service, base, 'D', 'main', 30)
    for query in (pending, dict(note, mode='validation'), dict(validation, mode='note'),
                  dict(note, image=blind_ids[0]), dict(note, station='B'), dict(note, cohort_id='x')):
        page.goto(survey + urlencode(query))
        page.wait_for_selector('#notice.error')
        assert page.locator('#survey-image option').count() == 0
        assert page.locator('#submit-survey').is_disabled()
    page.goto(survey + urlencode(main))
    page.wait_for_selector('#scene:not([hidden])')
    assert page.locator('#participant').is_hidden()
    page.goto(survey + urlencode(note))
    page.wait_for_selector('#scene:not([hidden])')
    assert page.locator('#participant').is_hidden()
    assert page.locator('#station').is_disabled()
    assert page.locator('#survey-image option').count() == 3
    for category in ('physical', 'visual'):
        assert page.locator(f'[data-category={category}] [data-index]').count() == 5
    page.locator('#enlarge').click()
    page.wait_for_selector('#zoom[open] img')
    page.keyboard.press('Escape')
    for idx, width in zip((1, 2, 0), (1260, 360, 390)):
        page.set_viewport_size({'width': width, 'height': 780})
        page.wait_for_selector('#scene:not([hidden])')
        assert page.locator('#survey-image').input_value() == ids[idx]
        assert parse_qs(urlsplit(page.url).query)['image'] == [ids[idx]]
        assert page.locator('[name=overall_quality]').input_value() == ''
        assert page.evaluate('document.documentElement.scrollWidth <= innerWidth')
        rate(page)
    page.wait_for_selector('#finish')
    assert page.locator('#finish').get_attribute('href').endswith('station=A&point=' + note['point'])
    assert not service.repo.evaluations()
    with service.repo.connect() as db:
        assert db.execute('SELECT COUNT(*) FROM field_notes').fetchone()[0] == 3
    page.goto(survey + urlencode(validation))
    page.wait_for_selector('#scene:not([hidden])')
    page.locator('[name=evaluator_id]').fill('rater-01')
    page.locator('[name=consent]').check()
    rate(page)
    page.wait_for_selector('#scene:not([hidden])')
    assert page.locator('#survey-image').input_value() == blind_ids[2]
    assert page.locator('[name=evaluator_id]').input_value() == 'rater-01'
    assert page.locator('[name=consent]').is_checked()
    record, = service.repo.evaluations()
    assert record['image_id'] == blind_ids[1]
    assert record['crossing_conditions']['score'] is None
    assert record['overall_quality'] == 4
    assert record['rubric_version'] == 'proposal-9.3-v1'
    page.goto(survey + 'station=B')
    page.wait_for_selector('#scene:not([hidden])')
    assert page.locator('#station').is_enabled()
    assert page.locator('#survey-image option').count() == 3
    page.locator('#station').select_option('A')
    page.wait_for_function("document.querySelector('#scene-empty').textContent.includes('اعتبارسنجی')")
    assert page.locator('#submit-survey').is_disabled()
    bundle = requests.post(base + '/api/stations/B/validation-bundle')
    bundle.raise_for_status()
    cohort = bundle.headers['X-Cohort-Id']
    page.goto(survey + urlencode(dict(station='B', cohort_id=cohort)))
    page.wait_for_selector('#scene:not([hidden])')
    assert page.locator('#station').is_disabled()
    page.locator('[name=evaluator_id]').fill('rater_02')
    page.locator('[name=consent]').check()
    rate(page)
    assert any(r.get('cohort_id') == cohort for r in service.repo.evaluations())
    assert not any('field-results' in path or 'evaluations/list' in path or not path.startswith(base) for path in paths)
    assert not errors, errors


if __name__ == '__main__':
    with tempfile.TemporaryDirectory() as tmp, socket.socket() as sock:
        config = Settings(data_dir=Path(tmp), stations_file=Path(tmp) / 'stations', ai_backend='disabled')
        app = create_app(config)
        sock.bind(('127.0.0.1', 0))
        base = f'http://127.0.0.1:{sock.getsockname()[1]}'
        server = uvicorn.Server(uvicorn.Config(app, log_level='error'))
        thread = threading.Thread(target=lambda: server.run(sockets=[sock]), daemon=True)
        thread.start()
        try:
            with sync_playwright() as playwright:
                browser = playwright.chromium.launch(executable_path=os.getenv('CHROMIUM_PATH'))
                run(base, app.state.collection, browser.new_page())
                browser.close()
        finally:
            server.should_exit = True
            thread.join(timeout=5)
    print('Field survey browser checks passed.')
