"""PoC multi-tenant context from X-Organization-Id header."""

from __future__ import annotations

import uuid
from typing import Annotated

from fastapi import Depends, Header, HTTPException
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.constants.us_states import DEFAULT_STATE_FIPS
from app.db import get_session
from app.db import models

DEFAULT_ORG_SLUG = "kansas-dot"


def get_default_organization_id(db: Session) -> uuid.UUID | None:
    org = db.scalar(
        select(models.Organization.id).where(models.Organization.slug == DEFAULT_ORG_SLUG)
    )
    return org


def resolve_organization_id(
    db: Session,
    organization_id: uuid.UUID | None,
) -> uuid.UUID | None:
    if organization_id is not None:
        exists = db.get(models.Organization, organization_id)
        if exists is None:
            raise HTTPException(status_code=400, detail="unknown organization_id")
        return organization_id
    return get_default_organization_id(db)


def get_organization_id(
    db: Session = Depends(get_session),
    x_organization_id: Annotated[str | None, Header(alias="X-Organization-Id")] = None,
) -> uuid.UUID | None:
    if x_organization_id:
        try:
            org_uuid = uuid.UUID(x_organization_id.strip())
        except ValueError as exc:
            raise HTTPException(status_code=400, detail="invalid X-Organization-Id") from exc
        return resolve_organization_id(db, org_uuid)
    return resolve_organization_id(db, None)


def organization_filter_clause(
    organization_id: uuid.UUID | None,
    *,
    column=models.Feed.organization_id,
) -> tuple[str, dict]:
    """SQL fragment restricting rows to one org (includes NULL legacy rows when unset)."""
    if organization_id is None:
        return "", {}
    return "AND (organization_id IS NULL OR organization_id = :organization_id)", {
        "organization_id": organization_id
    }


def default_state_fips_for_org(db: Session, organization_id: uuid.UUID | None) -> str:
    if organization_id is None:
        return DEFAULT_STATE_FIPS
    org = db.get(models.Organization, organization_id)
    if org and org.default_state_fips:
        return org.default_state_fips.zfill(2)
    return DEFAULT_STATE_FIPS
