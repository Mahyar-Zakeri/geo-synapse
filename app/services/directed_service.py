"""Paired pilot using a fixed Street View panorama and an explicit sidewalk target."""
import math
import re
from uuid import uuid4

from app.models.collection import SidewalkSelection

from app.services.sampling_service import haversine_distance


def bearing(camera, target):
    """Initial bearing, clockwise from geographic north on the sampling sphere."""
    a, b = map(math.radians, (camera['latitude'], target['latitude']))
    delta = math.radians(target['longitude'] - camera['longitude'])
    x = math.cos(a) * math.sin(b) - math.sin(a) * math.cos(b) * math.cos(delta)
    y = math.sin(delta) * math.cos(b)
    return math.degrees(math.atan2(y, x)) % 360


def distance(a, b):
    return haversine_distance(a['latitude'], a['longitude'], b['latitude'], b['longitude'])


def preview_key(service, station_id, draft, panorama_id, headings, camera):
    # Only keep the lookup metadata. Preview pixels live in the response.
    token = uuid4().hex
    cache = service.sidewalk_previews
    if len(cache) >= 128:
        cache.pop(next(iter(cache)))
    cache[token] = dict(station_id=station_id, point_id=draft.point_id,
                        sample=dict(latitude=draft.latitude, longitude=draft.longitude),
                        panorama_id=panorama_id, headings=headings, camera=camera)
    return token


def sidewalk_views(angle):
    return [dict(role=role, heading=(round(angle) + delta) % 360)
            for role, delta in [('left', -45), ('center', 0), ('right', 45)]]


def preview_plan(service, point, body, images):
    meta = service.sidewalk_previews.get(body.preview_id)
    sample = dict(latitude=point['latitude'], longitude=point['longitude'])
    if (not meta or meta['station_id'] != point['station_id']
            or meta['point_id'] not in (None, point['point_id'])
            or distance(sample, meta['sample']) > 0.02
            or body.heading not in meta['headings']
            or point.get('checked_google_panorama_id') not in (None, meta['panorama_id'])):
        raise ValueError('پیش‌نمایش با نقطه یا جهت انتخابی سازگار نیست. دوباره پیش‌نمایش بگیرید.')
    pano = meta['panorama_id']
    owner = service.other_google_panorama_point(point['station_id'], pano, point['point_id'])
    if owner:
        raise ValueError(f'این پانوراما به نقطهٔ {owner} اختصاص یافته است.')
    plan = dict(method='preview_heading', sample=sample, panorama_id=pano,
                camera=meta['camera'], target=None, distance_m=None,
                camera_location_source='google_viewer' if meta['camera'] else 'sample_point',
                bearing_deg=body.heading, requested_fov=80)
    saved = {}
    for image in images:
        capture = image.get('directed_capture')
        if not capture or image['review_status'] == 'REJECTED':
            continue
        previous = capture['plan']
        if any(previous.get(key) != plan[key] for key in ('method','sample','panorama_id','bearing_deg','requested_fov')):
            raise ValueError('برای تغییر جهت، ابتدا عکس‌های قبلی این نقطه را بازبینی و رد یا حذف کنید.')
        plan = previous
        saved[capture['role']] = image
    return plan, sidewalk_views(body.heading), saved


def directed_plan(service, point, body):
    images = [i for i in service.images(point['station_id']) if i['point_id'] == point['point_id']]
    if isinstance(body, SidewalkSelection):
        return preview_plan(service, point, body, images)
    ref = next((i for i in images if i['image_id'] == body.reference_id), None)
    if (not ref or ref.get('directed_capture') or ref['review_status'] != 'ACCEPTED'
            or ref['dataset_split'] != 'pilot' or not ref.get('review', {}).get('rights_confirmed')
            or not re.fullmatch(r'[A-Za-z0-9_-]{1,200}', ref.get('panorama_id') or '')):
        raise ValueError('برای مقایسه، یک عکس تأییدشدهٔ پایلوت با شناسهٔ پانوراما از همین نقطه لازم است.')
    pano = ref['panorama_id']
    if point.get('checked_google_panorama_id') and point['checked_google_panorama_id'] != pano:
        raise ValueError('پانورامای عکس با نمای فعلی نقطه متفاوت است.')
    if body.use_reference_heading:
        if body.camera or body.target:
            raise ValueError('برای برداشت از روی عکس مرجع، موقعیت تخمینی وارد نکنید.')
        camera, target, separation = None, None, None
        angle = ref['azimuth_heading']
        origin = 'sample_point'
    else:
        if not body.target:
            raise ValueError('یک هدف روی پیاده‌رو مشخص کنید.')
        if ref.get('camera_location_source') == 'google_viewer':
            camera = dict(latitude=ref['image_latitude'], longitude=ref['image_longitude'])
            origin = 'google_viewer'
        elif body.camera:
            camera = body.camera.model_dump()
            origin = 'manual_map'
        else:
            raise ValueError('محل دوربین در عکس مرجع مشخص نیست. آن را روی نقشه تعیین کنید.')
        target = body.target.model_dump()
        limit = service.settings.max_offset_meters
        if max(distance(point, camera), distance(point, target)) > limit:
            raise ValueError(f'دوربین و هدف باید در فاصلهٔ حداکثر {limit:g} متری نقطهٔ نمونه باشند.')
        separation = distance(camera, target)
        if separation < 1:
            raise ValueError('برای تعیین جهت، محل دوربین و پیاده‌رو را حداقل یک متر از هم جدا کنید.')
        angle = bearing(camera, target)
    plan = dict(reference_id=ref['image_id'], panorama_id=pano, camera=camera,
                method='reference_heading' if body.use_reference_heading else 'map_bearing',
                sample=dict(latitude=point['latitude'], longitude=point['longitude']),
                camera_location_source=origin, target=target,
                distance_m=round(separation, 2) if separation is not None else None,
                bearing_deg=round(angle, 3) % 360, requested_fov=80)
    views = sidewalk_views(angle)
    saved = {}
    for image in images:
        meta = image.get('directed_capture')
        if not meta or image['review_status'] == 'REJECTED':
            continue
        if meta['plan'] != plan:
            raise ValueError('این نقطه برداشت جهت‌دار فعال دارد. برای هدف دیگر ابتدا عکس‌های قبلی را بازبینی کنید.')
        saved[meta['role']] = image
    return plan, views, saved
