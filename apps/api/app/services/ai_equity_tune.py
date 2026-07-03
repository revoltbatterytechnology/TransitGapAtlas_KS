"""AI4 — Suggest per-county equity weight profiles (suggestion-only).

Persists rows into ``equity_weight_profiles`` with ``status='suggested'``. Per
the platform AI guardrails, production KPI scoring continues to use fixed
default weights until an operator explicitly applies a profile via
``POST /insights/equity-profiles/{id}/apply``.
"""

from __future__ import annotations

import logging
import uuid
from typing import Any

from sqlalchemy import text
from sqlalchemy.orm import Session

from app.db import models
from app.services.county_scores import CountyRollup

logger = logging.getLogger(__name__)


_DEFAULT_WEIGHTS: dict[str, float] = {
    "population": 0.55,
    "mobility_need": 0.35,
    "distance": 0.10,
}


def suggest_equity_profiles(
    db: Session,
    *,
    llm_insight_run_id: uuid.UUID,
    counties: list[CountyRollup],
    state_fips: str,
    top_n: int = 6,
) -> list[models.EquityWeightProfile]:
    """Generate one suggested profile per county with elevated mobility need.

    Deterministic rule: counties whose ``average_mobility_need >= 0.3`` get a
    profile that tilts toward mobility-need; others receive a default-aligned
    profile so the operator can compare them side-by-side.
    """
    selected = sorted(
        counties,
        key=lambda c: c.average_mobility_need or 0,
        reverse=True,
    )[:top_n]

    inserted: list[models.EquityWeightProfile] = []
    for county in selected:
        weights, rationale = _weights_for_county(county)
        profile = models.EquityWeightProfile(
            state_fips=state_fips,
            county_fips=county.county_fips,
            name=f"AI4 suggestion — county {county.county_fips}",
            status="suggested",
            weights=weights,
            rationale=rationale,
            source_llm_run_id=llm_insight_run_id,
        )
        db.add(profile)
        inserted.append(profile)

        db.add(
            models.Insight(
                llm_insight_run_id=llm_insight_run_id,
                title=f"Equity weight suggestion — county {county.county_fips}",
                body=rationale,
                severity="info",
                citations={
                    "kind": "equity_weights",
                    "module": "ai4",
                    "status": "suggested",
                    "state_fips": state_fips,
                    "county_fips": county.county_fips,
                    "weights": weights,
                    "default_weights": _DEFAULT_WEIGHTS,
                },
            )
        )
    return inserted


def _weights_for_county(county: CountyRollup) -> tuple[dict[str, float], str]:
    need = county.average_mobility_need or 0.0
    if need >= 0.3:
        weights = {
            "population": 0.40,
            "mobility_need": 0.50,
            "distance": 0.10,
        }
        rationale = (
            f"County {county.county_fips} averages a mobility-need index of "
            f"{need:.2f} with an underserved-tract share of "
            f"{(county.underserved_share or 0)*100:.0f}%. Suggested profile tilts "
            "toward mobility-need (0.50) over population (0.40), keeping the "
            "distance term at 0.10. Apply only after operator review."
        )
    else:
        weights = dict(_DEFAULT_WEIGHTS)
        rationale = (
            f"County {county.county_fips} has typical mobility-need profile "
            f"({need:.2f}); a balanced default-aligned weight set is suggested "
            "for comparison. Production scoring keeps fixed weights unless this "
            "profile is explicitly applied."
        )
    return weights, rationale


def apply_equity_profile(
    db: Session, *, profile_id: uuid.UUID
) -> tuple[models.EquityWeightProfile | None, uuid.UUID | None]:
    """Operator-confirmed apply of a suggested profile.

    Marks the profile ``applied`` and enqueues a follow-up gap analysis run
    that uses the profile's population / mobility-need / distance weights so
    the dashboard reflects the new equity emphasis. Returns the updated
    profile and the new ``AnalysisRun.id`` (or ``None`` when the profile was
    already applied / missing).
    """
    profile = db.get(models.EquityWeightProfile, profile_id)
    if profile is None:
        return None, None
    if profile.status == "applied":
        return profile, None

    from datetime import datetime

    profile.status = "applied"
    profile.applied_at = datetime.utcnow()

    weights = profile.weights or {}
    new_run_id = _queue_gap_rerun_from_profile(db, profile=profile, weights=weights)
    return profile, new_run_id


def _queue_gap_rerun_from_profile(
    db: Session,
    *,
    profile: models.EquityWeightProfile,
    weights: dict[str, float],
) -> uuid.UUID | None:
    """Insert a queued gap ``AnalysisRun`` re-scoring with the applied weights.

    Routes the actual execution through the same background mechanism as the
    standard ``POST /analyses/gap`` flow. The applied profile is recorded on
    ``params.equity_profile_id`` so audits can trace the change later.
    """
    latest = db.execute(
        text(
            """
            SELECT id, params
              FROM analysis_runs
             WHERE kind = 'gap'
               AND status = 'succeeded'
               AND (
                    :state_fips IS NULL
                    OR (params->>'state_fips') = :state_fips
               )
             ORDER BY created_at DESC
             LIMIT 1
            """
        ),
        {"state_fips": profile.state_fips},
    ).one_or_none()
    base_params: dict[str, Any] = dict(latest.params or {}) if latest else {}
    base_params["state_fips"] = profile.state_fips
    base_params["weight_population"] = float(weights.get("population", 0.55))
    base_params["weight_mobility_need"] = float(weights.get("mobility_need", 0.35))
    base_params["weight_distance"] = float(weights.get("distance", 0.10))
    base_params["equity_profile_id"] = str(profile.id)
    base_params["equity_profile_county_fips"] = profile.county_fips

    new_run = models.AnalysisRun(
        kind="gap",
        status="queued",
        params=base_params,
    )
    db.add(new_run)
    db.flush()

    try:
        from app.routers.analyses import _run_gap_task
        from threading import Thread

        Thread(target=_run_gap_task, args=(new_run.id,), daemon=True).start()
    except Exception:  # noqa: BLE001
        logger.exception(
            "failed to start follow-up gap analysis from equity profile %s",
            profile.id,
        )
    return new_run.id
