"""Synthesize ``shapes.txt`` polylines via OSRM when GTFS imports lack them.

Algorithm
---------
1. For each ``(route_id, direction_id)`` choose the trip with the most stops
   as a representative pattern.
2. Order the trip's stops by ``stop_sequence`` and resolve each stop's
   lon/lat from PostGIS.
3. Concatenate consecutive stop-pairs through OSRM (see
   :mod:`routing_backend`) to produce a snapped LineString.
4. Insert one row per pattern into ``shapes`` with id ``synth_{route}_{dir}``
   and update ``trips.shape_id`` for trips that did not have one.

Cache
-----
Stop-pair coordinates are stable for a deployment, so we keep an in-process
dict cache during a single import (across patterns of the same agency feed)
to avoid duplicate OSRM calls on shared road segments.
"""

from __future__ import annotations

import logging
import uuid
from collections import defaultdict
from dataclasses import dataclass, field
from typing import Callable

from geoalchemy2.elements import WKTElement
from shapely.geometry import LineString
from sqlalchemy import select, text, update
from sqlalchemy.orm import Session

from app.config import Settings, get_settings
from app.db import SessionLocal, models
from app.services.routing_backend import (
    Coord,
    RoutingBackend,
    RoutingError,
    get_routing_backend,
)

logger = logging.getLogger(__name__)


@dataclass
class ShapeSynthesisStats:
    feed_import_id: uuid.UUID
    patterns_considered: int = 0
    shapes_inserted: int = 0
    trips_updated: int = 0
    pair_cache_hits: int = 0
    pair_cache_misses: int = 0
    pair_failures: int = 0
    backend: str = ""
    errors: list[str] = field(default_factory=list)


def feed_import_has_shapes(db: Session, feed_import_id: uuid.UUID) -> bool:
    count = db.scalar(
        select(text("count(*)")).select_from(models.Shape).where(
            models.Shape.feed_import_id == feed_import_id
        )
    )
    return bool(count and int(count) > 0)


def _representative_trip_ids(
    db: Session, feed_id: uuid.UUID, feed_import_id: uuid.UUID
) -> list[tuple[str, int | None, str]]:
    """Return ``[(route_id, direction_id, trip_id)]`` — one most-populous trip per pattern."""
    rows = db.execute(
        text(
            """
            WITH stop_counts AS (
              SELECT t.trip_id, t.route_id, t.direction_id, COUNT(st.pk) AS n
              FROM trips t
              JOIN stop_times st
                ON st.feed_id = t.feed_id
               AND st.feed_import_id = t.feed_import_id
               AND st.trip_id = t.trip_id
              WHERE t.feed_id = :feed_id
                AND t.feed_import_id = :import_id
              GROUP BY t.trip_id, t.route_id, t.direction_id
            ),
            ranked AS (
              SELECT *, ROW_NUMBER() OVER (
                PARTITION BY route_id, COALESCE(direction_id, -1)
                ORDER BY n DESC, trip_id
              ) AS rk
              FROM stop_counts
            )
            SELECT route_id, direction_id, trip_id
            FROM ranked
            WHERE rk = 1
            ORDER BY route_id, direction_id NULLS FIRST
            """
        ),
        {"feed_id": feed_id, "import_id": feed_import_id},
    ).all()
    return [(r.route_id, r.direction_id, r.trip_id) for r in rows]


def _stop_sequence_coords(
    db: Session,
    *,
    feed_id: uuid.UUID,
    feed_import_id: uuid.UUID,
    trip_id: str,
) -> list[Coord]:
    rows = db.execute(
        text(
            """
            SELECT ST_X(s.geom) AS lon, ST_Y(s.geom) AS lat
              FROM stop_times st
              JOIN stops s
                ON s.feed_id = st.feed_id
               AND s.feed_import_id = st.feed_import_id
               AND s.stop_id = st.stop_id
             WHERE st.feed_id = :feed_id
               AND st.feed_import_id = :import_id
               AND st.trip_id = :trip_id
               AND s.geom IS NOT NULL
             ORDER BY st.stop_sequence
            """
        ),
        {"feed_id": feed_id, "import_id": feed_import_id, "trip_id": trip_id},
    ).all()
    return [(float(r.lon), float(r.lat)) for r in rows]


def _synth_shape_id(route_id: str, direction_id: int | None) -> str:
    suffix = "" if direction_id is None else f"_{direction_id}"
    return f"synth_{route_id}{suffix}"


def synthesize_shapes_for_import(
    *,
    feed_id: uuid.UUID,
    feed_import_id: uuid.UUID,
    settings: Settings | None = None,
    backend: RoutingBackend | None = None,
    progress: Callable[[str, str], None] | None = None,
    max_patterns: int | None = None,
) -> ShapeSynthesisStats:
    settings = settings or get_settings()
    if not settings.shape_synthesis_enabled:
        return ShapeSynthesisStats(feed_import_id=feed_import_id)

    backend = backend or get_routing_backend(settings)
    stats = ShapeSynthesisStats(feed_import_id=feed_import_id, backend=backend.name)

    session = SessionLocal()
    pair_cache: dict[tuple[Coord, Coord], list[Coord]] = {}
    try:
        if feed_import_has_shapes(session, feed_import_id):
            return stats
        patterns = _representative_trip_ids(session, feed_id, feed_import_id)
        if max_patterns:
            patterns = patterns[:max_patterns]

        for route_id, direction_id, trip_id in patterns:
            stats.patterns_considered += 1
            coords = _stop_sequence_coords(
                session,
                feed_id=feed_id,
                feed_import_id=feed_import_id,
                trip_id=trip_id,
            )
            if len(coords) < 2:
                continue
            if progress is not None:
                progress(
                    "route",
                    f"synth route={route_id} dir={direction_id} stops={len(coords)}",
                )
            try:
                full_coords = _route_through_pairs(coords, backend, pair_cache, stats)
            except RoutingError as exc:
                stats.pair_failures += 1
                stats.errors.append(f"{route_id}/{direction_id}: {exc}")
                continue
            if len(full_coords) < 2:
                continue
            line = LineString(full_coords)
            shape_id = _synth_shape_id(route_id, direction_id)
            session.execute(
                text(
                    """
                    INSERT INTO shapes (pk, feed_id, feed_import_id, shape_id, geom)
                    VALUES (:pk, :feed_id, :import_id, :shape_id,
                            ST_GeomFromText(:wkt, 4326))
                    ON CONFLICT (feed_id, feed_import_id, shape_id)
                    DO UPDATE SET geom = EXCLUDED.geom
                    """
                ),
                {
                    "pk": uuid.uuid4(),
                    "feed_id": feed_id,
                    "import_id": feed_import_id,
                    "shape_id": shape_id,
                    "wkt": line.wkt,
                },
            )
            stats.shapes_inserted += 1

            trip_update = session.execute(
                update(models.Trip)
                .where(
                    models.Trip.feed_id == feed_id,
                    models.Trip.feed_import_id == feed_import_id,
                    models.Trip.route_id == route_id,
                    (
                        models.Trip.direction_id == direction_id
                        if direction_id is not None
                        else models.Trip.direction_id.is_(None)
                    ),
                    (models.Trip.shape_id.is_(None) | (models.Trip.shape_id == "")),
                )
                .values(shape_id=shape_id)
            )
            stats.trips_updated += trip_update.rowcount or 0
            session.commit()

        fi = session.get(models.FeedImport, feed_import_id)
        if fi is not None:
            meta = dict(fi.metadata_json or {})
            meta["generated_shapes"] = {
                "backend": stats.backend,
                "patterns_considered": stats.patterns_considered,
                "shapes_inserted": stats.shapes_inserted,
                "trips_updated": stats.trips_updated,
                "pair_failures": stats.pair_failures,
            }
            fi.metadata_json = meta
            session.commit()
    finally:
        session.close()

    return stats


def _route_through_pairs(
    coords: list[Coord],
    backend: RoutingBackend,
    pair_cache: dict[tuple[Coord, Coord], list[Coord]],
    stats: ShapeSynthesisStats,
) -> list[Coord]:
    """Concatenate OSRM legs across consecutive stop pairs into a single polyline."""
    out: list[Coord] = []
    for i in range(len(coords) - 1):
        a, b = coords[i], coords[i + 1]
        key = (a, b)
        leg = pair_cache.get(key)
        if leg is None:
            try:
                line = backend.route([a, b])
            except RoutingError:
                leg = [a, b]
                stats.pair_failures += 1
            else:
                leg = list(line.coords)
            pair_cache[key] = leg
            stats.pair_cache_misses += 1
        else:
            stats.pair_cache_hits += 1
        if not out:
            out.extend(leg)
        else:
            # Avoid duplicating the shared endpoint between consecutive legs.
            out.extend(leg[1:])
    return out
