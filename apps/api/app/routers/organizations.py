"""Organization catalog for PoC multi-tenant scoping."""

from __future__ import annotations

import uuid

from fastapi import APIRouter, Depends
from pydantic import BaseModel
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.db import get_session
from app.db import models

router = APIRouter(prefix="/organizations", tags=["organizations"])


class OrganizationRead(BaseModel):
    id: uuid.UUID
    name: str
    slug: str
    default_state_fips: str | None

    model_config = {"from_attributes": True}


@router.get("", response_model=list[OrganizationRead])
def list_organizations(db: Session = Depends(get_session)) -> list[OrganizationRead]:
    rows = db.scalars(select(models.Organization).order_by(models.Organization.name)).all()
    return [OrganizationRead.model_validate(r) for r in rows]
