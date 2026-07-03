"""Remove agency_feeds.service_type (intracity/intercity belongs on routes only).

Revision ID: 0006
Revises: 0005
"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op

revision = "0006"
down_revision = "0005"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.drop_column("agency_feeds", "service_type")


def downgrade() -> None:
    op.add_column(
        "agency_feeds",
        sa.Column(
            "service_type",
            sa.String(20),
            nullable=False,
            server_default="intracity",
        ),
    )
    op.alter_column("agency_feeds", "service_type", server_default=None)
