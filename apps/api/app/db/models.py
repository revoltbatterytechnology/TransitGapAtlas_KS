"""SQLAlchemy ORM models for the Transit PoC.

Layered to mirror the plan:
  1. Tenancy (organizations, users)
  2. Feeds & ingestion
  3. GTFS core
  4. Demographics & equity
  5. Analytics (gap / coverage)
  6. Energy (FASTSim)
  7. AI outputs
"""

from __future__ import annotations

import uuid
from datetime import datetime, time

from geoalchemy2 import Geometry
from sqlalchemy import (
    BigInteger,
    Boolean,
    Date,
    DateTime,
    Float,
    ForeignKey,
    Index,
    Integer,
    Numeric,
    String,
    Text,
    Time,
    UniqueConstraint,
    func,
)
from sqlalchemy.dialects.postgresql import JSONB, UUID
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.db.session import Base


def _uuid_pk() -> Mapped[uuid.UUID]:
    return mapped_column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)


def _created_at() -> Mapped[datetime]:
    return mapped_column(DateTime(timezone=True), server_default=func.now(), nullable=False)


def _updated_at() -> Mapped[datetime]:
    return mapped_column(
        DateTime(timezone=True),
        server_default=func.now(),
        onupdate=func.now(),
        nullable=False,
    )


# ---------------------------------------------------------------------------
# 0. Geography reference
# ---------------------------------------------------------------------------


class State(Base):
    """US states + DC. ``code`` is the USPS 2-letter abbreviation (PK)."""

    __tablename__ = "states"

    code: Mapped[str] = mapped_column(String(2), primary_key=True)
    fips: Mapped[str] = mapped_column(String(2), nullable=False, unique=True, index=True)
    name: Mapped[str] = mapped_column(String(120), nullable=False)
    is_default: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    bbox: Mapped[str | None] = mapped_column(
        Geometry(geometry_type="POLYGON", srid=4326, spatial_index=True), nullable=True
    )
    created_at: Mapped[datetime] = _created_at()


# ---------------------------------------------------------------------------
# 1. Tenancy
# ---------------------------------------------------------------------------


class Organization(Base):
    __tablename__ = "organizations"

    id: Mapped[uuid.UUID] = _uuid_pk()
    name: Mapped[str] = mapped_column(String(200), nullable=False)
    slug: Mapped[str] = mapped_column(String(120), nullable=False, unique=True)
    default_state_fips: Mapped[str | None] = mapped_column(
        String(2),
        ForeignKey("states.fips", ondelete="SET NULL"),
        nullable=True,
    )
    created_at: Mapped[datetime] = _created_at()
    updated_at: Mapped[datetime] = _updated_at()


class AppSetting(Base):
    """Global key/value application settings (JSON).

    Single-tenant PoC store for user-tunable settings that must survive across
    browsers/devices and be readable server-side — currently the saved
    gap-analysis filters consumed by the post-import auto-analysis chain.
    """

    __tablename__ = "app_settings"

    key: Mapped[str] = mapped_column(String(80), primary_key=True)
    value: Mapped[dict] = mapped_column(JSONB, nullable=False, default=dict)
    updated_at: Mapped[datetime] = _updated_at()


class User(Base):
    __tablename__ = "users"

    id: Mapped[uuid.UUID] = _uuid_pk()
    organization_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("organizations.id", ondelete="SET NULL"), nullable=True
    )
    email: Mapped[str] = mapped_column(String(320), nullable=False, unique=True)
    external_subject_id: Mapped[str | None] = mapped_column(String(200), nullable=True)
    role: Mapped[str] = mapped_column(String(40), nullable=False, default="planner")
    created_at: Mapped[datetime] = _created_at()
    updated_at: Mapped[datetime] = _updated_at()


# ---------------------------------------------------------------------------
# 2. Feeds & ingestion
# ---------------------------------------------------------------------------


class Agency(Base):
    __tablename__ = "agencies"

    id: Mapped[uuid.UUID] = _uuid_pk()
    name: Mapped[str] = mapped_column(String(400), nullable=False)
    data_source: Mapped[str | None] = mapped_column(String(120), nullable=True)
    source_date_note: Mapped[str | None] = mapped_column(String(200), nullable=True)
    download_date_note: Mapped[str | None] = mapped_column(String(200), nullable=True)
    catalog_url: Mapped[str | None] = mapped_column(Text, nullable=True)
    feed_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("feeds.id", ondelete="SET NULL"), nullable=True, index=True
    )
    gtfs_agency_id: Mapped[str | None] = mapped_column(String(200), nullable=True, index=True)
    state_fips: Mapped[str | None] = mapped_column(
        String(2),
        ForeignKey("states.fips", ondelete="SET NULL"),
        nullable=True,
        index=True,
    )
    metadata_json: Mapped[dict] = mapped_column(JSONB, nullable=False, default=dict)
    created_at: Mapped[datetime] = _created_at()
    updated_at: Mapped[datetime] = _updated_at()


class Feed(Base):
    """A registered GTFS feed source (one per Kansas agency / system)."""

    __tablename__ = "feeds"

    id: Mapped[uuid.UUID] = _uuid_pk()
    organization_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("organizations.id", ondelete="SET NULL"), nullable=True
    )
    name: Mapped[str] = mapped_column(String(200), nullable=False)
    short_name: Mapped[str | None] = mapped_column(String(50), nullable=True)
    state_fips: Mapped[str] = mapped_column(
        String(2),
        ForeignKey("states.fips", ondelete="RESTRICT"),
        nullable=False,
        index=True,
    )
    gtfs_url: Mapped[str | None] = mapped_column(Text, nullable=True)
    license_notes: Mapped[str | None] = mapped_column(Text, nullable=True)
    contact_email: Mapped[str | None] = mapped_column(String(320), nullable=True)
    is_active: Mapped[bool] = mapped_column(Boolean, nullable=False, default=True)
    created_at: Mapped[datetime] = _created_at()
    updated_at: Mapped[datetime] = _updated_at()

    imports: Mapped[list[FeedImport]] = relationship(back_populates="feed", cascade="all, delete-orphan")


class FeedImport(Base):
    """A single GTFS ZIP ingestion attempt."""

    __tablename__ = "feed_imports"

    id: Mapped[uuid.UUID] = _uuid_pk()
    feed_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("feeds.id", ondelete="CASCADE"), nullable=False
    )
    source_uri: Mapped[str | None] = mapped_column(Text, nullable=True)
    storage_uri: Mapped[str | None] = mapped_column(Text, nullable=True)
    checksum: Mapped[str | None] = mapped_column(String(128), nullable=True)
    feed_start_date: Mapped[datetime | None] = mapped_column(Date, nullable=True)
    feed_end_date: Mapped[datetime | None] = mapped_column(Date, nullable=True)
    bbox: Mapped[str | None] = mapped_column(
        Geometry(geometry_type="POLYGON", srid=4326, spatial_index=True), nullable=True
    )
    status: Mapped[str] = mapped_column(String(40), nullable=False, default="pending")
    error_log: Mapped[str | None] = mapped_column(Text, nullable=True)
    metadata_json: Mapped[dict] = mapped_column(JSONB, nullable=False, default=dict)
    imported_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    created_at: Mapped[datetime] = _created_at()
    updated_at: Mapped[datetime] = _updated_at()

    feed: Mapped[Feed] = relationship(back_populates="imports")


class AgencyGeoSnapshot(Base):
    __tablename__ = "agency_geo_snapshots"
    __table_args__ = (
        UniqueConstraint(
            "feed_import_id", "census_year", name="uq_agency_geo_snapshots_import_year"
        ),
    )

    id: Mapped[uuid.UUID] = _uuid_pk()
    feed_import_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("feed_imports.id", ondelete="CASCADE"), nullable=False
    )
    census_year: Mapped[int] = mapped_column(Integer, nullable=False)
    state_fips: Mapped[str] = mapped_column(String(2), nullable=False)
    computed_at: Mapped[datetime] = _created_at()
    route_count_total: Mapped[int | None] = mapped_column(Integer, nullable=True)

    geographies: Mapped[list[AgencyGeography]] = relationship(
        back_populates="snapshot", cascade="all, delete-orphan"
    )


class AgencyGeography(Base):
    __tablename__ = "agency_geographies"
    __table_args__ = (
        UniqueConstraint(
            "snapshot_id",
            "agency_id",
            "geo_type",
            "geoid",
            name="uq_agency_geographies_snapshot_agency_geo",
        ),
        Index("ix_agency_geographies_snapshot_id", "snapshot_id"),
        Index("ix_agency_geographies_agency_id", "agency_id"),
        Index("ix_agency_geographies_geoid", "geoid"),
    )

    id: Mapped[uuid.UUID] = _uuid_pk()
    snapshot_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("agency_geo_snapshots.id", ondelete="CASCADE"), nullable=False
    )
    agency_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("agencies.id", ondelete="CASCADE"), nullable=False
    )
    geo_type: Mapped[str] = mapped_column(String(20), nullable=False)
    geoid: Mapped[str] = mapped_column(String(40), nullable=False)
    route_count: Mapped[int | None] = mapped_column(Integer, nullable=True)

    snapshot: Mapped[AgencyGeoSnapshot] = relationship(back_populates="geographies")


class Poi(Base):
    """Normalized point features (stops, facilities, intercity stops) for mapping."""

    __tablename__ = "pois"
    __table_args__ = (Index("ix_pois_feed_import", "feed_import_id"),)

    id: Mapped[uuid.UUID] = _uuid_pk()
    feed_import_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("feed_imports.id", ondelete="CASCADE"), nullable=False
    )
    source_layer: Mapped[str] = mapped_column(String(120), nullable=False)
    external_id: Mapped[str | None] = mapped_column(String(240), nullable=True)
    name: Mapped[str | None] = mapped_column(String(500), nullable=True)
    geom: Mapped[str | None] = mapped_column(
        Geometry(geometry_type="POINT", srid=4326, spatial_index=True), nullable=True
    )
    normalized: Mapped[dict] = mapped_column(JSONB, nullable=False, default=dict)
    semantic: Mapped[dict] = mapped_column(JSONB, nullable=False, default=dict)
    created_at: Mapped[datetime] = _created_at()


class CensusArea(Base):
    """Pipeline copy of census polygons (tract scope) intersecting the service area."""

    __tablename__ = "census_areas"
    __table_args__ = (
        UniqueConstraint(
            "feed_import_id", "geoid", "vintage", name="uq_census_areas_import_geoid_vintage"
        ),
        Index("ix_census_areas_feed_import", "feed_import_id"),
    )

    id: Mapped[uuid.UUID] = _uuid_pk()
    feed_import_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("feed_imports.id", ondelete="CASCADE"), nullable=False
    )
    geoid: Mapped[str] = mapped_column(String(40), nullable=False)
    vintage: Mapped[int] = mapped_column(Integer, nullable=False)
    name: Mapped[str | None] = mapped_column(String(400), nullable=True)
    geom: Mapped[str | None] = mapped_column(
        Geometry(geometry_type="MULTIPOLYGON", srid=4326, spatial_index=True), nullable=True
    )
    normalized: Mapped[dict] = mapped_column(JSONB, nullable=False, default=dict)
    semantic: Mapped[dict] = mapped_column(JSONB, nullable=False, default=dict)
    created_at: Mapped[datetime] = _created_at()


class CanonicalRoute(Base):
    """Non-GTFS or supplementary route alignments (e.g. BTS ICBA polylines)."""

    __tablename__ = "canonical_routes"
    __table_args__ = (Index("ix_canonical_routes_feed_import", "feed_import_id"),)

    id: Mapped[uuid.UUID] = _uuid_pk()
    feed_import_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("feed_imports.id", ondelete="CASCADE"), nullable=False
    )
    source_system: Mapped[str] = mapped_column(String(60), nullable=False)
    external_id: Mapped[str | None] = mapped_column(String(240), nullable=True)
    geom: Mapped[str | None] = mapped_column(
        Geometry(geometry_type="LINESTRING", srid=4326, spatial_index=True), nullable=True
    )
    normalized: Mapped[dict] = mapped_column(JSONB, nullable=False, default=dict)
    semantic: Mapped[dict] = mapped_column(JSONB, nullable=False, default=dict)
    created_at: Mapped[datetime] = _created_at()


# ---------------------------------------------------------------------------
# 3. GTFS core
# ---------------------------------------------------------------------------


class Route(Base):
    __tablename__ = "routes"
    __table_args__ = (
        UniqueConstraint(
            "feed_id", "feed_import_id", "route_id", name="uq_routes_feed_import_route_id"
        ),
    )

    pk: Mapped[uuid.UUID] = _uuid_pk()
    feed_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("feeds.id", ondelete="CASCADE"), nullable=False, index=True
    )
    feed_import_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("feed_imports.id", ondelete="CASCADE"), nullable=False
    )
    route_id: Mapped[str] = mapped_column(String(200), nullable=False)
    agency_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("agencies.id", ondelete="SET NULL"), nullable=True, index=True
    )
    short_name: Mapped[str | None] = mapped_column(String(120), nullable=True)
    long_name: Mapped[str | None] = mapped_column(String(400), nullable=True)
    route_type: Mapped[int | None] = mapped_column(Integer, nullable=True)
    description: Mapped[str | None] = mapped_column(Text, nullable=True)
    color: Mapped[str | None] = mapped_column(String(8), nullable=True)
    text_color: Mapped[str | None] = mapped_column(String(8), nullable=True)
    normalized: Mapped[dict] = mapped_column(JSONB, nullable=False, default=dict)
    semantic: Mapped[dict] = mapped_column(JSONB, nullable=False, default=dict)


class Stop(Base):
    __tablename__ = "stops"
    __table_args__ = (
        UniqueConstraint(
            "feed_id", "feed_import_id", "stop_id", name="uq_stops_feed_import_stop_id"
        ),
    )

    pk: Mapped[uuid.UUID] = _uuid_pk()
    feed_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("feeds.id", ondelete="CASCADE"), nullable=False, index=True
    )
    feed_import_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("feed_imports.id", ondelete="CASCADE"), nullable=False
    )
    stop_id: Mapped[str] = mapped_column(String(200), nullable=False)
    stop_code: Mapped[str | None] = mapped_column(String(120), nullable=True)
    name: Mapped[str | None] = mapped_column(String(400), nullable=True)
    description: Mapped[str | None] = mapped_column(Text, nullable=True)
    geom: Mapped[str | None] = mapped_column(
        Geometry(geometry_type="POINT", srid=4326, spatial_index=True), nullable=True
    )
    zone_id: Mapped[str | None] = mapped_column(String(200), nullable=True)
    parent_station: Mapped[str | None] = mapped_column(String(200), nullable=True)
    location_type: Mapped[int | None] = mapped_column(Integer, nullable=True)
    wheelchair_boarding: Mapped[int | None] = mapped_column(Integer, nullable=True)
    normalized: Mapped[dict] = mapped_column(JSONB, nullable=False, default=dict)
    semantic: Mapped[dict] = mapped_column(JSONB, nullable=False, default=dict)


class Trip(Base):
    __tablename__ = "trips"
    __table_args__ = (
        UniqueConstraint(
            "feed_id", "feed_import_id", "trip_id", name="uq_trips_feed_import_trip_id"
        ),
        Index("ix_trips_route", "feed_id", "route_id"),
    )

    pk: Mapped[uuid.UUID] = _uuid_pk()
    feed_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("feeds.id", ondelete="CASCADE"), nullable=False, index=True
    )
    feed_import_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("feed_imports.id", ondelete="CASCADE"), nullable=False
    )
    trip_id: Mapped[str] = mapped_column(String(200), nullable=False)
    route_id: Mapped[str] = mapped_column(String(200), nullable=False)
    service_id: Mapped[str | None] = mapped_column(String(200), nullable=True)
    shape_id: Mapped[str | None] = mapped_column(String(200), nullable=True, index=True)
    headsign: Mapped[str | None] = mapped_column(String(400), nullable=True)
    direction_id: Mapped[int | None] = mapped_column(Integer, nullable=True)
    block_id: Mapped[str | None] = mapped_column(String(200), nullable=True)


class StopTime(Base):
    __tablename__ = "stop_times"
    __table_args__ = (
        Index("ix_stop_times_trip", "feed_id", "trip_id", "stop_sequence"),
        Index("ix_stop_times_stop", "feed_id", "stop_id"),
    )

    pk: Mapped[uuid.UUID] = _uuid_pk()
    feed_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("feeds.id", ondelete="CASCADE"), nullable=False
    )
    feed_import_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("feed_imports.id", ondelete="CASCADE"), nullable=False
    )
    trip_id: Mapped[str] = mapped_column(String(200), nullable=False)
    stop_id: Mapped[str] = mapped_column(String(200), nullable=False)
    stop_sequence: Mapped[int] = mapped_column(Integer, nullable=False)
    arrival_time: Mapped[time | None] = mapped_column(Time, nullable=True)
    departure_time: Mapped[time | None] = mapped_column(Time, nullable=True)
    arrival_seconds: Mapped[int | None] = mapped_column(Integer, nullable=True)
    departure_seconds: Mapped[int | None] = mapped_column(Integer, nullable=True)
    pickup_type: Mapped[int | None] = mapped_column(Integer, nullable=True)
    drop_off_type: Mapped[int | None] = mapped_column(Integer, nullable=True)
    shape_dist_traveled: Mapped[float | None] = mapped_column(Float, nullable=True)


class Shape(Base):
    """One row per shape_id; geometry dissolved to a LineString in WGS84."""

    __tablename__ = "shapes"
    __table_args__ = (
        UniqueConstraint(
            "feed_id", "feed_import_id", "shape_id", name="uq_shapes_feed_import_shape_id"
        ),
    )

    pk: Mapped[uuid.UUID] = _uuid_pk()
    feed_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("feeds.id", ondelete="CASCADE"), nullable=False, index=True
    )
    feed_import_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("feed_imports.id", ondelete="CASCADE"), nullable=False
    )
    shape_id: Mapped[str] = mapped_column(String(200), nullable=False)
    geom: Mapped[str | None] = mapped_column(
        Geometry(geometry_type="LINESTRING", srid=4326, spatial_index=True), nullable=True
    )
    length_m: Mapped[float | None] = mapped_column(Float, nullable=True)


class Calendar(Base):
    __tablename__ = "calendar"
    __table_args__ = (
        UniqueConstraint(
            "feed_id",
            "feed_import_id",
            "service_id",
            name="uq_calendar_feed_import_service_id",
        ),
    )

    pk: Mapped[uuid.UUID] = _uuid_pk()
    feed_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("feeds.id", ondelete="CASCADE"), nullable=False, index=True
    )
    feed_import_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("feed_imports.id", ondelete="CASCADE"), nullable=False
    )
    service_id: Mapped[str] = mapped_column(String(200), nullable=False)
    monday: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    tuesday: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    wednesday: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    thursday: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    friday: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    saturday: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    sunday: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    start_date: Mapped[datetime | None] = mapped_column(Date, nullable=True)
    end_date: Mapped[datetime | None] = mapped_column(Date, nullable=True)


class CalendarDate(Base):
    __tablename__ = "calendar_dates"
    __table_args__ = (
        Index("ix_calendar_dates_service", "feed_id", "service_id"),
    )

    pk: Mapped[uuid.UUID] = _uuid_pk()
    feed_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("feeds.id", ondelete="CASCADE"), nullable=False
    )
    feed_import_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("feed_imports.id", ondelete="CASCADE"), nullable=False
    )
    service_id: Mapped[str] = mapped_column(String(200), nullable=False)
    date: Mapped[datetime] = mapped_column(Date, nullable=False)
    exception_type: Mapped[int] = mapped_column(Integer, nullable=False)


# ---------------------------------------------------------------------------
# 4. Demographics & equity
# ---------------------------------------------------------------------------


class CensusGeography(Base):
    __tablename__ = "census_geographies"
    __table_args__ = (
        UniqueConstraint("geoid", "geo_type", "vintage", name="uq_census_geo_geoid_type_vintage"),
    )

    id: Mapped[uuid.UUID] = _uuid_pk()
    geoid: Mapped[str] = mapped_column(String(40), nullable=False, index=True)
    geo_type: Mapped[str] = mapped_column(String(20), nullable=False)
    state_fips: Mapped[str] = mapped_column(String(2), nullable=False, default="20")
    name: Mapped[str | None] = mapped_column(String(400), nullable=True)
    vintage: Mapped[int] = mapped_column(Integer, nullable=False)
    geom: Mapped[str | None] = mapped_column(
        Geometry(geometry_type="MULTIPOLYGON", srid=4326, spatial_index=True), nullable=True
    )


class CensusIndicator(Base):
    __tablename__ = "census_indicators"
    __table_args__ = (
        UniqueConstraint(
            "census_geography_id", "vintage", "source", name="uq_census_indicator_geo_vintage_source"
        ),
        Index("ix_census_indicators_state_fips", "state_fips"),
    )

    id: Mapped[uuid.UUID] = _uuid_pk()
    census_geography_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("census_geographies.id", ondelete="CASCADE"), nullable=False, index=True
    )
    state_fips: Mapped[str | None] = mapped_column(String(2), nullable=True)
    vintage: Mapped[int] = mapped_column(Integer, nullable=False)
    source: Mapped[str] = mapped_column(String(60), nullable=False, default="acs5")
    # Source columns (ingest only)
    population_count: Mapped[int | None] = mapped_column(BigInteger, nullable=True)
    median_household_income_usd: Mapped[int | None] = mapped_column(Integer, nullable=True)
    below_poverty_count: Mapped[int | None] = mapped_column(BigInteger, nullable=True)
    poverty_universe_count: Mapped[int | None] = mapped_column(BigInteger, nullable=True)
    households_no_vehicle_count: Mapped[int | None] = mapped_column(BigInteger, nullable=True)
    households_total_count: Mapped[int | None] = mapped_column(BigInteger, nullable=True)
    population_under_18_count: Mapped[int | None] = mapped_column(BigInteger, nullable=True)
    population_65_plus_count: Mapped[int | None] = mapped_column(BigInteger, nullable=True)
    population_with_disability_count: Mapped[int | None] = mapped_column(BigInteger, nullable=True)
    disability_universe_count: Mapped[int | None] = mapped_column(BigInteger, nullable=True)
    veteran_count: Mapped[int | None] = mapped_column(BigInteger, nullable=True)
    veteran_universe_count: Mapped[int | None] = mapped_column(BigInteger, nullable=True)
    source_ingested_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    source_payload: Mapped[dict | None] = mapped_column(JSONB, nullable=True)
    # Derived columns (derive step only)
    pct_population_under_18: Mapped[float | None] = mapped_column(Float, nullable=True)
    pct_population_18_64: Mapped[float | None] = mapped_column(Float, nullable=True)
    pct_population_65_plus: Mapped[float | None] = mapped_column(Float, nullable=True)
    pct_households_no_vehicle: Mapped[float | None] = mapped_column(Float, nullable=True)
    pct_population_with_disability: Mapped[float | None] = mapped_column(Float, nullable=True)
    pct_veteran: Mapped[float | None] = mapped_column(Float, nullable=True)
    pct_below_poverty: Mapped[float | None] = mapped_column(Float, nullable=True)
    population_density_per_km2: Mapped[float | None] = mapped_column(Float, nullable=True)
    mobility_need_score: Mapped[float | None] = mapped_column(Float, nullable=True)
    underserved_flag: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    derived_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)


class HealthIndicator(Base):
    __tablename__ = "health_indicators"
    __table_args__ = (
        UniqueConstraint(
            "census_geography_id", "vintage", "source", name="uq_health_indicator_geo_vintage_source"
        ),
        Index("ix_health_indicators_state_fips", "state_fips"),
    )

    id: Mapped[uuid.UUID] = _uuid_pk()
    census_geography_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("census_geographies.id", ondelete="CASCADE"), nullable=False, index=True
    )
    state_fips: Mapped[str] = mapped_column(String(2), nullable=False)
    vintage: Mapped[int] = mapped_column(Integer, nullable=False)
    source: Mapped[str] = mapped_column(String(60), nullable=False, default="cdc_places")
    places_release_year: Mapped[int | None] = mapped_column(Integer, nullable=True)
    places_data_version: Mapped[str | None] = mapped_column(String(120), nullable=True)
    adult_diabetes_prevalence_pct: Mapped[float | None] = mapped_column(Float, nullable=True)
    adult_obesity_prevalence_pct: Mapped[float | None] = mapped_column(Float, nullable=True)
    adult_high_blood_pressure_prevalence_pct: Mapped[float | None] = mapped_column(Float, nullable=True)
    adult_no_health_insurance_prevalence_pct: Mapped[float | None] = mapped_column(Float, nullable=True)
    adult_disability_prevalence_pct: Mapped[float | None] = mapped_column(Float, nullable=True)
    adult_frequent_mental_distress_prevalence_pct: Mapped[float | None] = mapped_column(Float, nullable=True)
    adult_diabetes_prevalence_ratio: Mapped[float | None] = mapped_column(Float, nullable=True)
    adult_obesity_prevalence_ratio: Mapped[float | None] = mapped_column(Float, nullable=True)
    adult_high_blood_pressure_prevalence_ratio: Mapped[float | None] = mapped_column(Float, nullable=True)
    adult_no_health_insurance_prevalence_ratio: Mapped[float | None] = mapped_column(Float, nullable=True)
    adult_disability_prevalence_ratio: Mapped[float | None] = mapped_column(Float, nullable=True)
    adult_frequent_mental_distress_prevalence_ratio: Mapped[float | None] = mapped_column(Float, nullable=True)
    health_burden_score: Mapped[float | None] = mapped_column(Float, nullable=True)
    source_payload: Mapped[dict | None] = mapped_column(JSONB, nullable=True)
    source_ingested_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    derived_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)


class TractMetric(Base):
    __tablename__ = "tract_metrics"
    __table_args__ = (
        UniqueConstraint(
            "state_fips", "geoid", "analysis_run_id", name="uq_tract_metrics_state_geoid_run"
        ),
        Index("ix_tract_metrics_state_fips", "state_fips"),
        Index("ix_tract_metrics_analysis_run", "analysis_run_id"),
    )

    id: Mapped[uuid.UUID] = _uuid_pk()
    state_fips: Mapped[str] = mapped_column(String(2), nullable=False)
    geoid: Mapped[str] = mapped_column(String(40), nullable=False)
    analysis_run_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("analysis_runs.id", ondelete="CASCADE"), nullable=False
    )
    accessibility_run_id: Mapped[uuid.UUID | None] = mapped_column(UUID(as_uuid=True), nullable=True)
    feed_import_id: Mapped[uuid.UUID | None] = mapped_column(UUID(as_uuid=True), nullable=True)
    demographics_vintage: Mapped[int | None] = mapped_column(Integer, nullable=True)
    stops_in_tract_count: Mapped[int | None] = mapped_column(Integer, nullable=True)
    routes_serving_tract_count: Mapped[int | None] = mapped_column(Integer, nullable=True)
    active_routes_count: Mapped[int | None] = mapped_column(Integer, nullable=True)
    weekday_trip_departures_count: Mapped[int | None] = mapped_column(Integer, nullable=True)
    population_in_tract_count: Mapped[int | None] = mapped_column(BigInteger, nullable=True)
    population_within_500m_count: Mapped[int | None] = mapped_column(BigInteger, nullable=True)
    nearest_stop_distance_m: Mapped[float | None] = mapped_column(Float, nullable=True)
    nearest_stop_distance_km: Mapped[float | None] = mapped_column(Float, nullable=True)
    jobs_reachable_count: Mapped[int | None] = mapped_column(BigInteger, nullable=True)
    jobs_total_in_scope_count: Mapped[int | None] = mapped_column(BigInteger, nullable=True)
    frequency_by_dow_hour: Mapped[dict | None] = mapped_column(JSONB, nullable=True)
    source_computed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    coverage_500m_pct: Mapped[float | None] = mapped_column(Float, nullable=True)
    avg_headway_min: Mapped[float | None] = mapped_column(Float, nullable=True)
    frequency_score: Mapped[float | None] = mapped_column(Float, nullable=True)
    coverage_score: Mapped[float | None] = mapped_column(Float, nullable=True)
    connectivity_score: Mapped[float | None] = mapped_column(Float, nullable=True)
    transit_connectivity_score: Mapped[float | None] = mapped_column(Float, nullable=True)
    population_need_index: Mapped[float | None] = mapped_column(Float, nullable=True)
    first_last_mile_km: Mapped[float | None] = mapped_column(Float, nullable=True)
    derived_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    derive_version: Mapped[str | None] = mapped_column(String(40), nullable=True)


# ---------------------------------------------------------------------------
# 5. Analytics (gap / coverage)
# ---------------------------------------------------------------------------


class AnalysisRun(Base):
    __tablename__ = "analysis_runs"

    id: Mapped[uuid.UUID] = _uuid_pk()
    organization_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("organizations.id", ondelete="SET NULL"), nullable=True
    )
    kind: Mapped[str] = mapped_column(String(40), nullable=False, default="gap")
    status: Mapped[str] = mapped_column(String(40), nullable=False, default="pending")
    state_fips: Mapped[str | None] = mapped_column(String(2), nullable=True, index=True)
    params: Mapped[dict] = mapped_column(JSONB, nullable=False, default=dict)
    summary: Mapped[dict] = mapped_column(JSONB, nullable=False, default=dict)
    error_log: Mapped[str | None] = mapped_column(Text, nullable=True)
    started_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    finished_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    created_at: Mapped[datetime] = _created_at()
    updated_at: Mapped[datetime] = _updated_at()


class ServiceBuffer(Base):
    """Cached buffered service area, optionally tied to a specific run."""

    __tablename__ = "service_buffers"
    __table_args__ = (
        Index("ix_service_buffers_run", "analysis_run_id"),
    )

    id: Mapped[uuid.UUID] = _uuid_pk()
    analysis_run_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("analysis_runs.id", ondelete="CASCADE"), nullable=True
    )
    feed_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("feeds.id", ondelete="SET NULL"), nullable=True
    )
    buffer_meters: Mapped[float] = mapped_column(Float, nullable=False, default=400.0)
    geom: Mapped[str | None] = mapped_column(
        Geometry(geometry_type="MULTIPOLYGON", srid=4326, spatial_index=True), nullable=True
    )
    created_at: Mapped[datetime] = _created_at()


class GapFinding(Base):
    __tablename__ = "gap_findings"
    __table_args__ = (
        Index("ix_gap_findings_run", "analysis_run_id"),
    )

    id: Mapped[uuid.UUID] = _uuid_pk()
    analysis_run_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("analysis_runs.id", ondelete="CASCADE"), nullable=False
    )
    severity: Mapped[str] = mapped_column(String(20), nullable=False, default="medium")
    score: Mapped[float | None] = mapped_column(Float, nullable=True)
    population_uncovered: Mapped[int | None] = mapped_column(BigInteger, nullable=True)
    median_income: Mapped[int | None] = mapped_column(Integer, nullable=True)
    metrics: Mapped[dict] = mapped_column(JSONB, nullable=False, default=dict)
    geom: Mapped[str | None] = mapped_column(
        Geometry(geometry_type="MULTIPOLYGON", srid=4326, spatial_index=True), nullable=True
    )
    created_at: Mapped[datetime] = _created_at()


class BlockGroupGapFinding(Base):
    """Block-group gap overlay for one analysis run (tract gaps remain canonical)."""

    __tablename__ = "block_group_gap_findings"
    __table_args__ = (
        Index("ix_block_group_gap_findings_run", "analysis_run_id"),
        Index("ix_block_group_gap_findings_geoid", "geoid"),
    )

    id: Mapped[uuid.UUID] = _uuid_pk()
    analysis_run_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("analysis_runs.id", ondelete="CASCADE"), nullable=False
    )
    geoid: Mapped[str] = mapped_column(String(20), nullable=False)
    severity: Mapped[str] = mapped_column(String(20), nullable=False, default="medium")
    score: Mapped[float | None] = mapped_column(Float, nullable=True)
    population_uncovered: Mapped[int | None] = mapped_column(BigInteger, nullable=True)
    median_income: Mapped[int | None] = mapped_column(Integer, nullable=True)
    metrics: Mapped[dict] = mapped_column(JSONB, nullable=False, default=dict)
    geom: Mapped[str | None] = mapped_column(
        Geometry(geometry_type="MULTIPOLYGON", srid=4326, spatial_index=True), nullable=True
    )
    created_at: Mapped[datetime] = _created_at()


class TazGapFinding(Base):
    """TAZ-level gap overlay for one analysis run (tract gaps remain canonical)."""

    __tablename__ = "taz_gap_findings"
    __table_args__ = (
        Index("ix_taz_gap_findings_run", "analysis_run_id"),
        Index("ix_taz_gap_findings_taz", "taz_id"),
    )

    id: Mapped[uuid.UUID] = _uuid_pk()
    analysis_run_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("analysis_runs.id", ondelete="CASCADE"), nullable=False
    )
    taz_id: Mapped[str] = mapped_column(String(80), nullable=False)
    severity: Mapped[str] = mapped_column(String(20), nullable=False, default="medium")
    score: Mapped[float | None] = mapped_column(Float, nullable=True)
    population_uncovered: Mapped[int | None] = mapped_column(BigInteger, nullable=True)
    metrics: Mapped[dict] = mapped_column(JSONB, nullable=False, default=dict)
    geom: Mapped[str | None] = mapped_column(
        Geometry(geometry_type="MULTIPOLYGON", srid=4326, spatial_index=True), nullable=True
    )
    created_at: Mapped[datetime] = _created_at()


# ---------------------------------------------------------------------------
# 6. Energy (FASTSim)
# ---------------------------------------------------------------------------


class VehicleTemplate(Base):
    __tablename__ = "vehicle_templates"

    id: Mapped[uuid.UUID] = _uuid_pk()
    name: Mapped[str] = mapped_column(String(120), nullable=False, unique=True)
    drivetrain: Mapped[str] = mapped_column(String(40), nullable=False, default="diesel")
    mass_kg: Mapped[float | None] = mapped_column(Float, nullable=True)
    fastsim_config: Mapped[dict] = mapped_column(JSONB, nullable=False, default=dict)
    notes: Mapped[str | None] = mapped_column(Text, nullable=True)
    created_at: Mapped[datetime] = _created_at()


class FastsimRun(Base):
    __tablename__ = "fastsim_runs"

    id: Mapped[uuid.UUID] = _uuid_pk()
    analysis_run_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("analysis_runs.id", ondelete="SET NULL"), nullable=True
    )
    feed_import_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("feed_imports.id", ondelete="SET NULL"), nullable=True
    )
    vehicle_template_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("vehicle_templates.id", ondelete="SET NULL"), nullable=True
    )
    status: Mapped[str] = mapped_column(String(40), nullable=False, default="pending")
    config_snapshot: Mapped[dict] = mapped_column(JSONB, nullable=False, default=dict)
    error_log: Mapped[str | None] = mapped_column(Text, nullable=True)
    started_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    finished_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    created_at: Mapped[datetime] = _created_at()


class RouteEnergyResult(Base):
    __tablename__ = "route_energy_results"
    __table_args__ = (
        UniqueConstraint(
            "fastsim_run_id", "route_id", name="uq_route_energy_results_run_route"
        ),
    )

    id: Mapped[uuid.UUID] = _uuid_pk()
    fastsim_run_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("fastsim_runs.id", ondelete="CASCADE"), nullable=False
    )
    feed_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("feeds.id", ondelete="CASCADE"), nullable=False
    )
    route_id: Mapped[str] = mapped_column(String(200), nullable=False)
    trip_count: Mapped[int | None] = mapped_column(Integer, nullable=True)
    distance_km: Mapped[float | None] = mapped_column(Float, nullable=True)
    energy_kwh: Mapped[float | None] = mapped_column(Float, nullable=True)
    energy_per_km_kwh: Mapped[float | None] = mapped_column(Float, nullable=True)
    co2_kg: Mapped[float | None] = mapped_column(Numeric(12, 3), nullable=True)
    raw_result: Mapped[dict] = mapped_column(JSONB, nullable=False, default=dict)


# ---------------------------------------------------------------------------
# 7. AI outputs
# ---------------------------------------------------------------------------


class LlmInsightRun(Base):
    __tablename__ = "llm_insight_runs"

    id: Mapped[uuid.UUID] = _uuid_pk()
    organization_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("organizations.id", ondelete="SET NULL"), nullable=True, index=True
    )
    analysis_run_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("analysis_runs.id", ondelete="SET NULL"), nullable=True
    )
    model: Mapped[str] = mapped_column(String(120), nullable=False)
    prompt_version: Mapped[str] = mapped_column(String(40), nullable=False, default="v1")
    input_snapshot: Mapped[dict] = mapped_column(JSONB, nullable=False, default=dict)
    status: Mapped[str] = mapped_column(String(40), nullable=False, default="pending")
    error_log: Mapped[str | None] = mapped_column(Text, nullable=True)
    created_at: Mapped[datetime] = _created_at()
    finished_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)


class Insight(Base):
    __tablename__ = "insights"
    __table_args__ = (
        Index("ix_insights_run", "llm_insight_run_id"),
    )

    id: Mapped[uuid.UUID] = _uuid_pk()
    llm_insight_run_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("llm_insight_runs.id", ondelete="CASCADE"), nullable=False
    )
    title: Mapped[str] = mapped_column(String(300), nullable=False)
    body: Mapped[str] = mapped_column(Text, nullable=False)
    severity: Mapped[str] = mapped_column(String(20), nullable=False, default="info")
    citations: Mapped[dict] = mapped_column(JSONB, nullable=False, default=dict)
    created_at: Mapped[datetime] = _created_at()


class KpiTractConnectivity(Base):
    __tablename__ = "kpi_tract_connectivity"
    __table_args__ = (
        Index("ix_kpi_tract_connectivity_run", "insight_run_id"),
        Index("ix_kpi_tract_connectivity_geoid", "geoid"),
    )

    id: Mapped[uuid.UUID] = _uuid_pk()
    insight_run_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("llm_insight_runs.id", ondelete="CASCADE"), nullable=False
    )
    geoid: Mapped[str] = mapped_column(String(40), nullable=False)
    connectivity_score: Mapped[float | None] = mapped_column(Float, nullable=True)
    reachable_poi_count: Mapped[int | None] = mapped_column(Integer, nullable=True)
    total_poi_count: Mapped[int | None] = mapped_column(Integer, nullable=True)
    is_connected: Mapped[bool | None] = mapped_column(Boolean, nullable=True)
    neighbor_geoids: Mapped[dict] = mapped_column(JSONB, nullable=False, default=list)
    reachable_by_category: Mapped[dict] = mapped_column(JSONB, nullable=False, default=dict)
    created_at: Mapped[datetime] = _created_at()


class DataAnomaly(Base):
    __tablename__ = "data_anomalies"
    __table_args__ = (
        Index("ix_data_anomalies_entity", "entity_type", "entity_id"),
    )

    id: Mapped[uuid.UUID] = _uuid_pk()
    feed_import_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("feed_imports.id", ondelete="SET NULL"), nullable=True
    )
    entity_type: Mapped[str] = mapped_column(String(40), nullable=False)
    entity_id: Mapped[str | None] = mapped_column(String(200), nullable=True)
    rule: Mapped[str] = mapped_column(String(120), nullable=False)
    score: Mapped[float | None] = mapped_column(Float, nullable=True)
    severity: Mapped[str] = mapped_column(String(20), nullable=False, default="warn")
    details: Mapped[dict] = mapped_column(JSONB, nullable=False, default=dict)
    detected_at: Mapped[datetime] = _created_at()


# ---------------------------------------------------------------------------
# 8. TAZ (visualization overlay only)
# ---------------------------------------------------------------------------


class TazGeography(Base):
    """Traffic Analysis Zone polygons (ArcGIS / Census TIGER)."""

    __tablename__ = "taz_geographies"
    __table_args__ = (
        UniqueConstraint(
            "state_fips", "taz_id", "vintage", "source",
            name="uq_taz_state_taz_vintage_source",
        ),
        Index("ix_taz_geographies_state", "state_fips"),
        Index("ix_taz_geographies_taz", "taz_id"),
    )

    id: Mapped[uuid.UUID] = _uuid_pk()
    taz_id: Mapped[str] = mapped_column(String(80), nullable=False)
    state_fips: Mapped[str] = mapped_column(
        String(2), ForeignKey("states.fips", ondelete="RESTRICT"), nullable=False
    )
    name: Mapped[str | None] = mapped_column(String(400), nullable=True)
    vintage: Mapped[int] = mapped_column(Integer, nullable=False)
    source: Mapped[str] = mapped_column(String(80), nullable=False, default="arcgis")
    geom: Mapped[str | None] = mapped_column(
        Geometry(geometry_type="MULTIPOLYGON", srid=4326, spatial_index=True), nullable=True
    )
    metadata_json: Mapped[dict] = mapped_column(JSONB, nullable=False, default=dict)
    created_at: Mapped[datetime] = _created_at()


# ---------------------------------------------------------------------------
# 8b. Service corridor destination layers (planning KPI inputs)
# ---------------------------------------------------------------------------


class Destination(Base):
    """General planning POIs scored within transit service corridors.

    Used by the secondary "service corridor coverage" planning KPI. Critical
    infrastructure (hospitals, emergency services) is intentionally stored in a
    separate table so its weights never sum into the general destination score.
    """

    __tablename__ = "destinations"
    __table_args__ = (
        UniqueConstraint(
            "state_fips",
            "source",
            "external_id",
            name="uq_destinations_state_source_external",
        ),
        Index("ix_destinations_state_type", "state_fips", "type"),
    )

    id: Mapped[uuid.UUID] = _uuid_pk()
    state_fips: Mapped[str] = mapped_column(String(2), nullable=False)
    type: Mapped[str] = mapped_column(String(32), nullable=False)
    name: Mapped[str | None] = mapped_column(String(500), nullable=True)
    lat: Mapped[float] = mapped_column(Float, nullable=False)
    lon: Mapped[float] = mapped_column(Float, nullable=False)
    weight: Mapped[int] = mapped_column(Integer, nullable=False)
    source: Mapped[str] = mapped_column(String(64), nullable=False)
    external_id: Mapped[str | None] = mapped_column(String(240), nullable=True)
    geom: Mapped[str] = mapped_column(
        Geometry(geometry_type="POINT", srid=4326, spatial_index=True), nullable=False
    )
    metadata_json: Mapped[dict] = mapped_column(JSONB, nullable=False, default=dict)
    created_at: Mapped[datetime] = _created_at()


class CriticalInfrastructure(Base):
    """High-priority facilities (hospitals, emergency services) on a separate layer."""

    __tablename__ = "critical_infrastructure"
    __table_args__ = (
        UniqueConstraint(
            "state_fips",
            "source",
            "external_id",
            name="uq_critical_infra_state_source_external",
        ),
        Index("ix_critical_infra_state_type", "state_fips", "type"),
    )

    id: Mapped[uuid.UUID] = _uuid_pk()
    state_fips: Mapped[str] = mapped_column(String(2), nullable=False)
    type: Mapped[str] = mapped_column(String(32), nullable=False)
    name: Mapped[str | None] = mapped_column(String(500), nullable=True)
    lat: Mapped[float] = mapped_column(Float, nullable=False)
    lon: Mapped[float] = mapped_column(Float, nullable=False)
    priority: Mapped[int] = mapped_column(Integer, nullable=False, default=4)
    source: Mapped[str] = mapped_column(String(64), nullable=False)
    external_id: Mapped[str | None] = mapped_column(String(240), nullable=True)
    geom: Mapped[str] = mapped_column(
        Geometry(geometry_type="POINT", srid=4326, spatial_index=True), nullable=False
    )
    metadata_json: Mapped[dict] = mapped_column(JSONB, nullable=False, default=dict)
    created_at: Mapped[datetime] = _created_at()


# ---------------------------------------------------------------------------
# 9. Shared async jobs
# ---------------------------------------------------------------------------


class AsyncJob(Base):
    """Unified async job record: status, progress, retries, chaining."""

    __tablename__ = "async_jobs"
    __table_args__ = (
        Index("ix_async_jobs_kind", "kind"),
        Index("ix_async_jobs_status", "status"),
        Index("ix_async_jobs_parent", "parent_job_id"),
    )

    id: Mapped[uuid.UUID] = _uuid_pk()
    kind: Mapped[str] = mapped_column(String(60), nullable=False)
    organization_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("organizations.id", ondelete="SET NULL"), nullable=True, index=True
    )
    status: Mapped[str] = mapped_column(String(20), nullable=False, default="queued")
    params: Mapped[dict] = mapped_column(JSONB, nullable=False, default=dict)
    progress: Mapped[dict] = mapped_column(JSONB, nullable=False, default=dict)
    result: Mapped[dict] = mapped_column(JSONB, nullable=False, default=dict)
    error_log: Mapped[str | None] = mapped_column(Text, nullable=True)
    attempts: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    max_attempts: Mapped[int] = mapped_column(Integer, nullable=False, default=1)
    parent_job_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("async_jobs.id", ondelete="SET NULL"), nullable=True
    )
    child_job_ids: Mapped[list] = mapped_column(JSONB, nullable=False, default=list)
    scope: Mapped[dict] = mapped_column(JSONB, nullable=False, default=dict)
    started_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    finished_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    created_at: Mapped[datetime] = _created_at()
    updated_at: Mapped[datetime] = _updated_at()


# ---------------------------------------------------------------------------
# 10. Equity weight profiles (AI4 suggestions; never auto-applied)
# ---------------------------------------------------------------------------


class EquityWeightProfile(Base):
    """Suggested equity weight profile from AI4. Must be explicitly applied."""

    __tablename__ = "equity_weight_profiles"
    __table_args__ = (
        Index("ix_equity_weight_profiles_state", "state_fips"),
        Index("ix_equity_weight_profiles_county", "county_fips"),
    )

    id: Mapped[uuid.UUID] = _uuid_pk()
    state_fips: Mapped[str] = mapped_column(
        String(2), ForeignKey("states.fips", ondelete="RESTRICT"), nullable=False
    )
    county_fips: Mapped[str | None] = mapped_column(String(5), nullable=True)
    name: Mapped[str] = mapped_column(String(200), nullable=False)
    status: Mapped[str] = mapped_column(
        String(20), nullable=False, default="suggested"
    )
    weights: Mapped[dict] = mapped_column(JSONB, nullable=False, default=dict)
    rationale: Mapped[str | None] = mapped_column(Text, nullable=True)
    source_llm_run_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("llm_insight_runs.id", ondelete="SET NULL"), nullable=True
    )
    applied_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    created_at: Mapped[datetime] = _created_at()
    updated_at: Mapped[datetime] = _updated_at()


# ---------------------------------------------------------------------------
# 11. r5py-backed accessibility analytics
# ---------------------------------------------------------------------------


class EmploymentWorkplace(Base):
    """LEHD WAC jobs counts per census block group / tract."""

    __tablename__ = "employment_workplaces"
    __table_args__ = (
        UniqueConstraint(
            "geoid", "geo_type", "vintage", name="uq_employment_workplaces_geoid_vintage"
        ),
        Index("ix_employment_workplaces_state", "state_fips"),
        Index("ix_employment_workplaces_geo_type", "geo_type"),
    )

    id: Mapped[uuid.UUID] = _uuid_pk()
    state_fips: Mapped[str] = mapped_column(String(2), nullable=False)
    geoid: Mapped[str] = mapped_column(String(40), nullable=False)
    geo_type: Mapped[str] = mapped_column(String(20), nullable=False, default="block group")
    vintage: Mapped[int] = mapped_column(Integer, nullable=False)
    jobs_total: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    jobs_by_sector: Mapped[dict] = mapped_column(JSONB, nullable=False, default=dict)
    centroid: Mapped[str | None] = mapped_column(
        Geometry(geometry_type="POINT", srid=4326, spatial_index=True), nullable=True
    )
    source: Mapped[str] = mapped_column(String(40), nullable=False, default="lehd_wac")
    metadata_json: Mapped[dict] = mapped_column(JSONB, nullable=False, default=dict)
    created_at: Mapped[datetime] = _created_at()
    updated_at: Mapped[datetime] = _updated_at()


class AccessibilityRun(Base):
    """Schedule-aware accessibility job (jobs + POI reachability via r5py)."""

    __tablename__ = "accessibility_runs"
    __table_args__ = (
        Index("ix_accessibility_runs_status", "status"),
        Index("ix_accessibility_runs_state", "state_fips"),
    )

    id: Mapped[uuid.UUID] = _uuid_pk()
    status: Mapped[str] = mapped_column(String(20), nullable=False, default="queued")
    organization_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("organizations.id", ondelete="SET NULL"), nullable=True, index=True
    )
    state_fips: Mapped[str | None] = mapped_column(String(2), nullable=True)
    async_job_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("async_jobs.id", ondelete="SET NULL"), nullable=True
    )
    params: Mapped[dict] = mapped_column(JSONB, nullable=False, default=dict)
    summary: Mapped[dict] = mapped_column(JSONB, nullable=False, default=dict)
    error_log: Mapped[str | None] = mapped_column(Text, nullable=True)
    started_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    finished_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    created_at: Mapped[datetime] = _created_at()
    updated_at: Mapped[datetime] = _updated_at()


class AccessibilityFinding(Base):
    """Per-geography accessibility result row for one ``AccessibilityRun``."""

    __tablename__ = "accessibility_findings"
    __table_args__ = (
        Index("ix_accessibility_findings_run", "accessibility_run_id"),
        Index("ix_accessibility_findings_geoid", "accessibility_run_id", "geoid"),
        Index("ix_accessibility_findings_county", "accessibility_run_id", "county_fips"),
    )

    id: Mapped[uuid.UUID] = _uuid_pk()
    accessibility_run_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("accessibility_runs.id", ondelete="CASCADE"), nullable=False
    )
    geoid: Mapped[str] = mapped_column(String(40), nullable=False)
    geo_type: Mapped[str] = mapped_column(String(20), nullable=False)
    state_fips: Mapped[str | None] = mapped_column(String(2), nullable=True)
    county_fips: Mapped[str | None] = mapped_column(String(5), nullable=True)
    origin_lon: Mapped[float | None] = mapped_column(Float, nullable=True)
    origin_lat: Mapped[float | None] = mapped_column(Float, nullable=True)
    population: Mapped[int | None] = mapped_column(Integer, nullable=True)
    jobs_total_region: Mapped[int | None] = mapped_column(Integer, nullable=True)
    jobs_reachable: Mapped[int | None] = mapped_column(Integer, nullable=True)
    jobs_reachable_share: Mapped[float | None] = mapped_column(Float, nullable=True)
    connectivity_score: Mapped[float | None] = mapped_column(Float, nullable=True)
    median_travel_time_min: Mapped[float | None] = mapped_column(Float, nullable=True)
    min_travel_time_min: Mapped[float | None] = mapped_column(Float, nullable=True)
    transit_travel_time_min: Mapped[float | None] = mapped_column(Float, nullable=True)
    walking_travel_time_min: Mapped[float | None] = mapped_column(Float, nullable=True)
    poi_reachable_by_category: Mapped[dict] = mapped_column(JSONB, nullable=False, default=dict)
    metrics: Mapped[dict] = mapped_column(JSONB, nullable=False, default=dict)
    created_at: Mapped[datetime] = _created_at()


class IsochroneLayer(Base):
    """Cached r5py isochrone polygon per origin + cutoff for one run."""

    __tablename__ = "isochrone_layers"
    __table_args__ = (
        Index("ix_isochrone_layers_run", "accessibility_run_id"),
        Index(
            "ix_isochrone_layers_origin",
            "accessibility_run_id",
            "origin_id",
            "cutoff_min",
        ),
    )

    id: Mapped[uuid.UUID] = _uuid_pk()
    accessibility_run_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("accessibility_runs.id", ondelete="CASCADE"), nullable=False
    )
    origin_id: Mapped[str] = mapped_column(String(80), nullable=False)
    origin_label: Mapped[str | None] = mapped_column(String(200), nullable=True)
    origin_lon: Mapped[float] = mapped_column(Float, nullable=False)
    origin_lat: Mapped[float] = mapped_column(Float, nullable=False)
    cutoff_min: Mapped[int] = mapped_column(Integer, nullable=False)
    geom: Mapped[str] = mapped_column(
        Geometry(geometry_type="GEOMETRY", srid=4326, spatial_index=True),
        nullable=False,
    )
    created_at: Mapped[datetime] = _created_at()
