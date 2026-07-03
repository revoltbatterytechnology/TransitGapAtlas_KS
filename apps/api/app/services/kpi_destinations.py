"""Load KPI destination points from ingested PostGIS tables.

The destinations ingest job writes planning points (cities, universities,
government) to ``destinations`` and hospitals to ``critical_infrastructure``.
The KPI engine consumes those rows instead of live Overpass when data exists.
"""

from __future__ import annotations

import json
import logging
from typing import Any

from sqlalchemy import text
from sqlalchemy.orm import Session

from app.services.osm_destinations import (
    CATEGORIES,
    Destination,
    DestinationFetchResult,
    fetch_destinations,
)

logger = logging.getLogger(__name__)

TYPE_TO_CATEGORY = {
    "city": "regional_city",
    "university": "university",
    "government": "government",
}


def _parse_population(metadata: Any) -> int | None:
    if metadata is None:
        return None
    if isinstance(metadata, str):
        try:
            metadata = json.loads(metadata)
        except json.JSONDecodeError:
            return None
    if not isinstance(metadata, dict):
        return None
    pop_raw = metadata.get("population")
    if pop_raw is None:
        return None
    try:
        return int(str(pop_raw).split(".")[0].replace(",", "").strip())
    except ValueError:
        return None


def load_destinations_from_db(
    db: Session,
    *,
    state_fips: str,
    bbox: tuple[float, float, float, float],
    population_min: int,
) -> DestinationFetchResult:
    """Read ingested destinations inside ``bbox`` and map them to KPI categories."""

    state_fips = state_fips.strip().zfill(2)
    minx, miny, maxx, maxy = bbox

    planning_rows = db.execute(
        text(
            """
            SELECT type, name, lat, lon, source, external_id, metadata_json
              FROM destinations
             WHERE state_fips = :state_fips
               AND lon BETWEEN :minx AND :maxx
               AND lat BETWEEN :miny AND :maxy
            """
        ),
        {
            "state_fips": state_fips,
            "minx": minx,
            "maxx": maxx,
            "miny": miny,
            "maxy": maxy,
        },
    ).mappings().all()

    hospital_rows = db.execute(
        text(
            """
            SELECT type, name, lat, lon, source, external_id, metadata_json
              FROM critical_infrastructure
             WHERE state_fips = :state_fips
               AND type = 'hospital'
               AND lon BETWEEN :minx AND :maxx
               AND lat BETWEEN :miny AND :maxy
            """
        ),
        {
            "state_fips": state_fips,
            "minx": minx,
            "maxx": maxx,
            "miny": miny,
            "maxy": maxy,
        },
    ).mappings().all()

    items: list[Destination] = []
    for row in planning_rows:
        category = TYPE_TO_CATEGORY.get(str(row["type"]))
        if category is None:
            continue
        population = _parse_population(row.get("metadata_json"))
        if category == "regional_city" and population is not None and population < population_min:
            continue
        source = str(row.get("source") or "db")
        external_id = str(row.get("external_id") or row.get("name") or "unknown")
        items.append(
            Destination(
                category=category,
                osm_id=f"{source}:{external_id}",
                name=row.get("name"),
                lon=float(row["lon"]),
                lat=float(row["lat"]),
                population=population,
                tags={"source": source, "type": str(row["type"])},
            )
        )

    for row in hospital_rows:
        source = str(row.get("source") or "db")
        external_id = str(row.get("external_id") or row.get("name") or "unknown")
        items.append(
            Destination(
                category="hospital",
                osm_id=f"{source}:{external_id}",
                name=row.get("name"),
                lon=float(row["lon"]),
                lat=float(row["lat"]),
                population=None,
                tags={"source": source, "type": "hospital"},
            )
        )

    counts = {c: sum(1 for item in items if item.category == c) for c in CATEGORIES}
    return DestinationFetchResult(
        bbox=bbox,
        population_min=population_min,
        counts=counts,
        items=items,
        from_cache=False,
        endpoint="postgis:destinations+critical_infrastructure",
    )


def resolve_kpi_destinations(
    db: Session,
    *,
    state_fips: str,
    bbox: tuple[float, float, float, float],
    population_min: int,
    use_osm_fallback: bool = True,
) -> DestinationFetchResult:
    """Prefer ingested rows; optionally backfill empty categories from Overpass."""

    db_result = load_destinations_from_db(
        db,
        state_fips=state_fips,
        bbox=bbox,
        population_min=population_min,
    )
    if not use_osm_fallback:
        return db_result

    if sum(db_result.counts.values()) == 0:
        logger.info("no ingested destinations for state_fips=%s; falling back to Overpass", state_fips)
        return fetch_destinations(bbox, population_min=population_min)

    missing = [c for c in CATEGORIES if db_result.counts.get(c, 0) == 0]
    if not missing:
        return db_result

    osm_result = fetch_destinations(bbox, population_min=population_min)
    if not osm_result.items:
        db_result.error = osm_result.error
        return db_result

    merged = list(db_result.items)
    seen = {(item.category, round(item.lon, 5), round(item.lat, 5)) for item in merged}
    for item in osm_result.items:
        if item.category not in missing:
            continue
        key = (item.category, round(item.lon, 5), round(item.lat, 5))
        if key in seen:
            continue
        merged.append(item)
        seen.add(key)

    counts = {c: sum(1 for item in merged if item.category == c) for c in CATEGORIES}
    return DestinationFetchResult(
        bbox=bbox,
        population_min=population_min,
        counts=counts,
        items=merged,
        from_cache=osm_result.from_cache,
        error=osm_result.error,
        endpoint=f"{db_result.endpoint}+osm_fallback",
    )
