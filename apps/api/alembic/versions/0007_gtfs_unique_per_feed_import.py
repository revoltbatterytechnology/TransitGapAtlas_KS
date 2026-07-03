"""GTFS uniqueness per feed_import (multiple snapshots per agency_feed).

Revision ID: 0007
Revises: 0006
"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op

revision = "0007"
down_revision = "0006"
branch_labels = None
depends_on = None

_GTFS_TABLES = ("routes", "stops", "trips", "stop_times", "shapes", "calendar", "calendar_dates")


def _drop_feed_import_fks() -> None:
    conn = op.get_bind()
    insp = sa.inspect(conn)
    for tbl in _GTFS_TABLES:
        for fk in insp.get_foreign_keys(tbl):
            if fk.get("referred_table") != "feed_imports":
                continue
            if fk.get("constrained_columns") != ["feed_import_id"]:
                continue
            op.drop_constraint(fk["name"], tbl, type_="foreignkey")


def _add_feed_import_fk_cascade(tbl: str) -> None:
    op.create_foreign_key(
        f"{tbl}_feed_import_id_fkey",
        tbl,
        "feed_imports",
        ["feed_import_id"],
        ["id"],
        ondelete="CASCADE",
    )


def upgrade() -> None:
    sel_latest = """
        SELECT DISTINCT ON (agency_feed_id) id, agency_feed_id
        FROM feed_imports
        ORDER BY agency_feed_id,
                 (status = 'succeeded') DESC,
                 imported_at DESC NULLS LAST,
                 created_at DESC
    """

    for tbl in ("routes", "stops", "trips", "shapes", "calendar"):
        op.execute(
            sa.text(
                f"""
                UPDATE {tbl} x
                SET feed_import_id = sel.id
                FROM ({sel_latest}) AS sel
                WHERE x.feed_import_id IS NULL AND x.agency_feed_id = sel.agency_feed_id
                """
            )
        )

    op.execute(
        sa.text(
            """
            UPDATE stop_times st
            SET feed_import_id = t.feed_import_id
            FROM trips t
            WHERE st.agency_feed_id = t.agency_feed_id
              AND st.trip_id = t.trip_id
              AND st.feed_import_id IS NULL
              AND t.feed_import_id IS NOT NULL
            """
        )
    )
    op.execute(
        sa.text(
            """
            UPDATE calendar_dates cd
            SET feed_import_id = c.feed_import_id
            FROM calendar c
            WHERE cd.agency_feed_id = c.agency_feed_id
              AND cd.service_id = c.service_id
              AND cd.feed_import_id IS NULL
              AND c.feed_import_id IS NOT NULL
            """
        )
    )

    for tbl in ("stop_times", "calendar_dates"):
        op.execute(
            sa.text(
                f"""
                UPDATE {tbl} x
                SET feed_import_id = sel.id
                FROM ({sel_latest}) AS sel
                WHERE x.feed_import_id IS NULL AND x.agency_feed_id = sel.agency_feed_id
                """
            )
        )

    for tbl in _GTFS_TABLES:
        op.execute(sa.text(f"DELETE FROM {tbl} WHERE feed_import_id IS NULL"))

    _drop_feed_import_fks()

    for tbl in _GTFS_TABLES:
        op.execute(sa.text(f"ALTER TABLE {tbl} ALTER COLUMN feed_import_id SET NOT NULL"))

    for tbl in _GTFS_TABLES:
        _add_feed_import_fk_cascade(tbl)

    op.drop_constraint("uq_routes_feed_route_id", "routes", type_="unique")
    op.create_unique_constraint(
        "uq_routes_feed_import_route_id",
        "routes",
        ["agency_feed_id", "feed_import_id", "route_id"],
    )

    op.drop_constraint("uq_stops_feed_stop_id", "stops", type_="unique")
    op.create_unique_constraint(
        "uq_stops_feed_import_stop_id",
        "stops",
        ["agency_feed_id", "feed_import_id", "stop_id"],
    )

    op.drop_constraint("uq_trips_feed_trip_id", "trips", type_="unique")
    op.create_unique_constraint(
        "uq_trips_feed_import_trip_id",
        "trips",
        ["agency_feed_id", "feed_import_id", "trip_id"],
    )

    op.drop_constraint("uq_shapes_feed_shape_id", "shapes", type_="unique")
    op.create_unique_constraint(
        "uq_shapes_feed_import_shape_id",
        "shapes",
        ["agency_feed_id", "feed_import_id", "shape_id"],
    )

    op.drop_constraint("uq_calendar_feed_service_id", "calendar", type_="unique")
    op.create_unique_constraint(
        "uq_calendar_feed_import_service_id",
        "calendar",
        ["agency_feed_id", "feed_import_id", "service_id"],
    )


def downgrade() -> None:
    _drop_feed_import_fks()

    op.drop_constraint("uq_calendar_feed_import_service_id", "calendar", type_="unique")
    op.create_unique_constraint(
        "uq_calendar_feed_service_id",
        "calendar",
        ["agency_feed_id", "service_id"],
    )

    op.drop_constraint("uq_shapes_feed_import_shape_id", "shapes", type_="unique")
    op.create_unique_constraint(
        "uq_shapes_feed_shape_id",
        "shapes",
        ["agency_feed_id", "shape_id"],
    )

    op.drop_constraint("uq_trips_feed_import_trip_id", "trips", type_="unique")
    op.create_unique_constraint(
        "uq_trips_feed_trip_id",
        "trips",
        ["agency_feed_id", "trip_id"],
    )

    op.drop_constraint("uq_stops_feed_import_stop_id", "stops", type_="unique")
    op.create_unique_constraint(
        "uq_stops_feed_stop_id",
        "stops",
        ["agency_feed_id", "stop_id"],
    )

    op.drop_constraint("uq_routes_feed_import_route_id", "routes", type_="unique")
    op.create_unique_constraint(
        "uq_routes_feed_route_id",
        "routes",
        ["agency_feed_id", "route_id"],
    )

    for tbl in _GTFS_TABLES:
        op.execute(sa.text(f"ALTER TABLE {tbl} ALTER COLUMN feed_import_id DROP NOT NULL"))

    for tbl in _GTFS_TABLES:
        op.create_foreign_key(
            f"{tbl}_feed_import_id_fkey",
            tbl,
            "feed_imports",
            ["feed_import_id"],
            ["id"],
            ondelete="SET NULL",
        )
