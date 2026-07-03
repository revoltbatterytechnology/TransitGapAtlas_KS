"""Unified Kansas Transit Intelligence Performance Score.

Composite 0-100 metric combining the existing KPI dimensions and the new
r5-backed accessibility outputs. The weights live in this module so they
stay reviewable and versioned alongside the formula.

Default weights mirror the product blueprint:

================ =========
Component         Weight
================ =========
connectivity      0.25
30-min job access 0.20
frequency         0.15
coverage          0.15
equity            0.15
gap inverse       0.10
================ =========

Any component that resolves to ``None`` is dropped and the remaining weights
are renormalised so the composite is comparable across runs that have
partial data.
"""

from __future__ import annotations

import logging
import uuid
from dataclasses import dataclass
from typing import Any

from sqlalchemy import text
from sqlalchemy.exc import ProgrammingError
from sqlalchemy.orm import Session

from app.db import models
from app.schemas.analyses import ScoreSet

logger = logging.getLogger(__name__)


PERFORMANCE_VERSION = "performance.v1"


@dataclass
class PerformanceWeights:
    connectivity: float = 0.25
    jobs_access: float = 0.20
    frequency: float = 0.15
    coverage: float = 0.15
    equity: float = 0.15
    gap_inverse: float = 0.10

    def as_dict(self) -> dict[str, float]:
        return {
            "connectivity": self.connectivity,
            "jobs_access": self.jobs_access,
            "frequency": self.frequency,
            "coverage": self.coverage,
            "equity": self.equity,
            "gap_inverse": self.gap_inverse,
        }


@dataclass
class PerformanceResult:
    version: str
    score: float | None
    weights: dict[str, float]
    components: dict[str, float | None]
    inputs: dict[str, Any]


DEFAULT_WEIGHTS = PerformanceWeights()


def compute_performance(
    score_set: ScoreSet,
    *,
    corridor_coverage: dict[str, Any] | None = None,
    accessibility_summary: dict[str, Any] | None = None,
    gap_summary: dict[str, Any] | None = None,
    weights: PerformanceWeights | None = None,
) -> PerformanceResult:
    """Compute the unified performance score for one insight snapshot.

    ``score_set`` carries the six KPI dimensions. ``corridor_coverage`` is the
    ``service_corridor_coverage`` snapshot block. ``accessibility_summary``
    is the optional summary JSON of the most recent ``AccessibilityRun``
    linked to the insight. ``gap_summary`` is the linked gap-analysis row.
    """
    weights = weights or DEFAULT_WEIGHTS

    connectivity = _coerce_score(score_set.connectivity_score)
    frequency = _coerce_score(score_set.frequency_score)
    equity = _coerce_score(score_set.equity_score)

    jobs_access = _jobs_access_score(accessibility_summary)
    coverage = _coverage_score(corridor_coverage, accessibility_summary)
    gap_inverse = _gap_inverse_score(gap_summary)

    components: dict[str, float | None] = {
        "connectivity": connectivity,
        "jobs_access": jobs_access,
        "frequency": frequency,
        "coverage": coverage,
        "equity": equity,
        "gap_inverse": gap_inverse,
    }

    score = _weighted_combine(components, weights.as_dict())
    return PerformanceResult(
        version=PERFORMANCE_VERSION,
        score=score,
        weights=weights.as_dict(),
        components=components,
        inputs={
            "has_accessibility_summary": accessibility_summary is not None,
            "has_corridor_coverage": bool(corridor_coverage),
            "has_gap_summary": bool(gap_summary),
            "routing_source": score_set.routing_source,
        },
    )


def apply_to_score_set(
    score_set: ScoreSet,
    result: PerformanceResult,
) -> ScoreSet:
    """Mutate ``score_set`` in place with composite fields and return it."""
    score_set.performance_score = result.score
    score_set.performance_components = result.components
    if result.components.get("jobs_access") is not None:
        score_set.jobs_access_score = result.components["jobs_access"]
    if result.components.get("coverage") is not None:
        score_set.coverage_score = result.components["coverage"]
    details = dict(score_set.details or {})
    details["performance"] = {
        "version": result.version,
        "weights": result.weights,
        "components": result.components,
        "inputs": result.inputs,
    }
    score_set.details = details
    return score_set


def load_latest_accessibility_summary(
    db: Session,
    *,
    state_fips: str | None,
) -> dict[str, Any] | None:
    """Return the summary JSON of the most recent succeeded accessibility run."""
    try:
        stmt = (
            db.query(models.AccessibilityRun)
            .filter(models.AccessibilityRun.status == "succeeded")
            .order_by(models.AccessibilityRun.created_at.desc())
        )
        if state_fips:
            stmt = stmt.filter(models.AccessibilityRun.state_fips == state_fips)
        run = stmt.first()
    except ProgrammingError:
        db.rollback()
        logger.debug(
            "accessibility_runs table unavailable; skipping jobs-access component"
        )
        return None
    if run is None:
        return None
    summary = dict(run.summary or {})
    summary["accessibility_run_id"] = str(run.id)
    summary["finished_at"] = run.finished_at.isoformat() if run.finished_at else None
    return summary


# ---------------------------------------------------------------------------
# Component helpers
# ---------------------------------------------------------------------------


def _coerce_score(value: Any) -> float | None:
    if value is None:
        return None
    try:
        v = float(value)
    except (TypeError, ValueError):
        return None
    return max(0.0, min(100.0, v))


def _jobs_access_score(accessibility_summary: dict[str, Any] | None) -> float | None:
    if not accessibility_summary:
        return None
    share = accessibility_summary.get("population_weighted_jobs_share")
    if share is None:
        share = accessibility_summary.get("average_jobs_reachable_share")
    if share is None:
        return None
    return round(max(0.0, min(1.0, float(share))) * 100.0, 2)


def _coverage_score(
    corridor_coverage: dict[str, Any] | None,
    accessibility_summary: dict[str, Any] | None,
) -> float | None:
    """Combine corridor (planning) coverage with isochrone-area share when both exist."""
    planning_score: float | None = None
    if corridor_coverage:
        planning = corridor_coverage.get("planning") or {}
        planning_score = _coerce_score(planning.get("score"))

    iso_share: float | None = None
    if accessibility_summary:
        iso_share = accessibility_summary.get("population_weighted_connectivity")
        if iso_share is None:
            iso_share = accessibility_summary.get("average_connectivity")
        iso_share = _coerce_score(iso_share)

    if planning_score is None and iso_share is None:
        return None
    if planning_score is None:
        return iso_share
    if iso_share is None:
        return planning_score
    return round((planning_score + iso_share) / 2.0, 2)


def _gap_inverse_score(gap_summary: dict[str, Any] | None) -> float | None:
    if not gap_summary:
        return None
    avg = gap_summary.get("average_score") or gap_summary.get("avg_score")
    if avg is None:
        return None
    try:
        gap_avg = float(avg)
    except (TypeError, ValueError):
        return None
    gap_avg = max(0.0, min(1.0, gap_avg))
    return round((1.0 - gap_avg) * 100.0, 2)


def _weighted_combine(
    components: dict[str, float | None], weights: dict[str, float]
) -> float | None:
    numerator = 0.0
    denominator = 0.0
    for key, weight in weights.items():
        value = components.get(key)
        if value is None or weight <= 0:
            continue
        numerator += weight * float(value)
        denominator += weight
    if denominator <= 0:
        return None
    return round(numerator / denominator, 2)


def latest_performance_for_run(
    db: Session,
    *,
    llm_run_id: uuid.UUID,
) -> dict[str, Any] | None:
    """Pull the cached performance block from ``LlmInsightRun.input_snapshot``."""
    row = db.execute(
        text(
            "SELECT input_snapshot FROM llm_insight_runs WHERE id = :id"
        ),
        {"id": llm_run_id},
    ).scalar_one_or_none()
    if not row:
        return None
    snapshot = row or {}
    scores = (snapshot.get("scores") or {}) if isinstance(snapshot, dict) else {}
    if not scores:
        return None
    details = scores.get("details") or {}
    perf = details.get("performance") if isinstance(details, dict) else None
    return {
        "performance_score": scores.get("performance_score"),
        "performance_components": scores.get("performance_components"),
        "performance_detail": perf,
        "jobs_access_score": scores.get("jobs_access_score"),
        "coverage_score": scores.get("coverage_score"),
        "routing_source": scores.get("routing_source"),
    }
