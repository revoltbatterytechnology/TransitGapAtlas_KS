"""AI5 - planning recommendations driven by corridor coverage shortfalls.

This module fires only on the secondary route-buffer planning KPI. The
official OSM travel-time connectivity score is **never** used as a
trigger here - the two metrics answer different questions and the
official metric remains the truth metric for cross-region benchmarking.

For each county whose service-corridor planning score OR critical-
infrastructure score falls below the threshold, we write one
``Insight`` row per county with:

* The list of unreachable planning destinations (universities,
  government, cities, grocery) inside the corridor.
* The list of unreachable critical facilities (hospitals, emergency).
* The nearest GTFS route (by shape) to each missed POI to ground
  "extend route X" / "add stop near (lat, lon)" recommendations.
* When ``OPENAI_API_KEY`` is set, a short GPT narrative ranking the
  candidates by population impact.
"""

from __future__ import annotations

import json
import logging
import uuid
from typing import Any

import httpx
from sqlalchemy import text
from sqlalchemy.orm import Session

from app.config import get_settings
from app.db import models
from app.services.corridor_coverage import CorridorCoverageResult, CountyCoverage

logger = logging.getLogger(__name__)

_KNN_SHAPE_CANDIDATES = 150

_KNN_MAX_DISTANCE_M = 50_000


def _shape_feed_clause(
    feed_import_id: uuid.UUID | None,
) -> tuple[str, dict[str, Any]]:
    if feed_import_id is not None:
        return "AND s.feed_import_id = :feed_import_id", {
            "feed_import_id": feed_import_id
        }
    return "", {}


def _nearest_routes_for_points(
    db: Session,
    *,
    points: list[tuple[str, float, float]],
    feed_import_id: uuid.UUID | None,
) -> dict[str, tuple[str | None, float | None]]:
    """Return nearest ``(route_id, distance_m)`` for each ``(poi_key, lat, lon)``."""
    if not points:
        return {}

    feed_clause, feed_params = _shape_feed_clause(feed_import_id)
    keys = [p[0] for p in points]
    lats = [p[1] for p in points]
    lons = [p[2] for p in points]

    knn_sql = f"""
            WITH pois AS (
                SELECT *
                  FROM unnest(
                           CAST(:keys AS text[]),
                           CAST(:lats AS float8[]),
                           CAST(:lons AS float8[])
                       ) AS t(poi_key, lat, lon)
            )
            SELECT p.poi_key,
                   nr.route_id,
                   nr.distance_m
              FROM pois p
              CROSS JOIN LATERAL (
                  WITH candidates AS (
                      SELECT r.route_id,
                             ST_Distance(
                                 s.geom::geography,
                                 ST_SetSRID(ST_MakePoint(p.lon, p.lat), 4326)::geography
                             ) AS distance_m
                        FROM shapes s
                        JOIN trips t
                          ON t.feed_id = s.feed_id
                         AND t.feed_import_id = s.feed_import_id
                         AND t.shape_id = s.shape_id
                        JOIN routes r
                          ON r.feed_id = t.feed_id
                         AND r.feed_import_id = t.feed_import_id
                         AND r.route_id = t.route_id
                       WHERE s.geom IS NOT NULL
                         AND ST_DWithin(
                                 s.geom::geography,
                                 ST_SetSRID(ST_MakePoint(p.lon, p.lat), 4326)::geography,
                                 :max_distance_m
                             )
                         {feed_clause}
                       ORDER BY s.geom <-> ST_SetSRID(ST_MakePoint(p.lon, p.lat), 4326)
                       LIMIT :k_candidates
                  )
                  SELECT route_id,
                         MIN(distance_m) AS distance_m
                    FROM candidates
                   GROUP BY route_id
                   ORDER BY MIN(distance_m)
                   LIMIT 1
              ) nr
            """
    knn_params = {
        "keys": keys,
        "lats": lats,
        "lons": lons,
        "k_candidates": _KNN_SHAPE_CANDIDATES,
        "max_distance_m": _KNN_MAX_DISTANCE_M,
        **feed_params,
    }

    from app.services.insights_data_prep import explain_spatial_query

    explain_spatial_query(db, knn_sql, knn_params, label="nearest_routes_knn")

    rows = db.execute(text(knn_sql), knn_params).all()

    out: dict[str, tuple[str | None, float | None]] = {}
    for poi_key, route_id, distance_m in rows:
        out[str(poi_key)] = (
            route_id,
            float(distance_m) if distance_m is not None else None,
        )
    return out


def _suggest_action(distance_m: float | None) -> str:
    if distance_m is None:
        return "new_route_or_dial_a_ride"
    if distance_m < 800:
        return "add_stop_near_destination"
    if distance_m < 1500:
        return "extend_existing_route"
    return "new_route_or_dial_a_ride"


def _poi_key(*, county_fips: str, kind: str, index: int) -> str:
    return f"{county_fips}:{kind}:{index}"


def _collect_poi_points(
    candidates: list[CountyCoverage],
) -> list[tuple[str, float, float]]:
    points: list[tuple[str, float, float]] = []
    for county in candidates:
        for idx, dest in enumerate(county.unreachable_destinations[:8]):
            points.append(
                (
                    _poi_key(
                        county_fips=county.county_fips,
                        kind="plan",
                        index=idx,
                    ),
                    float(dest["lat"]),
                    float(dest["lon"]),
                )
            )
        for idx, facility in enumerate(county.critical_unreachable[:8]):
            points.append(
                (
                    _poi_key(
                        county_fips=county.county_fips,
                        kind="crit",
                        index=idx,
                    ),
                    float(facility["lat"]),
                    float(facility["lon"]),
                )
            )
    return points


def _enrich_poi(
    poi: dict[str, Any],
    *,
    county_fips: str,
    kind: str,
    index: int,
    route_lookup: dict[str, tuple[str | None, float | None]],
) -> dict[str, Any]:
    key = _poi_key(county_fips=county_fips, kind=kind, index=index)
    route_id, dist = route_lookup.get(key, (None, None))
    return {
        **poi,
        "nearest_route_id": route_id,
        "nearest_route_distance_m": dist,
        "suggested_action": _suggest_action(dist),
    }


def _county_payload(
    county: CountyCoverage,
    *,
    route_lookup: dict[str, tuple[str | None, float | None]],
) -> dict[str, Any]:
    unreachable_with_routes = [
        _enrich_poi(
            dest,
            county_fips=county.county_fips,
            kind="plan",
            index=idx,
            route_lookup=route_lookup,
        )
        for idx, dest in enumerate(county.unreachable_destinations[:8])
    ]
    critical_with_routes = [
        _enrich_poi(
            facility,
            county_fips=county.county_fips,
            kind="crit",
            index=idx,
            route_lookup=route_lookup,
        )
        for idx, facility in enumerate(county.critical_unreachable[:8])
    ]

    return {
        "county_fips": county.county_fips,
        "planning_score": county.score,
        "critical_score": county.critical_score,
        "unreachable_destinations": unreachable_with_routes,
        "unreachable_critical": critical_with_routes,
    }


def _format_body(payload: dict[str, Any]) -> str:
    lines = [
        f"County {payload['county_fips']}: planning score "
        f"{payload['planning_score']:.1f}, critical score "
        f"{(payload['critical_score'] if payload['critical_score'] is not None else 'n/a')}.",
    ]
    if payload["unreachable_destinations"]:
        lines.append("Unreachable planning destinations:")
        for d in payload["unreachable_destinations"]:
            dist = d.get("nearest_route_distance_m")
            dist_label = f"{dist:.0f} m" if dist is not None else "no nearby route"
            lines.append(
                f"  - {d.get('type')}: {d.get('name') or '(unnamed)'}"
                f"  (nearest route {d.get('nearest_route_id') or 'n/a'} at {dist_label};"
                f" action: {d.get('suggested_action')})"
            )
    if payload["unreachable_critical"]:
        lines.append("Unreachable critical infrastructure:")
        for d in payload["unreachable_critical"]:
            dist = d.get("nearest_route_distance_m")
            dist_label = f"{dist:.0f} m" if dist is not None else "no nearby route"
            lines.append(
                f"  - {d.get('type')}: {d.get('name') or '(unnamed)'}"
                f"  (nearest route {d.get('nearest_route_id') or 'n/a'} at {dist_label};"
                f" action: {d.get('suggested_action')})"
            )
    return "\n".join(lines)


def _maybe_llm_overview(
    payloads: list[dict[str, Any]], *, model_label: str | None
) -> str | None:
    settings = get_settings()
    if not settings.openai_api_key or not payloads:
        return None
    system = (
        "You are a transit planner. The supplied counties have low service "
        "corridor coverage. Rank the top 5 candidate interventions by likely "
        "population impact. Refer ONLY to specific destination ids, route ids, "
        "or county_fips from the payload. Keep the response under 10 sentences."
    )
    try:
        with httpx.Client(timeout=30) as client:
            resp = client.post(
                "https://api.openai.com/v1/chat/completions",
                headers={
                    "Authorization": f"Bearer {settings.openai_api_key}",
                    "Content-Type": "application/json",
                },
                json={
                    "model": model_label or settings.llm_model,
                    "temperature": 0.1,
                    "messages": [
                        {"role": "system", "content": system},
                        {"role": "user", "content": json.dumps({"counties": payloads})},
                    ],
                },
            )
        if resp.status_code != 200:
            return None
        body = (resp.json()["choices"][0]["message"]["content"] or "").strip()
        return body or None
    except Exception:
        logger.exception("AI5 LLM overview failed")
        return None


def run_corridor_recommendations(
    db: Session,
    *,
    llm_insight_run_id: uuid.UUID,
    state_fips: str,
    corridor_result: CorridorCoverageResult,
    feed_import_id: uuid.UUID | None,
    model_label: str | None = None,
    low_score_threshold: float = 40.0,
) -> list[models.Insight]:
    """Write planning recommendation insights for low-coverage counties.

    Returns the list of inserted ``Insight`` rows.
    """
    candidates = [
        c
        for c in corridor_result.by_county
        if (c.score is not None and c.score < low_score_threshold)
        or (c.critical_score is not None and c.critical_score < low_score_threshold)
    ]
    if not candidates:
        return []

    route_lookup = _nearest_routes_for_points(
        db,
        points=_collect_poi_points(candidates),
        feed_import_id=feed_import_id,
    )

    payloads: list[dict[str, Any]] = []
    inserted: list[models.Insight] = []
    for county in candidates:
        payload = _county_payload(county, route_lookup=route_lookup)
        payloads.append(payload)
        insight = models.Insight(
            llm_insight_run_id=llm_insight_run_id,
            title=(
                f"Corridor coverage recommendation - county {county.county_fips}"
            ),
            body=_format_body(payload),
            severity=(
                "error"
                if (county.score is not None and county.score < 25)
                or (county.critical_score is not None and county.critical_score < 25)
                else "warn"
            ),
            citations={
                "kind": "corridor_coverage_recommendation",
                "module": "ai5",
                "county_fips": county.county_fips,
                "state_fips": state_fips,
                "planning_score": county.score,
                "critical_score": county.critical_score,
                "unreachable_destinations": payload["unreachable_destinations"],
                "unreachable_critical": payload["unreachable_critical"],
            },
        )
        db.add(insight)
        inserted.append(insight)

    overview = _maybe_llm_overview(payloads, model_label=model_label)
    if overview:
        overview_row = models.Insight(
            llm_insight_run_id=llm_insight_run_id,
            title="Corridor coverage - prioritized actions",
            body=overview,
            severity="info",
            citations={
                "kind": "corridor_coverage_overview",
                "module": "ai5",
                "state_fips": state_fips,
                "county_fips_list": [c.county_fips for c in candidates],
            },
        )
        db.add(overview_row)
        inserted.append(overview_row)
    return inserted
