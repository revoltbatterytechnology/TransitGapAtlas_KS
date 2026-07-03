from __future__ import annotations

import logging
import uuid
from pathlib import Path
from typing import Literal

from fastapi import APIRouter, BackgroundTasks, Depends, HTTPException, Query, status
from pydantic import BaseModel, Field
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.config import get_settings
from app.constants.us_states import DEFAULT_STATE_FIPS
from app.db import get_session, models

from app.schemas.census import CensusDbInfo, CountyDemographics, GeographyDemographics
from app.schemas.common import FeatureCollection
from app.services.census_context import get_census_db_info
from app.services.census_ingest import (
    census_ingest_log_path,
    get_county_demographics,
    get_geography_demographics,
    ingest_state,
    purge_census_data,
)
from app.services.job_runner import JobContext, create_job, run_job
from app.services.census_derive import derive_census_indicators_for_state
from app.services.state_scope import (
    async_job_state_filter,
    default_state_fips,
    require_state_fips,
    resolve_state_fips,
)

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/census", tags=["census"])


@router.get("", response_model=CensusDbInfo)
def get_census_info(
    vintage: int | None = Query(
        default=None,
        ge=2010,
        le=2030,
        description="ACS vintage for the tract summary block; defaults to CENSUS_ACS_VINTAGE.",
    ),
    state_fips: str = Query(..., min_length=2, max_length=2),
    db: Session = Depends(get_session),
) -> CensusDbInfo:
    try:
        resolved = require_state_fips(db, state_fips)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    payload = get_census_db_info(db, vintage=vintage, state_fips=resolved)
    return CensusDbInfo(**payload)


@router.get("/counties/{county_fips}", response_model=CountyDemographics)
def get_county_demographics_endpoint(
    county_fips: str,
    vintage: int | None = Query(default=None, ge=2010, le=2030),
    db: Session = Depends(get_session),
) -> CountyDemographics:
    """Return ACS county-level demographics (direct estimates, not tract rollups)."""
    settings = get_settings()
    resolved_vintage = vintage if vintage is not None else settings.census_acs_vintage
    row = get_county_demographics(
        db, county_fips=county_fips, vintage=resolved_vintage
    )
    if row is None:
        raise HTTPException(
            status_code=404,
            detail=(
                f"No county demographics for FIPS {county_fips.zfill(5)} "
                f"at vintage {resolved_vintage}. Run census ingest first."
            ),
        )
    return CountyDemographics(
        county_fips=row["geoid"],
        name=row.get("name"),
        state_fips=row.get("state_fips"),
        vintage=resolved_vintage,
        population=row.get("population"),
        households_total=row.get("households_total"),
        median_household_income=row.get("median_household_income"),
        pct_age_under_18=row.get("pct_age_under_18"),
        pct_age_18_64=row.get("pct_age_18_64"),
        pct_age_65_plus=row.get("pct_age_65_plus"),
        pct_below_poverty=row.get("pct_below_poverty"),
        pct_no_vehicle=row.get("pct_no_vehicle"),
        mobility_need_score=row.get("mobility_need_score"),
        health_burden_score=row.get("health_burden_score"),
    )


@router.get("/geographies/{geoid}", response_model=GeographyDemographics)
def get_geography_demographics_endpoint(
    geoid: str,
    vintage: int | None = Query(default=None, ge=2010, le=2030),
    geo_type: Literal["tract", "block group"] = Query(
        default="tract",
        description="Census geography level (tract or block group).",
    ),
    state_fips: str = Query(..., min_length=2, max_length=2),
    db: Session = Depends(get_session),
) -> GeographyDemographics:
    settings = get_settings()
    try:
        resolved = require_state_fips(db, state_fips)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    resolved_vintage = vintage if vintage is not None else settings.census_acs_vintage
    row = get_geography_demographics(
        db, geoid=geoid, vintage=resolved_vintage, geo_type=geo_type
    )
    if row is None or row.get("state_fips") != resolved:
        raise HTTPException(
            status_code=404,
            detail=(
                f"No {geo_type} demographics for GEOID {geoid} "
                f"at vintage {resolved_vintage}. Run census ingest first."
            ),
        )
    return GeographyDemographics(
        geoid=row["geoid"],
        geo_type=row["geo_type"],
        name=row.get("name"),
        state_fips=row.get("state_fips"),
        vintage=resolved_vintage,
        source=row.get("source") or "acs5",
        population=row.get("population"),
        median_household_income=row.get("median_household_income"),
        pct_age_under_18=row.get("pct_age_under_18"),
        pct_age_18_64=row.get("pct_age_18_64"),
        pct_age_65_plus=row.get("pct_age_65_plus"),
        pct_no_vehicle=row.get("pct_no_vehicle"),
        pct_below_poverty=row.get("pct_below_poverty"),
        mobility_need_score=row.get("mobility_need_score"),
        underserved_flag=row.get("underserved_flag"),
        raw=row.get("raw") or {},
    )


class CensusIngestRequest(BaseModel):
    state_fips: str | None = Field(
        default=None,
        description="State FIPS (e.g. '20') or USPS code ('KS'). Defaults to the seeded default state.",
    )
    vintage: int | None = Field(
        default=None,
        ge=2010,
        le=2030,
        description="ACS vintage year (defaults to CENSUS_ACS_VINTAGE).",
    )
    overwrite: bool = Field(
        default=True,
        description="Upsert existing geographies/indicators (true) or skip them (false).",
    )
    include_geometry: bool = Field(
        default=True,
        description="Write polygon geometry. Set false for indicator-only refresh.",
    )
    dry_run: bool = Field(
        default=False,
        description="Count geographies/ACS hits without writing.",
    )


class CensusIngestAccepted(BaseModel):
    job_id: uuid.UUID
    status: str = Field(default="queued")
    state_fips: str
    vintage: int


@router.post(
    "/ingest",
    response_model=CensusIngestAccepted,
    status_code=status.HTTP_202_ACCEPTED,
    summary="Queue Census ACS5 + TIGER ingest for county, tract, and block group",
)
def trigger_census_ingest(
    payload: CensusIngestRequest,
    background_tasks: BackgroundTasks,
    db: Session = Depends(get_session),
) -> CensusIngestAccepted:
    settings = get_settings()
    try:
        state_fips = resolve_state_fips(db, payload.state_fips) or default_state_fips(db)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    vintage = payload.vintage or settings.census_acs_vintage

    params: dict = {
        "state_fips": state_fips,
        "vintage": vintage,
        "overwrite": payload.overwrite,
        "include_geometry": payload.include_geometry,
        "dry_run": payload.dry_run,
    }
    job_id = create_job(
        kind="census_ingest",
        params=params,
        scope={"state_fips": state_fips},
        max_attempts=1,
    )

    background_tasks.add_task(_run_census_ingest_job, job_id)
    return CensusIngestAccepted(
        job_id=job_id, state_fips=state_fips, vintage=vintage
    )


@router.get("/ingest/runs", summary="List census ingest jobs")
def list_census_ingest_runs(
    db: Session = Depends(get_session),
    state_fips: str | None = Query(default=None),
    status_filter: str | None = Query(default=None, alias="status"),
    limit: int = Query(default=50, ge=1, le=200),
    offset: int = Query(default=0, ge=0),
) -> list[dict]:
    stmt = (
        select(models.AsyncJob)
        .where(models.AsyncJob.kind == "census_ingest")
        .order_by(models.AsyncJob.created_at.desc())
        .offset(offset)
        .limit(limit)
    )
    if state_fips:
        try:
            resolved = resolve_state_fips(db, state_fips)
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        if resolved is not None:
            stmt = stmt.where(async_job_state_filter(resolved))
    if status_filter:
        stmt = stmt.where(models.AsyncJob.status == status_filter)
    rows = db.scalars(stmt).all()
    return [_serialize_job(r) for r in rows]


@router.get("/ingest/runs/{job_id}", summary="Get one census ingest job")
def get_census_ingest_run(job_id: uuid.UUID, db: Session = Depends(get_session)) -> dict:
    job = db.get(models.AsyncJob, job_id)
    if job is None or job.kind != "census_ingest":
        raise HTTPException(status_code=404, detail="census ingest job not found")
    return _serialize_job(job)


class CensusIngestJobDeleteResult(BaseModel):
    job_id: uuid.UUID
    data_purged: bool = False
    purged_vintage: int | None = None
    indicators_deleted: int = 0
    geographies_deleted: int = 0
    health_reanchored: int = 0


@router.delete(
    "/ingest/runs/{job_id}",
    response_model=CensusIngestJobDeleteResult,
    summary="Delete a census ingest job record, optionally removing that year's census data.",
)
def delete_census_ingest_run(
    job_id: uuid.UUID,
    purge_data: bool = Query(
        default=False,
        description=(
            "Also delete the loaded census demographics for this job's state + "
            "vintage. Only applied when this is the most recent census ingest job "
            "for that state and vintage, to avoid removing data a newer run still backs."
        ),
    ),
    db: Session = Depends(get_session),
) -> CensusIngestJobDeleteResult:
    job = db.get(models.AsyncJob, job_id)
    if job is None or job.kind != "census_ingest":
        raise HTTPException(status_code=404, detail="census ingest job not found")
    if job.status in ("running", "queued"):
        raise HTTPException(status_code=409, detail="job is still active")

    params = job.params or {}
    state_fips = str(params.get("state_fips") or "").zfill(2) if params.get("state_fips") else None
    vintage = params.get("vintage")

    data_purged = False
    purge_stats = {
        "indicators_deleted": 0,
        "geographies_deleted": 0,
        "health_reanchored": 0,
    }
    if purge_data:
        if not state_fips or vintage is None:
            raise HTTPException(
                status_code=400,
                detail="Cannot purge data: job is missing state_fips or vintage.",
            )
        vintage = int(vintage)
        newer_exists = db.scalar(
            select(models.AsyncJob.id)
            .where(
                models.AsyncJob.kind == "census_ingest",
                models.AsyncJob.id != job_id,
                models.AsyncJob.created_at > job.created_at,
                models.AsyncJob.params["state_fips"].astext == state_fips,
                models.AsyncJob.params["vintage"].astext == str(vintage),
            )
            .limit(1)
        )
        if newer_exists is not None:
            raise HTTPException(
                status_code=409,
                detail=(
                    "A newer census ingest job exists for this state and vintage; "
                    "delete it first to purge the data for this year."
                ),
            )
        purge_stats = purge_census_data(db, state_fips=state_fips, vintage=vintage)
        data_purged = True

    settings = get_settings()
    log_path = Path(settings.data_dir).resolve() / "logs" / f"job_{job_id}.ndjson"
    if log_path.exists():
        try:
            log_path.unlink()
        except OSError:
            pass

    db.delete(job)
    db.commit()
    return CensusIngestJobDeleteResult(
        job_id=job_id,
        data_purged=data_purged,
        purged_vintage=int(vintage) if data_purged else None,
        indicators_deleted=purge_stats["indicators_deleted"],
        geographies_deleted=purge_stats["geographies_deleted"],
        health_reanchored=purge_stats.get("health_reanchored", 0),
    )


def _serialize_job(job: models.AsyncJob) -> dict:
    return {
        "id": str(job.id),
        "kind": job.kind,
        "status": job.status,
        "params": job.params,
        "scope": job.scope,
        "progress": job.progress,
        "result": job.result,
        "error_log": job.error_log,
        "attempts": job.attempts,
        "started_at": job.started_at.isoformat() if job.started_at else None,
        "finished_at": job.finished_at.isoformat() if job.finished_at else None,
        "created_at": job.created_at.isoformat(),
    }


def _run_census_ingest_job(job_id: uuid.UUID) -> None:
    def _do(ctx: JobContext) -> dict:
        params = ctx.params
        state_fips = str(params.get("state_fips") or DEFAULT_STATE_FIPS)
        vintage = int(params.get("vintage") or get_settings().census_acs_vintage)
        ctx.progress(stage="fetch_acs", message=f"loading state_fips={state_fips} vintage={vintage}")

        def _on_progress(total: int, loaded: int) -> None:
            ctx.progress(
                stage="upsert_geographies",
                message=f"{loaded}/{total} tracts upserted",
            )

        stats = ingest_state(
            state_fips=state_fips,
            vintage=vintage,
            overwrite=bool(params.get("overwrite", True)),
            include_geometry=bool(params.get("include_geometry", True)),
            dry_run=bool(params.get("dry_run", False)),
            on_progress=_on_progress,
        )
        return {
            "state_fips": stats.state_fips,
            "vintage": stats.vintage,
            "tracts_total": stats.tracts_total,
            "tracts_loaded": stats.tracts_loaded,
            "tracts_skipped": stats.tracts_skipped,
            "indicators_loaded": stats.indicators_loaded,
            "counties_total": stats.counties.total,
            "counties_indicators": stats.counties.indicators_loaded,
            "block_groups_total": stats.block_groups.total,
            "block_groups_indicators": stats.block_groups.indicators_loaded,
            "completeness_warnings": stats.completeness_warnings,
            "sample_log_path": str(census_ingest_log_path()),
            "dry_run": stats.dry_run,
        }

    run_job(job_id, _do)


class CensusDeriveResult(BaseModel):
    state_fips: str
    vintage: int | None = None
    updated: int


@router.post("/derive", response_model=CensusDeriveResult)
def trigger_census_derive(
    db: Session = Depends(get_session),
    state_fips: str = Query(..., min_length=2, max_length=2),
    vintage: int | None = Query(default=None, ge=2010, le=2030),
) -> CensusDeriveResult:
    try:
        resolved = require_state_fips(db, state_fips)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    updated = derive_census_indicators_for_state(
        db, state_fips=resolved, vintage=vintage
    )
    return CensusDeriveResult(state_fips=resolved, vintage=vintage, updated=updated)


@router.get("/choropleth", response_model=FeatureCollection)
def get_census_choropleth(
    db: Session = Depends(get_session),
    state_fips: str = Query(..., min_length=2, max_length=2),
    metric: str = Query(default="population_density"),
    vintage: int | None = Query(default=None, ge=2010, le=2030),
    geo_type: Literal["tract", "county"] = Query(default="tract"),
) -> FeatureCollection:
    from sqlalchemy import text

    settings = get_settings()
    try:
        resolved = require_state_fips(db, state_fips)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    resolved_vintage = vintage or settings.census_acs_vintage
    value_col = {
        "population_density": "ci.population_density_per_km2",
        "population": "ci.population_count",
        "mobility_need": "ci.mobility_need_score",
    }.get(metric, "ci.population_density_per_km2")
    if geo_type == "county":
        rows = db.execute(
            text(
                f"""
                SELECT cg.geoid,
                       cg.name,
                       {value_col} AS metric_value,
                       ST_AsGeoJSON(cg.geom)::json AS geometry
                  FROM census_geographies cg
                  JOIN census_indicators ci
                    ON ci.census_geography_id = cg.id
                   AND ci.vintage = :vintage
                 WHERE cg.state_fips = :state_fips
                   AND cg.geo_type = 'county'
                   AND cg.vintage = :vintage
                   AND cg.geom IS NOT NULL
                """
            ),
            {"state_fips": resolved, "vintage": resolved_vintage},
        ).mappings().all()
        features = [
            {
                "type": "Feature",
                "geometry": r["geometry"],
                "properties": {
                    "geoid": r["geoid"],
                    "county_fips": r["geoid"],
                    "name": r.get("name"),
                    "metric_value": r["metric_value"],
                },
            }
            for r in rows
            if r.get("geometry")
        ]
        return FeatureCollection(type="FeatureCollection", features=features)

    rows = db.execute(
        text(
            f"""
            SELECT cg.geoid,
                   {value_col} AS metric_value,
                   ST_AsGeoJSON(cg.geom)::json AS geometry
              FROM census_geographies cg
              JOIN census_indicators ci ON ci.census_geography_id = cg.id AND ci.vintage = :vintage
             WHERE cg.state_fips = :state_fips AND cg.geo_type = 'tract' AND cg.geom IS NOT NULL
            """
        ),
        {"state_fips": resolved, "vintage": resolved_vintage},
    ).mappings().all()
    features = [
        {
            "type": "Feature",
            "geometry": r["geometry"],
            "properties": {"geoid": r["geoid"], "metric_value": r["metric_value"]},
        }
        for r in rows
        if r.get("geometry")
    ]
    return FeatureCollection(type="FeatureCollection", features=features)
