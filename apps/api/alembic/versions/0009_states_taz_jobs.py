"""states, TAZ, async jobs, equity weight profiles, feed/catalog state_fips

Revision ID: 0009
Revises: 0008
Create Date: 2026-05-24
"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op
from geoalchemy2 import Geometry
from sqlalchemy.dialects import postgresql

revision = "0009"
down_revision = "0008"
branch_labels = None
depends_on = None


US_STATE_SEED: list[tuple[str, str, str]] = [
    ("AL", "01", "Alabama"),
    ("AK", "02", "Alaska"),
    ("AZ", "04", "Arizona"),
    ("AR", "05", "Arkansas"),
    ("CA", "06", "California"),
    ("CO", "08", "Colorado"),
    ("CT", "09", "Connecticut"),
    ("DE", "10", "Delaware"),
    ("DC", "11", "District of Columbia"),
    ("FL", "12", "Florida"),
    ("GA", "13", "Georgia"),
    ("HI", "15", "Hawaii"),
    ("ID", "16", "Idaho"),
    ("IL", "17", "Illinois"),
    ("IN", "18", "Indiana"),
    ("IA", "19", "Iowa"),
    ("KS", "20", "Kansas"),
    ("KY", "21", "Kentucky"),
    ("LA", "22", "Louisiana"),
    ("ME", "23", "Maine"),
    ("MD", "24", "Maryland"),
    ("MA", "25", "Massachusetts"),
    ("MI", "26", "Michigan"),
    ("MN", "27", "Minnesota"),
    ("MS", "28", "Mississippi"),
    ("MO", "29", "Missouri"),
    ("MT", "30", "Montana"),
    ("NE", "31", "Nebraska"),
    ("NV", "32", "Nevada"),
    ("NH", "33", "New Hampshire"),
    ("NJ", "34", "New Jersey"),
    ("NM", "35", "New Mexico"),
    ("NY", "36", "New York"),
    ("NC", "37", "North Carolina"),
    ("ND", "38", "North Dakota"),
    ("OH", "39", "Ohio"),
    ("OK", "40", "Oklahoma"),
    ("OR", "41", "Oregon"),
    ("PA", "42", "Pennsylvania"),
    ("RI", "44", "Rhode Island"),
    ("SC", "45", "South Carolina"),
    ("SD", "46", "South Dakota"),
    ("TN", "47", "Tennessee"),
    ("TX", "48", "Texas"),
    ("UT", "49", "Utah"),
    ("VT", "50", "Vermont"),
    ("VA", "51", "Virginia"),
    ("WA", "53", "Washington"),
    ("WV", "54", "West Virginia"),
    ("WI", "55", "Wisconsin"),
    ("WY", "56", "Wyoming"),
]

DEFAULT_STATE_FIPS = "20"


def upgrade() -> None:
    op.create_table(
        "states",
        sa.Column("code", sa.String(2), primary_key=True),
        sa.Column("fips", sa.String(2), nullable=False, unique=True),
        sa.Column("name", sa.String(120), nullable=False),
        sa.Column("is_default", sa.Boolean, nullable=False, server_default=sa.false()),
        sa.Column(
            "bbox",
            Geometry(geometry_type="POLYGON", srid=4326, spatial_index=True),
            nullable=True,
        ),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.func.now(),
            nullable=False,
        ),
    )
    op.create_index("ix_states_fips", "states", ["fips"], unique=True)

    op.bulk_insert(
        sa.table(
            "states",
            sa.column("code", sa.String),
            sa.column("fips", sa.String),
            sa.column("name", sa.String),
            sa.column("is_default", sa.Boolean),
        ),
        [
            {
                "code": code,
                "fips": fips,
                "name": name,
                "is_default": fips == DEFAULT_STATE_FIPS,
            }
            for code, fips, name in US_STATE_SEED
        ],
    )

    op.add_column(
        "agency_feeds",
        sa.Column("state_fips", sa.String(2), nullable=True),
    )
    op.execute(
        f"UPDATE agency_feeds SET state_fips = '{DEFAULT_STATE_FIPS}' "
        "WHERE state_fips IS NULL"
    )
    op.alter_column("agency_feeds", "state_fips", nullable=False)
    op.create_foreign_key(
        "fk_agency_feeds_state_fips",
        "agency_feeds",
        "states",
        ["state_fips"],
        ["fips"],
        ondelete="RESTRICT",
    )
    op.create_index(
        "ix_agency_feeds_state_fips", "agency_feeds", ["state_fips"]
    )

    op.add_column(
        "agency_catalog_entries",
        sa.Column("state_fips", sa.String(2), nullable=True),
    )
    op.create_foreign_key(
        "fk_agency_catalog_state_fips",
        "agency_catalog_entries",
        "states",
        ["state_fips"],
        ["fips"],
        ondelete="SET NULL",
    )
    op.create_index(
        "ix_agency_catalog_state_fips",
        "agency_catalog_entries",
        ["state_fips"],
    )

    op.create_table(
        "taz_geographies",
        sa.Column("id", postgresql.UUID(as_uuid=True), primary_key=True),
        sa.Column("taz_id", sa.String(80), nullable=False),
        sa.Column("state_fips", sa.String(2), nullable=False),
        sa.Column("name", sa.String(400), nullable=True),
        sa.Column("vintage", sa.Integer, nullable=False),
        sa.Column("source", sa.String(80), nullable=False, server_default="arcgis"),
        sa.Column(
            "geom",
            Geometry(geometry_type="MULTIPOLYGON", srid=4326, spatial_index=True),
            nullable=True,
        ),
        sa.Column(
            "metadata_json", postgresql.JSONB, nullable=False, server_default="{}"
        ),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.func.now(),
            nullable=False,
        ),
        sa.ForeignKeyConstraint(
            ["state_fips"], ["states.fips"], ondelete="RESTRICT"
        ),
        sa.UniqueConstraint(
            "state_fips", "taz_id", "vintage", "source",
            name="uq_taz_state_taz_vintage_source",
        ),
    )
    op.create_index("ix_taz_geographies_state", "taz_geographies", ["state_fips"])
    op.create_index("ix_taz_geographies_taz", "taz_geographies", ["taz_id"])

    op.create_table(
        "async_jobs",
        sa.Column("id", postgresql.UUID(as_uuid=True), primary_key=True),
        sa.Column("kind", sa.String(60), nullable=False),
        sa.Column("status", sa.String(20), nullable=False, server_default="queued"),
        sa.Column("params", postgresql.JSONB, nullable=False, server_default="{}"),
        sa.Column("progress", postgresql.JSONB, nullable=False, server_default="{}"),
        sa.Column("result", postgresql.JSONB, nullable=False, server_default="{}"),
        sa.Column("error_log", sa.Text, nullable=True),
        sa.Column("attempts", sa.Integer, nullable=False, server_default="0"),
        sa.Column("max_attempts", sa.Integer, nullable=False, server_default="1"),
        sa.Column(
            "parent_job_id",
            postgresql.UUID(as_uuid=True),
            sa.ForeignKey("async_jobs.id", ondelete="SET NULL"),
            nullable=True,
        ),
        sa.Column(
            "child_job_ids", postgresql.JSONB, nullable=False, server_default="[]"
        ),
        sa.Column("scope", postgresql.JSONB, nullable=False, server_default="{}"),
        sa.Column(
            "started_at", sa.DateTime(timezone=True), nullable=True
        ),
        sa.Column(
            "finished_at", sa.DateTime(timezone=True), nullable=True
        ),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.func.now(),
            nullable=False,
        ),
        sa.Column(
            "updated_at",
            sa.DateTime(timezone=True),
            server_default=sa.func.now(),
            nullable=False,
        ),
    )
    op.create_index("ix_async_jobs_kind", "async_jobs", ["kind"])
    op.create_index("ix_async_jobs_status", "async_jobs", ["status"])
    op.create_index("ix_async_jobs_parent", "async_jobs", ["parent_job_id"])

    op.create_table(
        "equity_weight_profiles",
        sa.Column("id", postgresql.UUID(as_uuid=True), primary_key=True),
        sa.Column("state_fips", sa.String(2), nullable=False),
        sa.Column("county_fips", sa.String(5), nullable=True),
        sa.Column("name", sa.String(200), nullable=False),
        sa.Column(
            "status", sa.String(20), nullable=False, server_default="suggested"
        ),
        sa.Column("weights", postgresql.JSONB, nullable=False, server_default="{}"),
        sa.Column("rationale", sa.Text, nullable=True),
        sa.Column(
            "source_llm_run_id",
            postgresql.UUID(as_uuid=True),
            sa.ForeignKey("llm_insight_runs.id", ondelete="SET NULL"),
            nullable=True,
        ),
        sa.Column("applied_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.func.now(),
            nullable=False,
        ),
        sa.Column(
            "updated_at",
            sa.DateTime(timezone=True),
            server_default=sa.func.now(),
            nullable=False,
        ),
        sa.ForeignKeyConstraint(
            ["state_fips"], ["states.fips"], ondelete="RESTRICT"
        ),
    )
    op.create_index(
        "ix_equity_weight_profiles_state", "equity_weight_profiles", ["state_fips"]
    )
    op.create_index(
        "ix_equity_weight_profiles_county",
        "equity_weight_profiles",
        ["county_fips"],
    )


def downgrade() -> None:
    op.drop_index(
        "ix_equity_weight_profiles_county", table_name="equity_weight_profiles"
    )
    op.drop_index(
        "ix_equity_weight_profiles_state", table_name="equity_weight_profiles"
    )
    op.drop_table("equity_weight_profiles")

    op.drop_index("ix_async_jobs_parent", table_name="async_jobs")
    op.drop_index("ix_async_jobs_status", table_name="async_jobs")
    op.drop_index("ix_async_jobs_kind", table_name="async_jobs")
    op.drop_table("async_jobs")

    op.drop_index("ix_taz_geographies_taz", table_name="taz_geographies")
    op.drop_index("ix_taz_geographies_state", table_name="taz_geographies")
    op.drop_table("taz_geographies")

    op.drop_index("ix_agency_catalog_state_fips", table_name="agency_catalog_entries")
    op.drop_constraint(
        "fk_agency_catalog_state_fips", "agency_catalog_entries", type_="foreignkey"
    )
    op.drop_column("agency_catalog_entries", "state_fips")

    op.drop_index("ix_agency_feeds_state_fips", table_name="agency_feeds")
    op.drop_constraint(
        "fk_agency_feeds_state_fips", "agency_feeds", type_="foreignkey"
    )
    op.drop_column("agency_feeds", "state_fips")

    op.drop_index("ix_states_fips", table_name="states")
    op.drop_table("states")
