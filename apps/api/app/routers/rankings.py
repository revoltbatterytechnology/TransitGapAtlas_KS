"""Rankings API — order counties, tracts, and agencies by pipeline metrics."""

from __future__ import annotations

import json
import logging
import uuid
from typing import Any, Literal

from fastapi import APIRouter, Depends, HTTPException, Query
from pydantic import BaseModel
from sqlalchemy import text
from sqlalchemy.orm import Session

from app.db import get_session
from app.schemas.common import FeatureCollection
from app.services.analytics_rollups import (
    county_accessibility_rollup,
    county_gap_rollup,
    county_performance_rollup,
)
from app.services.county_scores import aggregate_counties_for_run
from app.services.frequency_metrics import per_feed_frequency
from app.services.state_scope import resolve_state_fips

router = APIRouter(prefix="/rankings", tags=["rankings"])

logger = logging.getLogger(__name__)

_METRIC_PERFORMANCE = "performance_score"
_METRIC_GAP = "average_gap_score"
_METRIC_ACCESSIBILITY = "connectivity_score"
_METRIC_TRANSIT_CONNECTIVITY = "transit_connectivity_score"
_METRIC_JOBS = "jobs_reachable_share"
_METRIC_HEALTH = "average_health_burden"
_METRIC_COMPOSITE_NEED = "average_composite_need"


class RankingResponse(BaseModel):
    scope: str
    metric: str
    direction: str | None = None
    count: int | None = None
    median: float | None = None
    rows: list[dict[str, Any]]


@router.get(
    "",
    response_model=RankingResponse,
    summary="Rank counties, tracts, or agencies by a pipeline metric",
)
def get_rankings(
    db: Session = Depends(get_session),
    scope: Literal["counties", "tracts", "agencies"] = Query(default="counties"),
    accessibility_run_id: uuid.UUID | None = Query(default=None),
    analysis_run_id: uuid.UUID | None = Query(default=None),
    llm_run_id: uuid.UUID | None = Query(default=None),
    state_fips: str | None = Query(default=None),
    county_fips: str | None = Query(default=None),
    metric: str = Query(default=_METRIC_PERFORMANCE),
    direction: str = Query(default="desc", pattern="^(asc|desc)$"),
    limit: int = Query(default=50, ge=1, le=500),
) -> RankingResponse:
    if scope == "counties":
        return _rank_counties(
            db,
            accessibility_run_id=accessibility_run_id,
            analysis_run_id=analysis_run_id,
            llm_run_id=llm_run_id,
            state_fips=state_fips,
            metric=metric,
            direction=direction,
            limit=limit,
        )
    if scope == "tracts":
        return _rank_tracts(
            db,
            accessibility_run_id=accessibility_run_id,
            analysis_run_id=analysis_run_id,
            state_fips=state_fips,
            county_fips=county_fips,
            metric=metric,
            direction=direction,
            limit=limit,
        )
    return _rank_agencies(db, metric=metric, direction=direction, limit=limit)


@router.get(
    "/geojson",
    response_model=FeatureCollection,
    summary="County rollup polygons enriched with a ranking metric",
)
def get_rankings_geojson(
    db: Session = Depends(get_session),
    scope: Literal["counties"] = Query(default="counties"),
    accessibility_run_id: uuid.UUID | None = Query(default=None),
    analysis_run_id: uuid.UUID | None = Query(default=None),
    llm_run_id: uuid.UUID | None = Query(default=None),
    state_fips: str | None = Query(default=None),
    metric: str = Query(default=_METRIC_PERFORMANCE),
    limit: int = Query(default=400, ge=1, le=1000),
) -> FeatureCollection:
    if scope != "counties":
        raise HTTPException(status_code=400, detail="geojson rankings support scope=counties only")
    return _counties_geojson(
        db,
        accessibility_run_id=accessibility_run_id,
        analysis_run_id=analysis_run_id,
        llm_run_id=llm_run_id,
        state_fips=state_fips,
        metric=metric,
        limit=limit,
    )


def _rank_counties(
    db: Session,
    *,
    accessibility_run_id: uuid.UUID | None,
    analysis_run_id: uuid.UUID | None,
    llm_run_id: uuid.UUID | None,
    state_fips: str | None,
    metric: str,
    direction: str,
    limit: int,
) -> RankingResponse:
    state_filter = _resolve_state(db, state_fips)
    rows: list[dict[str, Any]] = []

    if metric in {_METRIC_PERFORMANCE, _METRIC_ACCESSIBILITY, _METRIC_JOBS}:
        if accessibility_run_id is None and analysis_run_id is None:
            raise HTTPException(
                status_code=400,
                detail="accessibility_run_id or analysis_run_id is required for this metric",
            )
        rollups = county_performance_rollup(
            db,
            accessibility_run_id=accessibility_run_id,
            analysis_run_id=analysis_run_id,
            llm_run_id=llm_run_id,
        )
        for r in rollups:
            if state_filter is not None and r.state_fips != state_filter:
                continue
            if metric == _METRIC_PERFORMANCE:
                score = r.performance_score
            elif metric == _METRIC_ACCESSIBILITY:
                score = r.average_connectivity
            else:
                score = r.average_jobs_reachable_share
            rows.append(
                {
                    "rank": 0,
                    "county_fips": r.county_fips,
                    "state_fips": r.state_fips,
                    "population": r.population,
                    "score": score,
                    "components": r.components,
                }
            )
    elif metric == _METRIC_GAP:
        if analysis_run_id is None:
            raise HTTPException(
                status_code=400,
                detail="analysis_run_id is required for average_gap_score rankings",
            )
        for r in county_gap_rollup(db, analysis_run_id=analysis_run_id):
            if state_filter is not None and r.get("state_fips") not in (state_filter, None):
                continue
            rows.append(
                {
                    "rank": 0,
                    "county_fips": r["county_fips"],
                    "state_fips": r.get("state_fips"),
                    "population": None,
                    "score": r.get("average_gap_score"),
                    "components": {"gap_count": r.get("gap_count")},
                }
            )
    elif metric in {_METRIC_HEALTH, _METRIC_COMPOSITE_NEED}:
        if analysis_run_id is None:
            raise HTTPException(
                status_code=400,
                detail="analysis_run_id is required for health/composite need rankings",
            )
        attr = (
            "average_health_burden"
            if metric == _METRIC_HEALTH
            else "average_composite_need"
        )
        for c in aggregate_counties_for_run(
            db,
            analysis_run_id=analysis_run_id,
            state_fips=state_filter,
        ):
            score = getattr(c, attr)
            if score is None:
                continue
            rows.append(
                {
                    "rank": 0,
                    "county_fips": c.county_fips,
                    "state_fips": c.state_fips,
                    "population": c.population,
                    "score": score,
                    "components": {
                        "gap_count": c.gap_count,
                        "average_mobility_need": c.average_mobility_need,
                    },
                }
            )
    else:
        raise HTTPException(status_code=400, detail=f"unknown metric: {metric}")

    rows_with_score = [r for r in rows if r["score"] is not None]
    rows_with_score.sort(key=lambda r: r["score"], reverse=(direction == "desc"))
    median = _median([r["score"] for r in rows_with_score])
    for idx, row in enumerate(rows_with_score[:limit]):
        row["rank"] = idx + 1
        row["delta_vs_median"] = (
            round(row["score"] - median, 2)
            if median is not None and row["score"] is not None
            else None
        )
    return RankingResponse(
        scope="counties",
        metric=metric,
        direction=direction,
        count=len(rows_with_score),
        median=round(median, 2) if median is not None else None,
        rows=rows_with_score[:limit],
    )


def _rank_tracts(
    db: Session,
    *,
    accessibility_run_id: uuid.UUID | None,
    analysis_run_id: uuid.UUID | None,
    state_fips: str | None,
    county_fips: str | None,
    metric: str,
    direction: str,
    limit: int,
) -> RankingResponse:
    if accessibility_run_id is None and analysis_run_id is None:
        raise HTTPException(
            status_code=400,
            detail="accessibility_run_id or analysis_run_id is required",
        )
    state_filter = _resolve_state(db, state_fips)
    rows: list[dict[str, Any]] = []

    if accessibility_run_id is not None and metric in {
        _METRIC_ACCESSIBILITY,
        _METRIC_JOBS,
        "median_travel_time_min",
    }:
        clauses = ["accessibility_run_id = :run_id", "geo_type = 'tract'"]
        params: dict[str, Any] = {"run_id": accessibility_run_id, "limit": limit}
        if county_fips:
            clauses.append("county_fips = :county_fips")
            params["county_fips"] = county_fips
        if state_filter is not None:
            clauses.append("state_fips = :state_fips")
            params["state_fips"] = state_filter
        order_col = {
            _METRIC_ACCESSIBILITY: "connectivity_score",
            _METRIC_JOBS: "jobs_reachable_share",
            "median_travel_time_min": "median_travel_time_min",
        }[metric]
        ascending = (direction == "asc") or metric == "median_travel_time_min"
        order_dir = "ASC NULLS LAST" if ascending else "DESC NULLS LAST"
        result = db.execute(
            text(
                f"""
                SELECT geoid, county_fips, state_fips, population,
                       connectivity_score, jobs_reachable, jobs_reachable_share,
                       median_travel_time_min
                  FROM accessibility_findings
                 WHERE {' AND '.join(clauses)}
                 ORDER BY {order_col} {order_dir}
                 LIMIT :limit
                """
            ),
            params,
        ).all()
        for idx, r in enumerate(result):
            score = {
                _METRIC_ACCESSIBILITY: r.connectivity_score,
                _METRIC_JOBS: r.jobs_reachable_share,
                "median_travel_time_min": r.median_travel_time_min,
            }[metric]
            rows.append(
                {
                    "rank": idx + 1,
                    "geoid": str(r.geoid),
                    "county_fips": r.county_fips,
                    "state_fips": r.state_fips,
                    "population": r.population,
                    "connectivity_score": r.connectivity_score,
                    "jobs_reachable": r.jobs_reachable,
                    "jobs_reachable_share": r.jobs_reachable_share,
                    "median_travel_time_min": r.median_travel_time_min,
                    "score": score,
                }
            )
    elif analysis_run_id is not None and metric == _METRIC_GAP:
        clauses = ["analysis_run_id = :run_id", "severity != 'covered'"]
        params = {"run_id": analysis_run_id, "limit": limit}
        if county_fips:
            clauses.append("metrics->>'county_fips' = :county_fips")
            params["county_fips"] = county_fips
        order_dir = "ASC NULLS LAST" if direction == "asc" else "DESC NULLS LAST"
        result = db.execute(
            text(
                f"""
                SELECT metrics->>'geoid' AS geoid,
                       metrics->>'county_fips' AS county_fips,
                       metrics->>'state_fips' AS state_fips,
                       population_uncovered AS population,
                       score AS score
                  FROM gap_findings
                 WHERE {' AND '.join(clauses)}
                 ORDER BY score {order_dir}
                 LIMIT :limit
                """
            ),
            params,
        ).all()
        for idx, r in enumerate(result):
            rows.append(
                {
                    "rank": idx + 1,
                    "geoid": str(r.geoid),
                    "county_fips": r.county_fips,
                    "state_fips": r.state_fips,
                    "population": r.population,
                    "score": float(r.score) if r.score is not None else None,
                }
            )
    else:
        raise HTTPException(
            status_code=400,
            detail=(
                "unsupported metric for the supplied run kind; "
                "use accessibility_run_id for connectivity/jobs metrics or "
                "analysis_run_id for average_gap_score"
            ),
        )

    return RankingResponse(
        scope="tracts",
        metric=metric,
        direction=direction,
        count=len(rows),
        rows=rows,
    )


def _rank_agencies(
    db: Session,
    *,
    metric: str,
    direction: str,
    limit: int,
) -> RankingResponse:
    rows = per_feed_frequency(db)
    if metric != "frequency_score":
        if metric == "median_peak_headway_min":
            direction = "asc"
        else:
            raise HTTPException(
                status_code=400,
                detail="agency rankings support metric=frequency_score or median_peak_headway_min",
            )
    rows_with_score = [r for r in rows if r.get(metric) is not None]
    rows_with_score.sort(
        key=lambda r: r.get(metric) or 0,
        reverse=direction == "desc",
    )
    out: list[dict[str, Any]] = []
    for idx, r in enumerate(rows_with_score[:limit]):
        out.append(
            {
                "rank": idx + 1,
                "feed_id": r["feed_id"],
                "agency_feed_name": r.get("agency_feed_name"),
                "stops_with_service": int(r.get("stops_with_service") or 0),
                "trips_total": int(r.get("trips_total") or 0),
                "routes_total": int(r.get("routes_total") or 0),
                "avg_peak_headway_min": r.get("avg_peak_headway_min"),
                "median_peak_headway_min": r.get("median_peak_headway_min"),
                "service_span_hours": r.get("service_span_hours"),
                "frequency_score": r.get("frequency_score"),
                "score": r.get(metric),
            }
        )
    return RankingResponse(
        scope="agencies",
        metric=metric,
        direction=direction,
        count=len(rows_with_score),
        rows=out,
    )


def _state_county_catalog(
    db: Session, *, state_fips: str
) -> list[dict[str, Any]]:
    rows = db.execute(
        text(
            """
            SELECT LEFT(cg.geoid, 5) AS county_fips,
                   MAX(cg.state_fips) AS state_fips,
                   COALESCE(SUM(ci.population_count), 0)::bigint AS population
              FROM census_geographies cg
              LEFT JOIN census_indicators ci ON ci.census_geography_id = cg.id
             WHERE cg.geo_type = 'tract'
               AND cg.state_fips = :state_fips
             GROUP BY LEFT(cg.geoid, 5)
             ORDER BY county_fips
            """
        ),
        {"state_fips": state_fips},
    ).all()
    return [
        {
            "county_fips": str(r.county_fips),
            "state_fips": r.state_fips,
            "population": int(r.population or 0),
        }
        for r in rows
        if r.county_fips
    ]


def _counties_geojson(
    db: Session,
    *,
    accessibility_run_id: uuid.UUID | None,
    analysis_run_id: uuid.UUID | None,
    llm_run_id: uuid.UUID | None,
    state_fips: str | None,
    metric: str,
    limit: int,
) -> FeatureCollection:
    state_filter = _resolve_state(db, state_fips)

    acc_index: dict[str, Any] = {}
    if accessibility_run_id is not None:
        for row in county_accessibility_rollup(
            db, accessibility_run_id=accessibility_run_id
        ):
            acc_index[row.county_fips] = row

    rollups = county_performance_rollup(
        db,
        accessibility_run_id=accessibility_run_id,
        analysis_run_id=analysis_run_id,
        llm_run_id=llm_run_id,
    )
    rollup_index = {r.county_fips: r for r in rollups}

    metric_lookup = {
        _METRIC_PERFORMANCE: "performance_score",
        _METRIC_ACCESSIBILITY: "average_connectivity",
        _METRIC_JOBS: "average_jobs_reachable_share",
        _METRIC_GAP: "average_gap_score",
    }

    scored: list[dict[str, Any]] = []
    show_all_state_counties = state_filter is not None and metric in {
        _METRIC_TRANSIT_CONNECTIVITY,
        _METRIC_ACCESSIBILITY,
    }

    if metric == _METRIC_TRANSIT_CONNECTIVITY:
        if accessibility_run_id is None:
            raise HTTPException(
                status_code=400,
                detail="accessibility_run_id is required for transit_connectivity_score",
            )
        county_rows = (
            _state_county_catalog(db, state_fips=state_filter)
            if show_all_state_counties
            else [
                {
                    "county_fips": county_fips,
                    "state_fips": acc.state_fips,
                    "population": acc.population,
                }
                for county_fips, acc in acc_index.items()
                if state_filter is None or acc.state_fips == state_filter
            ]
        )
        for county in county_rows:
            county_fips = county["county_fips"]
            acc = acc_index.get(county_fips)
            raw = acc.population_weighted_transit_connectivity if acc else None
            value = 0.0 if raw is None else float(raw)
            perf = rollup_index.get(county_fips)
            scored.append(
                {
                    "county_fips": county_fips,
                    "state_fips": county.get("state_fips") or state_filter,
                    "value": value,
                    "population": county.get("population")
                    or (acc.population if acc else 0),
                    "performance_score": perf.performance_score if perf else None,
                    "components": perf.components if perf else {},
                    "average_connectivity": perf.average_connectivity if perf else None,
                    "average_jobs_reachable_share": (
                        perf.average_jobs_reachable_share if perf else None
                    ),
                    "average_gap_score": (
                        perf.average_gap_score if perf else None
                    ),
                }
            )
    elif metric == _METRIC_ACCESSIBILITY and show_all_state_counties:
        if accessibility_run_id is None:
            raise HTTPException(
                status_code=400,
                detail="accessibility_run_id is required for connectivity_score",
            )
        for county in _state_county_catalog(db, state_fips=state_filter):
            county_fips = county["county_fips"]
            acc = acc_index.get(county_fips)
            raw = acc.population_weighted_connectivity if acc else None
            value = 0.0 if raw is None else float(raw)
            perf = rollup_index.get(county_fips)
            scored.append(
                {
                    "county_fips": county_fips,
                    "state_fips": county.get("state_fips") or state_filter,
                    "value": value,
                    "population": county.get("population")
                    or (acc.population if acc else 0),
                    "performance_score": perf.performance_score if perf else None,
                    "components": perf.components if perf else {},
                    "average_connectivity": perf.average_connectivity if perf else None,
                    "average_jobs_reachable_share": (
                        perf.average_jobs_reachable_share if perf else None
                    ),
                    "average_gap_score": (
                        perf.average_gap_score if perf else None
                    ),
                }
            )
    else:
        metric_attr = metric_lookup.get(metric)
        if metric_attr is None:
            raise HTTPException(status_code=400, detail=f"unknown metric: {metric}")
        for r in rollups:
            if state_filter is not None and r.state_fips != state_filter:
                continue
            scored.append(
                {
                    "county_fips": r.county_fips,
                    "state_fips": r.state_fips,
                    "value": getattr(r, metric_attr),
                    "population": r.population,
                    "performance_score": r.performance_score,
                    "components": r.components,
                    "average_connectivity": r.average_connectivity,
                    "average_jobs_reachable_share": r.average_jobs_reachable_share,
                    "average_gap_score": r.average_gap_score,
                }
            )

    if not show_all_state_counties:
        scored = [s for s in scored if s["value"] is not None]
    scored.sort(key=lambda s: s["value"] or 0.0, reverse=True)
    if not show_all_state_counties:
        scored = scored[:limit]
    if not scored:
        return FeatureCollection(features=[])

    county_fips_list = [s["county_fips"] for s in scored]
    geom_rows = db.execute(
        text(
            """
            SELECT LEFT(geoid, 5) AS county_fips,
                   ST_AsGeoJSON(ST_Union(geom)) AS geom
              FROM census_geographies
             WHERE geo_type = 'tract'
               AND LEFT(geoid, 5) = ANY(:county_fips)
             GROUP BY LEFT(geoid, 5)
            """
        ),
        {"county_fips": county_fips_list},
    ).all()
    geom_index = {str(r.county_fips): r.geom for r in geom_rows}

    features = []
    for entry in scored:
        geom_json = geom_index.get(entry["county_fips"])
        geometry = None
        if geom_json:
            try:
                geometry = json.loads(geom_json)
            except (TypeError, json.JSONDecodeError):
                geometry = None
        acc = acc_index.get(entry["county_fips"])
        pop_wt_conn = (
            acc.population_weighted_connectivity if acc else None
        ) or entry["average_connectivity"]
        if pop_wt_conn is None and show_all_state_counties:
            pop_wt_conn = 0.0
        pop_wt_tcs = acc.population_weighted_transit_connectivity if acc else None
        if pop_wt_tcs is None and metric == _METRIC_TRANSIT_CONNECTIVITY:
            pop_wt_tcs = 0.0
        display_score = entry["value"]
        if display_score is None:
            display_score = 0.0
        features.append(
            {
                "type": "Feature",
                "geometry": geometry,
                "properties": {
                    "county_fips": entry["county_fips"],
                    "state_fips": entry["state_fips"],
                    "metric": metric,
                    "score": display_score,
                    "population": entry["population"],
                    "performance_score": entry["performance_score"],
                    "components": entry["components"],
                    "average_connectivity": entry["average_connectivity"],
                    "average_jobs_reachable_share": entry["average_jobs_reachable_share"],
                    "average_gap_score": entry["average_gap_score"],
                    "connectivity_score": pop_wt_conn,
                    "transit_connectivity_score": pop_wt_tcs,
                    "jobs_reachable": acc.jobs_reachable_total if acc else None,
                    "jobs_reachable_share": (
                        acc.average_jobs_reachable_share if acc else None
                    ),
                    "median_travel_time_min": (
                        acc.median_travel_time_min if acc else None
                    ),
                    "transit_travel_time_min": (
                        acc.avg_transit_travel_time_min if acc else None
                    ),
                    "walking_travel_time_min": (
                        acc.avg_walking_travel_time_min if acc else None
                    ),
                },
            }
        )
    return FeatureCollection(features=features)


def _resolve_state(db: Session, state_fips: str | None) -> str | None:
    if not state_fips:
        return None
    try:
        return resolve_state_fips(db, state_fips)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


def _median(values: list[float | None]) -> float | None:
    cleaned = sorted(float(v) for v in values if v is not None)
    if not cleaned:
        return None
    n = len(cleaned)
    mid = n // 2
    if n % 2 == 1:
        return cleaned[mid]
    return (cleaned[mid - 1] + cleaned[mid]) / 2.0
