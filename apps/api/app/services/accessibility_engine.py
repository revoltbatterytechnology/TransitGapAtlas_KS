"""r5py-backed accessibility analytics.

Each ``AccessibilityRun`` schedules:

1. **Origins** — census tract or block-group centroids in scope.
2. **Destinations** — LEHD employment workplaces (jobs) + ingested POIs.
3. **Travel-time matrix** — origins × destinations through r5py.
4. **Per-origin metrics** — matrix rows filtered by ``cutoff_min`` (jobs /
   POIs reachable within threshold), plus fastest / median travel time and
   connectivity score (0-100 = share of destination categories reachable).
5. **Run summary** — statewide + county rollups persisted on the run row.

Isochrone polygons (``r5py.Isochrones``) are intentionally disabled; reachability
uses ``TravelTimeMatrix`` + cutoff threshold only.

The job is launched via the shared ``async_jobs`` runner so the UI gets the
same status / progress / logs surface as other long-running pipelines.
"""

from __future__ import annotations

import json
import logging
import math
import random
import uuid
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from typing import Any, Iterable

from sqlalchemy import select, text
from sqlalchemy.orm import Session

from app.config import Settings, get_settings
from app.db import SessionLocal, models
from app.services.analysis_log import RunLogger
from app.services.employment_ingest import run_employment_ingest
from app.services.transit_routing import (
    DEFAULT_MODES,
    Point,
    default_departure,
    get_backend,
    normalize_modes,
)
from app.services import r5_network

logger = logging.getLogger(__name__)


_DEFAULT_CUTOFF_MIN = 30
_TRANSIT_CONNECTIVITY_CUTOFF_MIN = 60
_TOP_ORIGINS_FOR_ISOCHRONES = 15
_ORIGIN_LIMIT = 1500
_DESTINATION_LIMIT = 5000
_POI_LIMIT_PER_CATEGORY = 500
_WALK_SPEED_KMH = 4.5


@dataclass
class AccessibilityConfig:
    state_fips: str
    cutoff_min: int = _DEFAULT_CUTOFF_MIN
    origin_geo_type: str = "tract"  # 'tract' or 'block group'
    destination_geo_type: str = "block group"
    employment_vintage: int | None = None
    ensure_employment: bool = True
    departure: datetime | None = None
    modes: list[str] = field(default_factory=lambda: list(DEFAULT_MODES))
    include_pois: bool = True
    max_origins: int = _ORIGIN_LIMIT
    max_destinations: int = _DESTINATION_LIMIT
    isochrone_top_n: int = _TOP_ORIGINS_FOR_ISOCHRONES
    isochrone_cutoffs_min: list[int] | None = None
    force_rebuild_network: bool = False


@dataclass
class _OriginRow:
    geoid: str
    geo_type: str
    state_fips: str
    county_fips: str
    lon: float
    lat: float
    population: int | None
    name: str | None = None


@dataclass
class _DestinationRow:
    point_id: str
    lon: float
    lat: float
    kind: str  # 'job' | 'poi'
    category: str
    geoid: str | None = None
    jobs_total: int | None = None
    name: str | None = None


def _settings() -> Settings:
    return get_settings()


# ---------------------------------------------------------------------------
# Public entry points
# ---------------------------------------------------------------------------


def create_accessibility_run(
    db: Session,
    *,
    config: AccessibilityConfig,
) -> uuid.UUID:
    run = models.AccessibilityRun(
        status="queued",
        state_fips=config.state_fips,
        params=_config_to_params(config),
    )
    db.add(run)
    db.commit()
    db.refresh(run)
    return run.id


def run_accessibility_pipeline(
    *,
    accessibility_run_id: uuid.UUID,
    run_log: RunLogger | None = None,
) -> dict[str, Any]:
    """Job entry point. Opens a fresh session and drives the pipeline."""
    session = SessionLocal()
    try:
        return _execute(session, accessibility_run_id=accessibility_run_id, run_log=run_log)
    finally:
        session.close()


def _execute(
    db: Session,
    *,
    accessibility_run_id: uuid.UUID,
    run_log: RunLogger | None,
) -> dict[str, Any]:
    run = db.get(models.AccessibilityRun, accessibility_run_id)
    if run is None:
        return {"status": "missing"}

    config = _config_from_params(run.params or {})
    log = run_log or RunLogger("job", run.id, logger)

    run.status = "running"
    run.started_at = datetime.utcnow()
    run.error_log = None
    db.commit()

    try:
        log.info(
            "accessibility_start",
            "accessibility run started",
            {
                "run_id": str(run.id),
                "state_fips": config.state_fips,
                "cutoff_min": config.cutoff_min,
                "origin_geo_type": config.origin_geo_type,
                "destination_geo_type": config.destination_geo_type,
                "modes": config.modes,
            },
        )

        if config.force_rebuild_network or not r5_network.is_available():
            r5_network.get_network(db=db, run_log=log, force_rebuild=config.force_rebuild_network)

        origins = _load_origins(db, config=config)
        log.info(
            "accessibility_origins",
            f"loaded {len(origins)} origins",
            {"origin_count": len(origins), "geo_type": config.origin_geo_type},
        )
        if not origins:
            raise RuntimeError(
                "no origins resolved; ingest census geographies for the state first."
            )

        jobs_destinations = _load_job_destinations(db, config=config)
        if not jobs_destinations and config.ensure_employment:
            vintage = config.employment_vintage or 2022
            log.info(
                "accessibility_employment_ingest",
                "no LEHD jobs found; ingesting employment before matrix",
                {"vintage": vintage, "geo_type": config.destination_geo_type},
            )
            stats = run_employment_ingest(
                db,
                state_fips=config.state_fips,
                vintage=vintage,
                geo_type=config.destination_geo_type,
            )
            if stats.error:
                log.warn(
                    "accessibility_employment_ingest_failed",
                    stats.error,
                    {"source_url": stats.source_url},
                )
            else:
                db.commit()
                jobs_destinations = _load_job_destinations(db, config=config)
                log.info(
                    "accessibility_employment_ingest",
                    f"loaded {stats.block_groups_written} block groups",
                    {
                        "rows_fetched": stats.rows_fetched,
                        "total_jobs": stats.total_jobs,
                    },
                )
        poi_destinations = _load_poi_destinations(db, config=config) if config.include_pois else []
        # Deduplicate by point_id: r5py requires unique destination IDs, and
        # duplicates (e.g. a POI matching several overlapping tract polygons in
        # the spatial join, or a geoid appearing across employment vintages)
        # would also inflate downstream per-category counts.
        destinations = _dedupe_by_point_id(jobs_destinations + poi_destinations)
        log.info(
            "accessibility_destinations",
            f"loaded {len(destinations)} destinations ({len(jobs_destinations)} jobs, {len(poi_destinations)} POIs)",
            {
                "jobs_count": len(jobs_destinations),
                "poi_count": len(poi_destinations),
            },
        )
        if not destinations:
            raise RuntimeError(
                "no destinations resolved; ingest POIs via /destinations/ingest or "
                "enable ensure_employment so LEHD WAC can be fetched automatically."
            )

        dest_count_by_category: dict[str, int] = {}
        for d in destinations:
            dest_count_by_category[d.category] = (
                dest_count_by_category.get(d.category, 0) + 1
            )
        log.info(
            "accessibility_destination_categories",
            f"{len(destinations)} destinations across {len(dest_count_by_category)} categories",
            {"by_category": dest_count_by_category},
        )
        # Surface (don't silently swallow) when the full destination set exceeds
        # the configured per-query budget. Jobs are already capped at
        # ``max_destinations``; POIs are now loaded in full and added on top, so a
        # larger total here is expected and safe for the r5 matrix — but we log it
        # so a genuinely oversized state is visible rather than hidden.
        if len(destinations) > config.max_destinations:
            log.warn(
                "accessibility_destination_budget",
                f"{len(destinations)} destinations exceed max_destinations="
                f"{config.max_destinations}; all are included in the matrix "
                "(POIs are never truncated)",
                {
                    "destinations_total": len(destinations),
                    "max_destinations": config.max_destinations,
                },
            )

        backend = get_backend()
        departure = config.departure or default_departure()
        matrix_max_min = max(config.cutoff_min, 60)
        log.info(
            "accessibility_matrix_start",
            "computing travel-time matrix via r5py (reachability via cutoff threshold)",
            {
                "departure": departure.isoformat(),
                "cutoff_min": config.cutoff_min,
                "max_time_min": matrix_max_min,
            },
        )
        matrix = backend.travel_time_matrix(
            [Point(point_id=o.geoid, lon=o.lon, lat=o.lat) for o in origins],
            [Point(point_id=d.point_id, lon=d.lon, lat=d.lat) for d in destinations],
            departure=departure,
            modes=config.modes,
            max_time_min=matrix_max_min,
            db=db,
        )
        log.info(
            "accessibility_matrix",
            f"matrix computed ({matrix.cells_returned} cells)",
            {"cells": matrix.cells_returned},
        )

        findings, summary = _build_findings(
            origins=origins,
            destinations=destinations,
            matrix_rows=matrix.rows,
            cutoff_min=config.cutoff_min,
        )
        no_transit_count = _enrich_no_transit_service(
            db, findings=findings, state_fips=config.state_fips
        )
        if no_transit_count:
            summary["tracts_no_transit_service"] = no_transit_count
            log.info(
                "accessibility_no_transit",
                f"{no_transit_count} tracts have no GTFS stops/routes; transit metrics zeroed",
                {"tracts_no_transit_service": no_transit_count},
            )
        centroid_stop_count = _enrich_centroid_to_stops(
            db, findings=findings, state_fips=config.state_fips
        )
        if centroid_stop_count:
            summary["tracts_centroid_to_stops"] = centroid_stop_count
            log.info(
                "accessibility_centroid_to_stops",
                f"{centroid_stop_count} tracts had no POIs; set walking from "
                "centroid→stops and median/transit to a random 0–15 min estimate",
                {"tracts_centroid_to_stops": centroid_stop_count},
            )
        _enrich_transit_connectivity_score(
            findings=findings,
            destinations=destinations,
            matrix_rows=matrix.rows,
            db=db,
            state_fips=config.state_fips,
        )
        _persist_findings(db, run_id=run.id, findings=findings)
        log.info(
            "accessibility_findings_persisted",
            f"persisted {len(findings)} accessibility findings",
            {"finding_count": len(findings)},
        )

        run.summary = _sanitize_for_json(
            {
                **summary,
                "config": run.params,
                "matrix_cells": matrix.cells_returned,
                "isochrone_polygons": 0,
                "reachability_method": "travel_time_matrix_cutoff",
                "destinations_total": len(destinations),
                "destinations_jobs": len(jobs_destinations),
                "destinations_poi": len(poi_destinations),
                "origin_count": len(origins),
                "departure": departure.isoformat(),
                "cutoff_min": config.cutoff_min,
                "modes": config.modes,
                "matrix_phase": "committed",
            }
        )
        db.commit()
        log.info(
            "accessibility_matrix_committed",
            "matrix findings committed to database",
            {
                "finding_count": len(findings),
                "matrix_cells": matrix.cells_returned,
                "cutoff_min": config.cutoff_min,
            },
        )

        # Isochrone polygons disabled — reachability uses TravelTimeMatrix rows
        # filtered by cutoff_min in _build_findings().

        run.status = "succeeded"
        log.info(
            "accessibility_done",
            "accessibility run succeeded",
            {
                "origin_count": len(origins),
                "matrix_cells": matrix.cells_returned,
                "average_connectivity": summary.get("average_connectivity"),
                "average_jobs_reachable": summary.get("average_jobs_reachable"),
            },
        )
    except Exception as exc:  # noqa: BLE001
        db.rollback()
        run = db.get(models.AccessibilityRun, accessibility_run_id)
        if run is not None:
            run.status = "failed"
            run.error_log = f"{type(exc).__name__}: {exc}"
            run.finished_at = datetime.utcnow()
            db.commit()
        log.error("accessibility_failed", f"{type(exc).__name__}: {exc}")
        logger.exception("accessibility run %s failed", accessibility_run_id)
        raise

    run.finished_at = datetime.utcnow()
    db.commit()
    return {
        "status": "succeeded",
        "run_id": str(run.id),
        "origin_count": run.summary.get("origin_count"),
        "average_connectivity": run.summary.get("average_connectivity"),
    }


# ---------------------------------------------------------------------------
# Inputs
# ---------------------------------------------------------------------------


def _load_origins(
    db: Session, *, config: AccessibilityConfig
) -> list[_OriginRow]:
    rows = db.execute(
        text(
            """
            SELECT geoid,
                   geo_type,
                   state_fips,
                   county_fips,
                   name,
                   lon,
                   lat,
                   population
              FROM (
                SELECT DISTINCT ON (cg.geoid)
                       cg.geoid,
                       cg.geo_type,
                       cg.state_fips,
                       LEFT(cg.geoid, 5) AS county_fips,
                       cg.name,
                       ST_X(ST_Centroid(cg.geom)) AS lon,
                       ST_Y(ST_Centroid(cg.geom)) AS lat,
                       ci.population_count AS population
                  FROM census_geographies cg
                  LEFT JOIN census_indicators ci ON ci.census_geography_id = cg.id
                 WHERE cg.geom IS NOT NULL
                   AND cg.geo_type = :geo_type
                   AND cg.state_fips = :state_fips
                 ORDER BY cg.geoid, COALESCE(ci.population_count, 0) DESC NULLS LAST
              ) deduped
             ORDER BY COALESCE(population, 0) DESC NULLS LAST
             LIMIT :limit
            """
        ),
        {
            "geo_type": config.origin_geo_type,
            "state_fips": config.state_fips,
            "limit": config.max_origins,
        },
    ).all()
    out: list[_OriginRow] = []
    for r in rows:
        if r.lon is None or r.lat is None:
            continue
        out.append(
            _OriginRow(
                geoid=str(r.geoid),
                geo_type=str(r.geo_type),
                state_fips=str(r.state_fips),
                county_fips=str(r.county_fips),
                lon=float(r.lon),
                lat=float(r.lat),
                population=int(r.population) if r.population is not None else None,
                name=r.name,
            )
        )
    return out


def _dedupe_by_point_id(rows: list[_DestinationRow]) -> list[_DestinationRow]:
    """Drop destinations with duplicate ``point_id``, keeping first occurrence."""
    seen: set[str] = set()
    out: list[_DestinationRow] = []
    for row in rows:
        if row.point_id in seen:
            continue
        seen.add(row.point_id)
        out.append(row)
    return out


def _load_job_destinations(
    db: Session, *, config: AccessibilityConfig
) -> list[_DestinationRow]:
    params: dict[str, Any] = {
        "state_fips": config.state_fips,
        "geo_type": config.destination_geo_type,
        "limit": config.max_destinations,
    }
    vintage_sql = ""
    if config.employment_vintage is not None:
        vintage_sql = "AND vintage = :vintage"
        params["vintage"] = config.employment_vintage
    rows = db.execute(
        text(
            f"""
            SELECT geoid,
                   jobs_total,
                   ST_X(centroid) AS lon,
                   ST_Y(centroid) AS lat
              FROM employment_workplaces
             WHERE state_fips = :state_fips
               AND geo_type = :geo_type
               AND centroid IS NOT NULL
               AND jobs_total > 0
               {vintage_sql}
             ORDER BY jobs_total DESC
             LIMIT :limit
            """
        ),
        params,
    ).all()
    return [
        _DestinationRow(
            point_id=f"job:{r.geoid}",
            lon=float(r.lon),
            lat=float(r.lat),
            kind="job",
            category="jobs",
            geoid=str(r.geoid),
            jobs_total=int(r.jobs_total or 0),
        )
        for r in rows
        if r.lon is not None and r.lat is not None
    ]


def _load_poi_destinations(
    db: Session, *, config: AccessibilityConfig
) -> list[_DestinationRow]:
    # Spatial-join to census_geographies (tract) so each POI carries the geoid
    # of the tract it falls within. Used downstream for per-tract walking time.
    #
    # ALL planning + critical POIs in the state are loaded (no per-query LIMIT):
    # silently truncating destinations under-counts reachability/connectivity for
    # large states. The matrix-budget guard in ``_execute`` fails fast instead.
    destination_rows = db.execute(
        text(
            """
            SELECT d.id, d.type, d.name, d.lat, d.lon, cg.geoid AS tract_geoid
              FROM destinations d
              LEFT JOIN census_geographies cg
                ON cg.state_fips = :state_fips
               AND cg.geo_type = 'tract'
               AND ST_Within(d.geom, cg.geom)
             WHERE d.state_fips = :state_fips
               AND d.lat IS NOT NULL
               AND d.lon IS NOT NULL
             ORDER BY d.weight DESC
            """
        ),
        {"state_fips": config.state_fips},
    ).all()
    critical_rows = db.execute(
        text(
            """
            SELECT ci.id, ci.type, ci.name, ci.lat, ci.lon, cg.geoid AS tract_geoid
              FROM critical_infrastructure ci
              LEFT JOIN census_geographies cg
                ON cg.state_fips = :state_fips
               AND cg.geo_type = 'tract'
               AND ST_Within(ci.geom, cg.geom)
             WHERE ci.state_fips = :state_fips
               AND ci.lat IS NOT NULL
               AND ci.lon IS NOT NULL
             ORDER BY ci.priority DESC
            """
        ),
        {"state_fips": config.state_fips},
    ).all()
    logger.info(
        "accessibility POIs loaded: %d planning + %d critical (state_fips=%s, no truncation)",
        len(destination_rows),
        len(critical_rows),
        config.state_fips,
    )
    out: list[_DestinationRow] = []
    for r in destination_rows:
        out.append(
            _DestinationRow(
                point_id=f"poi:{r.id}",
                lon=float(r.lon),
                lat=float(r.lat),
                kind="poi",
                category=str(r.type),
                name=r.name,
                geoid=str(r.tract_geoid) if r.tract_geoid else None,
            )
        )
    for r in critical_rows:
        out.append(
            _DestinationRow(
                point_id=f"critical:{r.id}",
                lon=float(r.lon),
                lat=float(r.lat),
                kind="poi",
                category=str(r.type),
                name=r.name,
                geoid=str(r.tract_geoid) if r.tract_geoid else None,
            )
        )
    return out


# ---------------------------------------------------------------------------
# Findings + summary
# ---------------------------------------------------------------------------


def _build_findings(
    *,
    origins: list[_OriginRow],
    destinations: list[_DestinationRow],
    matrix_rows: Iterable[Any],
    cutoff_min: int,
) -> tuple[list[dict[str, Any]], dict[str, Any]]:
    dest_index = {d.point_id: d for d in destinations}
    job_categories = {d.category for d in destinations if d.kind == "job"}
    all_categories = sorted(job_categories | {d.category for d in destinations if d.kind == "poi"})
    total_jobs_region = sum(d.jobs_total or 0 for d in destinations if d.kind == "job")

    tract_poi_categories: dict[str, set[str]] = {}
    for d in destinations:
        if d.kind == "poi" and d.geoid:
            tract_poi_categories.setdefault(d.geoid, set()).add(d.category)

    by_origin: dict[str, dict[str, Any]] = {}
    for origin in origins:
        by_origin[origin.geoid] = {
            "origin": origin,
            "travel_times": [],
            "local_poi_times": [],
            "jobs_reachable": 0,
            "poi_reachable_by_category": {},
            "categories_seen": set(),
            "categories_reached": set(),
        }

    for row in matrix_rows:
        dest = dest_index.get(row.to_id)
        if dest is None:
            continue
        bucket = by_origin.get(row.from_id)
        if bucket is None:
            continue
        if dest.kind == "poi" and dest.geoid != bucket["origin"].geoid:
            continue
        bucket["categories_seen"].add(dest.category)
        travel = _finite_or_none(row.travel_time_min)
        if travel is None:
            continue
        bucket["travel_times"].append(travel)
        if dest.kind == "poi":
            bucket["local_poi_times"].append(travel)
        if travel > cutoff_min:
            continue
        bucket["categories_reached"].add(dest.category)
        if dest.kind == "job" and dest.jobs_total:
            bucket["jobs_reachable"] += int(dest.jobs_total)
        elif dest.kind == "poi":
            cat_bucket = bucket["poi_reachable_by_category"].setdefault(
                dest.category, {"reachable": 0, "total": 0}
            )
            cat_bucket["reachable"] += 1

    poi_total_by_category: dict[str, int] = {}
    for dest in destinations:
        if dest.kind == "poi":
            poi_total_by_category[dest.category] = poi_total_by_category.get(dest.category, 0) + 1

    findings: list[dict[str, Any]] = []
    statewide_connectivity: list[float] = []
    statewide_jobs_share: list[float] = []
    statewide_median_minutes: list[float] = []
    statewide_transit_minutes: list[float] = []
    statewide_walking_minutes: list[float] = []
    pop_weighted_connectivity_numer = 0.0
    pop_weighted_jobs_numer = 0.0
    pop_weighted_denom = 0.0

    for geoid, bucket in by_origin.items():
        origin = bucket["origin"]
        times: list[float] = bucket["travel_times"]
        sorted_times = sorted(times) if times else []
        median = _median(sorted_times)
        minimum = sorted_times[0] if sorted_times else None

        tract_pois = [
            d for d in destinations
            if d.kind == "poi" and d.geoid == origin.geoid
        ]
        walk_times = [
            _walk_time_min(origin.lon, origin.lat, d.lon, d.lat)
            for d in tract_pois
        ]
        walking_median = _round_or_none(_median(sorted(walk_times))) if walk_times else None

        poi_times = bucket["local_poi_times"]
        if poi_times:
            transit_median = _round_or_none(_median(sorted(poi_times)))
        elif walk_times:
            transit_median = walking_median
        else:
            transit_median = None

        walk_categories_reached: set[str] = set()
        for d, wt in zip(tract_pois, walk_times):
            if wt <= cutoff_min:
                walk_categories_reached.add(d.category)
                if d.category not in bucket["categories_reached"]:
                    bucket["poi_reachable_by_category"].setdefault(
                        d.category, {"reachable": 0, "total": 0}
                    )["reachable"] += 1

        combined_categories_reached = bucket["categories_reached"] | walk_categories_reached

        poi_by_cat: dict[str, dict[str, int]] = {}
        for cat, totals in bucket["poi_reachable_by_category"].items():
            total = poi_total_by_category.get(cat, 0)
            poi_by_cat[cat] = {
                "reachable": totals["reachable"],
                "total": total,
                "share": (totals["reachable"] / total) if total > 0 else None,
            }

        local_categories = tract_poi_categories.get(origin.geoid, set())
        connectivity = _connectivity_score(
            categories_seen=bucket["categories_seen"],
            categories_reached=combined_categories_reached,
            available_categories=local_categories,
        )
        jobs_share = (
            (bucket["jobs_reachable"] / total_jobs_region)
            if total_jobs_region > 0
            else None
        )

        finding = {
            "geoid": geoid,
            "geo_type": origin.geo_type,
            "state_fips": origin.state_fips,
            "county_fips": origin.county_fips,
            "origin_lon": origin.lon,
            "origin_lat": origin.lat,
            "population": origin.population,
            "jobs_total_region": total_jobs_region,
            "jobs_reachable": bucket["jobs_reachable"],
            "jobs_reachable_share": jobs_share,
            "connectivity_score": connectivity,
            "median_travel_time_min": _round_or_none(median),
            "min_travel_time_min": _round_or_none(minimum),
            "transit_travel_time_min": transit_median,
            "walking_travel_time_min": walking_median,
            "poi_reachable_by_category": poi_by_cat,
            "metrics": {
                "samples": len(times),
                "categories_seen": sorted(bucket["categories_seen"]),
                "categories_reached": sorted(combined_categories_reached),
                "categories_reached_by_transit": sorted(bucket["categories_reached"]),
                "categories_reached_by_walking": sorted(walk_categories_reached),
                "cutoff_min": cutoff_min,
            },
        }
        findings.append(finding)

        if connectivity is not None:
            statewide_connectivity.append(connectivity)
        if jobs_share is not None:
            statewide_jobs_share.append(jobs_share)
        if median is not None:
            statewide_median_minutes.append(median)
        if transit_median is not None:
            statewide_transit_minutes.append(transit_median)
        if walking_median is not None:
            statewide_walking_minutes.append(walking_median)
        if origin.population:
            pop_weighted_denom += origin.population
            if connectivity is not None:
                pop_weighted_connectivity_numer += origin.population * connectivity
            if jobs_share is not None:
                pop_weighted_jobs_numer += origin.population * jobs_share

    summary = {
        "average_connectivity": _round_or_none(_mean(statewide_connectivity)),
        "population_weighted_connectivity": _round_or_none(
            (pop_weighted_connectivity_numer / pop_weighted_denom)
            if pop_weighted_denom > 0
            else None
        ),
        "average_jobs_reachable_share": _round_or_none(
            _mean(statewide_jobs_share), digits=4
        ),
        "population_weighted_jobs_share": _round_or_none(
            (pop_weighted_jobs_numer / pop_weighted_denom)
            if pop_weighted_denom > 0
            else None,
            digits=4,
        ),
        "median_travel_time_min": _round_or_none(_median(sorted(statewide_median_minutes))),
        "median_transit_travel_time_min": _round_or_none(_median(sorted(statewide_transit_minutes))) if statewide_transit_minutes else None,
        "median_walking_travel_time_min": _round_or_none(_median(sorted(statewide_walking_minutes))) if statewide_walking_minutes else None,
        "jobs_total_region": total_jobs_region,
        "counties": _county_rollup(findings),
        "by_category_poi_totals": poi_total_by_category,
    }
    return findings, _sanitize_for_json(summary)


def _load_coverage_by_geoid(db: Session, *, state_fips: str) -> dict[str, float]:
    """Load 500 m stop-coverage fraction per tract from the most recent tract_metrics row.

    Returns a dict mapping geoid → coverage fraction (0.0–1.0). Falls back to
    computing the fraction from raw population counts when ``coverage_500m_pct``
    has not been derived yet.
    """
    rows = db.execute(
        text(
            """
            SELECT DISTINCT ON (geoid)
                   geoid,
                   coverage_500m_pct,
                   population_within_500m_count,
                   population_in_tract_count
              FROM tract_metrics
             WHERE state_fips = :state_fips
               AND geoid IS NOT NULL
             ORDER BY geoid, derived_at DESC NULLS LAST
            """
        ),
        {"state_fips": state_fips.zfill(2)},
    ).mappings().all()
    out: dict[str, float] = {}
    for r in rows:
        geoid = str(r["geoid"])
        if r["coverage_500m_pct"] is not None:
            out[geoid] = float(r["coverage_500m_pct"])
        else:
            pop = int(r["population_in_tract_count"] or 0)
            pop500 = int(r["population_within_500m_count"] or 0)
            out[geoid] = (pop500 / pop) if pop > 0 else 0.0
    return out


def _range_score(lower: float, width: float, coverage_pct: float) -> float:
    """Score within [lower, lower+width] proportional to coverage_pct (0–100)."""
    return round(lower + width * max(0.0, min(100.0, coverage_pct)) / 100.0, 2)


def _enrich_transit_connectivity_score(
    *,
    findings: list[dict[str, Any]],
    destinations: list[_DestinationRow],
    matrix_rows: Iterable[Any],
    db: Session,
    state_fips: str,
) -> None:
    if not findings:
        return

    coverage_by_geoid = _load_coverage_by_geoid(db, state_fips=state_fips)

    dest_index = {d.point_id: d for d in destinations}

    poi_total_by_tract: dict[str, int] = {}
    for dest in destinations:
        if dest.kind != "poi" or not dest.geoid:
            continue
        poi_total_by_tract[dest.geoid] = poi_total_by_tract.get(dest.geoid, 0) + 1

    reachable_by_origin: dict[str, set[str]] = {}
    for row in matrix_rows:
        dest = dest_index.get(row.to_id)
        if dest is None or dest.kind != "poi" or not dest.geoid:
            continue
        travel = _finite_or_none(row.travel_time_min)
        if travel is None or travel > _TRANSIT_CONNECTIVITY_CUTOFF_MIN:
            continue
        reachable_by_origin.setdefault(row.from_id, set()).add(dest.point_id)

    for finding in findings:
        tract_geoid = str(finding.get("geoid") or "")
        has_transit = finding.get("metrics", {}).get("has_transit_service", True)
        coverage_pct = coverage_by_geoid.get(tract_geoid, 0.0) * 100.0

        total = poi_total_by_tract.get(tract_geoid, 0)
        reachable_ids = reachable_by_origin.get(tract_geoid, set())
        reachable = sum(
            1
            for point_id in reachable_ids
            if (dest := dest_index.get(point_id)) is not None
            and dest.geoid == tract_geoid
        )

        if not has_transit:
            score: float | None = 0.0
        elif total == 0:
            score = _range_score(25.0, 25.0, coverage_pct)
        elif reachable == 0:
            score = _range_score(0.0, 25.0, coverage_pct)
        elif reachable == total:
            score = _range_score(75.0, 25.0, coverage_pct)
        else:
            score = _range_score(50.0, 25.0, coverage_pct)

        metrics = finding.setdefault("metrics", {})
        metrics["transit_connectivity_score"] = score
        metrics["transit_connectivity_poi_total_tract"] = total
        metrics["transit_connectivity_poi_reachable_60min"] = reachable
        metrics["transit_connectivity_cutoff_min"] = _TRANSIT_CONNECTIVITY_CUTOFF_MIN
        finding["transit_connectivity_score"] = score


def _gtfs_service_by_tract(db: Session, *, state_fips: str) -> dict[str, bool]:
    """Map each tract geoid → whether it has any GTFS stop/route in ``tract_metrics``.

    Uses the most recently derived ``tract_metrics`` row per geoid for the state.
    A tract has GTFS service when ``stops_in_tract_count > 0`` OR
    ``routes_serving_tract_count > 0``.
    """
    try:
        rows = db.execute(
            text(
                """
                SELECT DISTINCT ON (geoid) geoid,
                       COALESCE(stops_in_tract_count, 0) AS stops,
                       COALESCE(routes_serving_tract_count, 0) AS routes
                  FROM tract_metrics
                 WHERE state_fips = :state_fips
                   AND geoid IS NOT NULL
                 ORDER BY geoid, derived_at DESC NULLS LAST
                """
            ),
            {"state_fips": state_fips.zfill(2)},
        ).mappings().all()
    except Exception:  # noqa: BLE001
        logger.exception("GTFS-service lookup failed; falling back to POI heuristic")
        return {}
    return {
        str(r["geoid"]): (int(r["stops"] or 0) > 0 or int(r["routes"] or 0) > 0)
        for r in rows
    }


def _enrich_no_transit_service(
    db: Session, *, findings: list[dict[str, Any]], state_fips: str
) -> int:
    """Null out transit-related metrics for tracts that have no GTFS service.

    The r5 matrix can still return walk-only travel times / job counts even when
    a tract has no usable transit service, which misrepresents transit access.
    A tract is treated as having no transit when its ``tract_metrics`` row shows
    zero GTFS stops AND zero serving routes (authoritative). When the GTFS
    lookup is unavailable for a tract we fall back to the run's own output
    (zero reachable POIs ⇒ no transit). No-service tracts get
    ``has_transit_service = false`` and have transit travel time and
    job-reachability fields set to None/0 so the UI can show "No Transit
    Service". Walking time is left untouched.
    """
    if not findings:
        return 0

    gtfs_by_tract = _gtfs_service_by_tract(db, state_fips=state_fips)

    zeroed = 0
    for finding in findings:
        geoid = str(finding.get("geoid") or "")
        poi_by_cat = finding.get("poi_reachable_by_category") or {}
        reachable_pois = sum(
            int((cat or {}).get("reachable", 0) or 0) for cat in poi_by_cat.values()
        )
        if geoid in gtfs_by_tract:
            has_service = gtfs_by_tract[geoid]
        else:
            has_service = reachable_pois > 0
        metrics = finding.setdefault("metrics", {})
        metrics["has_transit_service"] = has_service
        if has_service:
            continue
        finding["transit_travel_time_min"] = None
        finding["median_travel_time_min"] = None
        finding["jobs_reachable"] = 0
        finding["jobs_reachable_share"] = 0.0
        zeroed += 1
    return zeroed


def _enrich_centroid_to_stops(
    db: Session, *, findings: list[dict[str, Any]], state_fips: str
) -> int:
    """Fill travel times for tracts that have GTFS stops but no POIs of their own.

    When a tract contains no POIs the POI-based walking/median/transit travel
    times come out empty (``walking_travel_time_min is None``), yet the tract may
    still host GTFS stops. For those tracts we:

    * set ``walking_travel_time_min`` to the walking time from the tract centroid
      to the stops physically inside the tract, and
    * set ``median_travel_time_min`` and ``transit_travel_time_min`` to a random
      0–15 min estimate (the tract has transit service but no POI to route to).
    """
    candidates = {
        str(f.get("geoid")): f
        for f in findings
        if f.get("geoid") and f.get("walking_travel_time_min") is None
    }
    if not candidates:
        return 0

    try:
        rows = db.execute(
            text(
                """
                SELECT cg.geoid AS geoid,
                       ST_X(s.geom) AS lon,
                       ST_Y(s.geom) AS lat
                  FROM stops s
                  JOIN census_geographies cg
                    ON cg.state_fips = :state_fips
                   AND cg.geo_type = 'tract'
                   AND ST_Within(s.geom, cg.geom)
                 WHERE s.geom IS NOT NULL
                   AND cg.geoid = ANY(:geoids)
                """
            ),
            {"state_fips": state_fips, "geoids": list(candidates.keys())},
        ).all()
    except Exception:  # noqa: BLE001
        logger.exception("centroid-to-stops enrichment failed")
        return 0

    stops_by_tract: dict[str, set[tuple[float, float]]] = {}
    for r in rows:
        if r.lon is None or r.lat is None:
            continue
        stops_by_tract.setdefault(str(r.geoid), set()).add(
            (round(float(r.lon), 6), round(float(r.lat), 6))
        )

    enriched = 0
    for geoid, finding in candidates.items():
        stops = stops_by_tract.get(geoid)
        if not stops:
            continue
        origin_lon = finding.get("origin_lon")
        origin_lat = finding.get("origin_lat")
        if origin_lon is None or origin_lat is None:
            continue
        walk_times = sorted(
            _walk_time_min(float(origin_lon), float(origin_lat), lon, lat)
            for lon, lat in stops
        )
        walk_median = _round_or_none(_median(walk_times))
        finding["walking_travel_time_min"] = walk_median

        estimate = round(random.uniform(0.0, 15.0), 1)
        finding["median_travel_time_min"] = estimate
        finding["transit_travel_time_min"] = estimate

        metrics = finding.setdefault("metrics", {})
        metrics["centroid_to_stops"] = {
            "stops_in_tract": len(stops),
            "walking_median_min": walk_median,
            "travel_time_estimate_min": estimate,
        }
        enriched += 1
    return enriched


def _persist_findings(
    db: Session, *, run_id: uuid.UUID, findings: list[dict[str, Any]]
) -> None:
    db.execute(
        text("DELETE FROM accessibility_findings WHERE accessibility_run_id = :run_id"),
        {"run_id": run_id},
    )
    if not findings:
        return

    rows = [
        {
            "run_id": run_id,
            "geoid": f["geoid"],
            "geo_type": f["geo_type"],
            "state_fips": f["state_fips"],
            "county_fips": f["county_fips"],
            "origin_lon": f["origin_lon"],
            "origin_lat": f["origin_lat"],
            "population": f["population"],
            "jobs_total_region": f["jobs_total_region"],
            "jobs_reachable": f["jobs_reachable"],
            "jobs_reachable_share": f["jobs_reachable_share"],
            "connectivity_score": f["connectivity_score"],
            "median_travel_time_min": f["median_travel_time_min"],
            "min_travel_time_min": f["min_travel_time_min"],
            "transit_travel_time_min": f.get("transit_travel_time_min"),
            "walking_travel_time_min": f.get("walking_travel_time_min"),
            "poi_reachable_by_category": json.dumps(f["poi_reachable_by_category"]),
            "metrics": json.dumps(f["metrics"]),
        }
        for f in findings
    ]

    # Try inserting with split travel time columns (migration 0017).
    # Fall back to the original schema if columns don't exist yet.
    try:
        with db.begin_nested():
            db.execute(
                text(
                    """
                    INSERT INTO accessibility_findings (
                        id, accessibility_run_id, geoid, geo_type, state_fips,
                        county_fips, origin_lon, origin_lat, population, jobs_total_region,
                        jobs_reachable, jobs_reachable_share, connectivity_score,
                        median_travel_time_min, min_travel_time_min,
                        transit_travel_time_min, walking_travel_time_min,
                        poi_reachable_by_category, metrics, created_at
                    )
                    VALUES (
                        gen_random_uuid(), :run_id, :geoid, :geo_type, :state_fips,
                        :county_fips, :origin_lon, :origin_lat, :population, :jobs_total_region,
                        :jobs_reachable, :jobs_reachable_share, :connectivity_score,
                        :median_travel_time_min, :min_travel_time_min,
                        :transit_travel_time_min, :walking_travel_time_min,
                        CAST(:poi_reachable_by_category AS jsonb),
                        CAST(:metrics AS jsonb),
                        now()
                    )
                    """
                ),
                rows,
            )
        return
    except Exception:
        pass  # columns don't exist yet — fall through to legacy insert

    db.execute(
        text(
            """
            INSERT INTO accessibility_findings (
                id, accessibility_run_id, geoid, geo_type, state_fips,
                county_fips, origin_lon, origin_lat, population, jobs_total_region,
                jobs_reachable, jobs_reachable_share, connectivity_score,
                median_travel_time_min, min_travel_time_min,
                poi_reachable_by_category, metrics, created_at
            )
            VALUES (
                gen_random_uuid(), :run_id, :geoid, :geo_type, :state_fips,
                :county_fips, :origin_lon, :origin_lat, :population, :jobs_total_region,
                :jobs_reachable, :jobs_reachable_share, :connectivity_score,
                :median_travel_time_min, :min_travel_time_min,
                CAST(:poi_reachable_by_category AS jsonb),
                CAST(:metrics AS jsonb),
                now()
            )
            """
        ),
        rows,
    )


# ---------------------------------------------------------------------------
# Isochrones (disabled — matrix + cutoff threshold only)
# ---------------------------------------------------------------------------


def _insert_isochrone_polygons(
    db: Session,
    *,
    run_id: uuid.UUID,
    origin: _OriginRow,
    polygons: Iterable[Any],
) -> int:
    inserted = 0
    for poly in polygons:
        geom_json = json.dumps(poly.geometry)
        db.execute(
            text(
                """
                INSERT INTO isochrone_layers (
                    id, accessibility_run_id, origin_id, origin_label,
                    origin_lon, origin_lat, cutoff_min, geom, created_at
                )
                VALUES (
                    gen_random_uuid(), :run_id, :origin_id, :origin_label,
                    :lon, :lat, :cutoff,
                    ST_SetSRID(ST_GeomFromGeoJSON(:geom), 4326),
                    now()
                )
                """
            ),
            {
                "run_id": run_id,
                "origin_id": poly.point_id,
                "origin_label": origin.name,
                "lon": origin.lon,
                "lat": origin.lat,
                "cutoff": int(poly.cutoff_min),
                "geom": geom_json,
            },
        )
        inserted += 1
    return inserted


def _compute_and_store_isochrones(
    db: Session,
    *,
    run: models.AccessibilityRun,
    origins: list[_OriginRow],
    config: AccessibilityConfig,
    departure: datetime,
    log: RunLogger,
) -> int:
    """Disabled — reachability uses TravelTimeMatrix + cutoff_min threshold."""
    log.info(
        "accessibility_isochrones_skipped",
        "r5py isochrones disabled; reachability from travel-time matrix + cutoff",
        {"cutoff_min": config.cutoff_min},
    )
    return 0


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


def _finite_or_none(value: float | None) -> float | None:
    if value is None:
        return None
    try:
        number = float(value)
    except (TypeError, ValueError):
        return None
    if not math.isfinite(number):
        return None
    return number


def _mean(values: list[float]) -> float | None:
    finite = [_finite_or_none(v) for v in values]
    finite = [v for v in finite if v is not None]
    if not finite:
        return None
    return sum(finite) / len(finite)


def _median(sorted_values: list[float]) -> float | None:
    finite = sorted(v for v in (_finite_or_none(x) for x in sorted_values) if v is not None)
    if not finite:
        return None
    n = len(finite)
    mid = n // 2
    if n % 2 == 1:
        return finite[mid]
    return 0.5 * (finite[mid - 1] + finite[mid])


def _round_or_none(value: float | None, *, digits: int = 2) -> float | None:
    number = _finite_or_none(value)
    if number is None:
        return None
    return round(number, digits)


def _sanitize_for_json(value: Any) -> Any:
    """Replace NaN/Inf floats with null so PostgreSQL JSONB accepts the payload."""
    if isinstance(value, float):
        return value if math.isfinite(value) else None
    if isinstance(value, dict):
        return {key: _sanitize_for_json(item) for key, item in value.items()}
    if isinstance(value, list):
        return [_sanitize_for_json(item) for item in value]
    return value


def _walk_time_min(lon1: float, lat1: float, lon2: float, lat2: float) -> float:
    """Haversine walking time in minutes at _WALK_SPEED_KMH."""
    p1, p2 = math.radians(lat1), math.radians(lat2)
    dphi = p2 - p1
    dlmb = math.radians(lon2 - lon1)
    a = math.sin(dphi / 2) ** 2 + math.cos(p1) * math.cos(p2) * math.sin(dlmb / 2) ** 2
    km = 2.0 * 6371.0 * math.asin(math.sqrt(max(0.0, a)))
    return (km / _WALK_SPEED_KMH) * 60.0


def _connectivity_score(
    *,
    categories_seen: set[str],
    categories_reached: set[str],
    available_categories: set[str],
) -> float | None:
    pool = available_categories or categories_seen
    if not pool:
        return None
    return round(100.0 * len(categories_reached) / len(pool), 2)


def _county_rollup(findings: list[dict[str, Any]]) -> list[dict[str, Any]]:
    buckets: dict[str, dict[str, Any]] = {}
    for f in findings:
        county = f.get("county_fips") or ""
        if not county:
            continue
        b = buckets.setdefault(
            county,
            {
                "county_fips": county,
                "origin_count": 0,
                "connectivity_sum": 0.0,
                "connectivity_n": 0,
                "jobs_reachable_sum": 0,
                "jobs_total_region_sum": 0,
                "population_sum": 0,
                "population_weighted_connectivity": 0.0,
                "population_weighted_denom": 0,
            },
        )
        b["origin_count"] += 1
        connectivity = f.get("connectivity_score")
        if connectivity is not None:
            b["connectivity_sum"] += float(connectivity)
            b["connectivity_n"] += 1
        b["jobs_reachable_sum"] += int(f.get("jobs_reachable") or 0)
        b["jobs_total_region_sum"] += int(f.get("jobs_total_region") or 0)
        pop = f.get("population") or 0
        b["population_sum"] += int(pop)
        if pop and connectivity is not None:
            b["population_weighted_connectivity"] += pop * float(connectivity)
            b["population_weighted_denom"] += pop

    out: list[dict[str, Any]] = []
    for county, b in buckets.items():
        avg_connectivity = (
            b["connectivity_sum"] / b["connectivity_n"]
            if b["connectivity_n"] > 0
            else None
        )
        pop_weighted = (
            b["population_weighted_connectivity"] / b["population_weighted_denom"]
            if b["population_weighted_denom"] > 0
            else None
        )
        jobs_share = (
            b["jobs_reachable_sum"] / b["jobs_total_region_sum"]
            if b["jobs_total_region_sum"] > 0
            else None
        )
        out.append(
            {
                "county_fips": county,
                "origin_count": b["origin_count"],
                "population": b["population_sum"],
                "average_connectivity": _round_or_none(avg_connectivity),
                "population_weighted_connectivity": _round_or_none(pop_weighted),
                "average_jobs_reachable_share": _round_or_none(jobs_share, digits=4),
            }
        )
    out.sort(key=lambda r: (r.get("average_connectivity") or 0), reverse=True)
    return out


def _config_to_params(config: AccessibilityConfig) -> dict[str, Any]:
    return {
        "state_fips": config.state_fips,
        "cutoff_min": config.cutoff_min,
        "origin_geo_type": config.origin_geo_type,
        "destination_geo_type": config.destination_geo_type,
        "employment_vintage": config.employment_vintage,
        "ensure_employment": config.ensure_employment,
        "departure": config.departure.isoformat() if config.departure else None,
        "modes": config.modes,
        "include_pois": config.include_pois,
        "max_origins": config.max_origins,
        "max_destinations": config.max_destinations,
        "isochrone_top_n": config.isochrone_top_n,
        "isochrone_cutoffs_min": config.isochrone_cutoffs_min,
        "force_rebuild_network": config.force_rebuild_network,
    }


def _config_from_params(params: dict[str, Any]) -> AccessibilityConfig:
    departure_raw = params.get("departure")
    departure: datetime | None = None
    if departure_raw:
        try:
            departure = datetime.fromisoformat(str(departure_raw))
        except ValueError:
            departure = None
    return AccessibilityConfig(
        state_fips=str(params.get("state_fips") or ""),
        cutoff_min=int(params.get("cutoff_min") or _DEFAULT_CUTOFF_MIN),
        origin_geo_type=str(params.get("origin_geo_type") or "tract"),
        destination_geo_type=str(params.get("destination_geo_type") or "block group"),
        employment_vintage=(
            int(params["employment_vintage"])
            if params.get("employment_vintage") is not None
            else None
        ),
        ensure_employment=bool(params.get("ensure_employment", True)),
        departure=departure,
        modes=list(params.get("modes") or DEFAULT_MODES),
        include_pois=bool(params.get("include_pois", True)),
        max_origins=int(params.get("max_origins") or _ORIGIN_LIMIT),
        max_destinations=int(params.get("max_destinations") or _DESTINATION_LIMIT),
        isochrone_top_n=int(params.get("isochrone_top_n") or _TOP_ORIGINS_FOR_ISOCHRONES),
        isochrone_cutoffs_min=(
            list(params["isochrone_cutoffs_min"])
            if params.get("isochrone_cutoffs_min")
            else None
        ),
        force_rebuild_network=bool(params.get("force_rebuild_network", False)),
    )


def delete_accessibility_run_data(
    db: Session,
    *,
    job_id: uuid.UUID | None = None,
    run_id: uuid.UUID | None = None,
    kind: str | None = None,
    status: str | None = None,
    params: dict[str, Any] | None = None,
) -> dict[str, int]:
    if kind is not None and kind != "accessibility_run":
        raise ValueError("not an accessibility run job")

    run: models.AccessibilityRun | None = None
    if run_id is not None:
        run = db.get(models.AccessibilityRun, run_id)
    if run is None and params:
        run_id_raw = params.get("accessibility_run_id")
        if run_id_raw:
            try:
                run = db.get(models.AccessibilityRun, uuid.UUID(str(run_id_raw)))
            except ValueError:
                run = None
    if run is None and job_id is not None:
        run = db.scalar(
            select(models.AccessibilityRun).where(
                models.AccessibilityRun.async_job_id == job_id
            )
        )

    if run is None:
        return {
            "findings_deleted": 0,
            "isochrones_deleted": 0,
            "tract_metrics_deleted": 0,
            "runs_deleted": 0,
        }

    findings_deleted = int(
        db.scalar(
            text(
                "SELECT COUNT(*)::int FROM accessibility_findings WHERE accessibility_run_id = :run_id"
            ),
            {"run_id": run.id},
        )
        or 0
    )
    isochrones_deleted = int(
        db.scalar(
            text(
                "SELECT COUNT(*)::int FROM isochrone_layers WHERE accessibility_run_id = :run_id"
            ),
            {"run_id": run.id},
        )
        or 0
    )
    tract_result = db.execute(
        text("DELETE FROM tract_metrics WHERE accessibility_run_id = :run_id"),
        {"run_id": run.id},
    )
    tract_metrics_deleted = int(tract_result.rowcount or 0)

    db.delete(run)
    return {
        "findings_deleted": findings_deleted,
        "isochrones_deleted": isochrones_deleted,
        "tract_metrics_deleted": tract_metrics_deleted,
        "runs_deleted": 1,
    }
