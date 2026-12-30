# SPDX-License-Identifier: MIT
"""One confirmed origin, versioned route plans and editable field samples."""
import json
from copy import deepcopy
from uuid import uuid4
from typing import Literal
from hashlib import sha256

from fastapi import APIRouter, HTTPException, Request
from pydantic import BaseModel, ConfigDict, Field
from app.api.field_routes import RouteRequest
from app.api.routes import active_station, services
from app.models.evaluation import EvaluationOutput
from app.prompts.rubrics import RUBRIC_VERSION
from app.repository import now
from app.services.field_routes import plan_routes, snap_point, ensure_spacing, available_samples
from app.services.field_capture import approved_views
from app.services.proposal_scoring import proposal_rubric, score_evaluation
from app.services.sampling_service import haversine_distance
from app.services.station_service import validate_coordinates

router = APIRouter(prefix='/api/stations/{station_id}')


class Input(BaseModel):
    model_config = ConfigDict(extra='forbid', allow_inf_nan=False, strict=True, str_strip_whitespace=True)


class Confirmation(Input):
    station_name_fa: str = Field(min_length=1, max_length=160)
    center_lat: float = Field(ge=-90, le=90)
    center_lon: float = Field(ge=-180, le=180)
    transit: Literal['metro', 'brt']
    line: str = Field(default='', max_length=100)


class PlanRequest(RouteRequest):
    version: str = Field(min_length=1, max_length=64)


class Version(Input):
    version: str = Field(min_length=1, max_length=64)


class Placement(Version):
    latitude: float = Field(ge=-90, le=90)
    longitude: float = Field(ge=-180, le=180)
    street_name: str = Field(default='', max_length=120)


class Edit(Placement):
    revision: str = Field(min_length=1, max_length=64)


def conflict():
    raise HTTPException(409, 'ایستگاه، مسیر یا نقطه تغییر کرده است. اطلاعات را دوباره بارگذاری کنید.')


def _identity(station):
    return {k: station[k] for k in ('station_name_fa', 'center_lat', 'center_lon')}


def _read(service, station, version=None):
    with service.repo.connect() as db:
        row = db.execute('SELECT payload FROM field_workspaces WHERE station_id=?', (station['station_id'],)).fetchone()
    state = json.loads(row[0]) if row else {}
    if state and any(state['confirmed'][k] != v for k, v in _identity(station).items()):
        state = {}
    if version is not None and state.get('version') != version:
        conflict()
    return state


def _save(service, sid, confirmed, plan=None):
    state = dict(confirmed=confirmed, version=uuid4().hex, plan=plan, updated_at=now())
    with service.repo.connect() as db:
        db.execute('INSERT OR REPLACE INTO field_workspaces VALUES (?,?)',
                   (sid, json.dumps(state, ensure_ascii=False, allow_nan=False)))
    return state


def _exclusions(service, sid):
    # A manual removal is an instruction to skip that site on later automatic passes.
    with service.repo.connect() as db:
        rows = db.execute('SELECT latitude, longitude FROM field_exclusions WHERE station_id=?', (sid,))
        return [dict(row) for row in rows]


def _exclude(service, sid, lat, lon):
    with service.repo.connect() as db:
        db.execute('INSERT OR IGNORE INTO field_exclusions VALUES (?,?,?)', (sid, lat, lon))


@router.get('/field-workspace')
def workspace(station_id: str, request: Request):
    service = services(request)
    with service.field_lock:
        station = active_station(service, station_id)
        state = _read(service, station)
        points = service.points(station_id)
        observed = {i['point_id'] for i in service.repo.checks(station_id)}
        custom = {p['point_id'] for p in service.registry.load_custom_points(station_id)}
        for point in points:
            pid = point['point_id']
            point['editable'] = (pid in custom and not point['images_collected_count'] and pid not in observed)
            point['revision'] = revision(point)
        if state.get('plan'):
            plan = state['plan']
            plan['samples'] = list(available_samples(plan['samples'], points + _exclusions(service, station_id)))
        return dict(state, station=station, points=points)


@router.post('/field-confirm')
def confirm(station_id: str, body: Confirmation, request: Request):
    service = services(request)
    with service.field_lock:
        station = active_station(service, station_id)
        if any(getattr(body, k) != v for k, v in _identity(station).items()):
            conflict()
        state = _read(service, station)
        data = body.model_dump()
        if state and state['confirmed'] == data:
            return state
        if state and any(p.get('field_route') for p in service.registry.points(station_id)):
            raise HTTPException(409, 'برای تغییر مشخصات خط پس از ثبت نمونه، ایستگاه تازه بسازید.')
        return _save(service, station_id, data)


@router.post('/field-routes')
def routes(station_id: str, body: PlanRequest, request: Request):
    service = services(request)
    with service.field_lock:
        station = deepcopy(active_station(service, station_id))
        state = _read(service, station, body.version)
        points = service.registry.points(station_id) + _exclusions(service, station_id)
    # A network request must not lock other stations. Recheck the version on return.
    station['transit'] = state['confirmed']['transit']
    result = plan_routes(station, points=points, **body.model_dump(exclude={'version'}))
    with service.field_lock:
        _read(service, active_station(service, station_id), body.version)
        result.update(step_m=body.step_m, radius_m=body.radius_m, source=body.source,
                      input_network=body.network)
        return _save(service, station_id, state['confirmed'], result)


def revision(point):
    if point.get('field_route'):
        return point['field_route']['revision']
    fields = [point[k] for k in ('point_id', 'latitude', 'longitude', 'street_name')]
    return sha256(json.dumps(fields).encode()).hexdigest()


def _mutable(service, sid, point, expected):
    if revision(point) != expected:
        conflict()
    pid = point['point_id']
    if ((sid, pid) in service.busy_captures or
            any(r['point_id'] == pid for r in service.repo.images(sid) + service.repo.checks(sid))):
        raise HTTPException(409, 'این نقطه در حال برداشت یا دارای مشاهده است. ابتدا برداشت تأییدنشده را لغو کنید.')


def _locate(service, station, version):
    plan = _read(service, station, version)['plan']
    if not plan:
        raise HTTPException(409, 'ابتدا مسیرهای پیاده را بسازید.')
    return plan


def _place(service, station, plan, version, custom, coords, point=None, *, proposal=None, number=None):
    sid = station['station_id']
    nearest = (dict(proposal, snap_m=0) if proposal is not None else
               snap_point(plan['network'], coords.latitude, coords.longitude))
    lat, lon = validate_coordinates(nearest['latitude'], nearest['longitude'])
    if proposal is None:
        ensure_spacing(service.registry.base_points(sid) + custom, lat, lon,
                       ignore_id=point['point_id'] if point else None)
    if point is None:
        number = number or 1 + max((int(p['point_id'].rsplit('-', 1)[-1]) for p in custom), default=0)
        pid = f"{station['point_prefix']}-{number:02d}"
        point = dict(point_id=pid, station_id=sid, station_name=station['station_name_fa'],
                     geometry_status='user_placed_point', sidewalk_side='custom',
                     recommended_headings=[0, 90, 180, 270])
        custom.append(point)
    point.pop('checked_google_panorama_id', None)
    point.update(latitude=lat, longitude=lon, segment_id=nearest['segment_id'],
                 street_name=coords.street_name or nearest['street_name'] or nearest['segment_id'],
                 distance_from_station_meters=round(haversine_distance(
                     station['center_lat'], station['center_lon'], lat, lon), 1),
                 distance_along_segment_meters=round(nearest['offset_m'], 2),
                 field_route=dict(plan_id=version, revision=uuid4().hex, radius_m=plan['radius_m'],
                                  step_m=plan['step_m'], source=plan['source'],
                                  sample_distance_m=nearest.get('distance_m'),
                                  snap_m=round(nearest['snap_m'], 2), placed_at=now()))
    return point


@router.post('/field-points')
def place(station_id: str, body: Placement, request: Request):
    service = services(request)
    with service.field_lock:
        station = active_station(service, station_id)
        plan = _locate(service, station, body.version)
        custom = service.registry.load_custom_points(station_id)
        point = _place(service, station, plan, body.version, custom, body)
        service.registry.save_custom_points(station_id, custom)
        return point


@router.post('/field-samples')
def sample(station_id: str, body: Version, request: Request):
    service = services(request)
    with service.field_lock:
        station = active_station(service, station_id)
        plan = _locate(service, station, body.version)
        custom = service.registry.load_custom_points(station_id)
        added = []
        number = 1 + max((int(p['point_id'].rsplit('-', 1)[-1]) for p in custom), default=0)
        sites = service.registry.base_points(station_id) + custom + _exclusions(service, station_id)
        for sample in available_samples(plan['samples'], sites):
            coords = Placement(version=body.version, latitude=sample['latitude'], longitude=sample['longitude'])
            point = _place(service, station, plan, body.version, custom, coords,
                           proposal=sample, number=number + len(added))
            added.append(point['point_id'])
        if added:
            service.registry.save_custom_points(station_id, custom)
        return dict(added=added, skipped=len(plan['samples']) - len(added))


@router.put('/field-points/{point_id}')
def move(station_id: str, point_id: str, body: Edit, request: Request):
    service = services(request)
    with service.field_lock:
        station = active_station(service, station_id)
        plan = _locate(service, station, body.version)
        custom = service.registry.load_custom_points(station_id)
        point = next((p for p in custom if p['point_id'] == point_id), None)
        if not point:
            raise KeyError(point_id)
        _mutable(service, station_id, point, body.revision)
        previous = point['latitude'], point['longitude']
        _place(service, station, plan, body.version, custom, body, point)
        service.registry.save_custom_points(station_id, custom)
        if previous != (point['latitude'], point['longitude']):
            _exclude(service, station_id, *previous)
        return point


@router.delete('/field-points/{point_id}')
def remove(station_id: str, point_id: str, request: Request, revision: str):
    service = services(request)
    with service.field_lock:
        active_station(service, station_id)
        point = service.registry.point(station_id, point_id)
        _mutable(service, station_id, point, revision)
        if not service.registry.delete_custom_point(station_id, point_id):
            raise KeyError(point_id)
        _exclude(service, station_id, point['latitude'], point['longitude'])
        return dict(removed=point_id)


@router.get('/points/{point_id}/field-results')
def results(station_id: str, point_id: str, request: Request):
    service = services(request)
    active_station(service, station_id)
    views = approved_views(service, station_id, point_id)
    ids = {v['image_id'] for v in views}
    rows = [dict(image_id=r['image_id'], evaluator_type=r['evaluator_type'], created_at=r['created_at'],
                 rubric_version=r.get('rubric_version'), scores=score_evaluation(r))
            for r in service.repo.evaluations(station_id) if r['image_id'] in ids]
    with service.repo.connect() as db:
        for iid in ids:
            note = db.execute('SELECT payload FROM field_notes WHERE image_id=?', (iid,)).fetchone()
            if note:
                rows.append(json.loads(note[0]))
    return dict(rubric=proposal_rubric(), records=rows, version=RUBRIC_VERSION)


@router.post('/points/{point_id}/field-notes/{image_id}')
def note(station_id: str, point_id: str, image_id: str, body: EvaluationOutput, request: Request):
    """A researcher's annotation stays out of the independent validation panels."""
    service = services(request)
    active_station(service, station_id)
    views = approved_views(service, station_id, point_id)
    image = next((v for v in views if v['image_id'] == image_id), None)
    if not image or image['dataset_split'] == 'validation':
        raise ValueError('برای تصویر اعتبارسنجی فقط از فرم ارزیابی مستقل استفاده کنید.')
    row = dict(image_id=image_id, evaluator_type='FIELD_NOTE', created_at=now(),
               image_sha256=image['stored_sha256'], rubric_version=RUBRIC_VERSION, scores=score_evaluation(body))
    with service.repo.connect() as db:
        inserted = db.execute('INSERT OR IGNORE INTO field_notes VALUES (?,?)',
                              (image_id, json.dumps(row, ensure_ascii=False)))
        if not inserted.rowcount:
            raise HTTPException(409, 'یادداشت این تصویر قبلاً ثبت شده است.')
    return row
