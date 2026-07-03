"""Shared list-filter mixin for analytics/transit/anomalies/energy endpoints.

Order of preference when resolving scope:

1. ``feed_import_id`` — exact GTFS snapshot scope (primary analytics key).
2. ``feed_ids`` — registered feeds (resolves to all snapshots).
3. ``state_fips`` + optional ``county_fips`` — narrows the feed list via
   ``feeds.state_fips`` and filters tracts via geoid prefix.

These filters are not enforced at the schema layer (`feed_import_id` may live
beside `state_fips` so callers can paginate within a snapshot). It is the
endpoint's responsibility to apply them in SQL.
"""

from __future__ import annotations

import uuid
from datetime import date

from fastapi import Query
from pydantic import BaseModel, Field, field_validator


class ListFilters(BaseModel):
    feed_import_id: uuid.UUID | None = Field(
        default=None,
        description="Primary analytics scope: a specific GTFS snapshot.",
    )
    feed_id: uuid.UUID | None = None
    feed_ids: list[uuid.UUID] | None = None
    state_fips: str | None = Field(default=None, max_length=2)
    county_fips: str | None = Field(default=None, max_length=5)
    route_id: str | None = None
    date_from: date | None = None
    date_to: date | None = None
    score_min: float | None = Field(default=None, ge=0.0, le=1.0)
    score_max: float | None = Field(default=None, ge=0.0, le=1.0)
    severity: list[str] | None = Field(
        default=None,
        description="Severity filter; depends on endpoint (low|medium|high|info|warn|error).",
    )
    sort: str | None = Field(
        default=None,
        description="Sort key. Prefix with '-' for descending (e.g. -population_uncovered).",
    )
    limit: int = Field(default=50, ge=1, le=500)
    offset: int = Field(default=0, ge=0)

    @field_validator("state_fips")
    @classmethod
    def _zero_pad_state(cls, v: str | None) -> str | None:
        return v.zfill(2) if v else v


def list_filters_dep(
    feed_import_id: uuid.UUID | None = Query(default=None),
    feed_id: uuid.UUID | None = Query(default=None),
    feed_ids: list[uuid.UUID] | None = Query(default=None),
    state_fips: str | None = Query(default=None),
    county_fips: str | None = Query(default=None),
    route_id: str | None = Query(default=None),
    date_from: date | None = Query(default=None),
    date_to: date | None = Query(default=None),
    score_min: float | None = Query(default=None, ge=0.0, le=1.0),
    score_max: float | None = Query(default=None, ge=0.0, le=1.0),
    severity: list[str] | None = Query(default=None),
    sort: str | None = Query(default=None),
    limit: int = Query(default=50, ge=1, le=500),
    offset: int = Query(default=0, ge=0),
) -> ListFilters:
    """FastAPI dependency that materializes ``ListFilters`` from query params."""
    return ListFilters(
        feed_import_id=feed_import_id,
        feed_id=feed_id,
        feed_ids=feed_ids,
        state_fips=state_fips,
        county_fips=county_fips,
        route_id=route_id,
        date_from=date_from,
        date_to=date_to,
        score_min=score_min,
        score_max=score_max,
        severity=severity,
        sort=sort,
        limit=limit,
        offset=offset,
    )
