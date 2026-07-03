"""Tract profile composite API."""

from __future__ import annotations

import uuid

from fastapi import APIRouter, Depends, HTTPException, Query
from pydantic import BaseModel, Field
from sqlalchemy.orm import Session

from app.db import get_session
from app.services.state_scope import require_state_fips
from app.services.tract_profile import build_tract_profile

router = APIRouter(prefix="/tracts", tags=["tracts"])


class TractProfileResponse(BaseModel):
    geoid: str
    name: str | None = None
    state_fips: str
    gap: dict | None = None
    demographics: dict = Field(default_factory=dict)
    health: dict = Field(default_factory=dict)
    operational: dict = Field(default_factory=dict)
    energy: dict = Field(default_factory=dict)
    ai_analysis: dict = Field(default_factory=dict)


@router.get("/{geoid}/profile", response_model=TractProfileResponse)
def get_tract_profile(
    geoid: str,
    db: Session = Depends(get_session),
    state_fips: str = Query(..., min_length=2, max_length=2),
    analysis_run_id: uuid.UUID | None = Query(default=None),
    accessibility_run_id: uuid.UUID | None = Query(default=None),
    demographics_vintage: int | None = Query(default=None, ge=2010, le=2030),
) -> TractProfileResponse:
    try:
        resolved = require_state_fips(db, state_fips)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc

    profile = build_tract_profile(
        db,
        geoid=geoid,
        state_fips=resolved,
        analysis_run_id=analysis_run_id,
        accessibility_run_id=accessibility_run_id,
        demographics_vintage=demographics_vintage,
    )
    if profile is None:
        raise HTTPException(
            status_code=404,
            detail=f"Tract {geoid} not found for state_fips={resolved}",
        )
    return TractProfileResponse(**profile)
