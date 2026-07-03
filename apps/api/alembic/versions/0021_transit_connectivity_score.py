"""Transit connectivity score derived column on tract_metrics.

Revision ID: 0021
Revises: 0020
"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op

revision = "0021"
down_revision = "0020"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column(
        "tract_metrics",
        sa.Column("transit_connectivity_score", sa.Float(), nullable=True),
    )


def downgrade() -> None:
    op.drop_column("tract_metrics", "transit_connectivity_score")
