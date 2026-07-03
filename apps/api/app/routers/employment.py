"""LEHD Workplace Area Characteristics (WAC) employment ingest API."""

from __future__ import annotations

import logging
import uuid
from typing import Any

from fastapi import APIRouter, BackgroundTasks, Depends, HTTPException, Query, status
from pydantic import BaseModel, Field
from sqlalchemy.orm import Session

from app.db import SessionLocal, get_session, models
from app.services.employment_ingest import (
    delete_employment_ingest_job_data,
    employment_summary,
    list_employment_centroids,
    run_employment_ingest,
)
from app.services.job_runner import create_job, run_job, unlink_async_job_log
from app.services.state_scope import resolve_state_fips

router = APIRouter(prefix="/employment", tags=["employment"])

logger = logging.getLogger(__name__)


class EmploymentIngestCreate(BaseModel):
    state_fips: str = Field(..., min_length=2, max_length=2, description="2-digit state FIPS")
    vintage: int = Field(default=2022, ge=2010, le=2030)
    source_url: str | None = Field(
        default=None,
        description=(
            "Override the default LODES URL. Accepts https:// or file:// URIs. "
            "Default: https://lehd.ces.census.gov/data/lodes/LODES8/<state>/wac/"
            "<state>_wac_S000_JT00_<vintage>.csv.gz"
        ),
    )
    geo_type: str = Field(
        default="block group",
        description="Aggregation target: 'block group' (12-digit) or 'tract' (11-digit).",
    )


class EmploymentIngestAccepted(BaseModel):
    job_id: str
    status: str
    state_fips: str
    vintage: int


class EmploymentSummary(BaseModel):
    rows: int
    total_jobs: int
    state_count: int
    latest_vintage: int | None
    with_centroid: int
    by_state: list[dict[str, Any]]


class EmploymentCentroid(BaseModel):
    geoid: str
    jobs_total: int
    lon: float
    lat: float


class EmploymentIngestJobDeleteResult(BaseModel):
    job_id: uuid.UUID
    rows_deleted: int


@router.delete(
    "/ingest/runs/{job_id}",
    response_model=EmploymentIngestJobDeleteResult,
    summary="Delete a LEHD ingest job and remove loaded employment data for its scope.",
)
def delete_employment_ingest_run(
    job_id: uuid.UUID,
    db: Session = Depends(get_session),
) -> EmploymentIngestJobDeleteResult:
    job = db.get(models.AsyncJob, job_id)
    if job is None:
        raise HTTPException(status_code=404, detail="employment ingest job not found")
    try:
        counts = delete_employment_ingest_job_data(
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
        if msg == "not an employment ingest job":
            raise HTTPException(status_code=400, detail=msg) from exc
        raise HTTPException(status_code=400, detail=msg) from exc

    unlink_async_job_log(job_id)
    db.delete(job)
    db.commit()
    return EmploymentIngestJobDeleteResult(
        job_id=job_id,
        rows_deleted=counts["rows_deleted"],
    )


@router.post(
    "/ingest",
    response_model=EmploymentIngestAccepted,
    status_code=status.HTTP_202_ACCEPTED,
    summary="Queue a LEHD WAC employment ingest job",
)
def queue_employment_ingest(
    payload: EmploymentIngestCreate,
    background_tasks: BackgroundTasks,
    db: Session = Depends(get_session),
) -> EmploymentIngestAccepted:
    try:
        resolved = resolve_state_fips(db, payload.state_fips)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    if resolved is None:
        raise HTTPException(status_code=400, detail="state_fips is required")

    if payload.geo_type not in ("block group", "tract"):
        raise HTTPException(
            status_code=400,
            detail="geo_type must be 'block group' or 'tract'",
        )

    job_id = create_job(
        kind="employment_ingest",
        params={
            "state_fips": resolved,
            "vintage": payload.vintage,
            "geo_type": payload.geo_type,
            "source_url": payload.source_url,
        },
        scope={"state_fips": resolved},
        max_attempts=1,
    )

    def _do(ctx) -> dict[str, Any]:
        ctx.progress(stage="employment_ingest", message="fetching LEHD WAC rows")
        session = SessionLocal()
        try:
            stats = run_employment_ingest(
                session,
                state_fips=ctx.params["state_fips"],
                vintage=int(ctx.params["vintage"]),
                source_url=ctx.params.get("source_url"),
                geo_type=ctx.params.get("geo_type") or "block group",
            )
        finally:
            session.close()
        return {
            "rows_fetched": stats.rows_fetched,
            "block_groups_written": stats.block_groups_written,
            "blocks_skipped": stats.blocks_skipped,
            "centroids_attached": stats.centroids_attached,
            "total_jobs": stats.total_jobs,
            "source_url": stats.source_url,
            "error": stats.error,
        }

    def _runner() -> None:
        try:
            run_job(job_id, _do)
        except Exception:  # noqa: BLE001
            logger.exception("employment_ingest job failed (%s)", job_id)

    background_tasks.add_task(_runner)
    return EmploymentIngestAccepted(
        job_id=str(job_id),
        status="queued",
        state_fips=resolved,
        vintage=payload.vintage,
    )


@router.get("/summary", response_model=EmploymentSummary)
def get_employment_summary(
    db: Session = Depends(get_session),
    state_fips: str | None = Query(default=None),
    geo_type: str | None = Query(default=None),
) -> EmploymentSummary:
    resolved = None
    if state_fips:
        try:
            resolved = resolve_state_fips(db, state_fips)
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
    summary = employment_summary(db, state_fips=resolved, geo_type=geo_type)
    return EmploymentSummary(**summary)


@router.get(
    "/centroids",
    response_model=list[EmploymentCentroid],
    summary="Block-group centroids + jobs counts (used as r5 destinations)",
)
def get_employment_centroids(
    db: Session = Depends(get_session),
    state_fips: str = Query(..., min_length=2, max_length=2),
    geo_type: str = Query(default="block group"),
    vintage: int | None = Query(default=None, ge=2010, le=2030),
    limit: int = Query(default=10_000, ge=1, le=200_000),
) -> list[EmploymentCentroid]:
    try:
        resolved = resolve_state_fips(db, state_fips)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    if resolved is None:
        raise HTTPException(status_code=400, detail="state_fips is required")
    rows = list_employment_centroids(
        db,
        state_fips=resolved,
        geo_type=geo_type,
        vintage=vintage,
        limit=limit,
    )
    return [EmploymentCentroid(**r) for r in rows]
