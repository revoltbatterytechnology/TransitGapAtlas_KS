"""Route energy from FASTSim or SQL placeholder."""

from __future__ import annotations

import logging
import uuid
from datetime import datetime
from sqlalchemy import case, delete, select, text
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.orm import Session

from app.config import get_settings
from app.db import SessionLocal, models
from app.services.analysis_log import RunLogger
from app.services.fastsim_specs import describe_fastsim_resources, resolved_vehicle_specs
from app.services.route_distances import ROUTE_DISTANCE_CTE, ROUTE_SHAPE_LENGTHS_CTE
from app.services.route_operations_metrics import (
    DEFAULT_DWELL_SEC,
    fetch_route_operations_metrics_bulk,
    route_energy_operation_multipliers,
)

logger = logging.getLogger(__name__)

DEFAULT_CO2_KG_PER_KWH = 0.40


def find_matching_energy_run(
    db: Session,
    *,
    feed_import_id: uuid.UUID | None,
    vehicle_template_id: uuid.UUID | None,
    config_snapshot: dict,
) -> models.FastsimRun | None:
    """Latest run with same ingest scope + vehicle template + snapshot (request identity)."""

    clauses = [
        models.FastsimRun.vehicle_template_id == vehicle_template_id,
        models.FastsimRun.config_snapshot == config_snapshot,
    ]
    if feed_import_id is not None:
        clauses.append(models.FastsimRun.feed_import_id == feed_import_id)
    else:
        clauses.append(models.FastsimRun.feed_import_id.is_(None))

    stmt = (
        select(models.FastsimRun)
        .where(*clauses)
        .order_by(models.FastsimRun.created_at.desc())
        .limit(1)
    )
    return db.scalars(stmt).first()


def reset_energy_run_before_rerun(db: Session, run: models.FastsimRun) -> None:
    """Clear route rows and timestamps so POST can re-queue the same logical run."""

    db.execute(delete(models.RouteEnergyResult).where(models.RouteEnergyResult.fastsim_run_id == run.id))
    run.status = "queued"
    run.error_log = None
    run.started_at = None
    run.finished_at = None


def queue_energy_run_for_feed_import(
    db: Session,
    feed_import_id: uuid.UUID,
    *,
    vehicle_template_id: uuid.UUID | None = None,
    config_snapshot: dict | None = None,
) -> models.FastsimRun | None:
    """Create or reset a FASTSim run scoped to one feed import snapshot."""

    fi = db.get(models.FeedImport, feed_import_id)
    if fi is None or fi.status != "succeeded":
        return None

    snapshot = dict(config_snapshot or {})
    existing = find_matching_energy_run(
        db,
        feed_import_id=feed_import_id,
        vehicle_template_id=vehicle_template_id,
        config_snapshot=snapshot,
    )
    if existing is not None:
        if existing.status in ("queued", "running"):
            return existing
        reset_energy_run_before_rerun(db, existing)
        db.commit()
        db.refresh(existing)
        return existing

    run = models.FastsimRun(
        feed_import_id=feed_import_id,
        vehicle_template_id=vehicle_template_id,
        status="queued",
        config_snapshot=snapshot,
    )
    db.add(run)
    db.commit()
    db.refresh(run)
    return run


def execute_energy_run_task(run_id: uuid.UUID) -> None:
    """Background entry point for one FASTSim run."""

    session = SessionLocal()
    try:
        run_energy_simulation(session, fastsim_run_id=run_id)
        session.commit()
    except Exception:
        session.rollback()
        raise
    finally:
        session.close()


def run_energy_after_import(feed_import_id: uuid.UUID) -> None:
    """Queue and execute FASTSim for a succeeded import (used after ingest + pipeline).

    Stores the resulting ``fastsim_run.id`` in ``feed_import.metadata_json.energy_run_id``
    so the FeedImports UI can deep-link to the energy results without a separate query.
    """

    session = SessionLocal()
    try:
        run = queue_energy_run_for_feed_import(session, feed_import_id)
        if run is None:
            return
        fi = session.get(models.FeedImport, feed_import_id)
        if fi is not None:
            meta = dict(fi.metadata_json or {})
            meta["energy_run_id"] = str(run.id)
            fi.metadata_json = meta
            session.commit()
        execute_energy_run_task(run.id)
    finally:
        session.close()


def _distinct_feed_pairs_for_routes(
    db: Session, route_ids: frozenset[str]
) -> list[tuple[uuid.UUID, uuid.UUID]]:
    stmt = (
        select(models.Route.feed_id, models.Route.feed_import_id)
        .where(models.Route.route_id.in_(list(route_ids)))
        .distinct()
    )
    rows = db.execute(stmt).all()
    return [(row[0], row[1]) for row in rows]


def _resolve_feed_scope(
    db: Session, run: models.FastsimRun, cfg: dict
) -> tuple[uuid.UUID | None, uuid.UUID | None, str | None]:
    route_filter = _route_ids_from_config(cfg)

    if run.feed_import_id is not None:
        fi = db.get(models.FeedImport, run.feed_import_id)
        if fi is None:
            return None, None, "invalid feed_import_id"
        return fi.feed_id, fi.id, None

    raw_agency = cfg.get("feed_id")
    if raw_agency is not None:
        try:
            feed_id = uuid.UUID(str(raw_agency))
        except (ValueError, TypeError):
            return None, None, "invalid feed_id"
        feed_import_id = _resolve_energy_feed_import_id(db, run, cfg, feed_id)
        if feed_import_id is None:
            return None, None, "could not resolve GTFS snapshot (feed_import_id) for feed_id"
        return feed_id, feed_import_id, None

    if route_filter:
        pairs = _distinct_feed_pairs_for_routes(db, route_filter)
        if len(pairs) == 0:
            return None, None, "no routes match route_ids"
        if len(pairs) > 1:
            return (
                None,
                None,
                "route_ids map to multiple feeds or imports; set feed_id or feed_import_id",
            )
        return pairs[0][0], pairs[0][1], None

    return None, None, "provide feed_import_id, feed_id, or route_ids"


def resolved_feed_import_id_for_fastsim_run(
    db: Session, run: models.FastsimRun | None
) -> uuid.UUID | None:
    if run is None:
        return None
    cfg = run.config_snapshot or {}
    _, feed_import_scope, err = _resolve_feed_scope(db, run, cfg)
    return feed_import_scope if err is None else None


def _resolve_energy_feed_import_id(
    db: Session, run: models.FastsimRun, cfg: dict, feed_id: uuid.UUID
) -> uuid.UUID | None:
    if run.feed_import_id is not None:
        fi = db.get(models.FeedImport, run.feed_import_id)
        if fi is None or fi.feed_id != feed_id:
            return None
        return fi.id
    raw = cfg.get("feed_import_id")
    if raw is not None:
        try:
            fid = uuid.UUID(str(raw))
        except (ValueError, TypeError):
            return None
        fi = db.get(models.FeedImport, fid)
        if fi is None or fi.feed_id != feed_id:
            return None
        return fi.id
    fi = db.scalars(
        select(models.FeedImport)
        .where(models.FeedImport.feed_id == feed_id)
        .order_by(
            case((models.FeedImport.status == "succeeded", 0), else_=1),
            models.FeedImport.imported_at.desc().nullslast(),
            models.FeedImport.created_at.desc(),
        )
        .limit(1)
    ).first()
    return fi.id if fi else None


def _apply_route_operations_to_fastsim_meta(
    meta: dict,
    *,
    route_distance_km: float,
    diesel_mult: float,
    bev_mult: float,
    route_diag: dict,
) -> tuple[float, float]:
    """Scale each spec row by diesel vs BEV multipliers (GTFS heuristic). Returns diesel kWh and kWh/km."""

    specs = meta.get("specs")
    if not isinstance(specs, dict):
        meta["route_operations"] = route_diag
        return 0.0, 0.0

    for sk, sr in specs.items():
        if not isinstance(sr, dict):
            continue
        lk = str(sk).lower()
        if lk == "diesel":
            m = diesel_mult
        elif lk == "bev":
            m = bev_mult
        else:
            m = (diesel_mult + bev_mult) / 2.0
        ej = float(sr.get("energy_joules") or 0.0) * m
        kwh = ej / 3.6e6
        sr["energy_joules"] = ej
        sr["energy_kwh"] = kwh
        sr["energy_per_km_kwh"] = kwh / route_distance_km if route_distance_km > 0 else 0.0
        co2 = sr.get("co2_kg")
        if co2 is not None:
            try:
                sr["co2_kg"] = float(co2) * m
            except (TypeError, ValueError):
                pass

    meta["route_operations"] = {**route_diag, "applied": True}
    diesel = specs.get("diesel")
    if isinstance(diesel, dict):
        return float(diesel.get("energy_kwh") or 0.0), float(diesel.get("energy_per_km_kwh") or 0.0)
    probe = next((v for v in specs.values() if isinstance(v, dict)), None)
    if probe:
        return float(probe.get("energy_kwh") or 0.0), float(probe.get("energy_per_km_kwh") or 0.0)
    return 0.0, 0.0


def _route_ids_from_config(cfg: dict) -> frozenset[str] | None:
    raw = cfg.get("route_ids")
    if not raw:
        return None
    if not isinstance(raw, list):
        return None
    ids = {str(x) for x in raw if x is not None and str(x) != ""}
    return frozenset(ids) if ids else frozenset()


def run_energy_simulation(db: Session, *, fastsim_run_id: uuid.UUID) -> None:
    run = db.get(models.FastsimRun, fastsim_run_id)
    if run is None:
        logger.warning("FASTSim run_energy_simulation: no FastsimRun row for id=%s", fastsim_run_id)
        return
    run_log = RunLogger("energy", run.id, logger)
    run.status = "running"
    run.started_at = datetime.utcnow()
    db.flush()

    try:
        cfg = run.config_snapshot or {}
        co2_per_kwh = float(cfg.get("co2_kg_per_kwh", DEFAULT_CO2_KG_PER_KWH))
        settings = get_settings()

        fastsim_resources = describe_fastsim_resources(cfg)
        run_log.info(
            "start",
            "energy run started",
            {
                "feed_import_id": str(run.feed_import_id) if run.feed_import_id else None,
                "vehicle_template_id": (
                    str(run.vehicle_template_id) if run.vehicle_template_id else None
                ),
                "co2_kg_per_kwh": co2_per_kwh,
                "fastsim_resources": fastsim_resources,
            },
        )

        logger.info(
            "FASTSim run %s: starting feed_import_id=%s vehicle_template_id=%s config_snapshot=%s",
            run.id,
            run.feed_import_id,
            run.vehicle_template_id,
            cfg,
        )

        agency_feed_scope, feed_import_scope, scope_err = _resolve_feed_scope(db, run, cfg)
        if scope_err is not None:
            run.status = "failed"
            run.error_log = scope_err
            run_log.error("scope", scope_err)
            return
        run_log.info(
            "scope",
            "feed scope resolved",
            {
                "feed_id": str(agency_feed_scope),
                "feed_import_id": str(feed_import_scope),
            },
        )

        route_rows = list(
            db.execute(
                text(
                    "WITH "
                    + ROUTE_SHAPE_LENGTHS_CTE
                    + ","
                    + ROUTE_DISTANCE_CTE
                    + """
                    SELECT
                        r.feed_id,
                        r.route_id,
                        COUNT(DISTINCT t.trip_id) AS trip_count,
                        COALESCE(rd.distance_km, 0) AS distance_km
                    FROM routes r
                    JOIN trips t
                      ON t.feed_id = r.feed_id
                     AND t.feed_import_id = r.feed_import_id
                     AND t.route_id = r.route_id
                    LEFT JOIN route_distance rd
                      ON rd.feed_id = r.feed_id
                     AND rd.feed_import_id = r.feed_import_id
                     AND rd.route_id = r.route_id
                    WHERE r.feed_id = CAST(:agency_feed_scope AS uuid)
                      AND r.feed_import_id = CAST(:feed_import_scope AS uuid)
                    GROUP BY r.feed_id, r.route_id, rd.distance_km
                    """
                ),
                {
                    "agency_feed_scope": agency_feed_scope,
                    "feed_import_scope": feed_import_scope,
                },
            ).mappings()
        )

        route_filter = _route_ids_from_config(cfg)
        if route_filter is not None:
            before = len(route_rows)
            route_rows = [r for r in route_rows if str(r["route_id"]) in route_filter]
            logger.info(
                "FASTSim run %s: config route_ids=%s filtered %d -> %d route aggregates",
                run.id,
                sorted(route_filter),
                before,
                len(route_rows),
            )

        n_routes = len(route_rows)
        total_km = sum(float(r["distance_km"] or 0.0) for r in route_rows)
        logger.info(
            "FASTSim run %s: loaded %d route aggregates from DB (sum distance_km=%.3f)",
            run.id,
            n_routes,
            total_km,
        )
        run_log.info(
            "routes",
            "route aggregates loaded",
            {"route_count": n_routes, "total_distance_km": round(total_km, 3)},
        )

        use_fastsim = cfg.get("use_fastsim", True) is not False
        if use_fastsim:
            try:
                from app.services.fastsim_energy import estimate_scaled_specs_for_route

                vehicle_specs = resolved_vehicle_specs(cfg, settings)
                cres = cfg.get("fastsim_cycle_resource", settings.fastsim_cycle_resource)
                run_log.info(
                    "vehicle_specs",
                    "FASTSim vehicle specs resolved for simulation",
                    {
                        "specs": [
                            {"key": s["key"], "vehicle_ref": s["vehicle_ref"]}
                            for s in vehicle_specs
                        ],
                        "cycle_resource": str(cres),
                        "simulation_mode": fastsim_resources.get("simulation_mode"),
                    },
                )
                logger.info(
                    "FASTSim run %s: specs=%s cycle_resource=%r co2_kg_per_kwh=%s",
                    run.id,
                    [{"key": s["key"], "vehicle_ref": s["vehicle_ref"]} for s in vehicle_specs],
                    cres,
                    co2_per_kwh,
                )
                dwell_cfg = float(cfg.get("route_ops_default_dwell_sec", DEFAULT_DWELL_SEC))
                use_ro = cfg.get("use_route_operations_adjustment", True) is not False
                ops_bulk: dict[tuple[uuid.UUID, str], dict[str, float | None]] = {}
                if use_ro:
                    ops_bulk = fetch_route_operations_metrics_bulk(
                        db,
                        feed_id=agency_feed_scope,
                        feed_import_id=feed_import_scope,
                    )
                    run_log.info(
                        "route_operations",
                        "GTFS route-operation metrics loaded",
                        {"routes_with_metrics": len(ops_bulk)},
                    )
                payloads = []
                for i, row in enumerate(route_rows):
                    dkm = float(row["distance_km"] or 0.0)
                    primary_kwh, meta = estimate_scaled_specs_for_route(
                        dkm,
                        vehicle_specs=vehicle_specs,
                        cycle_resource=str(cres),
                        co2_kg_per_kwh=co2_per_kwh,
                    )

                    rk = (row["feed_id"], str(row["route_id"]))
                    op_row = (ops_bulk.get(rk) or {}) if use_ro else {}
                    spk_o = op_row.get("stops_per_km")
                    spd_o = op_row.get("avg_schedule_speed_kmh")
                    if use_ro:
                        diesel_mult, bev_mult, diag = route_energy_operation_multipliers(
                            stops_per_km=float(spk_o) if spk_o is not None else None,
                            avg_speed_kmh=float(spd_o) if spd_o is not None else None,
                            default_dwell_sec=dwell_cfg,
                        )
                        primary_kwh, epm = _apply_route_operations_to_fastsim_meta(
                            meta,
                            route_distance_km=dkm,
                            diesel_mult=diesel_mult,
                            bev_mult=bev_mult,
                            route_diag={
                                **diag,
                                "metrics_available": rk in ops_bulk,
                            },
                        )
                    else:
                        meta["route_operations"] = {"applied": False}
                        epm = primary_kwh / dkm if dkm > 0 else 0.0

                    energy_kwh = primary_kwh
                    diesel_spec = meta.get("specs", {}).get("diesel")
                    co2_kg = (
                        float(diesel_spec["co2_kg"])
                        if diesel_spec and diesel_spec.get("co2_kg") is not None
                        else energy_kwh * co2_per_kwh
                    )
                    logger.debug(
                        "FASTSim run %s: route[%d/%d] route_id=%r dkm=%.6f primary_kwh=%.6f",
                        run.id,
                        i + 1,
                        n_routes,
                        row["route_id"],
                        dkm,
                        energy_kwh,
                    )
                    payloads.append(
                        {
                            "id": uuid.uuid4(),
                            "fastsim_run_id": run.id,
                            "feed_id": row["feed_id"],
                            "route_id": row["route_id"],
                            "trip_count": int(row["trip_count"] or 0),
                            "distance_km": dkm,
                            "energy_kwh": energy_kwh,
                            "energy_per_km_kwh": epm,
                            "co2_kg": co2_kg,
                            "raw_result": meta,
                        }
                    )
                    if n_routes > 0 and (i == 0 or (i + 1) % 50 == 0 or i + 1 == n_routes):
                        run_log.info(
                            "simulate",
                            f"FASTSim progress {i + 1}/{n_routes}",
                            {
                                "route_id": str(row["route_id"]),
                                "distance_km": round(dkm, 3),
                                "primary_kwh": round(energy_kwh, 3),
                            },
                        )
                if payloads:
                    table = models.RouteEnergyResult.__table__
                    insert_stmt = pg_insert(table).values(payloads)
                    db.execute(
                        insert_stmt.on_conflict_do_update(
                            constraint="uq_route_energy_results_run_route",
                            set_={
                                "feed_id": insert_stmt.excluded.feed_id,
                                "trip_count": insert_stmt.excluded.trip_count,
                                "distance_km": insert_stmt.excluded.distance_km,
                                "energy_kwh": insert_stmt.excluded.energy_kwh,
                                "energy_per_km_kwh": insert_stmt.excluded.energy_per_km_kwh,
                                "co2_kg": insert_stmt.excluded.co2_kg,
                                "raw_result": insert_stmt.excluded.raw_result,
                            },
                        )
                    )
                    logger.info(
                        "FASTSim run %s: upserted %d route_energy_results rows",
                        run.id,
                        len(payloads),
                    )
                    run_log.info(
                        "complete",
                        "FASTSim simulation finished",
                        {"routes_written": len(payloads)},
                    )
                else:
                    logger.info("FASTSim run %s: no route_energy_results to insert (no route rows)", run.id)
                    run_log.warn("complete", "no routes to simulate")
                run.status = "succeeded"
                run.error_log = None
            except Exception as exc:  # noqa: BLE001
                logger.warning(
                    "FASTSim run %s: FASTSim route energy failed, falling back to SQL stub: %s",
                    run.id,
                    exc,
                    exc_info=logger.isEnabledFor(logging.DEBUG),
                )
                run.error_log = f"fastsim_warning: {type(exc).__name__}: {exc}"
                run_log.error(
                    "fastsim_fallback",
                    "FASTSim failed; using SQL placeholder energy",
                    {"error": f"{type(exc).__name__}: {exc}"},
                )
                _run_placeholder_sql_energy(
                    db,
                    run=run,
                    co2_per_kwh=co2_per_kwh,
                    route_ids_filter=route_filter,
                    feed_id=agency_feed_scope,
                    feed_import_id=feed_import_scope,
                )
        else:
            logger.info(
                "FASTSim run %s: use_fastsim=false using SQL placeholder energy_per_km_kwh=%s",
                run.id,
                cfg.get("energy_per_km_kwh", 1.85),
            )
            run_log.info(
                "placeholder",
                "use_fastsim=false; SQL placeholder energy",
                {"energy_per_km_kwh": float(cfg.get("energy_per_km_kwh", 1.85))},
            )
            _run_placeholder_sql_energy(
                db,
                run=run,
                co2_per_kwh=co2_per_kwh,
                energy_per_km=float(cfg.get("energy_per_km_kwh", 1.85)),
                route_ids_filter=route_filter,
                feed_id=agency_feed_scope,
                feed_import_id=feed_import_scope,
            )
    finally:
        run.finished_at = datetime.utcnow()
        logger.info("FASTSim run %s: exited status=%s", run.id, run.status)
        run_log.info(
            "finished",
            f"run finished status={run.status}",
            {"error_log": run.error_log},
        )


def _run_placeholder_sql_energy(
    db: Session,
    *,
    run: models.FastsimRun,
    co2_per_kwh: float,
    energy_per_km: float = 1.85,
    route_ids_filter: frozenset[str] | None = None,
    feed_id: uuid.UUID,
    feed_import_id: uuid.UUID,
) -> None:
    logger.info(
        "FASTSim run %s: placeholder SQL energy insert energy_per_km_kwh=%s co2_kg_per_kwh=%s feed_id=%s feed_import_id=%s route_ids_filter=%s",
        run.id,
        energy_per_km,
        co2_per_kwh,
        feed_id,
        feed_import_id,
        sorted(route_ids_filter) if route_ids_filter is not None else None,
    )
    route_clause = ""
    params: dict = {
        "run_id": run.id,
        "energy_per_km": energy_per_km,
        "co2_per_kwh": co2_per_kwh,
        "agency_feed_scope": feed_id,
        "feed_import_scope": feed_import_id,
    }
    if route_ids_filter is not None:
        route_clause = " AND r.route_id = ANY(:route_ids)"
        params["route_ids"] = list(route_ids_filter)
    try:
        db.execute(
            text(
                "WITH "
                + ROUTE_SHAPE_LENGTHS_CTE
                + ","
                + ROUTE_DISTANCE_CTE
                + f""",
                route_trips AS (
                    SELECT
                        r.feed_id,
                        r.feed_import_id,
                        r.route_id,
                        COUNT(DISTINCT t.trip_id) AS trip_count
                    FROM routes r
                    JOIN trips t
                      ON t.feed_id = r.feed_id
                     AND t.feed_import_id = r.feed_import_id
                     AND t.route_id = r.route_id
                    WHERE r.feed_id = CAST(:agency_feed_scope AS uuid)
                      AND r.feed_import_id = CAST(:feed_import_scope AS uuid){route_clause}
                    GROUP BY r.feed_id, r.feed_import_id, r.route_id
                )
                INSERT INTO route_energy_results (
                    id, fastsim_run_id, feed_id, route_id,
                    trip_count, distance_km, energy_kwh, energy_per_km_kwh, co2_kg, raw_result
                )
                SELECT
                    gen_random_uuid(),
                    :run_id,
                    rt.feed_id,
                    rt.route_id,
                    rt.trip_count,
                    COALESCE(rd.distance_km, 0) AS distance_km,
                    COALESCE(rd.distance_km, 0) * :energy_per_km AS energy_kwh,
                    :energy_per_km AS energy_per_km_kwh,
                    COALESCE(rd.distance_km, 0) * :energy_per_km * :co2_per_kwh AS co2_kg,
                    jsonb_build_object('placeholder', true, 'energy_per_km_kwh', :energy_per_km)
                FROM route_trips rt
                LEFT JOIN route_distance rd
                  ON rd.feed_id = rt.feed_id
                 AND rd.feed_import_id = rt.feed_import_id
                 AND rd.route_id = rt.route_id
                ON CONFLICT (fastsim_run_id, route_id) DO UPDATE SET
                  feed_id = EXCLUDED.feed_id,
                  trip_count = EXCLUDED.trip_count,
                  distance_km = EXCLUDED.distance_km,
                  energy_kwh = EXCLUDED.energy_kwh,
                  energy_per_km_kwh = EXCLUDED.energy_per_km_kwh,
                  co2_kg = EXCLUDED.co2_kg,
                  raw_result = EXCLUDED.raw_result
                """
            ),
            params,
        )
        run.status = "succeeded"
        logger.info("FASTSim run %s: placeholder SQL insert finished status=succeeded", run.id)
    except Exception as exc:  # noqa: BLE001
        run.status = "failed"
        run.error_log = (run.error_log + "; " if run.error_log else "") + f"{type(exc).__name__}: {exc}"
