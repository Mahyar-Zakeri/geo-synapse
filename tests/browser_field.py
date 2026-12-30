# SPDX-License-Identifier: MIT
"""Exercise the real map, photo and scoring flow without third-party traffic."""
import os
from pathlib import Path
import shutil
import socket
import sys
import tempfile
import threading

import uvicorn
from playwright.sync_api import sync_playwright

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from app.config import ROOT, Settings
from app.main import create_app
from test_field_capture import photo
from browser_field_survey import rate


def run(page, base, app):
    errors = []
    page.set_default_timeout(6000)
    page.on('pageerror', lambda e: errors.append(str(e)))
    page.route('https://**', lambda route: route.abort())
    images = ROOT / 'artifacts' / 'field'
    images.mkdir(parents=True, exist_ok=True)
    find = page.locator

    def shot(name):
        page.wait_for_selector('body:not(.wait)')
        assert not errors, errors
        assert page.evaluate('document.documentElement.scrollWidth <= innerWidth'), name
        page.screenshot(path=str(images / (name + '.png')), full_page=True)

    def put(name, seed):
        find(f'input[name={name}]').set_input_files(dict(name=f'{name}.png', mimeType='image/png', buffer=photo(seed)))

    try:
        page.goto(base)
        find('#confirm-station').wait_for()
        shot('station')
        for button, other in [('metro','brt'), ('brt','metro')]:
            layer = find(f'#toggle-{button}-layer')
            layer.click()
            assert layer.get_attribute('aria-pressed') == 'false'
            assert find(f'#toggle-{other}-layer').get_attribute('aria-pressed') == 'true'
            layer.click()
        find('#confirm-station').click()
        find('#source').wait_for()
        assert find('#source').input_value() == 'local'
        find('[name=radius][value="200"] + span').click()
        find('#build').click()
        find('#bulk').wait_for()
        shot('network')
        find('#bulk').click()
        find('#capture').wait_for()
        assert find('#points button').count() == 52
        shot('samples')
        find('#points button').first.click()
        find('#editor summary').click()
        find('#street').fill('ورودی شمالی')
        find('#edit button').click()
        page.wait_for_function("document.querySelector('#editor p').innerText.includes('ورودی شمالی')")
        find('#remove').click()
        find('#confirm [value=no]').click()
        assert find('#points button').count() == 52
        find('#remove').click()
        find('#confirm [value=yes]').click()
        page.wait_for_function("document.querySelectorAll('#points button').length === 51")
        find('#points button').first.click()
        find('#capture').click()
        find('#manual-preview').wait_for()
        assert find('[data-to="5"]').is_disabled()
        for number, name in enumerate(('north','east','south','west'), 1):
            put(name, number)
        find('#manual-preview button[type=submit]').click()
        find('[data-heading="90"]').click()
        assert find('[data-heading]').count() == 4
        for name, number in [('left',5), ('center',2), ('right',6)]:
            put(name, number)
        find('[name=attribution]').fill('آزمون رابط')
        find('[name=license_note]').fill('فقط داده آزمایشی')
        find('#manual-capture button[type=submit]').click()
        find('#approve-capture').wait_for()
        page.reload()
        find('#approve-capture').wait_for()
        assert find('#photos img').count() == 3
        assert find('[data-to="5"]').is_disabled()
        find('[name=sidewalk][value=visible]').check()
        for name in ('location_verified','privacy_checked','rights_confirmed'):
            find(f'[name={name}]').check()
        find('#approve-capture').click()
        find('#evaluate-view').wait_for()
        assert find('[data-to="5"]').is_enabled()
        assert find('#field-report section').count() == 2
        assert find('#field-report details').count() == 10
        shot('evaluation')
        find('#evaluate-view').click()
        find('#scene:not([hidden])').wait_for()
        rate(page)
        find('#back').click()
        find('#capture-result').wait_for()
        assert 'شاخص قابل قضاوت' in find('#field-report').inner_text()
        find('#back-to-points').click()
        find('#editor').wait_for()
        assert find('#remove').count() == 0
        find('[data-to="1"]').click()
        page.set_viewport_size({'width':360,'height':780})
        shot('mobile')
        find('#search').fill('آزادگان')
        find('#matches button', has_text='BRT').first.click()
        assert find('#transit').input_value() == 'brt'
        find('#name').fill('ایستگاه آزمایشی')
        find('#confirm-station').click()
        find('#source').select_option('draw')
        page.wait_for_selector('#drawing:not([hidden])')
        frame = find('#map').bounding_box()
        x, y = frame['x']+frame['width']/2, frame['y']+frame['height']/2
        page.mouse.click(x + 115, y + 8)
        page.wait_for_function("document.querySelector('#draw-count').innerText.includes('۱ مسیر')")
        find('#build').click()
        find('#bulk').wait_for()
        shot('drawn')
        find('#bulk').click()
        find('#editor').wait_for()
        assert find('#points button').count() == 3
        shot('mobile-points')
        # Drag the first marker along a real rendered Leaflet polyline.
        page.wait_for_selector('#map:not(.leaflet-zoom-anim):not(.leaflet-pan-anim)')
        point = find('#map .sample.selected')
        marker = point.bounding_box()
        sx, sy = marker['x']+marker['width']/2, marker['y']+marker['height']/2
        page.mouse.move(sx, sy)
        page.mouse.down()
        page.mouse.move(sx - 14, sy, steps=8)
        page.mouse.up()
        page.wait_for_function("document.querySelector('#notice').textContent.includes('ویرایش نقطه')")
        active = app.state.collection.registry.stations[-1]
        updated = app.state.collection.registry.points(active['station_id'])[0]
        assert updated['field_route']['sample_distance_m'] < 25, updated
        assert find('#bulk').count() == 0
        find('#remove').click()
        find('#confirm [value=yes]').click()
        page.wait_for_selector('#editor', state='detached')
        assert find('#bulk').count() == 0
        # Pan/zoom can change the old screen position. Project the missing
        # interval relative to the two markers that are still on the map.
        a, b = [marker.bounding_box() for marker in find('#map .sample').all()]
        page.mouse.click(2*a['x']-b['x']+a['width']/2, 2*a['y']-b['y']+a['height']/2)
        find('#editor').wait_for()
        assert find('#points button').count() == 3
        assert len(app.state.collection.registry.stations) == 4
        assert not errors, errors
    except Exception:
        print('FIELD ERRORS', errors)
        if not page.is_closed():
            try:
                print(find('#notice').text_content(timeout=1000))
                page.screenshot(path=str(images / 'failure.png'), full_page=True, timeout=2500)
            except Exception as error:
                print('Unable to capture diagnostic screenshot', str(error))
        raise


if __name__ == '__main__':
    with tempfile.TemporaryDirectory() as tmp, socket.socket() as sock:
        config = Settings(data_dir=Path(tmp), stations_file=shutil.copytree(ROOT/'stations',Path(tmp)/'stations'),
                          google_api_key='', ai_backend='disabled')
        app = create_app(config)
        sock.bind(('127.0.0.1',0))
        base = f'http://127.0.0.1:{sock.getsockname()[1]}'
        server = uvicorn.Server(uvicorn.Config(app, log_level='error'))
        worker = threading.Thread(target=lambda:server.run(sockets=[sock]),daemon=True)
        worker.start()
        try:
            with sync_playwright() as playwright:
                browser = playwright.chromium.launch(executable_path=os.getenv('CHROMIUM_PATH'))
                run(browser.new_page(viewport={'width':1370,'height':860}), base, app)
                browser.close()
        finally:
            server.should_exit = True
            worker.join(timeout=5)
    print('Field workspace browser checks passed.')
