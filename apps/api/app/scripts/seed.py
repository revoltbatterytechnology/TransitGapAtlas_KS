"""Seed states, demo organizations, Kansas agency feeds, and vehicle templates."""

from __future__ import annotations

import logging

from geoalchemy2.elements import WKTElement
from shapely.geometry import box
from sqlalchemy import select

from app.constants.us_states import DEFAULT_STATE_FIPS, US_STATES
from app.db import SessionLocal
from app.db import models
from app.services.tenant_context import DEFAULT_ORG_SLUG

logger = logging.getLogger(__name__)

DEMO_ORGS = [
    {
        "name": "Kansas DOT (PoC)",
        "slug": DEFAULT_ORG_SLUG,
        "default_state_fips": DEFAULT_STATE_FIPS,
    },
    {
        "name": "Demo Missouri Agency",
        "slug": "demo-missouri",
        "default_state_fips": "29",
    },
]

KANSAS_FEEDS: list[dict] = [
    {
        "name": "Kansas City Area Transportation Authority",
        "short_name": "KCATA",
        "state_fips": DEFAULT_STATE_FIPS,
        "gtfs_url": "https://www.kcata.org/_documents/gtfs/google_transit.zip",
    },
    {
        "name": "Topeka Metro",
        "short_name": "TMTA",
        "state_fips": DEFAULT_STATE_FIPS,
        "gtfs_url": "https://topekametro.org/wp-content/uploads/google_transit.zip",
    },
    {
        "name": "Wichita Transit",
        "short_name": "WT",
        "state_fips": DEFAULT_STATE_FIPS,
        "gtfs_url": "https://www.wichita.gov/Transit/Schedules/google_transit.zip",
    },
    {
        "name": "Lawrence Transit",
        "short_name": "T2",
        "state_fips": DEFAULT_STATE_FIPS,
        "gtfs_url": "https://lawrencetransit.org/wp-content/uploads/google_transit.zip",
    },
    {
        "name": "Flint Hills Area Transportation Agency",
        "short_name": "Flint Hills ATA",
        "state_fips": DEFAULT_STATE_FIPS,
        "gtfs_url": None,
    },
]

VEHICLE_TEMPLATES = [
    {
        "name": "Diesel transit bus (40ft)",
        "drivetrain": "diesel",
        "mass_kg": 13000,
        "fastsim_config": {
            "fastsim_vehicle_id": 26,
            "energy_per_km_kwh": 1.85,
            "co2_kg_per_kwh": 0.40,
        },
        "notes": "FASTSim default 40ft transit bus baseline.",
    },
    {
        "name": "Battery-electric transit bus (40ft)",
        "drivetrain": "bev",
        "mass_kg": 13500,
        "fastsim_config": {
            "fastsim_vehicle_id": 27,
            "energy_per_km_kwh": 1.45,
            "co2_kg_per_kwh": 0.18,
        },
        "notes": "Approximated using Kansas grid carbon intensity.",
    },
]


def _seed_states(session) -> None:
    for state in US_STATES:
        existing = session.get(models.State, state.code)
        bbox_wkt = WKTElement(box(*state.bbox).wkt, srid=4326)
        if existing is None:
            session.add(
                models.State(
                    code=state.code,
                    fips=state.fips,
                    name=state.name,
                    is_default=state.fips == DEFAULT_STATE_FIPS,
                    bbox=bbox_wkt,
                )
            )
            logger.info("seeded state: %s (%s)", state.code, state.name)
        elif existing.bbox is None:
            existing.bbox = bbox_wkt


def _seed_organizations(session) -> dict[str, models.Organization]:
    by_slug: dict[str, models.Organization] = {}
    for spec in DEMO_ORGS:
        existing = session.execute(
            select(models.Organization).where(models.Organization.slug == spec["slug"])
        ).scalar_one_or_none()
        if existing is None:
            org = models.Organization(**spec)
            session.add(org)
            session.flush()
            logger.info("seeded organization: %s", spec["slug"])
            by_slug[spec["slug"]] = org
        else:
            if spec.get("default_state_fips") and not existing.default_state_fips:
                existing.default_state_fips = spec["default_state_fips"]
            by_slug[spec["slug"]] = existing
    return by_slug


def main() -> None:
    logging.basicConfig(level="INFO")
    session = SessionLocal()
    try:
        _seed_states(session)
        session.flush()

        orgs = _seed_organizations(session)
        kansas_org = orgs[DEFAULT_ORG_SLUG]

        for spec in KANSAS_FEEDS:
            existing = session.execute(
                select(models.Feed).where(models.Feed.name == spec["name"])
            ).scalar_one_or_none()
            if existing:
                if not existing.state_fips:
                    existing.state_fips = spec["state_fips"]
                if existing.organization_id is None:
                    existing.organization_id = kansas_org.id
                continue
            session.add(
                models.Feed(
                    organization_id=kansas_org.id,
                    **spec,
                )
            )
            logger.info("seeded agency_feed: %s", spec["name"])

        for spec in VEHICLE_TEMPLATES:
            existing = session.execute(
                select(models.VehicleTemplate).where(models.VehicleTemplate.name == spec["name"])
            ).scalar_one_or_none()
            if existing:
                continue
            session.add(models.VehicleTemplate(**spec))
            logger.info("seeded vehicle_template: %s", spec["name"])

        session.commit()
    finally:
        session.close()


if __name__ == "__main__":
    main()
