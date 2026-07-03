"""analytics, energy, ai outputs

Revision ID: 0003
Revises: 0002
Create Date: 2026-05-08
"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op
from geoalchemy2 import Geometry
from sqlalchemy.dialects import postgresql

revision = "0003"
down_revision = "0002"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "analysis_runs",
        sa.Column("id", postgresql.UUID(as_uuid=True), primary_key=True),
        sa.Column("organization_id", postgresql.UUID(as_uuid=True), sa.ForeignKey("organizations.id", ondelete="SET NULL"), nullable=True),
        sa.Column("kind", sa.String(40), nullable=False, server_default="gap"),
        sa.Column("status", sa.String(40), nullable=False, server_default="pending"),
        sa.Column("params", postgresql.JSONB, nullable=False, server_default="{}"),
        sa.Column("summary", postgresql.JSONB, nullable=False, server_default="{}"),
        sa.Column("error_log", sa.Text, nullable=True),
        sa.Column("started_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("finished_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
    )

    op.create_table(
        "service_buffers",
        sa.Column("id", postgresql.UUID(as_uuid=True), primary_key=True),
        sa.Column("analysis_run_id", postgresql.UUID(as_uuid=True), sa.ForeignKey("analysis_runs.id", ondelete="CASCADE"), nullable=True),
        sa.Column("agency_feed_id", postgresql.UUID(as_uuid=True), sa.ForeignKey("agency_feeds.id", ondelete="SET NULL"), nullable=True),
        sa.Column("buffer_meters", sa.Float, nullable=False, server_default="400"),
        sa.Column("geom", Geometry(geometry_type="MULTIPOLYGON", srid=4326, spatial_index=True), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
    )
    op.create_index("ix_service_buffers_run", "service_buffers", ["analysis_run_id"])

    op.create_table(
        "gap_findings",
        sa.Column("id", postgresql.UUID(as_uuid=True), primary_key=True),
        sa.Column("analysis_run_id", postgresql.UUID(as_uuid=True), sa.ForeignKey("analysis_runs.id", ondelete="CASCADE"), nullable=False),
        sa.Column("severity", sa.String(20), nullable=False, server_default="medium"),
        sa.Column("score", sa.Float, nullable=True),
        sa.Column("population_uncovered", sa.BigInteger, nullable=True),
        sa.Column("median_income", sa.Integer, nullable=True),
        sa.Column("metrics", postgresql.JSONB, nullable=False, server_default="{}"),
        sa.Column("geom", Geometry(geometry_type="MULTIPOLYGON", srid=4326, spatial_index=True), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
    )
    op.create_index("ix_gap_findings_run", "gap_findings", ["analysis_run_id"])

    op.create_table(
        "vehicle_templates",
        sa.Column("id", postgresql.UUID(as_uuid=True), primary_key=True),
        sa.Column("name", sa.String(120), nullable=False, unique=True),
        sa.Column("drivetrain", sa.String(40), nullable=False, server_default="diesel"),
        sa.Column("mass_kg", sa.Float, nullable=True),
        sa.Column("fastsim_config", postgresql.JSONB, nullable=False, server_default="{}"),
        sa.Column("notes", sa.Text, nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
    )

    op.create_table(
        "fastsim_runs",
        sa.Column("id", postgresql.UUID(as_uuid=True), primary_key=True),
        sa.Column("analysis_run_id", postgresql.UUID(as_uuid=True), sa.ForeignKey("analysis_runs.id", ondelete="SET NULL"), nullable=True),
        sa.Column("feed_import_id", postgresql.UUID(as_uuid=True), sa.ForeignKey("feed_imports.id", ondelete="SET NULL"), nullable=True),
        sa.Column("vehicle_template_id", postgresql.UUID(as_uuid=True), sa.ForeignKey("vehicle_templates.id", ondelete="SET NULL"), nullable=True),
        sa.Column("status", sa.String(40), nullable=False, server_default="pending"),
        sa.Column("config_snapshot", postgresql.JSONB, nullable=False, server_default="{}"),
        sa.Column("error_log", sa.Text, nullable=True),
        sa.Column("started_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("finished_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
    )

    op.create_table(
        "route_energy_results",
        sa.Column("id", postgresql.UUID(as_uuid=True), primary_key=True),
        sa.Column("fastsim_run_id", postgresql.UUID(as_uuid=True), sa.ForeignKey("fastsim_runs.id", ondelete="CASCADE"), nullable=False),
        sa.Column("agency_feed_id", postgresql.UUID(as_uuid=True), sa.ForeignKey("agency_feeds.id", ondelete="CASCADE"), nullable=False),
        sa.Column("route_id", sa.String(200), nullable=False),
        sa.Column("trip_count", sa.Integer, nullable=True),
        sa.Column("distance_km", sa.Float, nullable=True),
        sa.Column("energy_kwh", sa.Float, nullable=True),
        sa.Column("energy_per_km_kwh", sa.Float, nullable=True),
        sa.Column("co2_kg", sa.Numeric(12, 3), nullable=True),
        sa.Column("raw_result", postgresql.JSONB, nullable=False, server_default="{}"),
    )
    op.create_index("ix_route_energy_run_route", "route_energy_results", ["fastsim_run_id", "route_id"])

    op.create_table(
        "llm_insight_runs",
        sa.Column("id", postgresql.UUID(as_uuid=True), primary_key=True),
        sa.Column("analysis_run_id", postgresql.UUID(as_uuid=True), sa.ForeignKey("analysis_runs.id", ondelete="SET NULL"), nullable=True),
        sa.Column("model", sa.String(120), nullable=False),
        sa.Column("prompt_version", sa.String(40), nullable=False, server_default="v1"),
        sa.Column("input_snapshot", postgresql.JSONB, nullable=False, server_default="{}"),
        sa.Column("status", sa.String(40), nullable=False, server_default="pending"),
        sa.Column("error_log", sa.Text, nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
        sa.Column("finished_at", sa.DateTime(timezone=True), nullable=True),
    )

    op.create_table(
        "insights",
        sa.Column("id", postgresql.UUID(as_uuid=True), primary_key=True),
        sa.Column("llm_insight_run_id", postgresql.UUID(as_uuid=True), sa.ForeignKey("llm_insight_runs.id", ondelete="CASCADE"), nullable=False),
        sa.Column("title", sa.String(300), nullable=False),
        sa.Column("body", sa.Text, nullable=False),
        sa.Column("severity", sa.String(20), nullable=False, server_default="info"),
        sa.Column("citations", postgresql.JSONB, nullable=False, server_default="{}"),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
    )
    op.create_index("ix_insights_run", "insights", ["llm_insight_run_id"])

    op.create_table(
        "data_anomalies",
        sa.Column("id", postgresql.UUID(as_uuid=True), primary_key=True),
        sa.Column("feed_import_id", postgresql.UUID(as_uuid=True), sa.ForeignKey("feed_imports.id", ondelete="SET NULL"), nullable=True),
        sa.Column("entity_type", sa.String(40), nullable=False),
        sa.Column("entity_id", sa.String(200), nullable=True),
        sa.Column("rule", sa.String(120), nullable=False),
        sa.Column("score", sa.Float, nullable=True),
        sa.Column("severity", sa.String(20), nullable=False, server_default="warn"),
        sa.Column("details", postgresql.JSONB, nullable=False, server_default="{}"),
        sa.Column("detected_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
    )
    op.create_index("ix_data_anomalies_entity", "data_anomalies", ["entity_type", "entity_id"])


def downgrade() -> None:
    op.drop_index("ix_data_anomalies_entity", table_name="data_anomalies")
    op.drop_table("data_anomalies")
    op.drop_index("ix_insights_run", table_name="insights")
    op.drop_table("insights")
    op.drop_table("llm_insight_runs")
    op.drop_index("ix_route_energy_run_route", table_name="route_energy_results")
    op.drop_table("route_energy_results")
    op.drop_table("fastsim_runs")
    op.drop_table("vehicle_templates")
    op.drop_index("ix_gap_findings_run", table_name="gap_findings")
    op.drop_table("gap_findings")
    op.drop_index("ix_service_buffers_run", table_name="service_buffers")
    op.drop_table("service_buffers")
    op.drop_table("analysis_runs")
