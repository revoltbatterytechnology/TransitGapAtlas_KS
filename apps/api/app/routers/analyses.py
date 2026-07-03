from __future__ import annotations

import json
import logging
import uuid
from typing import Any

from fastapi import APIRouter, BackgroundTasks, Depends, HTTPException, Query, Response, status
from sqlalchemy import select, text
from sqlalchemy.orm import Session

from app.config import get_settings
from app.db import SessionLocal, get_session
from app.db import models
from app.schemas.analyses import (
    AnalysisRunRead,
    BlockGroupGapSummary,
    GapAnalysisCreate,
    GapAnalysisSummary,
    GapCountyAggregate,
    GapTopTract,
    GapWeightsSnapshot,
)
from app.schemas.common import FeatureCollection
from app.schemas.gap_scope import GapGeoScope, gap_geo_scope_dep
from app.services.analysis_log import delete_run_log
from app.services.gap_analysis import (
    load_block_group_gap_summary,
    load_scoped_gap_summary,
    run_gap_analysis,
)
from app.services.job_runner import get_job
from app.services.state_scope import analysis_run_state_filter, resolve_state_fips
from app.services.tenant_context import get_organization_id
from app.services.tract_metrics_jobs import run_tract_metrics_after_gap_analysis

router = APIRouter(prefix="/analyses", tags=["analyses"])
logger = logging.getLogger(__name__)


@router.post(
    "/gap",
    response_model=AnalysisRunRead,
    status_code=status.HTTP_202_ACCEPTED,
)
def create_gap_analysis(
    payload: GapAnalysisCreate,
    background_tasks: BackgroundTasks,
    db: Session = Depends(get_session),
    organization_id: uuid.UUID | None = Depends(get_organization_id),
) -> models.AnalysisRun:
    try:
        state_fips = resolve_state_fips(db, payload.state_fips)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    run = models.AnalysisRun(
        kind="gap",
        status="queued",
        organization_id=organization_id,
        state_fips=state_fips,
        params={
            "feed_ids": [str(x) for x in (payload.feed_ids or [])] or None,
            "feed_import_id": str(payload.feed_import_id) if payload.feed_import_id else None,
            "state_fips": state_fips,
            "buffer_meters": payload.buffer_meters,
            "demographics_vintage": payload.demographics_vintage,
            "taz_vintage": payload.taz_vintage,
            "weight_population": payload.weight_population,
            "weight_mobility_need": payload.weight_mobility_need,
            "weight_distance": payload.weight_distance,
            "health_priority_enabled": payload.health_priority_enabled,
            "health_priority_threshold": payload.health_priority_threshold,
        },
    )
    db.add(run)
    db.commit()
    db.refresh(run)
    background_tasks.add_task(_run_gap_task, run.id)
    return run


@router.get("", response_model=list[AnalysisRunRead])
def list_analyses(
    db: Session = Depends(get_session),
    organization_id: uuid.UUID | None = Depends(get_organization_id),
    kind: str | None = Query(default=None),
    status_filter: str | None = Query(default=None, alias="status"),
    feed_import_id: uuid.UUID | None = Query(default=None),
    state_fips: str | None = Query(default=None),
    limit: int = Query(default=50, ge=1, le=200),
    offset: int = Query(default=0, ge=0),
) -> list[models.AnalysisRun]:
    stmt = select(models.AnalysisRun).order_by(models.AnalysisRun.created_at.desc())
    if organization_id is not None:
        stmt = stmt.where(
            (models.AnalysisRun.organization_id.is_(None))
            | (models.AnalysisRun.organization_id == organization_id)
        )
    if kind:
        stmt = stmt.where(models.AnalysisRun.kind == kind)
    if status_filter:
        stmt = stmt.where(models.AnalysisRun.status == status_filter)
    if feed_import_id is not None:
        stmt = stmt.where(
            models.AnalysisRun.params["feed_import_id"].astext == str(feed_import_id)
        )
    if state_fips:
        try:
            resolved = resolve_state_fips(db, state_fips)
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        if resolved is not None:
            stmt = stmt.where(analysis_run_state_filter(resolved))
    stmt = stmt.offset(offset).limit(limit)
    return list(db.scalars(stmt).all())


@router.get("/{run_id}", response_model=AnalysisRunRead)
def get_analysis(run_id: uuid.UUID, db: Session = Depends(get_session)) -> models.AnalysisRun:
    run = db.get(models.AnalysisRun, run_id)
    if not run:
        raise HTTPException(status_code=404, detail="analysis run not found")
    return run


@router.get(
    "/{run_id}/summary",
    response_model=GapAnalysisSummary,
    summary="KPI/aggregate snapshot for the gap dashboard",
)
def get_analysis_summary(
    run_id: uuid.UUID,
    db: Session = Depends(get_session),
    scope: GapGeoScope = Depends(gap_geo_scope_dep),
) -> GapAnalysisSummary:
    run = db.get(models.AnalysisRun, run_id)
    if not run:
        raise HTTPException(status_code=404, detail="analysis run not found")
    summary = run.summary or {}
    if run.kind == "gap" and scope.is_active():
        return _scoped_summary(run, summary, scope, db)
    counties = [
        GapCountyAggregate.model_validate(c)
        for c in summary.get("counties", [])
        if c.get("county_fips")
    ]
    county_count = int(summary.get("county_count") or 0)
    if county_count <= 0 and run.kind == "gap":
        county_count = int(
            db.scalar(
                text(
                    """
                    SELECT COUNT(DISTINCT metrics->>'county_fips')::int
                      FROM gap_findings
                     WHERE analysis_run_id = :run_id
                       AND metrics ? 'county_fips'
                    """
                ),
                {"run_id": run_id},
            )
            or 0
        )
    bg_raw = summary.get("block_groups")
    block_groups = BlockGroupGapSummary.model_validate(bg_raw) if bg_raw else None
    if run.kind == "gap" and (
        block_groups is None
        or block_groups.total_count <= 0
        or (
            block_groups.gap_count > 0
            and block_groups.total_count < block_groups.gap_count
        )
    ):
        refreshed = load_block_group_gap_summary(db, run_id)
        if refreshed:
            block_groups = BlockGroupGapSummary.model_validate(refreshed)
    block_group_count = int(block_groups.total_count) if block_groups else 0
    if block_group_count <= 0 and run.kind == "gap":
        block_group_count = int(
            db.scalar(
                text(
                    """
                    SELECT COUNT(*)::int
                      FROM block_group_gap_findings
                     WHERE analysis_run_id = :run_id
                    """
                ),
                {"run_id": run_id},
            )
            or 0
        )
    if block_group_count <= 0 and run.kind == "gap":
        params = dict(run.params or {})
        state_fips = summary.get("state_fips") or params.get("state_fips")
        vintage = params.get("demographics_vintage") or get_settings().census_acs_vintage
        if state_fips:
            try:
                resolved_state = resolve_state_fips(db, str(state_fips))
            except ValueError:
                resolved_state = str(state_fips)
            block_group_count = int(
                db.scalar(
                    text(
                        """
                        SELECT COUNT(*)::int
                          FROM census_geographies
                         WHERE geo_type = 'block group'
                           AND state_fips = :state_fips
                           AND vintage = :vintage
                        """
                    ),
                    {
                        "state_fips": resolved_state,
                        "vintage": int(vintage),
                    },
                )
                or 0
            )
    weights_raw = summary.get("weights")
    weights = GapWeightsSnapshot.model_validate(weights_raw) if weights_raw else None
    top_tracts = [
        GapTopTract.model_validate(t)
        for t in summary.get("top_tracts", [])
        if t.get("geoid")
    ]
    population_total = int(summary.get("population_total") or 0)
    if population_total <= 0 and run.kind == "gap":
        population_total = int(
            db.scalar(
                text(
                    """
                    SELECT COALESCE(SUM((metrics->>'population_count')::bigint), 0)::bigint
                      FROM gap_findings
                     WHERE analysis_run_id = :run_id
                    """
                ),
                {"run_id": run_id},
            )
            or 0
        )
    return GapAnalysisSummary(
        run_id=run.id,
        status=run.status,
        buffer_meters=summary.get("buffer_meters"),
        state_fips=summary.get("state_fips"),
        feed_import_id=(
            uuid.UUID(summary["feed_import_id"]) if summary.get("feed_import_id") else None
        ),
        tract_count=int(summary.get("tract_count") or summary.get("gap_count") or 0),
        county_count=county_count,
        covered_count=int(summary.get("covered_count") or 0),
        gap_count=int(summary.get("gap_count") or 0),
        population_uncovered=int(summary.get("population_uncovered") or 0),
        population_total=population_total,
        average_score=summary.get("average_score"),
        by_severity=summary.get("by_severity") or {},
        counties=counties,
        block_groups=block_groups,
        block_group_count=block_group_count,
        weights=weights,
        top_tracts=top_tracts,
        taz=None,
    )


def _scoped_summary(
    run: models.AnalysisRun,
    summary: dict[str, Any],
    scope: GapGeoScope,
    db: Session,
) -> GapAnalysisSummary:
    scoped = load_scoped_gap_summary(db, run.id, scope)

    county_fips = scope.effective_county_fips
    counties = [
        GapCountyAggregate.model_validate(c)
        for c in summary.get("counties", [])
        if c.get("county_fips") and (county_fips is None or c["county_fips"] == county_fips)
    ]
    weights_raw = summary.get("weights")
    weights = GapWeightsSnapshot.model_validate(weights_raw) if weights_raw else None
    top_tracts = [
        GapTopTract.model_validate(t) for t in scoped["top_tracts"] if t.get("geoid")
    ]
    bg_raw = scoped.get("block_groups")
    block_groups = BlockGroupGapSummary.model_validate(bg_raw) if bg_raw else None
    return GapAnalysisSummary(
        run_id=run.id,
        status=run.status,
        buffer_meters=summary.get("buffer_meters"),
        state_fips=summary.get("state_fips"),
        feed_import_id=(
            uuid.UUID(summary["feed_import_id"]) if summary.get("feed_import_id") else None
        ),
        tract_count=scoped["tract_count"],
        county_count=scoped["county_count"],
        covered_count=scoped["covered_count"],
        gap_count=scoped["gap_count"],
        population_uncovered=scoped["population_uncovered"],
        population_total=scoped["population_total"],
        average_score=scoped["average_score"],
        by_severity=scoped["by_severity"],
        counties=counties,
        block_groups=block_groups,
        block_group_count=scoped["block_group_count"],
        weights=weights,
        top_tracts=top_tracts,
        taz=None,
    )


@router.get("/{run_id}/gaps", response_model=FeatureCollection)
def get_gaps(
    run_id: uuid.UUID,
    db: Session = Depends(get_session),
    scope: GapGeoScope = Depends(gap_geo_scope_dep),
    severity: list[str] | None = Query(default=None, description="Filter by severity bucket."),
    score_min: float | None = Query(default=None, ge=0.0, le=1.0),
    limit: int = Query(default=10_000, ge=1, le=20_000),
) -> FeatureCollection:
    scope_clauses, scope_params = scope.tract_sql_clauses()
    clauses = ["analysis_run_id = :run_id", *scope_clauses]
    params: dict[str, Any] = {"run_id": run_id, "limit": limit, **scope_params}
    if severity:
        clauses.append("severity = ANY(:sev)")
        params["sev"] = severity
    if score_min is not None:
        clauses.append("score >= :score_min")
        params["score_min"] = score_min

    rows = db.execute(
        text(
            f"""
            SELECT id, severity, score, population_uncovered, median_income,
                   metrics, ST_AsGeoJSON(geom) AS geom
              FROM gap_findings
             WHERE {' AND '.join(clauses)}
             ORDER BY score DESC NULLS LAST
             LIMIT :limit
            """
        ),
        params,
    ).all()
    features: list[dict[str, Any]] = []
    for r in rows:
        m = r._mapping
        features.append(
            {
                "type": "Feature",
                "geometry": json.loads(m["geom"]) if m["geom"] else None,
                "properties": {
                    "id": str(m["id"]),
                    "severity": m["severity"],
                    "score": m["score"],
                    "population_uncovered": m["population_uncovered"],
                    "median_income": m["median_income"],
                    "metrics": m["metrics"],
                },
            }
        )
    return FeatureCollection(features=features)


@router.get(
    "/{run_id}/gaps/block_groups",
    response_model=FeatureCollection,
    summary="Block-group gap polygons (stop-buffer accessibility)",
)
def get_block_group_gaps(
    run_id: uuid.UUID,
    db: Session = Depends(get_session),
    scope: GapGeoScope = Depends(gap_geo_scope_dep),
    severity: list[str] | None = Query(default=None, description="Filter by severity bucket."),
    score_min: float | None = Query(default=None, ge=0.0, le=1.0),
    limit: int = Query(default=10_000, ge=1, le=20_000),
) -> FeatureCollection:
    scope_clauses, scope_params = scope.block_group_sql_clauses()
    clauses = ["analysis_run_id = :run_id", *scope_clauses]
    params: dict[str, Any] = {"run_id": run_id, "limit": limit, **scope_params}
    if severity:
        clauses.append("severity = ANY(:sev)")
        params["sev"] = severity
    if score_min is not None:
        clauses.append("score >= :score_min")
        params["score_min"] = score_min

    rows = db.execute(
        text(
            f"""
            SELECT id, geoid, severity, score, population_uncovered, median_income,
                   metrics, ST_AsGeoJSON(geom) AS geom
              FROM block_group_gap_findings
             WHERE {' AND '.join(clauses)}
             ORDER BY score DESC NULLS LAST
             LIMIT :limit
            """
        ),
        params,
    ).all()
    features: list[dict[str, Any]] = []
    for r in rows:
        m = r._mapping
        features.append(
            {
                "type": "Feature",
                "geometry": json.loads(m["geom"]) if m["geom"] else None,
                "properties": {
                    "id": str(m["id"]),
                    "geoid": m["geoid"],
                    "severity": m["severity"],
                    "score": m["score"],
                    "population_uncovered": m["population_uncovered"],
                    "median_income": m["median_income"],
                    "metrics": m["metrics"],
                },
            }
        )
    return FeatureCollection(features=features)


@router.get(
    "/{run_id}/gaps/counties",
    response_model=FeatureCollection,
    summary="County rollup polygons using full county boundaries from census_geographies",
)
def get_county_gaps(
    run_id: uuid.UUID,
    db: Session = Depends(get_session),
    scope: GapGeoScope = Depends(gap_geo_scope_dep),
    severity: list[str] | None = Query(default=None, description="Filter by severity bucket."),
    score_min: float | None = Query(default=None, ge=0.0, le=1.0),
    limit: int = Query(default=200, ge=1, le=500),
) -> FeatureCollection:
    run_row = db.execute(
        text("SELECT params FROM analysis_runs WHERE id = :run_id"),
        {"run_id": run_id},
    ).first()
    run_params = run_row._mapping["params"] if run_row else {}
    demographics_vintage = int(run_params.get("demographics_vintage") or 2022)
    state_fips = run_params.get("state_fips")

    where: list[str] = []
    params: dict[str, Any] = {"run_id": run_id, "limit": limit, "vintage": demographics_vintage}
    county_fips = scope.effective_county_fips
    if county_fips:
        where.append("combined.county_fips = :county_fips")
        params["county_fips"] = county_fips
    if score_min is not None:
        where.append("combined.severity != 'covered'")
        where.append("combined.avg_score >= :score_min")
        params["score_min"] = score_min
    if severity:
        where.append("combined.severity = ANY(:sev)")
        params["sev"] = severity
    if state_fips:
        where.append("cg.state_fips = :state_fips")
        params["state_fips"] = state_fips

    where_sql = f"WHERE {' AND '.join(where)}" if where else ""

    rows = db.execute(
        text(
            f"""
            WITH run_counties AS (
                SELECT DISTINCT metrics->>'county_fips' AS county_fips
                  FROM gap_findings
                 WHERE analysis_run_id = :run_id
                   AND metrics ? 'county_fips'
            ),
            agg AS (
                SELECT metrics->>'county_fips' AS county_fips,
                       COUNT(*)::int AS gap_count,
                       SUM(COALESCE(population_uncovered, 0))::bigint AS population_uncovered,
                       AVG(score)::float AS avg_score,
                       CASE
                         WHEN MAX(score) >= 0.65
                           OR MAX((metrics->>'nearest_stop_km')::float) > 5.0 THEN 'high'
                         WHEN MAX(score) >= 0.35
                           OR MAX((metrics->>'nearest_stop_km')::float) > 3.0 THEN 'medium'
                         ELSE 'low'
                       END AS severity
                  FROM gap_findings
                 WHERE analysis_run_id = :run_id
                   AND severity != 'covered'
                   AND metrics ? 'county_fips'
                 GROUP BY metrics->>'county_fips'
            ),
            combined AS (
                SELECT rc.county_fips,
                       COALESCE(agg.gap_count, 0)::int AS gap_count,
                       COALESCE(agg.population_uncovered, 0)::bigint AS population_uncovered,
                       agg.avg_score,
                       COALESCE(agg.severity, 'covered') AS severity
                  FROM run_counties rc
                  LEFT JOIN agg ON agg.county_fips = rc.county_fips
            )
            SELECT combined.county_fips,
                   combined.gap_count,
                   combined.population_uncovered,
                   combined.avg_score,
                   combined.severity,
                   ST_AsGeoJSON(cg.geom) AS geom
              FROM combined
              JOIN census_geographies cg
                ON cg.geoid = combined.county_fips
               AND cg.geo_type = 'county'
               AND cg.vintage = :vintage
             {where_sql}
             ORDER BY combined.population_uncovered DESC NULLS LAST,
                      combined.county_fips
             LIMIT :limit
            """
        ),
        params,
    ).all()
    features: list[dict[str, Any]] = []
    for r in rows:
        m = r._mapping
        features.append(
            {
                "type": "Feature",
                "geometry": json.loads(m["geom"]) if m["geom"] else None,
                "properties": {
                    "county_fips": m["county_fips"],
                    "gap_count": m["gap_count"],
                    "population_uncovered": m["population_uncovered"],
                    "avg_score": m["avg_score"],
                    "severity": m["severity"],
                    "score": m["avg_score"],
                },
            }
        )
    return FeatureCollection(features=features)


# TAZ gap endpoint disabled pending official Kansas TAZ data (KDOT / MPOs).
# Table ``taz_gap_findings`` remains in schema for future re-enablement.


@router.get(
    "/{run_id}/gaps/hex",
    summary="Visualization-only hex aggregation of gap tracts (overlay, not canonical)",
)
def get_gaps_hex(
    run_id: uuid.UUID,
    db: Session = Depends(get_session),
    cell_meters: float = Query(default=15_000.0, ge=2_000.0, le=100_000.0),
    severity: list[str] | None = Query(default=None),
    county_fips: str | None = Query(default=None),
) -> dict:
    run = db.get(models.AnalysisRun, run_id)
    if not run:
        raise HTTPException(status_code=404, detail="analysis run not found")

    clauses = [
        "gf.analysis_run_id = :run_id",
        "gf.geom IS NOT NULL",
        "gf.severity != 'covered'",
    ]
    params: dict[str, Any] = {"run_id": run_id, "cell": cell_meters}
    if severity:
        clauses.append("gf.severity = ANY(:sev)")
        params["sev"] = severity
    if county_fips:
        clauses.append("gf.metrics->>'county_fips' = :county_fips")
        params["county_fips"] = county_fips

    sql = text(
        f"""
        WITH centroids AS (
            SELECT ST_Centroid(gf.geom)::geometry(Point, 4326) AS pt,
                   COALESCE(gf.population_uncovered, 0) AS pop,
                   COALESCE(gf.score, 0)               AS score
              FROM gap_findings gf
             WHERE {' AND '.join(clauses)}
        ),
        bbox AS (
            SELECT ST_Expand(ST_SetSRID(ST_Extent(pt)::geometry, 4326), 0.05) AS env
              FROM centroids
        ),
        hex_grid AS (
            SELECT ST_SetSRID(h.geom, 4326)::geometry(Polygon, 4326) AS geom
              FROM bbox b,
                   LATERAL ST_HexagonGrid(:cell / 111320.0, b.env) AS h
        )
        SELECT ST_AsGeoJSON(h.geom)::json AS geom,
               COUNT(*) AS gap_count,
               SUM(c.pop)::bigint AS population_uncovered,
               AVG(c.score)::float AS avg_score
          FROM hex_grid h
          JOIN centroids c ON ST_Contains(h.geom, c.pt)
         GROUP BY h.geom
         HAVING COUNT(*) > 0
        """
    )
    rows = db.execute(sql, params).all()
    features = [
        {
            "type": "Feature",
            "geometry": r._mapping["geom"],
            "properties": {
                "gap_count": int(r._mapping["gap_count"] or 0),
                "population_uncovered": int(r._mapping["population_uncovered"] or 0),
                "avg_score": r._mapping["avg_score"],
            },
        }
        for r in rows
    ]
    return {
        "type": "FeatureCollection",
        "features": features,
        "metadata": {
            "cell_meters": cell_meters,
            "note": "hex aggregation is a visualization overlay only; canonical gap_findings remain tract-based",
        },
    }


@router.delete(
    "/{run_id}",
    status_code=status.HTTP_204_NO_CONTENT,
    summary="Delete an analysis run, gap findings, service buffers, and NDJSON log",
)
def delete_analysis_run(run_id: uuid.UUID, db: Session = Depends(get_session)) -> Response:
    run = db.get(models.AnalysisRun, run_id)
    if run is None:
        raise HTTPException(status_code=404, detail="analysis run not found")
    db.delete(run)
    db.commit()
    delete_run_log("gap_analysis", run_id)
    return Response(status_code=status.HTTP_204_NO_CONTENT)


def _run_gap_task(run_id: uuid.UUID) -> None:
    session = SessionLocal()
    try:
        run_gap_analysis(session, analysis_run_id=run_id)
        session.commit()
        run = session.get(models.AnalysisRun, run_id)
        if run is not None and run.status == "succeeded":
            state_fips = str(
                run.state_fips or (run.params or {}).get("state_fips") or ""
            ).strip()
            if state_fips:
                try:
                    job_id = run_tract_metrics_after_gap_analysis(
                        analysis_run_id=run_id,
                        state_fips=state_fips,
                    )
                    job = get_job(job_id)
                    summary = dict(run.summary or {})
                    summary["tract_metrics_job_id"] = str(job_id)
                    if job is not None and job.result:
                        summary["tract_metrics"] = job.result
                    run.summary = summary
                    session.commit()
                except Exception:
                    logger.exception(
                        "tract metrics auto-run failed for gap analysis %s",
                        run_id,
                    )
    except Exception:
        session.rollback()
        raise
    finally:
        session.close()
