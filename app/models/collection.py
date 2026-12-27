from typing import Literal, Optional
from pydantic import BaseModel, Field

Source = Literal['GOOGLE_STREETVIEW']
UploadSource = Literal['GOOGLE_STREETVIEW', 'FIELD_PHOTO']


class CoverageReview(BaseModel):
    point_id: str
    source: Source
    status: Literal['AVAILABLE', 'NO_COVERAGE', 'ACCESS_RESTRICTED']
    reason: str = Field(min_length=5, max_length=2000)
    evidence_url: str = Field(min_length=10, max_length=2000)


class CollectionRequest(BaseModel):
    point_ids: list[str] = Field(default_factory=list, max_length=20)
    limit: int = Field(default=10, ge=1, le=20)
    force: bool = False
    download: bool = False


class GoogleCaptureRequest(BaseModel):
    cardinal_directions: bool = True
    panorama_360: bool = False
    heading: float = Field(default=0, ge=0, lt=360, allow_inf_nan=False)


class MapLocation(BaseModel):
    latitude: float = Field(ge=-90, le=90, allow_inf_nan=False)
    longitude: float = Field(ge=-180, le=180, allow_inf_nan=False)


class DirectedCaptureRequest(BaseModel):
    reference_id: str = Field(min_length=1, max_length=100)
    camera: Optional[MapLocation] = None
    target: Optional[MapLocation] = None
    use_reference_heading: bool = False


class GooglePointPreview(BaseModel):
    latitude: float = Field(ge=-90, le=90, allow_inf_nan=False)
    longitude: float = Field(ge=-180, le=180, allow_inf_nan=False)
    point_id: Optional[str] = Field(default=None, max_length=100)


class SidewalkSelection(BaseModel):
    preview_id: str = Field(min_length=1, max_length=64)
    heading: Literal[0, 90, 180, 270]


class ImageReview(BaseModel):
    status: Literal['ACCEPTED', 'REJECTED', 'PENDING_REVIEW']
    sidewalk_visible: bool = False
    sidewalk_absent: bool = False
    reviewed_segment_id: str = Field(default='', max_length=100, pattern=r'^[A-Za-z0-9_-]*$')
    location_verified: bool = False
    privacy_checked: bool = False
    rights_confirmed: bool = False
    dataset_split: Literal['pilot', 'validation', 'main'] = 'pilot'
    rejection_reason: str = Field(max_length=180, default='')
    notes: str = Field(min_length=0, max_length=2000, default='')


class RemoteImageRequest(BaseModel):
    point_id: str
    source: Source
    image_url: str
    source_url: str
    heading: float = Field(ge=0, lt=360, allow_inf_nan=False)
    image_latitude: float = Field(ge=-90, le=90, allow_inf_nan=False)
    image_longitude: float = Field(ge=-180, le=180, allow_inf_nan=False)
    captured_at: Optional[str] = None
    attribution: str = Field(min_length=3)
    license_note: str = Field(min_length=3)
