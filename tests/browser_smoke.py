"""Real-browser workflow against an isolated temporary store; no provider calls."""
import io
import os
import json
import socket
import shutil
import sys
import tempfile
import threading
import time
from pathlib import Path
from unittest.mock import patch
from hashlib import sha256
from zipfile import ZipFile
sys.path.insert(0,str(Path(__file__).resolve().parents[1]))
import requests
import uvicorn
from PIL import Image, ImageDraw
from playwright.sync_api import sync_playwright
from app.config import ROOT, Settings
from app.main import create_app


def main():
    artifacts=ROOT/'artifacts/streetview-smoke';artifacts.mkdir(parents=True,exist_ok=True)
    with tempfile.TemporaryDirectory(prefix='geoai-browser-') as tmp:
        station_dir = shutil.copytree(ROOT/'stations',Path(tmp)/'stations')
        config=Settings(data_dir=Path(tmp),stations_file=station_dir,google_api_key='',ai_backend='disabled')
        app=create_app(config)
        point=app.state.collection.registry.add_custom_point('TEH_METRO_TEATR_SHAHR',35.7012407,51.4055785)
        sock=socket.socket();sock.bind(('127.0.0.1',0))
        port=sock.getsockname()[1]
        server=uvicorn.Server(uvicorn.Config(app,log_level='error'))
        worker=threading.Thread(target=lambda:server.run(sockets=[sock]),daemon=True);worker.start()
        base=f'http://127.0.0.1:{port}'
        for _ in range(100):
            try:
                if requests.get(base+'/api/health',timeout=.2).ok:break
            except requests.RequestException:pass
            time.sleep(.1)
        try:
            with sync_playwright() as p:
                edge=Path('C:/Program Files (x86)/Microsoft/Edge/Application/msedge.exe')
                browser=p.chromium.launch(executable_path=os.getenv("CHROMIUM_PATH") or (str(edge) if edge.exists() else None),headless=True)
                page=browser.new_page(viewport={'width':1440,'height':1100},device_scale_factor=1)
                errors=[];page.on('pageerror',lambda error:errors.append(str(error)))
                page.route('https://**/*',lambda route:route.abort())
                page.goto(base+'/research',wait_until='domcontentloaded')
                page.wait_for_selector('#points-body tr[data-point]')
                assert page.locator('html').get_attribute('dir')=='rtl'
                assert page.locator('#points-body tr[data-point]').count()==1
                page.locator('#map .point-marker-div').first.wait_for(state='visible')
                assert page.locator('#station').input_value()=='TEH_METRO_TEATR_SHAHR'
                assert '۱۰۰' in page.locator('#map-radius-legend').inner_text()
                assert page.locator('#btn-fetch-google-4dirs').count() == 0
                assert page.locator('#open-directed').is_visible()
                assert page.locator('#station option').count()>=2
                page.screenshot(path=str(artifacts/'dashboard-persian-desktop.png'),full_page=False)
                assert page.locator('link[href^="/static/styles.css?v="]').count() == 1
                page.wait_for_function('state.metroLayer?.getLayers().length && state.brtLayer?.getLayers().length')
                assert page.evaluate(r"""state.brtLayer.getLayers().every(marker => {
                    const popup = new DOMParser().parseFromString(marker.getPopup().getContent(), 'text/html');
                    return (popup.body.textContent.match(/\bBRT\b/g) || []).length === 1;
                })""")
                for theme, ink in [('dark', 'rgb(241, 245, 249)'), ('light', 'rgb(33, 56, 47)')]:
                    page.evaluate('(theme) => applyTheme(theme)', theme)
                    for layer in ('metroLayer', 'brtLayer'):
                        color = page.evaluate("""layer => {
                            const marker = state[layer].getLayers().find(
                                candidate => candidate.getPopup().getContent().includes('میدان انقلاب'));
                            marker.openPopup();
                            const title = marker.getPopup().getElement().querySelector('h4');
                            return getComputedStyle(title).color;
                        }""", layer)
                        assert color == ink
                        assert page.evaluate('window.getSelection().toString()') == ''
                page.evaluate("state.map.closePopup(); applyTheme('dark');")
                page.locator('#points-body tr[data-point]').first.locator('button').click()
                assert page.locator('#open-upload, [data-coverage-source], #upload-dialog, .point-source').count()==0
                assert page.locator('.sample-coordinates').bounding_box()['y'] < page.locator('#open-directed').bounding_box()['y']
                image=Image.new('RGB',(640,640),'#316749');ImageDraw.Draw(image).rectangle((40,40,260,370),fill='#ebddba')
                out=io.BytesIO();image.save(out,'PNG')
                service = app.state.collection
                fixture,_ = service.register(out.getvalue(),point,'GOOGLE_STREETVIEW',90,
                    'https://www.google.com/maps/test-fixture',point['latitude'],point['longitude'],'fixture','fixture')
                page.locator('#refresh').click()
                preview=page.locator('#point-inspector .preview-card [data-review]')
                preview.wait_for()
                page.locator('[data-tab=images]').first.click()
                assert page.locator('#image-grid article').count()==0
                page.locator('[data-tab=collection]').first.click()
                preview.click()
                review=page.locator('#review-form')
                assert review.locator('[name=dataset_split]').input_value() == 'pilot'
                review.locator('input[value=REJECTED]').check()
                review.locator('[name=rejection_reason]').select_option(index=1)
                review.locator('[type=submit]').click()
                page.wait_for_function("!document.querySelector('#review-dialog').open")
                page.locator('#point-inspector .preview-card').filter(has_text='ردشده').wait_for()
                assert '۱ ردشده' in page.locator('#points-body').inner_text()
                assert 'در انتظار' not in page.locator('#points-body').inner_text()
                page.locator('[data-tab=images]').first.click()
                assert page.locator('#image-grid article').count()==0
                page.locator('[data-tab=collection]').first.click()
                preview.click()
                review=page.locator('#review-form')
                assert not review.locator('[name=rights_confirmed]').is_checked()
                assert review.locator('[name=rejection_reason]').input_value() == 'مسیر پیاده خارج از کادر است'
                review.locator('input[value=ACCEPTED]').check()
                review.locator('[name=observation][value=visible]').check()
                for field in ('location_verified','privacy_checked','rights_confirmed'):
                    review.locator(f'[name={field}]').check()
                review.locator('[name=notes]').fill('کنترل صحت گردش کار در محیط موقت')
                review.locator('[type=submit]').click()
                page.wait_for_function("!document.querySelector('#review-dialog').open")
                page.locator('[data-tab=images]').first.click()
                page.locator('#image-grid .btn-card-review-action').click()
                assert page.locator('#review-fields').is_hidden()
                page.locator('#review-dialog .close-dialog[aria-label]').click()
                assert page.locator('#image-grid [data-evaluate]').count() == 0
                assert not app.state.collection.repo.evaluations()
                page.screenshot(path=str(artifacts/'image-review-persian.png'),full_page=False)
                # A reviewer can select a separate validation cohort before freezing any bundle.
                assert service.repo.image(fixture['image_id'])['dataset_split']=='pilot'
                page.locator('[data-tab=collection]').first.click()
                preview.click()
                assert review.locator('[name=observation][value=visible]').is_checked()
                review.locator('[name=dataset_split]').select_option('validation')
                review.locator('[type=submit]').click()
                page.wait_for_function("state.images[0].dataset_split === 'validation'")
                page.locator('[data-tab=images]').first.click()
                page.locator('#images [data-tab=results]').click()
                page.locator('.result-switch [aria-controls=gis]').click()
                with page.expect_download() as map_zip:
                    page.locator('#open-walks-download').click()
                with ZipFile(map_zip.value.path()) as z:
                    assert len(json.loads(z.read('targets.geojson'))['features']) == 112
                    assert len(z.read('fieldwork.csv').decode('utf-8-sig').splitlines()) == 113
                    assert z.testzip() is None
                    assert not any(name.endswith('.jpg') for name in z.namelist())
                with page.expect_popup() as opened:
                    page.locator('#open-walks-map').click()
                public = opened.value
                public.wait_for_selector('svg')
                assert public.locator('svg .band').count() == 3
                assert public.locator('.value.r300').is_visible()
                public.locator('input[value="100"]').check()
                assert public.locator('.value.r100').is_visible() and public.locator('.value.r300').is_hidden()
                public.locator('#show').check()
                assert public.locator('.field circle:visible').count() == 112
                public.set_viewport_size({'width':360,'height':800})
                assert public.evaluate('document.documentElement.scrollWidth <= window.innerWidth')
                public.close()
                page.locator('.result-switch [aria-controls=human]').click()
                with page.expect_download() as downloaded:
                    page.locator('#benchmark-bundle').click()
                with ZipFile(downloaded.value.path()) as archive:
                    raw = archive.read('validation-manifest.json')
                fixed = json.loads(raw)
                cohort_id = sha256(raw).hexdigest()
                assert cohort_id in page.locator('#benchmark-survey').get_attribute('href')
                page.locator('#panel-refresh').click()
                page.wait_for_function("document.querySelector('#panel-counts').textContent.includes('شهروندان ۳')")
                comparison = {'version': 1, 'cohort_id': cohort_id,
                    'identities': {model: {'digest': model, 'runtime': 'fixture'} for model in fixed['models']},
                    'predictions': {model: {} for model in fixed['models']}}
                page.locator('#benchmark-file').set_input_files({
                    'name': 'validation-scores.json', 'mimeType': 'application/json',
                    'buffer': json.dumps(comparison).encode('utf-8'),
                })
                page.locator('#benchmark-results:not([hidden])').wait_for()
                assert page.locator('#benchmark-metrics tr').count() == 12
                page.locator('#prompt-effects summary').click()
                assert page.locator('#prompt-rows tr').count() == 4
                assert '—' in page.locator('#prompt-rows').inner_text()
                assert '—' in page.locator('#benchmark-metrics').inner_text()
                page.locator('#benchmark-unit').select_option('four_views')
                assert page.locator('#benchmark-metrics tr').count() == 12
                assert page.locator('#run-prompt-levels').count() == 0
                with page.expect_download():
                    page.locator('#benchmark-bundle').click()
                assert page.locator('#benchmark-results').is_hidden()
                assert page.locator('#benchmark-export').is_disabled()
                page.locator('.result-switch [aria-controls=descriptions]').click()
                page.locator('.text-setup > summary').click()
                assert page.locator('.point-text-prompts summary').all_text_contents()[:3] == [
                    'پرامپت ساده', 'پرامپت متوسط', 'پرامپت پیشرفته']
                page.locator('#select-all-point-text').click()
                assert page.locator('#point-text-points input[type=text]').count() == 0
                with page.expect_download() as downloaded:
                    page.locator('#download-point-text').click()
                with ZipFile(downloaded.value.path()) as archive:
                    bundle = json.loads(archive.read('manifest.json'))
                    assert bundle['points'][0]['point_id'] == point['point_id']
                    assert bundle['points'][0]['target_sidewalk'] == ''
                    assert len(bundle['points'][0]['views']) == 1
                report = {'schema_version': 1, 'station_id': bundle['station_id'],
                          'run': {'model': {'name': 'qwen3-vl:8b-instruct'}},
                          'points': {}, 'errors': {point['point_id']: {
                              'prompt_level': 'BASE',
                              'detail': 'The model did not return complete text in Persian script.'
                          }}}
                result_file = page.locator('#point-text-result-file-8b')
                result_file.set_input_files({'name': 'point-text-results.json', 'mimeType': 'application/json',
                                             'buffer': json.dumps(report).encode('utf-8')})
                page.locator('.point-result-error').wait_for()
                assert 'پرامپت ساده' in page.locator('.point-result-error').inner_text()
                assert 'بررسی زبان فارسی' in page.locator('.point-result-error').inner_text()
                entry = bundle['points'][0]
                response = {'description_fa': 'کف پیاده‌رو دیده می‌شود. در نمای V1 نیز مشخص است.', 'unjudgeable_fa': 'عرض دقیق.',
                            'evidence_image_ids': [entry['views'][0]['image_id']]}
                report['points'] = {point['point_id']: dict(entry, texts=dict.fromkeys(['BASE', 'GUIDED', 'EXPERT'], response))}
                report['errors'] = {}
                report['bundle_point_count'] = 3
                result_file.set_input_files({'name': 'point-text-results.json', 'mimeType': 'application/json',
                                             'buffer': json.dumps(report, ensure_ascii=False).encode('utf-8')})
                page.locator('.point-result-card img').first.wait_for(state='attached')
                assert page.locator('.point-result-card').count() == 3
                assert 'کف پیاده‌رو دیده می‌شود' in page.locator('.point-result-card').first.inner_text()
                assert 'عکس‌های مرتبط با توضیح' in page.locator('.point-result-card').first.inner_text()
                assert page.locator('.point-result-card img').count() == 3
                page.wait_for_function("document.querySelector('.point-result-card img').naturalWidth > 0")
                assert 'V1' not in page.locator('.point-result-card').first.inner_text()
                slot_8b = page.locator('[data-point-text-model="8b"]')
                assert '۲ نقطهٔ پردازش‌نشده از ۳ نقطهٔ بسته' in slot_8b.locator('.point-text-load-status').inner_text()
                response.update(physical_fa='کف مسیر یکنواخت است.', visual_fa='درختان کنار مسیر پراکنده‌اند.')
                result_file.set_input_files({'name': 'point-text-results-v7-8b.json', 'mimeType': 'application/json',
                                             'buffer': json.dumps(report, ensure_ascii=False).encode('utf-8')})
                slot_8b.get_by_text('کیفیت کالبدی', exact=True).first.wait_for()
                assert slot_8b.get_by_text('کیفیت بصری', exact=True).count() == 3
                assert response['visual_fa'] in slot_8b.inner_text()
                del response['physical_fa'], response['visual_fa']
                response['recommendations'] = {
                    'physical': [{'criterion': 'surface_quality', 'text_fa': 'ترمیم بخش ناهموار کف در نمای V1.',
                                  'evidence_image_id': entry['views'][0]['image_id']}],
                    'visual': [],
                }
                report['points'] = {}
                report['run']['recommendation_protocol'] = 4
                report['partial_points'] = {point['point_id']: dict(entry, texts={'GUIDED': response})}
                report['errors'] = {point['point_id']: {
                    'prompt_level': 'BASE',
                    'detail': 'A recommendation decision has an invalid criterion or missing evidence.',
                    'raw_response': json.dumps(dict(response, evidence_refs=['V1']), ensure_ascii=False),
                }}
                result_file.set_input_files({'name': 'point-text-results-v3.json', 'mimeType': 'application/json',
                                             'buffer': json.dumps(report, ensure_ascii=False).encode('utf-8')})
                slot_8b.get_by_text('این توضیح از پاسخ ذخیره‌شدهٔ اجرای قبلی بازیابی شد.').wait_for()
                assert 'ترمیم بخش ناهموار' not in slot_8b.inner_text()
                assert slot_8b.locator('.point-result-card img').count() == 2
                slot_2b = page.locator('[data-point-text-model="2b"]')
                file_2b = page.locator('#point-text-result-file-2b')
                file_2b.set_input_files({'name': 'point-text-results-v3-8b.json', 'mimeType': 'application/json',
                                         'buffer': json.dumps(report, ensure_ascii=False).encode('utf-8')})
                slot_2b.locator('.point-text-file-error:not([hidden])').wait_for()
                assert slot_2b.locator('.point-result-card').count() == 0
                report['run']['model']['name'] = 'qwen3-vl:2b-instruct'
                report['errors'] = {point['point_id']: {'levels': {
                    'BASE': {'detail': 'The model response was cut off.'},
                }}}
                file_2b.set_input_files({'name': 'point-text-results-v5-2b.json', 'mimeType': 'application/json',
                                         'buffer': json.dumps(report, ensure_ascii=False).encode('utf-8')})
                slot_2b.locator('.point-result-error').wait_for()
                assert 'سقف طول پاسخ' in slot_2b.locator('.point-result-error').inner_text()
                assert slot_8b.locator('.point-result-card img').count() == 2
                assert page.locator('#point-text-result-point').input_value() == point['point_id']
                page.locator('.result-switch [aria-controls=human]').click()
                page.locator('#saved-experiments > summary').click()
                page.wait_for_selector('#group-metrics tr')
                assert '—' in page.locator('#validation-results').inner_text()
                page.locator('#spatial-panel summary').click()
                page.locator('#spatial-button').click()
                page.wait_for_selector('#spatial-results table')
                assert 'داده ناکافی' in page.locator('#spatial-results').inner_text()
                # Blinded human survey: actual model controls/results are absent.
                page.goto(base+'/survey?station=REMOVED&cohort_id='+cohort_id,wait_until='networkidle')
                assert page.locator('#station').is_disabled()
                assert page.locator('#survey-image option').count() == 0
                page.goto(base+'/survey?station=TEH_METRO_TEATR_SHAHR&cohort_id='+cohort_id,wait_until='networkidle')
                assert page.locator('#station').is_disabled()
                page.wait_for_selector('#scene:not([hidden])')
                page.locator('[name=evaluator_id]').fill('browser_rater_001')
                page.locator('[name=consent]').check()
                page.locator('[name=overall_quality]').select_option('4')
                page.locator('[name=visual_evidence_summary]').fill('فقط شواهد fixture آزمون')
                blocks=page.locator('[data-index]')
                for i in range(blocks.count()):
                    blocks.nth(i).locator('select').select_option('null' if i==4 else '3')
                    blocks.nth(i).locator('input').fill('در تصویر آزمون بررسی شد')
                page.locator('#submit-survey').click()
                page.wait_for_function("document.querySelector('#notice').textContent.includes('ثبت شد')")
                assert len(app.state.collection.repo.evaluations())==1
                assert page.locator('#station').is_disabled()
                assert app.state.collection.repo.evaluations()[0]['cohort_id'] == cohort_id
                page.goto(base+'/research',wait_until='networkidle')
                for width, height in [(901, 680), (900, 680), (360, 640), (390, 844)]:
                    page.set_viewport_size({'width':width,'height':height})
                    sticky = page.locator('.map-panel').evaluate("el => getComputedStyle(el).position === 'sticky'")
                    assert sticky == (width > 900), f'Unexpected map behavior at {width}px'
                page.wait_for_selector('#points-body tr[data-point]')
                assert page.evaluate('document.documentElement.scrollWidth <= window.innerWidth')
                page.screenshot(path=str(artifacts/'dashboard-persian-mobile.png'),full_page=True)
                service=app.state.collection
                pilot=service.registry.add_custom_point(point['station_id'],35.70124,51.40529)
                sample=io.BytesIO()
                image.transpose(Image.Transpose.FLIP_LEFT_RIGHT).save(sample, 'PNG')
                stored,_=service.register(sample.getvalue(),pilot,'GOOGLE_STREETVIEW',0,
                    'https://www.google.com/maps/fixture',pilot['latitude'],pilot['longitude'],
                    'Google','fixture',panorama_id='fixture',camera_location_source='sample_point')
                requests.post(base+'/api/images/'+stored['image_id']+'/review',json=dict(status='ACCEPTED',
                    sidewalk_visible=True,location_verified=True,privacy_checked=True,rights_confirmed=True)).raise_for_status()
                page.reload(wait_until='networkidle')
                page.locator('#points-body tr[data-point]').last.locator('button').click()
                def shot(angle, color):
                    frame = Image.new('RGB',(640,480),color)
                    ImageDraw.Draw(frame).rectangle((20,20,180,180),fill='white')
                    out=io.BytesIO()
                    frame.save(out,'JPEG')
                    return dict(heading=angle, image_bytes=out.getvalue(), panorama_id='fixture',
                                source_url='https://www.google.com/maps/fixture')
                with patch('app.api.routes.capture_google_cardinal_directions') as preview, patch('app.api.routes.capture_directed_views') as final:
                    preview.return_value = ([shot(angle,'red') for angle in (0,90,180,270)], {})
                    page.locator('#open-directed').click()
                    assert page.locator('#directed-submit').is_disabled()
                    page.locator('#directed-refs [data-angle="270"]').click(timeout=5000)
                    assert '۳۱۵' in page.locator('#directed-angles').inner_text()
                    assert page.evaluate("document.querySelector('#directed-dialog').scrollWidth <= document.querySelector('#directed-dialog').clientWidth")
                    page.keyboard.press('Escape')
                    page.locator('#directed-refs button').first.wait_for(state='detached')
                    assert len(service.repo.images(point['station_id']))==2
                    page.locator('#open-directed').click()
                    assert page.locator('#directed-submit').is_disabled()
                    page.locator('#directed-refs [data-angle="270"]').click(timeout=5000)
                    final.return_value=([shot(225,'yellow'),shot(270,'green'),shot(315,'purple')], {})
                    page.locator('#directed-submit').click()
                    page.locator('#open-directed:disabled').wait_for(timeout=5000)
                    assert len(service.repo.images(point['station_id']))==5
                    preview.return_value=([dict(shot(angle,'red'),panorama_id='next') for angle in (0,90,180,270)], {})
                    final.return_value=([dict(shot(a,c),panorama_id='next') for a,c in [(315,'orange'),(0,'gray'),(45,'pink')]], {})
                    page.evaluate("previewPoint(35.70115,51.40547)")
                    page.locator('#directed-refs [data-angle="0"]').click(timeout=5000)
                    page.locator('#directed-submit').click()
                    page.locator('#directed-dialog').wait_for(state='hidden',timeout=5000)
                    assert len(service.repo.images(point['station_id']))==8
                page.mouse.move(0,0)
                for selector in ('#btn-add-station', '#btn-delete-station'):
                    assert page.locator(selector).evaluate("""el => {
                        const style = getComputedStyle(el);
                        return parseFloat(style.borderTopWidth) >= 1 && style.borderTopColor !== 'rgba(0, 0, 0, 0)';
                    }""")
                page.evaluate("state.settings.checked_station_delete = false")
                page.locator('#btn-delete-station').click()
                page.locator('#confirm-delete .cancel-delete').click()
                assert len(service.repo.images(point['station_id']))==8
                service.registry.add_custom_point('TEH_METRO_VALIASR',35.715866,51.423979)
                page.locator('#station').select_option('TEH_METRO_VALIASR')
                page.wait_for_function("state.station?.station_id==='TEH_METRO_VALIASR'")
                page.locator('#btn-clear-points').click()
                page.locator('#confirm-delete .confirm-remove').click()
                page.locator('#confirm-delete').wait_for(state='hidden',timeout=5000)
                assert not service.registry.points('TEH_METRO_VALIASR')
                assert len(service.repo.images(point['station_id']))==8
                for expected in [1,0]:
                    page.locator('#btn-delete-station').click()
                    page.locator('#confirm-delete .confirm-remove').click()
                    page.locator('#confirm-delete').wait_for(state='hidden',timeout=5000)
                    assert len(requests.get(base+'/api/stations').json()['stations'])==expected
                assert page.locator('#no-stations').is_visible()
                assert not service.repo.images()
                page.locator('[data-new-station]').click()
                station_code = page.locator('#station-form [name=station_id]')
                station_code.fill('نمونه 1')
                assert station_code.evaluate('el => el.validity.patternMismatch')
                station_code.fill('M-01_A')
                assert station_code.evaluate('el => el.checkValidity()')
                for key,val in dict(station_name_fa='ایستگاه آزمون',station_id='EXAMPLE',center_lat='35.7',center_lon='51.4').items():
                    page.locator('#station-form [name='+key+']').fill(val)
                page.locator('#station-form [type=submit]').click()
                page.wait_for_function("state.station?.station_id==='EXAMPLE'",timeout=5000)
                assert page.locator('#toggle-add-point').is_visible()
                assert page.locator('#point-inspector [data-review]').count()==0
                # No imagery provider is needed to create a point and review a field photo.
                page.locator('#field-mode').check()
                with patch('app.api.routes.capture_google_cardinal_directions') as provider:
                    page.evaluate("previewPoint(35.70001,51.40001)")
                    page.locator('#position-only').click()
                    field_photo = page.locator('#field-photo')
                    field_photo.wait_for()
                    field_photo.evaluate("el => el.scrollIntoView({block: 'center', behavior: 'instant'})")
                    assert field_photo.evaluate("""el => {
                        const rect = el.getBoundingClientRect();
                        return el.contains(document.elementFromPoint(rect.x + rect.width / 2, rect.y + rect.height / 2));
                    }"""), 'Field photo action is covered by another element'
                    field_photo.click()
                    provider.assert_not_called()
                form = page.locator('#field-form')
                form.locator('[name=file]').set_input_files(
                    {'name':'field.png','mimeType':'image/png','buffer':out.getvalue()})
                form.locator('[name=attribution]').fill('survey team')
                form.locator('[name=license_note]').fill('synthetic test only')
                form.locator('[name=azimuth_heading]').fill('100')
                form.locator('[type=submit]').click()
                page.locator("#point-inspector .preview-card [data-review]").click(timeout=5000)
                review.locator('[name=observation][value=absent]').check()
                review.locator('[name=reviewed_segment_id]').fill('S-01')
                review.locator('[name=dataset_split]').select_option('main')
                for field in ('location_verified','privacy_checked','rights_confirmed'):
                    review.locator(f'[name={field}]').check()
                review.locator('[type=submit]').click()
                page.wait_for_function("state.images[0]?.review?.sidewalk_absent", timeout=5000)
                entry, = service.repo.images('EXAMPLE')
                assert entry['source'] == 'FIELD_PHOTO'
                assert entry['review']['reviewed_segment_id'] == 'S-01'
                assert not entry['review']['sidewalk_visible']
                assert entry['dataset_split'] == 'main'
                page.locator('[data-tab=images]').first.click()
                page.locator('#images [data-tab=results]').click()
                page.locator('.result-switch [aria-controls=gis]').click()
                page.locator('#gis-split').select_option('main')
                page.wait_for_function("!document.querySelector('#gis-bundle').disabled")
                with page.expect_download() as main_download:
                    page.locator('#gis-bundle').click()
                with ZipFile(main_download.value.path()) as archive:
                    main_raw = archive.read('validation-manifest.json')
                assert json.loads(main_raw)['dataset_split'] == 'main'
                comparison.update(cohort_id=sha256(main_raw).hexdigest())
                page.locator('#gis-file').set_input_files({
                    'name':'main-scores.json','mimeType':'application/json',
                    'buffer':json.dumps(comparison).encode('utf-8')})
                page.locator('#gis-report').wait_for(state='visible')
                with page.expect_download() as report_download:
                    page.locator('#gis-report').click()
                assert json.loads(Path(report_download.value.path()).read_bytes())['manifest']['dataset_split'] == 'main'
                page.locator('#gis-split').select_option('pilot')
                page.wait_for_function("document.querySelector('#gis-status').textContent === ''")
                assert page.locator('#gis-report').is_hidden()
                assert page.locator('#gis-bundle').is_disabled()
                assert not errors,errors
                browser.close()
                result={'status':'passed','checks':['main study separated from pilot','frozen form station binding','new cohort clears stale results','public GIS map and QGIS archive','remaining human panel forms','field photo and observed absence','cohort selection and prompt effects','RTL desktop','vendored Leaflet without external requests','metro and BRT popup themes','Valiasr Metro default and 100 m map radius','temporary previews and three selected views for new and existing points','station deletion, cancel, empty state and creation','collection review and approved-only gallery','read-only gallery preview','disabled AI saves no results','point prompt and ZIP handoff','empty validation is null','spatial data insufficient','human survey submission','mobile width','single-column map clears the field photo action','no JavaScript errors'],'screenshots':3}
                (artifacts/'browser-report.json').write_text(json.dumps(result,ensure_ascii=False,indent=2),encoding='utf-8')
                print(json.dumps(result,ensure_ascii=False))
        finally:
            server.should_exit=True;worker.join(timeout=5);sock.close()


if __name__=='__main__':main()
