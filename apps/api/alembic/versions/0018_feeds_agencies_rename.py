"""Rename agency_feeds->feeds, agency_catalog_entries->agencies; agency_feed_id->feed_id;
routes.agency_id to UUID FK; agency geo cache tables.

Revision ID: 0018
Revises: 0017
"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision = "0018"
down_revision = "0017"
branch_labels = None
depends_on = None


_FEED_ID_TABLES = (
    "feed_imports",
    "routes",
    "stops",
    "trips",
    "stop_times",
    "shapes",
    "calendar",
    "calendar_dates",
    "service_buffers",
    "route_energy_results",
    "agencies",
)

_INDEX_RENAMES = (
    ("ix_feed_imports_agency_feed_id", "ix_feed_imports_feed_id"),
    ("ix_routes_agency_feed_id", "ix_routes_feed_id"),
    ("ix_stops_agency_feed_id", "ix_stops_feed_id"),
    ("ix_trips_agency_feed_id", "ix_trips_feed_id"),
    ("ix_shapes_agency_feed_id", "ix_shapes_feed_id"),
    ("ix_calendar_agency_feed_id", "ix_calendar_feed_id"),
    ("ix_agency_catalog_entries_agency_feed_id", "ix_agencies_feed_id"),
    ("ix_agency_catalog_entries_name", "ix_agencies_name"),
    ("ix_agency_catalog_state_fips", "ix_agencies_state_fips"),
    ("ix_agency_feeds_state_fips", "ix_feeds_state_fips"),
)


def _rename_index(old: str, new: str) -> None:
    op.execute(f'ALTER INDEX IF EXISTS {old} RENAME TO {new}')


def upgrade() -> None:
    op.rename_table("agency_feeds", "feeds")
    op.rename_table("agency_catalog_entries", "agencies")

    for tbl in _FEED_ID_TABLES:
        op.alter_column(tbl, "agency_feed_id", new_column_name="feed_id")

    for old, new in _INDEX_RENAMES:
        _rename_index(old, new)

    op.add_column("agencies", sa.Column("gtfs_agency_id", sa.String(200), nullable=True))
    op.create_index("ix_agencies_gtfs_agency_id", "agencies", ["gtfs_agency_id"])
    op.create_index(
        "uq_agencies_feed_id_gtfs_agency_id",
        "agencies",
        ["feed_id", "gtfs_agency_id"],
        unique=True,
        postgresql_where=sa.text("feed_id IS NOT NULL AND gtfs_agency_id IS NOT NULL"),
    )

    op.add_column(
        "routes",
        sa.Column("agency_catalog_id", postgresql.UUID(as_uuid=True), nullable=True),
    )
    op.create_index("ix_routes_agency_catalog_id", "routes", ["agency_catalog_id"])
    op.create_foreign_key(
        "routes_agency_catalog_id_fkey",
        "routes",
        "agencies",
        ["agency_catalog_id"],
        ["id"],
        ondelete="SET NULL",
    )
    op.execute(
        sa.text(
            """
            UPDATE routes r
            SET agency_catalog_id = a.id
            FROM agencies a
            WHERE a.feed_id = r.feed_id
              AND a.metadata_json->'gtfs_agency'->>'agency_id' = r.agency_id
              AND r.agency_id IS NOT NULL
            """
        )
    )
    op.drop_column("routes", "agency_id")
    op.alter_column("routes", "agency_catalog_id", new_column_name="agency_id")

    op.create_table(
        "agency_geo_snapshots",
        sa.Column("id", postgresql.UUID(as_uuid=True), primary_key=True),
        sa.Column(
            "feed_import_id",
            postgresql.UUID(as_uuid=True),
            sa.ForeignKey("feed_imports.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column("census_year", sa.Integer, nullable=False),
        sa.Column("state_fips", sa.String(2), nullable=False),
        sa.Column(
            "computed_at",
            sa.DateTime(timezone=True),
            server_default=sa.func.now(),
            nullable=False,
        ),
        sa.Column("route_count_total", sa.Integer, nullable=True),
        sa.UniqueConstraint(
            "feed_import_id", "census_year", name="uq_agency_geo_snapshots_import_year"
        ),
    )

    op.create_table(
        "agency_geographies",
        sa.Column("id", postgresql.UUID(as_uuid=True), primary_key=True),
        sa.Column(
            "snapshot_id",
            postgresql.UUID(as_uuid=True),
            sa.ForeignKey("agency_geo_snapshots.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column(
            "agency_id",
            postgresql.UUID(as_uuid=True),
            sa.ForeignKey("agencies.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column("geo_type", sa.String(20), nullable=False),
        sa.Column("geoid", sa.String(40), nullable=False),
        sa.Column("route_count", sa.Integer, nullable=True),
        sa.UniqueConstraint(
            "snapshot_id",
            "agency_id",
            "geo_type",
            "geoid",
            name="uq_agency_geographies_snapshot_agency_geo",
        ),
    )
    op.create_index("ix_agency_geographies_snapshot_id", "agency_geographies", ["snapshot_id"])
    op.create_index("ix_agency_geographies_agency_id", "agency_geographies", ["agency_id"])
    op.create_index("ix_agency_geographies_geoid", "agency_geographies", ["geoid"])


def downgrade() -> None:
    op.drop_index("ix_agency_geographies_geoid", table_name="agency_geographies")
    op.drop_index("ix_agency_geographies_agency_id", table_name="agency_geographies")
    op.drop_index("ix_agency_geographies_snapshot_id", table_name="agency_geographies")
    op.drop_table("agency_geographies")
    op.drop_table("agency_geo_snapshots")

    op.drop_constraint("routes_agency_catalog_id_fkey", "routes", type_="foreignkey")
    op.drop_index("ix_routes_agency_catalog_id", table_name="routes")
    op.alter_column(
        "routes",
        "agency_id",
        new_column_name="agency_catalog_id",
    )
    op.add_column("routes", sa.Column("agency_id", sa.String(200), nullable=True))
    op.execute(
        sa.text(
            """
            UPDATE routes r
            SET agency_id = a.metadata_json->'gtfs_agency'->>'agency_id'
            FROM agencies a
            WHERE a.id = r.agency_catalog_id
            """
        )
    )
    op.drop_column("routes", "agency_catalog_id")

    op.drop_index("uq_agencies_feed_id_gtfs_agency_id", table_name="agencies")
    op.drop_index("ix_agencies_gtfs_agency_id", table_name="agencies")
    op.drop_column("agencies", "gtfs_agency_id")

    for old, new in _INDEX_RENAMES:
        op.execute(f'ALTER INDEX IF EXISTS {new} RENAME TO {old}')

    for tbl in _FEED_ID_TABLES:
        op.alter_column(tbl, "feed_id", new_column_name="agency_feed_id")

    op.rename_table("agencies", "agency_catalog_entries")
    op.rename_table("feeds", "agency_feeds")
