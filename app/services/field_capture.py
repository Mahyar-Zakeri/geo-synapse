# SPDX-License-Identifier: MIT
"""Four compass previews -> one explicit sidewalk bearing -> one indivisible triplet."""
import base64
import hashlib
import io
import json
import re
import time
from contextlib import contextmanager
from uuid import uuid4

from app.models.collection import ImageReview, MapLocation
from app.repository import _check_split, now
from app.services.benchmark_service import eligible
from app.services.collection_service import DuplicateImage, check_capture_conflicts
from app.services.directed_service import distance, sidewalk_views
from app.services.remote_imagery_service import ProviderError

CARDINAL = (0, 90, 180, 270)
GOOGLE = 'GOOGLE_STREETVIEW'
FIELD = 'FIELD_PHOTO'
ROLES = ('left', 'center', 'right')


def _sample(point):
    return dict(latitude=point['latitude'], longitude=point['longitude'])


@contextmanager
def capture_slot(service, sid, pid):
    """Keep the point reserved across provider awaits without blocking unrelated edits."""
    key = (sid, pid)
    with service.field_lock:
        if key in service.busy_captures:
            raise DuplicateImage('برداشت همین نقطه در جریان است. کمی صبر کنید.')
        if service.registry.archived(sid):
            raise ValueError('برداشت در ایستگاه آرشیوی مجاز نیست.')
        point = service.registry.point(sid, pid)
        service.busy_captures.add(key)
    try:
        yield point
    finally:
        with service.field_lock:
            service.busy_captures.discard(key)


def _views(db, sid, pid):
    rows = db.execute('SELECT payload FROM images WHERE station_id=? AND point_id=?', (sid, pid))
    return [json.loads(r[0]) for r in rows]


def _state(point, images):
    if not images:
        return dict(stage='preview', heading=None, images=[])
    if (len(images) != 3 or not images[0].get('field_batch')
            or len({im.get('field_batch') for im in images}) != 1
            or len({im['review_status'] for im in images}) != 1):
        raise ValueError('این نقطه سابقهٔ برداشت دیگری دارد. برای برداشت جدید نقطهٔ جدا انتخاب کنید.')
    indexed = {im['directed_capture']['role']: im for im in images}
    plan = images[0]['directed_capture']['plan']
    if (set(indexed) != set(ROLES) or plan['sample'] != _sample(point)
            or any(im['directed_capture']['plan'] != plan or im.get('field_route') != point.get('field_route')
                   for im in images)
            or any(indexed[v['role']]['azimuth_heading'] != v['heading'] for v in sidewalk_views(plan['bearing_deg']))):
        raise ValueError('مختصات، مسیر یا زاویه‌های برداشت با نقطه سازگار نیست.')
    return dict(stage='approved' if images[0]['review_status'] == 'ACCEPTED' else 'review',
                heading=plan['bearing_deg'], images=[indexed[role] for role in ROLES])


def status(service, sid, pid):
    point = service.registry.point(sid, pid)
    with service.repo.connect() as db:
        return _state(point, _views(db, sid, pid))


def _verify_files(service, images):
    for im in images:
        path = service.settings.upload_dir / im['file_name']
        if not path.is_file() or hashlib.sha256(path.read_bytes()).hexdigest() != im['stored_sha256']:
            raise ValueError('فایل یکی از نماها حذف یا تغییر کرده است.')


def approved_views(service, station_id, point_id):
    state = status(service, station_id, point_id)
    images = state['images']
    if (state['stage'] != 'approved' or service.registry.archived(station_id)
            or not all(eligible(im, images[0]['dataset_split']) for im in images)):
        raise ValueError('برای ارزیابی ابتدا هر سه نمای پیاده‌رو را تأیید کنید.')
    _verify_files(service, images)
    return images


def _check_owners(service, db, point, pano, hashes):
    """Reserve one panorama across stations and match decoded pixels and saved JPEGs."""
    sid, pid = point['station_id'], point['point_id']
    if pano:
        for station in service.registry.stations:
            for other in service.registry.points(station['station_id']):
                if (other.get('checked_google_panorama_id') == pano
                        and (other['station_id'], other['point_id']) != (sid, pid)):
                    raise DuplicateImage(f"این پانوراما برای نقطهٔ {other['point_id']} انتخاب شده است.")
    check_capture_conflicts(db, sid, pid, pano, hashes)


def _ordered(shots, headings, pano):
    if not shots or len(shots) != len(headings) or {shot.get('heading') for shot in shots} != set(headings):
        raise ProviderError('همهٔ جهت‌ها دریافت نشد. دوباره تلاش کنید یا عکس میدانی بارگذاری کنید.')
    if any(shot.get('panorama_id') != pano for shot in shots):
        raise ValueError('همهٔ نماها باید از همان پانورامای انتخابی باشند.')
    lookup = {s['heading']: s for s in shots}
    return [lookup[h] for h in headings]


def _camera(service, point, shots, camera=None):
    for shot in shots:
        if 'image_latitude' in shot or 'image_longitude' in shot:
            current = MapLocation(latitude=shot.get('image_latitude'), longitude=shot.get('image_longitude')).model_dump()
            if ((camera and distance(camera, current) > 1)
                    or distance(point, current) > service.settings.max_offset_meters):
                raise ValueError('موقعیت دوربین با محل برداشت مطابقت ندارد.')
            camera = camera or current
    return camera


def preview(service, point, shots, source):
    if not shots:
        raise ProviderError('چهار نما در دسترس نیست. دوباره تلاش کنید یا عکس میدانی بارگذاری کنید.')
    pano = shots[0].get('panorama_id')
    if source == GOOGLE and (not re.fullmatch(r'[\w-]{1,200}', pano or '', re.ASCII)
                             or point.get('checked_google_panorama_id') not in (None, pano)):
        raise ValueError('پانورامای نقطه تأیید نشد.')
    ordered = _ordered(shots, CARDINAL, pano)
    camera = _camera(service, point, ordered)
    previews, digests, hashes = [], {}, set()
    for angle, shot in zip(CARDINAL, ordered):
        data = shot['image_bytes']
        image, _, digest = service.decode_photo(data)
        if digest in hashes:
            raise DuplicateImage('چهار نمای اولیه باید تصاویر متفاوتی باشند.')
        digests[angle] = digest
        hashes.update((digest, hashlib.sha256(data).hexdigest()))
        image.thumbnail((800, 450))
        buf = io.BytesIO()
        image.save(buf, 'JPEG', quality=84)
        previews.append(dict(heading=angle, views=sidewalk_views(angle),
                             jpeg=base64.b64encode(buf.getvalue()).decode('ascii')))
    token = uuid4().hex
    sid, pid = point['station_id'], point['point_id']
    with service.field_lock, service.repo.connect() as db:
        if service.registry.point(sid, pid) != point:
            raise ValueError('موقعیت تغییر کرده است. چهار نما را دوباره بگیرید.')
        _check_owners(service, db, point, pano, hashes)
        # Only hashes and location metadata survive the preview, never the four images.
        cache = service.field_previews
        for key, old in list(cache.items()):
            if old['expires'] < time.monotonic() or (old['station_id'], old['point_id']) == (sid, pid):
                cache.pop(key)
        if len(cache) >= 128:
            cache.pop(next(iter(cache)))
        cache[token] = dict(station_id=sid, point_id=pid, point=point, panorama_id=pano, camera=camera,
                            source=source, digests=digests, hashes=hashes, expires=time.monotonic() + 1800)
    return dict(preview_id=token, panorama_id=pano, previews=previews)


def selection(service, point, token, heading, source):
    meta = service.field_previews.get(token)
    if (not meta or meta['expires'] < time.monotonic() or meta['point'] != point
            or meta['source'] != source or heading not in meta['digests']):
        raise ValueError('پیش‌نمایش معتبر نیست. چهار نما را برای همین نقطه دوباره بگیرید.')
    return meta


def _insert_batch(service, point, pano, hashes, prepared):
    sid, pid = point['station_id'], point['point_id']
    writes = []
    try:
        with service.repo.connect() as db:
            db.execute('BEGIN IMMEDIATE')
            _check_owners(service, db, point, pano, hashes)
            for record, jpeg in prepared:
                path = service.settings.upload_dir / record['file_name']
                with path.open('xb') as stream:
                    writes.append(path)
                    stream.write(jpeg)
                db.execute('INSERT INTO images VALUES (?,?,?,?,?)',
                           (record['image_id'], sid, pid, record['sha256'], json.dumps(record, ensure_ascii=False)))
            if pano:
                meta = dict(station_id=sid, point_id=pid, source=GOOGLE, status='AVAILABLE',
                            reason='سه نمای پیاده‌رو دریافت شد.', checked_at=now(),
                            field_batch=record['field_batch'], evidence_url=record['source_url'])
                db.execute('INSERT INTO checks(station_id,point_id,source,payload) VALUES (?,?,?,?)',
                           (sid, pid, GOOGLE, json.dumps(meta, ensure_ascii=False)))
            _audit(db, 'field_captured', [r for r, _ in prepared])
    except BaseException:
        for path in writes:
            path.unlink(missing_ok=True)
        raise


def save(service, point, token, heading, source, shots):
    meta = selection(service, point, token, heading, source)
    pano = meta['panorama_id']
    views = sidewalk_views(heading)
    ordered = _ordered(shots, [v['heading'] for v in views], pano)
    camera = _camera(service, point, ordered, meta['camera'])
    origin = ('google_viewer' if source == GOOGLE else 'field_record') if camera else 'sample_point'
    plan = dict(method='preview_heading', sample=_sample(point), panorama_id=pano, camera=camera,
                target=None, distance_m=None, camera_location_source=origin, bearing_deg=heading,
                requested_fov=80 if source == GOOGLE else None, cardinal_sha256=meta['digests'])
    coords = camera or plan['sample']
    prepared, hashes, batch = [], set(), uuid4().hex
    for view, shot in zip(views, ordered):
        record, jpeg = service.prepare_image(
            shot['image_bytes'], point, source, view['heading'], shot.get('source_url', ''),
            coords['latitude'], coords['longitude'], shot.get('attribution', 'Google Street View'),
            shot.get('license_note', 'Google Street View (browser capture)'), shot.get('captured_at'),
            pano, camera_location_source=origin)
        identities = {record[k] for k in ('sha256', 'original_sha256', 'stored_sha256')}
        if jpeg is None or hashes.intersection(identities):
            raise DuplicateImage('سه نمای پیاده‌رو باید متفاوت و تازه باشند.')
        if record['sha256'] in meta['digests'].values() and meta['digests'].get(view['heading']) != record['sha256']:
            raise ValueError('عکس بارگذاری‌شده با جهت انتخابی سازگار نیست.')
        hashes.update(identities)
        record.update(field_batch=batch, camera_location_source=origin,
                      directed_capture=dict(role=view['role'], plan=plan))
        prepared.append((record, jpeg))
    sid, pid = point['station_id'], point['point_id']
    with service.field_lock:
        current = service.registry.point(sid, pid)
        selection(service, current, token, heading, source)
        _insert_batch(service, current, pano, hashes | meta['hashes'], prepared)
        service.field_previews.pop(token, None)
    return _state(point, [r for r, _ in prepared])


def _audit(db, event, images):
    details = dict(batch=images[0]['field_batch'], image_ids=[i['image_id'] for i in images],
                   review=images[0].get('review'))
    db.execute('INSERT INTO audit(created_at,event,payload) VALUES (?,?,?)',
               (now(), event, json.dumps(details, ensure_ascii=False)))


def review_batch(service, point, ids, approval=None):
    """A rejected draft may be retaken. Accepted research evidence is immutable."""
    sid, pid = point['station_id'], point['point_id']
    with service.field_lock, service.repo.connect() as db:
        db.execute('BEGIN IMMEDIATE')
        state = _state(service.registry.point(sid, pid), _views(db, sid, pid))
        images = state['images']
        if state['stage'] != 'review' or sorted(ids) != sorted(im['image_id'] for im in images):
            raise ValueError('برای بازبینی، هر سه عکس برداشت فعلی را انتخاب کنید.')
        if approval is not None:
            if (approval.sidewalk_visible == approval.sidewalk_absent or not all((
                    approval.location_verified, approval.privacy_checked, approval.rights_confirmed))):
                raise ValueError('وضعیت پیاده‌رو، موقعیت، حریم خصوصی و اجازهٔ استفاده را تأیید کنید.')
            _verify_files(service, images)
            _check_split(db, sid, approval.dataset_split, images)
            review = ImageReview(status='ACCEPTED', **approval.model_dump(exclude={'image_ids'}))
            reviewed_at = now()
            for im in images:
                im.update(review_status='ACCEPTED', reviewed_at=reviewed_at, dataset_split=approval.dataset_split,
                          review=review.model_dump())
                db.execute('UPDATE images SET payload=? WHERE id=?', (json.dumps(im, ensure_ascii=False), im['image_id']))
            _audit(db, 'field_approved', images)
        else:
            db.executemany('DELETE FROM images WHERE id=?', [(iid,) for iid in ids])
            db.execute("DELETE FROM checks WHERE station_id=? AND point_id=? AND json_extract(payload,'$.field_batch')=?",
                       (sid, pid, images[0]['field_batch']))
            _audit(db, 'field_draft_discarded', images)
    if approval is None:
        for im in images:
            (service.settings.upload_dir / im['file_name']).unlink(missing_ok=True)
        images = []
    return _state(point, images)
