"""GTFS anomaly detection for the AI Insights track.

Each rule emits 0..N ``DataAnomaly`` rows for a single feed_import. The runner
clears prior rows for the same (feed_import_id, rule) before inserting new
findings so rescans converge to the latest state.

Registered rules:

* ``schedule_gap``           - calendar-day service with no stop_times that day
* ``shape_discontinuity``    - shape segments exceeding configurable jump
* ``orphan_shape``           - shape rows not referenced by any trip
* ``duplicate_stop_sequence``- repeated (trip_id, stop_sequence)
* ``dwell_outlier``          - stop_times dwell deviates beyond N MAD per route
* ``route_no_trips``         - routes with zero trips in the feed

Nothing in this module is imported by gap_analysis.py.
"""

from __future__ import annotations

import logging
import statistics
import uuid
from dataclasses import dataclass
from typing import Any, Callable

from sqlalchemy import text
from sqlalchemy.orm import Session

from app.db import models
from app.schemas.analyses import InsightConfig

logger = logging.getLogger(__name__)

DEFAULT_CONFIG = InsightConfig()


@dataclass
class _AnomalyRow:
    entity_type: str
    entity_id: str | None
    rule: str
    score: float | None
    severity: str
    details: dict[str, Any]


def _resolve_feed_import(
    db: Session,
    *,
    feed_import_id: uuid.UUID | None,
    feed_id: uuid.UUID | None,
) -> uuid.UUID | None:
    if feed_import_id is not None:
        return feed_import_id
    if feed_id is None:
        return None
    row = db.execute(
        text(
            """
            SELECT id
            FROM feed_imports
            WHERE feed_id = :fid
            ORDER BY COALESCE(imported_at, created_at) DESC
            LIMIT 1
            """
        ),
        {"fid": feed_id},
    ).one_or_none()
    return row[0] if row else None


def _rule_schedule_gap(db: Session, feed_import_id: uuid.UUID, _: InsightConfig) -> list[_AnomalyRow]:
    rows = db.execute(
        text(
            """
            SELECT c.service_id,
                   COUNT(DISTINCT t.trip_id) AS trip_count,
                   COUNT(DISTINCT st.trip_id) AS scheduled_trip_count
            FROM calendar c
            LEFT JOIN trips t
              ON t.feed_import_id = c.feed_import_id
             AND t.service_id = c.service_id
            LEFT JOIN stop_times st
              ON st.feed_import_id = t.feed_import_id
             AND st.trip_id = t.trip_id
            WHERE c.feed_import_id = :iid
              AND (c.monday OR c.tuesday OR c.wednesday OR c.thursday OR c.friday OR c.saturday OR c.sunday)
            GROUP BY c.service_id
            HAVING COUNT(DISTINCT t.trip_id) > 0
               AND COUNT(DISTINCT st.trip_id) = 0
            """
        ),
        {"iid": feed_import_id},
    ).mappings().all()
    return [
        _AnomalyRow(
            entity_type="service_id",
            entity_id=str(r["service_id"]),
            rule="schedule_gap",
            score=float(r["trip_count"] or 0),
            severity="warn",
            details={
                "trip_count": int(r["trip_count"] or 0),
                "scheduled_trip_count": int(r["scheduled_trip_count"] or 0),
            },
        )
        for r in rows
    ]


def _rule_shape_discontinuity(
    db: Session, feed_import_id: uuid.UUID, config: InsightConfig
) -> list[_AnomalyRow]:
    rows = db.execute(
        text(
            """
            WITH segs AS (
                SELECT s.shape_id,
                       ST_NPoints(s.geom) AS npts,
                       ST_Length(s.geom::geography) AS length_m
                FROM shapes s
                WHERE s.feed_import_id = :iid
                  AND s.geom IS NOT NULL
            ),
            jumps AS (
                SELECT s.shape_id,
                       MAX(
                           ST_Distance(
                               ST_PointN(s.geom, gs)::geography,
                               ST_PointN(s.geom, gs + 1)::geography
                           )
                       ) AS max_segment_m
                FROM shapes s
                CROSS JOIN LATERAL generate_series(1, ST_NPoints(s.geom) - 1) AS gs
                WHERE s.feed_import_id = :iid
                  AND s.geom IS NOT NULL
                  AND ST_NPoints(s.geom) >= 2
                GROUP BY s.shape_id
            )
            SELECT j.shape_id, j.max_segment_m, segs.npts, segs.length_m
            FROM jumps j
            JOIN segs ON segs.shape_id = j.shape_id
            WHERE j.max_segment_m IS NOT NULL
              AND j.max_segment_m > :threshold
            """
        ),
        {"iid": feed_import_id, "threshold": config.anomaly_shape_jump_m},
    ).mappings().all()
    return [
        _AnomalyRow(
            entity_type="shape_id",
            entity_id=str(r["shape_id"]),
            rule="shape_discontinuity",
            score=float(r["max_segment_m"] or 0),
            severity="warn" if (r["max_segment_m"] or 0) < 2 * config.anomaly_shape_jump_m else "error",
            details={
                "max_segment_m": float(r["max_segment_m"] or 0),
                "n_points": int(r["npts"] or 0),
                "length_m": float(r["length_m"] or 0),
                "threshold_m": config.anomaly_shape_jump_m,
            },
        )
        for r in rows
    ]


def _rule_orphan_shape(db: Session, feed_import_id: uuid.UUID, _: InsightConfig) -> list[_AnomalyRow]:
    rows = db.execute(
        text(
            """
            SELECT s.shape_id
            FROM shapes s
            WHERE s.feed_import_id = :iid
              AND NOT EXISTS (
                  SELECT 1 FROM trips t
                  WHERE t.feed_import_id = s.feed_import_id
                    AND t.shape_id = s.shape_id
              )
            """
        ),
        {"iid": feed_import_id},
    ).mappings().all()
    return [
        _AnomalyRow(
            entity_type="shape_id",
            entity_id=str(r["shape_id"]),
            rule="orphan_shape",
            score=None,
            severity="info",
            details={},
        )
        for r in rows
    ]


def _rule_duplicate_stop_sequence(
    db: Session, feed_import_id: uuid.UUID, _: InsightConfig
) -> list[_AnomalyRow]:
    rows = db.execute(
        text(
            """
            SELECT trip_id, stop_sequence, COUNT(*) AS hits
            FROM stop_times
            WHERE feed_import_id = :iid
            GROUP BY trip_id, stop_sequence
            HAVING COUNT(*) > 1
            """
        ),
        {"iid": feed_import_id},
    ).mappings().all()
    return [
        _AnomalyRow(
            entity_type="trip_id",
            entity_id=str(r["trip_id"]),
            rule="duplicate_stop_sequence",
            score=float(r["hits"]),
            severity="error",
            details={
                "stop_sequence": int(r["stop_sequence"]),
                "occurrences": int(r["hits"]),
            },
        )
        for r in rows
    ]


def _mad(values: list[float]) -> float:
    if not values:
        return 0.0
    med = statistics.median(values)
    deviations = [abs(v - med) for v in values]
    return statistics.median(deviations) or 0.0


def _rule_dwell_outlier(
    db: Session, feed_import_id: uuid.UUID, config: InsightConfig
) -> list[_AnomalyRow]:
    rows = db.execute(
        text(
            """
            SELECT st.trip_id,
                   st.stop_id,
                   st.stop_sequence,
                   t.route_id,
                   (st.departure_seconds - st.arrival_seconds) AS dwell_seconds
            FROM stop_times st
            JOIN trips t
              ON t.feed_import_id = st.feed_import_id
             AND t.trip_id = st.trip_id
            WHERE st.feed_import_id = :iid
              AND st.arrival_seconds IS NOT NULL
              AND st.departure_seconds IS NOT NULL
              AND (st.departure_seconds - st.arrival_seconds) >= 0
            """
        ),
        {"iid": feed_import_id},
    ).mappings().all()

    by_route: dict[str, list[dict[str, Any]]] = {}
    for r in rows:
        by_route.setdefault(str(r["route_id"]), []).append(dict(r))

    out: list[_AnomalyRow] = []
    for route_id, route_rows in by_route.items():
        if len(route_rows) < 10:
            continue
        dwells = [float(r["dwell_seconds"]) for r in route_rows]
        median = statistics.median(dwells)
        mad = _mad(dwells)
        if mad <= 0:
            continue
        threshold = config.anomaly_dwell_mad_threshold
        for r in route_rows:
            dwell = float(r["dwell_seconds"])
            score = abs(dwell - median) / mad
            if score < threshold:
                continue
            out.append(
                _AnomalyRow(
                    entity_type="stop_time",
                    entity_id=f"{r['trip_id']}:{r['stop_sequence']}",
                    rule="dwell_outlier",
                    score=score,
                    severity="warn" if score < (threshold * 2) else "error",
                    details={
                        "route_id": route_id,
                        "stop_id": str(r["stop_id"]),
                        "trip_id": str(r["trip_id"]),
                        "dwell_seconds": dwell,
                        "route_median_dwell_seconds": median,
                        "mad_seconds": mad,
                        "threshold_mad_units": threshold,
                    },
                )
            )
    return out


def _rule_invalid_shape_geometry(
    db: Session, feed_import_id: uuid.UUID, _: InsightConfig
) -> list[_AnomalyRow]:
    """Flag shapes whose geometry self-intersects or has zero length."""
    rows = db.execute(
        text(
            """
            SELECT shape_id,
                   NOT ST_IsValid(geom) AS invalid,
                   COALESCE(ST_Length(geom::geography), 0) AS length_m
              FROM shapes
             WHERE feed_import_id = :iid
               AND geom IS NOT NULL
               AND (NOT ST_IsValid(geom) OR ST_Length(geom::geography) < 1.0)
            """
        ),
        {"iid": feed_import_id},
    ).mappings().all()
    return [
        _AnomalyRow(
            entity_type="shape_id",
            entity_id=str(r["shape_id"]),
            rule="invalid_shape_geometry",
            score=None,
            severity="error",
            details={
                "invalid": bool(r["invalid"]),
                "length_m": float(r["length_m"] or 0.0),
            },
        )
        for r in rows
    ]


def _rule_stop_without_trips(
    db: Session, feed_import_id: uuid.UUID, _: InsightConfig
) -> list[_AnomalyRow]:
    """Stops that no trip references — usually a leftover from edits."""
    rows = db.execute(
        text(
            """
            SELECT s.stop_id, s.name
              FROM stops s
             WHERE s.feed_import_id = :iid
               AND NOT EXISTS (
                   SELECT 1 FROM stop_times st
                    WHERE st.feed_import_id = s.feed_import_id
                      AND st.stop_id = s.stop_id
               )
            """
        ),
        {"iid": feed_import_id},
    ).mappings().all()
    return [
        _AnomalyRow(
            entity_type="stop_id",
            entity_id=str(r["stop_id"]),
            rule="stop_without_trips",
            score=None,
            severity="warn",
            details={"stop_name": r["name"]},
        )
        for r in rows
    ]


def _rule_route_no_trips(db: Session, feed_import_id: uuid.UUID, _: InsightConfig) -> list[_AnomalyRow]:
    rows = db.execute(
        text(
            """
            SELECT r.route_id
            FROM routes r
            WHERE r.feed_import_id = :iid
              AND NOT EXISTS (
                  SELECT 1 FROM trips t
                  WHERE t.feed_import_id = r.feed_import_id
                    AND t.route_id = r.route_id
              )
            """
        ),
        {"iid": feed_import_id},
    ).mappings().all()
    return [
        _AnomalyRow(
            entity_type="route_id",
            entity_id=str(r["route_id"]),
            rule="route_no_trips",
            score=None,
            severity="warn",
            details={},
        )
        for r in rows
    ]


RuleFn = Callable[[Session, uuid.UUID, InsightConfig], list[_AnomalyRow]]


RULES: dict[str, RuleFn] = {
    "schedule_gap": _rule_schedule_gap,
    "shape_discontinuity": _rule_shape_discontinuity,
    "orphan_shape": _rule_orphan_shape,
    "duplicate_stop_sequence": _rule_duplicate_stop_sequence,
    "dwell_outlier": _rule_dwell_outlier,
    "route_no_trips": _rule_route_no_trips,
    "invalid_shape_geometry": _rule_invalid_shape_geometry,
    "stop_without_trips": _rule_stop_without_trips,
}


def list_rule_ids() -> list[str]:
    return list(RULES.keys())


def run_anomaly_scan(
    db: Session,
    *,
    feed_import_id: uuid.UUID | None,
    feed_id: uuid.UUID | None,
    rules: list[str] | None,
    config: InsightConfig | None = None,
) -> tuple[uuid.UUID | None, dict[str, int], list[str]]:
    """Run selected rules against the resolved feed_import.

    Returns (resolved_feed_import_id, counts_by_rule, rules_run).
    """

    cfg = config or DEFAULT_CONFIG
    resolved = _resolve_feed_import(
        db,
        feed_import_id=feed_import_id,
        feed_id=feed_id,
    )
    if resolved is None:
        return None, {}, []

    selected = rules or list_rule_ids()
    invalid = [r for r in selected if r not in RULES]
    if invalid:
        raise ValueError(f"Unknown anomaly rules: {invalid}")

    db.execute(
        text(
            """
            DELETE FROM data_anomalies
            WHERE feed_import_id = :iid
              AND rule = ANY(:rules)
            """
        ),
        {"iid": resolved, "rules": selected},
    )

    counts: dict[str, int] = {}
    for rule_id in selected:
        fn = RULES[rule_id]
        try:
            findings = fn(db, resolved, cfg)
        except Exception:
            logger.exception("anomaly rule %s failed", rule_id)
            counts[rule_id] = 0
            continue
        for finding in findings:
            db.add(
                models.DataAnomaly(
                    feed_import_id=resolved,
                    entity_type=finding.entity_type,
                    entity_id=finding.entity_id,
                    rule=finding.rule,
                    score=finding.score,
                    severity=finding.severity,
                    details=finding.details,
                )
            )
        counts[rule_id] = len(findings)
    return resolved, counts, selected
