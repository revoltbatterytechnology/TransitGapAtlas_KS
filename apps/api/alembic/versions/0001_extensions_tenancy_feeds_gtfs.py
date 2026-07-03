"""extensions, tenancy, feeds, gtfs core

Revision ID: 0001
Revises:
Create Date: 2026-05-08
"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op
from geoalchemy2 import Geometry
from sqlalchemy.dialects import postgresql

revision = "0001"
down_revision = None
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute("CREATE EXTENSION IF NOT EXISTS postgis")
    op.execute('CREATE EXTENSION IF NOT EXISTS "uuid-ossp"')

    op.create_table(
        "organizations",
        sa.Column("id", postgresql.UUID(as_uuid=True), primary_key=True),
        sa.Column("name", sa.String(200), nullable=False),
        sa.Column("slug", sa.String(120), nullable=False, unique=True),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
    )

    op.create_table(
        "users",
        sa.Column("id", postgresql.UUID(as_uuid=True), primary_key=True),
        sa.Column("organization_id", postgresql.UUID(as_uuid=True), sa.ForeignKey("organizations.id", ondelete="SET NULL"), nullable=True),
        sa.Column("email", sa.String(320), nullable=False, unique=True),
        sa.Column("external_subject_id", sa.String(200), nullable=True),
        sa.Column("role", sa.String(40), nullable=False, server_default="planner"),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
    )

    op.create_table(
        "agency_feeds",
        sa.Column("id", postgresql.UUID(as_uuid=True), primary_key=True),
        sa.Column("organization_id", postgresql.UUID(as_uuid=True), sa.ForeignKey("organizations.id", ondelete="SET NULL"), nullable=True),
        sa.Column("name", sa.String(200), nullable=False),
        sa.Column("short_name", sa.String(50), nullable=True),
        sa.Column("service_type", sa.String(20), nullable=False, server_default="intracity"),
        sa.Column("gtfs_url", sa.Text, nullable=True),
        sa.Column("license_notes", sa.Text, nullable=True),
        sa.Column("contact_email", sa.String(320), nullable=True),
        sa.Column("is_active", sa.Boolean, nullable=False, server_default=sa.true()),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
    )

    op.create_table(
        "feed_imports",
        sa.Column("id", postgresql.UUID(as_uuid=True), primary_key=True),
        sa.Column("agency_feed_id", postgresql.UUID(as_uuid=True), sa.ForeignKey("agency_feeds.id", ondelete="CASCADE"), nullable=False),
        sa.Column("source_uri", sa.Text, nullable=True),
        sa.Column("storage_uri", sa.Text, nullable=True),
        sa.Column("checksum", sa.String(128), nullable=True),
        sa.Column("feed_start_date", sa.Date, nullable=True),
        sa.Column("feed_end_date", sa.Date, nullable=True),
        sa.Column("bbox", Geometry(geometry_type="POLYGON", srid=4326, spatial_index=True), nullable=True),
        sa.Column("status", sa.String(40), nullable=False, server_default="pending"),
        sa.Column("error_log", sa.Text, nullable=True),
        sa.Column("metadata_json", postgresql.JSONB, nullable=False, server_default="{}"),
        sa.Column("imported_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
    )
    op.create_index("ix_feed_imports_agency_feed_id", "feed_imports", ["agency_feed_id"])

    op.create_table(
        "routes",
        sa.Column("pk", postgresql.UUID(as_uuid=True), primary_key=True),
        sa.Column("agency_feed_id", postgresql.UUID(as_uuid=True), sa.ForeignKey("agency_feeds.id", ondelete="CASCADE"), nullable=False),
        sa.Column("feed_import_id", postgresql.UUID(as_uuid=True), sa.ForeignKey("feed_imports.id", ondelete="SET NULL"), nullable=True),
        sa.Column("route_id", sa.String(200), nullable=False),
        sa.Column("agency_id", sa.String(200), nullable=True),
        sa.Column("short_name", sa.String(120), nullable=True),
        sa.Column("long_name", sa.String(400), nullable=True),
        sa.Column("route_type", sa.Integer, nullable=True),
        sa.Column("description", sa.Text, nullable=True),
        sa.Column("color", sa.String(8), nullable=True),
        sa.Column("text_color", sa.String(8), nullable=True),
        sa.UniqueConstraint("agency_feed_id", "route_id", name="uq_routes_feed_route_id"),
    )
    op.create_index("ix_routes_agency_feed_id", "routes", ["agency_feed_id"])

    op.create_table(
        "stops",
        sa.Column("pk", postgresql.UUID(as_uuid=True), primary_key=True),
        sa.Column("agency_feed_id", postgresql.UUID(as_uuid=True), sa.ForeignKey("agency_feeds.id", ondelete="CASCADE"), nullable=False),
        sa.Column("feed_import_id", postgresql.UUID(as_uuid=True), sa.ForeignKey("feed_imports.id", ondelete="SET NULL"), nullable=True),
        sa.Column("stop_id", sa.String(200), nullable=False),
        sa.Column("stop_code", sa.String(120), nullable=True),
        sa.Column("name", sa.String(400), nullable=True),
        sa.Column("description", sa.Text, nullable=True),
        sa.Column("geom", Geometry(geometry_type="POINT", srid=4326, spatial_index=True), nullable=True),
        sa.Column("zone_id", sa.String(200), nullable=True),
        sa.Column("parent_station", sa.String(200), nullable=True),
        sa.Column("location_type", sa.Integer, nullable=True),
        sa.Column("wheelchair_boarding", sa.Integer, nullable=True),
        sa.UniqueConstraint("agency_feed_id", "stop_id", name="uq_stops_feed_stop_id"),
    )
    op.create_index("ix_stops_agency_feed_id", "stops", ["agency_feed_id"])

    op.create_table(
        "trips",
        sa.Column("pk", postgresql.UUID(as_uuid=True), primary_key=True),
        sa.Column("agency_feed_id", postgresql.UUID(as_uuid=True), sa.ForeignKey("agency_feeds.id", ondelete="CASCADE"), nullable=False),
        sa.Column("feed_import_id", postgresql.UUID(as_uuid=True), sa.ForeignKey("feed_imports.id", ondelete="SET NULL"), nullable=True),
        sa.Column("trip_id", sa.String(200), nullable=False),
        sa.Column("route_id", sa.String(200), nullable=False),
        sa.Column("service_id", sa.String(200), nullable=True),
        sa.Column("shape_id", sa.String(200), nullable=True),
        sa.Column("headsign", sa.String(400), nullable=True),
        sa.Column("direction_id", sa.Integer, nullable=True),
        sa.Column("block_id", sa.String(200), nullable=True),
        sa.UniqueConstraint("agency_feed_id", "trip_id", name="uq_trips_feed_trip_id"),
    )
    op.create_index("ix_trips_agency_feed_id", "trips", ["agency_feed_id"])
    op.create_index("ix_trips_route", "trips", ["agency_feed_id", "route_id"])
    op.create_index("ix_trips_shape_id", "trips", ["shape_id"])

    op.create_table(
        "stop_times",
        sa.Column("pk", postgresql.UUID(as_uuid=True), primary_key=True),
        sa.Column("agency_feed_id", postgresql.UUID(as_uuid=True), sa.ForeignKey("agency_feeds.id", ondelete="CASCADE"), nullable=False),
        sa.Column("feed_import_id", postgresql.UUID(as_uuid=True), sa.ForeignKey("feed_imports.id", ondelete="SET NULL"), nullable=True),
        sa.Column("trip_id", sa.String(200), nullable=False),
        sa.Column("stop_id", sa.String(200), nullable=False),
        sa.Column("stop_sequence", sa.Integer, nullable=False),
        sa.Column("arrival_time", sa.Time, nullable=True),
        sa.Column("departure_time", sa.Time, nullable=True),
        sa.Column("arrival_seconds", sa.Integer, nullable=True),
        sa.Column("departure_seconds", sa.Integer, nullable=True),
        sa.Column("pickup_type", sa.Integer, nullable=True),
        sa.Column("drop_off_type", sa.Integer, nullable=True),
        sa.Column("shape_dist_traveled", sa.Float, nullable=True),
    )
    op.create_index("ix_stop_times_trip", "stop_times", ["agency_feed_id", "trip_id", "stop_sequence"])
    op.create_index("ix_stop_times_stop", "stop_times", ["agency_feed_id", "stop_id"])

    op.create_table(
        "shapes",
        sa.Column("pk", postgresql.UUID(as_uuid=True), primary_key=True),
        sa.Column("agency_feed_id", postgresql.UUID(as_uuid=True), sa.ForeignKey("agency_feeds.id", ondelete="CASCADE"), nullable=False),
        sa.Column("feed_import_id", postgresql.UUID(as_uuid=True), sa.ForeignKey("feed_imports.id", ondelete="SET NULL"), nullable=True),
        sa.Column("shape_id", sa.String(200), nullable=False),
        sa.Column("geom", Geometry(geometry_type="LINESTRING", srid=4326, spatial_index=True), nullable=True),
        sa.Column("length_m", sa.Float, nullable=True),
        sa.UniqueConstraint("agency_feed_id", "shape_id", name="uq_shapes_feed_shape_id"),
    )
    op.create_index("ix_shapes_agency_feed_id", "shapes", ["agency_feed_id"])

    op.create_table(
        "calendar",
        sa.Column("pk", postgresql.UUID(as_uuid=True), primary_key=True),
        sa.Column("agency_feed_id", postgresql.UUID(as_uuid=True), sa.ForeignKey("agency_feeds.id", ondelete="CASCADE"), nullable=False),
        sa.Column("feed_import_id", postgresql.UUID(as_uuid=True), sa.ForeignKey("feed_imports.id", ondelete="SET NULL"), nullable=True),
        sa.Column("service_id", sa.String(200), nullable=False),
        sa.Column("monday", sa.Boolean, nullable=False, server_default=sa.false()),
        sa.Column("tuesday", sa.Boolean, nullable=False, server_default=sa.false()),
        sa.Column("wednesday", sa.Boolean, nullable=False, server_default=sa.false()),
        sa.Column("thursday", sa.Boolean, nullable=False, server_default=sa.false()),
        sa.Column("friday", sa.Boolean, nullable=False, server_default=sa.false()),
        sa.Column("saturday", sa.Boolean, nullable=False, server_default=sa.false()),
        sa.Column("sunday", sa.Boolean, nullable=False, server_default=sa.false()),
        sa.Column("start_date", sa.Date, nullable=True),
        sa.Column("end_date", sa.Date, nullable=True),
        sa.UniqueConstraint("agency_feed_id", "service_id", name="uq_calendar_feed_service_id"),
    )
    op.create_index("ix_calendar_agency_feed_id", "calendar", ["agency_feed_id"])

    op.create_table(
        "calendar_dates",
        sa.Column("pk", postgresql.UUID(as_uuid=True), primary_key=True),
        sa.Column("agency_feed_id", postgresql.UUID(as_uuid=True), sa.ForeignKey("agency_feeds.id", ondelete="CASCADE"), nullable=False),
        sa.Column("feed_import_id", postgresql.UUID(as_uuid=True), sa.ForeignKey("feed_imports.id", ondelete="SET NULL"), nullable=True),
        sa.Column("service_id", sa.String(200), nullable=False),
        sa.Column("date", sa.Date, nullable=False),
        sa.Column("exception_type", sa.Integer, nullable=False),
    )
    op.create_index("ix_calendar_dates_service", "calendar_dates", ["agency_feed_id", "service_id"])


def downgrade() -> None:
    op.drop_index("ix_calendar_dates_service", table_name="calendar_dates")
    op.drop_table("calendar_dates")
    op.drop_index("ix_calendar_agency_feed_id", table_name="calendar")
    op.drop_table("calendar")
    op.drop_index("ix_shapes_agency_feed_id", table_name="shapes")
    op.drop_table("shapes")
    op.drop_index("ix_stop_times_stop", table_name="stop_times")
    op.drop_index("ix_stop_times_trip", table_name="stop_times")
    op.drop_table("stop_times")
    op.drop_index("ix_trips_shape_id", table_name="trips")
    op.drop_index("ix_trips_route", table_name="trips")
    op.drop_index("ix_trips_agency_feed_id", table_name="trips")
    op.drop_table("trips")
    op.drop_index("ix_stops_agency_feed_id", table_name="stops")
    op.drop_table("stops")
    op.drop_index("ix_routes_agency_feed_id", table_name="routes")
    op.drop_table("routes")
    op.drop_index("ix_feed_imports_agency_feed_id", table_name="feed_imports")
    op.drop_table("feed_imports")
    op.drop_table("agency_feeds")
    op.drop_table("users")
    op.drop_table("organizations")
