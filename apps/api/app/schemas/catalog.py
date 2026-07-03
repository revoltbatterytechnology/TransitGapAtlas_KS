from __future__ import annotations

import uuid
from datetime import datetime
from typing import Any

from pydantic import BaseModel, Field

from app.schemas.common import ORMModel


class AgencyRead(ORMModel):
    id: uuid.UUID
    name: str
    data_source: str | None
    source_date_note: str | None
    download_date_note: str | None
    catalog_url: str | None
    feed_id: uuid.UUID | None
    gtfs_agency_id: str | None = None
    route_count: int = Field(default=0, ge=0)
    metadata_json: dict[str, Any]
    created_at: datetime
    updated_at: datetime


class AgencyGeoCard(BaseModel):
    id: uuid.UUID
    name: str
    gtfs_agency_id: str | None = None
    feed_id: uuid.UUID | None = None
    feed_import_id: uuid.UUID
    census_year: int
    route_count: int = 0
    counties_served: list[str] = Field(default_factory=list)
    tracts_served: list[str] = Field(default_factory=list)
    latest_import_status: str | None = None
    computed_at: datetime
    cache_hit: bool = False
    feed_info: dict[str, Any] | None = None


class AgencyCatalogImportReport(BaseModel):
    rows_read: int = Field(ge=0)
    rows_created: int = Field(ge=0)
    rows_updated: int = Field(ge=0)
    errors: list[str] = Field(default_factory=list)


class AgencyCatalogLinkBody(BaseModel):
    feed_id: uuid.UUID | None = Field(
        default=None,
        description="Link this catalog operator to a GTFS feed registration, or null to unlink.",
    )
    name: str | None = Field(
        default=None,
        min_length=1,
        max_length=400,
        description="Rename this agency operator.",
    )
