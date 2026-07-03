from __future__ import annotations

import uuid

from fastapi import APIRouter, BackgroundTasks, Depends, HTTPException, Query, Response, status
from sqlalchemy import exists, func, select, text, tuple_
from sqlalchemy.orm import Session

from app.db import get_session, models
from app.schemas.analyses import (
    EnergyRunCreate,
    EnergyRunRead,
    FastsimResourcesRead,
    FleetEnergyTotals,
    PaginatedRouteEnergyResults,
    RouteEnergyResultRead,
)
from app.services.agency_geo_cache import get_or_build_agency_geo
from app.services.analysis_log import delete_run_log
from app.services.energy import (
    execute_energy_run_task,
    find_matching_energy_run,
    reset_energy_run_before_rerun,
    resolved_feed_import_id_for_fastsim_run,
)
from app.services.fastsim_specs import describe_fastsim_resources
from app.services.state_scope import (
    feed_ids_for_state,
    latest_feed_import_ids_for_state,
    resolve_state_fips,
)

router = APIRouter(prefix="/energy", tags=["energy"])


@router.get("/fastsim-resources", response_model=FastsimResourcesRead)
def get_fastsim_resources() -> FastsimResourcesRead:
    """Resolved FASTSim vehicle/cycle paths on disk (used by energy runs)."""
    return FastsimResourcesRead.model_validate(describe_fastsim_resources())


def _raise_missing_feed_import(feed_import_id: uuid.UUID) -> None:
    raise HTTPException(
        status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
        detail=f"feed_import_id not found: {feed_import_id}",
    )


def _raise_missing_agency_feed(feed_id: uuid.UUID) -> None:
    raise HTTPException(
        status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
        detail=f"feed_id not found: {feed_id}",
    )


def _raise_missing_fastsim_run(run_id: uuid.UUID) -> None:
    raise HTTPException(
        status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
        detail=f"fastsim run not found: {run_id}",
    )


def _require_feed_import(db: Session, feed_import_id: uuid.UUID) -> models.FeedImport:
    fi = db.get(models.FeedImport, feed_import_id)
    if fi is None:
        _raise_missing_feed_import(feed_import_id)
    return fi


def _require_agency_feed(db: Session, feed_id: uuid.UUID) -> models.Feed:
    feed = db.get(models.Feed, feed_id)
    if feed is None:
        _raise_missing_agency_feed(feed_id)
    return feed


def _require_fastsim_run(db: Session, run_id: uuid.UUID) -> models.FastsimRun:
    run = db.get(models.FastsimRun, run_id)
    if run is None:
        _raise_missing_fastsim_run(run_id)
    return run


def _route_energy_reads(
    db: Session, run_uuid: uuid.UUID, rows: list[models.RouteEnergyResult]
) -> list[RouteEnergyResultRead]:
    run = db.get(models.FastsimRun, run_uuid)
    fiid = resolved_feed_import_id_for_fastsim_run(db, run)
    lookup: dict[tuple[uuid.UUID, uuid.UUID, str], models.Route] = {}
    if fiid is not None and rows:
        keys = list({(r.feed_id, fiid, r.route_id) for r in rows})
        stmt = select(models.Route).where(
            tuple_(
                models.Route.feed_id,
                models.Route.feed_import_id,
                models.Route.route_id,
            ).in_(keys)
        )
        for rt in db.scalars(stmt):
            lookup[(rt.feed_id, rt.feed_import_id, rt.route_id)] = rt
    out: list[RouteEnergyResultRead] = []
    for r in rows:
        base = RouteEnergyResultRead.model_validate(r)
        if fiid is not None:
            rt = lookup.get((r.feed_id, fiid, r.route_id))
            if rt is not None:
                base = base.model_copy(
                    update={
                        "feed_import_id": fiid,
                        "route_pk": rt.pk,
                        "route_short_name": rt.short_name,
                        "route_long_name": rt.long_name,
                    }
                )
        out.append(base)
    return out


def _fleet_energy_totals_for_run(db: Session, run_uuid: uuid.UUID) -> FleetEnergyTotals:
    route_count = int(
        db.scalar(
            select(func.count())
            .select_from(models.RouteEnergyResult)
            .where(models.RouteEnergyResult.fastsim_run_id == run_uuid)
        )
        or 0
    )
    if route_count == 0:
        return FleetEnergyTotals(route_count=0, diesel_kwh_total=None, bev_kwh_total=None)

    diesel_sum_raw = db.scalar(
        select(func.sum(models.RouteEnergyResult.energy_kwh)).where(
            models.RouteEnergyResult.fastsim_run_id == run_uuid
        )
    )
    try:
        dtot = float(diesel_sum_raw) if diesel_sum_raw is not None else 0.0
    except (TypeError, ValueError):
        dtot = 0.0
    diesel_kwh_total: float | None = dtot if dtot > 0 else None

    bev_sum = 0.0
    bev_seen = False
    raw_rows = db.scalars(
        select(models.RouteEnergyResult.raw_result).where(
            models.RouteEnergyResult.fastsim_run_id == run_uuid
        )
    ).all()
    for raw in raw_rows:
        if not isinstance(raw, dict):
            continue
        specs = raw.get("specs")
        if not isinstance(specs, dict):
            continue
        bev = specs.get("bev")
        if not isinstance(bev, dict):
            continue
        v = bev.get("energy_kwh")
        try:
            if v is not None:
                bev_seen = True
                bev_sum += float(v)
        except (TypeError, ValueError):
            continue
    if not bev_seen:
        return FleetEnergyTotals(
            route_count=route_count, diesel_kwh_total=diesel_kwh_total, bev_kwh_total=None
        )
    return FleetEnergyTotals(
        route_count=route_count,
        diesel_kwh_total=diesel_kwh_total,
        bev_kwh_total=bev_sum if bev_sum > 0 else 0.0,
    )


def _resolve_allowed_agency_ids(
    db: Session,
    *,
    run_uuid: uuid.UUID,
    agency_id: uuid.UUID | None,
    county_fips: str | None,
    tract_geoid: str | None,
    census_year: int | None,
) -> set[uuid.UUID] | None:
    allowed: set[uuid.UUID] | None = None
    if agency_id is not None:
        allowed = {agency_id}

    if county_fips or tract_geoid:
        run_feed_import_id = db.scalar(
            select(models.FastsimRun.feed_import_id).where(models.FastsimRun.id == run_uuid)
        )
        geo_ids: set[uuid.UUID] = set()
        if run_feed_import_id is not None and census_year is not None:
            feed_import = db.get(models.FeedImport, run_feed_import_id)
            feed = (
                db.get(models.Feed, feed_import.feed_id)
                if feed_import is not None
                else None
            )
            if feed is not None:
                cards = get_or_build_agency_geo(
                    db,
                    feed_import_id=run_feed_import_id,
                    census_year=census_year,
                    state_fips=feed.state_fips,
                    county_fips=county_fips,
                    tract_geoid=tract_geoid,
                )
                geo_ids = {card.id for card in cards}
        allowed = geo_ids if allowed is None else (allowed & geo_ids)

    return allowed


def _route_ids_for_tract(
    db: Session,
    *,
    feed_import_id: uuid.UUID,
    census_year: int,
    tract_geoid: str,
) -> set[str]:
    """Return GTFS route_id strings that have at least one stop inside the tract."""
    rows = db.execute(
        text(
            """
            SELECT DISTINCT r.route_id
              FROM stops s
              JOIN stop_times st
                ON st.feed_id = s.feed_id
               AND st.feed_import_id = s.feed_import_id
               AND st.stop_id = s.stop_id
              JOIN trips t
                ON t.feed_id = st.feed_id
               AND t.feed_import_id = st.feed_import_id
               AND t.trip_id = st.trip_id
              JOIN routes r
                ON r.feed_id = t.feed_id
               AND r.feed_import_id = t.feed_import_id
               AND r.route_id = t.route_id
              JOIN census_geographies cg
                ON cg.geoid = :tract_geoid
               AND cg.geo_type = 'tract'
               AND cg.vintage = :census_year
               AND cg.geom IS NOT NULL
               AND ST_Intersects(s.geom, cg.geom)
             WHERE s.feed_import_id = :feed_import_id
               AND s.geom IS NOT NULL
            """
        ),
        {
            "feed_import_id": feed_import_id,
            "census_year": census_year,
            "tract_geoid": tract_geoid,
        },
    ).all()
    return {row[0] for row in rows}


def _route_energy_reads_multi(
    db: Session, rows: list[models.RouteEnergyResult]
) -> list[RouteEnergyResultRead]:
    by_run: dict[uuid.UUID, list[models.RouteEnergyResult]] = {}
    for row in rows:
        by_run.setdefault(row.fastsim_run_id, []).append(row)
    out: list[RouteEnergyResultRead] = []
    for run_uuid, run_rows in by_run.items():
        out.extend(_route_energy_reads(db, run_uuid, run_rows))
    return out


def _fastsim_run_scope_conds(
    db: Session,
    *,
    feed_import_id: uuid.UUID | None,
    state_fips: str | None,
) -> list | None:
    """Succeeded-run filters; ``None`` when state scope matches no feeds."""
    run_conds: list = [models.FastsimRun.status == "succeeded"]
    if feed_import_id is not None:
        run_conds.append(models.FastsimRun.feed_import_id == feed_import_id)
    if state_fips:
        try:
            resolved = resolve_state_fips(db, state_fips)
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        feed_ids = feed_ids_for_state(db, resolved) if resolved else []
        if not feed_ids:
            return None
        run_conds.append(
            exists(
                select(1)
                .select_from(models.FeedImport)
                .where(
                    models.FeedImport.id == models.FastsimRun.feed_import_id,
                    models.FeedImport.feed_id.in_(feed_ids),
                )
            )
        )
    return run_conds


def _feed_import_ids_for_run_scope(db: Session, run_conds: list) -> list[uuid.UUID]:
    return list(
        db.scalars(
            select(models.FastsimRun.feed_import_id)
            .where(*run_conds)
            .where(models.FastsimRun.feed_import_id.is_not(None))
            .distinct()
        ).all()
    )


def _resolve_allowed_agency_ids_for_scope(
    db: Session,
    *,
    run_conds: list,
    agency_id: uuid.UUID | None,
    county_fips: str | None,
    tract_geoid: str | None,
    census_year: int | None,
) -> set[uuid.UUID] | None:
    allowed: set[uuid.UUID] | None = None
    if agency_id is not None:
        allowed = {agency_id}

    if county_fips or tract_geoid:
        geo_ids: set[uuid.UUID] = set()
        if census_year is not None:
            for fiid in _feed_import_ids_for_run_scope(db, run_conds):
                feed_import = db.get(models.FeedImport, fiid)
                feed = (
                    db.get(models.Feed, feed_import.feed_id)
                    if feed_import is not None
                    else None
                )
                if feed is not None:
                    cards = get_or_build_agency_geo(
                        db,
                        feed_import_id=fiid,
                        census_year=census_year,
                        state_fips=feed.state_fips,
                        county_fips=county_fips,
                        tract_geoid=tract_geoid,
                    )
                    geo_ids.update(card.id for card in cards)
        allowed = geo_ids if allowed is None else (allowed & geo_ids)

    return allowed


def _empty_energy_results(
    *,
    limit: int,
    offset: int,
    fastsim_run_id: uuid.UUID | None = None,
) -> PaginatedRouteEnergyResults:
    return PaginatedRouteEnergyResults(
        items=[],
        total=0,
        limit=limit,
        offset=offset,
        fastsim_run_id=fastsim_run_id,
        fleet_totals=None,
    )


def _run_feed_import_id_subquery():
    return (
        select(models.FastsimRun.feed_import_id)
        .where(models.FastsimRun.id == models.RouteEnergyResult.fastsim_run_id)
        .correlate(models.RouteEnergyResult)
        .scalar_subquery()
    )


def _list_energy_results_all_runs(
    db: Session,
    *,
    route_id: str | None,
    feed_import_id: uuid.UUID | None,
    feed_id: uuid.UUID | None,
    agency_id: uuid.UUID | None,
    county_fips: str | None,
    tract_geoid: str | None,
    census_year: int | None,
    state_fips: str | None,
    limit: int,
    offset: int,
) -> PaginatedRouteEnergyResults:
    run_conds = _fastsim_run_scope_conds(
        db, feed_import_id=feed_import_id, state_fips=state_fips
    )
    if run_conds is None:
        return _empty_energy_results(limit=limit, offset=offset)

    run_ids = list(db.scalars(select(models.FastsimRun.id).where(*run_conds)).all())
    if not run_ids:
        return _empty_energy_results(limit=limit, offset=offset)

    conds = [models.RouteEnergyResult.fastsim_run_id.in_(run_ids)]
    if route_id:
        conds.append(models.RouteEnergyResult.route_id.ilike(f"%{route_id}%"))
    if feed_id is not None:
        conds.append(models.RouteEnergyResult.feed_id == feed_id)

    allowed_agency_ids = _resolve_allowed_agency_ids_for_scope(
        db,
        run_conds=run_conds,
        agency_id=agency_id,
        county_fips=county_fips,
        tract_geoid=tract_geoid,
        census_year=census_year,
    )
    if allowed_agency_ids is not None:
        if not allowed_agency_ids:
            return _empty_energy_results(limit=limit, offset=offset)
        route_match = (
            select(models.Route.pk)
            .where(
                models.Route.feed_id == models.RouteEnergyResult.feed_id,
                models.Route.route_id == models.RouteEnergyResult.route_id,
                models.Route.feed_import_id == _run_feed_import_id_subquery(),
                models.Route.agency_id.in_(allowed_agency_ids),
            )
            .correlate(models.RouteEnergyResult)
        )
        conds.append(exists(route_match))

    if tract_geoid and census_year is not None:
        tract_pairs: list[tuple[uuid.UUID, str]] = []
        for fiid in _feed_import_ids_for_run_scope(db, run_conds):
            for rid in _route_ids_for_tract(
                db,
                feed_import_id=fiid,
                census_year=census_year,
                tract_geoid=tract_geoid,
            ):
                tract_pairs.append((fiid, rid))
        if not tract_pairs:
            return _empty_energy_results(limit=limit, offset=offset)
        conds.append(
            tuple_(
                _run_feed_import_id_subquery(),
                models.RouteEnergyResult.route_id,
            ).in_(tract_pairs)
        )

    total = db.scalar(select(func.count()).select_from(models.RouteEnergyResult).where(*conds))
    total_i = int(total or 0)

    rows = db.scalars(
        select(models.RouteEnergyResult)
        .join(models.FastsimRun, models.FastsimRun.id == models.RouteEnergyResult.fastsim_run_id)
        .where(*conds)
        .order_by(
            models.FastsimRun.finished_at.desc().nulls_last(),
            models.FastsimRun.created_at.desc(),
            models.RouteEnergyResult.route_id,
        )
        .offset(offset)
        .limit(limit)
    ).all()

    return PaginatedRouteEnergyResults(
        items=_route_energy_reads_multi(db, list(rows)),
        total=total_i,
        limit=limit,
        offset=offset,
        fastsim_run_id=None,
        fleet_totals=None,
    )


@router.get("/results", response_model=PaginatedRouteEnergyResults)
def list_energy_results(
    db: Session = Depends(get_session),
    route_id: str | None = Query(default=None, description="Case-insensitive substring match on route_id"),
    fastsim_run_id: uuid.UUID | None = Query(default=None, description="Explicit run; overrides feed_import_id"),
    all_runs: bool = Query(
        default=True,
        description="Include results from every succeeded FASTSim run (not only the latest).",
    ),
    feed_import_id: uuid.UUID | None = Query(
        default=None,
        description="With all_runs: restrict to runs for this import. Otherwise: latest succeeded run for that snapshot.",
    ),
    state_fips: str | None = Query(
        default=None,
        description="With all_runs: restrict to runs whose feed import belongs to this state.",
    ),
    feed_id: uuid.UUID | None = Query(
        default=None, description="Restrict to routes of one GTFS feed (feeds.id)."
    ),
    agency_id: uuid.UUID | None = Query(
        default=None, description="Restrict to routes operated by one agency (agencies.id)."
    ),
    county_fips: str | None = Query(
        default=None, description="Restrict to agencies serving this county (needs census_year)."
    ),
    tract_geoid: str | None = Query(
        default=None, description="Restrict to agencies serving this tract (needs census_year)."
    ),
    census_year: int | None = Query(
        default=None, description="Census vintage used to resolve county_fips/tract_geoid."
    ),
    limit: int = Query(default=50, ge=1, le=500),
    offset: int = Query(default=0, ge=0),
) -> PaginatedRouteEnergyResults:
    if feed_import_id is not None:
        _require_feed_import(db, feed_import_id)
    if (county_fips or tract_geoid) and census_year is None:
        raise HTTPException(
            status_code=400,
            detail="census_year is required when filtering by county_fips or tract_geoid",
        )

    if all_runs and fastsim_run_id is None:
        return _list_energy_results_all_runs(
            db,
            route_id=route_id,
            feed_import_id=feed_import_id,
            feed_id=feed_id,
            agency_id=agency_id,
            county_fips=county_fips,
            tract_geoid=tract_geoid,
            census_year=census_year,
            state_fips=state_fips,
            limit=limit,
            offset=offset,
        )

    run_uuid: uuid.UUID | None = fastsim_run_id
    if run_uuid is not None:
        _require_fastsim_run(db, run_uuid)
    elif feed_import_id is not None:
        run_uuid = db.scalar(
            select(models.FastsimRun.id)
            .where(models.FastsimRun.status == "succeeded")
            .where(models.FastsimRun.feed_import_id == feed_import_id)
            .order_by(
                models.FastsimRun.finished_at.desc().nulls_last(),
                models.FastsimRun.created_at.desc(),
            )
            .limit(1)
        )
    else:
        run_uuid = db.scalar(
            select(models.FastsimRun.id)
            .where(models.FastsimRun.status == "succeeded")
            .order_by(
                models.FastsimRun.finished_at.desc().nulls_last(),
                models.FastsimRun.created_at.desc(),
            )
            .limit(1)
        )
    if run_uuid is None:
        return _empty_energy_results(limit=limit, offset=offset)

    conds = [models.RouteEnergyResult.fastsim_run_id == run_uuid]
    if route_id:
        conds.append(models.RouteEnergyResult.route_id.ilike(f"%{route_id}%"))
    if feed_id is not None:
        conds.append(models.RouteEnergyResult.feed_id == feed_id)

    allowed_agency_ids = _resolve_allowed_agency_ids(
        db,
        run_uuid=run_uuid,
        agency_id=agency_id,
        county_fips=county_fips,
        tract_geoid=tract_geoid,
        census_year=census_year,
    )
    run_feed_import_id = db.scalar(
        select(models.FastsimRun.feed_import_id).where(models.FastsimRun.id == run_uuid)
    )

    if allowed_agency_ids is not None:
        if not allowed_agency_ids:
            return _empty_energy_results(
                limit=limit, offset=offset, fastsim_run_id=run_uuid
            )
        route_match = select(models.Route.pk).where(
            models.Route.feed_id == models.RouteEnergyResult.feed_id,
            models.Route.route_id == models.RouteEnergyResult.route_id,
            models.Route.agency_id.in_(allowed_agency_ids),
        )
        if run_feed_import_id is not None:
            route_match = route_match.where(
                models.Route.feed_import_id == run_feed_import_id
            )
        conds.append(exists(route_match))

    if tract_geoid and census_year is not None and run_feed_import_id is not None:
        tract_route_ids = _route_ids_for_tract(
            db,
            feed_import_id=run_feed_import_id,
            census_year=census_year,
            tract_geoid=tract_geoid,
        )
        if not tract_route_ids:
            return _empty_energy_results(
                limit=limit, offset=offset, fastsim_run_id=run_uuid
            )
        conds.append(models.RouteEnergyResult.route_id.in_(tract_route_ids))

    total = db.scalar(select(func.count()).select_from(models.RouteEnergyResult).where(*conds))
    total_i = int(total or 0)

    rows = db.scalars(
        select(models.RouteEnergyResult)
        .where(*conds)
        .order_by(models.RouteEnergyResult.route_id)
        .offset(offset)
        .limit(limit)
    ).all()

    fleet_totals = _fleet_energy_totals_for_run(db, run_uuid)

    return PaginatedRouteEnergyResults(
        items=_route_energy_reads(db, run_uuid, list(rows)),
        total=total_i,
        limit=limit,
        offset=offset,
        fastsim_run_id=run_uuid,
        fleet_totals=fleet_totals,
    )


@router.post(
    "/runs",
    response_model=EnergyRunRead,
    status_code=status.HTTP_202_ACCEPTED,
)
def create_energy_run(
    payload: EnergyRunCreate,
    background_tasks: BackgroundTasks,
    db: Session = Depends(get_session),
) -> models.FastsimRun:
    if payload.feed_import_id is not None:
        _require_feed_import(db, payload.feed_import_id)
    if payload.feed_id is not None:
        _require_agency_feed(db, payload.feed_id)

    snapshot = payload.model_dump(mode="json", exclude_none=True)
    snapshot.pop("feed_import_id", None)
    snapshot.pop("vehicle_template_id", None)
    if payload.feed_import_id is not None:
        snapshot.pop("feed_id", None)

    existing = find_matching_energy_run(
        db,
        feed_import_id=payload.feed_import_id,
        vehicle_template_id=payload.vehicle_template_id,
        config_snapshot=snapshot,
    )
    if existing is not None:
        if existing.status in ("queued", "running"):
            return existing
        reset_energy_run_before_rerun(db, existing)
        db.commit()
        db.refresh(existing)
        background_tasks.add_task(execute_energy_run_task, existing.id)
        return existing

    run = models.FastsimRun(
        feed_import_id=payload.feed_import_id,
        vehicle_template_id=payload.vehicle_template_id,
        status="queued",
        config_snapshot=snapshot,
    )
    db.add(run)
    db.commit()
    db.refresh(run)
    background_tasks.add_task(execute_energy_run_task, run.id)
    return run


@router.post(
    "/runs/statewide",
    response_model=list[EnergyRunRead],
    status_code=status.HTTP_202_ACCEPTED,
)
def create_statewide_energy_runs(
    background_tasks: BackgroundTasks,
    db: Session = Depends(get_session),
    state_fips: str = Query(...),
) -> list[models.FastsimRun]:
    """Queue one energy run per latest succeeded feed import for the given state."""
    try:
        resolved = resolve_state_fips(db, state_fips)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    if not resolved:
        raise HTTPException(status_code=400, detail="state_fips is required")

    feed_import_ids = latest_feed_import_ids_for_state(db, resolved)
    if not feed_import_ids:
        raise HTTPException(
            status_code=404,
            detail=f"No succeeded feed imports found for state {state_fips!r}",
        )

    runs: list[models.FastsimRun] = []
    for fi_id in feed_import_ids:
        snapshot: dict = {}
        existing = find_matching_energy_run(
            db,
            feed_import_id=fi_id,
            vehicle_template_id=None,
            config_snapshot=snapshot,
        )
        if existing is not None:
            if existing.status in ("queued", "running"):
                runs.append(existing)
                continue
            reset_energy_run_before_rerun(db, existing)
            db.commit()
            db.refresh(existing)
            background_tasks.add_task(execute_energy_run_task, existing.id)
            runs.append(existing)
            continue

        run = models.FastsimRun(
            feed_import_id=fi_id,
            vehicle_template_id=None,
            status="queued",
            config_snapshot=snapshot,
        )
        db.add(run)
        db.commit()
        db.refresh(run)
        background_tasks.add_task(execute_energy_run_task, run.id)
        runs.append(run)

    return runs


@router.get("/runs", response_model=list[EnergyRunRead])
def list_energy_runs(
    db: Session = Depends(get_session),
    feed_import_id: uuid.UUID | None = Query(default=None),
    state_fips: str | None = Query(default=None),
    status_filter: str | None = Query(default=None, alias="status"),
    limit: int = Query(default=50, ge=1, le=200),
    offset: int = Query(default=0, ge=0),
) -> list[EnergyRunRead]:
    if feed_import_id is not None:
        _require_feed_import(db, feed_import_id)

    stmt = select(models.FastsimRun).order_by(models.FastsimRun.created_at.desc())
    if feed_import_id is not None:
        stmt = stmt.where(models.FastsimRun.feed_import_id == feed_import_id)
    if status_filter:
        stmt = stmt.where(models.FastsimRun.status == status_filter)
    if state_fips:
        try:
            from app.services.state_scope import feed_ids_for_state, resolve_state_fips

            resolved = resolve_state_fips(db, state_fips)
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        feed_ids = feed_ids_for_state(db, resolved) if resolved else []
        if not feed_ids:
            return []
        stmt = stmt.join(
            models.FeedImport,
            models.FeedImport.id == models.FastsimRun.feed_import_id,
        ).where(models.FeedImport.feed_id.in_(feed_ids))
    runs = list(db.scalars(stmt.offset(offset).limit(limit)).all())
    if not runs:
        return []
    run_ids = [r.id for r in runs]
    count_rows = db.execute(
        select(
            models.RouteEnergyResult.fastsim_run_id,
            func.count(models.RouteEnergyResult.id),
        )
        .where(models.RouteEnergyResult.fastsim_run_id.in_(run_ids))
        .group_by(models.RouteEnergyResult.fastsim_run_id)
    ).all()
    counts = {row[0]: int(row[1]) for row in count_rows}
    return [
        EnergyRunRead.model_validate(r).model_copy(
            update={"routes_count": counts.get(r.id, 0)},
        )
        for r in runs
    ]


@router.get("/runs/{run_id}/results", response_model=list[RouteEnergyResultRead])
def list_energy_run_results(
    run_id: uuid.UUID,
    db: Session = Depends(get_session),
    limit: int = Query(default=500, ge=1, le=5000),
    offset: int = Query(default=0, ge=0),
) -> list[RouteEnergyResultRead]:
    _require_fastsim_run(db, run_id)
    rows = db.scalars(
        select(models.RouteEnergyResult)
        .where(models.RouteEnergyResult.fastsim_run_id == run_id)
        .order_by(models.RouteEnergyResult.route_id)
        .offset(offset)
        .limit(limit)
    ).all()
    return _route_energy_reads(db, run_id, list(rows))


@router.get("/runs/{run_id}", response_model=EnergyRunRead)
def get_energy_run(run_id: uuid.UUID, db: Session = Depends(get_session)) -> models.FastsimRun:
    return _require_fastsim_run(db, run_id)


@router.delete(
    "/runs/{run_id}",
    status_code=status.HTTP_204_NO_CONTENT,
    summary="Delete a FASTSim run and its stored route_energy_results rows",
)
def delete_energy_run(run_id: uuid.UUID, db: Session = Depends(get_session)) -> Response:
    run = _require_fastsim_run(db, run_id)
    db.delete(run)
    db.commit()
    delete_run_log("energy", run_id)
    return Response(status_code=status.HTTP_204_NO_CONTENT)
