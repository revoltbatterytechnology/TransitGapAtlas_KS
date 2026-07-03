"""Service corridor coverage — secondary planning KPI.

This module implements the route-buffer model from the connectivity-score
plan. It is intentionally separate from :mod:`kpi_engine` so the official
OSM travel-time KPI keeps its statewide, uniform definition.

Two layers feed the planning model:

* ``destinations`` (universities, government, cities, grocery) — weighted
  destination score, normalized statewide to a 0-100 ``coverage_score``.
* ``critical_infrastructure`` (hospitals, emergency services) — scored on
  its own ``critical_coverage_score`` (reachable / total within corridor).

All numerator + denominator counts are constrained to the **service
corridor** — the intersection of the state with a buffer (default 1600 m)
around GTFS stops in scope. Areas outside transit-influenced corridors do not
contribute to any score here.
"""

from __future__ import annotations

import logging
import uuid
from dataclasses import dataclass, field
from typing import Any

from sqlalchemy import bindparam, text
from sqlalchemy.dialects.postgresql import ARRAY
from sqlalchemy.dialects.postgresql import UUID as PGUUID
from sqlalchemy.orm import Session

logger = logging.getLogger(__name__)


PLANNING_CATEGORIES = (
    "university",
    "university_building",
    "government",
    "city",
    "grocery",
    "health_social",
)
CRITICAL_CATEGORIES = ("hospital", "police", "fire_station", "ambulance_station")
DEFAULT_BUFFER_M = 1600.0


@dataclass
class CorridorMeta:
    buffer_m: float
    corridor_area_km2: float | None
    destinations_in_corridor: int
    critical_in_corridor: int


def _destination_pins(
    destinations: list[dict[str, Any]],
    ids: set[uuid.UUID],
    *,
    include_metadata: bool = False,
) -> list[dict[str, Any]]:
    pins: list[dict[str, Any]] = []
    for d in destinations:
        if d["id"] not in ids:
            continue
        pin: dict[str, Any] = {
            "id": str(d["id"]),
            "type": d["type"],
            "name": d["name"],
            "lat": d["lat"],
            "lon": d["lon"],
            "county_fips": d.get("county_fips"),
        }
        if include_metadata:
            meta = d.get("metadata_json")
            if isinstance(meta, dict) and meta:
                pin["metadata"] = meta
        pins.append(pin)
    return pins


@dataclass
class CountyCoverage:
    county_fips: str
    raw_score: float
    score: float
    reachable_count: int
    total_count: int
    reachable_share: float | None
    by_category: dict[str, int]
    reachable_destinations: list[dict[str, Any]]
    unreachable_destinations: list[dict[str, Any]]
    critical_reachable_count: int
    critical_total_count: int
    critical_scope_total_count: int
    critical_score: float | None
    critical_by_type: dict[str, int]
    critical_reachable: list[dict[str, Any]]
    critical_unreachable: list[dict[str, Any]]
    critical_unreachable_in_corridor: list[dict[str, Any]]


@dataclass
class CorridorCoverageResult:
    state_fips: str
    corridor: CorridorMeta
    planning_score: float | None
    planning_reachable_count: int
    planning_total_count: int
    planning_reachable_share: float | None
    planning_by_category: dict[str, int]
    planning_reachable: list[dict[str, Any]]
    planning_unreachable: list[dict[str, Any]]
    critical_score: float | None
    critical_reachable_count: int
    critical_total_count: int
    critical_scope_total_count: int
    critical_by_type: dict[str, int]
    critical_reachable: list[dict[str, Any]]
    critical_unreachable: list[dict[str, Any]]
    critical_unreachable_in_corridor: list[dict[str, Any]]
    by_county: list[CountyCoverage] = field(default_factory=list)


def _stop_feed_clause(
    *,
    feed_import_id: uuid.UUID | None,
    feed_ids: list[uuid.UUID] | None,
    alias: str = "s",
) -> tuple[str, dict[str, Any]]:
    if feed_import_id is not None:
        return (
            f"AND {alias}.feed_import_id = :feed_import_id",
            {"feed_import_id": feed_import_id},
        )
    if feed_ids:
        return (
            f"AND {alias}.feed_id = ANY(:feed_ids)",
            {"feed_ids": feed_ids},
        )
    return "", {}


def _bind_feed_param(stmt, *, feed_ids: list[uuid.UUID] | None):
    if feed_ids:
        return stmt.bindparams(bindparam("feed_ids", type_=ARRAY(PGUUID(as_uuid=True))))
    return stmt


def _build_corridor_geom(
    db: Session,
    *,
    state_fips: str,
    buffer_m: float,
    feed_import_id: uuid.UUID | None,
    feed_ids: list[uuid.UUID] | None,
) -> tuple[str | None, float | None]:
    """Build the corridor polygon in PostGIS, return EWKB hex + area (km^2).

    Implements ``state_boundary ∩ ST_Union(ST_Buffer(stops, buffer_m))``.
    The state boundary is approximated by the union of census tract polygons
    for the state (no separate counties polygon table exists in this PoC).
    """
    stop_clause, stop_params = _stop_feed_clause(
        feed_import_id=feed_import_id, feed_ids=feed_ids
    )
    sql = text(
        f"""
        WITH state_geom AS (
            SELECT ST_Union(cg.geom)::geometry AS geom
              FROM census_geographies cg
             WHERE cg.geo_type = 'tract'
               AND cg.state_fips = :state_fips
               AND cg.geom IS NOT NULL
        ),
        stop_buffer AS (
            SELECT ST_Union(
                       ST_Buffer(s.geom::geography, :buffer_m)::geometry
                   ) AS geom
              FROM stops s
             WHERE s.geom IS NOT NULL
               {stop_clause}
        )
        SELECT
            ST_AsEWKB(
                ST_Intersection(state_geom.geom, stop_buffer.geom)
            ) AS geom,
            ST_Area(
                ST_Intersection(state_geom.geom, stop_buffer.geom)::geography
            ) / 1000000.0 AS area_km2
          FROM state_geom, stop_buffer
        """
    )
    sql = _bind_feed_param(sql, feed_ids=feed_ids)
    params = {"state_fips": state_fips, "buffer_m": buffer_m, **stop_params}
    row = db.execute(sql, params).first()
    if row is None or row[0] is None:
        return None, None
    return bytes(row[0]).hex(), float(row[1]) if row[1] is not None else None


def _county_geometries_sql(state_fips: str) -> str:
    """Return SQL that yields (county_fips, county_geom) for a state via tract union."""
    return """
        SELECT LEFT(cg.geoid, 5) AS county_fips,
               ST_Union(cg.geom) AS county_geom
          FROM census_geographies cg
         WHERE cg.geo_type = 'tract'
           AND cg.state_fips = :state_fips
           AND cg.geom IS NOT NULL
         GROUP BY LEFT(cg.geoid, 5)
    """


def _route_stops_for_county_sql(buffer_m: float) -> str:
    """SQL that returns route-extent stops served by stops inside a county corridor.

    Inputs as bind params:
      :county_fips, :state_fips, :corridor (EWKB hex), :buffer_m
      :feed_import_id OR :feed_ids
    """
    # The CTE walks: county_corridor -> county_stops -> routes that touch
    # those stops -> ALL stops on those routes. The destination/critical
    # proximity test is done in the outer query against this full route stop
    # set.
    return """
        WITH county_geom AS (
            SELECT ST_Union(cg.geom) AS geom
              FROM census_geographies cg
             WHERE cg.geo_type = 'tract'
               AND cg.state_fips = :state_fips
               AND LEFT(cg.geoid, 5) = :county_fips
               AND cg.geom IS NOT NULL
        ),
        corridor_geom AS (
            SELECT ST_GeomFromEWKB(decode(:corridor, 'hex')) AS geom
        ),
        county_corridor AS (
            SELECT ST_Intersection(c.geom, co.geom) AS geom
              FROM county_geom c, corridor_geom co
        ),
        county_stops AS (
            SELECT DISTINCT s.feed_id, s.feed_import_id, s.stop_id
              FROM stops s, county_corridor cc
             WHERE s.geom IS NOT NULL
               AND ST_Within(s.geom, cc.geom)
               {stop_clause}
        ),
        county_routes AS (
            SELECT DISTINCT t.feed_id, t.feed_import_id, t.route_id
              FROM trips t
              JOIN stop_times st
                ON st.feed_id = t.feed_id
               AND st.feed_import_id = t.feed_import_id
               AND st.trip_id = t.trip_id
              JOIN county_stops cs
                ON cs.feed_id = st.feed_id
               AND cs.feed_import_id = st.feed_import_id
               AND cs.stop_id = st.stop_id
        ),
        route_stops AS (
            SELECT DISTINCT s.pk AS stop_pk, s.stop_id, s.geom
              FROM stops s
              JOIN stop_times st
                ON st.feed_id = s.feed_id
               AND st.feed_import_id = s.feed_import_id
               AND st.stop_id = s.stop_id
              JOIN trips t
                ON t.feed_id = st.feed_id
               AND t.feed_import_id = st.feed_import_id
               AND t.trip_id = st.trip_id
              JOIN county_routes cr
                ON cr.feed_id = t.feed_id
               AND cr.feed_import_id = t.feed_import_id
               AND cr.route_id = t.route_id
             WHERE s.geom IS NOT NULL
        )
    """


def _score_one_county(
    db: Session,
    *,
    county_fips: str,
    state_fips: str,
    corridor_hex: str,
    buffer_m: float,
    feed_import_id: uuid.UUID | None,
    feed_ids: list[uuid.UUID] | None,
) -> tuple[
    list[tuple[uuid.UUID, str, str | None, float, float, int]],  # planning reachable rows
    list[tuple[uuid.UUID, str, str | None, float, float, int]],  # critical reachable rows
]:
    stop_clause, stop_params = _stop_feed_clause(
        feed_import_id=feed_import_id, feed_ids=feed_ids
    )
    base_cte = _route_stops_for_county_sql(buffer_m).format(stop_clause=stop_clause)

    # Constrain reachability to destinations that are themselves inside the
    # service corridor (CROSS JOIN corridor_geom + ST_Within). Without this an
    # out-of-corridor POI could be counted reachable, so pins/counts disagree
    # with the in-corridor denominators.
    planning_sql = text(
        f"""
        {base_cte}
        SELECT DISTINCT d.id, d.type, d.name, d.lat, d.lon, d.weight
          FROM destinations d
          JOIN route_stops rs
            ON ST_DWithin(d.geom::geography, rs.geom::geography, :buffer_m)
          CROSS JOIN corridor_geom corr
         WHERE d.state_fips = :state_fips
           AND ST_Within(d.geom, corr.geom)
        """
    )
    planning_sql = _bind_feed_param(planning_sql, feed_ids=feed_ids)

    critical_sql = text(
        f"""
        {base_cte}
        SELECT DISTINCT ci.id, ci.type, ci.name, ci.lat, ci.lon, ci.priority
          FROM critical_infrastructure ci
          JOIN route_stops rs
            ON ST_DWithin(ci.geom::geography, rs.geom::geography, :buffer_m)
          CROSS JOIN corridor_geom corr
         WHERE ci.state_fips = :state_fips
           AND ST_Within(ci.geom, corr.geom)
        """
    )
    critical_sql = _bind_feed_param(critical_sql, feed_ids=feed_ids)

    params: dict[str, Any] = {
        "county_fips": county_fips,
        "state_fips": state_fips,
        "corridor": corridor_hex,
        "buffer_m": buffer_m,
        **stop_params,
    }
    planning_rows = db.execute(planning_sql, params).all()
    critical_rows = db.execute(critical_sql, params).all()
    return (
        [(r[0], r[1], r[2], float(r[3]), float(r[4]), int(r[5])) for r in planning_rows],
        [(r[0], r[1], r[2], float(r[3]), float(r[4]), int(r[5])) for r in critical_rows],
    )


def _load_destinations_in_corridor(
    db: Session, *, state_fips: str, corridor_hex: str
) -> list[dict[str, Any]]:
    """Load planning destinations INSIDE the service corridor.

    These pins drive the reachable/unreachable lists (e.g. the by-distance
    table), so they stay scoped to the corridor. The category-grid denominators
    are computed separately from the live POI tables on the frontend (all POIs
    in scope), so out-of-corridor destinations still count there as unreachable.
    """
    rows = db.execute(
        text(
            """
            SELECT d.id, d.type, d.name, d.lat, d.lon, d.weight,
                   (SELECT LEFT(cg.geoid, 5)
                      FROM census_geographies cg
                     WHERE cg.geo_type = 'tract'
                       AND cg.state_fips = :state_fips
                       AND cg.geom IS NOT NULL
                       AND ST_Intersects(cg.geom, d.geom)
                     LIMIT 1) AS county_fips
              FROM destinations d
             WHERE d.state_fips = :state_fips
               AND ST_Within(d.geom, ST_GeomFromEWKB(decode(:corridor, 'hex')))
            """
        ),
        {"state_fips": state_fips, "corridor": corridor_hex},
    ).mappings().all()
    return [dict(r) for r in rows]


def _load_critical_in_corridor(
    db: Session, *, state_fips: str, corridor_hex: str
) -> list[dict[str, Any]]:
    rows = db.execute(
        text(
            """
            SELECT ci.id, ci.type, ci.name, ci.lat, ci.lon, ci.priority,
                   ci.metadata_json,
                   (SELECT LEFT(cg.geoid, 5)
                      FROM census_geographies cg
                     WHERE cg.geo_type = 'tract'
                       AND cg.state_fips = :state_fips
                       AND cg.geom IS NOT NULL
                       AND ST_Intersects(cg.geom, ci.geom)
                     LIMIT 1) AS county_fips
              FROM critical_infrastructure ci
             WHERE ci.state_fips = :state_fips
               AND ST_Within(ci.geom, ST_GeomFromEWKB(decode(:corridor, 'hex')))
            """
        ),
        {"state_fips": state_fips, "corridor": corridor_hex},
    ).mappings().all()
    return [dict(r) for r in rows]


def _load_critical_by_county(
    db: Session, *, state_fips: str
) -> list[dict[str, Any]]:
    """Load all critical infrastructure in the state with county assignment.

    Used for county-scoped reachable/unreachable pin lists so facilities
    outside the service corridor still appear as unreachable for their county.
    """
    rows = db.execute(
        text(
            """
            SELECT ci.id, ci.type, ci.name, ci.lat, ci.lon, ci.priority,
                   ci.metadata_json,
                   (SELECT LEFT(cg.geoid, 5)
                      FROM census_geographies cg
                     WHERE cg.geo_type = 'tract'
                       AND cg.state_fips = :state_fips
                       AND cg.geom IS NOT NULL
                       AND ST_Intersects(cg.geom, ci.geom)
                     LIMIT 1) AS county_fips
              FROM critical_infrastructure ci
             WHERE ci.state_fips = :state_fips
            """
        ),
        {"state_fips": state_fips},
    ).mappings().all()
    return [dict(r) for r in rows]


def _list_counties(db: Session, *, state_fips: str) -> list[str]:
    rows = db.execute(
        text(
            f"""
            SELECT DISTINCT LEFT(cg.geoid, 5) AS county_fips
              FROM census_geographies cg
             WHERE cg.geo_type = 'tract'
               AND cg.state_fips = :state_fips
             ORDER BY county_fips
            """
        ),
        {"state_fips": state_fips},
    ).all()
    return [r[0] for r in rows if r[0]]


def compute_corridor_coverage(
    db: Session,
    *,
    state_fips: str,
    feed_import_id: uuid.UUID | None = None,
    feed_ids: list[uuid.UUID] | None = None,
    buffer_m: float = DEFAULT_BUFFER_M,
) -> CorridorCoverageResult | None:
    """Compute the planning + critical corridor coverage payload.

    Returns ``None`` when no service corridor can be built (no in-scope
    stops or no tracts for the state).
    """
    state_fips = state_fips.strip().zfill(2)
    corridor_hex, area_km2 = _build_corridor_geom(
        db,
        state_fips=state_fips,
        buffer_m=buffer_m,
        feed_import_id=feed_import_id,
        feed_ids=feed_ids,
    )
    if corridor_hex is None:
        logger.info(
            "corridor coverage skipped: no service corridor for state_fips=%s",
            state_fips,
        )
        return None

    planning_all = _load_destinations_in_corridor(
        db, state_fips=state_fips, corridor_hex=corridor_hex
    )
    critical_all = _load_critical_in_corridor(
        db, state_fips=state_fips, corridor_hex=corridor_hex
    )
    critical_by_county_all = _load_critical_by_county(db, state_fips=state_fips)

    corridor_meta = CorridorMeta(
        buffer_m=buffer_m,
        corridor_area_km2=area_km2,
        destinations_in_corridor=len(planning_all),
        critical_in_corridor=len(critical_all),
    )

    counties = _list_counties(db, state_fips=state_fips)
    county_rows: list[CountyCoverage] = []
    raw_scores: list[float] = []
    statewide_reachable_planning: set[uuid.UUID] = set()
    statewide_reachable_critical: set[uuid.UUID] = set()

    for county_fips in counties:
        try:
            planning_rows, critical_rows = _score_one_county(
                db,
                county_fips=county_fips,
                state_fips=state_fips,
                corridor_hex=corridor_hex,
                buffer_m=buffer_m,
                feed_import_id=feed_import_id,
                feed_ids=feed_ids,
            )
        except Exception:
            logger.exception("corridor scoring failed for county %s", county_fips)
            continue

        reachable_ids = {r[0] for r in planning_rows}
        statewide_reachable_planning.update(reachable_ids)
        critical_reachable_ids = {r[0] for r in critical_rows}
        statewide_reachable_critical.update(critical_reachable_ids)

        # raw_score reflects everything this county's transit reaches (statewide),
        # used only for the normalized coverage_score. The displayed counts below
        # are COUNTY-LOCAL: POIs physically inside this county and in-corridor.
        raw_score = float(sum(r[5] for r in planning_rows))
        raw_scores.append(raw_score)

        county_planning = [
            d for d in planning_all if d.get("county_fips") == county_fips
        ]
        county_planning_total = len(county_planning)
        county_reachable_ids = {
            d["id"] for d in county_planning if d["id"] in reachable_ids
        }
        county_unreachable_ids = {
            d["id"] for d in county_planning if d["id"] not in reachable_ids
        }
        reachable_count = len(county_reachable_ids)
        reachable_share = (
            reachable_count / county_planning_total
            if county_planning_total > 0
            else None
        )

        by_category: dict[str, int] = {c: 0 for c in PLANNING_CATEGORIES}
        for d in county_planning:
            if d["id"] in county_reachable_ids:
                by_category[d["type"]] = by_category.get(d["type"], 0) + 1

        reachable_destinations = _destination_pins(planning_all, county_reachable_ids)
        # Only POIs physically INSIDE this county that its transit cannot reach.
        unreachable_destinations = _destination_pins(
            planning_all, county_unreachable_ids
        )

        county_critical = [
            d for d in critical_all if d.get("county_fips") == county_fips
        ]
        county_critical_scope = [
            d for d in critical_by_county_all if d.get("county_fips") == county_fips
        ]
        critical_total = len(county_critical)
        critical_scope_total = len(county_critical_scope)
        county_critical_reachable_ids = {
            d["id"] for d in county_critical_scope if d["id"] in critical_reachable_ids
        }
        county_critical_unreachable_ids = {
            d["id"]
            for d in county_critical_scope
            if d["id"] not in critical_reachable_ids
        }
        county_critical_unreachable_in_corridor_ids = {
            d["id"] for d in county_critical if d["id"] not in critical_reachable_ids
        }
        critical_by_type: dict[str, int] = {c: 0 for c in CRITICAL_CATEGORIES}
        for d in county_critical_scope:
            if d["id"] in county_critical_reachable_ids:
                critical_by_type[d["type"]] = critical_by_type.get(d["type"], 0) + 1

        critical_score = (
            (len(county_critical_reachable_ids) / critical_scope_total) * 100.0
            if critical_scope_total > 0
            else None
        )
        critical_reachable = _destination_pins(
            critical_by_county_all,
            county_critical_reachable_ids,
            include_metadata=True,
        )
        critical_unreachable = _destination_pins(
            critical_by_county_all,
            county_critical_unreachable_ids,
            include_metadata=True,
        )
        critical_unreachable_in_corridor = _destination_pins(
            critical_all,
            county_critical_unreachable_in_corridor_ids,
            include_metadata=True,
        )

        county_rows.append(
            CountyCoverage(
                county_fips=county_fips,
                raw_score=raw_score,
                score=0.0,
                reachable_count=reachable_count,
                total_count=county_planning_total,
                reachable_share=reachable_share,
                by_category=by_category,
                reachable_destinations=reachable_destinations,
                unreachable_destinations=unreachable_destinations,
                critical_reachable_count=len(county_critical_reachable_ids),
                critical_total_count=critical_total,
                critical_scope_total_count=critical_scope_total,
                critical_score=critical_score,
                critical_by_type=critical_by_type,
                critical_reachable=critical_reachable,
                critical_unreachable=critical_unreachable,
                critical_unreachable_in_corridor=critical_unreachable_in_corridor,
            )
        )

    max_raw = max(raw_scores) if raw_scores else 0.0
    if max_raw > 0:
        for row in county_rows:
            row.score = round((row.raw_score / max_raw) * 100.0, 2)
    else:
        for row in county_rows:
            row.score = 0.0

    statewide_planning_total = len(planning_all)
    statewide_planning_reach = len(statewide_reachable_planning)
    statewide_planning_share = (
        statewide_planning_reach / statewide_planning_total
        if statewide_planning_total > 0
        else None
    )
    if statewide_planning_share is None:
        statewide_planning_score = None
    else:
        statewide_planning_score = round(statewide_planning_share * 100.0, 2)

    statewide_planning_by_category: dict[str, int] = {c: 0 for c in PLANNING_CATEGORIES}
    for did in statewide_reachable_planning:
        # statewide breakdown by category requires destination type lookup
        match = next((d for d in planning_all if d["id"] == did), None)
        if match is not None:
            statewide_planning_by_category[match["type"]] = (
                statewide_planning_by_category.get(match["type"], 0) + 1
            )
    statewide_planning_reachable = _destination_pins(
        planning_all, statewide_reachable_planning
    )
    statewide_planning_unreachable = _destination_pins(
        planning_all,
        {d["id"] for d in planning_all if d["id"] not in statewide_reachable_planning},
    )

    statewide_critical_total = len(critical_all)
    statewide_critical_scope_total = len(critical_by_county_all)
    statewide_critical_reach = len(statewide_reachable_critical)
    statewide_critical_score = (
        round((statewide_critical_reach / statewide_critical_scope_total) * 100.0, 2)
        if statewide_critical_scope_total > 0
        else None
    )
    statewide_critical_by_type: dict[str, int] = {c: 0 for c in CRITICAL_CATEGORIES}
    for d in critical_by_county_all:
        if d["id"] in statewide_reachable_critical:
            statewide_critical_by_type[d["type"]] = (
                statewide_critical_by_type.get(d["type"], 0) + 1
            )
    statewide_critical_reachable = _destination_pins(
        critical_by_county_all,
        statewide_reachable_critical,
        include_metadata=True,
    )
    statewide_critical_unreachable = _destination_pins(
        critical_by_county_all,
        {
            d["id"]
            for d in critical_by_county_all
            if d["id"] not in statewide_reachable_critical
        },
        include_metadata=True,
    )
    statewide_critical_unreachable_in_corridor = _destination_pins(
        critical_all,
        {d["id"] for d in critical_all if d["id"] not in statewide_reachable_critical},
        include_metadata=True,
    )

    return CorridorCoverageResult(
        state_fips=state_fips,
        corridor=corridor_meta,
        planning_score=statewide_planning_score,
        planning_reachable_count=statewide_planning_reach,
        planning_total_count=statewide_planning_total,
        planning_reachable_share=statewide_planning_share,
        planning_by_category=statewide_planning_by_category,
        planning_reachable=statewide_planning_reachable,
        planning_unreachable=statewide_planning_unreachable,
        critical_score=statewide_critical_score,
        critical_reachable_count=statewide_critical_reach,
        critical_total_count=statewide_critical_total,
        critical_scope_total_count=statewide_critical_scope_total,
        critical_by_type=statewide_critical_by_type,
        critical_reachable=statewide_critical_reachable,
        critical_unreachable=statewide_critical_unreachable,
        critical_unreachable_in_corridor=statewide_critical_unreachable_in_corridor,
        by_county=county_rows,
    )


def compute_critical_coverage_in_scope(
    db: Session,
    *,
    state_fips: str,
    county_fips: str | None = None,
    feed_import_id: uuid.UUID | None = None,
    feed_ids: list[uuid.UUID] | None = None,
    buffer_m: float = DEFAULT_BUFFER_M,
) -> dict[str, Any] | None:
    """Live critical coverage for a county or statewide scope.

    Returns all in-scope POIs with reachable/unreachable pin lists. Unlike the
    insight-run snapshot this always reflects the current POI tables, so the UI
    can show unreachable facilities without re-running gap analysis.
    """
    state_fips = state_fips.strip().zfill(2)
    if county_fips:
        county_fips = county_fips.strip().zfill(5)

    corridor_hex, _area_km2 = _build_corridor_geom(
        db,
        state_fips=state_fips,
        buffer_m=buffer_m,
        feed_import_id=feed_import_id,
        feed_ids=feed_ids,
    )
    if corridor_hex is None:
        return None

    critical_by_county_all = _load_critical_by_county(db, state_fips=state_fips)
    if county_fips:
        scope_pois = [
            d for d in critical_by_county_all if d.get("county_fips") == county_fips
        ]
        counties_to_score = [county_fips]
    else:
        scope_pois = critical_by_county_all
        counties_to_score = _list_counties(db, state_fips=state_fips)

    reachable_ids: set[uuid.UUID] = set()
    for cfips in counties_to_score:
        try:
            _planning_rows, critical_rows = _score_one_county(
                db,
                county_fips=cfips,
                state_fips=state_fips,
                corridor_hex=corridor_hex,
                buffer_m=buffer_m,
                feed_import_id=feed_import_id,
                feed_ids=feed_ids,
            )
        except Exception:
            logger.exception("critical coverage failed for county %s", cfips)
            continue
        reachable_ids.update(r[0] for r in critical_rows)

    scope_ids = {d["id"] for d in scope_pois}
    reachable_in_scope = {did for did in reachable_ids if did in scope_ids}
    unreachable_in_scope = scope_ids - reachable_in_scope

    by_type: dict[str, int] = {c: 0 for c in CRITICAL_CATEGORIES}
    for d in scope_pois:
        if d["id"] in reachable_in_scope:
            by_type[d["type"]] = by_type.get(d["type"], 0) + 1

    total_count = len(scope_pois)
    reachable_count = len(reachable_in_scope)
    score = (
        round((reachable_count / total_count) * 100.0, 2) if total_count > 0 else None
    )

    return {
        "state_fips": state_fips,
        "county_fips": county_fips,
        "coverage_score": score,
        "reachable_count": reachable_count,
        "total_count": total_count,
        "scope_total_count": total_count,
        "unreachable_count": max(total_count - reachable_count, 0),
        "by_type": by_type,
        "reachable": _destination_pins(
            scope_pois, reachable_in_scope, include_metadata=True
        ),
        "unreachable": _destination_pins(
            scope_pois, unreachable_in_scope, include_metadata=True
        ),
        "source": "live",
    }


def result_to_snapshot(
    result: CorridorCoverageResult,
    *,
    delta_vs_prev: float | None = None,
) -> dict[str, Any]:
    """Serialize a :class:`CorridorCoverageResult` into the JSON snapshot shape
    described in the connectivity-score plan."""

    return {
        "planning": {
            "score": result.planning_score,
            "reachable_count": result.planning_reachable_count,
            "total_count": result.planning_total_count,
            # in_corridor_count == total_count (every POI here is already inside
            # the corridor); unreachable_count is the explicit complement so the
            # UI can show "{reachable} / {in_corridor}" even when reachable == 0.
            "in_corridor_count": result.planning_total_count,
            "unreachable_count": max(
                result.planning_total_count - result.planning_reachable_count, 0
            ),
            "reachable_share": result.planning_reachable_share,
            "by_category": dict(result.planning_by_category),
            "reachable_destinations": result.planning_reachable,
            "unreachable_destinations": result.planning_unreachable,
            "by_county": [
                {
                    "county_fips": c.county_fips,
                    "score": c.score,
                    "raw_score": c.raw_score,
                    "reachable_count": c.reachable_count,
                    "total_count": c.total_count,
                    "in_corridor_count": c.total_count,
                    "unreachable_count": max(c.total_count - c.reachable_count, 0),
                    "reachable_share": c.reachable_share,
                    "by_category": c.by_category,
                    "reachable_destinations": c.reachable_destinations,
                    "unreachable_destinations": c.unreachable_destinations,
                }
                for c in result.by_county
            ],
            "delta_vs_prev": delta_vs_prev,
        },
        "critical_infrastructure": {
            "coverage_score": result.critical_score,
            "reachable_count": result.critical_reachable_count,
            "total_count": result.critical_scope_total_count,
            "scope_total_count": result.critical_scope_total_count,
            "in_corridor_count": result.critical_total_count,
            "unreachable_count": max(
                result.critical_scope_total_count - result.critical_reachable_count, 0
            ),
            "unreachable_in_corridor_count": max(
                result.critical_total_count - result.critical_reachable_count, 0
            ),
            "by_type": dict(result.critical_by_type),
            "reachable": result.critical_reachable,
            "unreachable": result.critical_unreachable,
            "unreachable_in_corridor": result.critical_unreachable_in_corridor,
            "by_county": [
                {
                    "county_fips": c.county_fips,
                    "coverage_score": c.critical_score,
                    "reachable_count": c.critical_reachable_count,
                    "total_count": c.critical_scope_total_count,
                    "scope_total_count": c.critical_scope_total_count,
                    "in_corridor_count": c.critical_total_count,
                    "unreachable_count": max(
                        c.critical_scope_total_count - c.critical_reachable_count, 0
                    ),
                    "unreachable_in_corridor_count": max(
                        c.critical_total_count - c.critical_reachable_count, 0
                    ),
                    "by_type": c.critical_by_type,
                    "reachable": c.critical_reachable,
                    "unreachable": c.critical_unreachable,
                    "unreachable_in_corridor": c.critical_unreachable_in_corridor,
                }
                for c in result.by_county
            ],
        },
        "corridor_meta": {
            "buffer_m": result.corridor.buffer_m,
            "corridor_area_km2": result.corridor.corridor_area_km2,
            "destinations_in_corridor": result.corridor.destinations_in_corridor,
            "critical_in_corridor": result.corridor.critical_in_corridor,
        },
    }
