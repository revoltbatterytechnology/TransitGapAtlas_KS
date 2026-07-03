"""Alembic migration: kpi_tract_connectivity table for per-tract connectivity metrics."""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision = "0016"
down_revision = "0015"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "kpi_tract_connectivity",
        sa.Column("id", postgresql.UUID(as_uuid=True), primary_key=True),
        sa.Column(
            "insight_run_id",
            postgresql.UUID(as_uuid=True),
            sa.ForeignKey("llm_insight_runs.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column("geoid", sa.String(40), nullable=False),
        sa.Column("connectivity_score", sa.Float, nullable=True),
        sa.Column("reachable_poi_count", sa.Integer, nullable=True),
        sa.Column("total_poi_count", sa.Integer, nullable=True),
        sa.Column("is_connected", sa.Boolean, nullable=True),
        sa.Column("neighbor_geoids", postgresql.JSONB, nullable=False, server_default="[]"),
        sa.Column("reachable_by_category", postgresql.JSONB, nullable=False, server_default="{}"),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.func.now(),
            nullable=False,
        ),
    )
    op.create_index("ix_kpi_tract_connectivity_run", "kpi_tract_connectivity", ["insight_run_id"])
    op.create_index("ix_kpi_tract_connectivity_geoid", "kpi_tract_connectivity", ["geoid"])


def downgrade() -> None:
    op.drop_index("ix_kpi_tract_connectivity_geoid")
    op.drop_index("ix_kpi_tract_connectivity_run")
    op.drop_table("kpi_tract_connectivity")
