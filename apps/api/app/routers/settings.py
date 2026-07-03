"""User-tunable app settings (gap-analysis filters) persisted in the DB.

Replaces the previous browser ``localStorage`` storage so filters are shared
across devices and readable by the post-import auto-analysis chain.
"""

from __future__ import annotations

from fastapi import APIRouter, Depends
from sqlalchemy.orm import Session

from app.db import get_session
from app.schemas.settings import (
    GapAnalysisConfig,
    GapAnalysisScope,
    GapAnalysisScopeUpdate,
)
from app.services.app_settings import (
    GAP_CONFIG_KEY,
    GAP_SCOPE_KEY,
    get_gap_config,
    get_gap_scope,
    set_setting,
)

router = APIRouter(prefix="/settings", tags=["settings"])


@router.get("/gap-analysis", response_model=GapAnalysisConfig)
def read_gap_config(db: Session = Depends(get_session)) -> GapAnalysisConfig:
    return GapAnalysisConfig.model_validate(get_gap_config(db))


@router.put("/gap-analysis", response_model=GapAnalysisConfig)
def write_gap_config(
    payload: GapAnalysisConfig, db: Session = Depends(get_session)
) -> GapAnalysisConfig:
    set_setting(db, GAP_CONFIG_KEY, payload.model_dump())
    return payload


@router.get("/gap-scope", response_model=GapAnalysisScope | None)
def read_gap_scope(db: Session = Depends(get_session)) -> GapAnalysisScope | None:
    stored = get_gap_scope(db)
    return GapAnalysisScope.model_validate(stored) if stored else None


@router.put("/gap-scope", response_model=GapAnalysisScope | None)
def write_gap_scope(
    payload: GapAnalysisScopeUpdate, db: Session = Depends(get_session)
) -> GapAnalysisScope | None:
    value = payload.scope.model_dump() if payload.scope else None
    set_setting(db, GAP_SCOPE_KEY, value)
    return payload.scope
