from __future__ import annotations

import logging
import uuid
from collections import defaultdict
from datetime import datetime
from typing import Any

from fastapi import APIRouter, BackgroundTasks, Body, Depends, HTTPException, Query, Response, status
from pydantic import BaseModel
from sqlalchemy import select, text
from sqlalchemy.orm import Session

from app.config import get_settings
from app.db import SessionLocal, get_session
from app.db import models
from app.schemas.analyses import InsightCreate, InsightRead
from app.schemas.gap_scope import GapGeoScope, gap_geo_scope_dep
from app.services.ai_equity_tune import apply_equity_profile
from app.services.insight_geo_scope import (
    resolve_scoped_insights,
    resolve_scoped_scores,
)
from app.services.analysis_log import delete_run_log, write_entry
from app.services.insights import (
    InsightRunStopped,
    mark_insight_run_failed,
    run_insight_generation,
    stop_insight_run,
)
from app.services.state_scope import analysis_run_state_filter, resolve_state_fips
from app.services.tenant_context import get_organization_id

logger = logging.getLogger(__name__)


def _scale_connectivity_in_scores(scores: dict[str, Any]) -> dict[str, Any]:
    raw = scores.get("connectivity_score")
    if raw is None:
        return scores
    value = float(raw)
    scaled = value * 100 if value <= 1.0 else value
    return {**scores, "connectivity_score": round(scaled, 1)}

router = APIRouter(prefix="/insights", tags=["insights"])


@router.post(
    "/runs",
    status_code=status.HTTP_202_ACCEPTED,
)
def create_insight_run(
    background_tasks: BackgroundTasks,
    payload: InsightCreate | None = Body(default=None),
    analysis_id: uuid.UUID | None = None,
    db: Session = Depends(get_session),
    organization_id: uuid.UUID | None = Depends(get_organization_id),
) -> dict[str, str]:
    settings = get_settings()
    body = payload or InsightCreate()

    effective_analysis_id = (
        analysis_id
        if analysis_id is not None
        else (body.scope.analysis_run_id if body.scope else None)
    )

    run = models.LlmInsightRun(
        organization_id=organization_id,
        analysis_run_id=effective_analysis_id,
        model=settings.llm_model,
        prompt_version="v2",
    )
    db.add(run)
    db.commit()
    db.refresh(run)

    scope_dict: dict[str, Any] | None = body.scope.model_dump(mode="json") if body.scope else None
    config_dict: dict[str, Any] | None = body.config.model_dump(mode="json") if body.config else None
    background_tasks.add_task(
        _run_insight_task,
        run.id,
        scope_dict,
        config_dict,
        body.include_anomalies,
    )
    return {"id": str(run.id), "status": run.status}



@router.post(
    "/runs/{run_id}/stop",
    status_code=status.HTTP_200_OK,
    summary="Stop an active insight run (marks failed; allows module reruns)",
)
def stop_insight_run_endpoint(
    run_id: uuid.UUID,
    db: Session = Depends(get_session),
) -> dict[str, Any]:
    run = db.get(models.LlmInsightRun, run_id)
    if run is None:
        raise HTTPException(status_code=404, detail="insight run not found")
    if not stop_insight_run(db, llm_run_id=run_id):
        raise HTTPException(
            status_code=409,
            detail="insight run is not active (pending, queued, or running)",
        )
    db.commit()
    return {
        "id": str(run.id),
        "status": run.status,
        "error_log": run.error_log,
    }


@router.get("", response_model=list[InsightRead])
def list_insights(
    analysis_id: uuid.UUID | None = None,
    llm_run_id: uuid.UUID | None = None,
    module: str | None = Query(default=None, description="Filter by AI module: ai1|ai2|ai3|ai4|baseline"),
    kind: str | None = Query(default=None, description="Filter by citation kind (e.g. county_narrative)"),
    severity: list[str] | None = Query(default=None),
    limit: int = 50,
    geo_scope: GapGeoScope = Depends(gap_geo_scope_dep),
    db: Session = Depends(get_session),
) -> list[models.Insight]:
    if limit <= 0 or limit > 500:
        raise HTTPException(status_code=400, detail="limit must be between 1 and 500")
    stmt = select(models.Insight).order_by(models.Insight.created_at.desc()).limit(limit)
    if llm_run_id is not None:
        stmt = (
            select(models.Insight)
            .where(models.Insight.llm_insight_run_id == llm_run_id)
            .order_by(models.Insight.created_at.desc())
        )
    elif analysis_id is not None:
        stmt = (
            select(models.Insight)
            .join(models.LlmInsightRun, models.LlmInsightRun.id == models.Insight.llm_insight_run_id)
            .where(models.LlmInsightRun.analysis_run_id == analysis_id)
            .order_by(models.Insight.created_at.desc())
        )
    if module:
        stmt = stmt.where(models.Insight.citations["module"].astext == module)
    if kind:
        stmt = stmt.where(models.Insight.citations["kind"].astext == kind)
    if geo_scope.is_active():
        stmt = resolve_scoped_insights(stmt, geo_scope)
    if severity:
        stmt = stmt.where(models.Insight.severity.in_(severity))
    stmt = stmt.limit(limit)
    rows = list(db.scalars(stmt).all())
    if llm_run_id is not None and geo_scope.is_active():
        run = db.get(models.LlmInsightRun, llm_run_id)
        snapshot = (run.input_snapshot or {}) if run else {}
        tract_geoid = geo_scope.effective_tract_geoid
        county_fips = geo_scope.effective_county_fips
        resolved_county_fips = county_fips or (tract_geoid[:5] if tract_geoid else None)
        if resolved_county_fips:
            county_scores = _county_scores_from_snapshot(snapshot, resolved_county_fips)
            if county_scores:
                for row in rows:
                    kind = (row.citations or {}).get("kind")
                    if kind in ("county_kpi", "county_analysis"):
                        _overlay_county_kpi_on_insight(
                            row,
                            county_scores,
                            regenerate_kpi_body=kind == "county_kpi",
                        )
    return rows


class CountyInsightRead(BaseModel):
    id: uuid.UUID
    title: str
    body: str
    severity: str
    county_fips: str | None = None
    county_name: str | None = None
    state_fips: str | None = None
    metrics: dict[str, Any] = {}
    created_at: datetime | None = None


_COUNTY_INSIGHT_KIND_PRIORITY = {
    "county_analysis": 0,
    "county_narrative": 1,
    "county_kpi": 2,
}


def _normalize_county_insight_metrics(metrics: dict[str, Any]) -> dict[str, Any]:
    out = dict(metrics)
    if out.get("population_at_risk") is not None and out.get("population_uncovered") is None:
        out["population_uncovered"] = out["population_at_risk"]
    return out


def _tract_display_kpi(snapshot: dict[str, Any], tract_geoid: str) -> dict[str, Any] | None:
    row = (snapshot.get("scores_by_tract") or {}).get(str(tract_geoid).strip())
    return dict(row) if row else None


def _county_scores_from_snapshot(snapshot: dict[str, Any], county_fips: str) -> dict[str, Any]:
    fips = str(county_fips).zfill(5)
    scores = dict((snapshot.get("scores_by_county") or {}).get(fips) or {})
    # Pull population / gap fields from ranking records so the KPI body is not
    # contaminated by per-tract data stored in insight citations.
    all_items = (
        (snapshot.get("county_rankings") or {}).get("all_items")
        or (snapshot.get("county_rankings") or {}).get("items")
        or []
    )
    for item in all_items:
        if str(item.get("fips", "")).zfill(5) == fips:
            for key in ("population", "population_at_risk", "gap_count"):
                if item.get(key) is not None:
                    scores[key] = item[key]
            break
    if scores.get("equity_score") is None:
        equity_pairs: list[tuple[float, float]] = []
        for geoid, row in (snapshot.get("scores_by_tract") or {}).items():
            if str(geoid)[:5] != fips:
                continue
            eq = row.get("equity_score")
            pop = float(row.get("population") or 0)
            if eq is not None and pop > 0:
                equity_pairs.append((float(eq), pop))
        if equity_pairs:
            from app.services.county_equity import aggregate_equity_scores

            aggregated = aggregate_equity_scores(equity_pairs)
            if aggregated is not None:
                scores["equity_score"] = aggregated
        # Old county disparity fallback (replaced by tract-final aggregation):
        # equity, _ = equity_disparity(tract_rows, has_gtfs=has_gtfs)
    if scores.get("need_score") is None:
        county_need = (
            ((snapshot.get("geo_kpi_profiles") or {}).get("counties") or {}).get(fips) or {}
        ).get("need_score")
        if county_need is not None:
            scores["need_score"] = round(float(county_need), 1)
    return scores


def _overlay_county_kpi_on_county_read(
    row: CountyInsightRead,
    county_scores: dict[str, Any],
) -> CountyInsightRead:
    from app.services.ai_step1_summary import _county_body

    if not county_scores:
        return row
    from app.services.insights_data_prep import enrich_county_kpi_metrics

    metrics = enrich_county_kpi_metrics(
        _normalize_county_insight_metrics({**row.metrics, **county_scores})
    )
    body = row.body
    if body.strip().startswith("Composite score:"):
        body = _county_body(
            {
                **metrics,
                "county_name": row.county_name,
                "population": metrics.get("population") or metrics.get("population_at_risk"),
                "population_at_risk": metrics.get("population_at_risk")
                or metrics.get("population_uncovered"),
                "gap_count": metrics.get("gap_count"),
            },
            None,
        )
    return row.model_copy(update={"metrics": metrics, "body": body})


def _overlay_tract_kpi_on_insight(
    insight: models.Insight,
    tract_kpi: dict[str, Any],
    *,
    regenerate_kpi_body: bool,
) -> None:
    from app.services.ai_step1_summary import _county_body

    citations = dict(insight.citations or {})
    metrics = dict(citations.get("metrics") or {})
    metrics.update(tract_kpi)
    citations["metrics"] = metrics
    citations["tract_geoid"] = tract_kpi.get("geoid")
    citations["display_kpi_scope"] = "tract"
    insight.citations = citations
    if regenerate_kpi_body and (citations.get("kind") == "county_kpi"):
        item = {
            **metrics,
            "county_name": citations.get("county_name"),
            "population": metrics.get("population") or metrics.get("population_at_risk"),
        }
        insight.body = _county_body(item, None)


def _overlay_county_kpi_on_insight(
    insight: models.Insight,
    county_scores: dict[str, Any],
    *,
    regenerate_kpi_body: bool,
) -> None:
    from app.services.ai_step1_summary import _county_body

    if not county_scores:
        return
    citations = dict(insight.citations or {})
    from app.services.insights_data_prep import enrich_county_kpi_metrics

    metrics = enrich_county_kpi_metrics(
        _normalize_county_insight_metrics(
            {**(citations.get("metrics") or {}), **county_scores}
        )
    )
    citations["metrics"] = metrics
    citations["display_kpi_scope"] = "county"
    insight.citations = citations
    if regenerate_kpi_body and citations.get("kind") == "county_kpi":
        insight.body = _county_body(
            {
                **metrics,
                "county_name": citations.get("county_name"),
                "population": metrics.get("population") or metrics.get("population_at_risk"),
                "population_at_risk": metrics.get("population_at_risk")
                or metrics.get("population_uncovered"),
                "gap_count": metrics.get("gap_count"),
            },
            None,
        )


def _overlay_tract_kpi_on_county_read(
    row: CountyInsightRead,
    tract_kpi: dict[str, Any],
) -> CountyInsightRead:
    from app.services.ai_step1_summary import _county_body

    metrics = _normalize_county_insight_metrics({**row.metrics, **tract_kpi})
    body = row.body
    if body.strip().startswith("Composite score:"):
        body = _county_body(
            {
                **metrics,
                "county_name": row.county_name,
                "population": metrics.get("population") or metrics.get("population_at_risk"),
            },
            None,
        )
    return row.model_copy(update={"metrics": metrics, "body": body})


def _merge_county_insight_rows(rows: list[models.Insight]) -> list[CountyInsightRead]:
    by_fips: dict[str, list[models.Insight]] = defaultdict(list)
    for row in rows:
        citations = row.citations or {}
        fips = citations.get("county_fips") or citations.get("fips")
        if not fips:
            continue
        by_fips[str(fips).zfill(5)].append(row)

    out: list[CountyInsightRead] = []
    for fips in sorted(by_fips):
        group = sorted(
            by_fips[fips],
            key=lambda r: _COUNTY_INSIGHT_KIND_PRIORITY.get(
                (r.citations or {}).get("kind") or "", 9
            ),
        )
        primary = group[0]
        citations = primary.citations or {}
        metrics: dict[str, Any] = {}
        for row in group:
            metrics.update((row.citations or {}).get("metrics") or {})
        metrics = _normalize_county_insight_metrics(metrics)
        out.append(
            CountyInsightRead(
                id=primary.id,
                title=primary.title,
                body=primary.body,
                severity=primary.severity,
                county_fips=fips,
                county_name=citations.get("county_name"),
                state_fips=citations.get("state_fips"),
                metrics=metrics,
                created_at=primary.created_at,
            )
        )
    return out


@router.get(
    "/runs/{run_id}/counties",
    response_model=list[CountyInsightRead],
    summary="County narrative insights (LLM analysis preferred over KPI snapshot)",
)
def list_county_insights_for_run(
    run_id: uuid.UUID,
    county_fips: str | None = Query(default=None),
    tract_geoid: str | None = Query(default=None),
    limit: int = Query(default=50, ge=1, le=200),
    db: Session = Depends(get_session),
) -> list[CountyInsightRead]:
    run = db.get(models.LlmInsightRun, run_id)
    if run is None:
        raise HTTPException(status_code=404, detail="insight run not found")
    stmt = (
        select(models.Insight)
        .where(models.Insight.llm_insight_run_id == run_id)
        .where(
            models.Insight.citations["kind"].astext.in_(
                ("county_analysis", "county_narrative", "county_kpi")
            )
        )
        .order_by(models.Insight.created_at.desc())
    )
    if county_fips:
        normalized = county_fips.zfill(5)
        stmt = stmt.where(
            (models.Insight.citations["county_fips"].astext == normalized)
            | (models.Insight.citations["fips"].astext == normalized)
        )
    rows = list(db.scalars(stmt).all())
    merged = _merge_county_insight_rows(rows)
    snapshot = run.input_snapshot or {}
    resolved_county_fips = county_fips or (tract_geoid[:5] if tract_geoid else None)
    if resolved_county_fips:
        county_scores = _county_scores_from_snapshot(snapshot, resolved_county_fips)
        if county_scores:
            merged = [
                _overlay_county_kpi_on_county_read(row, county_scores) for row in merged
            ]
    return merged[:limit]


class EquityProfileRead(BaseModel):
    id: uuid.UUID
    state_fips: str
    county_fips: str | None
    name: str
    status: str
    weights: dict[str, float]
    rationale: str | None
    source_llm_run_id: uuid.UUID | None
    applied_at: datetime | None
    created_at: datetime

    model_config = {"from_attributes": True}


class EquityProfileApplied(BaseModel):
    profile: EquityProfileRead
    analysis_run_id: uuid.UUID | None
    status: str


@router.get(
    "/equity/summary",
    summary="Side-by-side KPI equity (reach parity) vs gap equity (weight tilt) snapshot",
)
def get_equity_summary(
    accessibility_run_id: uuid.UUID | None = None,
    gap_run_id: uuid.UUID | None = None,
    db: Session = Depends(get_session),
) -> dict[str, Any]:
    summary: dict[str, Any] = {
        "accessibility": None,
        "gap": None,
    }

    if accessibility_run_id is not None:
        access_run = db.get(models.AccessibilityRun, accessibility_run_id)
        if access_run is None:
            raise HTTPException(status_code=404, detail="accessibility run not found")
        access_summary = access_run.summary or {}
        rows = db.execute(
            text(
                """
                SELECT AVG(connectivity_score) FILTER (
                          WHERE COALESCE((metrics->>'mobility_need_high')::boolean, false)
                       ) AS high_need,
                       AVG(connectivity_score) FILTER (
                          WHERE NOT COALESCE((metrics->>'mobility_need_high')::boolean, false)
                       ) AS low_need
                  FROM accessibility_findings
                 WHERE accessibility_run_id = :run_id
                """
            ),
            {"run_id": accessibility_run_id},
        ).one()
        summary["accessibility"] = {
            "run_id": str(accessibility_run_id),
            "status": access_run.status,
            "average_connectivity": access_summary.get("average_connectivity"),
            "population_weighted_connectivity": access_summary.get(
                "population_weighted_connectivity"
            ),
            "high_need_avg": float(rows.high_need) if rows.high_need is not None else None,
            "low_need_avg": float(rows.low_need) if rows.low_need is not None else None,
        }

    if gap_run_id is not None:
        gap_run = db.get(models.AnalysisRun, gap_run_id)
        if gap_run is None:
            raise HTTPException(status_code=404, detail="gap analysis run not found")
        weights = (gap_run.params or {}).get("weight_population")
        summary["gap"] = {
            "run_id": str(gap_run_id),
            "status": gap_run.status,
            "weight_population": (gap_run.params or {}).get("weight_population"),
            "weight_mobility_need": (gap_run.params or {}).get("weight_mobility_need"),
            "weight_distance": (gap_run.params or {}).get("weight_distance"),
            "applied_equity_profile_id": (gap_run.params or {}).get("equity_profile_id"),
            "summary": gap_run.summary or {},
        }
    return summary


@router.get("/equity-profiles", response_model=list[EquityProfileRead])
def list_equity_profiles(
    db: Session = Depends(get_session),
    state_fips: str | None = Query(default=None),
    county_fips: str | None = Query(default=None),
    status_filter: str | None = Query(default=None, alias="status"),
    limit: int = Query(default=100, ge=1, le=500),
) -> list[EquityProfileRead]:
    stmt = select(models.EquityWeightProfile).order_by(
        models.EquityWeightProfile.created_at.desc()
    )
    if state_fips:
        try:
            resolved = resolve_state_fips(db, state_fips)
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        if resolved is not None:
            stmt = stmt.where(models.EquityWeightProfile.state_fips == resolved)
    if county_fips:
        stmt = stmt.where(models.EquityWeightProfile.county_fips == county_fips)
    if status_filter:
        stmt = stmt.where(models.EquityWeightProfile.status == status_filter)
    stmt = stmt.limit(limit)
    return [EquityProfileRead.model_validate(r) for r in db.scalars(stmt).all()]


@router.post(
    "/equity-profiles/{profile_id}/apply",
    response_model=EquityProfileApplied,
    summary="Apply an AI4 suggested profile and queue a gap re-score with its weights",
)
def apply_profile(
    profile_id: uuid.UUID, db: Session = Depends(get_session)
) -> EquityProfileApplied:
    profile, new_run_id = apply_equity_profile(db, profile_id=profile_id)
    if profile is None:
        raise HTTPException(status_code=404, detail="equity profile not found")
    db.commit()
    db.refresh(profile)
    return EquityProfileApplied(
        profile=EquityProfileRead.model_validate(profile),
        analysis_run_id=new_run_id,
        status="applied" if new_run_id else profile.status,
    )


@router.get("/runs/{run_id}")
def get_insight_run(run_id: uuid.UUID, db: Session = Depends(get_session)) -> dict[str, Any]:
    run = db.get(models.LlmInsightRun, run_id)
    if run is None:
        raise HTTPException(status_code=404, detail="insight run not found")
    snapshot = run.input_snapshot or {}
    scores = snapshot.get("scores")
    if scores:
        snapshot = {**snapshot, "scores": _scale_connectivity_in_scores(scores)}
    return {
        "id": str(run.id),
        "analysis_run_id": str(run.analysis_run_id) if run.analysis_run_id else None,
        "model": run.model,
        "prompt_version": run.prompt_version,
        "status": run.status,
        "input_snapshot": snapshot,
        "error_log": run.error_log,
        "created_at": run.created_at.isoformat() if run.created_at else None,
        "finished_at": run.finished_at.isoformat() if run.finished_at else None,
    }


_ADJACENT_METRICS_COLUMNS = [
    "composite_score",
    "connectivity_score",
    "need_score",
    "gap_count",
    "population_at_risk",
]


@router.get(
    "/runs/{run_id}/rankings",
    summary="County rankings (5 highest-risk + 5 lowest-risk) for an insight run",
)
def get_insight_run_rankings(
    run_id: uuid.UUID,
    county_fips: str | None = Query(
        default=None,
        description="When set, return the selected county plus its adjacent "
        "counties re-ranked within that set (metrics only, no LLM summary).",
    ),
    db: Session = Depends(get_session),
) -> dict[str, Any]:
    """Capped county ranking list from the run snapshot.

    Without ``county_fips``: returns the 5 highest-risk + 5 lowest-risk counties
    (the ``items`` persisted by ``build_county_rankings``) plus the tail
    aggregate and the full county count, without shipping the entire snapshot.

    With ``county_fips``: returns the selected county and its adjacent counties,
    re-ranked within that set (worst composite first), as a metrics-only table
    with no narrative summaries.
    """
    run = db.get(models.LlmInsightRun, run_id)
    if run is None:
        raise HTTPException(status_code=404, detail="insight run not found")
    rankings = (
        (run.input_snapshot or {}).get("analytics") or {}
    ).get("county_rankings") or {}

    if county_fips:
        return _adjacent_county_rankings(db, run=run, rankings=rankings, county_fips=county_fips)

    return {
        "run_id": str(run.id),
        "status": run.status,
        "mode": "statewide",
        "items": rankings.get("items") or [],
        "best_items": rankings.get("best_items") or [],
        "worst_items": rankings.get("worst_items") or [],
        "aggregate": rankings.get("aggregate"),
        "county_count": rankings.get("county_count"),
    }


def _adjacent_county_rankings(
    db: Session,
    *,
    run: models.LlmInsightRun,
    rankings: dict[str, Any],
    county_fips: str,
) -> dict[str, Any]:
    """Selected county + adjacent counties, re-ranked within the set."""
    from app.services.insights_data_prep import _county_adjacency

    fips = county_fips.strip()
    all_records = rankings.get("all_records") or rankings.get("all_items") or []
    by_fips = {str(r.get("fips")): r for r in all_records if r.get("fips")}

    state_fips = fips[:2]
    try:
        adjacency = _county_adjacency(db, state_fips=state_fips)
    except Exception:  # noqa: BLE001
        logger.exception("county adjacency lookup failed for %s", state_fips)
        adjacency = {}

    member_fips = {fips} | set(adjacency.get(fips, set()))
    members = [by_fips[f] for f in member_fips if f in by_fips]
    members.sort(
        key=lambda r: (
            r.get("composite_score") if r.get("composite_score") is not None else -1.0,
            -int(r.get("population_at_risk") or 0),
        )
    )
    n = len(members)
    items = []
    for i, rec in enumerate(members):
        item = dict(rec)
        item["rank"] = n - i
        items.append(item)
    items.reverse()

    return {
        "run_id": str(run.id),
        "status": run.status,
        "mode": "adjacent",
        "selected_county_fips": fips,
        "items": items,
        "metrics_columns": _ADJACENT_METRICS_COLUMNS,
        "county_count": n,
        "adjacency_available": bool(adjacency),
    }


@router.get(
    "/runs/{run_id}/county-tract-analysis",
    summary="Within-county tract analysis (deterministic) for one county",
)
def get_county_tract_analysis(
    run_id: uuid.UUID,
    county_fips: str = Query(..., description="5-digit county FIPS to scope to"),
    db: Session = Depends(get_session),
) -> dict[str, Any]:
    """Precomputed within-county tract analysis block (risk clusters, equity
    quintiles, destination failures) for a single county. 404 if the run has no
    tract analysis for the requested county."""
    run = db.get(models.LlmInsightRun, run_id)
    if run is None:
        raise HTTPException(status_code=404, detail="insight run not found")
    analytics = (run.input_snapshot or {}).get("analytics") or {}
    by_county = analytics.get("tract_analysis_by_county") or {}
    fips = county_fips.strip().zfill(5)
    block = by_county.get(fips) or by_county.get(county_fips.strip())
    if block is None:
        raise HTTPException(
            status_code=404,
            detail=f"no tract analysis for county {fips} in this run",
        )
    return {
        "run_id": str(run.id),
        "status": run.status,
        "county_fips": fips,
        **block,
    }


@router.get(
    "/runs/{run_id}/performance",
    summary="Unified performance score breakdown for an insight run",
)
def get_insight_run_performance(
    run_id: uuid.UUID, db: Session = Depends(get_session)
) -> dict[str, Any]:
    run = db.get(models.LlmInsightRun, run_id)
    if run is None:
        raise HTTPException(status_code=404, detail="insight run not found")
    snapshot = run.input_snapshot or {}
    scores = _scale_connectivity_in_scores(snapshot.get("scores") or {})
    performance = snapshot.get("performance") or {}
    return {
        "run_id": str(run.id),
        "status": run.status,
        "performance_score": scores.get("performance_score"),
        "performance_components": scores.get("performance_components"),
        "weights": performance.get("weights"),
        "version": performance.get("version"),
        "inputs": performance.get("inputs"),
        "routing_source": scores.get("routing_source"),
        "jobs_access_score": scores.get("jobs_access_score"),
        "coverage_score": scores.get("coverage_score"),
        "score_set": scores,
    }


@router.get(
    "/runs/{run_id}/scores",
    summary="Return the official KPI snapshot + secondary service-corridor coverage for a run",
)
def get_insight_run_scores(
    run_id: uuid.UUID,
    geo_scope: GapGeoScope = Depends(gap_geo_scope_dep),
    db: Session = Depends(get_session),
) -> dict[str, Any]:
    run = db.get(models.LlmInsightRun, run_id)
    if run is None:
        raise HTTPException(status_code=404, detail="insight run not found")
    snapshot = run.input_snapshot or {}
    resolved = resolve_scoped_scores(db, run, geo_scope)
    scores = _scale_connectivity_in_scores(resolved["scores"])
    county_fips = resolved["county_fips"]
    scope = snapshot.get("scope") or {}
    state_fips = (scope.get("state_fips") or "").strip().zfill(2) if scope.get("state_fips") else None

    # Official KPI projection (OSM travel-time model).
    by_category = {
        row.get("category"): row.get("reachable_count")
        for row in (scores.get("connectivity_by_category") or [])
    }
    connectivity_payload: dict[str, Any] = {
        "score": scores.get("connectivity_score"),
        "by_category": by_category,
        "connectivity_by_category": scores.get("connectivity_by_category") or [],
        "source": "osm_travel_time",
    }

    coverage = snapshot.get("service_corridor_coverage") or {}
    corridor_available = bool(coverage)
    planning = coverage.get("planning") or {}
    critical = coverage.get("critical_infrastructure") or {}

    if county_fips:
        county_fips = county_fips.zfill(5)
        planning_slice = next(
            (c for c in (planning.get("by_county") or []) if c.get("county_fips") == county_fips),
            None,
        )
        critical_slice = next(
            (c for c in (critical.get("by_county") or []) if c.get("county_fips") == county_fips),
            None,
        )
        planning_view = planning_slice or {}
        critical_view = critical_slice or {}
    else:
        planning_view = {
            "score": planning.get("score"),
            "reachable_count": planning.get("reachable_count"),
            "total_count": planning.get("total_count"),
            "in_corridor_count": planning.get(
                "in_corridor_count", planning.get("total_count")
            ),
            "unreachable_count": planning.get("unreachable_count"),
            "reachable_share": planning.get("reachable_share"),
            "by_category": planning.get("by_category"),
            "reachable_destinations": planning.get("reachable_destinations") or [],
            "unreachable_destinations": planning.get("unreachable_destinations") or [],
            "delta_vs_prev": planning.get("delta_vs_prev"),
            "source": "service_corridor",
        }
        critical_view = {
            "coverage_score": critical.get("coverage_score"),
            "reachable_count": critical.get("reachable_count"),
            "total_count": critical.get("total_count"),
            "scope_total_count": critical.get(
                "scope_total_count", critical.get("total_count")
            ),
            "in_corridor_count": critical.get(
                "in_corridor_count", critical.get("total_count")
            ),
            "unreachable_count": critical.get("unreachable_count"),
            "unreachable_in_corridor_count": critical.get(
                "unreachable_in_corridor_count"
            ),
            "by_type": critical.get("by_type"),
            "reachable": critical.get("reachable") or [],
            "unreachable": critical.get("unreachable") or [],
            "unreachable_in_corridor": critical.get("unreachable_in_corridor") or [],
            "source": "service_corridor",
        }

    history = _connectivity_history(db, run_id=run_id, state_fips=state_fips, limit=4)

    return {
        "run_id": str(run_id),
        "status": run.status,
        "scope": scope,
        "is_scoped": resolved["is_scoped"],
        "scope_level": resolved["scope_level"],
        "scoped_dims": resolved.get("scoped_dims", []),
        "fallback_dims": resolved.get("fallback_dims", {}),
        "display_values": resolved.get("display_values", {}),
        "has_gtfs_service": resolved.get("has_gtfs_service", True),
        "geo_scope": resolved["scope"],
        "scores": scores,
        "connectivity": connectivity_payload,
        "service_corridor_coverage": (
            {
                "planning": planning_view,
                "critical_infrastructure": critical_view,
                "corridor_meta": coverage.get("corridor_meta") or {},
            }
            if corridor_available
            else None
        ),
        "connectivity_history": history,
        "performance": {
            "score": scores.get("performance_score"),
            "components": scores.get("performance_components"),
            "version": (snapshot.get("performance") or {}).get("version"),
            "weights": (snapshot.get("performance") or {}).get("weights"),
            "routing_source": scores.get("routing_source"),
            "jobs_access_score": scores.get("jobs_access_score"),
            "coverage_score": scores.get("coverage_score"),
        },
    }


def _connectivity_history(
    db: Session,
    *,
    run_id: uuid.UUID,
    state_fips: str | None,
    limit: int = 4,
) -> list[dict[str, Any]]:
    """Return last N succeeded runs (including the current one) with both scores."""
    rows = db.execute(
        select(models.LlmInsightRun)
        .where(models.LlmInsightRun.status == "succeeded")
        .order_by(models.LlmInsightRun.created_at.desc())
        .limit(40)
    ).scalars().all()
    history: list[dict[str, Any]] = []
    for r in rows:
        snapshot = r.input_snapshot or {}
        scope = snapshot.get("scope") or {}
        row_state = (scope.get("state_fips") or "").strip().zfill(2) if scope.get("state_fips") else None
        if state_fips and row_state and row_state != state_fips:
            continue
        scores = snapshot.get("scores") or {}
        planning = (snapshot.get("service_corridor_coverage") or {}).get("planning") or {}
        history.append(
            {
                "run_id": str(r.id),
                "created_at": r.created_at.isoformat() if r.created_at else None,
                "official_score": scores.get("connectivity_score"),
                "planning_score": planning.get("score"),
            }
        )
        if len(history) >= limit:
            break
    return history


@router.get("/runs")
def list_insight_runs(
    limit: int = 25,
    state_fips: str | None = Query(default=None, min_length=2, max_length=2),
    db: Session = Depends(get_session),
    organization_id: uuid.UUID | None = Depends(get_organization_id),
) -> list[dict[str, Any]]:
    if limit <= 0 or limit > 200:
        raise HTTPException(status_code=400, detail="limit must be between 1 and 200")
    stmt = (
        select(models.LlmInsightRun)
        .order_by(models.LlmInsightRun.created_at.desc())
        .limit(limit)
    )
    if organization_id is not None:
        stmt = stmt.where(
            (models.LlmInsightRun.organization_id.is_(None))
            | (models.LlmInsightRun.organization_id == organization_id)
        )
    if state_fips:
        try:
            resolved = resolve_state_fips(db, state_fips)
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        if resolved is not None:
            stmt = stmt.join(
                models.AnalysisRun,
                models.LlmInsightRun.analysis_run_id == models.AnalysisRun.id,
            ).where(analysis_run_state_filter(resolved))
    rows = db.scalars(stmt).all()
    return [
        {
            "id": str(r.id),
            "analysis_run_id": str(r.analysis_run_id) if r.analysis_run_id else None,
            "model": r.model,
            "status": r.status,
            "created_at": r.created_at.isoformat() if r.created_at else None,
            "finished_at": r.finished_at.isoformat() if r.finished_at else None,
        }
        for r in rows
    ]


@router.get(
    "/runs/{run_id}/tract-connectivity",
    summary="Per-tract neighborhood connectivity metrics for a run",
)
def get_tract_connectivity(
    run_id: uuid.UUID,
    geoid: str | None = None,
    county_fips: str | None = None,
    connected_only: bool = False,
    db: Session = Depends(get_session),
) -> list[dict[str, Any]]:
    run = db.get(models.LlmInsightRun, run_id)
    if run is None:
        raise HTTPException(status_code=404, detail="insight run not found")
    from sqlalchemy import text as _text

    where = "WHERE insight_run_id = :run_id"
    params: dict[str, Any] = {"run_id": run_id}
    if geoid:
        where += " AND geoid = :geoid"
        params["geoid"] = geoid
    elif county_fips:
        where += " AND LEFT(geoid, 5) = :county_fips"
        params["county_fips"] = county_fips.zfill(5)
    if connected_only:
        where += " AND is_connected = TRUE"
    rows = db.execute(
        _text(
            f"""
            SELECT geoid, connectivity_score, reachable_poi_count, total_poi_count,
                   is_connected, neighbor_geoids, reachable_by_category
              FROM kpi_tract_connectivity
             {where}
             ORDER BY geoid
            """
        ),
        params,
    ).mappings().all()
    return [dict(r) for r in rows]


@router.delete(
    "/runs/{run_id}",
    status_code=status.HTTP_204_NO_CONTENT,
    summary="Delete an LLM insight run, its insights, and its NDJSON log file",
)
def delete_insight_run(run_id: uuid.UUID, db: Session = Depends(get_session)) -> Response:
    run = db.get(models.LlmInsightRun, run_id)
    if run is None:
        raise HTTPException(status_code=404, detail="insight run not found")
    db.delete(run)
    db.commit()
    delete_run_log("insights", run_id)
    return Response(status_code=status.HTTP_204_NO_CONTENT)


def _run_insight_task(
    run_id: uuid.UUID,
    scope: dict[str, Any] | None,
    config: dict[str, Any] | None,
    include_anomalies: bool,
) -> None:
    session = SessionLocal()
    try:
        run = session.get(models.LlmInsightRun, run_id)
        if run is None or run.status == "failed":
            return
        run_insight_generation(
            session,
            llm_run_id=run_id,
            scope=scope,
            config=config,
            include_anomalies=include_anomalies,
        )
        session.commit()
    except InsightRunStopped:
        session.rollback()
    except Exception as exc:
        session.rollback()
        try:
            mark_insight_run_failed(session, llm_run_id=run_id, exc=exc)
        except Exception:
            logger.exception("could not persist insight run failed status")
    finally:
        session.close()
