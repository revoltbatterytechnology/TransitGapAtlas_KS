"""AI1 — County-narrative insight generation.

Deterministic-first: every county row produces a structured fact bullet and a
short narrative built from the rollup itself. When an OpenAI key is configured
we ask the LLM to rephrase one ranked top-N summary; the structured rows always
ship regardless of LLM availability.
"""

from __future__ import annotations

import json
import logging
import uuid
from typing import Any

import httpx
from sqlalchemy.orm import Session

from app.config import get_settings
from app.db import models
from app.services.county_scores import CountyRollup

logger = logging.getLogger(__name__)


def generate_county_narratives(
    db: Session,
    *,
    llm_insight_run_id: uuid.UUID,
    counties: list[CountyRollup],
    top_n: int = 8,
    model_label: str | None = None,
) -> list[models.Insight]:
    """Persist one ``Insight`` per high-priority county and return them."""

    ranked = sorted(
        counties,
        key=lambda c: (
            c.gap_count > 0,
            c.population_uncovered,
            c.average_gap_score or 0,
        ),
        reverse=True,
    )
    selected = [c for c in ranked if c.gap_count > 0][:top_n] or ranked[:top_n]

    inserted: list[models.Insight] = []
    for county in selected:
        title = county.county_name or county.county_fips
        severity = _severity_for_county(county)
        body = _county_body(county)
        citations = {
            "kind": "county_narrative",
            "module": "ai1",
            "state_fips": county.state_fips,
            "county_fips": county.county_fips,
            "county_name": county.county_name,
            "metrics": {
                "population": county.population,
                "gap_count": county.gap_count,
                "population_uncovered": county.population_uncovered,
                "average_gap_score": county.average_gap_score,
                "average_mobility_need": county.average_mobility_need,
                "average_health_burden": county.average_health_burden,
                "average_composite_need": county.average_composite_need,
                "average_jobs_reachable_share": county.average_jobs_reachable_share,
                "jobs_reachable_total": county.jobs_reachable_total,
                "jobs_density_per_capita": county.jobs_density_per_capita,
                "population_weighted_connectivity": county.population_weighted_connectivity,
                "underserved_share": county.underserved_share,
                "accessibility_run_id": county.accessibility_run_id,
                "avg_transit_travel_time_min": county.avg_transit_travel_time_min,
                "avg_walking_travel_time_min": county.avg_walking_travel_time_min,
            },
        }
        insight = models.Insight(
            llm_insight_run_id=llm_insight_run_id,
            title=title,
            body=body,
            severity=severity,
            citations=citations,
        )
        db.add(insight)
        inserted.append(insight)

    llm_row = _maybe_llm_overview(selected, model_label)
    if llm_row is not None:
        title, body, severity = llm_row
        overview = models.Insight(
            llm_insight_run_id=llm_insight_run_id,
            title=title,
            body=body,
            severity=severity,
            citations={"kind": "county_overview", "module": "ai1", "model": model_label},
        )
        db.add(overview)
        inserted.append(overview)
    return inserted


def _severity_for_county(county: CountyRollup) -> str:
    score = county.average_gap_score or 0.0
    if county.gap_count == 0:
        return "normal"
    if score >= 0.7 or county.population_uncovered >= 50_000:
        return "critical"
    if score >= 0.4 or county.population_uncovered >= 10_000:
        return "elevated"
    return "normal"


def _county_body(county: CountyRollup) -> str:
    lines = [
        f"Total county population: {county.population:,}.",
        f"Gap tracts: {county.gap_count} (population uncovered: {county.population_uncovered:,}).",
    ]
    if county.average_gap_score is not None:
        lines.append(f"Average gap score: {county.average_gap_score:.2f} (0..1).")
    if county.average_composite_need is not None:
        lines.append(
            f"Population-weighted composite need (ACS + CDC PLACES): "
            f"{county.average_composite_need:.2f}."
        )
    elif county.average_mobility_need is not None:
        lines.append(
            f"Average tract mobility-need index (ACS): {county.average_mobility_need:.2f}."
        )
    if county.average_health_burden is not None:
        lines.append(
            f"Population-weighted health burden (CDC PLACES): "
            f"{county.average_health_burden:.2f}."
        )
    if county.average_jobs_reachable_share is not None:
        lines.append(
            f"Average jobs reachable within cutoff (LEHD + r5): "
            f"{county.average_jobs_reachable_share * 100:.1f}%."
        )
    elif county.jobs_density_per_capita is not None:
        lines.append(
            f"LEHD jobs density (contextual): {county.jobs_density_per_capita:.2f} jobs/resident."
        )
    if county.median_household_income is not None:
        lines.append(f"Median household income: ${county.median_household_income:,}.")
    if county.pct_below_poverty is not None:
        lines.append(f"Below poverty (county ACS): {county.pct_below_poverty * 100:.1f}%.")
    if county.underserved_share is not None:
        lines.append(
            f"Served tract share: {county.underserved_share * 100:.0f}%."
        )
    return "\n".join(lines)


def _maybe_llm_overview(
    counties: list[CountyRollup], model_label: str | None
) -> tuple[str, str, str] | None:
    if not counties:
        return None
    settings = get_settings()
    if not settings.openai_api_key:
        return None

    payload = {
        "counties": [
            {
                "state_fips": c.state_fips,
                "county_fips": c.county_fips,
                "county_name": c.county_name,
                "population": c.population,
                "gap_count": c.gap_count,
                "population_uncovered": c.population_uncovered,
                "average_gap_score": c.average_gap_score,
                "average_composite_need": c.average_composite_need,
                "average_health_burden": c.average_health_burden,
                "average_jobs_reachable_share": c.average_jobs_reachable_share,
                "jobs_density_per_capita": c.jobs_density_per_capita,
            }
            for c in counties
        ]
    }
    system = (
        "You are a transit planner. Summarize this list of counties for an "
        "operations meeting as flowing analytical prose, not a metrics list. "
        "Describe the conditions and their implications for residents, and make "
        "each county distinct by referencing what sets it apart (health burden "
        "from CDC PLACES, job accessibility from LEHD/r5, gap concentration). "
        "Minimize raw numbers — cite a figure only when it sharpens a point. "
        "Avoid recommendations; this is a context note only. Keep it under 6 sentences."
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
                        {"role": "system", "content": system},
                        {"role": "user", "content": json.dumps(payload)},
                    ],
                },
            )
        if resp.status_code != 200:
            return None
        data = resp.json()
        body = (data["choices"][0]["message"]["content"] or "").strip()
        if not body:
            return None
        return ("County-level overview", body, "info")
    except Exception:
        logger.exception("AI1 LLM overview failed")
        return None
