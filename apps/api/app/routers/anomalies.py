from __future__ import annotations

import uuid

from fastapi import APIRouter, Depends, HTTPException, Query, status
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.db import get_session
from app.db import models
from app.schemas.analyses import AnomalyRead, AnomalyRunCreate, AnomalyRunResult
from app.schemas.filters import ListFilters, list_filters_dep
from app.services.anomalies import list_rule_ids, run_anomaly_scan
from app.services.state_scope import feed_ids_for_state, resolve_state_fips

router = APIRouter(prefix="/anomalies", tags=["anomalies"])


@router.get("/rules", response_model=list[str])
def get_rules() -> list[str]:
    return list_rule_ids()


@router.post(
    "/scan",
    response_model=AnomalyRunResult,
    status_code=status.HTTP_200_OK,
)
def scan_anomalies(
    payload: AnomalyRunCreate,
    db: Session = Depends(get_session),
) -> AnomalyRunResult:
    try:
        resolved, counts, rules_run = run_anomaly_scan(
            db,
            feed_import_id=payload.feed_import_id,
            feed_id=payload.feed_id,
            rules=payload.rules,
            config=payload.config,
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    if resolved is None:
        raise HTTPException(
            status_code=404,
            detail="No feed_import resolved for the requested scope.",
        )
    db.commit()
    return AnomalyRunResult(
        feed_import_id=resolved,
        feed_id=payload.feed_id,
        rules_run=rules_run,
        counts_by_rule=counts,
        total=sum(counts.values()),
    )


@router.get("", response_model=list[AnomalyRead])
def list_anomalies(
    filters: ListFilters = Depends(list_filters_dep),
    rule: str | None = Query(default=None),
    db: Session = Depends(get_session),
) -> list[models.DataAnomaly]:
    stmt = select(models.DataAnomaly)
    if filters.feed_import_id is not None:
        stmt = stmt.where(models.DataAnomaly.feed_import_id == filters.feed_import_id)
    elif filters.feed_id is not None:
        stmt = stmt.join(
            models.FeedImport,
            models.FeedImport.id == models.DataAnomaly.feed_import_id,
        ).where(models.FeedImport.feed_id == filters.feed_id)
    elif filters.state_fips:
        try:
            resolved = resolve_state_fips(db, filters.state_fips)
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        feed_ids = feed_ids_for_state(db, resolved) if resolved else []
        if not feed_ids:
            return []
        stmt = stmt.join(
            models.FeedImport,
            models.FeedImport.id == models.DataAnomaly.feed_import_id,
        ).where(models.FeedImport.feed_id.in_(feed_ids))
    if rule:
        stmt = stmt.where(models.DataAnomaly.rule == rule)
    if filters.severity:
        stmt = stmt.where(models.DataAnomaly.severity.in_(filters.severity))
    stmt = (
        stmt.order_by(models.DataAnomaly.detected_at.desc())
        .offset(filters.offset)
        .limit(filters.limit)
    )
    return list(db.scalars(stmt).all())
