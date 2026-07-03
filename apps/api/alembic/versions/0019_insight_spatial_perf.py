"""Insight-run spatial performance: GiST indexes on route geometry + cached
county adjacency edges.

Revision ID: 0019
Revises: 0018
"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op

revision = "0019"
down_revision = "0018"
branch_labels = None
depends_on = None


_GIST_INDEXES = (
    ("ix_shapes_geom_gist", "shapes", "geom"),
    ("ix_canonical_routes_geom_gist", "canonical_routes", "geom"),
    ("ix_stops_geom_gist", "stops", "geom"),
)


def upgrade() -> None:
    for index_name, table, column in _GIST_INDEXES:
        op.execute(
            f"CREATE INDEX IF NOT EXISTS {index_name} "
            f"ON {table} USING GIST ({column})"
        )

    op.create_table(
        "county_adjacency_edges",
        sa.Column("state_fips", sa.String(length=2), nullable=False),
        sa.Column("county_a", sa.String(length=5), nullable=False),
        sa.Column("county_b", sa.String(length=5), nullable=False),
        sa.PrimaryKeyConstraint("state_fips", "county_a", "county_b"),
    )
    op.create_index(
        "ix_county_adjacency_edges_state",
        "county_adjacency_edges",
        ["state_fips"],
    )

    # Pre-populate adjacency from existing tract geometries (one row per
    # undirected edge, county_a < county_b) so insight runs read instead of
    # recomputing ST_Union + ST_Touches every time.
    op.execute(
        """
        INSERT INTO county_adjacency_edges (state_fips, county_a, county_b)
        WITH county_geom AS (
            SELECT cg.state_fips AS state_fips,
                   LEFT(cg.geoid, 5) AS county_fips,
                   ST_Union(cg.geom) AS geom
              FROM census_geographies cg
             WHERE cg.geo_type = 'tract'
               AND cg.geom IS NOT NULL
             GROUP BY cg.state_fips, LEFT(cg.geoid, 5)
        )
        SELECT a.state_fips, a.county_fips, b.county_fips
          FROM county_geom a
          JOIN county_geom b
            ON a.state_fips = b.state_fips
           AND a.county_fips < b.county_fips
           AND ST_Touches(a.geom, b.geom)
        ON CONFLICT DO NOTHING
        """
    )


def downgrade() -> None:
    op.drop_index("ix_county_adjacency_edges_state", table_name="county_adjacency_edges")
    op.drop_table("county_adjacency_edges")
    for index_name, table, _ in _GIST_INDEXES:
        op.execute(f"DROP INDEX IF EXISTS {index_name}")
