from __future__ import annotations

import math
import uuid
from typing import Any

from sqlalchemy import text
from sqlalchemy.orm import Session

from app.services.route_distances import (
    ROUTE_DISTANCE_CTE,
    ROUTE_SHAPE_LENGTHS_CTE,
)


def fetch_route_operations_metrics_bulk(
    db: Session,
    *,
    feed_id: uuid.UUID,
    feed_import_id: uuid.UUID,
) -> dict[tuple[uuid.UUID, str], dict[str, float | None]]:
    rows = db.execute(
        text(
            "WITH "
            + ROUTE_SHAPE_LENGTHS_CTE
            + ","
            + ROUTE_DISTANCE_CTE
            + """,
            route_trips AS (
                SELECT
                    r.feed_id,
                    r.feed_import_id,
                    r.route_id,
                    COUNT(DISTINCT t.trip_id)::numeric AS trip_count
                FROM routes r
                JOIN trips t
                  ON t.feed_id = r.feed_id
                 AND t.feed_import_id = r.feed_import_id
                 AND t.route_id = r.route_id
                WHERE r.feed_id = CAST(:agency_feed_scope AS uuid)
                  AND r.feed_import_id = CAST(:feed_import_scope AS uuid)
                GROUP BY r.feed_id, r.feed_import_id, r.route_id
            ),
            lengths AS (
                SELECT
                    rt.feed_id,
                    rt.feed_import_id,
                    rt.route_id,
                    COALESCE(rd.distance_km, 0) AS distance_km,
                    rt.trip_count
                FROM route_trips rt
                LEFT JOIN route_distance rd
                  ON rd.feed_id = rt.feed_id
                 AND rd.feed_import_id = rt.feed_import_id
                 AND rd.route_id = rt.route_id
            ),
            trip_stats AS (
                SELECT
                    t.feed_id,
                    t.feed_import_id,
                    t.route_id,
                    COUNT(*)::numeric AS stops_on_trip,
                    MAX(COALESCE(st.departure_seconds, st.arrival_seconds))
                    - MIN(COALESCE(st.arrival_seconds, st.departure_seconds)) AS span_sec
                FROM trips t
                JOIN stop_times st
                  ON st.feed_id = t.feed_id
                 AND st.feed_import_id = t.feed_import_id
                 AND st.trip_id = t.trip_id
                WHERE t.feed_id = CAST(:agency_feed_scope AS uuid)
                  AND t.feed_import_id = CAST(:feed_import_scope AS uuid)
                GROUP BY t.feed_id, t.feed_import_id, t.route_id, t.trip_id
            ),
            route_trip_roll AS (
                SELECT
                    feed_id,
                    feed_import_id,
                    route_id,
                    AVG(stops_on_trip) FILTER (WHERE stops_on_trip > 0) AS avg_stops_per_trip,
                    percentile_cont(0.5) WITHIN GROUP (ORDER BY span_sec) AS median_trip_span_sec
                FROM trip_stats
                WHERE span_sec IS NOT NULL AND span_sec > 120
                GROUP BY feed_id, feed_import_id, route_id
            )
            SELECT
                l.feed_id,
                l.route_id,
                l.distance_km,
                l.trip_count,
                rtr.avg_stops_per_trip,
                rtr.median_trip_span_sec
            FROM lengths l
            LEFT JOIN route_trip_roll rtr
              ON rtr.feed_id = l.feed_id
             AND rtr.feed_import_id = l.feed_import_id
             AND rtr.route_id = l.route_id
            """
        ),
        {
            "agency_feed_scope": str(feed_id),
            "feed_import_scope": str(feed_import_id),
        },
    ).mappings()

    out: dict[tuple[uuid.UUID, str], dict[str, float | None]] = {}
    for row in rows:
        aid = row["feed_id"]
        rid = str(row["route_id"])
        dkm = float(row["distance_km"] or 0.0)
        avg_stops = row["avg_stops_per_trip"]
        span_s = row["median_trip_span_sec"]
        avg_stops_f = float(avg_stops) if avg_stops is not None else None
        span_f = float(span_s) if span_s is not None else None

        stops_per_km: float | None = None
        if dkm > 0 and avg_stops_f is not None and avg_stops_f > 0:
            stops_per_km = avg_stops_f / dkm

        avg_schedule_speed_kmh: float | None = None
        if dkm > 0 and span_f is not None and span_f > 60:
            hrs = span_f / 3600.0
            if hrs > 0:
                avg_schedule_speed_kmh = dkm / hrs

        out[(aid, rid)] = {
            "distance_km": dkm,
            "stops_per_km": stops_per_km,
            "avg_schedule_speed_kmh": avg_schedule_speed_kmh,
        }
    return out


DEFAULT_DWELL_SEC = 25.0


def route_energy_operation_multipliers(
    *,
    stops_per_km: float | None,
    avg_speed_kmh: float | None,
    default_dwell_sec: float = DEFAULT_DWELL_SEC,
) -> tuple[float, float, dict[str, Any]]:
    """Return ``(diesel_mult, bev_mult, diagnostics)``.

    FASTSim baseline is scaled by GTFS route length first; multipliers approximate
    stop-and-go, schedule speed vs a reference urban coach profile, and light idle dwell.
    BEV multiplier uses a weaker stop-and-go penalty to reflect regeneration (heuristic).

    Bounds keep results interpretable versus unadjusted FASTSim scales.
    """
    spk = float(stops_per_km or 0.0)
    if not math.isfinite(spk):
        spk = 0.0
    spk = max(0.0, spk)

    stop_stress = min(spk / 10.0, 1.0)
    diesel_stop = 1.0 + 0.22 * stop_stress
    bev_stop = 1.0 + 0.12 * stop_stress

    spd_mult_d = 1.0
    spd_mult_b = 1.0
    v = avg_speed_kmh
    if v is not None and math.isfinite(v) and v > 4:
        vc = min(max(float(v), 9.0), 140.0)
        ref = 44.0
        factor = math.sqrt(ref / vc)
        factor = max(0.86, min(1.26, factor))
        spd_mult_d = factor
        spd_mult_b = 0.92 + 0.08 * factor

    dwell_h_per_km = (default_dwell_sec * spk) / 3600.0
    idle_boost = min(0.08, dwell_h_per_km * 0.05)

    diesel_mult = diesel_stop * spd_mult_d * (1.0 + idle_boost)
    bev_mult = bev_stop * spd_mult_b * (1.0 + idle_boost * 0.9)

    diesel_mult = float(max(0.75, min(1.62, diesel_mult)))
    bev_mult = float(max(0.75, min(1.52, bev_mult)))

    diag: dict[str, Any] = {
        "stops_per_km": spk,
        "avg_schedule_speed_kmh": avg_speed_kmh,
        "default_dwell_sec_per_stop": default_dwell_sec,
        "diesel_multiplier": diesel_mult,
        "bev_multiplier": bev_mult,
    }
    return diesel_mult, bev_mult, diag
