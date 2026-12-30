# SPDX-License-Identifier: MIT
"""Request for a station's walking catchment, before committing any sample."""
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, model_validator


class RouteRequest(BaseModel):
    model_config = ConfigDict(extra='forbid', strict=True, allow_inf_nan=False)

    source: Literal['local', 'osm', 'geojson'] = 'local'
    radius_m: Literal[100, 200, 300] = 100
    step_m: int = Field(default=25, ge=5, le=100)
    network: dict | None = None

    @model_validator(mode='after')
    def check_source(self):
        if (self.source == 'geojson') != (self.network is not None):
            raise ValueError('شبکهٔ ورودی فقط برای منبع GeoJSON لازم و مجاز است.')
        return self
