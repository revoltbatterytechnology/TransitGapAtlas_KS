"""Helpers for resolving state and feed-import scope at query time.

The platform stores GTFS imports as immutable snapshots keyed by
``(feed_id, feed_import_id)``. Geographic filtering happens at the
query layer: a selected ``state_fips`` resolves to a set of feed ids, and a
``feed_import_id`` is the primary analytics scope when supplied.
"""

from __future__ import annotations

import uuid
from typing import Iterable

from sqlalchemy import ColumnElement, and_, or_, select
from sqlalchemy.orm import Session

from app.constants.us_states import DEFAULT_STATE_FIPS, find_state_by_fips
from app.db import models


def default_state_fips(db: Session) -> str:
    """Return the FIPS code of the state flagged as default (``KS`` for the PoC)."""
    fips = db.scalar(
        select(models.State.fips).where(models.State.is_default.is_(True))
    )
    return fips or DEFAULT_STATE_FIPS


def feed_ids_for_state(db: Session, state_fips: str) -> list[uuid.UUID]:
    rows = db.scalars(
        select(models.Feed.id).where(models.Feed.state_fips == state_fips)
    ).all()
    return list(rows)


def latest_feed_import_ids_for_state(
    db: Session, state_fips: str
) -> list[uuid.UUID]:
    """Latest ``FeedImport.id`` per agency feed for a state (succeeded only)."""
    feed_ids = feed_ids_for_state(db, state_fips)
    if not feed_ids:
        return []
    rows = db.execute(
        select(
            models.FeedImport.id,
            models.FeedImport.feed_id,
            models.FeedImport.created_at,
        )
        .where(
            models.FeedImport.feed_id.in_(feed_ids),
            models.FeedImport.status == "succeeded",
        )
        .order_by(
            models.FeedImport.feed_id,
            models.FeedImport.created_at.desc(),
        )
    ).all()
    seen: set[uuid.UUID] = set()
    out: list[uuid.UUID] = []
    for fid, afid, _ in rows:
        if afid in seen:
            continue
        seen.add(afid)
        out.append(fid)
    return out


def resolve_state_fips(db: Session, raw: str | None) -> str | None:
    """Validate a state_fips query param against the seeded ``states`` table.

    Returns ``None`` when ``raw`` is falsy. Raises ``ValueError`` on unknown codes.
    """
    if not raw:
        return None
    candidate = raw.strip()
    # Accept both FIPS digits and 2-letter USPS codes for convenience.
    if candidate.isalpha() and len(candidate) == 2:
        state = db.scalar(
            select(models.State).where(models.State.code == candidate.upper())
        )
        if state is None:
            raise ValueError(f"unknown state code: {raw!r}")
        return state.fips
    fips = candidate.zfill(2)
    if find_state_by_fips(fips) is None:
        # Fallback: also check the database (custom states).
        row = db.scalar(select(models.State.fips).where(models.State.fips == fips))
        if row is None:
            raise ValueError(f"unknown state_fips: {raw!r}")
    return fips


def require_state_fips(db: Session, raw: str | None) -> str:
    """Resolve ``state_fips`` or raise ``ValueError``. Used when param is mandatory."""
    if not raw or not str(raw).strip():
        raise ValueError("state_fips is required")
    resolved = resolve_state_fips(db, raw)
    if resolved is None:
        raise ValueError("state_fips is required")
    return resolved


def geoid_belongs_to_state(geoid: str, state_fips: str) -> bool:
    """True when GEOID prefix matches the 2-digit state FIPS."""
    return str(geoid).strip().startswith(state_fips.zfill(2))


def resolve_recorded_state_fips(
    *,
    state_fips: str | None = None,
    params_state_fips: str | None = None,
    scope_state_fips: str | None = None,
    legacy_default: str = DEFAULT_STATE_FIPS,
) -> str:
    """Pick the effective state for a run/job; unset PoC rows count as ``legacy_default``."""
    for raw in (state_fips, params_state_fips, scope_state_fips):
        if raw is None:
            continue
        candidate = str(raw).strip()
        if candidate:
            return candidate.zfill(2)
    return legacy_default.zfill(2)


def record_belongs_to_state(
    *,
    requested_state_fips: str,
    state_fips: str | None = None,
    params_state_fips: str | None = None,
    scope_state_fips: str | None = None,
    legacy_default: str = DEFAULT_STATE_FIPS,
) -> bool:
    resolved = resolve_recorded_state_fips(
        state_fips=state_fips,
        params_state_fips=params_state_fips,
        scope_state_fips=scope_state_fips,
        legacy_default=legacy_default,
    )
    return resolved == requested_state_fips.strip().zfill(2)


def async_job_state_filter(
    resolved_state_fips: str,
    *,
    legacy_default: str = DEFAULT_STATE_FIPS,
) -> ColumnElement[bool]:
    """SQLAlchemy filter for ``AsyncJob`` rows in the requested state."""
    resolved = resolved_state_fips.zfill(2)
    legacy = legacy_default.zfill(2)
    param = models.AsyncJob.params["state_fips"].astext
    scope = models.AsyncJob.scope["state_fips"].astext
    explicit = or_(param == resolved, scope == resolved)
    if resolved != legacy:
        return explicit
    unset = and_(
        or_(param.is_(None), param == ""),
        or_(scope.is_(None), scope == ""),
    )
    return or_(explicit, unset)


def nullable_column_state_filter(
    column,
    resolved_state_fips: str,
    *,
    legacy_default: str = DEFAULT_STATE_FIPS,
) -> ColumnElement[bool]:
    """Match rows with explicit ``state_fips``; null counts as legacy Kansas PoC only."""
    resolved = resolved_state_fips.zfill(2)
    legacy = legacy_default.zfill(2)
    if resolved == legacy:
        return or_(column == resolved, column.is_(None))
    return column == resolved


def analysis_run_state_filter(
    resolved_state_fips: str,
    *,
    legacy_default: str = DEFAULT_STATE_FIPS,
) -> ColumnElement[bool]:
    """SQLAlchemy filter for ``AnalysisRun`` rows in the requested state."""
    resolved = resolved_state_fips.zfill(2)
    legacy = legacy_default.zfill(2)
    col = models.AnalysisRun.state_fips
    param = models.AnalysisRun.params["state_fips"].astext
    explicit = or_(col == resolved, param == resolved)
    if resolved != legacy:
        return explicit
    unset = and_(col.is_(None), or_(param.is_(None), param == ""))
    return or_(explicit, unset)


def feeds_filter_for_scope(
    db: Session,
    *,
    feed_import_id: uuid.UUID | None = None,
    feed_ids: Iterable[uuid.UUID] | None = None,
    state_fips: str | None = None,
) -> dict[str, list[uuid.UUID] | uuid.UUID | None]:
    """Resolve a unified analytics scope.

    Precedence: ``feed_import_id`` > ``feed_ids`` > ``state_fips``.

    Returns a dict with the resolved keys; downstream callers can choose how
    strictly to apply them to SQL (e.g. ``WHERE s.feed_import_id = :fid``).
    """
    if feed_import_id is not None:
        return {
            "feed_import_id": feed_import_id,
            "feed_ids": None,
            "state_fips": None,
        }
    if feed_ids:
        return {
            "feed_import_id": None,
            "feed_ids": list(feed_ids),
            "state_fips": None,
        }
    if state_fips:
        return {
            "feed_import_id": None,
            "feed_ids": feed_ids_for_state(db, state_fips) or None,
            "state_fips": state_fips,
        }
    return {
        "feed_import_id": None,
        "feed_ids": None,
        "state_fips": None,
    }
