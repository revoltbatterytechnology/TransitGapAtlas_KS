"""Derive tract metric scores from persisted operational source columns."""

from __future__ import annotations

import json
import logging
import uuid
from datetime import UTC, datetime
from typing import Any

from sqlalchemy import text
from sqlalchemy.orm import Session

from app.db import models

from app.services.frequency_metrics import (
    compute_tract_frequency_scores,
    tract_frequency_score,
)
from app.services.geo_kpi_profile import tract_connectivity_score
from app.services.need_score import composite_need

logger = logging.getLogger(__name__)

DERIVE_VERSION = "tract_metrics.v3"


def _pct_score(pct: float) -> float:
    """Map a coverage percentage (0-100) to a 0-100 score via breakpoints.

    Mirrors the frequency headway breakpoints but in the positive direction:
    higher coverage = higher score. Interpolates linearly between breakpoints.
    Breakpoints: ≥80→100, ≥60→85, ≥40→60, ≥20→30, <10→0.
    """
    breakpoints = [(80.0, 100.0), (60.0, 85.0), (40.0, 60.0), (20.0, 30.0), (10.0, 0.0)]
    if pct >= breakpoints[0][0]:
        return 100.0
    if pct <= breakpoints[-1][0]:
        return 0.0
    for (x0, y0), (x1, y1) in zip(breakpoints, breakpoints[1:]):
        if x1 <= pct <= x0:
            ratio = (x0 - pct) / (x0 - x1)
            return round(y0 + ratio * (y1 - y0), 1)
    return 0.0


def _median_peak_headway_from_grid(freq: dict[str, Any] | None) -> float | None:
    if not freq:
        return None
    peak_hours = [6, 7, 8]
    headways: list[float] = []
    for dow in ("Mon", "Tue", "Wed", "Thu", "Fri"):
        day = freq.get(dow) or {}
        counts = [int(day.get(str(h), 0) or 0) for h in peak_hours]
        total = sum(counts)
        if total >= 2:
            headways.append(180.0 / max(total - 1, 1))
    if not headways:
        return None
    headways.sort()
    mid = len(headways) // 2
    return headways[mid] if len(headways) % 2 else (headways[mid - 1] + headways[mid]) / 2


def derive_tract_metrics_for_run(
    db: Session,
    *,
    state_fips: str,
    analysis_run_id: Any,
) -> int:
    import time
    state_fips = state_fips.zfill(2)
    logger.info(
        "tract_metrics derive START run_id=%s state_fips=%s version=%s",
        analysis_run_id, state_fips, DERIVE_VERSION,
    )
    t_start = time.monotonic()
    rows = db.execute(
        text(
            """
            SELECT tm.id, tm.geoid,
                   tm.population_in_tract_count,
                   tm.population_within_500m_count,
                   tm.routes_serving_tract_count,
                   tm.stops_in_tract_count,
                   tm.weekday_trip_departures_count,
                   tm.nearest_stop_distance_m,
                   tm.jobs_reachable_count,
                   tm.jobs_total_in_scope_count,
                   tm.frequency_by_dow_hour,
                   ci.mobility_need_score,
                   hi.health_burden_score,
                   (af.metrics->>'transit_connectivity_score')::float
                       AS acc_transit_connectivity_score
              FROM tract_metrics tm
              LEFT JOIN census_geographies cg
                ON cg.geoid = tm.geoid AND cg.state_fips = tm.state_fips AND cg.geo_type = 'tract'
              LEFT JOIN census_indicators ci ON ci.census_geography_id = cg.id
              LEFT JOIN health_indicators hi ON hi.census_geography_id = cg.id
              LEFT JOIN accessibility_findings af
                ON af.accessibility_run_id = tm.accessibility_run_id
               AND af.geoid = tm.geoid
             WHERE tm.state_fips = :state_fips
               AND tm.analysis_run_id = :run_id
            """
        ),
        {"state_fips": state_fips, "run_id": analysis_run_id},
    ).mappings().all()

    run = db.get(models.AnalysisRun, analysis_run_id)
    run_params = run.params or {} if run is not None else {}
    raw_import_id = run_params.get("feed_import_id")
    freq_feed_import_id = uuid.UUID(raw_import_id) if raw_import_id else None
    freq_vintage = int(run_params.get("demographics_vintage") or 2022)
    try:
        tract_freq = compute_tract_frequency_scores(
            db,
            state_fips=state_fips,
            feed_import_id=freq_feed_import_id,
            vintage=freq_vintage,
        )
    except Exception:  # noqa: BLE001
        logger.exception("tract_metrics derive: stop-level frequency aggregation failed")
        tract_freq = {}
    logger.info(
        "tract_metrics derive: stop-level frequency for %s tracts (feed_import=%s)",
        len(tract_freq), freq_feed_import_id,
    )

    total = len(rows)
    logger.info("tract_metrics derive loaded %s tract_metrics rows", total)
    if total == 0:
        logger.warning(
            "tract_metrics derive run_id=%s: 0 rows to derive — "
            "compute step may have written 0 rows (check for state_fips mismatch or empty gap_findings)",
            analysis_run_id,
        )

    state_max_stops = max(
        (int(r["stops_in_tract_count"] or 0) for r in rows), default=0
    )
    state_max_routes = max(
        (int(r["routes_serving_tract_count"] or 0) for r in rows), default=0
    )

    now = datetime.now(UTC)
    updated = 0
    for row in rows:
        pop = int(row["population_in_tract_count"] or 0)
        pop500 = int(row["population_within_500m_count"] or 0)
        coverage_500m = min(1.0, pop500 / pop) if pop > 0 else 0.0

        stops_in_tract = int(row["stops_in_tract_count"] or 0)
        weekday_departures = int(row["weekday_trip_departures_count"] or 0)
        stop_freq = tract_freq.get(str(row["geoid"]))
        if stops_in_tract == 0:
            avg_headway = None
            frequency_score = None
        else:
            if stop_freq is not None:
                avg_headway = stop_freq["avg_headway_min"]
            else:
                freq_raw = row["frequency_by_dow_hour"]
                if isinstance(freq_raw, str):
                    freq = json.loads(freq_raw)
                else:
                    freq = freq_raw
                avg_headway = _median_peak_headway_from_grid(freq)
            frequency_score = tract_frequency_score(
                departure_count=weekday_departures, avg_headway_min=avg_headway
            )
            if weekday_departures <= 2:
                avg_headway = None

        jobs_reach = row["jobs_reachable_count"]
        jobs_total = row["jobs_total_in_scope_count"]
        if jobs_total and int(jobs_total) > 0 and jobs_reach is not None:
            raw_pct = min(100.0, 100.0 * float(jobs_reach) / float(jobs_total))
        else:
            raw_pct = coverage_500m * 100.0
        refined_pct = raw_pct * coverage_500m
        coverage_score = _pct_score(refined_pct)

        connectivity_score = tract_connectivity_score(
            coverage_500m_pct=coverage_500m,
            routes_serving_tract_count=row.get("routes_serving_tract_count"),
        )["connectivity_score"]

        acc_transit_conn = row.get("acc_transit_connectivity_score")
        routes_serving = int(row["routes_serving_tract_count"] or 0)
        if stops_in_tract == 0 and routes_serving == 0:
            transit_connectivity_score = 0.0
        elif acc_transit_conn is not None:
            transit_connectivity_score = float(acc_transit_conn)
        else:
            stops_norm = stops_in_tract / max(state_max_stops, 1)
            routes_norm = routes_serving / max(state_max_routes, 1)
            transit_connectivity_score = min(
                100.0, (0.4 * stops_norm + 0.6 * routes_norm) * 100.0
            )

        need = row.get("mobility_need_score")
        health = row.get("health_burden_score")
        population_need_index = composite_need(need, health)

        nearest_m = row.get("nearest_stop_distance_m")
        first_last_mile_km = float(nearest_m) / 1000.0 if nearest_m is not None else None

        db.execute(
            text(
                """
                UPDATE tract_metrics
                   SET coverage_500m_pct = :coverage_500m_pct,
                       avg_headway_min = :avg_headway_min,
                       frequency_score = :frequency_score,
                       coverage_score = :coverage_score,
                       connectivity_score = :connectivity_score,
                       transit_connectivity_score = :transit_connectivity_score,
                       population_need_index = :population_need_index,
                       first_last_mile_km = :first_last_mile_km,
                       derived_at = :derived_at,
                       derive_version = :derive_version
                 WHERE id = :id
                """
            ),
            {
                "id": row["id"],
                "coverage_500m_pct": coverage_500m,
                "avg_headway_min": avg_headway,
                "frequency_score": frequency_score,
                "coverage_score": coverage_score,
                "connectivity_score": connectivity_score,
                "transit_connectivity_score": transit_connectivity_score,
                "population_need_index": population_need_index,
                "first_last_mile_km": first_last_mile_km,
                "derived_at": now,
                "derive_version": DERIVE_VERSION,
            },
        )
        updated += 1
    db.commit()
    elapsed = time.monotonic() - t_start
    logger.info(
        "tract_metrics derive DONE run_id=%s updated=%s elapsed=%.1fs",
        analysis_run_id, updated, elapsed,
    )
    return updated
