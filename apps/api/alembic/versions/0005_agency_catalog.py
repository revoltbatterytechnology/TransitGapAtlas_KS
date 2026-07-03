"""Agency catalog entries (CSV operators) separate from GTFS feeds.

Revision ID: 0005
Revises: 0004
"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision = "0005"
down_revision = "0004"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "agency_catalog_entries",
        sa.Column("id", postgresql.UUID(as_uuid=True), primary_key=True),
        sa.Column("name", sa.String(400), nullable=False),
        sa.Column("data_source", sa.String(120), nullable=True),
        sa.Column("source_date_note", sa.String(200), nullable=True),
        sa.Column("download_date_note", sa.String(200), nullable=True),
        sa.Column("catalog_url", sa.Text(), nullable=True),
        sa.Column(
            "agency_feed_id",
            postgresql.UUID(as_uuid=True),
            sa.ForeignKey("agency_feeds.id", ondelete="SET NULL"),
            nullable=True,
        ),
        sa.Column("metadata_json", postgresql.JSONB, nullable=False, server_default="{}"),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.Column(
            "updated_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
    )
    op.create_index("ix_agency_catalog_entries_name", "agency_catalog_entries", ["name"])
    op.create_index(
        "ix_agency_catalog_entries_agency_feed_id",
        "agency_catalog_entries",
        ["agency_feed_id"],
    )


def downgrade() -> None:
    op.drop_index("ix_agency_catalog_entries_agency_feed_id", table_name="agency_catalog_entries")
    op.drop_index("ix_agency_catalog_entries_name", table_name="agency_catalog_entries")
    op.drop_table("agency_catalog_entries")
