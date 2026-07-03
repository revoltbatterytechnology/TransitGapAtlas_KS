"""Alembic migration: PoC multi-tenant columns on run tables."""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision = "0015"
down_revision = "0014"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column(
        "organizations",
        sa.Column("default_state_fips", sa.String(2), nullable=True),
    )
    op.create_foreign_key(
        "fk_organizations_default_state_fips",
        "organizations",
        "states",
        ["default_state_fips"],
        ["fips"],
        ondelete="SET NULL",
    )

    for table in ("llm_insight_runs", "accessibility_runs", "async_jobs"):
        op.add_column(
            table,
            sa.Column(
                "organization_id",
                postgresql.UUID(as_uuid=True),
                sa.ForeignKey("organizations.id", ondelete="SET NULL"),
                nullable=True,
            ),
        )
        op.create_index(
            f"ix_{table}_organization_id",
            table,
            ["organization_id"],
        )


def downgrade() -> None:
    for table in ("async_jobs", "accessibility_runs", "llm_insight_runs"):
        op.drop_index(f"ix_{table}_organization_id", table_name=table)
        op.drop_column(table, "organization_id")

    op.drop_constraint(
        "fk_organizations_default_state_fips",
        "organizations",
        type_="foreignkey",
    )
    op.drop_column("organizations", "default_state_fips")
