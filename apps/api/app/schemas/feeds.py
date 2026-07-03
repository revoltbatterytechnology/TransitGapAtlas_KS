from __future__ import annotations

import uuid
from datetime import date, datetime
from typing import Any

from pydantic import BaseModel, Field, HttpUrl

from app.schemas.common import ORMModel


class FeedCreate(BaseModel):
    name: str = Field(..., max_length=200)
    short_name: str | None = Field(default=None, max_length=50)
    state_fips: str | None = Field(
        default=None,
        description=(
            "FIPS code of the primary state for this feed. Defaults to the seeded "
            "default state (Kansas, ``20``) when omitted."
        ),
        min_length=2,
        max_length=2,
    )
    gtfs_url: HttpUrl | None = None
    license_notes: str | None = None
    contact_email: str | None = None


class FeedRead(ORMModel):
    id: uuid.UUID
    name: str
    short_name: str | None
    state_fips: str
    gtfs_url: str | None
    is_active: bool
    created_at: datetime
    route_count: int = 0
    latest_import_status: str | None = None
    latest_import_id: uuid.UUID | None = None
    latest_import_at: datetime | None = None


class FeedImportCreate(BaseModel):
    source_uri: HttpUrl | None = Field(
        default=None, description="Override the agency_feed.gtfs_url for this import."
    )


class FeedImportRead(ORMModel):
    id: uuid.UUID
    feed_id: uuid.UUID
    source_uri: str | None
    storage_uri: str | None
    checksum: str | None
    status: str
    error_log: str | None
    feed_start_date: date | None
    feed_end_date: date | None
    metadata_json: dict[str, Any]
    imported_at: datetime | None
    created_at: datetime


class FeedImportListItem(FeedImportRead):
    feed_name: str
    routes_count: int = 0
    stops_count: int = 0
    shapes_count: int = 0
    agencies: list[AgencyImportSummary] = Field(default_factory=list)


class FeedImportReloadAccepted(BaseModel):
    """Response when a pipeline or GTFS reload is queued."""

    import_id: uuid.UUID
    scope: str = Field(description="pipeline | gtfs")
    status: str = Field(default="queued", description="Background task accepted")


class ImportChainNode(BaseModel):
    """One node in the post-import analysis delivery line."""

    key: str
    label: str
    status: str = Field(description="queued | running | succeeded | failed")
    run_id: str | None = None
    job_id: str | None = None
    started_at: str | None = None
    finished_at: str | None = None
    error: str | None = None


class ImportChainStatus(BaseModel):
    """Ordered delivery-line state for an import's auto analysis chain."""

    import_id: uuid.UUID
    feed_name: str | None = None
    import_status: str
    started: bool = Field(description="True once the chain (or energy) has begun")
    active: bool = Field(description="True while any node is queued or running")
    dismissed: bool = Field(
        default=False, description="True once the user has hidden the finished banner"
    )
    triggered_at: str | None = None
    nodes: list[ImportChainNode]


class AgencyImportSummary(BaseModel):
    """Agency row scoped to one feed import snapshot with route counts."""

    id: uuid.UUID
    name: str
    gtfs_agency_id: str | None = None
    feed_id: uuid.UUID | None = None
    data_source: str | None = None
    route_count: int = Field(default=0, ge=0)
