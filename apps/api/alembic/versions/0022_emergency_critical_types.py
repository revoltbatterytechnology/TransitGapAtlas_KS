"""Split emergency critical rows into police, fire_station, ambulance_station.

Revision ID: 0022
Revises: 0021
Create Date: 2026-06-18
"""

from __future__ import annotations

from alembic import op

revision = "0022"
down_revision = "0021"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute(
        """
        UPDATE critical_infrastructure
           SET type = metadata_json->>'amenity'
         WHERE type = 'emergency'
           AND metadata_json->>'amenity' IN ('police', 'fire_station')
        """
    )
    op.execute(
        """
        UPDATE critical_infrastructure
           SET type = 'ambulance_station'
         WHERE type = 'emergency'
           AND (
             metadata_json->>'emergency' = 'ambulance_station'
             OR metadata_json->>'amenity' = 'ambulance_station'
           )
        """
    )
    op.execute("DELETE FROM critical_infrastructure WHERE type = 'other_critical'")
    op.execute(
        """
        UPDATE destinations
           SET type = 'ambulance_station'
         WHERE type = 'health_social'
           AND metadata_json->>'amenity' = 'ambulance_station'
        """
    )
    # Rows updated above still live in destinations; move them if a matching
    # critical row does not already exist for the same OSM external_id.
    op.execute(
        """
        INSERT INTO critical_infrastructure (
            id, state_fips, type, name, lat, lon, priority, source, external_id, geom, metadata_json
        )
        SELECT
            uuid_generate_v4(),
            d.state_fips,
            'ambulance_station',
            d.name,
            d.lat,
            d.lon,
            3,
            d.source,
            d.external_id,
            d.geom,
            d.metadata_json
          FROM destinations d
         WHERE d.type = 'ambulance_station'
           AND NOT EXISTS (
             SELECT 1
               FROM critical_infrastructure ci
              WHERE ci.state_fips = d.state_fips
                AND ci.source = d.source
                AND ci.external_id = d.external_id
           )
        """
    )
    op.execute("DELETE FROM destinations WHERE type = 'ambulance_station'")


def downgrade() -> None:
    op.execute(
        """
        UPDATE critical_infrastructure
           SET type = 'emergency'
         WHERE type IN ('police', 'fire_station', 'ambulance_station')
        """
    )
