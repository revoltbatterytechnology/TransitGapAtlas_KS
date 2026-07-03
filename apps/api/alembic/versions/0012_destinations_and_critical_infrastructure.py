"""destinations + critical_infrastructure tables for service corridor coverage

Two spatial layers:

* ``destinations`` - general planning POIs (university, government, city,
  grocery) that feed the secondary route-buffer planning KPI. Critical
  infrastructure is intentionally NOT stored here so its weights never bleed
  into the general weighted destination score.
* ``critical_infrastructure`` - hospitals, emergency services, and other
  high-priority facilities scored on a separate spatial layer and surfaced
  with its own map toggle.

The official OSM travel-time connectivity KPI in ``kpi_engine.py`` is
unaffected by either table.

Revision ID: 0012
Revises: 0011
Create Date: 2026-05-26
"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op
from geoalchemy2 import Geometry
from sqlalchemy.dialects import postgresql

revision = "0012"
down_revision = "0011"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "destinations",
        sa.Column("id", postgresql.UUID(as_uuid=True), primary_key=True),
        sa.Column("state_fips", sa.String(2), nullable=False),
        sa.Column("type", sa.String(32), nullable=False),
        sa.Column("name", sa.String(500), nullable=True),
        sa.Column("lat", sa.Float, nullable=False),
        sa.Column("lon", sa.Float, nullable=False),
        sa.Column("weight", sa.SmallInteger, nullable=False),
        sa.Column("source", sa.String(64), nullable=False),
        sa.Column("external_id", sa.String(240), nullable=True),
        sa.Column(
            "geom",
            Geometry(geometry_type="POINT", srid=4326, spatial_index=True),
            nullable=False,
        ),
        sa.Column(
            "metadata_json",
            postgresql.JSONB,
            nullable=False,
            server_default="{}",
        ),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.func.now(),
            nullable=False,
        ),
        sa.UniqueConstraint(
            "state_fips",
            "source",
            "external_id",
            name="uq_destinations_state_source_external",
        ),
    )
    op.create_index(
        "ix_destinations_state_type", "destinations", ["state_fips", "type"]
    )

    op.create_table(
        "critical_infrastructure",
        sa.Column("id", postgresql.UUID(as_uuid=True), primary_key=True),
        sa.Column("state_fips", sa.String(2), nullable=False),
        sa.Column("type", sa.String(32), nullable=False),
        sa.Column("name", sa.String(500), nullable=True),
        sa.Column("lat", sa.Float, nullable=False),
        sa.Column("lon", sa.Float, nullable=False),
        sa.Column("priority", sa.SmallInteger, nullable=False, server_default="4"),
        sa.Column("source", sa.String(64), nullable=False),
        sa.Column("external_id", sa.String(240), nullable=True),
        sa.Column(
            "geom",
            Geometry(geometry_type="POINT", srid=4326, spatial_index=True),
            nullable=False,
        ),
        sa.Column(
            "metadata_json",
            postgresql.JSONB,
            nullable=False,
            server_default="{}",
        ),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.func.now(),
            nullable=False,
        ),
        sa.UniqueConstraint(
            "state_fips",
            "source",
            "external_id",
            name="uq_critical_infra_state_source_external",
        ),
    )
    op.create_index(
        "ix_critical_infra_state_type",
        "critical_infrastructure",
        ["state_fips", "type"],
    )


def downgrade() -> None:
    op.drop_index(
        "ix_critical_infra_state_type", table_name="critical_infrastructure"
    )
    op.drop_table("critical_infrastructure")
    op.drop_index("ix_destinations_state_type", table_name="destinations")
    op.drop_table("destinations")
