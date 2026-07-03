"""Deterministic KPI engine for the AI Insights track.

Computes six scores from PostGIS GTFS + Census tables plus ingested destination
points (Overpass fallback when ingest has not run):

* Connectivity Score        - share of OSM destinations reachable from any stop
                              under the configured time budget (heuristic).
* Need / Demand Pressure    - population-weighted mean of mobility_need_score.
* Equity Score              - 1 - gap between connectivity in high-need vs
                              low-need tracts (split at the median).
* Frequency Score           - 0..100 from schedule headways when available,
                              else percentile rank of scope median trips/stop
                              vs state (or scope) stop distribution.
* Travel Time Score         - 0..100 from ``min(1, budget / median)`` heuristic
                              minutes (best = at or under budget).
* Accessibility Score       - 0..100 from ``100 / (1 + log(1 + mean_km))`` to the
                              nearest bus hub stop (``route_type = 3``).

All formulas are deterministic. LLM narration happens elsewhere (insights.py).
The engine is read-only against PostGIS; nothing in this module writes to
gap_findings or imports from gap_analysis.py.
"""

from __future__ import annotations

import json
import logging
import math
import statistics
import uuid
from dataclasses import dataclass
from typing import Any, Callable, Sequence

from sqlalchemy import bindparam, text
from sqlalchemy.dialects.postgresql import ARRAY, UUID as PGUUID
from sqlalchemy.orm import Session

from app.schemas.analyses import (
    CategoryReachability,
    InsightConfig,
    InsightScope,
    ScoreSet,
    StudyAreaScope,
)
from app.services.kpi_destinations import resolve_kpi_destinations
from app.services.osm_destinations import (
    CATEGORIES,
    Destination,
    DestinationFetchResult,
)
from app.services.state_scope import default_state_fips

logger = logging.getLogger(__name__)

KpiStepLogger = Callable[[str, str, dict[str, Any] | None], None]

KANSAS_BBOX = (-102.05, 36.99, -94.59, 40.0)

WALK_SPEED_KMH = 4.5
TRANSIT_SPEED_KMH = 35.0
DEG_TO_KM_LAT = 111.0

# GTFS route_type used to define accessibility "hub" stops. Kansas PoC is bus-only.
HUB_ROUTE_TYPE = 3
HUB_DEFINITION_LABEL = "gtfs_route_type_3_bus"

MAX_HEURISTIC_TRAVEL_MINUTES = 300.0


def _state_reference_bbox(
    state_fips: str | None,
    scope_bbox: tuple[float, float, float, float],
) -> tuple[float, float, float, float]:
    """Baseline distribution bbox: statewide when Kansas, else study scope."""
    if (state_fips or "").strip().zfill(2) == "20":
        return KANSAS_BBOX
    return scope_bbox


def percentile_rank(value: float, samples: Sequence[float]) -> float | None:
    """Empirical percentile in [0, 1] using averaged ranks for ties."""
    if not samples:
        return None
    sorted_vals = sorted(float(x) for x in samples)
    n = len(sorted_vals)
    less = sum(1 for x in sorted_vals if x < value)
    equal = sum(1 for x in sorted_vals if x == value)
    return (less + 0.5 * equal) / n


def accessibility_score_from_mean_km(mean_km: float) -> float:
    """Log decay: 100 / (1 + log(1 + km)) — diminishing penalty for distance."""
    km = max(0.0, float(mean_km))
    return 100.0 / (1.0 + math.log(1.0 + km))


@dataclass
class _StopRow:
    pk: str
    stop_id: str
    name: str | None
    lon: float
    lat: float
    is_hub: bool


def _bbox_from_scope(scope: StudyAreaScope | None) -> tuple[float, float, float, float]:
    if scope is None or not scope.is_set():
        return KANSAS_BBOX
    assert scope.center_lon is not None
    assert scope.center_lat is not None
    assert scope.radius_m is not None
    deg_lat = (scope.radius_m / 1000.0) / DEG_TO_KM_LAT
    deg_lon = deg_lat / max(math.cos(math.radians(scope.center_lat)), 0.01)
    minx = max(KANSAS_BBOX[0] - 2.0, scope.center_lon - deg_lon)
    maxx = min(KANSAS_BBOX[2] + 2.0, scope.center_lon + deg_lon)
    miny = max(KANSAS_BBOX[1] - 2.0, scope.center_lat - deg_lat)
    maxy = min(KANSAS_BBOX[3] + 2.0, scope.center_lat + deg_lat)
    return (minx, miny, maxx, maxy)


def _feed_filter_clause(
    *,
    feed_ids: list | None,
    feed_import_id: uuid.UUID | None,
    alias: str = "s",
) -> str:
    if feed_import_id is not None:
        return f" AND {alias}.feed_import_id = :feed_import_id "
    if feed_ids:
        return f" AND {alias}.feed_id = ANY(:feed_ids) "
    return ""


def _bind_feed_params(
    sql,
    *,
    feed_ids: list | None,
    feed_import_id: uuid.UUID | None,
):
    if feed_import_id is not None:
        return sql
    if feed_ids:
        return sql.bindparams(bindparam("feed_ids", type_=ARRAY(PGUUID(as_uuid=True))))
    return sql


def _add_feed_params(
    params: dict[str, Any],
    *,
    feed_ids: list | None,
    feed_import_id: uuid.UUID | None,
) -> None:
    if feed_import_id is not None:
        params["feed_import_id"] = feed_import_id
    elif feed_ids:
        params["feed_ids"] = feed_ids


def _load_stops(
    db: Session,
    *,
    bbox: tuple[float, float, float, float],
    feed_ids: list | None,
    feed_import_id: uuid.UUID | None,
) -> list[_StopRow]:
    feed_clause = _feed_filter_clause(
        feed_ids=feed_ids,
        feed_import_id=feed_import_id,
        alias="s",
    )

    sql = text(
        f"""
        SELECT
            s.pk::text AS pk,
            s.stop_id AS stop_id,
            s.name AS name,
            ST_X(s.geom) AS lon,
            ST_Y(s.geom) AS lat,
            EXISTS (
                SELECT 1
                FROM stop_times st
                JOIN trips t
                  ON t.feed_id = st.feed_id
                 AND t.feed_import_id = st.feed_import_id
                 AND t.trip_id = st.trip_id
                JOIN routes r
                  ON r.feed_id = t.feed_id
                 AND r.feed_import_id = t.feed_import_id
                 AND r.route_id = t.route_id
                WHERE st.feed_id = s.feed_id
                  AND st.feed_import_id = s.feed_import_id
                  AND st.stop_id = s.stop_id
                  AND r.route_type = :hub_route_type
            ) AS is_hub
        FROM stops s
        WHERE s.geom IS NOT NULL
          AND s.geom && ST_MakeEnvelope(:minx, :miny, :maxx, :maxy, 4326)
          {feed_clause}
        """
    )
    sql = _bind_feed_params(
        sql, feed_ids=feed_ids, feed_import_id=feed_import_id
    )

    params: dict[str, Any] = {
        "minx": bbox[0],
        "miny": bbox[1],
        "maxx": bbox[2],
        "maxy": bbox[3],
        "hub_route_type": HUB_ROUTE_TYPE,
    }
    _add_feed_params(
        params, feed_ids=feed_ids, feed_import_id=feed_import_id
    )

    rows = db.execute(sql, params).mappings().all()
    return [
        _StopRow(
            pk=str(r["pk"]),
            stop_id=str(r["stop_id"]),
            name=r["name"],
            lon=float(r["lon"]),
            lat=float(r["lat"]),
            is_hub=bool(r["is_hub"]),
        )
        for r in rows
    ]


def _haversine_km(lon1: float, lat1: float, lon2: float, lat2: float) -> float:
    r = 6371.0
    p1 = math.radians(lat1)
    p2 = math.radians(lat2)
    dphi = p2 - p1
    dlmb = math.radians(lon2 - lon1)
    a = math.sin(dphi / 2) ** 2 + math.cos(p1) * math.cos(p2) * math.sin(dlmb / 2) ** 2
    return 2 * r * math.asin(math.sqrt(a))


@dataclass
class _StopSpatialIndex:
    """In-memory spatial index over stop coordinates for fast nearest-stop lookups.

    Uses ``scipy.spatial.cKDTree`` when SciPy is installed; otherwise falls back to
    a NumPy candidate filter (still much faster than a pure-Python loop).
    """

    _stops: list[_StopRow]
    _tree: Any
    _coords: Any
    _use_scipy: bool

    @classmethod
    def build(cls, stops: Sequence[_StopRow]) -> _StopSpatialIndex:
        stop_list = list(stops)
        if not stop_list:
            return cls(_stops=[], _tree=None, _coords=None, _use_scipy=False)
        import numpy as np

        mean_lat = sum(s.lat for s in stop_list) / len(stop_list)
        scale_lon = DEG_TO_KM_LAT * max(math.cos(math.radians(mean_lat)), 0.01)
        coords = np.array(
            [[s.lon * scale_lon, s.lat * DEG_TO_KM_LAT] for s in stop_list],
            dtype=np.float64,
        )
        try:
            from scipy.spatial import cKDTree

            return cls(_stops=stop_list, _tree=cKDTree(coords), _coords=coords, _use_scipy=True)
        except ImportError:
            logger.info(
                "scipy not installed; KPI stop index using numpy fallback "
                "(rebuild API image with scipy in requirements.txt for best performance)"
            )
            return cls(_stops=stop_list, _tree=None, _coords=coords, _use_scipy=False)

    def _candidate_indices(
        self,
        point_lon: float,
        point_lat: float,
        *,
        k: int,
    ) -> list[int]:
        if self._coords is None or not self._stops:
            return []
        import numpy as np

        k_query = min(max(k, 1), len(self._stops))
        if self._use_scipy and self._tree is not None:
            scale_lon = DEG_TO_KM_LAT * max(math.cos(math.radians(point_lat)), 0.01)
            query = [point_lon * scale_lon, point_lat * DEG_TO_KM_LAT]
            _, indices = self._tree.query(query, k=k_query)
            if k_query == 1:
                return [int(indices)]
            return [int(i) for i in indices]

        scale_lon = DEG_TO_KM_LAT * max(math.cos(math.radians(point_lat)), 0.01)
        qx = point_lon * scale_lon
        qy = point_lat * DEG_TO_KM_LAT
        dx = self._coords[:, 0] - qx
        dy = self._coords[:, 1] - qy
        approx = dx * dx + dy * dy
        if k_query >= len(self._stops):
            return list(range(len(self._stops)))
        return np.argpartition(approx, k_query - 1)[:k_query].tolist()

    def nearest_stop_km(
        self,
        point_lon: float,
        point_lat: float,
        *,
        k: int = 5,
        max_walk_km: float | None = None,
    ) -> tuple[float, _StopRow | None]:
        if not self._stops:
            return math.inf, None
        best = math.inf
        best_stop: _StopRow | None = None
        for idx in self._candidate_indices(point_lon, point_lat, k=k):
            s = self._stops[idx]
            d = _haversine_km(point_lon, point_lat, s.lon, s.lat)
            if d < best:
                best = d
                best_stop = s
        if max_walk_km is not None and best > max_walk_km:
            return math.inf, None
        return best, best_stop


def _nearest_stop_km(
    point_lon: float,
    point_lat: float,
    stops: Sequence[_StopRow],
    *,
    stop_index: _StopSpatialIndex | None = None,
    max_walk_km: float | None = None,
) -> tuple[float, _StopRow | None]:
    if stop_index is not None:
        return stop_index.nearest_stop_km(
            point_lon, point_lat, max_walk_km=max_walk_km
        )
    best = math.inf
    best_stop: _StopRow | None = None
    for s in stops:
        d = _haversine_km(point_lon, point_lat, s.lon, s.lat)
        if d < best:
            best = d
            best_stop = s
    if max_walk_km is not None and best > max_walk_km:
        return math.inf, None
    return best, best_stop


def _heuristic_travel_minutes(
    origin: tuple[float, float],
    destination: tuple[float, float],
    stops: Sequence[_StopRow],
    *,
    stop_index: _StopSpatialIndex | None = None,
    walk_threshold_m: float | None = None,
    max_travel_minutes: float = MAX_HEURISTIC_TRAVEL_MINUTES,
) -> float | None:
    """Origin walks to nearest stop, straight-line transit, then walk to destination."""

    if not stops:
        return None
    max_walk_km = (walk_threshold_m / 1000.0) if walk_threshold_m else None
    walk_a_km, stop_a = _nearest_stop_km(
        origin[0], origin[1], stops, stop_index=stop_index, max_walk_km=max_walk_km
    )
    walk_b_km, stop_b = _nearest_stop_km(
        destination[0],
        destination[1],
        stops,
        stop_index=stop_index,
        max_walk_km=max_walk_km,
    )
    if stop_a is None or stop_b is None:
        return None
    transit_km = _haversine_km(stop_a.lon, stop_a.lat, stop_b.lon, stop_b.lat)
    total_min = (
        (walk_a_km / WALK_SPEED_KMH) * 60.0
        + (transit_km / TRANSIT_SPEED_KMH) * 60.0
        + (walk_b_km / WALK_SPEED_KMH) * 60.0
    )
    if total_min > max_travel_minutes:
        return None
    return total_min


def _connectivity(
    *,
    destinations: list[Destination],
    stops: list[_StopRow],
    origins: list[tuple[float, float]],
    minutes_budget: int,
    stop_index: _StopSpatialIndex | None = None,
    walk_threshold_m: float | None = None,
) -> tuple[float | None, list[CategoryReachability], list[float]]:
    if not destinations or not origins or not stops:
        empty = [
            CategoryReachability(category=c, total_count=sum(1 for d in destinations if d.category == c), reachable_count=0, reachable_share=None)
            for c in CATEGORIES
        ]
        return (None, empty, [])

    cat_counts: dict[str, dict[str, int]] = {c: {"total": 0, "reachable": 0} for c in CATEGORIES}
    travel_times: list[float] = []

    for d in destinations:
        cat_counts.setdefault(d.category, {"total": 0, "reachable": 0})
        cat_counts[d.category]["total"] += 1
        best_min: float | None = None
        for origin in origins:
            t = _heuristic_travel_minutes(
                origin,
                (d.lon, d.lat),
                stops,
                stop_index=stop_index,
                walk_threshold_m=walk_threshold_m,
            )
            if t is None:
                continue
            if best_min is None or t < best_min:
                best_min = t
        if best_min is None:
            continue
        travel_times.append(best_min)
        if best_min <= minutes_budget:
            cat_counts[d.category]["reachable"] += 1

    rows: list[CategoryReachability] = []
    total_total = 0
    total_reach = 0
    for c in CATEGORIES:
        t = cat_counts.get(c, {"total": 0, "reachable": 0})["total"]
        r = cat_counts.get(c, {"total": 0, "reachable": 0})["reachable"]
        total_total += t
        total_reach += r
        share = (r / t) if t > 0 else None
        rows.append(
            CategoryReachability(
                category=c,
                total_count=t,
                reachable_count=r,
                reachable_share=share,
            )
        )
    overall = (total_reach / total_total) if total_total > 0 else None
    return (overall, rows, travel_times)


def _schedule_frequency_score(
    db: Session,
    *,
    feed_ids: list | None,
    feed_import_id: uuid.UUID | None,
    on_step: KpiStepLogger | None = None,
) -> tuple[float | None, dict[str, Any]]:
    """Schedule-derived frequency score from ``frequency_metrics.per_feed_frequency``.

    Returns ``None`` when no rows were aggregated (callers fall back to
    percentile-ranked trips-per-stop vs the reference bbox).
    """
    try:
        from app.services.frequency_metrics import per_feed_frequency
    except ImportError:
        return None, {}
    try:
        with db.begin_nested():
            rows = per_feed_frequency(db, feed_import_id=feed_import_id)
    except Exception as exc:  # noqa: BLE001
        logger.exception("schedule frequency rollup failed")
        if on_step is not None:
            on_step(
                "kpi_frequency_schedule_warn",
                f"schedule frequency unavailable, using heuristic fallback ({type(exc).__name__})",
                {"error": str(exc)},
            )
        return None, {"schedule_error": True}
    if not rows:
        return None, {}
    if feed_ids:
        feed_set = {str(f) for f in feed_ids}
        rows = [r for r in rows if r.get("feed_id") in feed_set]
        if not rows:
            return None, {}
    scores = [r["frequency_score"] for r in rows if r.get("frequency_score") is not None]
    if not scores:
        return None, {"feeds_evaluated": len(rows)}
    headways = [r["median_peak_headway_min"] for r in rows if r.get("median_peak_headway_min") is not None]
    return (
        sum(scores) / len(scores),
        {
            "source": "schedule",
            "feeds_evaluated": len(rows),
            "average_median_peak_headway_min": (
                round(sum(headways) / len(headways), 1) if headways else None
            ),
            "feeds": rows[:25],
        },
    )


def _trips_per_stop_values(
    db: Session,
    *,
    bbox: tuple[float, float, float, float],
    feed_ids: list | None,
    feed_import_id: uuid.UUID | None,
) -> list[float]:
    feed_clause = _feed_filter_clause(
        feed_ids=feed_ids,
        feed_import_id=feed_import_id,
        alias="s",
    )
    sql = text(
        f"""
        WITH bbox_stops AS (
            SELECT s.feed_id, s.feed_import_id, s.stop_id
            FROM stops s
            WHERE s.geom IS NOT NULL
              AND s.geom && ST_MakeEnvelope(:minx, :miny, :maxx, :maxy, 4326)
              {feed_clause}
        ),
        trips_per_stop AS (
            SELECT COUNT(DISTINCT st.trip_id)::float AS trips
            FROM bbox_stops bs
            JOIN stop_times st
              ON st.feed_id = bs.feed_id
             AND st.feed_import_id = bs.feed_import_id
             AND st.stop_id = bs.stop_id
            GROUP BY bs.feed_id, bs.feed_import_id, bs.stop_id
        )
        SELECT trips FROM trips_per_stop
        """
    )
    sql = _bind_feed_params(
        sql, feed_ids=feed_ids, feed_import_id=feed_import_id
    )
    params: dict[str, Any] = {
        "minx": bbox[0],
        "miny": bbox[1],
        "maxx": bbox[2],
        "maxy": bbox[3],
    }
    _add_feed_params(
        params, feed_ids=feed_ids, feed_import_id=feed_import_id
    )
    rows = db.execute(sql, params).mappings().all()
    return [float(r["trips"]) for r in rows]


def _tract_frequency_rollup(
    db: Session, *, state_fips: str
) -> tuple[float | None, dict[str, Any]]:
    try:
        with db.begin_nested():
            row = db.execute(
                text(
                    """
                WITH latest AS (
                    SELECT analysis_run_id
                      FROM tract_metrics
                     WHERE state_fips = :state_fips AND derived_at IS NOT NULL
                     ORDER BY derived_at DESC
                     LIMIT 1
                )
                SELECT
                    SUM(tm.population_in_tract_count * tm.frequency_score)
                        / NULLIF(SUM(tm.population_in_tract_count)
                                 FILTER (WHERE tm.frequency_score IS NOT NULL
                                           AND tm.frequency_score > 0), 0)
                        AS frequency_score,
                    COUNT(*) FILTER (WHERE tm.frequency_score IS NOT NULL
                                       AND tm.frequency_score > 0) AS n_tracts
                  FROM tract_metrics tm
                  JOIN latest l ON l.analysis_run_id = tm.analysis_run_id
                 WHERE tm.state_fips = :state_fips
                """
                ),
                {"state_fips": state_fips.zfill(2)},
            ).mappings().first()
    except Exception as exc:  # noqa: BLE001
        logger.exception("tract frequency rollup failed")
        return None, {"tract_rollup_error": type(exc).__name__}
    if not row or row["frequency_score"] is None:
        return None, {}
    return (
        float(row["frequency_score"]),
        {
            "source": "tract_pop_weighted",
            "normalization": "stop_headway -> tract mean -> county/state pop-weighted",
            "tracts_evaluated": int(row["n_tracts"] or 0),
        },
    )


def _frequency_score(
    db: Session,
    *,
    bbox: tuple[float, float, float, float],
    reference_bbox: tuple[float, float, float, float],
    feed_ids: list | None,
    feed_import_id: uuid.UUID | None,
    state_fips: str | None = None,
    on_step: KpiStepLogger | None = None,
) -> tuple[float | None, dict[str, Any]]:
    if state_fips:
        tract_score, tract_details = _tract_frequency_rollup(db, state_fips=state_fips)
        if tract_score is not None:
            return tract_score, tract_details

    schedule_score, schedule_details = _schedule_frequency_score(
        db,
        feed_ids=feed_ids,
        feed_import_id=feed_import_id,
        on_step=on_step,
    )
    if schedule_score is not None:
        schedule_details = {
            **schedule_details,
            "normalization": "schedule_headway_breakpoints",
        }
        return schedule_score, schedule_details

    scope_values = _trips_per_stop_values(
        db,
        bbox=bbox,
        feed_ids=feed_ids,
        feed_import_id=feed_import_id,
    )
    if not scope_values:
        return None, {"stop_count": 0}

    reference_values = _trips_per_stop_values(
        db,
        bbox=reference_bbox,
        feed_ids=feed_ids,
        feed_import_id=feed_import_id,
    )
    if not reference_values:
        reference_values = scope_values

    scope_median = float(statistics.median(scope_values))
    scope_avg = float(statistics.mean(scope_values))
    pct = percentile_rank(scope_median, reference_values)
    score = 100.0 * (pct if pct is not None else 0.5)

    ref_p25 = float(statistics.quantiles(reference_values, n=4)[0])
    ref_p75 = float(statistics.quantiles(reference_values, n=4)[2])

    return (
        score,
        {
            "source": "trips_per_stop_percentile",
            "normalization": "percentile_vs_reference_bbox",
            "stop_count": len(scope_values),
            "reference_stop_count": len(reference_values),
            "avg_trips_per_stop": round(scope_avg, 2),
            "median_trips_per_stop": round(scope_median, 2),
            "percentile_rank": round(pct, 4) if pct is not None else None,
            "reference_p25_trips": round(ref_p25, 2),
            "reference_p75_trips": round(ref_p75, 2),
            "scope_bbox": list(bbox),
            "reference_bbox": list(reference_bbox),
        },
    )


def _accessibility_score(
    *,
    hub_stops: list[_StopRow],
    census_rows: list[dict[str, Any]],
    hub_index: _StopSpatialIndex | None = None,
) -> tuple[float | None, dict[str, Any]]:
    if not hub_stops or not census_rows:
        return None, {
            "reason": "missing inputs",
            "hub_definition": HUB_DEFINITION_LABEL,
            "hub_stop_count": len(hub_stops),
        }
    total_pop = 0.0
    weighted_km = 0.0
    distances_km: list[float] = []
    for row in census_rows:
        pop = float(row.get("population") or 0)
        if pop <= 0 or row.get("lon") is None or row.get("lat") is None:
            continue
        d, _ = _nearest_stop_km(
            float(row["lon"]), float(row["lat"]), hub_stops, stop_index=hub_index
        )
        if not math.isfinite(d):
            continue
        distances_km.append(d)
        weighted_km += d * pop
        total_pop += pop
    if total_pop <= 0:
        return None, {
            "reason": "no population in scope",
            "hub_definition": HUB_DEFINITION_LABEL,
            "hub_stop_count": len(hub_stops),
        }
    mean_km = weighted_km / total_pop
    max_km = max(distances_km) if distances_km else None
    score = accessibility_score_from_mean_km(mean_km)
    return score, {
        "hub_definition": HUB_DEFINITION_LABEL,
        "hub_stop_count": len(hub_stops),
        "weighted_mean_km": round(mean_km, 3),
        "max_distance_km": round(max_km, 3) if max_km is not None else None,
        "tract_count": len(distances_km),
        "formula": "log_decay_100_over_1_plus_log1p_km",
    }


# Census rows are loaded by ``census_context.load_census_rows``; the wrapper is
# kept here for backwards compatibility with callers that pass plain dicts.


def _need_score(
    census_rows: list[dict[str, Any]],
    *,
    access_deficit: float | None = None,
    jobs_reachable_share: float | None = None,
) -> tuple[float, dict[str, Any]]:
    """Blend socioeconomic need with access deficit; never returns null."""
    from app.services.geo_kpi_profile import DEFAULT_NEED_SCORE, tract_need_score

    total_pop = 0.0
    weighted = 0.0
    samples = 0
    for row in census_rows:
        pop = float(row.get("population") or 0)
        score = row.get("composite_need_score")
        if score is None:
            score = row.get("population_need_index")
        if score is None:
            score = row.get("mobility_need_score")
        if score is None or pop <= 0:
            continue
        weighted += float(score) * pop
        total_pop += pop
        samples += 1

    socioeconomic_raw = (weighted / total_pop) if total_pop > 0 else None
    jobs_share = jobs_reachable_share
    if jobs_share is None and access_deficit is not None:
        jobs_share = max(0.0, 1.0 - float(access_deficit))

    final = tract_need_score(
        population_need_index=socioeconomic_raw,
        jobs_reachable_share=jobs_share,
    )
    details: dict[str, Any] = {
        "samples": samples,
        "socioeconomic_raw": round(socioeconomic_raw, 4) if socioeconomic_raw is not None else None,
        "formula": "0.3*socioeconomic_need+0.7*access_deficit",
        "uses_composite_need": True,
        "defaulted": final == DEFAULT_NEED_SCORE and samples == 0 and jobs_share is None,
    }
    if jobs_share is not None:
        details["access_deficit"] = round(max(0.0, 1.0 - float(jobs_share)), 4)
        details["weighted_jobs_share"] = round(float(jobs_share), 4)
    elif access_deficit is not None:
        details["access_deficit"] = round(float(access_deficit), 4)
    elif socioeconomic_raw is not None:
        details["weighted_raw"] = round(socioeconomic_raw, 4)
    return final, details


def _load_tract_need_inputs(
    db: Session,
    *,
    state_fips: str,
    acc_id: uuid.UUID | None,
    analysis_run_id: uuid.UUID | None = None,
) -> list[dict[str, Any]]:
    """Per-tract need inputs (latest tract_metrics row per geoid + r5 jobs share).

    One row per tract with the fields :func:`aggregate_need_score` expects, so
    county/state need can be built by aggregating individual tract scores rather
    than re-running the formula on aggregate inputs.
    """
    rows = db.execute(
        text(
            """
            SELECT DISTINCT ON (tm.geoid)
                   tm.geoid AS geoid,
                   LEFT(tm.geoid, 5) AS county,
                   tm.population_need_index AS population_need_index,
                   COALESCE(tm.population_in_tract_count, 0) AS population,
                   COALESCE(tm.stops_in_tract_count, 0) AS stops,
                   COALESCE(tm.routes_serving_tract_count, 0) AS routes,
                   af.jobs_reachable_share AS jobs_reachable_share
              FROM tract_metrics tm
              LEFT JOIN accessibility_findings af
                ON af.geoid = tm.geoid
               AND af.accessibility_run_id = CAST(:acc_id AS uuid)
             WHERE tm.state_fips = :state_fips
               AND (
                   CAST(:analysis_id AS uuid) IS NULL
                   OR tm.analysis_run_id = CAST(:analysis_id AS uuid)
               )
             ORDER BY tm.geoid, tm.derived_at DESC NULLS LAST
            """
        ),
        {
            "state_fips": state_fips,
            "acc_id": str(acc_id) if acc_id is not None else None,
            "analysis_id": str(analysis_run_id) if analysis_run_id is not None else None,
        },
    ).mappings().all()
    return [dict(r) for r in rows]


def _weighted_gap_equity(
    pairs: list[tuple[float, float, float]],
) -> tuple[float | None, dict[str, Any]]:
    n = len(pairs)
    if n < 4:
        return None, {"reason": "not enough samples", "n_tracts": n}
    sorted_pairs = sorted(pairs, key=lambda p: p[0])
    half = n // 2
    low_pairs = sorted_pairs[:half]
    high_pairs = sorted_pairs[half:]

    def _wmean(group: list[tuple[float, float, float]]) -> float | None:
        total_w = sum(w for _, _, w in group)
        if total_w <= 0:
            return None
        return sum(acc * w for _, acc, w in group) / total_w

    low_access = _wmean(low_pairs)
    high_access = _wmean(high_pairs)
    if low_access is None or high_access is None:
        return None, {"reason": "insufficient data", "n_tracts": n}
    gap = max(0.0, low_access - high_access)
    score = 100.0 * max(0.0, 1.0 - gap)
    return score, {
        "n_tracts": n,
        "n_low_tracts": half,
        "n_high_tracts": n - half,
        "low_need_access": round(low_access, 4),
        "high_need_access": round(high_access, 4),
        "gap": round(gap, 4),
        "median_need_threshold": round(sorted_pairs[half][0], 4),
        "formula": "100*(1-max(0,low_access-high_access))",
    }


def _tract_accessibility_value(row: dict[str, Any]) -> float | None:
    """Normalize tract accessibility to 0-1 (jobs share preferred)."""
    jobs = row.get("jobs_reachable_share")
    if jobs is not None:
        return float(jobs)
    conn = row.get("connectivity_score")
    if conn is not None:
        return float(conn) / 100.0
    return None


def _tract_accessibility_pairs(rows: list[dict[str, Any]]) -> list[tuple[float, float]]:
    pairs: list[tuple[float, float]] = []
    for row in rows:
        pop = float(row.get("population") or row.get("population_in_tract_count") or 0)
        if pop <= 0:
            continue
        acc = _tract_accessibility_value(row)
        if acc is None:
            continue
        pairs.append((acc, pop))
    return pairs


def population_weighted_accessibility_equity(
    pairs: list[tuple[float, float]],
) -> tuple[float | None, dict[str, Any]]:
    """Population-weighted accessibility disparity across tracts (higher = more equitable).

    Uses the coefficient of variation: ``100 * (1 - min(1, weighted_std / weighted_mean))``
    on tract accessibility values (0-1 scale).
    """
    filtered = [(float(a), float(w)) for a, w in pairs if w > 0]
    n = len(filtered)
    if n < 2:
        return None, {"reason": "not enough samples", "n_tracts": n}
    total_w = sum(w for _, w in filtered)
    if total_w <= 0:
        return None, {"reason": "zero population", "n_tracts": n}
    mean = sum(a * w for a, w in filtered) / total_w
    variance = sum(w * (a - mean) ** 2 for a, w in filtered) / total_w
    std = math.sqrt(max(0.0, variance))
    if mean <= 1e-9:
        cv = 1.0 if std > 0 else 0.0
    else:
        cv = min(1.0, std / mean)
    score = round(100.0 * (1.0 - cv), 2)
    return score, {
        "n_tracts": n,
        "weighted_mean_accessibility": round(mean, 4),
        "weighted_std_accessibility": round(std, 4),
        "coefficient_of_variation": round(cv, 4),
        "formula": "100*(1-min(1,pop_weighted_std(access)/pop_weighted_mean(access)))",
    }


def _equity_score(
    *,
    census_rows: list[dict[str, Any]],
    destinations: list[Destination],
    stops: list[_StopRow],
    minutes_budget: int,
    stop_index: _StopSpatialIndex | None = None,
    walk_threshold_m: float | None = None,
    on_step: KpiStepLogger | None = None,
) -> tuple[float | None, dict[str, Any]]:
    eligible = [
        r
        for r in census_rows
        if (r.get("composite_need_score") is not None or r.get("mobility_need_score") is not None)
        and r.get("lon") is not None
        and r.get("lat") is not None
        and (float(r.get("population") or 0) > 0)
    ]
    if len(eligible) < 4 or not destinations or not stops:
        return None, {"reason": "not enough samples"}

    def _need_value(row: dict[str, Any]) -> float:
        raw = row.get("composite_need_score")
        if raw is None:
            raw = row.get("mobility_need_score")
        return float(raw)

    tract_work = len(eligible)
    if on_step is not None:
        on_step(
            "kpi_equity_start",
            "computing equity score (weighted regression across all tracts)",
            {
                "tract_count": tract_work,
                "destination_count": len(destinations),
                "tracts_remaining": tract_work,
            },
        )

    processed = 0
    log_every = max(1, tract_work // 20)
    pairs: list[tuple[float, float, float]] = []

    for row in eligible:
        origin = (float(row["lon"]), float(row["lat"]))
        reach = 0
        total = 0
        for d in destinations:
            t = _heuristic_travel_minutes(
                origin,
                (d.lon, d.lat),
                stops,
                stop_index=stop_index,
                walk_threshold_m=walk_threshold_m,
            )
            if t is None:
                continue
            total += 1
            if t <= minutes_budget:
                reach += 1
        processed += 1
        remaining = tract_work - processed
        if on_step is not None and (
            processed == 1 or processed % log_every == 0 or remaining == 0
        ):
            on_step(
                "kpi_equity_progress",
                f"{remaining} tracts remaining in equity regression",
                {
                    "tracts_remaining": remaining,
                    "tracts_processed": processed,
                    "tracts_total": tract_work,
                },
            )
        if total == 0:
            continue
        pairs.append((_need_value(row), reach / total, float(row.get("population") or 1)))

    score, details = _weighted_gap_equity(pairs)
    return score, {**details, "source": "heuristic_gap"}


def _accessibility_kpi_metrics(
    db: Session,
    *,
    state_fips: str,
) -> dict[str, Any] | None:
    from app.services.county_scores import latest_accessibility_run_id

    acc_id = latest_accessibility_run_id(db, state_fips=state_fips.zfill(2))
    if acc_id is None:
        return None
    row = db.execute(
        text(
            """
            SELECT
              percentile_cont(0.5) WITHIN GROUP (ORDER BY af.median_travel_time_min)
                FILTER (
                    WHERE af.median_travel_time_min IS NOT NULL
                      AND af.median_travel_time_min <= :cap
                ) AS median_travel_min,
              COUNT(*) FILTER (
                  WHERE af.median_travel_time_min IS NOT NULL
                    AND af.median_travel_time_min <= :cap
              )::int AS sample_n
              FROM accessibility_findings af
             WHERE af.accessibility_run_id = :acc_id
            """
        ),
        {"acc_id": acc_id, "cap": MAX_HEURISTIC_TRAVEL_MINUTES},
    ).mappings().first()
    if row is None or not row.get("sample_n"):
        return None
    median = row.get("median_travel_min")
    if median is None:
        return None
    return {
        "accessibility_run_id": str(acc_id),
        "median_travel_minutes": float(median),
        "sample_n": int(row["sample_n"]),
    }


def _connectivity_from_accessibility(
    db: Session,
    *,
    acc_id: uuid.UUID,
) -> tuple[float | None, list[CategoryReachability], list[float]]:
    rows = db.execute(
        text(
            """
            SELECT connectivity_score, population, poi_reachable_by_category,
                   median_travel_time_min
              FROM accessibility_findings
             WHERE accessibility_run_id = :acc_id
               AND population > 0
            """
        ),
        {"acc_id": acc_id},
    ).mappings().all()

    empty_cats = [
        CategoryReachability(category=c, total_count=0, reachable_count=0, reachable_share=None)
        for c in CATEGORIES
    ]
    if not rows:
        return None, empty_cats, []

    total_pop = sum(float(r["population"] or 0) for r in rows)
    if total_pop <= 0:
        return None, empty_cats, []

    n_connected = sum(1 for r in rows if (r["connectivity_score"] or 0) >= 25)
    overall_fraction = n_connected / len(rows) if rows else None

    # category breakdown not displayed in the UI — skip aggregation
    by_category: list[CategoryReachability] = []

    travel_times = [
        float(r["median_travel_time_min"])
        for r in rows
        if r.get("median_travel_time_min") is not None
    ]
    return overall_fraction, by_category, travel_times


def _compute_tract_connectivity(
    db: Session,
    *,
    census_rows: list[dict[str, Any]],
    stops: list[_StopRow],
    budget_minutes: int,
    stop_index: _StopSpatialIndex | None = None,
    walk_threshold_m: float | None = None,
    insight_run_id: uuid.UUID | None = None,
    on_step: KpiStepLogger | None = None,
) -> tuple[float | None, list[CategoryReachability], list[float], list[float], list[dict[str, Any]], dict[str, Any]]:
    geoid_set = {r["geoid"] for r in census_rows if r.get("geoid")}
    empty_cats = [
        CategoryReachability(category=c, total_count=0, reachable_count=0, reachable_share=None)
        for c in CATEGORIES
    ]
    if not geoid_set or not stops:
        return None, empty_cats, [], [], {"reason": "no tracts or stops"}

    adj_rows = db.execute(
        text(
            """
            SELECT a.geoid AS tract_geoid, array_agg(b.geoid) AS neighbor_geoids
              FROM census_geographies a
              JOIN census_geographies b
                ON b.geo_type = 'tract' AND b.id <> a.id AND ST_Touches(a.geom, b.geom)
             WHERE a.geo_type = 'tract'
             GROUP BY a.geoid
            """
        )
    ).mappings().all()
    neighbors: dict[str, list[str]] = {
        r["tract_geoid"]: [g for g in (r["neighbor_geoids"] or []) if g in geoid_set]
        for r in adj_rows
        if r["tract_geoid"] in geoid_set
    }

    poi_rows = db.execute(
        text(
            """
            SELECT cg.geoid, ST_X(d.geom) AS lon, ST_Y(d.geom) AS lat, d.type AS category
              FROM census_geographies cg
              JOIN destinations d ON ST_Within(d.geom, cg.geom)
             WHERE cg.geo_type = 'tract'
            """
        )
    ).mappings().all()
    poi_by_tract: dict[str, list[tuple[float, float, str]]] = {}
    for pr in poi_rows:
        g = pr["geoid"]
        if g not in geoid_set:
            continue
        poi_by_tract.setdefault(g, []).append(
            (float(pr["lon"]), float(pr["lat"]), pr["category"] or "other")
        )

    tract_rows: list[dict[str, Any]] = []
    # cat_agg not computed — category breakdown not displayed in the UI
    tract_travel_times: list[float] = []
    tract_walking_times: list[float] = []
    n_connected = 0
    n_scored = 0

    total = len(census_rows)
    log_every = max(1, total // 20)
    if on_step is not None:
        on_step("kpi_tract_conn_start", f"computing neighborhood connectivity for {total} tracts", {"tract_count": total})

    for idx, row in enumerate(census_rows):
        geoid = row.get("geoid")
        if not geoid or row.get("lon") is None or row.get("lat") is None:
            continue
        origin = (float(row["lon"]), float(row["lat"]))
        neighbor_geoids = neighbors.get(geoid, [])
        neighborhood = [geoid] + neighbor_geoids
        pois: list[tuple[float, float, str]] = []
        for ng in neighborhood:
            pois.extend(poi_by_tract.get(ng, []))

        if not pois:
            tract_rows.append({
                "geoid": geoid,
                "connectivity_score": 0.0,
                "reachable_poi_count": 0,
                "total_poi_count": 0,
                "is_connected": False,
                "neighbor_geoids": neighbor_geoids,
                "reachable_by_category": {},
            })
            if on_step is not None and (idx + 1) % log_every == 0:
                on_step("kpi_tract_conn_progress", f"{total - idx - 1} tracts remaining", {"processed": idx + 1, "total": total})
            continue

        reachable = 0
        reachable_by_cat: dict[str, int] = {}
        total_by_cat: dict[str, int] = {}
        times_for_tract: list[float] = []
        walk_times_for_tract: list[float] = []
        for lon, lat, cat in pois:
            total_by_cat[cat] = total_by_cat.get(cat, 0) + 1
            # Walking time (independent of transit availability)
            walk_km = _haversine_km(origin[0], origin[1], lon, lat)
            walk_times_for_tract.append((walk_km / WALK_SPEED_KMH) * 60.0)
            # Transit heuristic time
            t = _heuristic_travel_minutes(
                origin,
                (lon, lat),
                stops,
                stop_index=stop_index,
                walk_threshold_m=walk_threshold_m,
            )
            if t is None:
                continue
            times_for_tract.append(t)
            if t <= budget_minutes:
                reachable += 1
                reachable_by_cat[cat] = reachable_by_cat.get(cat, 0) + 1

        conn_score = 100.0 * reachable / len(pois)
        is_connected = conn_score >= 25.0  # kept for display only
        n_scored += 1
        if is_connected:
            n_connected += 1

        if times_for_tract:
            st = sorted(times_for_tract)
            mid = len(st) // 2
            median_tt = st[mid] if len(st) % 2 == 1 else 0.5 * (st[mid - 1] + st[mid])
            tract_travel_times.append(median_tt)

        if walk_times_for_tract:
            ws = sorted(walk_times_for_tract)
            wmid = len(ws) // 2
            walk_median = ws[wmid] if len(ws) % 2 == 1 else 0.5 * (ws[wmid - 1] + ws[wmid])
            tract_walking_times.append(walk_median)

        tract_rows.append({
            "geoid": geoid,
            "connectivity_score": round(conn_score, 2),
            "reachable_poi_count": reachable,
            "total_poi_count": len(pois),
            "is_connected": is_connected,
            "neighbor_geoids": neighbor_geoids,
            "reachable_by_category": {
                cat: {"reachable": reachable_by_cat.get(cat, 0), "total": total_by_cat.get(cat, 0)}
                for cat in total_by_cat
            },
        })

        if on_step is not None and ((idx + 1) % log_every == 0 or idx + 1 == total):
            on_step("kpi_tract_conn_progress", f"{total - idx - 1} tracts remaining", {"processed": idx + 1, "total": total})

    # category breakdown not displayed in the UI — skip aggregation
    by_category: list[CategoryReachability] = []

    all_scores = [r["connectivity_score"] for r in tract_rows if r.get("connectivity_score") is not None]
    connectivity_fraction = (sum(all_scores) / len(all_scores) / 100.0) if all_scores else None
    # Old: n_connected / n_scored  (tracts with score >= 25%)
    details: dict[str, Any] = {
        "tracts_total": len(tract_rows),
        "tracts_scored": n_scored,
        "tracts_connected": n_connected,
        "avg_connectivity_score": round(connectivity_fraction * 100.0, 2) if connectivity_fraction is not None else None,
        "scope": "neighborhood",
        "formula": "mean(tract_connectivity_score) / 100",
    }

    if insight_run_id is not None and tract_rows:
        try:
            _persist_tract_connectivity(db, run_id=insight_run_id, rows=tract_rows)
        except Exception:
            logger.exception("failed to persist tract connectivity; continuing")

    return connectivity_fraction, by_category, tract_travel_times, tract_walking_times, tract_rows, details


def _persist_tract_connectivity(
    db: Session,
    *,
    run_id: uuid.UUID,
    rows: list[dict[str, Any]],
) -> None:
    db.execute(
        text("DELETE FROM kpi_tract_connectivity WHERE insight_run_id = :run_id"),
        {"run_id": run_id},
    )
    if not rows:
        return
    db.execute(
        text(
            """
            INSERT INTO kpi_tract_connectivity (
                id, insight_run_id, geoid, connectivity_score,
                reachable_poi_count, total_poi_count, is_connected,
                neighbor_geoids, reachable_by_category, created_at
            )
            VALUES (
                gen_random_uuid(), :run_id, :geoid, :connectivity_score,
                :reachable_poi_count, :total_poi_count, :is_connected,
                CAST(:neighbor_geoids AS jsonb), CAST(:reachable_by_category AS jsonb), now()
            )
            """
        ),
        [
            {
                "run_id": run_id,
                "geoid": r["geoid"],
                "connectivity_score": r["connectivity_score"],
                "reachable_poi_count": r["reachable_poi_count"],
                "total_poi_count": r["total_poi_count"],
                "is_connected": r["is_connected"],
                "neighbor_geoids": json.dumps(r.get("neighbor_geoids", [])),
                "reachable_by_category": json.dumps(r.get("reachable_by_category", {})),
            }
            for r in rows
        ],
    )


def _accessibility_from_r5(
    db: Session,
    *,
    acc_id: uuid.UUID,
) -> tuple[float | None, dict[str, Any]]:
    rows = db.execute(
        text(
            """
            SELECT connectivity_score, population
              FROM accessibility_findings
             WHERE accessibility_run_id = :acc_id
               AND population > 0
            """
        ),
        {"acc_id": acc_id},
    ).mappings().all()
    if not rows:
        return None, {"reason": "no accessibility findings", "source": "r5_accessivity"}
    acc_pairs = [
        (float(r["connectivity_score"] or 0.0), float(r["population"] or 0))
        for r in rows
        if float(r.get("population") or 0) > 0
    ]
    if not acc_pairs:
        return None, {"reason": "no scored tracts", "source": "r5_accessibility"}
    total_pop = sum(pop for _, pop in acc_pairs)
    weighted = sum(score * pop for score, pop in acc_pairs)
    score = weighted / total_pop
    return score, {
        "source": "r5_accessibility",
        "n_tracts": len(acc_pairs),
        "formula": "population_weighted_mean(connectivity_score), nulls count as 0",
        "accessibility_run_id": str(acc_id),
    }
    # Old formula (jobs + POI shares):
    # rows also had: jobs_reachable_share, poi_reachable_by_category
    # tract_access = 0.6 * jobs_reachable_share + 0.4 * mean_poi_category_share
    # score = 100.0 * population_weighted_mean(tract_access)


def _equity_from_accessibility(
    db: Session,
    *,
    state_fips: str,
    acc_id: uuid.UUID | None = None,
    analysis_run_id: uuid.UUID | None = None,
) -> tuple[float | None, dict[str, Any]]:
    from app.services.county_equity import compute_state_equity_from_tracts

    score, details = compute_state_equity_from_tracts(
        db,
        analysis_run_id=analysis_run_id,
        accessibility_run_id=acc_id,
        state_fips=state_fips,
    )
    if score is not None:
        return score, details

    return None, {"reason": "tract equity rollup unavailable"}


def _travel_time_score(
    travel_times_minutes: list[float],
    budget_minutes: int,
) -> tuple[float | None, dict[str, Any]]:
    if not travel_times_minutes:
        return None, {"samples": 0}
    sorted_times = sorted(travel_times_minutes)
    mid = len(sorted_times) // 2
    actual_median = (
        sorted_times[mid]
        if len(sorted_times) % 2 == 1
        else 0.5 * (sorted_times[mid - 1] + sorted_times[mid])
    )
    tracts_meeting = sum(1 for t in sorted_times if t <= budget_minutes)
    pct = 100.0 * tracts_meeting / len(sorted_times)
    return pct, {
        "samples": len(travel_times_minutes),
        "actual_median_minutes": round(actual_median, 2),
        "tracts_meeting_budget": tracts_meeting,
        "budget_minutes": budget_minutes,
        "meets_budget": actual_median <= budget_minutes,
        "formula": "pct_tracts_meeting_budget",
    }


def _travel_time_score_from_accessibility(
    db: Session,
    *,
    acc_id: uuid.UUID,
    budget_minutes: int,
) -> tuple[float | None, dict[str, Any]]:
    rows = db.execute(
        text(
            """
            SELECT median_travel_time_min, population
              FROM accessibility_findings
             WHERE accessibility_run_id = :acc_id
               AND median_travel_time_min IS NOT NULL
            """
        ),
        {"acc_id": acc_id},
    ).mappings().all()
    if not rows:
        return None, {"tracts_total": 0}
    times = [float(r["median_travel_time_min"]) for r in rows]
    sorted_times = sorted(times)
    mid = len(sorted_times) // 2
    actual_median = (
        sorted_times[mid]
        if len(sorted_times) % 2 == 1
        else 0.5 * (sorted_times[mid - 1] + sorted_times[mid])
    )
    tracts_meeting = sum(1 for t in sorted_times if t <= budget_minutes)
    pct = 100.0 * tracts_meeting / len(sorted_times)
    return pct, {
        "tracts_total": len(sorted_times),
        "tracts_meeting_budget": tracts_meeting,
        "actual_median_minutes": round(actual_median, 1),
        "budget_minutes": budget_minutes,
        "meets_budget": actual_median <= budget_minutes,
        "source": "r5_accessibility",
        "accessibility_run_id": str(acc_id),
    }


def _split_travel_time_scores_from_accessibility(
    db: Session,
    *,
    acc_id: uuid.UUID,
    budget_minutes: int,
) -> tuple[
    tuple[float | None, dict[str, Any]],
    tuple[float | None, dict[str, Any]],
]:
    """Return (transit_score_tuple, walking_score_tuple) from accessibility_findings.

    Transit: uses transit_travel_time_min (0 when no transit benefit over walking).
    Walking: uses walking_travel_time_min (pure walk-only times).
    Falls back to median_travel_time_min for rows that pre-date the split columns.
    """
    try:
        with db.begin_nested():
            rows = db.execute(
                text(
                    """
                    SELECT transit_travel_time_min,
                           walking_travel_time_min,
                           median_travel_time_min,
                           population
                      FROM accessibility_findings
                     WHERE accessibility_run_id = :acc_id
                    """
                ),
                {"acc_id": acc_id},
            ).mappings().all()
        has_split_cols = True
    except Exception:
        rows = db.execute(
            text(
                """
                SELECT NULL::float AS transit_travel_time_min,
                       NULL::float AS walking_travel_time_min,
                       median_travel_time_min,
                       population
                  FROM accessibility_findings
                 WHERE accessibility_run_id = :acc_id
                """
            ),
            {"acc_id": acc_id},
        ).mappings().all()
        has_split_cols = False

    if not rows:
        empty = {"tracts_total": 0, "source": "r5_accessibility", "accessibility_run_id": str(acc_id)}
        return (None, empty), (None, empty)

    transit_times: list[float] = []
    walking_times: list[float] = []
    has_split = has_split_cols and any(
        r["transit_travel_time_min"] is not None or r["walking_travel_time_min"] is not None
        for r in rows
    )

    for r in rows:
        if has_split:
            t_transit = r["transit_travel_time_min"]
            t_walk = r["walking_travel_time_min"]
        else:
            t_transit = r["median_travel_time_min"]
            t_walk = r["median_travel_time_min"]
        # transit_travel_time_min = 0 is the sentinel for "no transit route available"
        if t_transit is not None:
            transit_times.append(float(t_transit))
        if t_walk is not None:
            walking_times.append(float(t_walk))

    def _score_transit(times: list[float]) -> tuple[float | None, dict[str, Any]]:
        """Transit score: tracts with 0 < transit_time <= budget / total tracts.
        Value 0 means no transit available — counts in denominator but not as meeting budget.
        """
        if not times:
            return None, {"tracts_total": 0, "source": "r5_accessibility", "metric": "transit"}
        total = len(times)
        with_transit = sorted(t for t in times if t > 0)
        meeting = sum(1 for t in with_transit if t <= budget_minutes)
        pct = 100.0 * meeting / total
        if with_transit:
            mid = len(with_transit) // 2
            actual_median: float | None = (
                with_transit[mid] if len(with_transit) % 2 == 1
                else 0.5 * (with_transit[mid - 1] + with_transit[mid])
            )
        else:
            actual_median = None
        return pct, {
            "tracts_total": total,
            "tracts_with_transit": len(with_transit),
            "tracts_no_transit": total - len(with_transit),
            "tracts_meeting_budget": meeting,
            "actual_median_minutes": round(actual_median, 1) if actual_median is not None else None,
            "budget_minutes": budget_minutes,
            "meets_budget": actual_median is not None and actual_median <= budget_minutes,
            "source": "r5_accessibility",
            "metric": "transit",
            "accessibility_run_id": str(acc_id),
        }

    def _score_walking(times: list[float]) -> tuple[float | None, dict[str, Any]]:
        """Walking score: % of tracts with walking_travel_time_min <= budget."""
        if not times:
            return None, {"tracts_total": 0, "source": "r5_accessibility", "metric": "walking"}
        st = sorted(times)
        mid = len(st) // 2
        actual_median = st[mid] if len(st) % 2 == 1 else 0.5 * (st[mid - 1] + st[mid])
        meeting = sum(1 for t in st if t <= budget_minutes)
        pct = 100.0 * meeting / len(st)
        return pct, {
            "tracts_total": len(st),
            "tracts_meeting_budget": meeting,
            "actual_median_minutes": round(actual_median, 1),
            "budget_minutes": budget_minutes,
            "meets_budget": actual_median <= budget_minutes,
            "source": "r5_accessibility",
            "metric": "walking",
            "accessibility_run_id": str(acc_id),
        }

    return _score_transit(transit_times), _score_walking(walking_times)


def _scale01(value: float | None, *, precision: int = 1) -> float:
    if value is None:
        return 0.0
    clamped = max(0.0, min(100.0, float(value)))
    return round(clamped, precision)


def _county_of(geoid: str | None) -> str | None:
    if geoid and len(geoid) >= 5:
        return geoid[:5]
    return None


def _county_travel_time_details(
    acc_rows: list[dict[str, Any]],
    budget_minutes: int,
) -> dict[str, Any]:
    if not acc_rows:
        return {}
    transit_active: list[float] = []
    no_transit = 0
    walking_times: list[float] = []
    for r in acc_rows:
        t = r.get("transit_travel_time_min")
        if t is None:
            t = r.get("median_travel_time_min")
        if t is not None:
            tv = float(t)
            if tv > 0:
                transit_active.append(tv)
            else:
                no_transit += 1
        w = r.get("walking_travel_time_min")
        if w is not None:
            walking_times.append(float(w))
    details: dict[str, Any] = {"budget_minutes": budget_minutes}
    if transit_active:
        sorted_t = sorted(transit_active)
        mid = len(sorted_t) // 2
        details["transit_median_minutes"] = round(
            sorted_t[mid]
            if len(sorted_t) % 2 == 1
            else 0.5 * (sorted_t[mid - 1] + sorted_t[mid]),
            1,
        )
    if no_transit:
        details["tracts_no_transit"] = no_transit
    if walking_times:
        sorted_w = sorted(walking_times)
        mid = len(sorted_w) // 2
        details["walking_median_minutes"] = round(
            sorted_w[mid]
            if len(sorted_w) % 2 == 1
            else 0.5 * (sorted_w[mid - 1] + sorted_w[mid]),
            1,
        )
    return details


def compute_county_kpi_rollups(
    db: Session,
    *,
    insight_run_id: uuid.UUID,
    census_rows: list[dict[str, Any]],
    score_set: ScoreSet,
    budget_minutes: int,
    acc_id: uuid.UUID | None,
) -> dict[str, dict[str, Any]]:
    conn_rows = db.execute(
        text(
            """
            WITH latest AS (
                SELECT analysis_run_id
                  FROM tract_metrics
                 WHERE derived_at IS NOT NULL
                 ORDER BY derived_at DESC
                 LIMIT 1
            )
            SELECT ktc.geoid,
                   ktc.connectivity_score,
                   COALESCE(tm.population_in_tract_count, 0) AS population
              FROM kpi_tract_connectivity ktc
              LEFT JOIN tract_metrics tm
                ON tm.geoid = ktc.geoid
               AND tm.analysis_run_id = (SELECT analysis_run_id FROM latest)
             WHERE ktc.insight_run_id = :run_id
            """
        ),
        {"run_id": insight_run_id},
    ).mappings().all()
    conn_by_county: dict[str, list[tuple[float, float]]] = {}
    for r in conn_rows:
        county = _county_of(r["geoid"])
        if county is None or r["connectivity_score"] is None:
            continue
        conn_by_county.setdefault(county, []).append(
            (float(r["connectivity_score"]), float(r["population"] or 0))
        )

    census_by_county: dict[str, list[dict[str, Any]]] = {}
    need_by_geoid: dict[str, float] = {}
    for row in census_rows:
        county = _county_of(row.get("geoid"))
        if county is None:
            continue
        census_by_county.setdefault(county, []).append(row)
        need_raw = row.get("composite_need_score")
        if need_raw is None:
            need_raw = row.get("mobility_need_score")
        if need_raw is not None and row.get("geoid"):
            need_by_geoid[str(row["geoid"])] = float(need_raw)

    acc_by_county: dict[str, list[dict[str, Any]]] = {}
    if acc_id is not None:
        acc_rows = db.execute(
            text(
                """
                SELECT geoid, county_fips, connectivity_score, jobs_reachable_share,
                       transit_travel_time_min, walking_travel_time_min,
                       median_travel_time_min, population
                  FROM accessibility_findings
                 WHERE accessibility_run_id = :acc_id
                """
            ),
            {"acc_id": acc_id},
        ).mappings().all()
        for r in acc_rows:
            county = r["county_fips"] or _county_of(r["geoid"])
            if county is None:
                continue
            acc_by_county.setdefault(str(county), []).append(dict(r))

    freq_details = (score_set.details or {}).get("frequency") or {}
    raw_freq = freq_details.get("raw_frequency_score")
    if raw_freq is None:
        raw_freq = score_set.frequency_score

    freq_by_county: dict[str, float] = {}
    transit_conn_by_county: dict[str, float] = {}
    gtfs_by_county: dict[str, bool] = {}
    try:
        with db.begin_nested():
            freq_rows = db.execute(
                text(
                    """
                WITH latest AS (
                    SELECT analysis_run_id
                      FROM tract_metrics
                     WHERE derived_at IS NOT NULL
                     ORDER BY derived_at DESC
                     LIMIT 1
                )
                SELECT LEFT(tm.geoid, 5) AS county,
                       SUM(tm.population_in_tract_count
                           * COALESCE(tm.frequency_score, 0.0))
                           / NULLIF(SUM(tm.population_in_tract_count), 0)
                           AS freq,
                       SUM(
                           COALESCE(tm.transit_connectivity_score, 0.0)
                           * tm.population_in_tract_count
                       )
                           / NULLIF(SUM(tm.population_in_tract_count), 0)
                           AS transit_conn,
                       SUM(COALESCE(tm.stops_in_tract_count, 0)) AS total_stops,
                       SUM(COALESCE(tm.routes_serving_tract_count, 0)) AS total_routes
                  FROM tract_metrics tm
                  JOIN latest l ON l.analysis_run_id = tm.analysis_run_id
                 GROUP BY LEFT(tm.geoid, 5)
                """
                )
            ).mappings().all()
        for r in freq_rows:
            if r["freq"] is not None:
                freq_by_county[str(r["county"])] = float(r["freq"])
            if r["transit_conn"] is not None:
                transit_conn_by_county[str(r["county"])] = float(r["transit_conn"])
            gtfs_by_county[str(r["county"])] = (
                int(r["total_stops"] or 0) > 0 or int(r["total_routes"] or 0) > 0
            )
    except Exception:  # noqa: BLE001
        logger.exception("per-county frequency rollup failed; using statewide fallback")

    all_counties = (
        set(conn_by_county)
        | set(census_by_county)
        | set(acc_by_county)
    )

    from app.services.geo_kpi_profile import aggregate_need_score

    state_fips_scope = next(
        (str(r["geoid"])[:2] for r in census_rows if r.get("geoid")), None
    )
    need_inputs_by_county: dict[str, list[dict[str, Any]]] = {}
    if state_fips_scope:
        for r in _load_tract_need_inputs(
            db, state_fips=state_fips_scope, acc_id=acc_id
        ):
            need_inputs_by_county.setdefault(str(r["county"]), []).append(r)

    rollups: dict[str, dict[str, Any]] = {}
    for county in sorted(all_counties):
        conn_pairs = conn_by_county.get(county, [])
        if conn_pairs:
            total_pop = sum(pop for _, pop in conn_pairs)
            if total_pop > 0:
                connectivity = sum(sc * pop for sc, pop in conn_pairs) / total_pop
            else:
                connectivity = sum(sc for sc, _ in conn_pairs) / len(conn_pairs)
        else:
            connectivity = None

        need_rows = census_by_county.get(county, [])
        acc_rows = acc_by_county.get(county, [])
        # Authoritative GTFS presence comes from tract_metrics stop/route counts;
        # fall back to the r5 travel-time proxy only when tract_metrics has no
        # row for this county (so walk-only r5 times don't masquerade as transit).
        if county in gtfs_by_county:
            has_transit = gtfs_by_county[county]
        else:
            has_transit = any(
                float(r.get("transit_travel_time_min") or 0) > 0 for r in acc_rows
            )

        frequency = freq_by_county.get(county)
        if frequency is None:
            if acc_rows and not has_transit:
                frequency = 0.0  # no transit → zero frequency
            elif raw_freq is not None and connectivity is not None:
                frequency = float(raw_freq) * (0.5 + 0.5 * (connectivity / 100.0))
            elif raw_freq is not None:
                frequency = float(raw_freq)

        accessibility = None
        transit_tt = None
        walking_tt = None
        equity = None
        jobs_share = None
        if acc_rows:
            acc_pairs = [
                (float(r["connectivity_score"] or 0.0), float(r["population"] or 0))
                for r in acc_rows
                if float(r.get("population") or 0) > 0
            ]
            acc_pop = sum(pop for _, pop in acc_pairs)
            if acc_pop > 0:
                accessibility = sum(score * pop for score, pop in acc_pairs) / acc_pop
            total_pop = sum(float(r["population"] or 0) for r in acc_rows)
            if total_pop > 0:
                jobs_vals = [
                    (float(r["jobs_reachable_share"]), float(r["population"] or 0))
                    for r in acc_rows
                    if r.get("jobs_reachable_share") is not None
                ]
                jp = sum(p for _, p in jobs_vals)
                if jp > 0:
                    jobs_share = sum(v * p for v, p in jobs_vals) / jp

            transit_times = [
                float(r["transit_travel_time_min"])
                if r.get("transit_travel_time_min") is not None
                else (
                    float(r["median_travel_time_min"])
                    if r.get("median_travel_time_min") is not None
                    else None
                )
                for r in acc_rows
            ]
            transit_times = [t for t in transit_times if t is not None]
            if transit_times:
                meeting = sum(1 for t in transit_times if 0 < t <= budget_minutes)
                transit_tt = 100.0 * meeting / len(transit_times)

            walking_times = [
                float(r["walking_travel_time_min"])
                if r.get("walking_travel_time_min") is not None
                else (
                    float(r["median_travel_time_min"])
                    if r.get("median_travel_time_min") is not None
                    else None
                )
                for r in acc_rows
            ]
            walking_times = [t for t in walking_times if t is not None]
            if walking_times:
                meeting = sum(1 for t in walking_times if t <= budget_minutes)
                walking_tt = 100.0 * meeting / len(walking_times)

            pairs = [
                (
                    need_by_geoid[str(r["geoid"])],
                    float(r["jobs_reachable_share"]),
                    float(r["population"] or 1),
                )
                for r in acc_rows
                if r.get("jobs_reachable_share") is not None
                and str(r.get("geoid")) in need_by_geoid
            ]
            equity = None

        need_score = aggregate_need_score(need_inputs_by_county.get(county, []))
        if need_score is None:
            need_score, _ = _need_score(
                need_rows,
                jobs_reachable_share=jobs_share,
            )

        rollups[county] = {
            "connectivity_score": _scale01(connectivity),
            "transit_connectivity_score": _scale01(
                transit_conn_by_county.get(county)
            ),
            "need_score": _scale01(need_score),
            "equity_score": _scale01(equity),
            "frequency_score": _scale01(frequency),
            "transit_travel_time_score": _scale01(transit_tt),
            "walking_travel_time_score": _scale01(walking_tt),
            "travel_time_score": _scale01(transit_tt),
            "accessibility_score": _scale01(accessibility),
            "jobs_access_share": round(jobs_share, 4) if jobs_share is not None else None,
            "travel_time_details": _county_travel_time_details(acc_rows, budget_minutes),
            "samples": {
                "connectivity_tracts": len(conn_pairs),
                "census_tracts": len(need_rows),
                "accessibility_tracts": len(acc_rows),
            },
        }
    return rollups


def compute_scores(
    db: Session,
    *,
    scope: InsightScope | None,
    config: InsightConfig,
    osm_result: DestinationFetchResult | None = None,
    census_rows: list[dict[str, Any]] | None = None,
    bbox: tuple[float, float, float, float] | None = None,
    on_step: KpiStepLogger | None = None,
    insight_run_id: uuid.UUID | None = None,
    analysis_run_id: uuid.UUID | None = None,
) -> tuple[ScoreSet, DestinationFetchResult]:
    study = scope.study_area if scope else None
    if bbox is None:
        bbox = _bbox_from_scope(study)
    feed_ids = scope.feed_ids if scope and scope.feed_ids else None
    feed_import_id = scope.feed_import_id if scope else None

    def _log(step: str, msg: str, data: dict[str, Any] | None = None) -> None:
        if on_step is not None:
            on_step(step, msg, data)

    if osm_result is None:
        state_fips = (
            (scope.state_fips if scope and scope.state_fips else None)
            or default_state_fips(db)
        ).strip().zfill(2)
        _log(
            "kpi_destinations_start",
            "loading KPI destinations from ingested tables",
            {"state_fips": state_fips, "population_min": config.regional_city_population_min},
        )
        osm_result = resolve_kpi_destinations(
            db,
            state_fips=state_fips,
            bbox=bbox,
            population_min=config.regional_city_population_min,
        )
        _log(
            "kpi_destinations",
            f"loaded {sum(osm_result.counts.values())} destinations",
            {"endpoint": osm_result.endpoint, "from_cache": osm_result.from_cache, "error": osm_result.error, "counts": osm_result.counts},
        )

    _log("kpi_stops_start", "loading GTFS stops in scope")
    stops = _load_stops(db, bbox=bbox, feed_ids=feed_ids, feed_import_id=feed_import_id)
    hub_stops = [s for s in stops if s.is_hub]
    _log(
        "kpi_stops",
        f"loaded {len(stops)} stops ({len(hub_stops)} hub stops)",
        {"stop_count": len(stops), "hub_stop_count": len(hub_stops), "destination_count": len(osm_result.items)},
    )

    if census_rows is None:
        from app.services.census_context import load_census_rows
        census_rows = load_census_rows(db, bbox=bbox, vintage=2022)

    stop_index = _StopSpatialIndex.build(stops)
    hub_index = _StopSpatialIndex.build(hub_stops)
    resolved_state = (
        (scope.state_fips if scope and scope.state_fips else None)
        or default_state_fips(db)
    ).strip().zfill(2)
    acc_metrics = _accessibility_kpi_metrics(db, state_fips=resolved_state)
    acc_id: uuid.UUID | None = (
        uuid.UUID(acc_metrics["accessibility_run_id"]) if acc_metrics else None
    )
    routing_source = "r5" if acc_id else "heuristic"

    _log(
        "kpi_connectivity_start",
        "computing neighborhood-scoped tract connectivity",
        {
            "tract_count": len(census_rows),
            "minutes_budget": config.reachability_minutes,
            "routing_source": routing_source,
            "accessibility_run_id": str(acc_id) if acc_id else None,
        },
    )
    connectivity_overall, by_category, tract_travel_times, tract_walking_times, _, conn_details = _compute_tract_connectivity(
        db,
        census_rows=census_rows,
        stops=stops,
        budget_minutes=config.reachability_minutes,
        stop_index=stop_index,
        walk_threshold_m=config.walk_threshold_m,
        insight_run_id=insight_run_id,
        on_step=_log,
    )
    _log("kpi_connectivity", "tract connectivity computed", {"connectivity_overall": connectivity_overall, **conn_details})

    reference_bbox = _state_reference_bbox(resolved_state, bbox)

    _log("kpi_frequency_start", "computing frequency score")
    freq_score, freq_details = _frequency_score(
        db,
        bbox=bbox,
        reference_bbox=reference_bbox,
        feed_ids=feed_ids,
        feed_import_id=feed_import_id,
        state_fips=resolved_state,
        on_step=_log,
    )
    if freq_score is not None and connectivity_overall is not None:
        freq_score_raw = freq_score
        connectivity_factor = round(0.5 + 0.5 * connectivity_overall, 4)
        freq_score = freq_score * connectivity_factor
        freq_details = {
            **freq_details,
            "raw_frequency_score": round(freq_score_raw, 2),
            "connectivity_factor": connectivity_factor,
            "formula": "freq*(0.5+0.5*connectivity)",
        }

    _log("kpi_need_start", "computing need score", {
        "formula": "0.3*socioeconomic_need + 0.7*access_deficit",
        "access_deficit_source": "r5_jobs_reachable_share" if acc_id else "1-connectivity_fraction",
    })
    if acc_id is not None:
        deficit_row = db.execute(
            text(
                """
                SELECT SUM(jobs_reachable_share * population) / NULLIF(SUM(population), 0)
                       AS wt_jobs_share
                  FROM accessibility_findings
                 WHERE accessibility_run_id = :acc_id
                   AND jobs_reachable_share IS NOT NULL AND population > 0
                """
            ),
            {"acc_id": acc_id},
        ).mappings().first()
        wj = float(deficit_row["wt_jobs_share"]) if deficit_row and deficit_row.get("wt_jobs_share") is not None else None
        access_deficit: float | None = (1.0 - wj) if wj is not None else None
    else:
        access_deficit = (1.0 - connectivity_overall) if connectivity_overall is not None else None
    from app.services.geo_kpi_profile import aggregate_need_score

    need_inputs = _load_tract_need_inputs(
        db, state_fips=resolved_state, acc_id=acc_id, analysis_run_id=analysis_run_id
    )
    aggregated_need = aggregate_need_score(need_inputs)
    if aggregated_need is not None:
        need_score = aggregated_need
        need_details = {
            "method": "tract_need_aggregation",
            "n_tracts": len(need_inputs),
            "formula": "pop_weighted_mean(tract_need_score, cap_served=True)",
        }
    else:
        need_score, need_details = _need_score(census_rows, access_deficit=access_deficit)
    _log("kpi_need", "need score computed", {
        "score": round(need_score, 2) if need_score is not None else None,
        "access_deficit": round(access_deficit, 4) if access_deficit is not None else None,
        "weighted_jobs_share": round(1.0 - access_deficit, 4) if access_deficit is not None else None,
        **need_details,
    })

    _log("kpi_accessibility_start", "computing accessibility score", {
        "formula": "population_weighted_mean(connectivity_score from r5)" if acc_id else "log_decay_100/(1+log1p(mean_km_to_hub)",
        "source": "r5_accessibility" if acc_id else "heuristic_hub_distance",
    })
    if acc_id is not None:
        access_score, access_details = _accessibility_from_r5(db, acc_id=acc_id)
    else:
        access_score, access_details = _accessibility_score(
            hub_stops=hub_stops, census_rows=census_rows, hub_index=hub_index
        )
    _log("kpi_accessibility", "accessibility score computed", {
        "score": round(access_score, 2) if access_score is not None else None,
        **access_details,
    })

    _log("kpi_equity_start", "computing equity score", {
        "formula": "population_weighted_mean(tract_final_equity)",
        "method": "tract final equities (with no-GTFS divisor) aggregated to state",
        "access_metric": "tract equity rollup",
    })
    equity_score, equity_details = _equity_from_accessibility(
        db,
        state_fips=resolved_state,
        acc_id=acc_id,
        analysis_run_id=analysis_run_id,
    )
    if equity_score is None:
        equity_score, equity_details = _equity_score(
            census_rows=census_rows,
            destinations=osm_result.items,
            stops=stops,
            minutes_budget=config.reachability_minutes,
            stop_index=stop_index,
            walk_threshold_m=config.walk_threshold_m,
            on_step=_log,
        )
    _log("kpi_equity", "equity score computed", {
        "score": round(equity_score, 2) if equity_score is not None else None,
        "low_need_access": equity_details.get("low_need_access"),
        "high_need_access": equity_details.get("high_need_access"),
        "gap": equity_details.get("gap"),
        "median_need_threshold": equity_details.get("median_need_threshold"),
        "n_low_tracts": equity_details.get("n_low_tracts"),
        "n_high_tracts": equity_details.get("n_high_tracts"),
        "formula": "100*(1-max(0, low_need_access-high_need_access))",
        "source": equity_details.get("source"),
    })

    transit_tt_score: float | None = None
    transit_tt_details: dict[str, Any] = {}
    walking_tt_score: float | None = None
    walking_tt_details: dict[str, Any] = {}

    if acc_id is not None:
        (transit_tt_score, transit_tt_details), (walking_tt_score, walking_tt_details) = (
            _split_travel_time_scores_from_accessibility(
                db, acc_id=acc_id, budget_minutes=config.reachability_minutes
            )
        )
        tt_score = transit_tt_score
        tt_details = {**transit_tt_details, "source": "r5_accessibility"}
    else:
        transit_tt_score, transit_tt_details = _travel_time_score(tract_travel_times, config.reachability_minutes)
        transit_tt_details = {**transit_tt_details, "source": "heuristic", "metric": "transit"}
        walking_tt_score, walking_tt_details = _travel_time_score(tract_walking_times, config.reachability_minutes)
        walking_tt_details = {**walking_tt_details, "source": "heuristic", "metric": "walking"}
        tt_score = transit_tt_score
        tt_details = transit_tt_details

    _log(
        "kpi_scores_assembled",
        "individual KPI components computed",
        {
            "connectivity_score_raw": connectivity_overall,
            "frequency_score_raw": freq_score,
            "need_score_raw": need_score,
            "accessibility_score_raw": access_score,
            "equity_score_raw": equity_score,
            "transit_travel_time_score_raw": transit_tt_score,
            "walking_travel_time_score_raw": walking_tt_score,
            "transit_median_minutes": transit_tt_details.get("actual_median_minutes"),
            "walking_median_minutes": walking_tt_details.get("actual_median_minutes"),
        },
    )

    transit_connectivity_overall: float | None = None
    try:
        with db.begin_nested():
            tcs_row = db.execute(
                text(
                    """
                WITH latest AS (
                    SELECT analysis_run_id
                      FROM tract_metrics
                     WHERE derived_at IS NOT NULL
                       AND state_fips = :state_fips
                     ORDER BY derived_at DESC
                     LIMIT 1
                )
                SELECT SUM(
                           COALESCE(tm.transit_connectivity_score, 0.0)
                           * tm.population_in_tract_count
                       )
                         / NULLIF(SUM(tm.population_in_tract_count), 0)
                       AS tcs
                  FROM tract_metrics tm
                  JOIN latest l ON l.analysis_run_id = tm.analysis_run_id
                 WHERE tm.state_fips = :state_fips
                """
                ),
                {"state_fips": resolved_state},
            ).mappings().first()
        if tcs_row and tcs_row.get("tcs") is not None:
            transit_connectivity_overall = float(tcs_row["tcs"])
    except Exception:  # noqa: BLE001
        logger.exception("state transit connectivity rollup failed; leaving null")

    score_set = ScoreSet(
        connectivity_score=_scale01(
            None if connectivity_overall is None else connectivity_overall * 100.0
        ),
        transit_connectivity_score=_scale01(transit_connectivity_overall),
        connectivity_by_category=by_category,
        need_score=_scale01(need_score),
        equity_score=_scale01(equity_score),
        frequency_score=_scale01(freq_score),
        travel_time_score=_scale01(transit_tt_score),
        transit_travel_time_score=_scale01(transit_tt_score),
        walking_travel_time_score=_scale01(walking_tt_score),
        accessibility_score=_scale01(access_score),
        routing_source=routing_source,
        details={
            "scope_bbox": list(bbox),
            "tract_count": len(census_rows),
            "stop_count": len(stops),
            "hub_stop_count": len(hub_stops),
            "hub_definition": HUB_DEFINITION_LABEL,
            "destination_counts": osm_result.counts,
            "destination_fetch_error": osm_result.error,
            "destination_from_cache": osm_result.from_cache,
            "connectivity": conn_details,
            "frequency": freq_details,
            "need": need_details,
            "equity": equity_details,
            "accessibility": access_details,
            "travel_time": tt_details,
            "transit_travel_time": transit_tt_details,
            "walking_travel_time": walking_tt_details,
            "reachability_minutes": config.reachability_minutes,
            "walk_threshold_m": config.walk_threshold_m,
            "routing_source": routing_source,
            "accessibility_kpi": acc_metrics,
        },
    )
    return score_set, osm_result
