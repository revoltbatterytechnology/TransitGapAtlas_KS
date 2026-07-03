from __future__ import annotations

import uuid

from sqlalchemy import text
from sqlalchemy.orm import Session

ROUTE_SHAPE_LENGTHS_CTE = """
route_shape_lengths AS (
    SELECT
        r.feed_id,
        r.feed_import_id,
        r.route_id,
        s.shape_id,
        ST_Length(s.geom::geography) / 1000.0 AS shape_length_km
    FROM routes r
    JOIN trips t
      ON t.feed_id = r.feed_id
     AND t.feed_import_id = r.feed_import_id
     AND t.route_id = r.route_id
    JOIN shapes s
      ON s.feed_id = t.feed_id
     AND s.feed_import_id = t.feed_import_id
     AND s.shape_id = t.shape_id
    WHERE s.geom IS NOT NULL
      AND r.feed_id = CAST(:agency_feed_scope AS uuid)
      AND r.feed_import_id = CAST(:feed_import_scope AS uuid)
    GROUP BY r.feed_id, r.feed_import_id, r.route_id, s.shape_id, s.geom
)
"""

ROUTE_DISTANCE_CTE = """
route_distance AS (
    SELECT
        feed_id,
        feed_import_id,
        route_id,
        COALESCE(MAX(shape_length_km), 0) AS distance_km
    FROM route_shape_lengths
    GROUP BY feed_id, feed_import_id, route_id
)
"""


def fetch_route_distances_km(
    db: Session,
    *,
    feed_id: uuid.UUID,
    feed_import_id: uuid.UUID,
) -> dict[tuple[uuid.UUID, str], float]:
    rows = db.execute(
        text(
            "WITH "
            + ROUTE_SHAPE_LENGTHS_CTE
            + ","
            + ROUTE_DISTANCE_CTE
            + """
            SELECT feed_id, route_id, distance_km FROM route_distance
            """
        ),
        {
            "agency_feed_scope": str(feed_id),
            "feed_import_scope": str(feed_import_id),
        },
    ).mappings()
    return {
        (row["feed_id"], str(row["route_id"])): float(row["distance_km"] or 0.0)
        for row in rows
    }
