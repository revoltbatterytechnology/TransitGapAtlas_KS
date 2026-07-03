"""unique (fastsim_run_id, route_id) on route_energy_results

Revision ID: 0008
Revises: 0007
Create Date: 2026-05-14
"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op

revision = "0008"
down_revision = "0007"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute(
        sa.text(
            """
            DELETE FROM route_energy_results r
            WHERE EXISTS (
              SELECT 1 FROM route_energy_results r2
              WHERE r2.fastsim_run_id = r.fastsim_run_id
                AND r2.route_id = r.route_id
                AND r2.id < r.id
            )
            """
        )
    )
    op.drop_index("ix_route_energy_run_route", table_name="route_energy_results")
    op.create_unique_constraint(
        "uq_route_energy_results_run_route",
        "route_energy_results",
        ["fastsim_run_id", "route_id"],
    )


def downgrade() -> None:
    op.drop_constraint("uq_route_energy_results_run_route", "route_energy_results", type_="unique")
    op.create_index(
        "ix_route_energy_run_route",
        "route_energy_results",
        ["fastsim_run_id", "route_id"],
    )
