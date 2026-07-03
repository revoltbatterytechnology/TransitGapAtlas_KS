from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Depends
from pydantic import BaseModel
from sqlalchemy import text
from sqlalchemy.orm import Session

from app.config import get_settings
from app.db import get_session
from app.services.platform_health import get_services_health

router = APIRouter(tags=["health"])


class IntegrationsHealth(BaseModel):
    census_api_key_configured: bool
    census_acs_vintage: int


class ServiceHealthItem(BaseModel):
    id: str
    label: str
    status: str
    detail: str | None = None
    counts: dict[str, Any] = {}


class ServicesHealthResponse(BaseModel):
    api_status: str
    postgis: str | None = None
    census_acs_vintage: int
    census_api_key_configured: bool
    services: list[ServiceHealthItem]


@router.get("/health")
def health() -> dict[str, str]:
    return {"status": "ok"}


@router.get("/health/db")
def health_db(db: Session = Depends(get_session)) -> dict[str, str]:
    db.execute(text("SELECT 1"))
    postgis = db.execute(text("SELECT PostGIS_Version()")).scalar()
    return {"status": "ok", "postgis": str(postgis)}


@router.get("/health/integrations", response_model=IntegrationsHealth)
def health_integrations() -> IntegrationsHealth:
    cfg = get_settings()
    key = cfg.census_api_key
    configured = isinstance(key, str) and key.strip() != ""
    return IntegrationsHealth(
        census_api_key_configured=configured,
        census_acs_vintage=cfg.census_acs_vintage,
    )


@router.get("/health/services", response_model=ServicesHealthResponse)
def health_services(db: Session = Depends(get_session)) -> ServicesHealthResponse:
    payload = get_services_health(db)
    return ServicesHealthResponse(**payload)
