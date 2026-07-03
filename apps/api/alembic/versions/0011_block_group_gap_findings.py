"""block_group_gap_findings — block-group gap overlay per analysis run

Revision ID: 0011
Revises: 0010
Create Date: 2026-05-25
"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op
from geoalchemy2 import Geometry
from sqlalchemy.dialects import postgresql

revision = "0011"
down_revision = "0010"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "block_group_gap_findings",
        sa.Column("id", postgresql.UUID(as_uuid=True), primary_key=True),
        sa.Column(
            "analysis_run_id",
            postgresql.UUID(as_uuid=True),
            sa.ForeignKey("analysis_runs.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column("geoid", sa.String(20), nullable=False),
        sa.Column("severity", sa.String(20), nullable=False, server_default="medium"),
        sa.Column("score", sa.Float, nullable=True),
        sa.Column("population_uncovered", sa.BigInteger, nullable=True),
        sa.Column("median_income", sa.Integer, nullable=True),
        sa.Column("metrics", postgresql.JSONB, nullable=False, server_default="{}"),
        sa.Column(
            "geom",
            Geometry(geometry_type="MULTIPOLYGON", srid=4326, spatial_index=True),
            nullable=True,
        ),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.func.now(),
            nullable=False,
        ),
    )
    op.create_index(
        "ix_block_group_gap_findings_run",
        "block_group_gap_findings",
        ["analysis_run_id"],
    )
    op.create_index(
        "ix_block_group_gap_findings_geoid",
        "block_group_gap_findings",
        ["geoid"],
    )


def downgrade() -> None:
    op.drop_index(
        "ix_block_group_gap_findings_geoid", table_name="block_group_gap_findings"
    )
    op.drop_index(
        "ix_block_group_gap_findings_run", table_name="block_group_gap_findings"
    )
    op.drop_table("block_group_gap_findings")
