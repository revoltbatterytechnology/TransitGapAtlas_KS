from __future__ import annotations

import logging
import uuid

from sqlalchemy import func, select, text
from sqlalchemy.orm import Session

from app.db import models
from app.schemas.catalog import AgencyGeoCard
from app.services.census_ingest import ingest_state

logger = logging.getLogger(__name__)


_COMPUTE_SQL = text(
    """
    WITH stop_tracts AS (
        SELECT DISTINCT
               r.agency_id        AS agency_id,
               r.route_id         AS route_id,
               cg.geoid           AS tract_geoid,
               LEFT(cg.geoid, 5)  AS county_fips
          FROM stops s
          JOIN stop_times st
            ON st.feed_id = s.feed_id
           AND st.feed_import_id = s.feed_import_id
           AND st.stop_id = s.stop_id
          JOIN trips t
            ON t.feed_id = st.feed_id
           AND t.feed_import_id = st.feed_import_id
           AND t.trip_id = st.trip_id
          JOIN routes r
            ON r.feed_id = t.feed_id
           AND r.feed_import_id = t.feed_import_id
           AND r.route_id = t.route_id
          JOIN census_geographies cg
            ON cg.geo_type = 'tract'
           AND cg.vintage = :census_year
           AND cg.state_fips = :state_fips
           AND cg.geom IS NOT NULL
           AND ST_Intersects(s.geom, cg.geom)
         WHERE s.feed_import_id = :feed_import_id
           AND s.geom IS NOT NULL
           AND r.agency_id IS NOT NULL
    ),
    tract_rows AS (
        SELECT agency_id, 'tract' AS geo_type, tract_geoid AS geoid,
               COUNT(DISTINCT route_id) AS route_count
          FROM stop_tracts
         GROUP BY agency_id, tract_geoid
    ),
    county_rows AS (
        SELECT agency_id, 'county' AS geo_type, county_fips AS geoid,
               COUNT(DISTINCT route_id) AS route_count
          FROM stop_tracts
         GROUP BY agency_id, county_fips
    )
    SELECT agency_id, geo_type, geoid, route_count FROM tract_rows
    UNION ALL
    SELECT agency_id, geo_type, geoid, route_count FROM county_rows
    """
)


def _census_tracts_loaded(db: Session, *, state_fips: str, census_year: int) -> bool:
    count = db.scalar(
        select(func.count())
        .select_from(models.CensusGeography)
        .where(
            models.CensusGeography.geo_type == "tract",
            models.CensusGeography.vintage == census_year,
            models.CensusGeography.state_fips == state_fips,
            models.CensusGeography.geom.isnot(None),
        )
    )
    return bool(count)


def _build_snapshot(
    db: Session,
    *,
    feed_import_id: uuid.UUID,
    census_year: int,
    state_fips: str,
) -> models.AgencyGeoSnapshot:
    if not _census_tracts_loaded(db, state_fips=state_fips, census_year=census_year):
        logger.info(
            "agency_geo: census tracts missing for state=%s vintage=%s; ingesting",
            state_fips,
            census_year,
        )
        ingest_state(state_fips=state_fips, vintage=census_year, include_geometry=True)

    rows = db.execute(
        _COMPUTE_SQL,
        {
            "feed_import_id": str(feed_import_id),
            "census_year": census_year,
            "state_fips": state_fips,
        },
    ).all()

    snapshot = models.AgencyGeoSnapshot(
        feed_import_id=feed_import_id,
        census_year=census_year,
        state_fips=state_fips,
    )
    db.add(snapshot)
    db.flush()

    if rows:
        db.bulk_insert_mappings(
            models.AgencyGeography,
            [
                {
                    "id": uuid.uuid4(),
                    "snapshot_id": snapshot.id,
                    "agency_id": row.agency_id,
                    "geo_type": row.geo_type,
                    "geoid": row.geoid,
                    "route_count": int(row.route_count or 0),
                }
                for row in rows
            ],
        )

    snapshot.route_count_total = db.scalar(
        select(func.count(func.distinct(models.Route.route_id))).where(
            models.Route.feed_import_id == feed_import_id,
            models.Route.agency_id.isnot(None),
        )
    )
    db.commit()
    db.refresh(snapshot)
    return snapshot


def _load_cards(
    db: Session,
    snapshot: models.AgencyGeoSnapshot,
    *,
    county_fips: str | None,
    tract_geoid: str | None,
    cache_hit: bool,
) -> list[AgencyGeoCard]:
    geo_rows = db.execute(
        select(
            models.AgencyGeography.agency_id,
            models.AgencyGeography.geo_type,
            models.AgencyGeography.geoid,
            models.AgencyGeography.route_count,
            models.Agency.name,
            models.Agency.gtfs_agency_id,
            models.Agency.feed_id,
        )
        .join(models.Agency, models.Agency.id == models.AgencyGeography.agency_id)
        .where(models.AgencyGeography.snapshot_id == snapshot.id)
    ).all()

    matching_agencies: set[uuid.UUID] = set()
    for row in geo_rows:
        if county_fips and row.geo_type == "county" and row.geoid == county_fips:
            matching_agencies.add(row.agency_id)
        if tract_geoid and row.geo_type == "tract" and row.geoid == tract_geoid:
            matching_agencies.add(row.agency_id)
    has_filter = bool(county_fips or tract_geoid)

    total_counts = {
        agency_id: int(cnt or 0)
        for agency_id, cnt in db.execute(
            select(models.Route.agency_id, func.count(func.distinct(models.Route.route_id)))
            .where(
                models.Route.feed_import_id == snapshot.feed_import_id,
                models.Route.agency_id.isnot(None),
            )
            .group_by(models.Route.agency_id)
        ).all()
    }

    feed_import = db.get(models.FeedImport, snapshot.feed_import_id)
    feed_info = None
    import_status = None
    if feed_import is not None:
        import_status = feed_import.status
        meta = feed_import.metadata_json or {}
        feed_info = meta.get("feed_info")

    by_agency: dict[uuid.UUID, dict] = {}
    for row in geo_rows:
        if has_filter and row.agency_id not in matching_agencies:
            continue
        entry = by_agency.setdefault(
            row.agency_id,
            {
                "name": row.name,
                "gtfs_agency_id": row.gtfs_agency_id,
                "feed_id": row.feed_id,
                "counties": {},
                "tracts": {},
            },
        )
        if row.geo_type == "county":
            entry["counties"][row.geoid] = int(row.route_count or 0)
        elif row.geo_type == "tract":
            entry["tracts"][row.geoid] = int(row.route_count or 0)

    cards: list[AgencyGeoCard] = []
    for agency_id, entry in by_agency.items():
        counties = entry["counties"]
        tracts = entry["tracts"]
        tract_geoids = sorted(tracts)
        if county_fips:
            route_count = counties.get(county_fips, 0)
            tract_geoids = [g for g in tract_geoids if g.startswith(county_fips)]
        elif tract_geoid:
            route_count = tracts.get(tract_geoid, 0)
        else:
            route_count = total_counts.get(agency_id, max(counties.values(), default=0))
        cards.append(
            AgencyGeoCard(
                id=agency_id,
                name=entry["name"],
                gtfs_agency_id=entry["gtfs_agency_id"],
                feed_id=entry["feed_id"],
                feed_import_id=snapshot.feed_import_id,
                census_year=snapshot.census_year,
                route_count=route_count,
                counties_served=sorted(counties),
                tracts_served=tract_geoids,
                latest_import_status=import_status,
                computed_at=snapshot.computed_at,
                cache_hit=cache_hit,
                feed_info=feed_info,
            )
        )

    cards.sort(key=lambda c: (-c.route_count, c.name.lower()))
    return cards


def get_or_build_agency_geo(
    db: Session,
    *,
    feed_import_id: uuid.UUID,
    census_year: int,
    state_fips: str,
    county_fips: str | None = None,
    tract_geoid: str | None = None,
) -> list[AgencyGeoCard]:
    snapshot = db.scalar(
        select(models.AgencyGeoSnapshot).where(
            models.AgencyGeoSnapshot.feed_import_id == feed_import_id,
            models.AgencyGeoSnapshot.census_year == census_year,
        )
    )
    cache_hit = snapshot is not None
    if snapshot is None:
        snapshot = _build_snapshot(
            db,
            feed_import_id=feed_import_id,
            census_year=census_year,
            state_fips=state_fips,
        )
    return _load_cards(
        db,
        snapshot,
        county_fips=county_fips,
        tract_geoid=tract_geoid,
        cache_hit=cache_hit,
    )
