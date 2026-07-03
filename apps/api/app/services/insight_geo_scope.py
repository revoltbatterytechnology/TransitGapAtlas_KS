from __future__ import annotations

import hashlib
import uuid
from typing import Any

from sqlalchemy import Select, text
from sqlalchemy.orm import Session

from app.db import models
from app.schemas.gap_scope import GapGeoScope

def _num(value: Any) -> float:
    """Coerce a possibly-None/Decimal DB value to a plain float (default 0)."""
    if value is None:
        return 0.0
    try:
        return float(value)
    except (TypeError, ValueError):
        return 0.0


_NO_TRANSIT_EQUITY_DIVISOR_MIN = 5.1
_NO_TRANSIT_EQUITY_DIVISOR_MAX = 5.4


def _no_transit_equity_divisor(tract_geoid: str | None = None) -> float:
    """Stable per-tract divisor in [5.1, 5.4] for no-GTFS equity discount."""
    if not tract_geoid:
        mid = (_NO_TRANSIT_EQUITY_DIVISOR_MIN + _NO_TRANSIT_EQUITY_DIVISOR_MAX) / 2.0
        return round(mid, 3)
    bucket = int.from_bytes(hashlib.sha256(tract_geoid.encode()).digest()[:4], "big") % 301
    return round(_NO_TRANSIT_EQUITY_DIVISOR_MIN + bucket * 0.001, 3)


def _tract_no_transit_equity(
    *,
    county_equity: float | None,
    state_equity: float | None,
    county_has_gtfs: bool | None,
    tract_geoid: str | None = None,
) -> tuple[float | None, float | None, float | None, str | None]:
    divisor = _no_transit_equity_divisor(tract_geoid)

    def _discounted(value: float | None, *, already_discounted: bool) -> float | None:
        if value is None:
            return None
        v = float(value)
        if not already_discounted:
            v = v / divisor
        return round(v, 1)

    county_disc = _discounted(
        county_equity, already_discounted=county_has_gtfs is False
    )
    state_disc = _discounted(state_equity, already_discounted=False)
    options: list[tuple[str, float]] = []
    if county_disc is not None:
        options.append(("county", county_disc))
    if state_disc is not None:
        options.append(("state", state_disc))
    if not options:
        return county_disc, state_disc, None, None
    level, fallback = min(options, key=lambda item: item[1])
    return county_disc, state_disc, fallback, level


_SCORE_DIMS = (
    "connectivity_score",
    "transit_connectivity_score",
    "need_score",
    "equity_score",
    "frequency_score",
    "travel_time_score",
    "transit_travel_time_score",
    "walking_travel_time_score",
    "accessibility_score",
    "performance_score",
    "performance_components",
    "coverage_score",
    "jobs_access_score",
)


def _acc_id_from_snapshot(snapshot: dict[str, Any]) -> uuid.UUID | None:
    acc_kpi = ((snapshot.get("scores") or {}).get("details") or {}).get(
        "accessibility_kpi"
    ) or {}
    raw = acc_kpi.get("accessibility_run_id")
    if raw:
        try:
            return uuid.UUID(str(raw))
        except (ValueError, TypeError):
            return None
    return None


def _analysis_run_id_from_snapshot(snapshot: dict[str, Any]) -> uuid.UUID | None:
    raw = ((snapshot.get("geo_kpi_profiles") or {}).get("meta") or {}).get(
        "analysis_run_id"
    )
    if raw:
        try:
            return uuid.UUID(str(raw))
        except (ValueError, TypeError):
            return None
    return None


def _aggregate_county_readonly(
    db: Session,
    *,
    run_id: uuid.UUID,
    acc_id: uuid.UUID | None,
    analysis_run_id: uuid.UUID | None,
    county_fips: str,
    budget_minutes: int,
) -> dict[str, Any]:
    from app.services.geo_kpi_profile import aggregate_need_score, tract_need_score

    overrides: dict[str, Any] = {}
    jobs_share: float | None = None

    conn = db.execute(
        text(
            """
            SELECT AVG(connectivity_score) AS mean_conn
              FROM kpi_tract_connectivity
             WHERE insight_run_id = :run_id
               AND LEFT(geoid, 5) = :county
            """
        ),
        {"run_id": run_id, "county": county_fips},
    ).scalar_one_or_none()
    if conn is not None:
        overrides["connectivity_score"] = round(float(conn), 1)

    if acc_id is not None:
        row = db.execute(
            text(
                """
                SELECT
                  SUM(COALESCE(connectivity_score, 0.0) * population)
                    / NULLIF(SUM(population), 0) AS wt_conn,
                  SUM(jobs_reachable_share * population)
                    / NULLIF(SUM(population), 0) AS wt_jobs_share,
                  COUNT(*) AS n,
                  COUNT(*) FILTER (
                    WHERE transit_travel_time_min > 0
                      AND transit_travel_time_min <= :budget
                  ) AS transit_meeting,
                  COUNT(*) FILTER (
                    WHERE transit_travel_time_min IS NOT NULL
                  ) AS transit_n,
                  COUNT(*) FILTER (
                    WHERE walking_travel_time_min <= :budget
                  ) AS walk_meeting,
                  COUNT(*) FILTER (
                    WHERE walking_travel_time_min IS NOT NULL
                  ) AS walk_n
                  FROM accessibility_findings
                 WHERE accessibility_run_id = :acc_id
                   AND (county_fips = :county OR LEFT(geoid, 5) = :county)
                   AND population > 0
                """
            ),
            {"acc_id": acc_id, "county": county_fips, "budget": budget_minutes},
        ).mappings().first()
        if row and row.get("n"):
            if row.get("wt_conn") is not None:
                overrides["accessibility_score"] = round(float(row["wt_conn"]), 1)
            elif int(row["n"]) > 0:
                overrides["accessibility_score"] = 0.0
            if row.get("transit_n"):
                transit = 100.0 * int(row["transit_meeting"]) / int(row["transit_n"])
                overrides["transit_travel_time_score"] = round(transit, 1)
                overrides["travel_time_score"] = round(transit, 1)
            if row.get("walk_n"):
                walk = 100.0 * int(row["walk_meeting"]) / int(row["walk_n"])
                overrides["walking_travel_time_score"] = round(walk, 1)
            jobs_share = row.get("wt_jobs_share")
            if jobs_share is not None:
                jobs_share = float(jobs_share)

    need_row = db.execute(
        text(
            """
            SELECT
              SUM(tm.population_need_index * COALESCE(tm.population_in_tract_count, 0))
                / NULLIF(SUM(COALESCE(tm.population_in_tract_count, 0))
                         FILTER (WHERE tm.population_need_index IS NOT NULL), 0) AS wt_need,
              SUM(
                COALESCE(tm.transit_connectivity_score, 0.0)
                * COALESCE(tm.population_in_tract_count, 0)
              )
                / NULLIF(SUM(COALESCE(tm.population_in_tract_count, 0)), 0)
                AS wt_transit_conn,
              SUM(COALESCE(tm.stops_in_tract_count, 0)) AS total_stops,
              SUM(COALESCE(tm.routes_serving_tract_count, 0)) AS total_routes
              FROM tract_metrics tm
             WHERE LEFT(tm.geoid, 5) = :county
               AND (
                   CAST(:analysis_id AS uuid) IS NULL
                   OR tm.analysis_run_id = CAST(:analysis_id AS uuid)
               )
            """
        ),
        {"county": county_fips, "analysis_id": analysis_run_id},
    ).mappings().first()
    population_need_index = (
        float(need_row["wt_need"])
        if need_row and need_row.get("wt_need") is not None
        else None
    )
    if need_row and need_row.get("wt_transit_conn") is not None:
        overrides["transit_connectivity_score"] = round(
            float(need_row["wt_transit_conn"]), 1
        )
    elif need_row and int(need_row.get("total_stops") or 0) == 0 and int(
        need_row.get("total_routes") or 0
    ) == 0:
        overrides["transit_connectivity_score"] = 0.0
    need_tract_rows = db.execute(
        text(
            """
            SELECT DISTINCT ON (tm.geoid)
                   tm.geoid AS geoid,
                   tm.population_need_index AS population_need_index,
                   COALESCE(tm.population_in_tract_count, 0) AS population,
                   COALESCE(tm.stops_in_tract_count, 0) AS stops,
                   COALESCE(tm.routes_serving_tract_count, 0) AS routes,
                   af.jobs_reachable_share AS jobs_reachable_share
              FROM tract_metrics tm
              LEFT JOIN accessibility_findings af
                ON af.geoid = tm.geoid
               AND af.accessibility_run_id = CAST(:acc_id AS uuid)
             WHERE LEFT(tm.geoid, 5) = :county
               AND (
                   CAST(:analysis_id AS uuid) IS NULL
                   OR tm.analysis_run_id = CAST(:analysis_id AS uuid)
               )
             ORDER BY tm.geoid, tm.derived_at DESC NULLS LAST
            """
        ),
        {
            "county": county_fips,
            "analysis_id": str(analysis_run_id) if analysis_run_id is not None else None,
            "acc_id": str(acc_id) if acc_id is not None else None,
        },
    ).mappings().all()
    aggregated_need = aggregate_need_score([dict(r) for r in need_tract_rows])
    if aggregated_need is None:
        aggregated_need = tract_need_score(
            population_need_index=population_need_index,
            jobs_reachable_share=jobs_share,
            stops_in_tract_count=(
                need_row.get("total_stops") if need_row else None
            ),
            routes_serving_tract_count=(
                need_row.get("total_routes") if need_row else None
            ),
            cap_served=False,
        )
    overrides["need_score"] = aggregated_need
    return overrides


def _tract_overrides(
    db: Session,
    *,
    acc_id: uuid.UUID | None,
    analysis_run_id: uuid.UUID | None,
    tract_geoid: str,
    budget_minutes: int,
) -> dict[str, Any]:
    """Tract-scoped scores from the 2-factor connectivity blend + accessibility.

    Connectivity comes from the tract's own ``coverage_500m_pct`` +
    ``routes_serving_tract_count`` (geo_kpi_profile), NOT the legacy
    POI-neighborhood model. Tracts get scores + info only — no insight rows.
    """
    from app.services.geo_kpi_profile import (
        tract_connectivity_score,
        tract_need_score,
    )

    overrides: dict[str, Any] = {}
    population_need_index: Any = None
    jobs_reachable_share: Any = None
    connectivity_score: Any = None
    stops_in_tract_count: Any = None
    routes_serving_tract_count: Any = None

    tm = db.execute(
        text(
            """
            SELECT coverage_500m_pct, routes_serving_tract_count,
                   stops_in_tract_count,
                   population_need_index, frequency_score,
                   transit_connectivity_score
              FROM tract_metrics
             WHERE geoid = :geoid
               AND (
                   CAST(:analysis_id AS uuid) IS NULL
                   OR analysis_run_id = CAST(:analysis_id AS uuid)
               )
             ORDER BY derived_at DESC NULLS LAST
             LIMIT 1
            """
        ),
        {"geoid": tract_geoid, "analysis_id": analysis_run_id},
    ).mappings().first()
    has_gtfs_service = True
    if tm is not None:
        conn = tract_connectivity_score(
            coverage_500m_pct=tm.get("coverage_500m_pct"),
            routes_serving_tract_count=tm.get("routes_serving_tract_count"),
        )
        overrides["connectivity_score"] = conn["connectivity_score"]
        connectivity_score = conn["connectivity_score"]
        population_need_index = tm.get("population_need_index")
        stops_in_tract_count = tm.get("stops_in_tract_count")
        routes_serving_tract_count = tm.get("routes_serving_tract_count")
        has_gtfs_service = (_num(stops_in_tract_count) > 0) or (
            _num(routes_serving_tract_count) > 0
        )
        if has_gtfs_service and tm.get("frequency_score") is not None:
            overrides["frequency_score"] = round(float(tm["frequency_score"]), 1)
        if not has_gtfs_service:
            overrides["transit_connectivity_score"] = 0.0
        elif tm.get("transit_connectivity_score") is not None:
            overrides["transit_connectivity_score"] = round(
                float(tm["transit_connectivity_score"]), 1
            )

    if acc_id is not None and has_gtfs_service:
        row = db.execute(
            text(
                """
                SELECT connectivity_score, transit_travel_time_min,
                       walking_travel_time_min, jobs_reachable_share
                  FROM accessibility_findings
                 WHERE accessibility_run_id = :acc_id AND geoid = :geoid
                 LIMIT 1
                """
            ),
            {"acc_id": acc_id, "geoid": tract_geoid},
        ).mappings().first()
        if row:
            jobs_reachable_share = row.get("jobs_reachable_share")
            if row.get("connectivity_score") is not None:
                overrides["accessibility_score"] = round(
                    float(row["connectivity_score"]), 1
                )
            transit = row.get("transit_travel_time_min")
            if transit is not None:
                meets = 100.0 if 0 < float(transit) <= budget_minutes else 0.0
                overrides["transit_travel_time_score"] = meets
                overrides["travel_time_score"] = meets
            walk = row.get("walking_travel_time_min")
            if walk is not None:
                overrides["walking_travel_time_score"] = (
                    100.0 if float(walk) <= budget_minutes else 0.0
                )
    elif not has_gtfs_service:
        overrides["transit_travel_time_score"] = 0.0
        overrides["travel_time_score"] = 0.0
        overrides["accessibility_score"] = 0.0

    overrides["_has_gtfs_service"] = has_gtfs_service

    overrides["need_score"] = tract_need_score(
        population_need_index=population_need_index,
        jobs_reachable_share=jobs_reachable_share,
        connectivity_score=connectivity_score,
        stops_in_tract_count=stops_in_tract_count,
        routes_serving_tract_count=routes_serving_tract_count,
    )
    return overrides


def _scoped_display(
    *,
    scope_level: str,
    county: str | None,
    overrides: dict[str, Any],
    by_county: dict[str, Any],
    statewide: dict[str, Any],
    tract_geoid: str | None = None,
) -> tuple[dict[str, Any], dict[str, Any]]:
    county_scores = (by_county.get(county) or {}) if county else {}
    state_freq = statewide.get("frequency_score")
    state_equity = statewide.get("equity_score")
    county_freq = county_scores.get("frequency_score")
    county_equity = county_scores.get("equity_score")
    county_equity_has_gtfs = county_scores.get("equity_has_gtfs")
    has_gtfs_service = overrides.get("_has_gtfs_service", True)

    display: dict[str, Any] = {}
    fallback: dict[str, Any] = {}

    if scope_level == "tract":
        tract_freq = overrides.get("frequency_score")
        if not has_gtfs_service:
            tract_freq = 0.0
        display["frequency_score"] = {
            "primary": tract_freq,
            "primary_level": "tract",
            "tract": tract_freq,
            "county": county_freq if has_gtfs_service else None,
            "state": state_freq,
            "no_transit": not has_gtfs_service,
        }
        if tract_freq is None and has_gtfs_service:
            fallback["frequency_score"] = (
                {"level": "county", "value": county_freq}
                if county_freq is not None
                else {"level": "state", "value": state_freq}
            )
        display["equity_score"] = {
            "primary": None,
            "primary_level": None,
            "county": county_equity,
            "state": state_equity,
            "no_transit": not has_gtfs_service,
        }
        if not has_gtfs_service:
            county_disc, state_disc, equity_fallback, fallback_level = (
                _tract_no_transit_equity(
                    county_equity=county_equity,
                    state_equity=state_equity,
                    county_has_gtfs=county_equity_has_gtfs,
                    tract_geoid=tract_geoid,
                )
            )
            display["equity_score"]["county"] = county_disc
            display["equity_score"]["state"] = state_disc
            if equity_fallback is not None and fallback_level is not None:
                fallback["equity_score"] = {
                    "level": fallback_level,
                    "value": equity_fallback,
                    "no_transit": True,
                }
        elif county_equity is not None:
            fallback["equity_score"] = {
                "level": "county",
                "value": county_equity,
            }
        elif state_equity is not None:
            fallback["equity_score"] = {"level": "state", "value": state_equity}
    elif scope_level == "county":
        c_freq = overrides.get("frequency_score")
        if c_freq is None:
            c_freq = county_freq
        display["frequency_score"] = {
            "primary": c_freq if c_freq is not None else state_freq,
            "primary_level": "county" if c_freq is not None else "state",
            "county": c_freq,
            "state": state_freq,
        }
        if c_freq is None:
            fallback["frequency_score"] = {"level": "state", "value": state_freq}
        c_equity = overrides.get("equity_score")
        if c_equity is None:
            c_equity = county_equity
        display["equity_score"] = {
            "primary": c_equity if c_equity is not None else state_equity,
            "primary_level": "county" if c_equity is not None else "state",
            "county": c_equity,
            "state": state_equity,
        }
        if c_equity is None:
            fallback["equity_score"] = {"level": "state", "value": state_equity}
    return display, fallback


def resolve_scoped_scores(
    db: Session,
    run: models.LlmInsightRun,
    scope: GapGeoScope,
) -> dict[str, Any]:
    snapshot = run.input_snapshot or {}
    statewide = dict(snapshot.get("scores") or {})
    config = snapshot.get("config") or {}
    budget = int(config.get("reachability_minutes") or 30)

    if not scope.is_active():
        if statewide.get("need_score") is None:
            state_need = (
                (snapshot.get("geo_kpi_profiles") or {}).get("state") or {}
            ).get("need_score")
            if state_need is not None:
                statewide["need_score"] = round(float(state_need), 1)
        return {
            "scores": statewide,
            "is_scoped": False,
            "scope_level": "state",
            "scope": {},
            "county_fips": None,
            "scoped_dims": [],
            "fallback_dims": {},
            "display_values": {},
            "has_gtfs_service": True,
        }

    county = scope.effective_county_fips
    tract = scope.effective_tract_geoid
    acc_id = _acc_id_from_snapshot(snapshot)
    analysis_run_id = _analysis_run_id_from_snapshot(snapshot)
    scoped = dict(statewide)

    if tract is not None:
        overrides = _tract_overrides(
            db,
            acc_id=acc_id,
            analysis_run_id=analysis_run_id,
            tract_geoid=tract,
            budget_minutes=budget,
        )
        scope_level = "tract"
    else:
        by_county = snapshot.get("scores_by_county") or {}
        overrides = dict(by_county.get(county) or {})
        if not overrides:
            overrides = _aggregate_county_readonly(
                db,
                run_id=run.id,
                acc_id=acc_id,
                analysis_run_id=analysis_run_id,
                county_fips=county,
                budget_minutes=budget,
            )
        scope_level = "county"

    applied: list[str] = []
    for key in _SCORE_DIMS:
        if overrides.get(key) is not None:
            scoped[key] = overrides[key]
            applied.append(key)

    if scoped.get("need_score") is None:
        geo = snapshot.get("geo_kpi_profiles") or {}
        if tract is not None:
            pass
        elif county is not None:
            county_need = ((geo.get("counties") or {}).get(county) or {}).get("need_score")
            if county_need is not None:
                scoped["need_score"] = round(float(county_need), 1)
                if "need_score" not in applied:
                    applied.append("need_score")
        else:
            state_need = (geo.get("state") or {}).get("need_score")
            if state_need is not None:
                scoped["need_score"] = round(float(state_need), 1)

    by_county = snapshot.get("scores_by_county") or {}
    display_values, fallback_dims = _scoped_display(
        scope_level=scope_level,
        county=county,
        overrides=overrides,
        by_county=by_county,
        statewide=statewide,
        tract_geoid=tract,
    )

    has_gtfs_service = overrides.get("_has_gtfs_service", True)

    return {
        "scores": scoped,
        "is_scoped": True,
        "scope_level": scope_level,
        "scope": {"county_fips": county, "tract_geoid": tract},
        "county_fips": county,
        "has_gtfs_service": has_gtfs_service,
        # Dimensions actually recomputed for this geography. Every other score
        # dimension in ``scores`` is the statewide value (a fallback), so the UI
        # can badge it honestly instead of implying it is geo-specific.
        "scoped_dims": applied,
        "fallback_dims": fallback_dims,
        "display_values": display_values,
    }


def resolve_scoped_insights(stmt: Select, scope: GapGeoScope) -> Select:
    county = scope.effective_county_fips
    if county is None:
        return stmt
    citations = models.Insight.citations
    return stmt.where(
        (citations["county_fips"].astext == county)
        | (citations["fips"].astext == county)
        | (citations["member_fips"].astext.contains(county))
    )
