from __future__ import annotations

import logging

from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware

from app.config import get_settings
from app.routers import (
    accessibility,
    agency_catalog,
    analyses,
    anomalies,
    census,
    destinations,
    employment,
    energy,
    feeds,
    health,
    insights,
    jobs,
    logs,
    places,
    rankings,
    routing,
    organizations,
    settings as settings_router,
    states,
    taz,
    tract_metrics,
    tracts,
    transit,
)

settings = get_settings()
logging.basicConfig(level=settings.api_log_level.upper())

app = FastAPI(
    title="Kansas Transit PoC API",
    version="0.1.0",
    description=(
        "Statewide Kansas Transit Continuity & Gap Analysis SaaS PoC. "
        "Ingests GTFS feeds, runs gap and FASTSim energy analyses, and generates "
        "AI-assisted insights backed by PostGIS."
    ),
)

app.add_middleware(
    CORSMiddleware,
    allow_origins=settings.cors_origin_list,
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)

app.include_router(health.router)
app.include_router(logs.router)
app.include_router(states.router)
app.include_router(organizations.router)
app.include_router(census.router)
app.include_router(taz.router)
app.include_router(feeds.router)
app.include_router(agency_catalog.router)
app.include_router(transit.router)
app.include_router(analyses.router)
app.include_router(energy.router)
app.include_router(insights.router)
app.include_router(anomalies.router)
app.include_router(jobs.router)
app.include_router(destinations.router)
app.include_router(routing.router)
app.include_router(accessibility.router)
app.include_router(employment.router)
app.include_router(places.router)
app.include_router(tract_metrics.router)
app.include_router(tracts.router)
app.include_router(rankings.router)
app.include_router(settings_router.router)
