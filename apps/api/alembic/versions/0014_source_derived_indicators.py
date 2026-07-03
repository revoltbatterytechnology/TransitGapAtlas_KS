"""Source/derived census refactor, health_indicators, tract_metrics, analysis_runs.state_fips

Revision ID: 0014
"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision = "0014"
down_revision = "0013"
branch_labels = None
depends_on = None


def upgrade() -> None:
    # analysis_runs.state_fips denormalized from params
    op.add_column(
        "analysis_runs",
        sa.Column("state_fips", sa.String(2), nullable=True),
    )
    op.execute(
        """
        UPDATE analysis_runs
           SET state_fips = params->>'state_fips'
         WHERE params->>'state_fips' IS NOT NULL
        """
    )
    op.create_index("ix_analysis_runs_state_fips", "analysis_runs", ["state_fips"])

    # census_indicators: rename source columns, add source counts, scope, metadata
    op.alter_column("census_indicators", "population", new_column_name="population_count")
    op.alter_column(
        "census_indicators",
        "median_household_income",
        new_column_name="median_household_income_usd",
    )
    op.alter_column(
        "census_indicators",
        "population_density_km2",
        new_column_name="population_density_per_km2",
    )
    op.alter_column("census_indicators", "raw", new_column_name="source_payload")
    op.alter_column(
        "census_indicators",
        "source_payload",
        nullable=True,
        server_default=None,
    )

    op.add_column(
        "census_indicators",
        sa.Column("state_fips", sa.String(2), nullable=True),
    )
    op.add_column(
        "census_indicators",
        sa.Column("below_poverty_count", sa.BigInteger(), nullable=True),
    )
    op.add_column(
        "census_indicators",
        sa.Column("poverty_universe_count", sa.BigInteger(), nullable=True),
    )
    op.add_column(
        "census_indicators",
        sa.Column("households_no_vehicle_count", sa.BigInteger(), nullable=True),
    )
    op.add_column(
        "census_indicators",
        sa.Column("households_total_count", sa.BigInteger(), nullable=True),
    )
    op.add_column(
        "census_indicators",
        sa.Column("population_under_18_count", sa.BigInteger(), nullable=True),
    )
    op.add_column(
        "census_indicators",
        sa.Column("population_65_plus_count", sa.BigInteger(), nullable=True),
    )
    op.add_column(
        "census_indicators",
        sa.Column("population_with_disability_count", sa.BigInteger(), nullable=True),
    )
    op.add_column(
        "census_indicators",
        sa.Column("disability_universe_count", sa.BigInteger(), nullable=True),
    )
    op.add_column(
        "census_indicators",
        sa.Column("source_ingested_at", sa.DateTime(timezone=True), nullable=True),
    )
    op.add_column(
        "census_indicators",
        sa.Column("derived_at", sa.DateTime(timezone=True), nullable=True),
    )

    # rename derived pct columns
    op.alter_column(
        "census_indicators", "pct_age_under_18", new_column_name="pct_population_under_18"
    )
    op.alter_column(
        "census_indicators", "pct_age_65_plus", new_column_name="pct_population_65_plus"
    )
    op.alter_column(
        "census_indicators", "pct_age_18_64", new_column_name="pct_population_18_64"
    )
    op.alter_column(
        "census_indicators", "pct_no_vehicle", new_column_name="pct_households_no_vehicle"
    )
    op.alter_column(
        "census_indicators", "pct_disability", new_column_name="pct_population_with_disability"
    )

    op.execute(
        """
        UPDATE census_indicators ci
           SET state_fips = cg.state_fips
          FROM census_geographies cg
         WHERE ci.census_geography_id = cg.id
           AND ci.state_fips IS NULL
        """
    )

    # backfill source counts from source_payload JSONB where present
    op.execute(
        """
        UPDATE census_indicators
           SET below_poverty_count = (source_payload->>'below_poverty')::bigint,
               poverty_universe_count = (source_payload->>'poverty_universe')::bigint,
               households_no_vehicle_count = (source_payload->>'households_no_vehicle')::bigint,
               households_total_count = (source_payload->>'households_total')::bigint
         WHERE source_payload IS NOT NULL
           AND source_payload != '{}'::jsonb
        """
    )

    op.create_index("ix_census_indicators_state_fips", "census_indicators", ["state_fips"])

    # health_indicators (CDC PLACES)
    op.create_table(
        "health_indicators",
        sa.Column("id", postgresql.UUID(as_uuid=True), primary_key=True),
        sa.Column(
            "census_geography_id",
            postgresql.UUID(as_uuid=True),
            sa.ForeignKey("census_geographies.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column("state_fips", sa.String(2), nullable=False),
        sa.Column("vintage", sa.Integer(), nullable=False),
        sa.Column("source", sa.String(60), nullable=False, server_default="cdc_places"),
        sa.Column("places_release_year", sa.Integer(), nullable=True),
        sa.Column("places_data_version", sa.String(120), nullable=True),
        sa.Column("adult_diabetes_prevalence_pct", sa.Float(), nullable=True),
        sa.Column("adult_obesity_prevalence_pct", sa.Float(), nullable=True),
        sa.Column("adult_high_blood_pressure_prevalence_pct", sa.Float(), nullable=True),
        sa.Column("adult_no_health_insurance_prevalence_pct", sa.Float(), nullable=True),
        sa.Column("adult_disability_prevalence_pct", sa.Float(), nullable=True),
        sa.Column("adult_frequent_mental_distress_prevalence_pct", sa.Float(), nullable=True),
        sa.Column("adult_diabetes_prevalence_ratio", sa.Float(), nullable=True),
        sa.Column("adult_obesity_prevalence_ratio", sa.Float(), nullable=True),
        sa.Column("adult_high_blood_pressure_prevalence_ratio", sa.Float(), nullable=True),
        sa.Column("adult_no_health_insurance_prevalence_ratio", sa.Float(), nullable=True),
        sa.Column("adult_disability_prevalence_ratio", sa.Float(), nullable=True),
        sa.Column("adult_frequent_mental_distress_prevalence_ratio", sa.Float(), nullable=True),
        sa.Column("health_burden_score", sa.Float(), nullable=True),
        sa.Column("source_payload", postgresql.JSONB(), nullable=True),
        sa.Column("source_ingested_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("derived_at", sa.DateTime(timezone=True), nullable=True),
        sa.UniqueConstraint(
            "census_geography_id",
            "vintage",
            "source",
            name="uq_health_indicator_geo_vintage_source",
        ),
    )
    op.create_index("ix_health_indicators_state_fips", "health_indicators", ["state_fips"])

    # tract_metrics
    op.create_table(
        "tract_metrics",
        sa.Column("id", postgresql.UUID(as_uuid=True), primary_key=True),
        sa.Column("state_fips", sa.String(2), nullable=False),
        sa.Column("geoid", sa.String(40), nullable=False),
        sa.Column(
            "analysis_run_id",
            postgresql.UUID(as_uuid=True),
            sa.ForeignKey("analysis_runs.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column("accessibility_run_id", postgresql.UUID(as_uuid=True), nullable=True),
        sa.Column("feed_import_id", postgresql.UUID(as_uuid=True), nullable=True),
        sa.Column("demographics_vintage", sa.Integer(), nullable=True),
        sa.Column("stops_in_tract_count", sa.Integer(), nullable=True),
        sa.Column("routes_serving_tract_count", sa.Integer(), nullable=True),
        sa.Column("active_routes_count", sa.Integer(), nullable=True),
        sa.Column("weekday_trip_departures_count", sa.Integer(), nullable=True),
        sa.Column("population_in_tract_count", sa.BigInteger(), nullable=True),
        sa.Column("population_within_500m_count", sa.BigInteger(), nullable=True),
        sa.Column("nearest_stop_distance_m", sa.Float(), nullable=True),
        sa.Column("nearest_stop_distance_km", sa.Float(), nullable=True),
        sa.Column("jobs_reachable_count", sa.BigInteger(), nullable=True),
        sa.Column("jobs_total_in_scope_count", sa.BigInteger(), nullable=True),
        sa.Column("frequency_by_dow_hour", postgresql.JSONB(), nullable=True),
        sa.Column("source_computed_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("coverage_500m_pct", sa.Float(), nullable=True),
        sa.Column("avg_headway_min", sa.Float(), nullable=True),
        sa.Column("frequency_score", sa.Float(), nullable=True),
        sa.Column("coverage_score", sa.Float(), nullable=True),
        sa.Column("connectivity_score", sa.Float(), nullable=True),
        sa.Column("population_need_index", sa.Float(), nullable=True),
        sa.Column("first_last_mile_km", sa.Float(), nullable=True),
        sa.Column("derived_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("derive_version", sa.String(40), nullable=True),
        sa.UniqueConstraint(
            "state_fips",
            "geoid",
            "analysis_run_id",
            name="uq_tract_metrics_state_geoid_run",
        ),
    )
    op.create_index("ix_tract_metrics_state_fips", "tract_metrics", ["state_fips"])
    op.create_index("ix_tract_metrics_analysis_run", "tract_metrics", ["analysis_run_id"])


def downgrade() -> None:
    op.drop_table("tract_metrics")
    op.drop_table("health_indicators")

    op.drop_index("ix_census_indicators_state_fips", table_name="census_indicators")
    op.drop_column("census_indicators", "derived_at")
    op.drop_column("census_indicators", "source_ingested_at")
    op.drop_column("census_indicators", "disability_universe_count")
    op.drop_column("census_indicators", "population_with_disability_count")
    op.drop_column("census_indicators", "population_65_plus_count")
    op.drop_column("census_indicators", "population_under_18_count")
    op.drop_column("census_indicators", "households_total_count")
    op.drop_column("census_indicators", "households_no_vehicle_count")
    op.drop_column("census_indicators", "poverty_universe_count")
    op.drop_column("census_indicators", "below_poverty_count")
    op.drop_column("census_indicators", "state_fips")

    op.alter_column(
        "census_indicators", "pct_population_with_disability", new_column_name="pct_disability"
    )
    op.alter_column(
        "census_indicators", "pct_households_no_vehicle", new_column_name="pct_no_vehicle"
    )
    op.alter_column(
        "census_indicators", "pct_population_18_64", new_column_name="pct_age_18_64"
    )
    op.alter_column(
        "census_indicators", "pct_population_65_plus", new_column_name="pct_age_65_plus"
    )
    op.alter_column(
        "census_indicators", "pct_population_under_18", new_column_name="pct_age_under_18"
    )
    op.alter_column("census_indicators", "source_payload", new_column_name="raw")
    op.alter_column(
        "census_indicators",
        "population_density_per_km2",
        new_column_name="population_density_km2",
    )
    op.alter_column(
        "census_indicators",
        "median_household_income_usd",
        new_column_name="median_household_income",
    )
    op.alter_column("census_indicators", "population_count", new_column_name="population")

    op.drop_index("ix_analysis_runs_state_fips", table_name="analysis_runs")
    op.drop_column("analysis_runs", "state_fips")
