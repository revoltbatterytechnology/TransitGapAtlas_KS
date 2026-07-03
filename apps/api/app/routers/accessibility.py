"""Accessibility runs (r5py-backed): jobs/POI reachability within a cutoff."""

from __future__ import annotations

import json
import logging
import threading
import uuid
from datetime import datetime
from typing import Any

from fastapi import APIRouter, Depends, HTTPException, Query, status
from pydantic import BaseModel, Field
from sqlalchemy import select, text
from sqlalchemy.orm import Session

from app.db import get_session
from app.db import models
from app.schemas.common import FeatureCollection
from app.services.accessibility_engine import (
    AccessibilityConfig,
    create_accessibility_run,
    delete_accessibility_run_data,
    run_accessibility_pipeline,
)
from app.services.job_runner import create_job, run_job, unlink_async_job_log
from app.services.state_scope import resolve_state_fips
from app.services.tenant_context import get_organization_id

router = APIRouter(prefix="/accessibility", tags=["accessibility"])

logger = logging.getLogger(__name__)


class AccessibilityRunCreate(BaseModel):
    state_fips: str = Field(..., min_length=2, max_length=2)
    cutoff_min: int = Field(default=30, ge=5, le=180)
    origin_geo_type: str = Field(default="tract", description="'tract' or 'block group'")
    destination_geo_type: str = Field(default="block group")
    employment_vintage: int | None = Field(default=None, ge=2010, le=2030)
    ensure_employment: bool = Field(
        default=True,
        description=(
            "When true and no LEHD jobs are loaded for the state, the pipeline "
            "ingests employment data before running the r5 matrix."
        ),
    )
    departure: datetime | None = None
    modes: list[str] | None = None
    include_pois: bool = True
    max_origins: int = Field(default=1500, ge=10, le=10_000)
    max_destinations: int = Field(default=5000, ge=10, le=50_000)
    isochrone_top_n: int = Field(default=15, ge=0, le=500)
    isochrone_cutoffs_min: list[int] | None = None


class AccessibilityRunRead(BaseModel):
    id: uuid.UUID
    status: str
    state_fips: str | None
    async_job_id: uuid.UUID | None
    params: dict[str, Any]
    summary: dict[str, Any]
    error_log: str | None
    started_at: datetime | None
    finished_at: datetime | None
    created_at: datetime
    findings: list[dict[str, Any]] | None = None


class AccessibilityRunAccepted(BaseModel):
    run_id: uuid.UUID
    job_id: uuid.UUID
    status: str


class AccessibilityRunDeleteResult(BaseModel):
    job_id: uuid.UUID | None = None
    run_id: uuid.UUID | None = None
    findings_deleted: int
    isochrones_deleted: int
    tract_metrics_deleted: int
    runs_deleted: int


@router.post(
    "/runs",
    response_model=AccessibilityRunAccepted,
    status_code=status.HTTP_202_ACCEPTED,
    summary="Queue a schedule-aware accessibility run (matrix + cutoff threshold)",
)
def queue_accessibility_run(
    payload: AccessibilityRunCreate,
    db: Session = Depends(get_session),
    organization_id: uuid.UUID | None = Depends(get_organization_id),
) -> AccessibilityRunAccepted:
    try:
        resolved = resolve_state_fips(db, payload.state_fips)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    if resolved is None:
        raise HTTPException(status_code=400, detail="state_fips is required")
    if payload.origin_geo_type not in ("tract", "block group"):
        raise HTTPException(
            status_code=400,
            detail="origin_geo_type must be 'tract' or 'block group'",
        )

    config = AccessibilityConfig(
        state_fips=resolved,
        cutoff_min=payload.cutoff_min,
        origin_geo_type=payload.origin_geo_type,
        destination_geo_type=payload.destination_geo_type,
        employment_vintage=payload.employment_vintage,
        ensure_employment=payload.ensure_employment,
        departure=payload.departure,
        modes=payload.modes or [],
        include_pois=payload.include_pois,
        max_origins=payload.max_origins,
        max_destinations=payload.max_destinations,
        isochrone_top_n=payload.isochrone_top_n,
        isochrone_cutoffs_min=payload.isochrone_cutoffs_min,
    )
    run_id = create_accessibility_run(db, config=config)
    run_row = db.get(models.AccessibilityRun, run_id)
    if run_row is not None:
        run_row.organization_id = organization_id
        db.commit()

    job_id = create_job(
        kind="accessibility_run",
        params={"accessibility_run_id": str(run_id), "state_fips": resolved},
        scope={"state_fips": resolved},
        organization_id=organization_id,
        max_attempts=1,
    )
    run_row = db.get(models.AccessibilityRun, run_id)
    if run_row is not None:
        run_row.async_job_id = job_id
        db.commit()

    def _do(ctx) -> dict:
        ctx.progress(stage="accessibility", message="running r5 accessibility pipeline")
        return run_accessibility_pipeline(
            accessibility_run_id=uuid.UUID(ctx.params["accessibility_run_id"]),
            run_log=ctx.log,
        )

    def _runner() -> None:
        try:
            run_job(job_id, _do)
        except Exception:  # noqa: BLE001
            logger.exception("accessibility_run job failed (%s)", job_id)

    threading.Thread(target=_runner, name=f"accessibility-{job_id}", daemon=True).start()
    return AccessibilityRunAccepted(run_id=run_id, job_id=job_id, status="queued")


@router.get("/runs", response_model=list[AccessibilityRunRead])
def list_accessibility_runs(
    db: Session = Depends(get_session),
    organization_id: uuid.UUID | None = Depends(get_organization_id),
    state_fips: str | None = Query(default=None),
    status_filter: str | None = Query(default=None, alias="status"),
    limit: int = Query(default=25, ge=1, le=200),
) -> list[AccessibilityRunRead]:
    stmt = (
        select(models.AccessibilityRun)
        .order_by(models.AccessibilityRun.created_at.desc())
        .limit(limit)
    )
    if organization_id is not None:
        stmt = stmt.where(
            (models.AccessibilityRun.organization_id.is_(None))
            | (models.AccessibilityRun.organization_id == organization_id)
        )
    if state_fips:
        try:
            resolved = resolve_state_fips(db, state_fips)
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        if resolved is not None:
            stmt = stmt.where(models.AccessibilityRun.state_fips == resolved)
    if status_filter:
        stmt = stmt.where(models.AccessibilityRun.status == status_filter)
    rows = list(db.scalars(stmt).all())
    return [_run_to_model(r) for r in rows]


@router.get("/runs/{run_id}", response_model=AccessibilityRunRead)
def get_accessibility_run(
    run_id: uuid.UUID,
    db: Session = Depends(get_session),
    include_findings: bool = Query(default=False),
    county_fips: str | None = Query(default=None),
    findings_limit: int = Query(default=5000, ge=1, le=20_000),
) -> AccessibilityRunRead:
    run = db.get(models.AccessibilityRun, run_id)
    if run is None:
        raise HTTPException(status_code=404, detail="accessibility run not found")
    findings: list[dict[str, Any]] | None = None
    if include_findings:
        clauses = ["accessibility_run_id = :run_id"]
        params: dict[str, Any] = {"run_id": run_id, "limit": findings_limit}
        if county_fips:
            clauses.append("county_fips = :county_fips")
            params["county_fips"] = county_fips
        rows = db.execute(
            text(
                f"""
                SELECT geoid, geo_type, state_fips, county_fips, population,
                       jobs_total_region, jobs_reachable, jobs_reachable_share,
                       connectivity_score, median_travel_time_min, min_travel_time_min,
                       poi_reachable_by_category, origin_lon, origin_lat
                  FROM accessibility_findings
                 WHERE {' AND '.join(clauses)}
                 ORDER BY connectivity_score DESC NULLS LAST
                 LIMIT :limit
                """
            ),
            params,
        ).all()
        findings = [
            {
                "geoid": str(r.geoid),
                "geo_type": str(r.geo_type),
                "state_fips": r.state_fips,
                "county_fips": r.county_fips,
                "population": r.population,
                "jobs_total_region": r.jobs_total_region,
                "jobs_reachable": r.jobs_reachable,
                "jobs_reachable_share": r.jobs_reachable_share,
                "connectivity_score": r.connectivity_score,
                "median_travel_time_min": r.median_travel_time_min,
                "min_travel_time_min": r.min_travel_time_min,
                "poi_reachable_by_category": r.poi_reachable_by_category or {},
                "origin_lon": r.origin_lon,
                "origin_lat": r.origin_lat,
            }
            for r in rows
        ]
    return _run_to_model(run, findings=findings)


@router.get(
    "/runs/{run_id}/geojson",
    response_model=FeatureCollection,
    summary="Cached accessibility outputs as GeoJSON (findings choropleth; isochrones layer deprecated)",
)
def get_accessibility_geojson(
    run_id: uuid.UUID,
    db: Session = Depends(get_session),
    layer: str = Query(
        default="findings",
        pattern="^(findings|isochrones)$",
        description="Layer to return: 'findings' (choropleth). 'isochrones' is deprecated (empty).",
    ),
    metric: str = Query(
        default="connectivity_score",
        description="Metric carried in feature properties for findings layer.",
    ),
    county_fips: str | None = Query(default=None),
    cutoff_min: int | None = Query(default=None),
    origin_id: str | None = Query(default=None),
    limit: int = Query(default=10_000, ge=1, le=20_000),
) -> FeatureCollection:
    if layer == "findings":
        return _findings_geojson(
            db,
            run_id=run_id,
            metric=metric,
            county_fips=county_fips,
            limit=limit,
        )
    return _isochrones_geojson(
        db,
        run_id=run_id,
        cutoff_min=cutoff_min,
        origin_id=origin_id,
        limit=limit,
    )


@router.delete(
    "/runs/{run_id}",
    response_model=AccessibilityRunDeleteResult,
    summary="Delete an accessibility run, its findings, isochrones, and linked job.",
)
def delete_accessibility_run(
    run_id: uuid.UUID, db: Session = Depends(get_session)
) -> AccessibilityRunDeleteResult:
    run = db.get(models.AccessibilityRun, run_id)
    if run is None:
        raise HTTPException(status_code=404, detail="accessibility run not found")

    job_id = run.async_job_id
    counts = delete_accessibility_run_data(db, run_id=run_id, status=run.status)
    if job_id is not None:
        job = db.get(models.AsyncJob, job_id)
        if job is not None:
            unlink_async_job_log(job_id)
            db.delete(job)
    db.commit()
    return AccessibilityRunDeleteResult(
        job_id=job_id,
        run_id=run_id,
        **counts,
    )


@router.delete(
    "/ingest/jobs/{job_id}",
    response_model=AccessibilityRunDeleteResult,
    summary="Delete an accessibility job, its run outputs, and related tract metrics.",
)
def delete_accessibility_ingest_job(
    job_id: uuid.UUID,
    db: Session = Depends(get_session),
) -> AccessibilityRunDeleteResult:
    job = db.get(models.AsyncJob, job_id)
    if job is None:
        raise HTTPException(status_code=404, detail="accessibility job not found")
    run_id_raw = (job.params or {}).get("accessibility_run_id")
    run_id = uuid.UUID(str(run_id_raw)) if run_id_raw else None
    try:
        counts = delete_accessibility_run_data(
            db,
            job_id=job_id,
            run_id=run_id,
            kind=job.kind,
            status=job.status,
            params=dict(job.params or {}),
        )
    except ValueError as exc:
        msg = str(exc)
        if msg == "not an accessibility run job":
            raise HTTPException(status_code=400, detail=msg) from exc
        raise HTTPException(status_code=400, detail=msg) from exc

    unlink_async_job_log(job_id)
    db.delete(job)
    db.commit()
    return AccessibilityRunDeleteResult(
        job_id=job_id,
        run_id=run_id,
        **counts,
    )


def _findings_geojson(
    db: Session,
    *,
    run_id: uuid.UUID,
    metric: str,
    county_fips: str | None,
    limit: int,
) -> FeatureCollection:
    clauses = ["af.accessibility_run_id = :run_id"]
    params: dict[str, Any] = {"run_id": run_id, "limit": limit}
    if county_fips:
        clauses.append("af.county_fips = :county_fips")
        params["county_fips"] = county_fips

    where = " AND ".join(clauses)

    # Try with split travel time columns (added in migration 0017). Fall back to
    # NULL literals so the rest of the code path is identical for older runs.
    try:
        with db.begin_nested():
            rows = db.execute(
                text(
                    f"""
                    SELECT af.geoid, af.geo_type, af.county_fips, af.state_fips,
                           af.population, af.jobs_reachable, af.jobs_reachable_share,
                           af.connectivity_score, af.median_travel_time_min,
                           af.min_travel_time_min,
                           af.transit_travel_time_min, af.walking_travel_time_min,
                           af.poi_reachable_by_category,
                           (af.metrics->>'has_transit_service')::boolean AS has_transit_service,
                           (af.metrics->>'transit_connectivity_score')::float
                               AS transit_connectivity_score,
                           ST_AsGeoJSON(cg.geom) AS geom
                      FROM accessibility_findings af
                      LEFT JOIN census_geographies cg
                        ON cg.geoid = af.geoid AND cg.geo_type = af.geo_type
                     WHERE {where}
                     ORDER BY af.connectivity_score DESC NULLS LAST
                     LIMIT :limit
                    """
                ),
                params,
            ).all()
    except Exception:
        rows = db.execute(
            text(
                f"""
                SELECT af.geoid, af.geo_type, af.county_fips, af.state_fips,
                       af.population, af.jobs_reachable, af.jobs_reachable_share,
                       af.connectivity_score, af.median_travel_time_min,
                       af.min_travel_time_min,
                       NULL::float AS transit_travel_time_min,
                       NULL::float AS walking_travel_time_min,
                       af.poi_reachable_by_category,
                       (af.metrics->>'has_transit_service')::boolean AS has_transit_service,
                       (af.metrics->>'transit_connectivity_score')::float
                           AS transit_connectivity_score,
                       ST_AsGeoJSON(cg.geom) AS geom
                  FROM accessibility_findings af
                  LEFT JOIN census_geographies cg
                    ON cg.geoid = af.geoid AND cg.geo_type = af.geo_type
                 WHERE {where}
                 ORDER BY af.connectivity_score DESC NULLS LAST
                 LIMIT :limit
                """
            ),
            params,
        ).all()

    features: list[dict[str, Any]] = []
    for r in rows:
        if not r.geom:
            continue
        try:
            geom = json.loads(r.geom)
        except (TypeError, json.JSONDecodeError):
            continue
        props = {
            "geoid": r.geoid,
            "geo_type": r.geo_type,
            "state_fips": r.state_fips,
            "county_fips": r.county_fips,
            "population": r.population,
            "jobs_reachable": r.jobs_reachable,
            "jobs_reachable_share": r.jobs_reachable_share,
            "connectivity_score": r.connectivity_score,
            "median_travel_time_min": r.median_travel_time_min,
            "min_travel_time_min": r.min_travel_time_min,
            "transit_travel_time_min": r.transit_travel_time_min,
            "walking_travel_time_min": r.walking_travel_time_min,
            "poi_reachable_by_category": r.poi_reachable_by_category or {},
            "has_transit_service": r.has_transit_service,
            "transit_connectivity_score": r.transit_connectivity_score,
            "metric": metric,
        }
        features.append({"type": "Feature", "geometry": geom, "properties": props})
    return FeatureCollection(features=features)


def _isochrones_geojson(
    db: Session,
    *,
    run_id: uuid.UUID,
    cutoff_min: int | None,
    origin_id: str | None,
    limit: int,
) -> FeatureCollection:
    clauses = ["accessibility_run_id = :run_id"]
    params: dict[str, Any] = {"run_id": run_id, "limit": limit}
    if cutoff_min is not None:
        clauses.append("cutoff_min = :cutoff_min")
        params["cutoff_min"] = cutoff_min
    if origin_id is not None:
        clauses.append("origin_id = :origin_id")
        params["origin_id"] = origin_id
    rows = db.execute(
        text(
            f"""
            SELECT origin_id, origin_label, origin_lon, origin_lat,
                   cutoff_min, ST_AsGeoJSON(geom) AS geom
              FROM isochrone_layers
             WHERE {' AND '.join(clauses)}
             ORDER BY cutoff_min ASC
             LIMIT :limit
            """
        ),
        params,
    ).all()
    features: list[dict[str, Any]] = []
    for r in rows:
        if not r.geom:
            continue
        try:
            geom = json.loads(r.geom)
        except (TypeError, json.JSONDecodeError):
            continue
        features.append(
            {
                "type": "Feature",
                "geometry": geom,
                "properties": {
                    "origin_id": r.origin_id,
                    "origin_label": r.origin_label,
                    "origin_lon": r.origin_lon,
                    "origin_lat": r.origin_lat,
                    "cutoff_min": int(r.cutoff_min),
                },
            }
        )
    return FeatureCollection(features=features)


def _run_to_model(
    run: models.AccessibilityRun,
    *,
    findings: list[dict[str, Any]] | None = None,
) -> AccessibilityRunRead:
    return AccessibilityRunRead(
        id=run.id,
        status=run.status,
        state_fips=run.state_fips,
        async_job_id=run.async_job_id,
        params=run.params or {},
        summary=run.summary or {},
        error_log=run.error_log,
        started_at=run.started_at,
        finished_at=run.finished_at,
        created_at=run.created_at,
        findings=findings,
    )
