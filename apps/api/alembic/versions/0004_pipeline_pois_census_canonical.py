"""Post-ingest pipeline: pois, census_areas, canonical_routes, JSONB on routes/stops.

Revision ID: 0004
Revises: 0003
Create Date: 2026-05-09
"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op
from geoalchemy2 import Geometry
from sqlalchemy.dialects import postgresql

revision = "0004"
down_revision = "0003"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "pois",
        sa.Column("id", postgresql.UUID(as_uuid=True), primary_key=True),
        sa.Column(
            "feed_import_id",
            postgresql.UUID(as_uuid=True),
            sa.ForeignKey("feed_imports.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column("source_layer", sa.String(120), nullable=False),
        sa.Column("external_id", sa.String(240), nullable=True),
        sa.Column("name", sa.String(500), nullable=True),
        sa.Column("geom", Geometry(geometry_type="POINT", srid=4326, spatial_index=True), nullable=True),
        sa.Column("normalized", postgresql.JSONB, nullable=False, server_default="{}"),
        sa.Column("semantic", postgresql.JSONB, nullable=False, server_default="{}"),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False),
    )
    op.create_index("ix_pois_feed_import", "pois", ["feed_import_id"])

    op.create_table(
        "census_areas",
        sa.Column("id", postgresql.UUID(as_uuid=True), primary_key=True),
        sa.Column(
            "feed_import_id",
            postgresql.UUID(as_uuid=True),
            sa.ForeignKey("feed_imports.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column("geoid", sa.String(40), nullable=False),
        sa.Column("vintage", sa.Integer(), nullable=False),
        sa.Column("name", sa.String(400), nullable=True),
        sa.Column(
            "geom",
            Geometry(geometry_type="MULTIPOLYGON", srid=4326, spatial_index=True),
            nullable=True,
        ),
        sa.Column("normalized", postgresql.JSONB, nullable=False, server_default="{}"),
        sa.Column("semantic", postgresql.JSONB, nullable=False, server_default="{}"),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False),
        sa.UniqueConstraint("feed_import_id", "geoid", "vintage", name="uq_census_areas_import_geoid_vintage"),
    )
    op.create_index("ix_census_areas_feed_import", "census_areas", ["feed_import_id"])

    op.create_table(
        "canonical_routes",
        sa.Column("id", postgresql.UUID(as_uuid=True), primary_key=True),
        sa.Column(
            "feed_import_id",
            postgresql.UUID(as_uuid=True),
            sa.ForeignKey("feed_imports.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column("source_system", sa.String(60), nullable=False),
        sa.Column("external_id", sa.String(240), nullable=True),
        sa.Column(
            "geom",
            Geometry(geometry_type="LINESTRING", srid=4326, spatial_index=True),
            nullable=True,
        ),
        sa.Column("normalized", postgresql.JSONB, nullable=False, server_default="{}"),
        sa.Column("semantic", postgresql.JSONB, nullable=False, server_default="{}"),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False),
    )
    op.create_index("ix_canonical_routes_feed_import", "canonical_routes", ["feed_import_id"])

    op.add_column(
        "routes",
        sa.Column("normalized", postgresql.JSONB, nullable=False, server_default="{}"),
    )
    op.add_column(
        "routes",
        sa.Column("semantic", postgresql.JSONB, nullable=False, server_default="{}"),
    )
    op.add_column(
        "stops",
        sa.Column("normalized", postgresql.JSONB, nullable=False, server_default="{}"),
    )
    op.add_column(
        "stops",
        sa.Column("semantic", postgresql.JSONB, nullable=False, server_default="{}"),
    )


def downgrade() -> None:
    op.drop_column("stops", "semantic")
    op.drop_column("stops", "normalized")
    op.drop_column("routes", "semantic")
    op.drop_column("routes", "normalized")
    op.drop_index("ix_canonical_routes_feed_import", table_name="canonical_routes")
    op.drop_table("canonical_routes")
    op.drop_index("ix_census_areas_feed_import", table_name="census_areas")
    op.drop_table("census_areas")
    op.drop_index("ix_pois_feed_import", table_name="pois")
    op.drop_table("pois")
