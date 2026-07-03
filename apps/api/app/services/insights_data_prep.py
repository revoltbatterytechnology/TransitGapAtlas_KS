"""Deterministic analytical data layer for the AI insight pipeline.

Everything the LLM stages later *interpret* is computed here, in Python/SQL —
ranking, clustering, percentiles, the county adjacency graph, quintiles. The
LLM never performs any of these operations.

Six datasets are produced (see :func:`prepare_insight_datasets`):

* ``county_rankings``      — per-county composite/connectivity/frequency/
                             accessibility/equity/need scores, already ranked.
* ``risk_clusters``        — rule-based critical-risk clusters.
* ``neighbor_clusters``    — county adjacency graph + multi-county failure regions.
* ``equity_quintiles``     — statewide Q1–Q5 service-equity distribution.
* ``destination_failures`` — unreachable destinations grounded to nearest route.
* ``anomaly_summary``      — GTFS anomaly groups.

Every list-shaped dataset is capped to :data:`TOP_N_DEFAULT` highest-priority
items via :func:`cap_with_aggregate`; the remainder is summarized into an
``aggregate`` block (never silently dropped). Each kept item carries an integer
``rank`` so the LLM cannot reorder it.
"""

from __future__ import annotations

import logging
import os
import time
import uuid
from concurrent.futures import ThreadPoolExecutor, as_completed
from typing import Any, Callable, Iterable

from sqlalchemy import text
from sqlalchemy.orm import Session

from app.db.session import SessionLocal
from app.services.analytics_rollups import county_tract_metric_rollup
from app.services.corridor_coverage import CorridorCoverageResult
from app.services.county_scores import CountyRollup

logger = logging.getLogger(__name__)

TOP_N_DEFAULT = 15


def _explain_analyze_enabled() -> bool:
    return os.getenv("INSIGHTS_EXPLAIN_ANALYZE", "").strip().lower() in {"1", "true", "yes"}


def explain_spatial_query(
    db: Session,
    sql: str,
    params: dict[str, Any] | None = None,
    *,
    label: str = "",
    run_log: Any = None,
) -> None:
    """Log ``EXPLAIN ANALYZE`` output for a spatial query when enabled.

    Gated behind ``INSIGHTS_EXPLAIN_ANALYZE=1`` so it never runs in normal
    operation. Used to verify GiST index usage (no sequential scans) on the KNN
    and adjacency queries during tuning.
    """
    if not _explain_analyze_enabled():
        return
    try:
        rows = db.execute(text(f"EXPLAIN ANALYZE {sql}"), params or {}).all()
        plan = "\n".join(str(r[0]) for r in rows)
        index_used = "Index Scan" in plan or "Bitmap Index Scan" in plan
        msg = f"EXPLAIN ANALYZE [{label}] index_used={index_used}"
        logger.info("%s\n%s", msg, plan)
        if run_log is not None:
            run_log.info("explain_analyze", msg, {"label": label, "index_used": index_used})
    except Exception:  # noqa: BLE001
        logger.exception("EXPLAIN ANALYZE failed for %s", label)


def _elapsed_ms(start: float) -> int:
    return int((time.perf_counter() - start) * 1000)

# Severity ladder shared across datasets so medians are comparable.
_SEVERITY_RANK = {"normal": 1, "elevated": 2, "critical": 3, "error": 3, "warn": 2, "info": 1}

# Destination types whose inaccessibility is treated as most severe.
_DESTINATION_SEVERITY = {
    "hospital": 3,
    "police": 3,
    "fire_station": 3,
    "ambulance_station": 3,
    "university": 2,
    "university_building": 2,
    "government": 2,
    "city": 1,
    "grocery": 1,
    "health_social": 2,
}

_CRITICAL_DESTINATION_TYPES = frozenset(
    {"hospital", "police", "fire_station", "ambulance_station"}
)


# ---------------------------------------------------------------------------
# Small statistical helpers (deterministic; the LLM does none of this).
# ---------------------------------------------------------------------------


def _clamp01(value: float) -> float:
    return max(0.0, min(1.0, value))


def _median(values: list[float]) -> float | None:
    nums = sorted(v for v in values if v is not None)
    if not nums:
        return None
    mid = len(nums) // 2
    if len(nums) % 2:
        return round(float(nums[mid]), 2)
    return round((nums[mid - 1] + nums[mid]) / 2.0, 2)


def _percentile(values: Iterable[float | None], q: float) -> float | None:
    nums = sorted(v for v in values if v is not None)
    if not nums:
        return None
    if len(nums) == 1:
        return float(nums[0])
    pos = q * (len(nums) - 1)
    lo = int(pos)
    hi = min(lo + 1, len(nums) - 1)
    frac = pos - lo
    return float(nums[lo] + (nums[hi] - nums[lo]) * frac)


def cap_with_aggregate(
    records: list[dict[str, Any]],
    *,
    n: int = TOP_N_DEFAULT,
    pop_field: str = "population_at_risk",
    tail_extra: Callable[[list[dict[str, Any]]], dict[str, Any]] | None = None,
) -> dict[str, Any]:
    """Split a *pre-sorted* record list into top-``n`` items + an aggregate tail.

    ``records`` MUST already be ordered by descending priority. Each kept item
    gets a 1-based ``rank``. The tail is summarized, never dropped.
    """
    for i, rec in enumerate(records):
        rec["rank"] = i + 1
    top = records[:n]
    tail = records[n:]
    aggregate: dict[str, Any] = {
        "tail_count": len(tail),
        f"tail_{pop_field}": int(sum(r.get(pop_field) or 0 for r in tail)),
    }
    sev_ranks = [r.get("severity_rank") for r in tail if r.get("severity_rank") is not None]
    aggregate["tail_median_severity_rank"] = _median(sev_ranks) if sev_ranks else None
    if tail_extra is not None:
        aggregate.update(tail_extra(tail))
    return {"items": top, "aggregate": aggregate}


# ---------------------------------------------------------------------------
# 1. county_rankings
# ---------------------------------------------------------------------------


def _county_severity(composite: float | None, population_at_risk: int) -> tuple[str, int]:
    if composite is not None and composite < 25:
        sev = "critical"
    elif (composite is not None and composite < 40) or population_at_risk >= 50_000:
        sev = "elevated"
    else:
        sev = "normal"
    return sev, _SEVERITY_RANK[sev]


def _equity_score(county: CountyRollup) -> float | None:
    """Deterministic 0-100 equity proxy (higher = more equitable)."""
    parts: list[tuple[float, float]] = []
    if county.underserved_share is not None:
        parts.append((_clamp01(county.underserved_share), 0.5))
    if county.pct_below_poverty is not None:
        parts.append((_clamp01(county.pct_below_poverty), 0.3))
    need = (
        county.average_composite_need
        if county.average_composite_need is not None
        else county.average_mobility_need
    )
    if need is not None:
        parts.append((_clamp01(need), 0.2))
    if not parts:
        return None
    risk = sum(v * w for v, w in parts) / sum(w for _, w in parts)
    return round((1.0 - risk) * 100.0, 1)


def _composite_score(components: dict[str, float | None]) -> float | None:
    """Weighted mean of available 0-100 service components (higher = better)."""
    weights = {
        "connectivity_score": 0.30,
        "frequency_score": 0.20,
        "accessibility_score": 0.20,
        "equity_score": 0.15,
        "need_inverse_score": 0.15,
    }
    num = 0.0
    den = 0.0
    for key, weight in weights.items():
        value = components.get(key)
        if value is None:
            continue
        num += weight * float(value)
        den += weight
    if den <= 0:
        return None
    return round(num / den, 2)


def _county_record(
    c: CountyRollup,
    tr: dict[str, Any],
    operational: dict[str, Any] | None = None,
    tract_summary: dict[str, Any] | None = None,
    statewide_frequency_score: float | None = None,
    county_equity: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Build one ranked-county record from a rollup + its tract-metric rollup.

    ``operational`` (geo_kpi_profile county rollup) and ``tract_summary``
    (top/bottom tract ranks) are attached as *input context* for the county
    narrative prompt — tracts themselves never receive AI insights.

    Frequency is reverted to a single statewide score applied to every county;
    per-county tract frequency rollup is disabled.
    """
    need_raw = (
        c.average_composite_need
        if c.average_composite_need is not None
        else c.average_mobility_need
    )
    need_score = round(_clamp01(need_raw) * 100.0, 1) if need_raw is not None else None
    if operational and operational.get("need_score") is not None:
        need_score = round(float(operational["need_score"]), 1)
    r5_connectivity = (
        round(float(c.population_weighted_connectivity), 2)
        if c.population_weighted_connectivity is not None
        else tr.get("connectivity_score")
    )
    operational_connectivity = (operational or {}).get("connectivity_score")
    connectivity_score = (
        round(float(operational_connectivity), 2)
        if operational_connectivity is not None
        else r5_connectivity
    )
    equity_score = (county_equity or {}).get("equity_score")
    county_has_gtfs = (county_equity or {}).get("has_gtfs")
    if county_has_gtfs is None:
        county_has_gtfs = (
            connectivity_score is not None and float(connectivity_score) > 0
        )
    if county_has_gtfs is False:
        frequency_score: float | None = 0.0
        accessibility_score: float | None = 0.0
    else:
        frequency_score = (
            round(float(tr["frequency_score"]), 1)
            if tr.get("frequency_score") is not None
            else statewide_frequency_score
        )
        accessibility_score = (
            round(float(c.population_weighted_connectivity), 2)
            if c.population_weighted_connectivity is not None
            else None
        )
    composite = _composite_score({
        "connectivity_score": connectivity_score,
        "frequency_score": frequency_score,
        "accessibility_score": accessibility_score,
        "equity_score": equity_score,
        "need_inverse_score": (100.0 - need_score) if need_score is not None else None,
    })
    population_at_risk = int(c.population_uncovered or 0)
    severity, severity_rank = _county_severity(composite, population_at_risk)
    record: dict[str, Any] = {
        "fips": c.county_fips,
        "county_name": c.county_name,
        "population": int(c.population or 0),
        "composite_score": composite,
        "connectivity_score": connectivity_score,
        "r5_connectivity_score": r5_connectivity,
        "frequency_score": frequency_score,
        "accessibility_score": accessibility_score,
        "equity_score": equity_score,
        "need_score": need_score,
        "has_gtfs_service": bool(county_has_gtfs),
        "poverty_rate": c.pct_below_poverty,
        "populations": {
            "elderly_pct": c.pct_age_65_plus,
            "low_income_pct": c.pct_below_poverty,
            "veteran_pct": c.pct_veteran,
            "disability_pct": c.pct_population_with_disability,
        },
        "mobility_need_score": c.average_mobility_need,
        "gap_count": int(c.gap_count or 0),
        "population_at_risk": population_at_risk,
        "avg_transit_travel_time_min": c.avg_transit_travel_time_min,
        "nearest_stop_distance_m": tr.get("nearest_stop_distance_m"),
        "severity": severity,
        "severity_rank": severity_rank,
    }
    if operational:
        record["operational_kpi"] = {
            "population": operational.get("population"),
            "jobs_reachable": operational.get("jobs_reachable"),
            "jobs_reachable_share": operational.get("jobs_reachable_share"),
            "connectivity_score": operational.get("connectivity_score"),
            "county_stop_coverage": operational.get("county_stop_coverage"),
            "county_route_availability": operational.get("county_route_availability"),
            "median_travel_time_min": operational.get("median_travel_time_min"),
            "transit_travel_time_min": operational.get("transit_travel_time_min"),
            "walking_travel_time_min": operational.get("walking_travel_time_min"),
        }
    if tract_summary:
        record["tract_rankings"] = {
            "top_tracts": tract_summary.get("top_tracts"),
            "bottom_tracts": tract_summary.get("bottom_tracts"),
        }
        record["tract_summary_stats"] = {
            "tract_count": tract_summary.get("tract_count"),
            "median_connectivity": tract_summary.get("median_connectivity"),
            "min_connectivity": tract_summary.get("min_connectivity"),
            "max_connectivity": tract_summary.get("max_connectivity"),
        }
    return record


def assign_county_performance_ranks(records: list[dict[str, Any]]) -> None:
    """Assign rank 1 = best composite; records stay worst-first."""
    n = len(records)
    for i, rec in enumerate(records):
        rec["rank"] = n - i


def compute_ranked_records(
    db: Session,
    *,
    counties: list[CountyRollup],
    analysis_run_id: uuid.UUID | None,
    state_fips: str | None,
    geo_kpi_profiles: dict[str, Any] | None = None,
    statewide_frequency_score: float | None = None,
    accessibility_run_id: uuid.UUID | None = None,
) -> list[dict[str, Any]]:
    """Full (un-capped) ranked county record list, highest-risk first.

    Risk order = worst composite first, ties broken by most population at risk.
    Computed once per run and reused by every percentile / membership dataset.
    """
    tract_rollup: dict[str, dict[str, Any]] = {}
    if analysis_run_id is not None:
        try:
            tract_rollup = county_tract_metric_rollup(
                db, analysis_run_id=analysis_run_id, state_fips=state_fips
            )
        except Exception:  # noqa: BLE001
            logger.exception("county_tract_metric_rollup failed; frequency/coverage omitted")

    equity_by_county: dict[str, dict[str, Any]] = {}
    try:
        from app.services.county_equity import compute_county_equity_from_tracts

        equity_by_county = compute_county_equity_from_tracts(
            db,
            analysis_run_id=analysis_run_id,
            accessibility_run_id=accessibility_run_id,
            state_fips=state_fips,
        )
    except Exception:  # noqa: BLE001
        logger.exception("county equity rollup failed; equity omitted from rankings")

    operational_by_county = (geo_kpi_profiles or {}).get("counties") or {}
    tract_summary_by_county = (geo_kpi_profiles or {}).get("tract_summaries") or {}
    records = [
        _county_record(
            c,
            tract_rollup.get(c.county_fips, {}),
            operational_by_county.get(c.county_fips),
            tract_summary_by_county.get(c.county_fips),
            statewide_frequency_score=statewide_frequency_score,
            county_equity=equity_by_county.get(c.county_fips),
        )
        for c in counties
    ]
    records.sort(
        key=lambda r: (
            r["composite_score"] if r["composite_score"] is not None else -1.0,
            -r["population_at_risk"],
        )
    )
    return records


def apply_authoritative_county_scores(
    ranking_records: list[dict[str, Any]],
    scores_by_county: dict[str, dict[str, Any]],
) -> None:
    """Patch ranked county rows with per-county KPI rollups used by the scorecard."""
    if not scores_by_county:
        return
    for rec in ranking_records:
        fips = str(rec.get("fips", "")).zfill(5)
        county_scores = scores_by_county.get(fips) or {}
        if not county_scores:
            continue
        for key in (
            "need_score",
            "equity_score",
            "frequency_score",
            "accessibility_score",
            "connectivity_score",
            "transit_connectivity_score",
        ):
            if county_scores.get(key) is not None:
                rec[key] = county_scores[key]
        if county_scores.get("equity_has_gtfs") is False:
            rec["has_gtfs_service"] = False
            if rec.get("frequency_score") is None:
                rec["frequency_score"] = 0.0
            if rec.get("accessibility_score") is None:
                rec["accessibility_score"] = 0.0
        need_score = rec.get("need_score")
        composite = _composite_score(
            {
                "connectivity_score": rec.get("connectivity_score"),
                "frequency_score": rec.get("frequency_score"),
                "accessibility_score": (
                    rec.get("transit_connectivity_score")
                    if rec.get("transit_connectivity_score") is not None
                    else rec.get("accessibility_score")
                ),
                "equity_score": rec.get("equity_score"),
                "need_inverse_score": (100.0 - need_score) if need_score is not None else None,
            }
        )
        if composite is not None:
            rec["composite_score"] = composite
        severity, severity_rank = _county_severity(
            composite,
            int(rec.get("population_at_risk") or 0),
        )
        rec["severity"] = severity
        rec["severity_rank"] = severity_rank


def enrich_county_kpi_metrics(metrics: dict[str, Any]) -> dict[str, Any]:
    """Recompute composite from KPI components after authoritative score overlay."""
    out = dict(metrics)
    need_score = out.get("need_score")
    access = (
        out.get("transit_connectivity_score")
        if out.get("transit_connectivity_score") is not None
        else out.get("accessibility_score")
    )
    composite = _composite_score(
        {
            "connectivity_score": out.get("connectivity_score"),
            "frequency_score": out.get("frequency_score"),
            "accessibility_score": access,
            "equity_score": out.get("equity_score"),
            "need_inverse_score": (100.0 - need_score) if need_score is not None else None,
        }
    )
    if composite is not None:
        out["composite_score"] = composite
    return out


def build_county_rankings(ranking_records: list[dict[str, Any]]) -> dict[str, Any]:
    def _tail(tail: list[dict[str, Any]]) -> dict[str, Any]:
        return {
            "tail_gap_count": int(sum(r["gap_count"] for r in tail)),
            "tail_median_composite": _median([r["composite_score"] for r in tail]),
        }

    records = [dict(r) for r in ranking_records]
    worst_items = list(reversed(records[:5]))
    worst_fips = {r["fips"] for r in worst_items}
    best_items = [r for r in reversed(records) if r["fips"] not in worst_fips][:5]
    items = worst_items + list(reversed(best_items))
    item_fips = {r["fips"] for r in items}
    tail = [r for r in records if r["fips"] not in item_fips]
    aggregate: dict[str, Any] = {
        "tail_count": len(tail),
        "tail_population_at_risk": int(sum(r.get("population_at_risk") or 0 for r in tail)),
        **_tail(tail),
    }
    return {
        "items": items,
        "best_items": best_items,
        "worst_items": worst_items,
        "aggregate": aggregate,
        "county_count": len(ranking_records),
    }


# ---------------------------------------------------------------------------
# 2. risk_clusters
# ---------------------------------------------------------------------------


def build_risk_clusters(
    *,
    ranking_records: list[dict[str, Any]],
    destination_failures: dict[str, Any],
) -> dict[str, Any]:
    """Rule-based critical-risk clusters over the full ranked county list."""
    pop = [r["population"] for r in ranking_records]
    access = [r["accessibility_score"] for r in ranking_records]
    conn = [r["connectivity_score"] for r in ranking_records]
    need = [r["need_score"] for r in ranking_records]
    gaps = [r["gap_count"] for r in ranking_records]

    p75_pop = _percentile(pop, 0.75)
    p25_access = _percentile(access, 0.25)
    p25_conn = _percentile(conn, 0.25)
    p75_need = _percentile(need, 0.75)
    p50_need = _percentile(need, 0.50)
    p90_gap = _percentile(gaps, 0.90)

    hospital_fips = {
        f["fips"]
        for f in destination_failures.get("items", [])
        if f.get("destination_type") in _CRITICAL_DESTINATION_TYPES
    }

    def _members(predicate: Callable[[dict[str, Any]], bool]) -> list[dict[str, Any]]:
        return [r for r in ranking_records if predicate(r)]

    cluster_defs: list[tuple[str, str, list[dict[str, Any]]]] = []

    cluster_defs.append((
        "no_transit_service",
        "Operational connectivity is 0 (no active GTFS service)",
        _members(lambda r: r["connectivity_score"] is not None
                 and r["connectivity_score"] <= 0),
    ))
    if p50_need is not None:
        cluster_defs.append((
            "zero_connectivity_high_need",
            f"Connectivity <= 5 and need >= P50 ({p50_need:.1f})",
            _members(lambda r: r["connectivity_score"] is not None
                     and r["connectivity_score"] <= 5
                     and r["need_score"] is not None
                     and r["need_score"] >= p50_need),
        ))

    if p75_pop is not None and p25_access is not None:
        cluster_defs.append((
            "high_pop_low_access",
            f"Population >= P75 ({p75_pop:.0f}) and accessibility <= P25 ({p25_access:.1f})",
            _members(lambda r: r["population"] >= p75_pop
                     and r["accessibility_score"] is not None
                     and r["accessibility_score"] <= p25_access),
        ))
    if hospital_fips:
        cluster_defs.append((
            "hospital_inaccessible",
            "Counties with an unreachable hospital/emergency facility",
            _members(lambda r: r["fips"] in hospital_fips),
        ))
    cluster_defs.append((
        "severe_gap_concentration",
        f"Gap count >= P90 ({(p90_gap or 0):.0f}) or population at risk >= 50,000",
        _members(lambda r: (p90_gap is not None and r["gap_count"] >= p90_gap)
                 or r["population_at_risk"] >= 50_000),
    ))
    if p75_need is not None and p25_conn is not None:
        cluster_defs.append((
            "high_need_poor_service",
            f"Need >= P75 ({p75_need:.1f}) and connectivity <= P25 ({p25_conn:.1f})",
            _members(lambda r: r["need_score"] is not None and r["need_score"] >= p75_need
                     and r["connectivity_score"] is not None
                     and r["connectivity_score"] <= p25_conn),
        ))

    clusters: list[dict[str, Any]] = []
    for cluster_id, criteria, members in cluster_defs:
        if not members:
            continue
        affected = int(sum(m["population_at_risk"] for m in members))
        sev_rank = _median([m["severity_rank"] for m in members]) or 1
        severity = "critical" if sev_rank >= 3 else "elevated" if sev_rank >= 2 else "normal"
        clusters.append({
            "cluster_id": cluster_id,
            "label": cluster_id.replace("_", " ").title(),
            "criteria": criteria,
            "member_fips": [m["fips"] for m in members],
            "member_count": len(members),
            "severity": severity,
            "severity_rank": sev_rank,
            "affected_population": affected,
            "population_at_risk": affected,
            "stats": {
                "median_composite": _median([m["composite_score"] for m in members]),
                "median_connectivity": _median([m["connectivity_score"] for m in members]),
            },
        })

    clusters.sort(key=lambda c: (c["severity_rank"], c["affected_population"]), reverse=True)
    return cap_with_aggregate(clusters)


# ---------------------------------------------------------------------------
# 3. neighbor_clusters (PostGIS adjacency)
# ---------------------------------------------------------------------------


def _county_adjacency(db: Session, *, state_fips: str) -> dict[str, set[str]]:
    """Undirected county adjacency, read from the cached ``county_adjacency_edges``
    table when populated, else computed live from tract-union geometries.

    No county polygon table exists in the PoC, so counties are unioned from
    their tracts and ``ST_Touches`` yields the edges. The live computation is
    heavy (ST_Union + ST_Touches over all tracts), so it is precomputed into a
    cache table by migration 0019; the live query is only a fallback.
    """
    sf = state_fips.zfill(2)
    rows = db.execute(
        text(
            """
            SELECT county_a AS a, county_b AS b
              FROM county_adjacency_edges
             WHERE state_fips = :state_fips
            """
        ),
        {"state_fips": sf},
    ).all()

    if not rows:
        logger.info("county_adjacency_edges empty for %s; computing live", sf)
        live_sql = """
                WITH county_geom AS (
                    SELECT LEFT(cg.geoid, 5) AS county_fips, ST_Union(cg.geom) AS geom
                      FROM census_geographies cg
                     WHERE cg.geo_type = 'tract'
                       AND cg.state_fips = :state_fips
                       AND cg.geom IS NOT NULL
                     GROUP BY LEFT(cg.geoid, 5)
                )
                SELECT a.county_fips AS a, b.county_fips AS b
                  FROM county_geom a
                  JOIN county_geom b
                    ON a.county_fips < b.county_fips
                   AND ST_Touches(a.geom, b.geom)
        """
        explain_spatial_query(db, live_sql, {"state_fips": sf}, label="county_adjacency_live")
        rows = db.execute(text(live_sql), {"state_fips": sf}).all()

    adj: dict[str, set[str]] = {}
    for a, b in rows:
        adj.setdefault(str(a), set()).add(str(b))
        adj.setdefault(str(b), set()).add(str(a))
    return adj


def _connected_components(nodes: set[str], adj: dict[str, set[str]]) -> list[set[str]]:
    seen: set[str] = set()
    components: list[set[str]] = []
    for node in nodes:
        if node in seen:
            continue
        stack = [node]
        comp: set[str] = set()
        while stack:
            cur = stack.pop()
            if cur in seen:
                continue
            seen.add(cur)
            comp.add(cur)
            for nb in adj.get(cur, set()):
                if nb in nodes and nb not in seen:
                    stack.append(nb)
        components.append(comp)
    return components


def build_neighbor_clusters(
    db: Session,
    *,
    state_fips: str | None,
    ranking_records: list[dict[str, Any]],
    worst_fips: set[str],
) -> dict[str, Any]:
    if not state_fips:
        return {"items": [], "aggregate": {"tail_count": 0}, "adjacency_available": False}
    try:
        adj = _county_adjacency(db, state_fips=state_fips)
    except Exception:  # noqa: BLE001
        logger.exception("county adjacency computation failed")
        return {"items": [], "aggregate": {"tail_count": 0}, "adjacency_available": False}

    by_fips = {r["fips"]: r for r in ranking_records}

    components = _connected_components(worst_fips & set(adj.keys()), adj)
    findings: list[dict[str, Any]] = []
    for comp in components:
        if len(comp) < 2:
            continue
        members = [by_fips[f] for f in comp if f in by_fips]
        if not members:
            continue
        affected = int(sum(m["population_at_risk"] for m in members))
        sev_rank = _median([m["severity_rank"] for m in members]) or 1
        findings.append({
            "cluster_id": "region_" + "_".join(sorted(comp)[:3]),
            "member_fips": sorted(comp),
            "member_count": len(comp),
            "severity_rank": sev_rank,
            "affected_population": affected,
            "population_at_risk": affected,
            "regional_avg_composite": _median([m["composite_score"] for m in members]),
            "regional_avg_connectivity": _median([m["connectivity_score"] for m in members]),
        })

    findings.sort(key=lambda f: (f["member_count"], f["affected_population"]), reverse=True)
    capped = cap_with_aggregate(findings)
    capped["adjacency_available"] = True
    capped["edge_count"] = sum(len(v) for v in adj.values()) // 2
    return capped


# ---------------------------------------------------------------------------
# 4. equity_quintiles
# ---------------------------------------------------------------------------


def _county_equity_quintiles(
    ranking_records: list[dict[str, Any]],
) -> list[dict[str, Any]]:
    """Bucket counties into 5 quintiles ordered by need (Q1 = lowest need,
    Q5 = highest), reporting county-level median service metrics + summed pop."""
    ranked = [r for r in ranking_records if r.get("need_score") is not None]
    ranked.sort(key=lambda r: r["need_score"])
    n = len(ranked)
    quintiles: list[dict[str, Any]] = []
    if n < 5:
        return quintiles
    for q in range(5):
        lo = (q * n) // 5
        hi = ((q + 1) * n) // 5
        bucket = ranked[lo:hi]
        if not bucket:
            continue
        quintiles.append({
            "quintile": q + 1,
            "county_count": len(bucket),
            "median_stop_distance_m": _median(
                [b["nearest_stop_distance_m"] for b in bucket
                 if b.get("nearest_stop_distance_m") is not None]
            ),
            "median_connectivity": _median(
                [b["connectivity_score"] for b in bucket
                 if b.get("connectivity_score") is not None]
            ),
            "median_frequency": _median(
                [b["frequency_score"] for b in bucket
                 if b.get("frequency_score") is not None]
            ),
            "median_accessibility": _median(
                [b["accessibility_score"] for b in bucket
                 if b.get("accessibility_score") is not None]
            ),
            "median_need": _median([b["need_score"] for b in bucket]),
            "population": int(sum(b.get("population") or 0 for b in bucket)),
        })
    return quintiles


def build_equity_quintiles(
    db: Session,
    *,
    analysis_run_id: uuid.UUID | None,
    state_fips: str | None,
    ranking_records: list[dict[str, Any]],
) -> dict[str, Any]:
    quintiles = _county_equity_quintiles(ranking_records)

    disparities: dict[str, Any] = {}
    if quintiles:
        q1 = next((q for q in quintiles if q["quintile"] == 1), None)
        q5 = next((q for q in quintiles if q["quintile"] == 5), None)
        if q1 and q5:
            disparities = {
                "stop_distance_q5_minus_q1": _safe_sub(
                    q5["median_stop_distance_m"], q1["median_stop_distance_m"]
                ),
                "connectivity_q1_minus_q5": _safe_sub(
                    q1["median_connectivity"], q5["median_connectivity"]
                ),
            }

    p75_need = _percentile([r["need_score"] for r in ranking_records], 0.75)
    p25_conn = _percentile([r["connectivity_score"] for r in ranking_records], 0.25)
    findings: list[dict[str, Any]] = []
    if p75_need is not None and p25_conn is not None:
        for r in ranking_records:
            if (
                r["need_score"] is not None and r["need_score"] >= p75_need
                and r["connectivity_score"] is not None and r["connectivity_score"] <= p25_conn
            ):
                disparity = round(r["need_score"] - r["connectivity_score"], 1)
                findings.append({
                    "fips": r["fips"],
                    "county_name": r["county_name"],
                    "need_score": r["need_score"],
                    "connectivity_score": r["connectivity_score"],
                    "accessibility_score": r["accessibility_score"],
                    "population_at_risk": r["population_at_risk"],
                    "disparity": disparity,
                    "severity_rank": r["severity_rank"],
                })
    findings.sort(key=lambda f: (f["disparity"], f["population_at_risk"]), reverse=True)

    return {
        "quintiles": quintiles,
        "disparities": disparities,
        "equity_gap_findings": cap_with_aggregate(findings),
    }


def _safe_sub(a: float | None, b: float | None) -> float | None:
    if a is None or b is None:
        return None
    return round(a - b, 2)


# ---------------------------------------------------------------------------
# 5. destination_failures
# ---------------------------------------------------------------------------


def build_destination_failures(
    db: Session,
    *,
    corridor_result: CorridorCoverageResult | None,
    ranking_records: list[dict[str, Any]],
    feed_import_id: uuid.UUID | None,
) -> dict[str, Any]:
    if corridor_result is None:
        return {"items": [], "aggregate": {"tail_count": 0}}

    pop_at_risk = {r["fips"]: r["population_at_risk"] for r in ranking_records}
    name_by_fips = {r["fips"]: r["county_name"] for r in ranking_records}

    records: list[dict[str, Any]] = []
    for county in corridor_result.by_county:
        fips = county.county_fips
        affected = int(pop_at_risk.get(fips, 0))
        unreachable = [
            (d, "planning") for d in county.unreachable_destinations
        ] + [
            (d, "critical") for d in county.critical_unreachable
        ]
        for dest, kind in unreachable:
            dtype = dest.get("type") or "unknown"
            sev_rank = _DESTINATION_SEVERITY.get(dtype, 1)
            records.append({
                "fips": fips,
                "county_name": name_by_fips.get(fips),
                "destination_id": str(dest.get("id")) if dest.get("id") is not None else None,
                "destination_name": dest.get("name") or "(unnamed)",
                "destination_type": dtype,
                "kind": kind,
                "lat": dest.get("lat"),
                "lon": dest.get("lon"),
                "affected_population": affected,
                "population_at_risk": affected,
                "severity_rank": sev_rank,
            })

    records.sort(key=lambda r: (-r["severity_rank"], -(r.get("affected_population") or 0)))

    def _tail(tail: list[dict[str, Any]]) -> dict[str, Any]:
        by_type: dict[str, int] = {}
        for r in tail:
            by_type[r["destination_type"]] = by_type.get(r["destination_type"], 0) + 1
        return {"tail_failure_count_by_type": by_type}

    capped = cap_with_aggregate(records, pop_field="affected_population", tail_extra=_tail)

    by_county: dict[str, dict[str, Any]] = {}
    for r in records:
        fips = r["fips"]
        entry = by_county.setdefault(
            fips,
            {
                "total": 0,
                "by_type": {},
                "examples": [],
                "max_severity_rank": 0,
                "population_at_risk": int(r.get("affected_population") or 0),
            },
        )
        entry["total"] += 1
        dtype = r["destination_type"]
        entry["by_type"][dtype] = entry["by_type"].get(dtype, 0) + 1
        entry["max_severity_rank"] = max(entry["max_severity_rank"], r["severity_rank"])
        if len(entry["examples"]) < 5:
            entry["examples"].append(
                {"destination_type": dtype, "destination_name": r["destination_name"]}
            )
    capped["by_county"] = by_county

    top_items = capped["items"]
    top_points = [
        (r["destination_id"] or f"{r['fips']}:{i}", float(r["lat"]), float(r["lon"]))
        for i, r in enumerate(top_items)
        if r.get("lat") is not None and r.get("lon") is not None
    ]
    if top_points:
        try:
            from app.services.ai_connectivity_recommend import _nearest_routes_for_points

            lookup = _nearest_routes_for_points(
                db, points=top_points, feed_import_id=feed_import_id
            )
            for i, r in enumerate(top_items):
                key = r["destination_id"] or f"{r['fips']}:{i}"
                route_id, dist = lookup.get(key, (None, None))
                r["nearest_route_id"] = route_id
                r["nearest_route_distance_m"] = round(dist, 1) if dist is not None else None
        except Exception:  # noqa: BLE001
            logger.exception("nearest-route lookup for destination failures failed")

    top_items.sort(
        key=lambda r: (
            r.get("nearest_route_distance_m") is None,
            r.get("nearest_route_distance_m") or 0,
            -r["severity_rank"],
        )
    )
    for i, rec in enumerate(top_items):
        rec["rank"] = i + 1
    return capped


# ---------------------------------------------------------------------------
# 6. anomaly_summary
# ---------------------------------------------------------------------------


def build_anomaly_groups(*, anomaly_summary: dict[str, Any]) -> dict[str, Any]:
    totals = anomaly_summary.get("totals_by_rule") or {}
    grand_total = int(anomaly_summary.get("grand_total") or 0)

    def _severity(count: int) -> tuple[str, int]:
        if count >= 200:
            return "error", 3
        if count >= 50:
            return "warn", 2
        return "info", 1

    records: list[dict[str, Any]] = []
    for rule, count in totals.items():
        sev, sev_rank = _severity(int(count))
        records.append({
            "rule": str(rule),
            "count": int(count),
            "severity": sev,
            "severity_rank": sev_rank,
            "population_at_risk": 0,
        })
    records.sort(key=lambda r: r["count"], reverse=True)

    def _tail(tail: list[dict[str, Any]]) -> dict[str, Any]:
        return {"tail_finding_count": int(sum(r["count"] for r in tail))}

    capped = cap_with_aggregate(records, pop_field="count", tail_extra=_tail)
    capped["grand_total"] = grand_total
    return capped


def compute_tract_records(
    db: Session,
    *,
    analysis_run_id: uuid.UUID | None,
    accessibility_run_id: uuid.UUID | None,
    state_fips: str | None,
) -> list[dict[str, Any]]:
    """One record per tract, mirroring the county ranking record fields.

    Joins ``tract_metrics`` (primary) with the linked ``accessibility_findings``
    and the worst ``gap_findings`` row for the tract. Used to build within-county
    risk clusters / equity quintiles / destination failures whose percentiles are
    computed over each county's own tracts only.
    """
    if analysis_run_id is None:
        return []

    params: dict[str, Any] = {
        "analysis_id": str(analysis_run_id),
        "acc_id": str(accessibility_run_id) if accessibility_run_id else None,
        "state_fips": state_fips.zfill(2) if state_fips else None,
    }
    try:
        with db.begin_nested():
            rows = db.execute(
                text(
                    """
                SELECT tm.geoid,
                       LEFT(tm.geoid, 5) AS county_fips,
                       COALESCE(tm.population_in_tract_count, af.population, 0) AS population,
                       tm.population_need_index,
                       tm.connectivity_score AS tm_connectivity,
                       tm.coverage_score,
                       tm.frequency_score,
                       tm.avg_headway_min,
                       tm.nearest_stop_distance_m,
                       tm.stops_in_tract_count,
                       tm.routes_serving_tract_count,
                       (COALESCE(tm.stops_in_tract_count, 0) > 0
                        OR COALESCE(tm.routes_serving_tract_count, 0) > 0) AS has_transit_service,
                       af.connectivity_score AS acc_connectivity,
                       af.jobs_reachable_share,
                       af.transit_travel_time_min,
                       af.poi_reachable_by_category,
                       gf.population_uncovered,
                       gf.score AS gap_score
                  FROM tract_metrics tm
                  LEFT JOIN accessibility_findings af
                    ON af.geoid = tm.geoid
                   AND CAST(:acc_id AS uuid) IS NOT NULL
                   AND af.accessibility_run_id = CAST(:acc_id AS uuid)
                  LEFT JOIN LATERAL (
                       SELECT population_uncovered, score
                         FROM gap_findings
                        WHERE analysis_run_id = CAST(:analysis_id AS uuid)
                          AND metrics->>'geoid' = tm.geoid
                          AND severity != 'covered'
                        ORDER BY score DESC NULLS LAST
                        LIMIT 1
                  ) gf ON true
                 WHERE tm.analysis_run_id = CAST(:analysis_id AS uuid)
                   AND tm.geoid IS NOT NULL
                   AND (CAST(:state_fips AS text) IS NULL OR tm.state_fips = :state_fips)
                """
                ),
                params,
            ).mappings().all()
    except Exception:  # noqa: BLE001
        logger.exception("compute_tract_records failed")
        return []

    records: list[dict[str, Any]] = []
    for r in rows:
        has_transit = bool(r.get("has_transit_service"))
        connectivity_score = (
            0.0
            if not has_transit
            else (
                round(float(r["acc_connectivity"]), 2)
                if r.get("acc_connectivity") is not None
                else (
                    round(float(r["tm_connectivity"]), 2)
                    if r.get("tm_connectivity") is not None
                    else None
                )
            )
        )
        accessibility_score = (
            0.0
            if not has_transit
            else (
                round(float(r["coverage_score"]), 2)
                if r.get("coverage_score") is not None
                else None
            )
        )
        frequency_score = (
            0.0
            if not has_transit
            else (
                round(float(r["frequency_score"]), 2)
                if r.get("frequency_score") is not None
                else None
            )
        )
        from app.services.geo_kpi_profile import tract_need_score

        need_score = tract_need_score(
            population_need_index=r.get("population_need_index"),
            jobs_reachable_share=r.get("jobs_reachable_share"),
            connectivity_score=connectivity_score,
            stops_in_tract_count=r.get("stops_in_tract_count"),
            routes_serving_tract_count=r.get("routes_serving_tract_count"),
        )
        gap_score = float(r["gap_score"]) if r.get("gap_score") is not None else None
        population_at_risk = int(r.get("population_uncovered") or 0)
        poi = r.get("poi_reachable_by_category") or {}
        hospital_reachable: bool | None = None
        for cat in ("hospital", "police", "fire_station", "ambulance_station"):
            entry = poi.get(cat) if isinstance(poi, dict) else None
            if isinstance(entry, dict) and entry.get("total"):
                hospital_reachable = bool(int(entry.get("reachable") or 0) > 0) or (
                    hospital_reachable or False
                )
        composite = _composite_score({
            "connectivity_score": connectivity_score,
            "accessibility_score": accessibility_score,
            "frequency_score": frequency_score,
            "need_inverse_score": (100.0 - need_score) if need_score is not None else None,
        })
        severity, severity_rank = _county_severity(composite, population_at_risk)
        records.append({
            "geoid": str(r["geoid"]),
            "county_fips": str(r["county_fips"]),
            "population": int(r.get("population") or 0),
            "composite_score": composite,
            "connectivity_score": connectivity_score,
            "accessibility_score": accessibility_score,
            "frequency_score": frequency_score,
            "avg_headway_min": (
                round(float(r["avg_headway_min"]), 2) if r.get("avg_headway_min") is not None else None
            ),
            "need_score": need_score,
            "gap_score": round(gap_score, 3) if gap_score is not None else None,
            "gap_count": 1 if population_at_risk > 0 else 0,
            "population_at_risk": population_at_risk,
            "nearest_stop_distance_m": (
                round(float(r["nearest_stop_distance_m"]), 1)
                if r.get("nearest_stop_distance_m") is not None
                else None
            ),
            "has_transit_service": bool(r.get("has_transit_service")),
            "hospital_reachable": hospital_reachable,
            "severity": severity,
            "severity_rank": severity_rank,
        })
    return records


def build_scores_by_tract(
    tract_records: list[dict[str, Any]],
    *,
    tract_equities: dict[str, float] | None = None,
    equity_by_county: dict[str, dict[str, Any]] | None = None,
    statewide_scores: dict[str, Any] | None = None,
) -> dict[str, dict[str, Any]]:
    from app.services.county_equity import tract_final_equity

    out: dict[str, dict[str, Any]] = {}
    statewide = statewide_scores or {}
    for r in tract_records:
        geoid = str(r["geoid"])
        county_fips = str(r["county_fips"])
        ce = (equity_by_county or {}).get(county_fips) or {}
        has_gtfs = bool(r.get("has_transit_service", True))
        if tract_equities is not None and geoid in tract_equities:
            equity = tract_equities[geoid]
        else:
            equity = tract_final_equity(
                geoid=geoid,
                has_gtfs=has_gtfs,
                county_equity=ce.get("equity_score"),
                county_has_gtfs=ce.get("has_gtfs"),
                state_equity=statewide.get("equity_score"),
            )
        freq = 0.0 if not has_gtfs else r.get("frequency_score")
        composite = _composite_score({
            "connectivity_score": r.get("connectivity_score"),
            "frequency_score": freq,
            "accessibility_score": r.get("accessibility_score"),
            "equity_score": equity,
            "need_inverse_score": (
                (100.0 - float(r["need_score"])) if r.get("need_score") is not None else None
            ),
        })
        out[geoid] = {
            "geoid": geoid,
            "county_fips": county_fips,
            "population": r.get("population"),
            "connectivity_score": r.get("connectivity_score"),
            "need_score": r.get("need_score"),
            "frequency_score": freq,
            "accessibility_score": r.get("accessibility_score"),
            "equity_score": equity,
            "composite_score": composite,
            "has_gtfs_service": has_gtfs,
            "population_at_risk": r.get("population_at_risk"),
            "gap_count": r.get("gap_count"),
        }
    return out


def build_tract_risk_clusters_for_county(
    tract_records: list[dict[str, Any]],
) -> dict[str, Any]:
    """Same four rule-based clusters as :func:`build_risk_clusters`, but with
    percentiles computed over the county's own tracts and tract GEOIDs as
    members."""
    if not tract_records:
        return {"items": [], "aggregate": {"tail_count": 0}}

    pop = [r["population"] for r in tract_records]
    access = [r["accessibility_score"] for r in tract_records]
    conn = [r["connectivity_score"] for r in tract_records]
    need = [r["need_score"] for r in tract_records]
    risk = [r["population_at_risk"] for r in tract_records]

    p75_pop = _percentile(pop, 0.75)
    p25_access = _percentile(access, 0.25)
    p25_conn = _percentile(conn, 0.25)
    p75_need = _percentile(need, 0.75)
    p90_risk = _percentile(risk, 0.90)

    def _members(predicate: Callable[[dict[str, Any]], bool]) -> list[dict[str, Any]]:
        return [r for r in tract_records if predicate(r)]

    cluster_defs: list[tuple[str, str, list[dict[str, Any]]]] = []
    if p75_pop is not None and p25_access is not None:
        cluster_defs.append((
            "high_pop_low_access",
            f"Population >= P75 ({p75_pop:.0f}) and accessibility <= P25 ({p25_access:.1f})",
            _members(lambda r: r["population"] >= p75_pop
                     and r["accessibility_score"] is not None
                     and r["accessibility_score"] <= p25_access),
        ))
    cluster_defs.append((
        "hospital_inaccessible",
        "Tracts with no reachable hospital/emergency facility",
        _members(lambda r: r.get("hospital_reachable") is False),
    ))
    cluster_defs.append((
        "severe_gap_concentration",
        f"Population at risk >= county P90 ({(p90_risk or 0):.0f})",
        _members(lambda r: p90_risk is not None and p90_risk > 0
                 and r["population_at_risk"] >= p90_risk),
    ))
    if p75_need is not None and p25_conn is not None:
        cluster_defs.append((
            "high_need_poor_service",
            f"Need >= P75 ({p75_need:.1f}) and connectivity <= P25 ({p25_conn:.1f})",
            _members(lambda r: r["need_score"] is not None and r["need_score"] >= p75_need
                     and r["connectivity_score"] is not None
                     and r["connectivity_score"] <= p25_conn),
        ))

    clusters: list[dict[str, Any]] = []
    for cluster_id, criteria, members in cluster_defs:
        if not members:
            continue
        affected = int(sum(m["population_at_risk"] for m in members))
        sev_rank = _median([m["severity_rank"] for m in members]) or 1
        severity = "critical" if sev_rank >= 3 else "elevated" if sev_rank >= 2 else "normal"
        clusters.append({
            "cluster_id": cluster_id,
            "label": cluster_id.replace("_", " ").title(),
            "criteria": criteria,
            "member_geoids": [m["geoid"] for m in members],
            "member_count": len(members),
            "severity": severity,
            "severity_rank": sev_rank,
            "population_at_risk": affected,
            "stats": {
                "median_composite": _median([m["composite_score"] for m in members]),
                "median_connectivity": _median([m["connectivity_score"] for m in members]),
            },
        })
    clusters.sort(key=lambda c: (c["severity_rank"], c["population_at_risk"]), reverse=True)
    return cap_with_aggregate(clusters)


def build_tract_equity_quintiles_for_county(
    tract_records: list[dict[str, Any]],
) -> dict[str, Any]:
    """Quintiles by population need within the county (ntile(5) in Python)."""
    ranked = [r for r in tract_records if r.get("need_score") is not None]
    ranked.sort(key=lambda r: r["need_score"])
    n = len(ranked)
    quintiles: list[dict[str, Any]] = []
    if n >= 5:
        for q in range(5):
            lo = (q * n) // 5
            hi = ((q + 1) * n) // 5
            bucket = ranked[lo:hi]
            if not bucket:
                continue
            quintiles.append({
                "quintile": q + 1,
                "tract_count": len(bucket),
                "median_stop_distance_m": _median(
                    [b["nearest_stop_distance_m"] for b in bucket if b["nearest_stop_distance_m"] is not None]
                ),
                "median_connectivity": _median(
                    [b["connectivity_score"] for b in bucket if b["connectivity_score"] is not None]
                ),
                "median_headway_min": _median(
                    [b["avg_headway_min"] for b in bucket if b.get("avg_headway_min") is not None]
                ),
                "median_need": _median([b["need_score"] for b in bucket]),
                "population": int(sum(b["population"] for b in bucket)),
            })

    disparities: dict[str, Any] = {}
    if quintiles:
        q1 = next((q for q in quintiles if q["quintile"] == 1), None)
        q5 = next((q for q in quintiles if q["quintile"] == 5), None)
        if q1 and q5:
            disparities = {
                "stop_distance_q5_minus_q1": _safe_sub(
                    q5["median_stop_distance_m"], q1["median_stop_distance_m"]
                ),
                "connectivity_q1_minus_q5": _safe_sub(
                    q1["median_connectivity"], q5["median_connectivity"]
                ),
            }
    return {"quintiles": quintiles, "disparities": disparities}


def build_tract_destination_failures_for_county(
    tract_records: list[dict[str, Any]],
) -> dict[str, Any]:
    """Tracts that cannot reach a hospital/emergency facility, or that have no
    transit service at all."""
    records: list[dict[str, Any]] = []
    for r in tract_records:
        reasons: list[str] = []
        if r.get("hospital_reachable") is False:
            reasons.append("hospital_unreachable")
        if not r.get("has_transit_service"):
            reasons.append("no_transit_service")
        if not reasons:
            continue
        records.append({
            "geoid": r["geoid"],
            "reasons": reasons,
            "population_at_risk": r["population_at_risk"],
            "severity_rank": r["severity_rank"],
        })
    records.sort(key=lambda x: (x["population_at_risk"], x["severity_rank"]), reverse=True)
    totals_by_type: dict[str, int] = {}
    for rec in records:
        for reason in rec["reasons"]:
            totals_by_type[reason] = totals_by_type.get(reason, 0) + 1
    capped = cap_with_aggregate(records)
    capped["totals_by_type"] = totals_by_type
    return capped


def build_tract_analysis_by_county_from_records(
    tract_records: list[dict[str, Any]],
) -> dict[str, Any]:
    """Build per-county tract analysis blocks from precomputed tract records."""
    by_county: dict[str, list[dict[str, Any]]] = {}
    for rec in tract_records:
        by_county.setdefault(rec["county_fips"], []).append(rec)

    out: dict[str, Any] = {}
    for county_fips, records in by_county.items():
        out[county_fips] = {
            "tract_count": len(records),
            "risk_clusters": build_tract_risk_clusters_for_county(records),
            "equity_quintiles": build_tract_equity_quintiles_for_county(records),
            "destination_failures": build_tract_destination_failures_for_county(records),
        }
    return out


def build_tract_analysis_by_county(
    db: Session,
    *,
    analysis_run_id: uuid.UUID | None,
    accessibility_run_id: uuid.UUID | None,
    state_fips: str | None,
) -> dict[str, Any]:
    """Per-county within-county tract analysis block for the snapshot.

    Returns ``{county_fips: {tract_count, risk_clusters, equity_quintiles,
    destination_failures}}``. Deterministic; no LLM. Only compact member GEOID
    lists are stored, never full per-tract rows.
    """
    tract_records = compute_tract_records(
        db,
        analysis_run_id=analysis_run_id,
        accessibility_run_id=accessibility_run_id,
        state_fips=state_fips,
    )
    return build_tract_analysis_by_county_from_records(tract_records)


# ---------------------------------------------------------------------------
# Orchestration entry point
# ---------------------------------------------------------------------------


def prepare_insight_datasets(
    db: Session,
    *,
    counties: list[CountyRollup],
    analysis_run_id: uuid.UUID | None,
    state_fips: str | None,
    corridor_result: CorridorCoverageResult | None,
    anomaly_summary: dict[str, Any],
    feed_import_id: uuid.UUID | None,
    geo_kpi_profiles: dict[str, Any] | None = None,
    statewide_frequency_score: float | None = None,
    statewide_scores: dict[str, Any] | None = None,
    accessibility_run_id: uuid.UUID | None = None,
    scores_by_county: dict[str, dict[str, Any]] | None = None,
    top_n: int = TOP_N_DEFAULT,
    run_log: Any = None,
) -> dict[str, Any]:
    """Compute all six deterministic datasets for the LLM stages.

    Stage timings are logged via ``run_log`` (when supplied). The three
    independent DB-bound stages (destination_failures, neighbor_clusters,
    equity_quintiles) run in parallel, each on its own session; the CPU-only
    stages (risk_clusters, anomaly_summary) run on the main thread afterwards.
    """

    def _log(step: str, msg: str, data: dict[str, Any] | None = None) -> None:
        if run_log is not None:
            run_log.info(step, msg, data)

    start = time.perf_counter()
    ranking_records = compute_ranked_records(
        db,
        counties=counties,
        analysis_run_id=analysis_run_id,
        state_fips=state_fips,
        geo_kpi_profiles=geo_kpi_profiles,
        statewide_frequency_score=statewide_frequency_score,
        accessibility_run_id=accessibility_run_id,
    )
    apply_authoritative_county_scores(ranking_records, scores_by_county or {})
    assign_county_performance_ranks(ranking_records)
    county_rankings = build_county_rankings(ranking_records)
    county_rankings["all_items"] = ranking_records
    county_rankings["all_records"] = ranking_records
    worst_fips = {r["fips"] for r in county_rankings["worst_items"]}
    _log(
        "data_prep_stage",
        "ranking_records ready",
        {"stage": "ranking_records", "elapsed_ms": _elapsed_ms(start), "counties": len(ranking_records)},
    )

    def _destination_failures() -> dict[str, Any]:
        with SessionLocal() as session:
            return build_destination_failures(
                session,
                corridor_result=corridor_result,
                ranking_records=ranking_records,
                feed_import_id=feed_import_id,
            )

    def _neighbor_clusters() -> dict[str, Any]:
        with SessionLocal() as session:
            return build_neighbor_clusters(
                session,
                state_fips=state_fips,
                ranking_records=ranking_records,
                worst_fips=worst_fips,
            )

    def _equity_quintiles() -> dict[str, Any]:
        with SessionLocal() as session:
            return build_equity_quintiles(
                session,
                analysis_run_id=analysis_run_id,
                state_fips=state_fips,
                ranking_records=ranking_records,
            )

    parallel_stages: dict[str, Callable[[], dict[str, Any]]] = {
        "destination_failures": _destination_failures,
        "neighbor_clusters": _neighbor_clusters,
        "equity_quintiles": _equity_quintiles,
    }
    results: dict[str, Any] = {}
    with ThreadPoolExecutor(max_workers=len(parallel_stages)) as pool:
        future_to_stage = {}
        stage_starts: dict[str, float] = {}
        for name, fn in parallel_stages.items():
            stage_starts[name] = time.perf_counter()
            future_to_stage[pool.submit(fn)] = name
        for future in as_completed(future_to_stage):
            name = future_to_stage[future]
            value = future.result()
            results[name] = value
            _log(
                "data_prep_stage",
                f"{name} ready",
                {"stage": name, "elapsed_ms": _elapsed_ms(stage_starts[name])},
            )

    destination_failures = results["destination_failures"]
    neighbor_clusters = results["neighbor_clusters"]
    equity_quintiles = results["equity_quintiles"]

    cpu_start = time.perf_counter()
    risk_clusters = build_risk_clusters(
        ranking_records=ranking_records, destination_failures=destination_failures
    )
    anomaly_groups = build_anomaly_groups(anomaly_summary=anomaly_summary)

    tract_start = time.perf_counter()
    tract_records: list[dict[str, Any]] = []
    scores_by_tract: dict[str, dict[str, Any]] = {}
    try:
        tract_records = compute_tract_records(
            db,
            analysis_run_id=analysis_run_id,
            accessibility_run_id=accessibility_run_id,
            state_fips=state_fips,
        )
        from app.services.county_equity import compute_equity_rollups

        equity_rollups = compute_equity_rollups(
            db,
            analysis_run_id=analysis_run_id,
            accessibility_run_id=accessibility_run_id,
            state_fips=state_fips,
        )
        equity_by_county = equity_rollups.county_by_fips
        scores_by_tract = build_scores_by_tract(
            tract_records,
            tract_equities=equity_rollups.tract_by_geoid,
            equity_by_county=equity_by_county,
            statewide_scores={
                **(statewide_scores or {}),
                "equity_score": equity_rollups.state_equity,
            },
        )
        tract_analysis_by_county = build_tract_analysis_by_county_from_records(
            tract_records,
        )
    except Exception:  # noqa: BLE001
        logger.exception("build_tract_analysis_by_county failed")
        tract_analysis_by_county = {}
    _log(
        "data_prep_stage",
        "tract_analysis_by_county ready",
        {
            "stage": "tract_analysis",
            "elapsed_ms": _elapsed_ms(tract_start),
            "counties": len(tract_analysis_by_county),
        },
    )
    _log(
        "data_prep_stage",
        "risk_clusters + anomaly_summary ready",
        {"stage": "cpu_stages", "elapsed_ms": _elapsed_ms(cpu_start)},
    )
    _log(
        "data_prep_total",
        "deterministic datasets computed",
        {"elapsed_ms": _elapsed_ms(start)},
    )

    return {
        "county_rankings": county_rankings,
        "risk_clusters": risk_clusters,
        "neighbor_clusters": neighbor_clusters,
        "equity_quintiles": equity_quintiles,
        "destination_failures": destination_failures,
        "anomaly_summary": anomaly_groups,
        "tract_analysis_by_county": tract_analysis_by_county,
        "scores_by_tract": scores_by_tract,
        "top_n": top_n,
    }


def _round(value: Any, digits: int = 2) -> float | None:
    if value is None:
        return None
    return round(float(value), digits)
