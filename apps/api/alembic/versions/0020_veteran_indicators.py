"""Veteran census indicators: raw counts + derived percentage on census_indicators.

Revision ID: 0020
Revises: 0019
"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op

revision = "0020"
down_revision = "0019"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column(
        "census_indicators",
        sa.Column("veteran_count", sa.BigInteger(), nullable=True),
    )
    op.add_column(
        "census_indicators",
        sa.Column("veteran_universe_count", sa.BigInteger(), nullable=True),
    )
    op.add_column(
        "census_indicators",
        sa.Column("pct_veteran", sa.Float(), nullable=True),
    )


def downgrade() -> None:
    op.drop_column("census_indicators", "pct_veteran")
    op.drop_column("census_indicators", "veteran_universe_count")
    op.drop_column("census_indicators", "veteran_count")
