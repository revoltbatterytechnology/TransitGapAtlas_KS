"""CDC PLACES ingest and derive API."""

from __future__ import annotations

import uuid

from fastapi import APIRouter, BackgroundTasks, Depends, HTTPException, Query, status
from pydantic import BaseModel, Field
from sqlalchemy import func, select, text
from sqlalchemy.orm import Session

from app.config import get_settings
from app.db import SessionLocal, get_session, models
from app.services.job_runner import create_job, run_job, unlink_async_job_log
from app.services.places_derive import derive_health_indicators_for_state
from app.services.places_ingest import delete_places_ingest_job_data, ingest_places_for_state
from app.services.state_scope import require_state_fips

router = APIRouter(prefix="/places", tags=["places"])


class PlacesIngestRequest(BaseModel):
    state_fips: str = Field(..., min_length=2, max_length=2)
    release_year: int | None = Field(default=None, ge=2010, le=2030)


class PlacesIngestAccepted(BaseModel):
    job_id: uuid.UUID
    status: str = "queued"
    state_fips: str
    release_year: int


class PlacesInfo(BaseModel):
    state_fips: str
    indicator_count: int
    tract_count: int
    latest_release_year: int | None


class PlacesIngestJobDeleteResult(BaseModel):
    job_id: uuid.UUID
    indicators_deleted: int


@router.delete(
    "/ingest/runs/{job_id}",
    response_model=PlacesIngestJobDeleteResult,
    summary="Delete a PLACES ingest job and remove loaded CDC indicators for its scope.",
)
def delete_places_ingest_run(
    job_id: uuid.UUID,
    db: Session = Depends(get_session),
) -> PlacesIngestJobDeleteResult:
    job = db.get(models.AsyncJob, job_id)
    if job is None:
        raise HTTPException(status_code=404, detail="places ingest job not found")
    try:
        counts = delete_places_ingest_job_data(
            db,
            job_id=job_id,
            kind=job.kind,
            status=job.status,
            params=dict(job.params or {}),
            scope=dict(job.scope or {}),
        )
    except ValueError as exc:
        msg = str(exc)
        if msg == "job is still active":
            raise HTTPException(status_code=409, detail=msg) from exc
        if msg == "not a places ingest job":
            raise HTTPException(status_code=400, detail=msg) from exc
        raise HTTPException(status_code=400, detail=msg) from exc

    unlink_async_job_log(job_id)
    db.delete(job)
    db.commit()
    return PlacesIngestJobDeleteResult(
        job_id=job_id,
        indicators_deleted=counts["indicators_deleted"],
    )


@router.get("/info", response_model=PlacesInfo)
def get_places_info(
    db: Session = Depends(get_session),
    state_fips: str = Query(..., min_length=2, max_length=2),
) -> PlacesInfo:
    try:
        resolved = require_state_fips(db, state_fips)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    count = db.scalar(
        select(func.count())
        .select_from(models.HealthIndicator)
        .where(models.HealthIndicator.state_fips == resolved)
    )
    latest = db.scalar(
        select(func.max(models.HealthIndicator.places_release_year)).where(
            models.HealthIndicator.state_fips == resolved
        )
    )
    tracts = db.execute(
        text(
            """
            SELECT COUNT(DISTINCT cg.geoid)::int
              FROM health_indicators hi
              JOIN census_geographies cg ON cg.id = hi.census_geography_id
             WHERE hi.state_fips = :state_fips
            """
        ),
        {"state_fips": resolved},
    ).scalar_one()
    return PlacesInfo(
        state_fips=resolved,
        indicator_count=int(count or 0),
        tract_count=int(tracts or 0),
        latest_release_year=int(latest) if latest else None,
    )


@router.post(
    "/ingest",
    response_model=PlacesIngestAccepted,
    status_code=status.HTTP_202_ACCEPTED,
)
def trigger_places_ingest(
    payload: PlacesIngestRequest,
    background_tasks: BackgroundTasks,
    db: Session = Depends(get_session),
) -> PlacesIngestAccepted:
    settings = get_settings()
    try:
        resolved = require_state_fips(db, payload.state_fips)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    release_year = payload.release_year or settings.places_release_year
    job_id = create_job(
        kind="places_ingest",
        params={"state_fips": resolved, "release_year": release_year},
        scope={"state_fips": resolved},
    )

    def _runner() -> None:
        def _do(ctx) -> dict:
            session = SessionLocal()
            try:
                stats = ingest_places_for_state(
                    session,
                    state_fips=resolved,
                    release_year=release_year,
                    retain_source_payload=settings.census_retain_source_payload,
                )
                derive_health_indicators_for_state(
                    session, state_fips=resolved, vintage=release_year
                )
                return stats
            finally:
                session.close()

        run_job(job_id, _do)

    background_tasks.add_task(_runner)
    return PlacesIngestAccepted(
        job_id=job_id, state_fips=resolved, release_year=release_year
    )


class PlacesDeriveResult(BaseModel):
    state_fips: str
    updated: int


@router.post("/derive", response_model=PlacesDeriveResult)
def trigger_places_derive(
    db: Session = Depends(get_session),
    state_fips: str = Query(..., min_length=2, max_length=2),
    vintage: int | None = Query(default=None),
) -> PlacesDeriveResult:
    try:
        resolved = require_state_fips(db, state_fips)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    updated = derive_health_indicators_for_state(
        db, state_fips=resolved, vintage=vintage
    )
    return PlacesDeriveResult(state_fips=resolved, updated=updated)
