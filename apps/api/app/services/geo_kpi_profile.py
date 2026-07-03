"""Canonical operational KPI profile for the AI Insights track.

This module is the single source of truth for *operational* (non-LLM) KPIs at
every geography in scope: tract → county → state. It guarantees completeness
(every census tract in scope gets a profile, zero-filled when source rows are
missing) so the KPI Scores block can be fully scoped to a selected geography
without dropping to a statewide fallback.

Two source tables feed the profile, joined by ``geoid``:

* ``accessibility_findings`` — population, jobs reachable, jobs reachable share,
  median / min / transit / walking travel times.
* ``tract_metrics``         — the connectivity inputs (``coverage_500m_pct``,
  ``routes_serving_tract_count``, ``population_within_500m_count``,
  ``population_in_tract_count``).

Connectivity uses **only** stop coverage + route availability, but is computed
differently per level:

* **Tract**  — a per-tract blend of its own stop coverage and route count.
* **County / state** — *separate aggregate components* (each its own named,
  commented variable), then blended 50/50. The county/state value is **not** a
  population-weighted mean of the per-tract connectivity scores.

Jobs reachable share at county/state is recalculated from the aggregates
(``SUM(jobs_reachable) / SUM(population)``) rather than averaging the per-tract
shares — intentional per spec, since tract populations vary.
"""

from __future__ import annotations

import logging
import uuid
from typing import Any

from sqlalchemy import text
from sqlalchemy.orm import Session

from app.services.kpi_engine import population_weighted_accessibility_equity
from app.services.need_score import composite_need

logger = logging.getLogger(__name__)

TRACT_ROUTE_CAP = 8.0
COUNTY_ROUTE_CAP = 50.0
STATE_ROUTE_CAP = 1200.0

_STOP_COVERAGE_WEIGHT = 0.5
_ROUTE_AVAILABILITY_WEIGHT = 0.5

_NEED_SOCIOECONOMIC_WEIGHT = 0.3
_NEED_ACCESS_WEIGHT = 0.7
DEFAULT_NEED_SCORE = 25.0
_NEED_SERVED_MAX = 49.9


def _num(value: Any) -> float:
    """Coerce a possibly-``None``/``Decimal`` DB value to a plain float, default 0."""
    if value is None:
        return 0.0
    try:
        return float(value)
    except (TypeError, ValueError):
        return 0.0


def tract_need_score(
    *,
    population_need_index: Any = None,
    mobility_need_score: Any = None,
    health_burden_score: Any = None,
    jobs_reachable_share: Any = None,
    connectivity_score: Any = None,
    stops_in_tract_count: Any = None,
    routes_serving_tract_count: Any = None,
    cap_served: bool = True,
) -> float:
    """Tract Need / Demand score (0-100), zero-filled, never null.

    ``need = 0.3 × socioeconomic_need + 0.7 × access_deficit``, where

    * socioeconomic_need = ACS mobility + PLACES health composite (0-1). When a
      pre-computed ``population_need_index`` is supplied it is used directly;
      otherwise it is rebuilt from the raw ACS / PLACES components. Missing →
      zero-filled.
    * access_deficit = ``1 − jobs_reachable_share`` (0-1). When the accessibility
      input is **missing** the component is zero-filled to 0 (so it never
      inflates need); a present-but-zero jobs share is a genuine high deficit.
      When ``connectivity_score`` is supplied and equals 0 (no transit at all),
      access_deficit is forced to its maximum (1.0) so the dominant access term
      is fully activated.

    **GTFS service presence (binary).** When ``stops_in_tract_count`` and/or
    ``routes_serving_tract_count`` are supplied, a tract with **no GTFS service
    at all** (no stops AND no routes) has its mobility demand treated as fully
    unmet — ``access_deficit`` is forced to ``1.0`` so unserved tracts always
    score higher need. A tract that **has** service (at least one stop or route)
    has its final need capped to the lower half of the scale (``< 50%``, via
    ``score × 0.5`` clamped to ``_NEED_SERVED_MAX``), since existing transit
    already meets part of the demand; unserved tracts keep the full 0-100 range.
    This served-cap is a **tract-only** rule: county/state callers pass
    ``cap_served=False`` and simply aggregate the raw blend.

    If every input is missing or the formula resolves to zero, returns
    :data:`DEFAULT_NEED_SCORE` (25%) instead of 0% / N/A.
    """
    socioeconomic = population_need_index
    if socioeconomic is None:
        socioeconomic = composite_need(mobility_need_score, health_burden_score)
    socioeconomic = _num(socioeconomic)

    if jobs_reachable_share is None:
        access_deficit = 0.0
    else:
        access_deficit = max(0.0, 1.0 - _num(jobs_reachable_share))

    if connectivity_score is not None and _num(connectivity_score) == 0:
        access_deficit = 1.0  # no connectivity → worst-case access deficit

    # Binary GTFS-presence override: no stops AND no routes → fully unmet demand.
    has_service: bool | None = None
    if stops_in_tract_count is not None or routes_serving_tract_count is not None:
        has_service = (
            _num(stops_in_tract_count) > 0 or _num(routes_serving_tract_count) > 0
        )
        if not has_service:
            access_deficit = 1.0

    need_raw = (
        _NEED_SOCIOECONOMIC_WEIGHT * socioeconomic
        + _NEED_ACCESS_WEIGHT * access_deficit
    )
    score = round(need_raw * 100.0, 1)

    if cap_served and has_service:
        score = min(round(score * 0.5, 1), _NEED_SERVED_MAX)

    return score if score > 0 else DEFAULT_NEED_SCORE


def aggregate_need_score(tract_rows: list[dict[str, Any]]) -> float | None:
    """County/state Need = population-weighted mean of per-tract need scores.

    Each tract's score is computed via :func:`tract_need_score` with the
    tract-level served cap applied (so served tracts contribute a value < 50%),
    then averaged by population. Falls back to a simple mean when no population is
    present, and returns ``None`` for an empty set. Each row supplies
    ``population_need_index``, ``jobs_reachable_share``, ``stops``/``stops_in_tract_count``,
    ``routes``/``routes_serving_tract_count`` and ``population``.
    """
    total_w = 0.0
    weighted = 0.0
    scores: list[float] = []
    for r in tract_rows:
        score = tract_need_score(
            population_need_index=r.get("population_need_index"),
            mobility_need_score=r.get("mobility_need_score"),
            health_burden_score=r.get("health_burden_score"),
            jobs_reachable_share=r.get("jobs_reachable_share"),
            connectivity_score=r.get("connectivity_score"),
            stops_in_tract_count=r.get("stops_in_tract_count", r.get("stops")),
            routes_serving_tract_count=r.get(
                "routes_serving_tract_count", r.get("routes")
            ),
            cap_served=True,
        )
        scores.append(score)
        pop = _num(r.get("population"))
        if pop > 0:
            weighted += score * pop
            total_w += pop
    if total_w > 0:
        return round(weighted / total_w, 1)
    if scores:
        return round(sum(scores) / len(scores), 1)
    return None


def tract_connectivity_score(
    *,
    coverage_500m_pct: Any,
    routes_serving_tract_count: Any,
) -> dict[str, float]:
    """Per-tract connectivity (0-100) from this tract's own inputs only.

    ``coverage_500m_pct`` is a 0-1 fraction (share of tract population within
    500 m of a stop); ``routes_serving_tract_count`` is the number of distinct
    routes serving the tract.
    """
    tract_stop_coverage = max(0.0, min(1.0, _num(coverage_500m_pct))) * 100.0

    tract_route_availability = min(
        100.0, _num(routes_serving_tract_count) / TRACT_ROUTE_CAP * 100.0
    )

    connectivity_score = round(
        _STOP_COVERAGE_WEIGHT * tract_stop_coverage
        + _ROUTE_AVAILABILITY_WEIGHT * tract_route_availability,
        2,
    )
    return {
        "connectivity_score": connectivity_score,
        "stop_coverage": round(tract_stop_coverage, 2),
        "route_availability": round(tract_route_availability, 2),
    }


def aggregate_connectivity_score(
    tract_rows: list[dict[str, Any]],
    *,
    route_cap: float,
) -> dict[str, float]:
    """County/state connectivity from separate, commented aggregate components.

    Deliberately *not* a population-weighted mean of per-tract connectivity
    scores. ``county_stop_coverage`` and ``county_route_availability`` are kept
    as separate intermediate variables (and returned separately) for
    transparency and debugging.
    """
    pop_covered = sum(_num(r.get("population_within_500m_count")) for r in tract_rows)
    pop_total = sum(_num(r.get("population_in_tract_count")) for r in tract_rows)
    county_stop_coverage = min(1.0, (pop_covered / pop_total)) if pop_total > 0 else 0.0

    routes_total = sum(_num(r.get("routes_serving_tract_count")) for r in tract_rows)
    county_route_availability = min(100.0, routes_total / route_cap * 100.0)

    connectivity_score = round(
        _STOP_COVERAGE_WEIGHT * county_stop_coverage * 100.0
        + _ROUTE_AVAILABILITY_WEIGHT * county_route_availability,
        2,
    )
    return {
        "connectivity_score": connectivity_score,
        "stop_coverage": round(county_stop_coverage, 4),
        "route_availability": round(county_route_availability, 2),
        "population_within_500m_count": int(pop_covered),
        "population_in_tract_count": int(pop_total),
        "routes_serving_tract_count": int(routes_total),
    }


_TRACT_METRIC_FIELDS = (
    "population",
    "jobs_reachable",
    "jobs_reachable_share",
    "median_travel_time_min",
    "min_travel_time_min",
    "transit_travel_time_min",
    "walking_travel_time_min",
)


def normalize_tract_profile(row: dict[str, Any]) -> dict[str, Any]:
    """Build one complete tract profile, COALESCE-ing every metric to 0.

    ``row`` may merge fields from ``accessibility_findings`` and
    ``tract_metrics``; absent keys default to numeric 0 (never ``None`` / N/A).
    """
    profile: dict[str, Any] = {
        "geoid": row.get("geoid"),
        "county_fips": row.get("county_fips")
        or (str(row["geoid"])[:5] if row.get("geoid") else None),
    }
    for field in _TRACT_METRIC_FIELDS:
        profile[field] = _num(row.get(field))

    conn = tract_connectivity_score(
        coverage_500m_pct=row.get("coverage_500m_pct"),
        routes_serving_tract_count=row.get("routes_serving_tract_count"),
    )
    profile["connectivity_score"] = conn["connectivity_score"]
    profile["connectivity_stop_coverage"] = conn["stop_coverage"]
    profile["connectivity_route_availability"] = conn["route_availability"]

    profile["need_score"] = tract_need_score(
        population_need_index=row.get("population_need_index"),
        mobility_need_score=row.get("mobility_need_score"),
        health_burden_score=row.get("health_burden_score"),
        jobs_reachable_share=row.get("jobs_reachable_share"),
        connectivity_score=conn["connectivity_score"],
        stops_in_tract_count=row.get("stops_in_tract_count"),
        routes_serving_tract_count=row.get("routes_serving_tract_count"),
    )

    profile["population_within_500m_count"] = int(
        _num(row.get("population_within_500m_count"))
    )
    profile["population_in_tract_count"] = int(
        _num(row.get("population_in_tract_count"))
    )
    profile["routes_serving_tract_count"] = int(
        _num(row.get("routes_serving_tract_count"))
    )
    return profile


def _percentile_cont(values: list[float], q: float) -> float:
    """Linear-interpolation percentile (matches Postgres ``percentile_cont``)."""
    nums = sorted(v for v in values if v is not None)
    if not nums:
        return 0.0
    if len(nums) == 1:
        return float(nums[0])
    pos = q * (len(nums) - 1)
    lo = int(pos)
    hi = min(lo + 1, len(nums) - 1)
    frac = pos - lo
    return float(nums[lo] + (nums[hi] - nums[lo]) * frac)


def _pop_weighted_mean(
    rows: list[dict[str, Any]], field: str, *, only_positive: bool = False
) -> float:
    total_w = 0.0
    acc = 0.0
    for r in rows:
        value = _num(r.get(field))
        if only_positive and value <= 0:
            continue
        weight = _num(r.get("population"))
        total_w += weight
        acc += value * weight
    return round(acc / total_w, 2) if total_w > 0 else 0.0


def _rollup_operational(tract_profiles: list[dict[str, Any]]) -> dict[str, Any]:
    """Shared county/state operational aggregation (jobs share recalc rule)."""
    pop_total = sum(_num(p.get("population")) for p in tract_profiles)
    jobs_total = sum(_num(p.get("jobs_reachable")) for p in tract_profiles)

    jobs_reachable_share = (jobs_total / pop_total) if pop_total > 0 else 0.0

    median_values = [
        _num(p.get("median_travel_time_min"))
        for p in tract_profiles
        if _num(p.get("median_travel_time_min")) > 0
    ]
    min_values = [
        _num(p.get("min_travel_time_min"))
        for p in tract_profiles
        if _num(p.get("min_travel_time_min")) > 0
    ]

    need_score = _pop_weighted_mean(tract_profiles, "need_score")
    if need_score <= 0:
        need_score = DEFAULT_NEED_SCORE

    return {
        "tract_count": len(tract_profiles),
        "population": int(pop_total),
        "jobs_reachable": int(jobs_total),
        "jobs_reachable_share": round(jobs_reachable_share, 4),
        "need_score": round(need_score, 1),
        "median_travel_time_min": round(_percentile_cont(median_values, 0.5), 2),
        "min_travel_time_min": round(min(min_values), 2) if min_values else 0.0,
        "transit_travel_time_min": _pop_weighted_mean(
            tract_profiles, "transit_travel_time_min", only_positive=True
        ),
        "walking_travel_time_min": _pop_weighted_mean(
            tract_profiles, "walking_travel_time_min"
        ),
    }


def county_accessibility_equity(tract_profiles: list[dict[str, Any]]) -> float | None:
    """Population-weighted accessibility disparity across tracts in one county."""
    pairs: list[tuple[float, float]] = []
    for p in tract_profiles:
        pop = _num(p.get("population") or p.get("population_in_tract_count"))
        if pop <= 0:
            continue
        jobs = p.get("jobs_reachable_share")
        if jobs is not None:
            pairs.append((_num(jobs), pop))
            continue
        conn = p.get("connectivity_score")
        if conn is not None:
            pairs.append((_num(conn) / 100.0, pop))
    score, _ = population_weighted_accessibility_equity(pairs)
    return score


def rollup_county(tract_profiles: list[dict[str, Any]]) -> dict[str, Any]:
    """Aggregate a county's tract profiles into one county profile."""
    profile = _rollup_operational(tract_profiles)
    conn = aggregate_connectivity_score(tract_profiles, route_cap=COUNTY_ROUTE_CAP)
    profile["connectivity_score"] = conn["connectivity_score"]
    profile["county_stop_coverage"] = conn["stop_coverage"]
    profile["county_route_availability"] = conn["route_availability"]
    profile["connectivity_inputs"] = {
        "population_within_500m_count": conn["population_within_500m_count"],
        "population_in_tract_count": conn["population_in_tract_count"],
        "routes_serving_tract_count": conn["routes_serving_tract_count"],
    }
    return profile


def rollup_state(tract_profiles: list[dict[str, Any]]) -> dict[str, Any]:
    """Aggregate every tract profile in the state into one state profile."""
    profile = _rollup_operational(tract_profiles)
    conn = aggregate_connectivity_score(tract_profiles, route_cap=STATE_ROUTE_CAP)
    profile["connectivity_score"] = conn["connectivity_score"]
    profile["state_stop_coverage"] = conn["stop_coverage"]
    profile["state_route_availability"] = conn["route_availability"]
    profile["connectivity_inputs"] = {
        "population_within_500m_count": conn["population_within_500m_count"],
        "population_in_tract_count": conn["population_in_tract_count"],
        "routes_serving_tract_count": conn["routes_serving_tract_count"],
    }
    return profile


def county_tract_summary(
    tract_profiles: list[dict[str, Any]], *, top_n: int = 3
) -> dict[str, Any]:
    """Top / bottom tracts (by connectivity) + summary stats for a county.

    Used purely as *input context* for county narratives — tracts never get
    their own AI insights.
    """
    ranked = sorted(
        tract_profiles,
        key=lambda p: _num(p.get("connectivity_score")),
        reverse=True,
    )

    def _slim(p: dict[str, Any]) -> dict[str, Any]:
        return {
            "geoid": p.get("geoid"),
            "connectivity_score": p.get("connectivity_score"),
            "jobs_reachable_share": p.get("jobs_reachable_share"),
            "median_travel_time_min": p.get("median_travel_time_min"),
            "population": p.get("population"),
        }

    conn_values = [_num(p.get("connectivity_score")) for p in tract_profiles]
    return {
        "tract_count": len(tract_profiles),
        "top_tracts": [_slim(p) for p in ranked[:top_n]],
        "bottom_tracts": [_slim(p) for p in ranked[-top_n:][::-1]],
        "median_connectivity": round(_percentile_cont(conn_values, 0.5), 2),
        "min_connectivity": round(min(conn_values), 2) if conn_values else 0.0,
        "max_connectivity": round(max(conn_values), 2) if conn_values else 0.0,
    }


def _load_tract_rows(
    db: Session,
    *,
    accessibility_run_id: uuid.UUID | None,
    analysis_run_id: uuid.UUID | None,
    state_fips: str,
) -> list[dict[str, Any]]:
    """Merge accessibility_findings + tract_metrics rows for every tract in scope.

    Completeness: every census tract in ``state_fips`` is listed; tracts absent
    from either source table are zero-filled (LEFT JOINs from census_geographies).
    """
    state_fips = state_fips.zfill(2)
    rows = db.execute(
        text(
            """
            SELECT cg.geoid AS geoid,
                   LEFT(cg.geoid, 5) AS county_fips,
                   af.population AS population,
                   af.jobs_reachable AS jobs_reachable,
                   af.jobs_reachable_share AS jobs_reachable_share,
                   af.median_travel_time_min AS median_travel_time_min,
                   af.min_travel_time_min AS min_travel_time_min,
                   af.transit_travel_time_min AS transit_travel_time_min,
                   af.walking_travel_time_min AS walking_travel_time_min,
                   tm.coverage_500m_pct AS coverage_500m_pct,
                   tm.routes_serving_tract_count AS routes_serving_tract_count,
                   tm.stops_in_tract_count AS stops_in_tract_count,
                   tm.population_within_500m_count AS population_within_500m_count,
                   tm.population_in_tract_count AS population_in_tract_count,
                   tm.population_need_index AS population_need_index,
                   (
                     SELECT ci.mobility_need_score
                       FROM census_indicators ci
                      WHERE ci.census_geography_id = cg.id
                      ORDER BY ci.vintage DESC
                      LIMIT 1
                   ) AS mobility_need_score,
                   (
                     SELECT hi.health_burden_score
                       FROM health_indicators hi
                      WHERE hi.census_geography_id = cg.id
                      LIMIT 1
                   ) AS health_burden_score
              FROM census_geographies cg
              LEFT JOIN accessibility_findings af
                ON af.geoid = cg.geoid
               AND af.accessibility_run_id = :acc_id
              LEFT JOIN tract_metrics tm
                ON tm.geoid = cg.geoid
               AND tm.analysis_run_id = :analysis_id
             WHERE cg.geo_type = 'tract'
               AND cg.state_fips = :state_fips
            """
        ),
        {
            "acc_id": accessibility_run_id,
            "analysis_id": analysis_run_id,
            "state_fips": state_fips,
        },
    ).mappings().all()
    return [dict(r) for r in rows]


def build_profiles_for_run(
    db: Session,
    *,
    accessibility_run_id: uuid.UUID | None,
    analysis_run_id: uuid.UUID | None,
    state_fips: str,
) -> dict[str, Any]:
    """Build complete tract / county / state operational KPI profiles for a run.

    Returns ``{"state": {...}, "counties": {fips: {...}}, "tract_summaries":
    {fips: {...}}, "meta": {...}}``. Per-tract profiles are summarized (top/bottom
    + stats) rather than emitted in full to keep the snapshot compact.
    """
    raw_rows = _load_tract_rows(
        db,
        accessibility_run_id=accessibility_run_id,
        analysis_run_id=analysis_run_id,
        state_fips=state_fips,
    )
    tract_profiles = [normalize_tract_profile(r) for r in raw_rows]

    by_county: dict[str, list[dict[str, Any]]] = {}
    for p in tract_profiles:
        county = p.get("county_fips")
        if county:
            by_county.setdefault(county, []).append(p)

    counties = {fips: rollup_county(rows) for fips, rows in by_county.items()}
    tract_summaries = {
        fips: county_tract_summary(rows) for fips, rows in by_county.items()
    }
    state = rollup_state(tract_profiles)

    return {
        "state": state,
        "counties": counties,
        "tract_summaries": tract_summaries,
        "meta": {
            "state_fips": state_fips.zfill(2),
            "accessibility_run_id": (
                str(accessibility_run_id) if accessibility_run_id else None
            ),
            "analysis_run_id": str(analysis_run_id) if analysis_run_id else None,
            "tract_count": len(tract_profiles),
            "county_count": len(counties),
            "route_caps": {
                "tract": TRACT_ROUTE_CAP,
                "county": COUNTY_ROUTE_CAP,
                "state": STATE_ROUTE_CAP,
            },
        },
    }
