"""Destination + critical-infrastructure ingest and read endpoints.

These power the secondary "service corridor coverage" planning KPI. The
official OSM travel-time connectivity KPI is unaffected.
"""

from __future__ import annotations

import logging
import uuid

from typing import Literal

from fastapi import APIRouter, BackgroundTasks, Depends, HTTPException, Query, Response, status
from pydantic import BaseModel, Field
from sqlalchemy import text
from sqlalchemy.orm import Session

from app.db import get_session, models
from app.services.corridor_coverage import (
    DEFAULT_BUFFER_M,
    compute_critical_coverage_in_scope,
)
from app.services.destinations_ingest import (
    delete_ingest_job_data,
    delete_pois_by_type,
    ingest_destinations,
)
from app.services.job_runner import unlink_async_job_log
from app.services.job_runner import JobContext, create_job, run_job
from app.schemas.settings import GapAnalysisScope
from app.services.app_settings import get_gap_scope
from app.services.state_scope import (
    default_state_fips,
    latest_feed_import_ids_for_state,
    resolve_state_fips,
)

IngestSource = Literal[
    "cms_hospitals",
    "osm_universities",
    "osm_planning",
    "osm_emergency",
    "osm_health_social",
]

PoiLayer = Literal["destinations", "critical_infrastructure"]

PoiType = Literal[
    "university",
    "university_building",
    "government",
    "city",
    "grocery",
    "health_social",
    "hospital",
    "police",
    "fire_station",
    "ambulance_station",
]

logger = logging.getLogger(__name__)

router = APIRouter(tags=["destinations"])


class DestinationIngestRequest(BaseModel):
    state_fips: str | None = Field(default=None)
    population_min: int = Field(default=5_000, ge=0)
    source: IngestSource | None = Field(
        default=None,
        description="Run one ingest step. When set, enable_* flags are ignored.",
    )
    enable_cms: bool = Field(default=True)
    enable_hifld: bool = Field(default=True)
    enable_osm: bool = Field(default=True)


class DestinationIngestAccepted(BaseModel):
    job_id: uuid.UUID
    status: str = "queued"
    state_fips: str


@router.post(
    "/destinations/ingest",
    response_model=DestinationIngestAccepted,
    status_code=status.HTTP_202_ACCEPTED,
    summary="Queue a destinations + critical-infrastructure ingest job",
)
def trigger_destinations_ingest(
    payload: DestinationIngestRequest,
    background_tasks: BackgroundTasks,
    db: Session = Depends(get_session),
) -> DestinationIngestAccepted:
    try:
        state_fips = resolve_state_fips(db, payload.state_fips) or default_state_fips(db)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc

    enable_emergency = True
    enable_health_social = True
    if payload.source == "cms_hospitals":
        enable_cms, enable_hifld, enable_osm = True, False, False
        enable_emergency = enable_health_social = False
    elif payload.source == "osm_universities":
        enable_cms, enable_hifld, enable_osm = False, True, False
        enable_emergency = enable_health_social = False
    elif payload.source == "osm_planning":
        enable_cms, enable_hifld, enable_osm = False, False, True
        enable_emergency = enable_health_social = False
    elif payload.source == "osm_emergency":
        enable_cms, enable_hifld, enable_osm = False, False, False
        enable_emergency, enable_health_social = True, False
    elif payload.source == "osm_health_social":
        enable_cms, enable_hifld, enable_osm = False, False, False
        enable_emergency, enable_health_social = False, True
    else:
        enable_cms, enable_hifld, enable_osm = (
            payload.enable_cms,
            payload.enable_hifld,
            payload.enable_osm,
        )

    params = {
        "state_fips": state_fips,
        "population_min": payload.population_min,
        "source": payload.source,
        "enable_cms": enable_cms,
        "enable_hifld": enable_hifld,
        "enable_osm": enable_osm,
        "enable_emergency": enable_emergency,
        "enable_health_social": enable_health_social,
    }
    job_id = create_job(
        kind="destinations_ingest",
        params=params,
        scope={"state_fips": state_fips},
        max_attempts=1,
    )
    background_tasks.add_task(_run_destinations_ingest_job, job_id)
    return DestinationIngestAccepted(job_id=job_id, state_fips=state_fips)


def _run_destinations_ingest_job(job_id: uuid.UUID) -> None:
    def _do(ctx: JobContext) -> dict:
        params = ctx.params
        source = params.get("source") or "all"
        ctx.progress(
            stage="fetch",
            message=f"source={source} state_fips={params.get('state_fips')}",
        )
        stats = ingest_destinations(
            state_fips=str(params["state_fips"]),
            population_min=int(params.get("population_min") or 5_000),
            enable_cms=bool(params.get("enable_cms", True)),
            enable_hifld=bool(params.get("enable_hifld", True)),
            enable_osm=bool(params.get("enable_osm", True)),
            enable_emergency=bool(params.get("enable_emergency", True)),
            enable_health_social=bool(params.get("enable_health_social", True)),
            ingest_job_id=ctx.job_id,
        )
        for src in stats.sources:
            ctx.progress(
                stage="source",
                message=(
                    f"{src.label}: fetched={src.fetched} inserted={src.inserted} "
                    f"updated={src.updated} skipped={src.skipped}"
                    + (f" error={src.error}" if src.error else "")
                ),
            )
        return {
            "state_fips": stats.state_fips,
            "sources": [
                {
                    "label": src.label,
                    "target": src.target,
                    "fetched": src.fetched,
                    "inserted": src.inserted,
                    "updated": src.updated,
                    "skipped": src.skipped,
                    "by_type": dict(src.by_type),
                    "error": src.error,
                }
                for src in stats.sources
            ],
        }

    run_job(job_id, _do)


class IngestJobDeleteResult(BaseModel):
    job_id: uuid.UUID
    data_purged: bool
    destinations_deleted: int
    critical_deleted: int


@router.delete(
    "/destinations/ingest/jobs/{job_id}",
    response_model=IngestJobDeleteResult,
    summary="Delete an ingest job, optionally removing POIs it loaded or updated.",
)
def delete_destinations_ingest_job(
    job_id: uuid.UUID,
    purge_data: bool = Query(
        default=False,
        description=(
            "Also delete planning destinations and critical infrastructure points "
            "loaded or updated by this job."
        ),
    ),
    db: Session = Depends(get_session),
) -> IngestJobDeleteResult:
    job = db.get(models.AsyncJob, job_id)
    if job is None:
        raise HTTPException(status_code=404, detail="ingest job not found")
    try:
        counts = delete_ingest_job_data(
            db,
            job_id=job_id,
            kind=job.kind,
            status=job.status,
            params=dict(job.params or {}),
            result=dict(job.result or {}) if job.result else None,
            scope=dict(job.scope or {}),
            purge_data=purge_data,
        )
    except ValueError as exc:
        msg = str(exc)
        if msg == "job is still active":
            raise HTTPException(status_code=409, detail=msg) from exc
        if msg == "not a destinations ingest job":
            raise HTTPException(status_code=400, detail=msg) from exc
        raise HTTPException(status_code=400, detail=msg) from exc

    unlink_async_job_log(job_id)
    db.delete(job)
    db.commit()
    return IngestJobDeleteResult(
        job_id=job_id,
        data_purged=bool(counts["data_purged"]),
        destinations_deleted=int(counts["destinations_deleted"]),
        critical_deleted=int(counts["critical_deleted"]),
    )


def _bbox_clause(params: dict, bbox: str | None, alias: str = "d") -> str:
    if not bbox:
        return ""
    try:
        parts = [float(x) for x in bbox.split(",")]
        if len(parts) != 4:
            raise ValueError
    except ValueError as exc:
        raise HTTPException(status_code=400, detail="bbox must be 4 comma-separated floats") from exc
    params.update({"minx": parts[0], "miny": parts[1], "maxx": parts[2], "maxy": parts[3]})
    return f" AND {alias}.geom && ST_MakeEnvelope(:minx, :miny, :maxx, :maxy, 4326)"


@router.get(
    "/destinations/summary",
    summary="Counts of planning destinations by type for the active state.",
)
def destinations_summary(
    db: Session = Depends(get_session),
    state_fips: str | None = Query(default=None),
    county_fips: str | None = Query(
        default=None,
        description="Optional 5-digit county FIPS; counts only POIs in that county.",
    ),
) -> dict:
    try:
        resolved = resolve_state_fips(db, state_fips) or default_state_fips(db)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc

    by_type = _poi_counts_by_type(
        db, table="destinations", state_fips=resolved, county_fips=county_fips
    )
    return {
        "state_fips": resolved,
        "county_fips": county_fips.zfill(5) if county_fips else None,
        "total": sum(by_type.values()),
        "by_type": by_type,
    }


def _poi_counts_by_type(
    db: Session,
    *,
    table: str,
    state_fips: str,
    county_fips: str | None,
) -> dict[str, int]:
    """Count rows of ``table`` (``destinations`` or ``critical_infrastructure``)
    grouped by ``type``, optionally restricted to a single county.

    County membership is resolved spatially (tract intersection) so the count
    matches what the corridor/coverage layer attributes to each county.
    """
    params: dict[str, object] = {"state_fips": state_fips}
    county_clause = ""
    if county_fips:
        params["county_fips"] = county_fips.zfill(5)
        county_clause = (
            "AND EXISTS (SELECT 1 FROM census_geographies cg "
            "WHERE cg.geo_type = 'tract' AND cg.state_fips = :state_fips "
            "AND cg.geom IS NOT NULL AND LEFT(cg.geoid, 5) = :county_fips "
            "AND ST_Intersects(cg.geom, t.geom))"
        )
    rows = db.execute(
        text(
            f"""
            SELECT t.type AS type, COUNT(*) AS cnt
              FROM {table} t
             WHERE t.state_fips = :state_fips
               {county_clause}
             GROUP BY t.type
             ORDER BY t.type
            """
        ),
        params,
    ).mappings().all()
    return {str(r["type"]): int(r["cnt"]) for r in rows}


@router.get(
    "/destinations",
    summary="List planning destinations for the active state (table UI).",
)
def list_destinations(
    db: Session = Depends(get_session),
    state_fips: str | None = Query(default=None),
    type: str | None = Query(default=None),
    limit: int = Query(default=100, ge=1, le=500),
    offset: int = Query(default=0, ge=0, le=100_000),
) -> dict:
    try:
        resolved = resolve_state_fips(db, state_fips) or default_state_fips(db)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc

    params: dict = {
        "state_fips": resolved,
        "limit": limit,
        "offset": offset,
    }
    where = "state_fips = :state_fips"
    if type:
        where += " AND type = :type"
        params["type"] = type

    total = int(
        db.execute(
            text(f"SELECT COUNT(*) FROM destinations WHERE {where}"),
            params,
        ).scalar_one()
    )
    rows = db.execute(
        text(
            f"""
            SELECT id, type, name, lat, lon, weight, source, external_id, created_at
              FROM destinations
             WHERE {where}
             ORDER BY type, name NULLS LAST
             LIMIT :limit OFFSET :offset
            """
        ),
        params,
    ).mappings().all()
    items = [
        {
            "id": str(r["id"]),
            "type": r["type"],
            "name": r["name"],
            "lat": float(r["lat"]),
            "lon": float(r["lon"]),
            "weight": int(r["weight"]),
            "source": r["source"],
            "external_id": r["external_id"],
            "created_at": r["created_at"].isoformat() if r["created_at"] else None,
        }
        for r in rows
    ]
    return {
        "state_fips": resolved,
        "total": total,
        "limit": limit,
        "offset": offset,
        "items": items,
    }


class PoiTypeDeleteResult(BaseModel):
    state_fips: str
    layer: PoiLayer
    type: PoiType
    source: str | None = None
    deleted: int = Field(description="Number of POI rows removed")


@router.delete(
    "/destinations/pois/by-type",
    response_model=PoiTypeDeleteResult,
    summary="Delete loaded POI data by type for a state.",
    description=(
        "Bulk-delete planning destinations or critical infrastructure points "
        "for the selected state. Optionally narrow to one ingest source "
        "(for example `osm` or `cms`). The `layer` parameter is optional when "
        "`type` is one of the known values — it is inferred automatically."
    ),
)
def delete_pois_by_type_endpoint(
    type: PoiType = Query(
        ...,
        description=(
            "POI type to delete. Planning: university, university_building, "
            "government, city, grocery, health_social. Critical: hospital, "
            "police, fire_station, ambulance_station."
        ),
    ),
    layer: PoiLayer | None = Query(
        default=None,
        description=(
            "Target table. Omit to infer from type: hospital/police/"
            "fire_station/ambulance_station → critical_infrastructure; "
            "all others → destinations."
        ),
    ),
    source: str | None = Query(
        default=None,
        description="Optional ingest source filter, e.g. osm or cms.",
    ),
    state_fips: str | None = Query(
        default=None,
        description="Two-digit state FIPS. Defaults to the active app state.",
    ),
    db: Session = Depends(get_session),
) -> PoiTypeDeleteResult:
    try:
        resolved = resolve_state_fips(db, state_fips) or default_state_fips(db)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc

    try:
        result = delete_pois_by_type(
            db,
            state_fips=resolved,
            poi_type=type,
            layer=layer,
            source=source,
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc

    db.commit()
    return PoiTypeDeleteResult(**result)


@router.delete(
    "/destinations/{destination_id}",
    status_code=status.HTTP_204_NO_CONTENT,
    summary="Delete one planning destination row.",
)
def delete_destination(
    destination_id: uuid.UUID,
    db: Session = Depends(get_session),
) -> Response:
    deleted = db.execute(
        text("DELETE FROM destinations WHERE id = :id RETURNING id"),
        {"id": destination_id},
    ).scalar_one_or_none()
    if deleted is None:
        raise HTTPException(status_code=404, detail="destination not found")
    db.commit()
    return Response(status_code=status.HTTP_204_NO_CONTENT)


@router.get(
    "/destinations/geojson",
    summary="Planning destinations as a GeoJSON FeatureCollection (universities, government, cities).",
)
def destinations_geojson(
    db: Session = Depends(get_session),
    state_fips: str | None = Query(default=None),
    type: str | None = Query(default=None, description="university|government|city|grocery"),
    bbox: str | None = Query(default=None),
    limit: int = Query(default=5000, ge=1, le=20000),
) -> dict:
    try:
        resolved = resolve_state_fips(db, state_fips) or default_state_fips(db)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc

    params: dict = {"state_fips": resolved, "limit": limit}
    where = "state_fips = :state_fips"
    if type:
        where += " AND type = :type"
        params["type"] = type
    where += _bbox_clause(params, bbox)

    rows = db.execute(
        text(
            f"""
            SELECT id, type, name, lat, lon, weight, source, external_id, metadata_json
              FROM destinations d
             WHERE {where}
             ORDER BY weight DESC NULLS LAST, name NULLS LAST
             LIMIT :limit
            """
        ),
        params,
    ).mappings().all()

    features = [
        {
            "type": "Feature",
            "id": str(r["id"]),
            "geometry": {"type": "Point", "coordinates": [r["lon"], r["lat"]]},
            "properties": {
                "id": str(r["id"]),
                "type": r["type"],
                "name": r["name"],
                "weight": r["weight"],
                "source": r["source"],
                "external_id": r["external_id"],
                **(r["metadata_json"] or {}),
            },
        }
        for r in rows
    ]
    return {
        "type": "FeatureCollection",
        "features": features,
        "metadata": {"state_fips": resolved, "count": len(features), "limit": limit},
    }


@router.get(
    "/critical-infrastructure/summary",
    summary="Counts of critical infrastructure by type for the active state.",
)
def critical_infrastructure_summary(
    db: Session = Depends(get_session),
    state_fips: str | None = Query(default=None),
    county_fips: str | None = Query(
        default=None,
        description="Optional 5-digit county FIPS; counts only POIs in that county.",
    ),
) -> dict:
    try:
        resolved = resolve_state_fips(db, state_fips) or default_state_fips(db)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc

    by_type = _poi_counts_by_type(
        db,
        table="critical_infrastructure",
        state_fips=resolved,
        county_fips=county_fips,
    )
    return {
        "state_fips": resolved,
        "county_fips": county_fips.zfill(5) if county_fips else None,
        "total": sum(by_type.values()),
        "by_type": by_type,
    }


def _resolve_corridor_feed_scope(
    db: Session, *, state_fips: str
) -> tuple[uuid.UUID | None, list[uuid.UUID] | None]:
    stored = get_gap_scope(db)
    if stored:
        scope = GapAnalysisScope.model_validate(stored)
        if scope.kind == "feed_import_id":
            return uuid.UUID(scope.value), None
        if scope.kind == "feed_id":
            return None, [uuid.UUID(scope.value)]
    import_ids = latest_feed_import_ids_for_state(db, state_fips)
    if len(import_ids) == 1:
        return import_ids[0], None
    return None, None


@router.get(
    "/critical-infrastructure/coverage",
    summary="Live reachable/unreachable critical infrastructure for a county or state.",
)
def critical_infrastructure_coverage(
    db: Session = Depends(get_session),
    state_fips: str | None = Query(default=None),
    county_fips: str | None = Query(
        default=None,
        description="Optional 5-digit county FIPS; omit for statewide scope.",
    ),
    buffer_m: float = Query(default=DEFAULT_BUFFER_M, ge=100, le=5_000),
) -> dict:
    try:
        resolved = resolve_state_fips(db, state_fips) or default_state_fips(db)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc

    feed_import_id, feed_ids = _resolve_corridor_feed_scope(db, state_fips=resolved)
    payload = compute_critical_coverage_in_scope(
        db,
        state_fips=resolved,
        county_fips=county_fips,
        feed_import_id=feed_import_id,
        feed_ids=feed_ids,
        buffer_m=buffer_m,
    )
    if payload is None:
        return {
            "state_fips": resolved,
            "county_fips": county_fips.zfill(5) if county_fips else None,
            "coverage_score": None,
            "reachable_count": 0,
            "total_count": 0,
            "scope_total_count": 0,
            "unreachable_count": 0,
            "by_type": {},
            "reachable": [],
            "unreachable": [],
            "source": "live",
        }
    return payload


@router.get(
    "/critical-infrastructure/geojson",
    summary="Critical infrastructure (hospitals, emergency services) as a separate GeoJSON layer.",
)
def critical_infrastructure_geojson(
    db: Session = Depends(get_session),
    state_fips: str | None = Query(default=None),
    county_fips: str | None = Query(
        default=None,
        description="Optional 5-digit county FIPS; only facilities in that county.",
    ),
    type: str | None = Query(
        default=None,
        description="hospital|police|fire_station|ambulance_station",
    ),
    bbox: str | None = Query(default=None),
    limit: int = Query(default=5000, ge=1, le=20000),
) -> dict:
    try:
        resolved = resolve_state_fips(db, state_fips) or default_state_fips(db)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc

    params: dict = {"state_fips": resolved, "limit": limit}
    where = "c.state_fips = :state_fips"
    if type:
        where += " AND c.type = :type"
        params["type"] = type
    if county_fips:
        params["county_fips"] = county_fips.zfill(5)
        where += (
            " AND EXISTS (SELECT 1 FROM census_geographies cg "
            "WHERE cg.geo_type = 'tract' AND cg.state_fips = :state_fips "
            "AND cg.geom IS NOT NULL AND LEFT(cg.geoid, 5) = :county_fips "
            "AND ST_Intersects(cg.geom, c.geom))"
        )
    where += _bbox_clause(params, bbox, alias="c")

    rows = db.execute(
        text(
            f"""
            SELECT id, type, name, lat, lon, priority, source, external_id, metadata_json
              FROM critical_infrastructure c
             WHERE {where}
             ORDER BY priority DESC NULLS LAST, name NULLS LAST
             LIMIT :limit
            """
        ),
        params,
    ).mappings().all()

    features = [
        {
            "type": "Feature",
            "id": str(r["id"]),
            "geometry": {"type": "Point", "coordinates": [r["lon"], r["lat"]]},
            "properties": {
                "id": str(r["id"]),
                "type": r["type"],
                "name": r["name"],
                "priority": r["priority"],
                "source": r["source"],
                "external_id": r["external_id"],
                **(r["metadata_json"] or {}),
            },
        }
        for r in rows
    ]
    return {
        "type": "FeatureCollection",
        "features": features,
        "metadata": {"state_fips": resolved, "count": len(features), "limit": limit},
    }
