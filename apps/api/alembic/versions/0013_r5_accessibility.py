"""employment_workplaces, accessibility_runs, accessibility_findings, isochrone_layers

Adds the schema needed for r5py-backed schedule-aware analytics:

* ``employment_workplaces`` — LEHD WAC jobs counts attached to a census block
  group / tract GEOID. Used as destinations in 30-min accessibility runs.
* ``accessibility_runs`` — one row per scheduled accessibility job; carries
  params + summary JSON and points to the orchestrating ``async_jobs`` row.
* ``accessibility_findings`` — per-tract / per-block-group origin findings:
  jobs_reachable_30, poi_reachable_by_category, connectivity_score, etc.
* ``isochrone_layers`` — cached isochrone polygons (GeoJSON column) per run
  + origin so the map layer endpoint stays cheap.

Revision ID: 0013
Revises: 0012
Create Date: 2026-05-28
"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op
from geoalchemy2 import Geometry
from sqlalchemy.dialects import postgresql

revision = "0013"
down_revision = "0012"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "employment_workplaces",
        sa.Column("id", postgresql.UUID(as_uuid=True), primary_key=True),
        sa.Column("state_fips", sa.String(2), nullable=False),
        sa.Column("geoid", sa.String(40), nullable=False),
        sa.Column("geo_type", sa.String(20), nullable=False, server_default="block group"),
        sa.Column("vintage", sa.Integer, nullable=False),
        sa.Column("jobs_total", sa.Integer, nullable=False, server_default="0"),
        sa.Column("jobs_by_sector", postgresql.JSONB, nullable=False, server_default="{}"),
        sa.Column("centroid", Geometry(geometry_type="POINT", srid=4326, spatial_index=True), nullable=True),
        sa.Column("source", sa.String(40), nullable=False, server_default="lehd_wac"),
        sa.Column("metadata_json", postgresql.JSONB, nullable=False, server_default="{}"),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
        sa.UniqueConstraint("geoid", "geo_type", "vintage", name="uq_employment_workplaces_geoid_vintage"),
    )
    op.create_index(
        "ix_employment_workplaces_state",
        "employment_workplaces",
        ["state_fips"],
    )
    op.create_index(
        "ix_employment_workplaces_geo_type",
        "employment_workplaces",
        ["geo_type"],
    )

    op.create_table(
        "accessibility_runs",
        sa.Column("id", postgresql.UUID(as_uuid=True), primary_key=True),
        sa.Column("status", sa.String(20), nullable=False, server_default="queued"),
        sa.Column("state_fips", sa.String(2), nullable=True),
        sa.Column(
            "async_job_id",
            postgresql.UUID(as_uuid=True),
            sa.ForeignKey("async_jobs.id", ondelete="SET NULL"),
            nullable=True,
        ),
        sa.Column("params", postgresql.JSONB, nullable=False, server_default="{}"),
        sa.Column("summary", postgresql.JSONB, nullable=False, server_default="{}"),
        sa.Column("error_log", sa.Text, nullable=True),
        sa.Column("started_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("finished_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
    )
    op.create_index("ix_accessibility_runs_status", "accessibility_runs", ["status"])
    op.create_index("ix_accessibility_runs_state", "accessibility_runs", ["state_fips"])

    op.create_table(
        "accessibility_findings",
        sa.Column("id", postgresql.UUID(as_uuid=True), primary_key=True),
        sa.Column(
            "accessibility_run_id",
            postgresql.UUID(as_uuid=True),
            sa.ForeignKey("accessibility_runs.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column("geoid", sa.String(40), nullable=False),
        sa.Column("geo_type", sa.String(20), nullable=False),
        sa.Column("state_fips", sa.String(2), nullable=True),
        sa.Column("county_fips", sa.String(5), nullable=True),
        sa.Column("origin_lon", sa.Float, nullable=True),
        sa.Column("origin_lat", sa.Float, nullable=True),
        sa.Column("population", sa.Integer, nullable=True),
        sa.Column("jobs_total_region", sa.Integer, nullable=True),
        sa.Column("jobs_reachable", sa.Integer, nullable=True),
        sa.Column("jobs_reachable_share", sa.Float, nullable=True),
        sa.Column("connectivity_score", sa.Float, nullable=True),
        sa.Column("median_travel_time_min", sa.Float, nullable=True),
        sa.Column("min_travel_time_min", sa.Float, nullable=True),
        sa.Column("poi_reachable_by_category", postgresql.JSONB, nullable=False, server_default="{}"),
        sa.Column("metrics", postgresql.JSONB, nullable=False, server_default="{}"),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
    )
    op.create_index(
        "ix_accessibility_findings_run",
        "accessibility_findings",
        ["accessibility_run_id"],
    )
    op.create_index(
        "ix_accessibility_findings_geoid",
        "accessibility_findings",
        ["accessibility_run_id", "geoid"],
    )
    op.create_index(
        "ix_accessibility_findings_county",
        "accessibility_findings",
        ["accessibility_run_id", "county_fips"],
    )

    op.create_table(
        "isochrone_layers",
        sa.Column("id", postgresql.UUID(as_uuid=True), primary_key=True),
        sa.Column(
            "accessibility_run_id",
            postgresql.UUID(as_uuid=True),
            sa.ForeignKey("accessibility_runs.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column("origin_id", sa.String(80), nullable=False),
        sa.Column("origin_label", sa.String(200), nullable=True),
        sa.Column("origin_lon", sa.Float, nullable=False),
        sa.Column("origin_lat", sa.Float, nullable=False),
        sa.Column("cutoff_min", sa.Integer, nullable=False),
        sa.Column(
            "geom",
            Geometry(geometry_type="GEOMETRY", srid=4326, spatial_index=True),
            nullable=False,
        ),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
    )
    op.create_index(
        "ix_isochrone_layers_run",
        "isochrone_layers",
        ["accessibility_run_id"],
    )
    op.create_index(
        "ix_isochrone_layers_origin",
        "isochrone_layers",
        ["accessibility_run_id", "origin_id", "cutoff_min"],
    )


def downgrade() -> None:
    op.drop_index("ix_isochrone_layers_origin", table_name="isochrone_layers")
    op.drop_index("ix_isochrone_layers_run", table_name="isochrone_layers")
    op.drop_table("isochrone_layers")

    op.drop_index("ix_accessibility_findings_county", table_name="accessibility_findings")
    op.drop_index("ix_accessibility_findings_geoid", table_name="accessibility_findings")
    op.drop_index("ix_accessibility_findings_run", table_name="accessibility_findings")
    op.drop_table("accessibility_findings")

    op.drop_index("ix_accessibility_runs_state", table_name="accessibility_runs")
    op.drop_index("ix_accessibility_runs_status", table_name="accessibility_runs")
    op.drop_table("accessibility_runs")

    op.drop_index("ix_employment_workplaces_geo_type", table_name="employment_workplaces")
    op.drop_index("ix_employment_workplaces_state", table_name="employment_workplaces")
    op.drop_table("employment_workplaces")
