"""demographics & equity

Revision ID: 0002
Revises: 0001
Create Date: 2026-05-08
"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op
from geoalchemy2 import Geometry
from sqlalchemy.dialects import postgresql

revision = "0002"
down_revision = "0001"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "census_geographies",
        sa.Column("id", postgresql.UUID(as_uuid=True), primary_key=True),
        sa.Column("geoid", sa.String(40), nullable=False),
        sa.Column("geo_type", sa.String(20), nullable=False),
        sa.Column("state_fips", sa.String(2), nullable=False, server_default="20"),
        sa.Column("name", sa.String(400), nullable=True),
        sa.Column("vintage", sa.Integer, nullable=False),
        sa.Column("geom", Geometry(geometry_type="MULTIPOLYGON", srid=4326, spatial_index=True), nullable=True),
        sa.UniqueConstraint("geoid", "geo_type", "vintage", name="uq_census_geo_geoid_type_vintage"),
    )
    op.create_index("ix_census_geographies_geoid", "census_geographies", ["geoid"])

    op.create_table(
        "census_indicators",
        sa.Column("id", postgresql.UUID(as_uuid=True), primary_key=True),
        sa.Column(
            "census_geography_id",
            postgresql.UUID(as_uuid=True),
            sa.ForeignKey("census_geographies.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column("vintage", sa.Integer, nullable=False),
        sa.Column("source", sa.String(60), nullable=False, server_default="acs5"),
        sa.Column("population", sa.BigInteger, nullable=True),
        sa.Column("population_density_km2", sa.Float, nullable=True),
        sa.Column("median_household_income", sa.Integer, nullable=True),
        sa.Column("pct_age_under_18", sa.Float, nullable=True),
        sa.Column("pct_age_18_64", sa.Float, nullable=True),
        sa.Column("pct_age_65_plus", sa.Float, nullable=True),
        sa.Column("pct_no_vehicle", sa.Float, nullable=True),
        sa.Column("pct_disability", sa.Float, nullable=True),
        sa.Column("pct_below_poverty", sa.Float, nullable=True),
        sa.Column("mobility_need_score", sa.Float, nullable=True),
        sa.Column("underserved_flag", sa.Boolean, nullable=False, server_default=sa.false()),
        sa.Column("raw", postgresql.JSONB, nullable=False, server_default="{}"),
        sa.UniqueConstraint(
            "census_geography_id",
            "vintage",
            "source",
            name="uq_census_indicator_geo_vintage_source",
        ),
    )
    op.create_index(
        "ix_census_indicators_census_geography_id",
        "census_indicators",
        ["census_geography_id"],
    )


def downgrade() -> None:
    op.drop_index("ix_census_indicators_census_geography_id", table_name="census_indicators")
    op.drop_table("census_indicators")
    op.drop_index("ix_census_geographies_geoid", table_name="census_geographies")
    op.drop_table("census_geographies")
