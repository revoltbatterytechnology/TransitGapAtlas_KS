"""Add transit_travel_time_min and walking_travel_time_min to accessibility_findings."""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op

revision = "0017"
down_revision = "0016"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column(
        "accessibility_findings",
        sa.Column("transit_travel_time_min", sa.Float, nullable=True),
    )
    op.add_column(
        "accessibility_findings",
        sa.Column("walking_travel_time_min", sa.Float, nullable=True),
    )


def downgrade() -> None:
    op.drop_column("accessibility_findings", "walking_travel_time_min")
    op.drop_column("accessibility_findings", "transit_travel_time_min")
