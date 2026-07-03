"""AI Insights composer.

Pulls together KPI scores (from kpi_engine), anomaly counts (from anomalies +
DataAnomaly rows), and any gap-analysis aggregates passed in via the scope.
Writes one or more ``Insight`` rows tied to the LlmInsightRun, plus a
``ScoreSet`` snapshot on ``LlmInsightRun.input_snapshot``.

LLM narration is optional. When ``OPENAI_API_KEY`` is set the service tries to
generate a short executive summary via OpenAI Chat Completions. If the call
fails or no key is configured we still emit deterministic insight rows so the
UI always has content. Anthropic remains a hook point - this PoC wires OpenAI
only.
"""

from __future__ import annotations

import json
import logging
import re
import uuid
from datetime import datetime
from decimal import Decimal
from typing import Any

import httpx
from sqlalchemy import select, text
from sqlalchemy.orm import Session

from app.config import get_settings
from app.db import models
from app.schemas.analyses import (
    InsightConfig,
    InsightScope,
    ScoreSet,
    StudyAreaScope,
)
from app.services.ai_step1_summary import run as run_step1
from app.services.ai_step2_analysis import run as run_step2
from app.services.ai_step3_recommendations import run as run_step3
from app.services.analysis_log import RunLogger
from app.services.insights_data_prep import prepare_insight_datasets
from app.services.insights_step_inputs import (
    build_step1_input,
    build_step2_input,
    build_step3_input,
)
from app.services.anomalies import list_rule_ids, run_anomaly_scan
from app.services.state_scope import default_state_fips, latest_feed_import_ids_for_state
from app.services.corridor_coverage import compute_corridor_coverage, result_to_snapshot
from app.services.county_equity import compute_county_equity_from_tracts
from app.services.county_scores import CountyRollup, aggregate_counties_for_run
from app.services.geo_kpi_profile import build_profiles_for_run
from app.services.insights_context import build_insights_context
from app.services.llm_client import complete_json
from app.services.kpi_engine import (
    HUB_DEFINITION_LABEL,
    compute_county_kpi_rollups,
    compute_scores,
)
from app.services.performance_score import (
    apply_to_score_set as apply_performance_score,
    compute_performance,
    load_latest_accessibility_summary,
)

logger = logging.getLogger(__name__)

_INSIGHT_ACTIVE_STATUSES = frozenset({"pending", "queued", "running"})


def _scale_connectivity_in_scores(scores: dict[str, Any]) -> dict[str, Any]:
    """Scale the statewide connectivity_score to the 0-100 range used by every
    sibling score (frequency/accessibility/equity).

    The ScoreSet stores connectivity as a 0-1-ish fraction, but the API response
    surfaces it ×100 (see ``routers.insights._scale_connectivity_in_scores``).
    The AI steps must reason over the same scaled value the UI shows, so we apply
    the identical transform before handing the scores to the step builders.
    """
    raw = scores.get("connectivity_score")
    if raw is None:
        return scores
    return {**scores, "connectivity_score": round(float(raw) * 100, 1)}


class InsightRunStopped(Exception):
    """Raised when a background worker observes a user stop (status failed)."""


def _to_json_safe(value: Any) -> Any:
    """Recursively coerce DB/numeric types for ``json.dumps`` (e.g. Decimal)."""
    if isinstance(value, Decimal):
        return float(value)
    if isinstance(value, dict):
        return {k: _to_json_safe(v) for k, v in value.items()}
    if isinstance(value, (list, tuple)):
        return [_to_json_safe(v) for v in value]
    return value


def _json_dumps_safe(obj: Any) -> str:
    return json.dumps(_to_json_safe(obj))


_ALL_MODULES: tuple[str, ...] = ("step1", "ai2", "step2", "ai4", "step3")


def _stage_model(run_model: str | None, stage_default: str, global_default: str) -> str:
    """Resolve the model for one stage.

    ``run.model`` always carries the global default (set by the router), so it is
    treated as an explicit override only when the operator picked a model that
    differs from that global default; otherwise the per-stage default applies.
    """
    if run_model and run_model != global_default:
        return run_model
    return stage_default


def _state_fips_for_scope(scope: InsightScope) -> str | None:
    """Best-effort state hint from a scope's feed metadata.

    Currently the InsightScope schema does not expose state_fips directly; the
    AI modules degrade to ``None`` when one is not available, which means county
    rollups span all loaded states. The web client passes state_fips as part of
    the InsightCreate body in the next release.
    """
    raw = getattr(scope, "state_fips", None)
    if isinstance(raw, str) and raw.strip():
        return raw.strip().zfill(2)
    return None


def stop_insight_run(db: Session, *, llm_run_id: uuid.UUID) -> bool:
    """Mark an active insight run as failed so workers exit and reruns are allowed."""
    run = db.get(models.LlmInsightRun, llm_run_id)
    if run is None or run.status not in _INSIGHT_ACTIVE_STATUSES:
        return False

    previous_status = run.status
    snapshot = dict(run.input_snapshot or {})
    snapshot.pop("pending_module_reruns", None)
    run.input_snapshot = snapshot
    run.status = "failed"
    run.error_log = "Stopped by user"
    run.finished_at = datetime.utcnow()
    db.flush()

    RunLogger("insights", run.id, logger).warn(
        "stopped",
        "insight run stopped by user",
        {"previous_status": previous_status},
    )
    return True


def _abort_if_insight_run_stopped(db: Session, llm_run_id: uuid.UUID) -> None:
    """Refresh run status; raise if the user stopped the run."""
    run = db.get(models.LlmInsightRun, llm_run_id)
    if run is None:
        raise InsightRunStopped("insight run not found")
    db.refresh(run)
    if run.status == "failed":
        raise InsightRunStopped(run.error_log or "insight run stopped")


def mark_insight_run_failed(
    db: Session,
    *,
    llm_run_id: uuid.UUID,
    exc: BaseException,
) -> None:
    """Persist ``failed`` status even when the caller session is aborted."""
    error = f"{type(exc).__name__}: {exc}"
    db.rollback()
    run = db.get(models.LlmInsightRun, llm_run_id)
    if run is None:
        return
    run.status = "failed"
    run.error_log = error
    run.finished_at = datetime.utcnow()
    db.commit()


def run_insight_generation(
    db: Session,
    *,
    llm_run_id: uuid.UUID,
    scope: dict[str, Any] | None = None,
    config: dict[str, Any] | None = None,
    include_anomalies: bool = True,
) -> None:
    """Background entry point.

    ``scope`` and ``config`` are plain dicts so the FastAPI background task can
    pickle the call. They're rehydrated via the Pydantic models before use.
    All AI modules (ai1–ai5) always run.
    """

    run = db.get(models.LlmInsightRun, llm_run_id)
    if run is None or run.status == "failed":
        return
    db.refresh(run)
    if run.status == "failed":
        return
    run.status = "running"
    db.flush()

    parsed_scope = InsightScope.model_validate(scope) if scope else InsightScope()
    parsed_config = InsightConfig.model_validate(config) if config else InsightConfig()
    selected_modules = _ALL_MODULES
    settings = get_settings()
    run_log = RunLogger("insights", run.id, logger)
    run_log.info(
        "start",
        "insight run started",
        {
            "llm_insight_run_id": str(run.id),
            "model": run.model,
            "include_anomalies": include_anomalies,
            "modules": list(selected_modules),
            "config": parsed_config.model_dump(mode="json"),
        },
    )

    try:
        _abort_if_insight_run_stopped(db, llm_run_id)
        run_log.info("context_start", "building insights context (destinations + census)")
        context = build_insights_context(
            db,
            run_id=run.id,
            scope=parsed_scope,
            config=parsed_config,
        )
        run_log.info(
            "context_done",
            "insights context ready",
            {
                "bbox": list(context.bbox),
                "destination_count": sum(context.osm_result.counts.values()),
                "tract_count": context.census_summary.get("tract_count"),
            },
        )

        def _kpi_step(step: str, msg: str, data: dict[str, Any] | None = None) -> None:
            run_log.info(step, msg, data)

        _abort_if_insight_run_stopped(db, llm_run_id)
        run_log.info(
            "kpi_engine_start",
            "computing KPI scores",
            {"reachability_minutes": parsed_config.reachability_minutes},
        )
        score_set, fetch_result = compute_scores(
            db,
            scope=parsed_scope,
            config=parsed_config,
            osm_result=context.osm_result,
            census_rows=context.census_rows,
            bbox=context.bbox,
            on_step=_kpi_step,
            insight_run_id=llm_run_id,
            analysis_run_id=run.analysis_run_id or parsed_scope.analysis_run_id,
        )
        run_log.info(
            "kpi_engine",
            "scores computed",
            {
                "connectivity_score": score_set.connectivity_score,
                "transit_connectivity_score": score_set.transit_connectivity_score,
                "need_score": score_set.need_score,
                "equity_score": score_set.equity_score,
                "frequency_score": score_set.frequency_score,
                "travel_time_score": score_set.travel_time_score,
                "transit_travel_time_score": score_set.transit_travel_time_score,
                "walking_travel_time_score": score_set.walking_travel_time_score,
                "accessibility_score": score_set.accessibility_score,
                "routing_source": score_set.routing_source,
                "hub_definition": HUB_DEFINITION_LABEL,
                "stop_count": (score_set.details or {}).get("stop_count"),
                "hub_stop_count": (score_set.details or {}).get("hub_stop_count"),
            },
        )

        geo_kpi_profiles: dict[str, Any] = {}
        geo_acc_id: uuid.UUID | None = None
        try:
            acc_kpi_meta = (score_set.details or {}).get("accessibility_kpi") or {}
            geo_acc_id = (
                uuid.UUID(acc_kpi_meta["accessibility_run_id"])
                if acc_kpi_meta.get("accessibility_run_id")
                else None
            )
            geo_analysis_id = run.analysis_run_id or parsed_scope.analysis_run_id
            geo_state_fips = _state_fips_for_scope(parsed_scope) or "20"
            run_log.info(
                "geo_kpi_profile_start",
                "building tract/county/state operational KPI profiles",
                {"state_fips": geo_state_fips},
            )
            geo_kpi_profiles = build_profiles_for_run(
                db,
                accessibility_run_id=geo_acc_id,
                analysis_run_id=geo_analysis_id,
                state_fips=geo_state_fips,
            )
            state_profile = geo_kpi_profiles.get("state") or {}
            state_conn = state_profile.get("connectivity_score")
            if state_conn is not None:
                score_set.connectivity_score = round(float(state_conn) / 100.0, 4)
            state_need = state_profile.get("need_score")
            if state_need is not None:
                score_set.need_score = round(float(state_need), 1)
            run_log.info(
                "geo_kpi_profile",
                "operational KPI profiles built",
                {
                    "tract_count": (geo_kpi_profiles.get("meta") or {}).get("tract_count"),
                    "county_count": (geo_kpi_profiles.get("meta") or {}).get("county_count"),
                    "state_connectivity": state_conn,
                    "state_need": state_profile.get("need_score"),
                    "state_jobs_reachable_share": state_profile.get("jobs_reachable_share"),
                    "state_stop_coverage": state_profile.get("state_stop_coverage"),
                    "state_route_availability": state_profile.get("state_route_availability"),
                    "state_median_travel_time_min": state_profile.get("median_travel_time_min"),
                    "state_transit_travel_time_min": state_profile.get("transit_travel_time_min"),
                    "state_walking_travel_time_min": state_profile.get("walking_travel_time_min"),
                    "state_scores_after_overlay": {
                        "connectivity_score": score_set.connectivity_score,
                        "transit_connectivity_score": score_set.transit_connectivity_score,
                        "need_score": score_set.need_score,
                        "equity_score": score_set.equity_score,
                        "frequency_score": score_set.frequency_score,
                        "travel_time_score": score_set.travel_time_score,
                        "transit_travel_time_score": score_set.transit_travel_time_score,
                        "walking_travel_time_score": score_set.walking_travel_time_score,
                        "accessibility_score": score_set.accessibility_score,
                    },
                },
            )
        except Exception as exc:  # noqa: BLE001
            run_log.error("geo_kpi_profile", f"{type(exc).__name__}: {exc}")
            logger.exception("geo KPI profile build failed; continuing without it")
            geo_kpi_profiles = {}

        run_log.info("gap_summary_start", "loading linked gap analysis summary")
        gap_summary = _gap_summary(db, analysis_run_id=run.analysis_run_id or parsed_scope.analysis_run_id)
        if gap_summary:
            run_log.info("gap_summary", "gap-findings aggregate joined", gap_summary)

        anomaly_summary: dict[str, Any] = {}
        if include_anomalies:
            run_log.info("anomaly_summary_start", "scanning GTFS anomalies")
            anomaly_summary = _anomaly_summary(
                db,
                scope=parsed_scope,
                config=parsed_config,
            )
            run_log.info(
                "anomaly_summary",
                f"anomaly scan complete (grand_total={anomaly_summary.get('grand_total', 0)})",
                {
                    "grand_total": anomaly_summary.get("grand_total"),
                    "totals_by_rule": anomaly_summary.get("totals_by_rule"),
                },
            )

        analysis_run_id = run.analysis_run_id or parsed_scope.analysis_run_id
        state_fips_hint = _state_fips_for_scope(parsed_scope)
        counties = []
        if analysis_run_id is not None:
            run_log.info(
                "county_rollup_start",
                "aggregating county gap scores",
                {"analysis_run_id": str(analysis_run_id)},
            )
            counties = aggregate_counties_for_run(
                db,
                analysis_run_id=analysis_run_id,
                state_fips=state_fips_hint,
            )
            run_log.info(
                "county_rollup",
                f"computed {len(counties)} county aggregates",
            )

        module_outputs: dict[str, Any] = {}
        insight_count = 0

        # Baseline KPI / connectivity / accessibility narratives are kept so the
        # gap dashboard and AI insights pane have the same context as before.
        run_log.info("baseline_start", "writing baseline KPI insight rows")
        baseline_rows = _draft_insights(
            score_set=score_set,
            gap_summary=gap_summary,
            anomaly_summary=anomaly_summary,
            scope=parsed_scope,
            config=parsed_config,
            model_label=run.model,
        )
        baseline_citations = {
            "kind": "kpi_baseline",
            "module": "baseline",
            "scope_level": "state",
            "analysis_run_id": str(analysis_run_id) if analysis_run_id else None,
            "scope": parsed_scope.model_dump(mode="json"),
        }
        for title, body, severity in baseline_rows:
            db.add(
                models.Insight(
                    llm_insight_run_id=run.id,
                    title=title,
                    body=body,
                    severity=severity,
                    citations=baseline_citations,
                )
            )
            insight_count += 1
        run_log.info("baseline_done", f"baseline insights written ({len(baseline_rows)})")

        # Secondary planning KPI: service corridor coverage. Computed before the
        # AI stages because destination-failure datasets and the unified
        # performance score both depend on it. Stored separately from ``scores``
        # so the official OSM travel-time connectivity metric stays the truth.
        corridor_snapshot: dict[str, Any] = {}
        corridor_result = None
        corridor_state_fips = state_fips_hint or "20"
        corridor_buffer_m = float(parsed_config.corridor_buffer_m)
        run_log.info(
            "corridor_coverage_start",
            "computing service corridor coverage",
            {"state_fips": corridor_state_fips, "buffer_m": corridor_buffer_m},
        )
        try:
            corridor_result = compute_corridor_coverage(
                db,
                state_fips=corridor_state_fips,
                feed_import_id=parsed_scope.feed_import_id,
                feed_ids=parsed_scope.feed_ids,
                buffer_m=corridor_buffer_m,
            )
        except Exception as exc:  # noqa: BLE001
            corridor_result = None
            run_log.error("corridor_coverage", f"{type(exc).__name__}: {exc}")
            logger.exception("corridor coverage failed")

        if corridor_result is not None:
            delta = _planning_score_delta(
                db,
                state_fips=corridor_state_fips,
                current_score=corridor_result.planning_score,
                current_run_id=run.id,
            )
            corridor_snapshot = result_to_snapshot(corridor_result, delta_vs_prev=delta)
            if _corridor_snapshot_is_empty(corridor_snapshot):
                corridor_snapshot = {}
            run_log.info(
                "corridor_coverage",
                "service corridor coverage computed",
                {
                    "planning_score": corridor_result.planning_score,
                    "critical_score": corridor_result.critical_score,
                    "destinations_in_corridor": corridor_result.corridor.destinations_in_corridor,
                    "critical_in_corridor": corridor_result.corridor.critical_in_corridor,
                    "delta_vs_prev": delta,
                },
            )

        # Per-county KPI rollups (need, equity, frequency, …) must exist before
        # step1 county KPI snapshots are written from ranking records.
        run_log.info("county_kpi_rollup_start", "computing per-county KPI rollups")
        scores_by_county = _build_scores_by_county(
            db,
            run=run,
            context=context,
            score_set=score_set,
            parsed_scope=parsed_scope,
            parsed_config=parsed_config,
            geo_kpi_profiles=geo_kpi_profiles,
            corridor_snapshot=corridor_snapshot,
            counties=counties,
            analysis_run_id=analysis_run_id,
            run_log=run_log,
        )

        # Deterministic analytical datasets (ranking, clustering, quintiles,
        # adjacency, destination failures). The LLM stages only interpret these.
        _abort_if_insight_run_stopped(db, llm_run_id)
        run_log.info("data_prep_start", "preparing deterministic insight datasets")
        datasets = prepare_insight_datasets(
            db,
            counties=counties,
            analysis_run_id=analysis_run_id,
            state_fips=state_fips_hint,
            corridor_result=corridor_result,
            anomaly_summary=anomaly_summary,
            feed_import_id=parsed_scope.feed_import_id,
            geo_kpi_profiles=geo_kpi_profiles,
            statewide_frequency_score=score_set.frequency_score,
            statewide_scores=score_set.model_dump(mode="json"),
            accessibility_run_id=geo_acc_id,
            scores_by_county=scores_by_county,
            run_log=run_log,
        )
        run_log.info(
            "data_prep",
            "deterministic datasets ready",
            {
                "counties_ranked": datasets["county_rankings"].get("county_count"),
                "risk_clusters": len(datasets["risk_clusters"]["items"]),
                "neighbor_regions": len(datasets["neighbor_clusters"]["items"]),
                "destination_failures": len(datasets["destination_failures"]["items"]),
                "equity_gap_findings": len(
                    datasets["equity_quintiles"]["equity_gap_findings"]["items"]
                ),
            },
        )

        label = "Kansas statewide"
        if parsed_scope.study_area and parsed_scope.study_area.is_set():
            sa = parsed_scope.study_area
            label = sa.city_label or f"{sa.center_lat:.3f}, {sa.center_lon:.3f}"
        step1_input = build_step1_input(
            datasets=datasets,
            score_set_json=_scale_connectivity_in_scores(
                score_set.model_dump(mode="json")
            ),
            gap_summary=gap_summary,
            label=label,
        )

        # Stage 1 — executive summary + ranked-county narratives.
        _abort_if_insight_run_stopped(db, llm_run_id)
        run_log.info("step1_start", "stage 1 — executive summary + county narratives")
        step1_rows, step1_meta = run_step1(
            db,
            llm_insight_run_id=run.id,
            step1_input=step1_input,
            model_label=_stage_model(run.model, settings.llm_model_step1, settings.llm_model),
            run_log=run_log,
        )
        module_outputs["step1"] = step1_meta
        insight_count += len(step1_rows)
        run_log.info("step1", f"stage 1 complete ({len(step1_rows)} rows)", step1_meta)
        _attach_county_ranking_summaries(
            datasets["county_rankings"],
            step1_meta.get("narratives") or {},
        )

        # AI2 insight row omitted from narrative insights; anomaly scan still runs
        # into input_snapshot for the GTFS anomalies block.

        _abort_if_insight_run_stopped(db, llm_run_id)
        run_log.info("step2_start", "stage 2 — root-cause + spatial + equity analysis")
        step2_input = build_step2_input(step1_input=step1_input, datasets=datasets)
        step2_rows, step2_meta = run_step2(
            db,
            llm_insight_run_id=run.id,
            step2_input=step2_input,
            model_label=_stage_model(run.model, settings.llm_model_step2, settings.llm_model),
            run_log=run_log,
        )
        module_outputs["step2"] = step2_meta
        insight_count += len(step2_rows)
        run_log.info("step2", f"stage 2 complete ({len(step2_rows)} rows)", step2_meta)

        _abort_if_insight_run_stopped(db, llm_run_id)

        # Stage 3 — specific, network-tied interventions for worst counties.
        _abort_if_insight_run_stopped(db, llm_run_id)
        run_log.info("step3_start", "stage 3 — specific interventions")
        step3_input = build_step3_input(
            db,
            datasets=datasets,
            state_fips=state_fips_hint,
            feed_import_id=parsed_scope.feed_import_id,
        )
        step3_rows, step3_meta = run_step3(
            db,
            llm_insight_run_id=run.id,
            step3_input=step3_input,
            model_label=_stage_model(run.model, settings.llm_model_step3, settings.llm_model),
            run_log=run_log,
        )
        module_outputs["step3"] = step3_meta
        insight_count += len(step3_rows)
        run_log.info("step3", f"stage 3 complete ({len(step3_rows)} rows)", step3_meta)

        _abort_if_insight_run_stopped(db, llm_run_id)
        run_log.info("performance_score_start", "computing unified performance score")
        accessibility_summary = load_latest_accessibility_summary(
            db,
            state_fips=_state_fips_for_scope(parsed_scope) or "20",
        )
        performance = compute_performance(
            score_set,
            corridor_coverage=corridor_snapshot or None,
            accessibility_summary=accessibility_summary,
            gap_summary=gap_summary,
        )
        apply_performance_score(score_set, performance)
        run_log.info(
            "performance_score",
            "unified performance score computed",
            {
                "performance_score": score_set.performance_score,
                "components": score_set.performance_components,
                "weights": performance.weights,
                "routing_source": score_set.routing_source,
            },
        )

        run_log.info("county_baseline_start", "writing county KPI baseline insights")
        county_baseline_count = _write_county_baseline_insights(
            db,
            llm_insight_run_id=run.id,
            counties=counties,
            scores_by_county=scores_by_county,
            config=parsed_config,
            model_label=run.model,
        )
        insight_count += county_baseline_count
        if county_baseline_count:
            run_log.info(
                "county_baseline_done",
                f"county KPI baseline insights written ({county_baseline_count})",
            )

        run_log.info("snapshot_start", "persisting input snapshot")
        snapshot = {
            "scope": parsed_scope.model_dump(mode="json"),
            "config": parsed_config.model_dump(mode="json"),
            "scores": score_set.model_dump(mode="json"),
            "scores_by_county": scores_by_county,
            "geo_kpi_profiles": geo_kpi_profiles,
            "performance": {
                "version": performance.version,
                "score": performance.score,
                "components": performance.components,
                "weights": performance.weights,
                "inputs": performance.inputs,
            },
            "accessibility_summary": accessibility_summary,
            "gap_summary": gap_summary,
            "anomaly_summary": anomaly_summary,
            "destinations": {
                "from_cache": fetch_result.from_cache,
                "endpoint": fetch_result.endpoint,
                "error": fetch_result.error,
                "counts": fetch_result.counts,
            },
            "census": {
                "vintage": context.census_vintage,
                "summary": context.census_summary,
                "api_probe": context.census_probe,
            },
            "hub_definition": HUB_DEFINITION_LABEL,
            "modules": list(selected_modules),
            "module_outputs": module_outputs,
            "counties": [
                {
                    "state_fips": c.state_fips,
                    "county_fips": c.county_fips,
                    "population": c.population,
                    "gap_count": c.gap_count,
                    "population_uncovered": c.population_uncovered,
                    "average_gap_score": c.average_gap_score,
                    "average_mobility_need": c.average_mobility_need,
                    "underserved_share": c.underserved_share,
                }
                for c in counties
            ],
            "service_corridor_coverage": corridor_snapshot or None,
            "analytics": datasets,
            "scores_by_tract": datasets.get("scores_by_tract") or {},
        }
        from app.services.metric_validation import validate_insight_scores

        snapshot["validation"] = validate_insight_scores(
            scores=score_set.model_dump(mode="json"),
            county_rollups=snapshot.get("counties"),
        )
        run.input_snapshot = snapshot

        run.status = "succeeded"
        run.finished_at = datetime.utcnow()
        run_log.info(
            "complete",
            f"insight run succeeded ({insight_count} insights written)",
            {"insight_count": insight_count, "modules": list(selected_modules)},
        )
    except InsightRunStopped as exc:
        run_log.warn("stopped", "insight run aborted", {"reason": str(exc)})
    except Exception as exc:
        run_log.error("error", f"{type(exc).__name__}: {exc}")
        logger.exception("insight generation failed")
        mark_insight_run_failed(db, llm_run_id=llm_run_id, exc=exc)



def _corridor_snapshot_is_empty(snapshot: dict[str, Any]) -> bool:
    if not snapshot:
        return True
    planning_total = int((snapshot.get("planning") or {}).get("total_count") or 0)
    critical_total = int(
        (snapshot.get("critical_infrastructure") or {}).get("total_count") or 0
    )
    return planning_total == 0 and critical_total == 0


def _attach_county_ranking_summaries(
    county_rankings: dict[str, Any],
    narratives: dict[str, str],
) -> None:
    """Copy LLM county narratives onto ranking rows stored in the run snapshot."""
    if not narratives:
        return
    for key in ("best_items", "worst_items", "items"):
        for item in county_rankings.get(key) or []:
            text = narratives.get(str(item.get("fips", "")).zfill(5))
            if text:
                item["summary"] = text


def _build_scores_by_county(
    db: Session,
    *,
    run: models.LlmInsightRun,
    context: Any,
    score_set: ScoreSet,
    parsed_scope: InsightScope,
    parsed_config: InsightConfig,
    geo_kpi_profiles: dict[str, Any],
    corridor_snapshot: dict[str, Any],
    counties: list[CountyRollup],
    analysis_run_id: uuid.UUID | None,
    run_log: RunLogger | None = None,
) -> dict[str, Any]:
    scores_by_county: dict[str, Any] = {}
    try:
        acc_kpi = (score_set.details or {}).get("accessibility_kpi") or {}
        acc_id_for_rollup = (
            uuid.UUID(acc_kpi["accessibility_run_id"])
            if acc_kpi.get("accessibility_run_id")
            else None
        )
        if acc_id_for_rollup is None and analysis_run_id is not None:
            from app.db import models as _m
            _ar = db.get(_m.AnalysisRun, analysis_run_id)
            if _ar is not None and _ar.accessibility_run_id is not None:
                acc_id_for_rollup = _ar.accessibility_run_id
        scores_by_county = compute_county_kpi_rollups(
            db,
            insight_run_id=run.id,
            census_rows=context.census_rows,
            score_set=score_set,
            budget_minutes=parsed_config.reachability_minutes,
            acc_id=acc_id_for_rollup,
        )
        equity_by_county = compute_county_equity_from_tracts(
            db,
            analysis_run_id=analysis_run_id,
            accessibility_run_id=acc_id_for_rollup,
            state_fips=_state_fips_for_scope(parsed_scope) or "20",
        )
        for fips, county_profile in (geo_kpi_profiles.get("counties") or {}).items():
            target = scores_by_county.setdefault(fips, {})
            target["connectivity_score"] = county_profile.get("connectivity_score")
            target["county_stop_coverage"] = county_profile.get("county_stop_coverage")
            target["county_route_availability"] = county_profile.get(
                "county_route_availability"
            )
            target["jobs_access_share"] = county_profile.get("jobs_reachable_share")
            county_need = county_profile.get("need_score")
            if county_need is not None:
                target["need_score"] = round(float(county_need), 1)
        for fips, equity in equity_by_county.items():
            target = scores_by_county.setdefault(fips, {})
            if equity.get("equity_score") is not None:
                target["equity_score"] = equity["equity_score"]
            if equity.get("has_gtfs") is not None:
                target["equity_has_gtfs"] = equity["has_gtfs"]
                if equity["has_gtfs"] is False:
                    target["frequency_score"] = 0.0
        _attach_county_performance(
            scores_by_county,
            corridor_snapshot=corridor_snapshot,
            counties=counties,
            routing_source=score_set.routing_source,
        )
        if run_log:
            run_log.info(
                "county_kpi_rollup",
                f"computed KPI rollups for {len(scores_by_county)} counties",
            )
    except Exception as exc:  # noqa: BLE001
        if run_log:
            run_log.error("county_kpi_rollup", f"{type(exc).__name__}: {exc}")
        logger.exception("county KPI rollup failed; continuing without it")
        scores_by_county = {}
    return scores_by_county


def _attach_county_performance(
    scores_by_county: dict[str, Any],
    *,
    corridor_snapshot: dict[str, Any],
    counties: list[CountyRollup],
    routing_source: str | None,
) -> None:
    """Merge a unified performance score into each county rollup.

    Reuses ``compute_performance`` with county-scoped inputs (the county's KPI
    slice, its corridor planning score, and its gap rollup) so the composite is
    computed with the same formula and weights as the statewide score.
    """
    planning_by_county: dict[str, Any] = {}
    planning = (corridor_snapshot or {}).get("planning") or {}
    for c in planning.get("by_county") or []:
        if c.get("county_fips"):
            planning_by_county[c["county_fips"]] = c.get("score")
    gap_by_county = {
        c.county_fips: c.average_gap_score
        for c in counties
        if c.average_gap_score is not None
    }

    for fips, county_scores in scores_by_county.items():
        score_set = ScoreSet(
            connectivity_score=county_scores.get("connectivity_score"),
            need_score=county_scores.get("need_score"),
            equity_score=county_scores.get("equity_score"),
            frequency_score=county_scores.get("frequency_score"),
            accessibility_score=county_scores.get("accessibility_score"),
            routing_source=routing_source,
        )
        accessibility_summary = {
            "population_weighted_jobs_share": county_scores.get("jobs_access_share"),
            "population_weighted_connectivity": county_scores.get("accessibility_score"),
        }
        corridor_coverage = None
        planning_score = planning_by_county.get(fips)
        if planning_score is not None:
            corridor_coverage = {"planning": {"score": planning_score}}
        gap_summary = None
        if fips in gap_by_county:
            gap_summary = {"average_score": gap_by_county[fips]}

        perf = compute_performance(
            score_set,
            corridor_coverage=corridor_coverage,
            accessibility_summary=accessibility_summary,
            gap_summary=gap_summary,
        )
        county_scores["performance_score"] = perf.score
        county_scores["performance_components"] = perf.components
        county_scores["jobs_access_score"] = perf.components.get("jobs_access")
        county_scores["coverage_score"] = perf.components.get("coverage")


def _gap_summary(db: Session, *, analysis_run_id: uuid.UUID | None) -> dict[str, Any]:
    if analysis_run_id is None:
        return {}
    row = db.execute(
        text(
            """
            SELECT COUNT(*) AS gap_count,
                   COALESCE(SUM(population_uncovered), 0) AS uncovered_population,
                   SUM(median_income * population_uncovered)
                     / NULLIF(
                         SUM(population_uncovered) FILTER (
                             WHERE median_income IS NOT NULL AND median_income > 0
                         ),
                         0
                       ) AS avg_median_income
            FROM gap_findings
            WHERE analysis_run_id = :run_id
              AND severity != 'covered'
              AND population_uncovered > 0
            """
        ),
        {"run_id": analysis_run_id},
    ).one_or_none()
    if row is None:
        return {}
    mapping = dict(row._mapping)
    if mapping.get("gap_count") is not None:
        mapping["gap_count"] = int(mapping["gap_count"])
    if mapping.get("uncovered_population") is not None:
        mapping["uncovered_population"] = int(mapping["uncovered_population"])
    if mapping.get("avg_median_income") is not None:
        mapping["avg_median_income"] = float(mapping["avg_median_income"])
    mapping["analysis_run_id"] = str(analysis_run_id)
    return mapping


def _anomaly_summary(
    db: Session,
    *,
    scope: InsightScope,
    config: InsightConfig,
) -> dict[str, Any]:
    """Run all registered GTFS anomaly rules for feeds in scope and aggregate counts."""

    all_rules = list_rule_ids()

    def _scan_feed(
        *,
        feed_import_id: uuid.UUID | None,
        feed_id: uuid.UUID | None,
    ) -> dict[str, Any]:
        resolved, counts, rules = run_anomaly_scan(
            db,
            feed_import_id=feed_import_id,
            feed_id=feed_id,
            rules=all_rules,
            config=config,
        )
        return {
            "feed_id": str(feed_id) if feed_id else None,
            "feed_import_id": str(resolved) if resolved else (
                str(feed_import_id) if feed_import_id else None
            ),
            "counts_by_rule": counts,
            "rules_run": rules,
            "total": sum(counts.values()),
        }

    if scope.feed_import_id is not None:
        entry = _scan_feed(feed_import_id=scope.feed_import_id, feed_id=None)
        db.commit()
        return {
            "by_feed": [entry],
            "totals_by_rule": dict(entry["counts_by_rule"]),
            "rules_run": all_rules,
            "grand_total": entry["total"],
        }

    if scope.feed_ids:
        per_feed = [
            _scan_feed(feed_import_id=None, feed_id=feed_id)
            for feed_id in scope.feed_ids
        ]
        db.commit()
        totals: dict[str, int] = {}
        for entry in per_feed:
            for rule_id, n in (entry.get("counts_by_rule") or {}).items():
                totals[rule_id] = totals.get(rule_id, 0) + int(n)
        return {
            "by_feed": per_feed,
            "totals_by_rule": totals,
            "rules_run": all_rules,
            "grand_total": sum(totals.values()),
        }

    state_fips = (scope.state_fips or "").strip() or default_state_fips(db)
    import_ids = latest_feed_import_ids_for_state(db, state_fips)
    if import_ids:
        per_feed = [
            _scan_feed(feed_import_id=fid, feed_id=None) for fid in import_ids
        ]
        db.commit()
        totals: dict[str, int] = {}
        for entry in per_feed:
            for rule_id, n in (entry.get("counts_by_rule") or {}).items():
                totals[rule_id] = totals.get(rule_id, 0) + int(n)
        return {
            "by_feed": per_feed,
            "totals_by_rule": totals,
            "rules_run": all_rules,
            "grand_total": sum(totals.values()),
            "state_fips": state_fips,
        }

    rows = db.execute(
        text(
            """
            SELECT rule, severity, COUNT(*) AS n
            FROM data_anomalies
            GROUP BY rule, severity
            ORDER BY n DESC
            """
        )
    ).mappings().all()
    totals_by_rule: dict[str, int] = {}
    severity_totals: dict[str, int] = {}
    for r in rows:
        totals_by_rule[str(r["rule"])] = totals_by_rule.get(str(r["rule"]), 0) + int(r["n"])
        severity_totals[str(r["severity"])] = severity_totals.get(str(r["severity"]), 0) + int(r["n"])
    return {
        "totals_by_rule": totals_by_rule,
        "totals_by_severity": severity_totals,
        "rules_run": all_rules,
        "grand_total": sum(totals_by_rule.values()),
    }


def _score_badge(score: float | None, *, precision: int = 1) -> str:
    if score is None:
        return "n/a"
    return f"{float(score):.{precision}f}"


def _format_score(value: float | None, *, precision: int = 2) -> str:
    if value is None:
        return "n/a"
    return f"{value:.{precision}f}"


def _declarative_llm_text(text: str) -> str:
    stripped = text.strip()
    if not stripped:
        return stripped
    parts = re.split(r"(?<=[.!?])\s+", stripped)
    kept = [p for p in parts if p.strip() and not p.rstrip().endswith("?")]
    if kept:
        return " ".join(kept).strip()
    return re.sub(r"\?+\s*$", ".", stripped).strip()


_COUNTY_KPI_BATCH = 15

_COUNTY_KPI_LLM_SYSTEM = (
    "You are a transit-planning analyst. For each county in the batch return "
    '{"fips", "summary"} where summary is 2-3 declarative sentences synthesizing '
    "that county's travel-time performance and gap context from the input. "
    "Quote supplied figures verbatim when they sharpen the point."
)


def _chunk_counties(seq: list[CountyRollup], size: int) -> list[list[CountyRollup]]:
    if size <= 0:
        return [list(seq)] if seq else []
    return [seq[i : i + size] for i in range(0, len(seq), size)]


def _county_travel_time_body(
    county_scores: dict[str, Any],
    *,
    budget_minutes: int,
) -> str:
    details = county_scores.get("travel_time_details") or {}
    body_lines = [
        f"Transit travel time score: {_format_score(county_scores.get('transit_travel_time_score'))} (0-100).",
        f"Walking travel time score: {_format_score(county_scores.get('walking_travel_time_score'))} (0-100).",
        f"Budget: {budget_minutes} min. Transit score counts only tracts with an active transit route.",
    ]
    median = details.get("transit_median_minutes")
    no_transit = details.get("tracts_no_transit")
    if median is not None:
        body_lines.append(
            f"Median transit travel time (tracts with transit): {float(median):.1f} min."
        )
    if no_transit is not None and int(no_transit) > 0:
        body_lines.append(f"Tracts with no transit route: {int(no_transit)}.")
    walk_median = details.get("walking_median_minutes")
    if walk_median is not None:
        body_lines.append(
            f"Median walking travel time (all tracts): {float(walk_median):.1f} min."
        )
    return "\n".join(body_lines)


def _county_gap_body(county: CountyRollup) -> str | None:
    gap_count = int(county.gap_count or 0)
    if gap_count <= 0:
        return None
    body_lines = [f"Gap polygons in the referenced analysis run: {gap_count}."]
    uncov = int(county.population_uncovered or 0)
    if uncov:
        body_lines.append(
            f"Estimated uncovered population in those polygons: {uncov:,}."
        )
    if county.median_household_income is not None:
        body_lines.append(
            f"Average median household income in those polygons: "
            f"${int(county.median_household_income):,}."
        )
    return "\n".join(body_lines)


def _write_county_baseline_insights(
    db: Session,
    *,
    llm_insight_run_id: uuid.UUID,
    counties: list[CountyRollup],
    scores_by_county: dict[str, Any],
    config: InsightConfig,
    model_label: str | None,
) -> int:
    if not counties:
        return 0

    llm_payloads: list[dict[str, Any]] = []
    written = 0

    for county in counties:
        fips = county.county_fips
        county_scores = scores_by_county.get(fips) or {}
        name = county.county_name or fips
        base_citation = {
            "kind": "kpi_baseline",
            "module": "baseline",
            "scope_level": "county",
            "county_fips": fips,
            "fips": fips,
            "county_name": name,
            "state_fips": county.state_fips,
        }

        travel_body = _county_travel_time_body(
            county_scores, budget_minutes=config.reachability_minutes
        )
        db.add(
            models.Insight(
                llm_insight_run_id=llm_insight_run_id,
                title="Travel time performance",
                body=travel_body,
                severity=_score_badge(county_scores.get("transit_travel_time_score")),
                citations={**base_citation, "metric": "travel_time"},
            )
        )
        written += 1

        gap_body = _county_gap_body(county)
        if gap_body:
            db.add(
                models.Insight(
                    llm_insight_run_id=llm_insight_run_id,
                    title="Linked gap analysis context",
                    body=gap_body,
                    severity=str(int(county.gap_count or 0)),
                    citations={**base_citation, "metric": "gap"},
                )
            )
            written += 1

        llm_payloads.append(
            {
                "fips": fips,
                "county_name": name,
                "travel_time": travel_body,
                "gap_context": gap_body,
            }
        )

    summaries: dict[str, str] = {}
    for batch in _chunk_counties(counties, _COUNTY_KPI_BATCH):
        envelope = complete_json(
            system=_COUNTY_KPI_LLM_SYSTEM,
            payload={
                "budget_minutes": config.reachability_minutes,
                "counties": [
                    p
                    for p in llm_payloads
                    if p["fips"] in {c.county_fips for c in batch}
                ],
            },
            model=model_label,
            stage="baseline",
            run_id=llm_insight_run_id,
        )
        if envelope is None:
            continue
        for res in envelope.get("results") or []:
            fips = res.get("fips")
            summary = (res.get("summary") or "").strip()
            if fips and summary:
                summaries[str(fips)] = summary

    for county in counties:
        summary = summaries.get(county.county_fips)
        if not summary:
            continue
        name = county.county_name or county.county_fips
        db.add(
            models.Insight(
                llm_insight_run_id=llm_insight_run_id,
                title=f"{name} — KPI summary",
                body=summary,
                severity="info",
                citations={
                    "kind": "kpi_baseline",
                    "module": "baseline",
                    "scope_level": "county",
                    "county_fips": county.county_fips,
                    "fips": county.county_fips,
                    "county_name": name,
                    "state_fips": county.state_fips,
                    "metric": "kpi_summary",
                    "llm_narrated": True,
                },
            )
        )
        written += 1

    return written


def _draft_insights(
    *,
    score_set: ScoreSet,
    gap_summary: dict[str, Any],
    anomaly_summary: dict[str, Any],
    scope: InsightScope,
    config: InsightConfig,
    model_label: str,
) -> list[tuple[str, str, str]]:
    rows: list[tuple[str, str, str]] = []

    if score_set.connectivity_by_category:
        rows.append(_connectivity_insight(score_set, config))
    rows.append(_travel_time_insight(score_set, config))
    if gap_summary and gap_summary.get("gap_count"):
        rows.append(_gap_insight(gap_summary))

    return rows


def _kpi_summary_insight(
    score_set: ScoreSet,
    scope: InsightScope,
    config: InsightConfig,
) -> tuple[str, str, str]:
    label = "Statewide Kansas"
    if scope.study_area and scope.study_area.is_set():
        sa = scope.study_area
        label = sa.city_label or f"{sa.center_lat:.3f}, {sa.center_lon:.3f}"
    title = f"KPI snapshot - {label}"
    body_lines = [
        f"Reachability budget: {config.reachability_minutes} minutes.",
        f"Connectivity:  {_format_score(score_set.connectivity_score)}",
        f"Need:          {_format_score(score_set.need_score)}",
        f"Equity:        {_format_score(score_set.equity_score)}",
        f"Frequency:     {_format_score(score_set.frequency_score)}",
        f"Travel Time:   {_format_score(score_set.travel_time_score)}",
        f"Accessibility: {_format_score(score_set.accessibility_score)}",
    ]
    return title, "\n".join(body_lines), _score_badge(score_set.connectivity_score)


def _connectivity_insight(score_set: ScoreSet, config: InsightConfig) -> tuple[str, str, str]:
    rows = score_set.connectivity_by_category
    if not rows:
        return (
            "Connectivity coverage",
            "No OSM destinations were resolved for the requested scope.",
            "info",
        )
    lines = [
        f"Within a {config.reachability_minutes}-minute budget:",
    ]
    for r in rows:
        if r.total_count == 0:
            lines.append(f"  {r.category}: no destinations found in scope")
            continue
        share_pct = (r.reachable_share or 0) * 100
        lines.append(
            f"  {r.category}: {r.reachable_count}/{r.total_count} reachable ({share_pct:.0f}%)"
        )
    return (
        "Connectivity by destination class",
        "\n".join(lines),
        _score_badge(score_set.connectivity_score),
    )


def _travel_time_insight(score_set: ScoreSet, config: InsightConfig) -> tuple[str, str, str]:
    transit_details = score_set.details.get("transit_travel_time") if isinstance(score_set.details, dict) else None
    walking_details = score_set.details.get("walking_travel_time") if isinstance(score_set.details, dict) else None
    body_lines = [
        f"Transit travel time score: {_format_score(score_set.transit_travel_time_score)} (0-100).",
        f"Walking travel time score: {_format_score(score_set.walking_travel_time_score)} (0-100).",
        f"Budget: {config.reachability_minutes} min. Transit score counts only tracts with an active transit route.",
    ]
    if isinstance(transit_details, dict):
        median = transit_details.get("actual_median_minutes")
        no_transit = transit_details.get("tracts_no_transit")
        if median is not None:
            body_lines.append(f"Median transit travel time (tracts with transit): {float(median):.1f} min.")
        if no_transit is not None and int(no_transit) > 0:
            body_lines.append(f"Tracts with no transit route: {int(no_transit)}.")
    if isinstance(walking_details, dict):
        median = walking_details.get("actual_median_minutes")
        if median is not None:
            body_lines.append(f"Median walking travel time (all tracts): {float(median):.1f} min.")
    return (
        "Travel time performance",
        "\n".join(body_lines),
        _score_badge(score_set.transit_travel_time_score),
    )


def _accessibility_insight(score_set: ScoreSet) -> tuple[str, str, str]:
    details = score_set.details.get("accessibility") if isinstance(score_set.details, dict) else None
    body_lines = [
        f"Accessibility score: {_format_score(score_set.accessibility_score)} (0-100).",
        f"Hub definition: {HUB_DEFINITION_LABEL}.",
    ]
    if isinstance(details, dict):
        weighted = details.get("weighted_mean_km")
        hub_count = details.get("hub_stop_count")
        if weighted is not None:
            body_lines.append(
                f"Population-weighted distance to nearest hub stop: {float(weighted):.2f} km."
            )
        if hub_count is not None:
            body_lines.append(f"Bus hub stops in scope: {int(hub_count)}.")
    return (
        "Hub accessibility",
        "\n".join(body_lines),
        _score_badge(score_set.accessibility_score),
    )


def _gap_insight(gap_summary: dict[str, Any]) -> tuple[str, str, str]:
    count = int(gap_summary.get("gap_count") or 0)
    uncov = int(gap_summary.get("uncovered_population") or 0)
    avg_income = gap_summary.get("avg_median_income")
    body_lines = [
        f"Gap polygons in the referenced analysis run: {count}.",
    ]
    if uncov:
        body_lines.append(f"Estimated uncovered population in those polygons: {uncov:,}.")
    if avg_income is not None:
        body_lines.append(f"Average median household income in those polygons: ${int(avg_income):,}.")
    return "Linked gap analysis context", "\n".join(body_lines), str(count)


def _maybe_llm_executive_summary(
    *,
    score_set: ScoreSet,
    gap_summary: dict[str, Any],
    anomaly_summary: dict[str, Any],
    scope: InsightScope,
    model_label: str,
) -> tuple[str, str, str] | None:
    settings = get_settings()
    if not settings.openai_api_key:
        return None

    label = "Kansas statewide"
    if scope.study_area and scope.study_area.is_set():
        sa = scope.study_area
        label = sa.city_label or f"{sa.center_lat:.3f}, {sa.center_lon:.3f}"

    payload = {
        "label": label,
        "scores": score_set.model_dump(mode="json", exclude={"details"}),
        "destination_counts": score_set.details.get("destination_counts") if isinstance(score_set.details, dict) else None,
        "gap_summary": gap_summary,
        "anomaly_summary": {
            "totals_by_rule": anomaly_summary.get("totals_by_rule"),
            "grand_total": anomaly_summary.get("grand_total"),
        },
    }
    system_prompt = (
        "You are a transit-planning analyst. Summarize the supplied KPI snapshot for a "
        "non-technical audience in 4-6 declarative sentences. Cite numeric scores. "
        "Avoid speculation and recommendations framed as questions. "
        "Do not ask questions, do not address the reader, and do not use question marks."
    )

    try:
        with httpx.Client(timeout=30) as client:
            resp = client.post(
                "https://api.openai.com/v1/chat/completions",
                headers={
                    "Authorization": f"Bearer {settings.openai_api_key}",
                    "Content-Type": "application/json",
                },
                json={
                    "model": model_label or settings.llm_model,
                    "temperature": 0.2,
                    "messages": [
                        {"role": "system", "content": system_prompt},
                        {"role": "user", "content": _json_dumps_safe(payload)},
                    ],
                },
            )
        if resp.status_code != 200:
            logger.warning("OpenAI summary failed: HTTP %s", resp.status_code)
            return None
        data = resp.json()
        body = _declarative_llm_text(
            (data["choices"][0]["message"]["content"] or "").strip()
        )
        if not body:
            return None
        return (
            f"Executive summary - {label}",
            body,
            _score_badge(score_set.connectivity_score),
        )
    except Exception:
        logger.exception("OpenAI summary call failed")
        return None


def _planning_score_delta(
    db: Session,
    *,
    state_fips: str,
    current_score: float | None,
    current_run_id: uuid.UUID,
) -> float | None:
    """Return ``current_score - prior_score`` for the same state scope.

    Looks back through previous succeeded ``LlmInsightRun`` rows whose
    ``input_snapshot.service_corridor_coverage.planning.score`` is populated
    for the same ``state_fips``. Returns ``None`` when no comparable prior
    run exists or the current score is null.
    """
    if current_score is None:
        return None
    rows = db.execute(
        text(
            """
            SELECT input_snapshot
              FROM llm_insight_runs
             WHERE status = 'succeeded'
               AND id <> :run_id
               AND input_snapshot ? 'service_corridor_coverage'
             ORDER BY created_at DESC
             LIMIT 25
            """
        ),
        {"run_id": current_run_id},
    ).all()
    for row in rows:
        snapshot = row[0] or {}
        scope = snapshot.get("scope") or {}
        if str(scope.get("state_fips") or "").zfill(2) not in (state_fips, ""):
            continue
        coverage = snapshot.get("service_corridor_coverage") or {}
        planning = coverage.get("planning") or {}
        prior = planning.get("score")
        if prior is None:
            continue
        return round(float(current_score) - float(prior), 2)
    return None
