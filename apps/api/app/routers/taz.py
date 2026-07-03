"""TAZ (Traffic Analysis Zone) ingestion + read endpoints.

TAZ is treated as a **visualization overlay**: tracts remain the canonical
analytics unit. The map can toggle TAZ boundaries on as an additional
context layer.
"""

from __future__ import annotations

import logging
import uuid

from fastapi import APIRouter, BackgroundTasks, Depends, HTTPException, Query, status
from pydantic import BaseModel, Field
from sqlalchemy import func, select, text
from sqlalchemy.orm import Session

from app.db import get_session, models
from app.services.job_runner import JobContext, create_job, run_job
from app.services.state_scope import default_state_fips, resolve_state_fips
from app.services.taz_ingest import ARCGIS_TAZ_ITEM_ID, ingest_taz

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/geographies/taz", tags=["geographies", "taz"])


class TazIngestRequest(BaseModel):
    state_fips: str | None = Field(default=None, description="Target state FIPS or USPS code")
    vintage: int = Field(default=2020, ge=2000, le=2030)
    service_url: str | None = Field(
        default=None,
        description="Override the ArcGIS layer URL (else resolved from ARCGIS_TAZ_ITEM_ID).",
    )
    arcgis_item_id: str = Field(default=ARCGIS_TAZ_ITEM_ID)
    source: str = Field(default="census")
    overwrite: bool = Field(default=True)
    dry_run: bool = Field(default=False)


class TazIngestAccepted(BaseModel):
    job_id: uuid.UUID
    status: str = "queued"
    state_fips: str
    vintage: int


@router.post(
    "/ingest",
    response_model=TazIngestAccepted,
    status_code=status.HTTP_202_ACCEPTED,
    summary="Queue a TAZ ingest job from an ArcGIS layer",
)
def trigger_taz_ingest(
    payload: TazIngestRequest,
    background_tasks: BackgroundTasks,
    db: Session = Depends(get_session),
) -> TazIngestAccepted:
    try:
        state_fips = resolve_state_fips(db, payload.state_fips) or default_state_fips(db)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc

    params = {
        "state_fips": state_fips,
        "vintage": payload.vintage,
        "source": payload.source,
        "service_url": payload.service_url,
        "arcgis_item_id": payload.arcgis_item_id,
        "overwrite": payload.overwrite,
        "dry_run": payload.dry_run,
    }
    job_id = create_job(
        kind="taz_ingest",
        params=params,
        scope={"state_fips": state_fips},
        max_attempts=1,
    )
    background_tasks.add_task(_run_taz_ingest_job, job_id)
    return TazIngestAccepted(job_id=job_id, state_fips=state_fips, vintage=payload.vintage)


@router.get("", summary="GeoJSON FeatureCollection of TAZ polygons for map overlay")
def list_taz_geojson(
    db: Session = Depends(get_session),
    state_fips: str | None = Query(default=None),
    vintage: int | None = Query(default=None),
    bbox: str | None = Query(
        default=None,
        description="minLon,minLat,maxLon,maxLat WGS84 bbox to clip results.",
    ),
    limit: int = Query(default=5000, ge=1, le=20000),
) -> dict:
    try:
        resolved = resolve_state_fips(db, state_fips) or default_state_fips(db)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc

    params: dict = {"state_fips": resolved, "limit": limit}
    where = "state_fips = :state_fips"
    if vintage is not None:
        where += " AND vintage = :vintage"
        params["vintage"] = vintage
    if bbox:
        try:
            parts = [float(x) for x in bbox.split(",")]
            if len(parts) != 4:
                raise ValueError
        except ValueError as exc:
            raise HTTPException(status_code=400, detail="bbox must be 4 comma-separated floats") from exc
        where += " AND geom && ST_MakeEnvelope(:minx, :miny, :maxx, :maxy, 4326)"
        params.update({"minx": parts[0], "miny": parts[1], "maxx": parts[2], "maxy": parts[3]})

    sql = text(
        f"""
        SELECT taz_id, name, vintage, source, metadata_json,
               ST_AsGeoJSON(geom)::json AS geom
          FROM taz_geographies
         WHERE {where}
         ORDER BY taz_id
         LIMIT :limit
        """
    )
    rows = db.execute(sql, params).mappings().all()
    features = [
        {
            "type": "Feature",
            "id": r["taz_id"],
            "geometry": r["geom"],
            "properties": {
                "taz_id": r["taz_id"],
                "name": r["name"],
                "vintage": r["vintage"],
                "source": r["source"],
                **(r["metadata_json"] or {}),
            },
        }
        for r in rows
        if r["geom"] is not None
    ]
    return {
        "type": "FeatureCollection",
        "features": features,
        "metadata": {
            "state_fips": resolved,
            "vintage": vintage,
            "count": len(features),
            "limit": limit,
        },
    }


@router.get("/summary", summary="Per-state count of TAZ polygons by source/vintage")
def taz_summary(db: Session = Depends(get_session)) -> dict:
    rows = db.execute(
        select(
            models.TazGeography.state_fips,
            models.TazGeography.vintage,
            models.TazGeography.source,
            func.count().label("count"),
        ).group_by(
            models.TazGeography.state_fips,
            models.TazGeography.vintage,
            models.TazGeography.source,
        )
    ).all()
    return {
        "rows": [
            {
                "state_fips": r.state_fips,
                "vintage": r.vintage,
                "source": r.source,
                "count": int(r.count),
            }
            for r in rows
        ]
    }


def _run_taz_ingest_job(job_id: uuid.UUID) -> None:
    def _do(ctx: JobContext) -> dict:
        params = ctx.params
        ctx.progress(stage="fetch", message=f"loading TAZ state_fips={params.get('state_fips')}")
        stats = ingest_taz(
            state_fips=str(params["state_fips"]),
            vintage=int(params.get("vintage") or 2020),
            source=str(params.get("source") or "arcgis"),
            service_url=params.get("service_url") or None,
            arcgis_item_id=str(params.get("arcgis_item_id") or ARCGIS_TAZ_ITEM_ID),
            overwrite=bool(params.get("overwrite", True)),
            dry_run=bool(params.get("dry_run", False)),
        )
        return {
            "state_fips": stats.state_fips,
            "vintage": stats.vintage,
            "source": stats.source,
            "fetched": stats.fetched,
            "inserted": stats.inserted,
            "updated": stats.updated,
            "skipped": stats.skipped,
            "dry_run": stats.dry_run,
        }

    run_job(job_id, _do)
