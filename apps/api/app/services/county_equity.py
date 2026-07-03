from __future__ import annotations

import logging
import uuid
from dataclasses import dataclass
from typing import Any

from sqlalchemy import text
from sqlalchemy.orm import Session

logger = logging.getLogger(__name__)


def _median(values: list[float]) -> float | None:
    nums = sorted(values)
    n = len(nums)
    if n == 0:
        return None
    mid = n // 2
    if n % 2:
        return float(nums[mid])
    return (nums[mid - 1] + nums[mid]) / 2.0


def _pop_weighted_mean(pairs: list[tuple[float, float]]) -> float | None:
    total_w = 0.0
    acc = 0.0
    for value, weight in pairs:
        if weight <= 0:
            continue
        total_w += weight
        acc += value * weight
    if total_w <= 0:
        return None
    return acc / total_w


def equity_disparity(
    rows: list[tuple[float, float, float]],
    *,
    has_gtfs: bool = True,
) -> tuple[float | None, dict[str, Any]]:
    """Within-area high-need vs low-need access disparity (intermediate input only)."""
    eligible = [(n, a, p) for n, a, p in rows if p > 0]
    if len(eligible) < 1:
        return None, {"n_tracts": 0, "reason": "insufficient tracts"}
    if len(eligible) == 1:
        equity = 100.0
        if not has_gtfs:
            equity = round(equity / 5.0, 1)
        else:
            equity = round(equity, 1)
        return equity, {
            "n_tracts": 1,
            "reason": "single tract; no within-county disparity",
            "has_gtfs": has_gtfs,
        }

    median_need = _median([n for n, _, _ in eligible])
    high_need = [(a, p) for n, a, p in eligible if n > median_need]
    low_need = [(a, p) for n, a, p in eligible if n <= median_need]
    if not high_need or not low_need:
        high_need = [(a, p) for n, a, p in eligible if n >= median_need]
        low_need = [(a, p) for n, a, p in eligible if n < median_need]

    high_access = _pop_weighted_mean(high_need)
    low_access = _pop_weighted_mean(low_need)
    if high_access is None or low_access is None:
        equity = 100.0
        if not has_gtfs:
            equity = round(equity / 5.0, 1)
        else:
            equity = round(equity, 1)
        return equity, {
            "n_tracts": len(eligible),
            "reason": "one need group empty; treated as no disparity",
            "has_gtfs": has_gtfs,
        }

    denom = max(high_access, low_access, 0.01)
    equity = 100.0 * (1.0 - abs(high_access - low_access) / denom)
    equity = max(0.0, min(100.0, equity))
    if not has_gtfs:
        equity = round(equity / 5.0, 1)
    return round(equity, 1), {
        "n_tracts": len(eligible),
        "high_need_access": round(high_access, 2),
        "low_need_access": round(low_access, 2),
        "high": round(high_access, 2),
        "low": round(low_access, 2),
        "median_need_threshold": round(float(median_need), 2),
        "has_gtfs": has_gtfs,
        "formula": "100*(1-abs(high-low)/max(high,low,0.01))"
        + ("" if has_gtfs else " / 5 (no GTFS)"),
    }


def _compute_county_disparity_from_tracts(
    tract_records: list[dict[str, Any]],
) -> dict[str, dict[str, Any]]:
    """Per-county disparity scores used as inputs to tract final equity."""
    by_county: dict[str, list[tuple[float, float, float]]] = {}
    county_has_gtfs: dict[str, bool] = {}
    for r in tract_records:
        fips = str(r["county_fips"])
        county_has_gtfs[fips] = county_has_gtfs.get(fips, False) or bool(
            r.get("has_transit_service")
        )
        need = r.get("need_score")
        if need is None:
            continue
        access_raw = r.get("accessibility_score")
        access = float(access_raw) if access_raw is not None else 0.0
        by_county.setdefault(fips, []).append(
            (float(need), access, float(r.get("population") or 0))
        )

    out: dict[str, dict[str, Any]] = {}
    for fips, rows in by_county.items():
        has_gtfs = county_has_gtfs.get(fips, True)
        score, details = equity_disparity(rows, has_gtfs=has_gtfs)
        out[fips] = {"equity_score": score, "details": details, "has_gtfs": has_gtfs}
    return out


def tract_final_equity(
    *,
    geoid: str,
    has_gtfs: bool,
    county_equity: float | None,
    county_has_gtfs: bool | None,
    state_equity: float | None,
) -> float | None:
    """Final per-tract equity shown at tract scope (with no-GTFS divisor when needed)."""
    from app.services.insight_geo_scope import _tract_no_transit_equity

    if has_gtfs:
        return county_equity if county_equity is not None else state_equity
    _, _, equity, _ = _tract_no_transit_equity(
        county_equity=county_equity,
        state_equity=state_equity,
        county_has_gtfs=county_has_gtfs,
        tract_geoid=geoid,
    )
    return equity


def _aggregate_tract_equities(
    tract_records: list[dict[str, Any]],
    tract_equities: dict[str, float],
    *,
    county_fips: str | None = None,
) -> float | None:
    pairs: list[tuple[float, float]] = []
    for r in tract_records:
        if county_fips is not None and str(r["county_fips"]) != county_fips:
            continue
        geoid = str(r["geoid"])
        equity = tract_equities.get(geoid)
        pop = float(r.get("population") or 0)
        if equity is None or pop <= 0:
            continue
        pairs.append((float(equity), pop))
    mean = _pop_weighted_mean(pairs)
    return round(mean, 1) if mean is not None else None


def _compute_tract_equity_map(
    tract_records: list[dict[str, Any]],
    county_disparity: dict[str, dict[str, Any]],
    *,
    state_equity: float | None,
) -> dict[str, float]:
    out: dict[str, float] = {}
    for r in tract_records:
        geoid = str(r["geoid"])
        fips = str(r["county_fips"])
        ce = county_disparity.get(fips) or {}
        equity = tract_final_equity(
            geoid=geoid,
            has_gtfs=bool(r.get("has_transit_service")),
            county_equity=ce.get("equity_score"),
            county_has_gtfs=ce.get("has_gtfs"),
            state_equity=state_equity,
        )
        if equity is not None:
            out[geoid] = round(float(equity), 1)
    return out


def aggregate_equity_scores(
    pairs: list[tuple[float, float]],
) -> float | None:
    """Population-weighted mean of tract final equity scores."""
    mean = _pop_weighted_mean(pairs)
    return round(mean, 1) if mean is not None else None


@dataclass
class EquityRollups:
    state_equity: float | None
    county_by_fips: dict[str, dict[str, Any]]
    tract_by_geoid: dict[str, float]
    county_disparity: dict[str, dict[str, Any]]
    details: dict[str, Any]


def compute_equity_rollups(
    db: Session,
    *,
    analysis_run_id: uuid.UUID | None,
    accessibility_run_id: uuid.UUID | None,
    state_fips: str | None,
) -> EquityRollups:
    """Final county/state equity = population-weighted mean of tract final equities."""
    from app.services.insights_data_prep import compute_tract_records

    resolved_analysis_id = analysis_run_id
    if resolved_analysis_id is None:
        row = db.execute(
            text(
                """
                SELECT analysis_run_id
                  FROM tract_metrics
                 WHERE derived_at IS NOT NULL
                 ORDER BY derived_at DESC
                 LIMIT 1
                """
            )
        ).first()
        if row is not None:
            resolved_analysis_id = row[0]

    tract_records = compute_tract_records(
        db,
        analysis_run_id=resolved_analysis_id,
        accessibility_run_id=accessibility_run_id,
        state_fips=state_fips,
    )
    county_disparity = _compute_county_disparity_from_tracts(tract_records)

    # Bootstrap state input for no-GTFS tract divisor (county disparity weighted by pop).
    bootstrap_pairs: list[tuple[float, float]] = []
    county_pop: dict[str, float] = {}
    for r in tract_records:
        fips = str(r["county_fips"])
        county_pop[fips] = county_pop.get(fips, 0.0) + float(r.get("population") or 0)
    for fips, info in county_disparity.items():
        score = info.get("equity_score")
        pop = county_pop.get(fips, 0.0)
        if score is not None and pop > 0:
            bootstrap_pairs.append((float(score), pop))
    state_seed = _pop_weighted_mean(bootstrap_pairs)
    state_seed = round(state_seed, 1) if state_seed is not None else None

    tract_equities = _compute_tract_equity_map(
        tract_records, county_disparity, state_equity=state_seed
    )
    state_equity = _aggregate_tract_equities(tract_records, tract_equities)

    # Second pass: no-GTFS tracts use aggregated state in min(county, state/divisor).
    if state_equity is not None and state_equity != state_seed:
        tract_equities = _compute_tract_equity_map(
            tract_records, county_disparity, state_equity=state_equity
        )
        state_equity = _aggregate_tract_equities(tract_records, tract_equities)

    county_by_fips: dict[str, dict[str, Any]] = {}
    for fips in county_disparity:
        aggregated = _aggregate_tract_equities(
            tract_records, tract_equities, county_fips=fips
        )
        base = dict(county_disparity[fips])
        base["equity_score"] = aggregated
        base["aggregation"] = "population_weighted_tract_final_equity"
        county_by_fips[fips] = base

    return EquityRollups(
        state_equity=state_equity,
        county_by_fips=county_by_fips,
        tract_by_geoid=tract_equities,
        county_disparity=county_disparity,
        details={
            "formula": "population_weighted_mean(tract_final_equity)",
            "tract_count": len(tract_equities),
            "county_count": len(county_by_fips),
            "state_bootstrap": state_seed,
            "source": "tract_final_equity_rollup",
        },
    )


def compute_county_equity_from_tracts(
    db: Session,
    *,
    analysis_run_id: uuid.UUID | None,
    accessibility_run_id: uuid.UUID | None,
    state_fips: str | None,
) -> dict[str, dict[str, Any]]:
    rollups = compute_equity_rollups(
        db,
        analysis_run_id=analysis_run_id,
        accessibility_run_id=accessibility_run_id,
        state_fips=state_fips,
    )
    return rollups.county_by_fips


def compute_state_equity_from_tracts(
    db: Session,
    *,
    analysis_run_id: uuid.UUID | None,
    accessibility_run_id: uuid.UUID | None,
    state_fips: str | None,
) -> tuple[float | None, dict[str, Any]]:
    rollups = compute_equity_rollups(
        db,
        analysis_run_id=analysis_run_id,
        accessibility_run_id=accessibility_run_id,
        state_fips=state_fips,
    )
    return rollups.state_equity, rollups.details
