from __future__ import annotations

import uuid
from collections.abc import Sequence

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.db import models
from app.schemas.feeds import AgencyImportSummary
from app.schemas.catalog import AgencyRead


def agencies_for_imports(
    db: Session,
    feed_imports: Sequence[models.FeedImport],
) -> dict[uuid.UUID, list[AgencyImportSummary]]:
    if not feed_imports:
        return {}

    import_ids = [fi.id for fi in feed_imports]

    route_counts: dict[tuple[uuid.UUID, uuid.UUID], int] = {}
    for imp_id, agency_id, n in db.execute(
        select(
            models.Route.feed_import_id,
            models.Route.agency_id,
            func.count(func.distinct(models.Route.route_id)),
        )
        .where(
            models.Route.feed_import_id.in_(import_ids),
            models.Route.agency_id.isnot(None),
        )
        .group_by(models.Route.feed_import_id, models.Route.agency_id)
    ).all():
        count = int(n or 0)
        if count > 0:
            route_counts[(imp_id, agency_id)] = count

    agency_ids = {aid for _, aid in route_counts}
    agencies_by_id: dict[uuid.UUID, models.Agency] = {}
    if agency_ids:
        for agency in db.scalars(
            select(models.Agency).where(models.Agency.id.in_(agency_ids))
        ).all():
            agencies_by_id[agency.id] = agency

    out: dict[uuid.UUID, list[AgencyImportSummary]] = {iid: [] for iid in import_ids}
    for fi in feed_imports:
        cards: list[AgencyImportSummary] = []
        for (imp_id, aid), route_count in route_counts.items():
            if imp_id != fi.id:
                continue
            agency = agencies_by_id.get(aid)
            if agency is None:
                continue
            cards.append(
                AgencyImportSummary(
                    id=aid,
                    name=agency.name,
                    gtfs_agency_id=agency.gtfs_agency_id,
                    feed_id=agency.feed_id,
                    data_source=agency.data_source,
                    route_count=route_count,
                )
            )
        cards.sort(key=lambda c: (-c.route_count, c.name.lower()))
        out[fi.id] = cards
    return out


def agencies_for_import(
    db: Session,
    feed_import: models.FeedImport,
) -> list[AgencyImportSummary]:
    return agencies_for_imports(db, [feed_import]).get(feed_import.id, [])


def _latest_succeeded_import_ids(
    db: Session, feed_ids: set[uuid.UUID]
) -> dict[uuid.UUID, uuid.UUID]:
    out: dict[uuid.UUID, uuid.UUID] = {}
    for feed_id in feed_ids:
        imp_id = db.scalar(
            select(models.FeedImport.id)
            .where(
                models.FeedImport.feed_id == feed_id,
                models.FeedImport.status == "succeeded",
            )
            .order_by(models.FeedImport.created_at.desc())
            .limit(1)
        )
        if imp_id is not None:
            out[feed_id] = imp_id
    return out


def _all_succeeded_import_ids(
    db: Session, feed_ids: set[uuid.UUID]
) -> set[uuid.UUID]:
    """Every succeeded import id across the given feeds (not just the latest)."""
    if not feed_ids:
        return set()
    rows = db.scalars(
        select(models.FeedImport.id).where(
            models.FeedImport.feed_id.in_(feed_ids),
            models.FeedImport.status == "succeeded",
        )
    ).all()
    return set(rows)


def route_counts_for_agencies(
    db: Session,
    agencies: Sequence[models.Agency],
    *,
    feed_import_id: uuid.UUID | None = None,
) -> dict[uuid.UUID, int]:
    """Distinct route counts per agency.

    When ``feed_import_id`` is given, count routes for that one snapshot. Otherwise
    count distinct ``route_id`` across **all** succeeded imports for each agency's
    feed (not just the latest snapshot) — ``COUNT(DISTINCT route_id)`` keeps a route
    that appears in multiple snapshots from being double-counted.
    """
    if not agencies:
        return {}

    agency_ids = [a.id for a in agencies]
    counts: dict[uuid.UUID, int] = {aid: 0 for aid in agency_ids}

    if feed_import_id is not None:
        import_ids = {feed_import_id}
    else:
        feed_ids = {a.feed_id for a in agencies if a.feed_id is not None}
        import_ids = _all_succeeded_import_ids(db, feed_ids)

    if not import_ids:
        return counts

    for agency_id, n in db.execute(
        select(
            models.Route.agency_id,
            func.count(func.distinct(models.Route.route_id)),
        )
        .where(
            models.Route.feed_import_id.in_(import_ids),
            models.Route.agency_id.in_(agency_ids),
            models.Route.agency_id.isnot(None),
        )
        .group_by(models.Route.agency_id)
    ).all():
        if agency_id is not None:
            counts[agency_id] = int(n or 0)
    return counts


def agencies_to_read(
    db: Session,
    agencies: Sequence[models.Agency],
    *,
    feed_import_id: uuid.UUID | None = None,
) -> list[AgencyRead]:
    counts = route_counts_for_agencies(
        db, agencies, feed_import_id=feed_import_id
    )
    out: list[AgencyRead] = []
    for agency in agencies:
        base = AgencyRead.model_validate(agency).model_dump()
        base["route_count"] = counts.get(agency.id, 0)
        out.append(AgencyRead.model_validate(base))
    return out
