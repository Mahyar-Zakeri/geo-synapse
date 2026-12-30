# SPDX-License-Identifier: MIT
"""Point-specific compass, capture and quality review endpoints."""
from typing import Literal

from fastapi import APIRouter, Form, Request, Response, UploadFile
from pydantic import BaseModel, Field, StrictBool
from starlette.concurrency import run_in_threadpool

from app.models.collection import SidewalkSelection
from app.services import field_capture as fc
from app.services.directed_service import sidewalk_views
from app.services.google_streetview_service import capture_directed_views, capture_google_cardinal_directions

router = APIRouter(prefix='/api/stations/{station_id}/points/{point_id}/field')


class Batch(BaseModel):
    image_ids: list[str] = Field(min_length=3, max_length=3)


class Approval(Batch):
    sidewalk_visible: StrictBool = False
    sidewalk_absent: StrictBool = False
    location_verified: StrictBool
    privacy_checked: StrictBool
    rights_confirmed: StrictBool
    dataset_split: Literal['pilot', 'validation', 'main'] = 'pilot'
    reviewed_segment_id: str = Field(default='', max_length=100, pattern=r'^[A-Za-z0-9_-]*$')
    notes: str = Field(default='', max_length=2000)


@router.get('')
def read_status(station_id: str, point_id: str, request: Request, response: Response):
    response.headers['Cache-Control'] = 'no-store'
    service = request.app.state.collection
    state = fc.status(service, station_id, point_id)
    if state['stage'] == 'approved' and state['images'][0]['dataset_split'] != 'validation':
        with service.repo.connect() as db:
            for image in state['images']:
                image['has_field_note'] = bool(db.execute(
                    'SELECT 1 FROM field_notes WHERE image_id=?', (image['image_id'],)).fetchone())
    return state


@router.post('/preview')
async def google_preview(station_id: str, point_id: str, request: Request, response: Response):
    service = request.app.state.collection
    response.headers['Cache-Control'] = 'no-store'
    with fc.capture_slot(service, station_id, point_id) as point:
        shots, _ = await capture_google_cardinal_directions(
            point['latitude'], point['longitude'], panorama_id=point.get('checked_google_panorama_id'))
        return await run_in_threadpool(fc.preview, service, point, shots, fc.GOOGLE)


@router.post('/preview-upload')
def field_preview(station_id: str, point_id: str, request: Request, response: Response,
                  north: UploadFile, east: UploadFile, south: UploadFile, west: UploadFile):
    service = request.app.state.collection
    response.headers['Cache-Control'] = 'no-store'
    with fc.capture_slot(service, station_id, point_id) as point:
        shots = [dict(heading=h, image_bytes=file.file.read(service.settings.max_upload_bytes + 1))
                 for h, file in zip(fc.CARDINAL, (north, east, south, west))]
        return fc.preview(service, point, shots, fc.FIELD)


@router.post('/capture')
async def google_capture(station_id: str, point_id: str, request: Request, body: SidewalkSelection):
    service = request.app.state.collection
    with fc.capture_slot(service, station_id, point_id) as point:
        meta = fc.selection(service, point, body.preview_id, body.heading, fc.GOOGLE)
        headings = tuple(v['heading'] for v in sidewalk_views(body.heading))
        shots, _ = await capture_directed_views(
            point['latitude'], point['longitude'], headings, meta['panorama_id'], 80)
        return await run_in_threadpool(fc.save, service, point, body.preview_id, body.heading, fc.GOOGLE, shots)


@router.post('/capture-upload')
def field_capture(station_id: str, point_id: str, request: Request, left: UploadFile, center: UploadFile,
                  right: UploadFile, preview_id: str = Form(min_length=1, max_length=64), heading: int = Form(),
                  attribution: str = Form(min_length=1, max_length=500),
                  license_note: str = Form(min_length=1, max_length=2000), captured_at: str = Form(''),
                  image_latitude: float | None = Form(None, ge=-90, le=90),
                  image_longitude: float | None = Form(None, ge=-180, le=180)):
    service = request.app.state.collection
    with fc.capture_slot(service, station_id, point_id) as point:
        fc.selection(service, point, preview_id, heading, fc.FIELD)
        camera = {}
        if image_latitude is not None or image_longitude is not None:
            if image_latitude is None or image_longitude is None:
                raise ValueError('هر دو مؤلفهٔ مختصات دوربین لازم است.')
            camera = dict(image_latitude=image_latitude, image_longitude=image_longitude)
        shots = [dict(heading=v['heading'], image_bytes=file.file.read(service.settings.max_upload_bytes + 1),
                      attribution=attribution, license_note=license_note, captured_at=captured_at or None, **camera)
                 for v, file in zip(sidewalk_views(heading), (left, center, right))]
        return fc.save(service, point, preview_id, heading, fc.FIELD, shots)


@router.post('/approve')
def approve(station_id: str, point_id: str, request: Request, body: Approval):
    service = request.app.state.collection
    with fc.capture_slot(service, station_id, point_id) as point:
        return fc.review_batch(service, point, body.image_ids, body)


@router.delete('/draft')
def discard(station_id: str, point_id: str, request: Request, body: Batch):
    service = request.app.state.collection
    with fc.capture_slot(service, station_id, point_id) as point:
        return fc.review_batch(service, point, body.image_ids)
