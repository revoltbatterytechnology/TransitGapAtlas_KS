"""Step input builders for the 3-stage AI insight pipeline.

Each builder assembles a compact, already-ranked JSON payload from the
deterministic datasets produced by :mod:`insights_data_prep`. The builders add
*no* analysis of their own beyond selecting/shaping fields — all ranking,
capping, and scoring already happened upstream.

* :func:`build_step1_input` — statewide executive interpretation + county ranking.
* :func:`build_step2_input` — root-cause / spatial / equity / infra diagnosis.
* :func:`build_step3_input` — specific, network-tied interventions for the worst
  counties (includes their existing GTFS routes + endpoints).
"""

from __future__ import annotations

import logging
import uuid
from typing import Any

from sqlalchemy import String, bindparam, text
from sqlalchemy.dialects.postgresql import ARRAY
from sqlalchemy.orm import Session

logger = logging.getLogger(__name__)

# How many of the worst counties Step 3 should generate interventions for.
STEP3_WORST_COUNTIES = 10


def _scores_summary(score_set_json: dict[str, Any]) -> dict[str, Any]:
    """Statewide ScoreSet minus the heavy ``details`` blob."""
    return {k: v for k, v in score_set_json.items() if k != "details"}


def build_step1_input(
    *,
    datasets: dict[str, Any],
    score_set_json: dict[str, Any],
    gap_summary: dict[str, Any],
    label: str,
) -> dict[str, Any]:
    return {
        "scope_label": label,
        "statewide_scores": _scores_summary(score_set_json),
        "gap_summary": gap_summary,
        "county_rankings": datasets["county_rankings"],
    }


def build_step2_input(
    *,
    step1_input: dict[str, Any],
    datasets: dict[str, Any],
) -> dict[str, Any]:
    return {
        **step1_input,
        "risk_clusters": datasets["risk_clusters"],
        "neighbor_clusters": datasets["neighbor_clusters"],
        "equity_quintiles": datasets["equity_quintiles"],
        "tract_analysis_by_county": datasets.get("tract_analysis_by_county") or {},
        "destination_failures": datasets["destination_failures"],
        "anomaly_summary": datasets["anomaly_summary"],
    }


def build_step3_input(
    db: Session,
    *,
    datasets: dict[str, Any],
    state_fips: str | None,
    feed_import_id: uuid.UUID | None,
) -> dict[str, Any]:
    all_ranked = datasets["county_rankings"].get("all_items") or []
    worst = all_ranked[:STEP3_WORST_COUNTIES]
    worst_fips = [r["fips"] for r in worst]

    routes_by_county = _existing_routes_for_counties(
        db, county_fips=worst_fips, state_fips=state_fips, feed_import_id=feed_import_id
    )

    worst_set = set(worst_fips)
    failures = [
        f
        for f in datasets["destination_failures"].get("items", [])
        if f.get("fips") in worst_set
    ]

    # Full metric contract per county so Step 3 can always recommend, even when
    # no explicit spatial failures exist (systemic-inequality signals).
    counties = []
    for r in worst:
        counties.append({
            "fips": r["fips"],
            "county_name": r["county_name"],
            "rank": r.get("rank"),
            "population": r.get("population"),
            "poverty_rate": r.get("poverty_rate"),
            "mobility_need_score": r.get("mobility_need_score"),
            "equity_score": r.get("equity_score"),
            "connectivity_score": r["connectivity_score"],
            "frequency_score": r.get("frequency_score"),
            "accessibility_score": r.get("accessibility_score"),
            "need_score": r["need_score"],
            "gap_count": r.get("gap_count"),
            "composite_score": r["composite_score"],
            "population_at_risk": r["population_at_risk"],
            "severity": r.get("severity"),
            "severity_rank": r.get("severity_rank"),
            "existing_routes": routes_by_county.get(r["fips"], []),
        })

    return {
        "worst_counties": counties,
        "unreachable_destinations": failures,
    }


def _existing_routes_for_counties(
    db: Session,
    *,
    county_fips: list[str],
    state_fips: str | None,
    feed_import_id: uuid.UUID | None,
    per_county_limit: int = 6,
) -> dict[str, list[dict[str, Any]]]:
    """Routes whose shape intersects each county, with start/end endpoints.

    Grounds Step 3 recommendations ("extend Route X by N stops") in the actual
    network geometry. Returns ``{county_fips: [route dicts]}``.
    """
    if not county_fips or not state_fips:
        return {}

    feed_clause = ""
    params: dict[str, Any] = {
        "state_fips": state_fips.zfill(2),
        "fips": county_fips,
    }
    if feed_import_id is not None:
        feed_clause = "AND s.feed_import_id = :feed_import_id"
        params["feed_import_id"] = feed_import_id

    stmt = text(
        f"""
        WITH county_geom AS (
            SELECT LEFT(cg.geoid, 5) AS county_fips, ST_Union(cg.geom) AS geom
              FROM census_geographies cg
             WHERE cg.geo_type = 'tract'
               AND cg.state_fips = :state_fips
               AND LEFT(cg.geoid, 5) = ANY(:fips)
               AND cg.geom IS NOT NULL
             GROUP BY LEFT(cg.geoid, 5)
        ),
        route_shapes AS (
            SELECT DISTINCT ON (r.route_id, s.shape_id)
                   r.route_id, r.short_name, r.long_name, s.shape_id, s.geom
              FROM routes r
              JOIN trips t
                ON t.route_id = r.route_id
               AND t.feed_import_id = r.feed_import_id
               AND t.feed_id = r.feed_id
              JOIN shapes s
                ON s.shape_id = t.shape_id
               AND s.feed_import_id = t.feed_import_id
               AND s.feed_id = t.feed_id
             WHERE s.geom IS NOT NULL
               {feed_clause}
             ORDER BY r.route_id, s.shape_id
        )
        SELECT cg.county_fips,
               rs.route_id,
               rs.short_name,
               rs.long_name,
               ST_Y(ST_StartPoint(rs.geom)) AS start_lat,
               ST_X(ST_StartPoint(rs.geom)) AS start_lon,
               ST_Y(ST_EndPoint(rs.geom)) AS end_lat,
               ST_X(ST_EndPoint(rs.geom)) AS end_lon,
               rs.geom IS NOT NULL AS has_geom
          FROM county_geom cg
          JOIN route_shapes rs ON ST_Intersects(rs.geom, cg.geom)
        """
    ).bindparams(bindparam("fips", type_=ARRAY(String)))

    try:
        rows = db.execute(stmt, params).all()
    except Exception:  # noqa: BLE001
        logger.exception("existing-routes lookup for step3 failed")
        return {}

    out: dict[str, list[dict[str, Any]]] = {}
    seen: set[tuple[str, str]] = set()
    for r in rows:
        county = str(r.county_fips)
        key = (county, str(r.route_id))
        if key in seen:
            continue
        bucket = out.setdefault(county, [])
        if len(bucket) >= per_county_limit:
            continue
        seen.add(key)
        bucket.append({
            "route_id": r.route_id,
            "short_name": r.short_name,
            "long_name": r.long_name,
            "start_point": (
                [round(r.start_lat, 6), round(r.start_lon, 6)]
                if r.start_lat is not None and r.start_lon is not None
                else None
            ),
            "end_point": (
                [round(r.end_lat, 6), round(r.end_lon, 6)]
                if r.end_lat is not None and r.end_lon is not None
                else None
            ),
        })
    return out
