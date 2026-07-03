"""Pydantic models for /routing endpoints (r5py-backed)."""

from __future__ import annotations

from datetime import datetime
from typing import Any

from pydantic import BaseModel, Field, model_validator

from app.schemas.common import FeatureCollection


class RoutingPoint(BaseModel):
    """A single origin/destination point sent to r5py."""

    id: str = Field(..., min_length=1, max_length=80, description="Stable identifier echoed in the response.")
    lon: float = Field(..., ge=-180.0, le=180.0)
    lat: float = Field(..., ge=-90.0, le=90.0)


class IsochroneRequest(BaseModel):
    origins: list[RoutingPoint] = Field(default_factory=list, min_length=0, max_length=50)
    cutoffs_min: list[int] | None = Field(
        default=None,
        description="Time cutoffs in minutes. Defaults to R5_DEFAULT_CUTOFFS_MINUTES.",
    )
    departure: datetime | None = None
    modes: list[str] | None = None

    @model_validator(mode="after")
    def validate_cutoffs(self) -> "IsochroneRequest":
        if self.cutoffs_min is not None:
            cleaned = sorted({int(c) for c in self.cutoffs_min if int(c) > 0})
            if not cleaned:
                raise ValueError("cutoffs_min must contain at least one positive integer")
            if any(c > 240 for c in cleaned):
                raise ValueError("cutoff_min values must be <= 240 minutes")
            self.cutoffs_min = cleaned
        if not self.origins:
            raise ValueError("at least one origin is required")
        return self


class IsochroneResponse(BaseModel):
    departure: str
    cutoffs_min: list[int]
    modes: list[str]
    origin_count: int
    polygon_count: int
    feature_collection: FeatureCollection


class MatrixRequest(BaseModel):
    origins: list[RoutingPoint] = Field(default_factory=list, min_length=1, max_length=500)
    destinations: list[RoutingPoint] = Field(default_factory=list, min_length=1, max_length=500)
    departure: datetime | None = None
    modes: list[str] | None = None
    max_time_min: int = Field(default=60, ge=5, le=240)


class MatrixRow(BaseModel):
    from_id: str
    to_id: str
    travel_time_min: float | None


class MatrixResponse(BaseModel):
    departure: str
    max_time_min: int
    modes: list[str]
    requested_origins: int
    requested_destinations: int
    cells_returned: int
    rows: list[MatrixRow]


class NetworkStatusResponse(BaseModel):
    available: bool
    osm_pbf_path: str | None = None
    osm_pbf_exists: bool = False
    feed_count: int = 0
    feeds: list[dict[str, Any]] = Field(default_factory=list)
    last_built_at: str | None = None
    signature: str | None = None
    cache_dir: str
    error: str | None = None


class NetworkRebuildResponse(BaseModel):
    job_id: str
    status: str
