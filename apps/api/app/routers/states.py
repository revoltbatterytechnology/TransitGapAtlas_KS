"""Read-only endpoints for the seeded ``states`` table.

Used by the web app's StateSelector dropdown.
"""

from __future__ import annotations

from fastapi import APIRouter, Depends, HTTPException, Query
from pydantic import BaseModel
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.db import get_session, models

router = APIRouter(prefix="/states", tags=["states"])


class StateRead(BaseModel):
    code: str
    fips: str
    name: str
    is_default: bool
    bbox: list[float] | None = None

    model_config = {"from_attributes": True}


def _bbox_from_geom(state: models.State) -> list[float] | None:
    """Convert the optional polygon bbox into ``[minLon, minLat, maxLon, maxLat]``."""
    if state.bbox is None:
        return None
    try:
        from shapely import wkb
        from sqlalchemy import func

    except Exception:
        return None
    # The mapped attribute is a string at SQL level; expose bbox via a
    # dedicated SELECT instead of trying to decode WKBElement here.
    return None


@router.get("", response_model=list[StateRead])
def list_states(
    db: Session = Depends(get_session),
    default_only: bool = Query(default=False, description="Return only the default state"),
) -> list[StateRead]:
    stmt = select(models.State).order_by(models.State.name)
    if default_only:
        stmt = stmt.where(models.State.is_default.is_(True))
    rows = db.scalars(stmt).all()
    out: list[StateRead] = []
    for row in rows:
        bbox = _state_bbox_to_list(db, row)
        out.append(
            StateRead(
                code=row.code,
                fips=row.fips,
                name=row.name,
                is_default=row.is_default,
                bbox=bbox,
            )
        )
    return out


def _state_bbox_to_list(db: Session, state: models.State) -> list[float] | None:
    from sqlalchemy import text

    row = db.execute(
        text(
            "SELECT ST_XMin(bbox) AS minx, ST_YMin(bbox) AS miny, "
            "ST_XMax(bbox) AS maxx, ST_YMax(bbox) AS maxy "
            "FROM states WHERE code = :code"
        ),
        {"code": state.code},
    ).first()
    if not row or row[0] is None:
        return None
    return [float(row[0]), float(row[1]), float(row[2]), float(row[3])]


@router.get("/{code}", response_model=StateRead)
def get_state(code: str, db: Session = Depends(get_session)) -> StateRead:
    candidate = code.strip().upper()
    state = db.get(models.State, candidate)
    if state is None:
        # Fallback: lookup by FIPS digits.
        state = db.scalar(select(models.State).where(models.State.fips == candidate.zfill(2)))
    if state is None:
        raise HTTPException(status_code=404, detail=f"state not found: {code!r}")
    return StateRead(
        code=state.code,
        fips=state.fips,
        name=state.name,
        is_default=state.is_default,
        bbox=_state_bbox_to_list(db, state),
    )
