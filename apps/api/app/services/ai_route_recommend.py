"""AI3 — Route recommendations grounded in gap geometry + metrics."""

from __future__ import annotations

import json
import logging
import uuid
from dataclasses import dataclass
from typing import Any

import httpx
from sqlalchemy import text
from sqlalchemy.orm import Session

from app.config import get_settings
from app.db import models

logger = logging.getLogger(__name__)


@dataclass
class RouteRecommendation:
    candidate_id: str
    geoid: str
    county_fips: str | None
    population: int
    score: float | None
    nearest_stop_m: float | None
    nearest_stop_km: float | None
    nearest_stop_id: str | None
    nearest_route_id: str | None
    severity: str
    action: str
    rationale: str


def _candidates_from_gaps(
    db: Session,
    *,
    analysis_run_id: uuid.UUID,
    feed_import_id: uuid.UUID | None,
    limit: int,
) -> list[RouteRecommendation]:
    feed_filter = (
        "AND r.feed_import_id = :feed_import_id" if feed_import_id is not None else ""
    )
    params: dict[str, Any] = {"run_id": analysis_run_id, "limit": limit}
    if feed_import_id is not None:
        params["feed_import_id"] = feed_import_id

    rows = db.execute(
        text(
            f"""
            WITH gaps AS (
                SELECT id, severity, score, population_uncovered,
                       metrics->>'geoid' AS geoid,
                       metrics->>'county_fips' AS county_fips,
                       (metrics->>'nearest_stop_m')::float AS nearest_stop_m,
                       (metrics->>'nearest_stop_km')::float AS nearest_stop_km,
                       metrics->>'nearest_stop_id' AS nearest_stop_id,
                       ST_Centroid(geom) AS centroid
                  FROM gap_findings
                 WHERE analysis_run_id = :run_id
                   AND severity != 'covered'
                 ORDER BY score DESC NULLS LAST, population_uncovered DESC NULLS LAST
                 LIMIT :limit
            ),
            nearest_routes AS (
                SELECT g.id AS gap_id,
                       (
                         SELECT r.route_id
                           FROM routes r
                           JOIN shapes s ON s.feed_import_id = r.feed_import_id
                                        AND s.feed_id = r.feed_id
                          WHERE s.geom IS NOT NULL
                            {feed_filter}
                          ORDER BY s.geom <-> g.centroid
                          LIMIT 1
                       ) AS nearest_route_id
                  FROM gaps g
            )
            SELECT g.id, g.severity, g.score, g.population_uncovered, g.geoid,
                   g.county_fips, g.nearest_stop_m, g.nearest_stop_km, g.nearest_stop_id,
                   nr.nearest_route_id
              FROM gaps g
              LEFT JOIN nearest_routes nr ON nr.gap_id = g.id
            """
        ),
        params,
    ).all()

    candidates: list[RouteRecommendation] = []
    for r in rows:
        candidate_id = f"rec-{r.geoid or r.id}"
        action = _suggest_action(
            nearest_stop_m=r.nearest_stop_m,
            nearest_stop_km=r.nearest_stop_km,
        )
        rationale = _build_rationale(
            geoid=r.geoid,
            population=r.population_uncovered or 0,
            nearest_stop_m=r.nearest_stop_m,
            nearest_stop_km=r.nearest_stop_km,
            nearest_route_id=r.nearest_route_id,
            nearest_stop_id=r.nearest_stop_id,
        )
        candidates.append(
            RouteRecommendation(
                candidate_id=candidate_id,
                geoid=r.geoid or "",
                county_fips=r.county_fips,
                population=int(r.population_uncovered or 0),
                score=float(r.score) if r.score is not None else None,
                nearest_stop_m=(
                    float(r.nearest_stop_m) if r.nearest_stop_m is not None else None
                ),
                nearest_stop_km=(
                    float(r.nearest_stop_km) if r.nearest_stop_km is not None else None
                ),
                nearest_stop_id=r.nearest_stop_id,
                nearest_route_id=r.nearest_route_id,
                severity=r.severity or "medium",
                action=action,
                rationale=rationale,
            )
        )
    return candidates


def _suggest_action(
    *, nearest_stop_m: float | None, nearest_stop_km: float | None
) -> str:
    dist_m = nearest_stop_m
    if dist_m is None and nearest_stop_km is not None:
        dist_m = nearest_stop_km * 1000.0
    if dist_m is not None and dist_m < 800:
        return "add_stop_near_gap_centroid"
    if dist_m is not None and dist_m < 1500:
        return "extend_existing_route"
    return "new_route_or_dial_a_ride"


def _build_rationale(
    *,
    geoid: str | None,
    population: int,
    nearest_stop_m: float | None,
    nearest_stop_km: float | None,
    nearest_route_id: str | None,
    nearest_stop_id: str | None,
) -> str:
    parts = [
        f"Tract {geoid or 'unknown'} has ~{population:,} uncovered residents."
    ]
    if nearest_stop_m is not None:
        parts.append(
            f"Distance to nearest stop: {nearest_stop_m:.0f} m ({nearest_stop_m / 1000.0:.2f} km)."
        )
    elif nearest_stop_km is not None:
        parts.append(
            f"Distance to nearest stop: {nearest_stop_km:.2f} km."
        )
    if nearest_route_id is not None:
        parts.append(f"Closest route in scope: {nearest_route_id}.")
    if nearest_stop_id is not None:
        parts.append(f"Nearest stop id: {nearest_stop_id}.")
    return " ".join(parts)


def run_route_recommendations(
    db: Session,
    *,
    llm_insight_run_id: uuid.UUID,
    analysis_run_id: uuid.UUID | None,
    feed_import_id: uuid.UUID | None,
    top_n: int = 10,
    model_label: str | None = None,
) -> list[models.Insight]:
    if analysis_run_id is None:
        return []
    candidates = _candidates_from_gaps(
        db,
        analysis_run_id=analysis_run_id,
        feed_import_id=feed_import_id,
        limit=top_n,
    )
    inserted: list[models.Insight] = []
    for cand in candidates:
        insight = models.Insight(
            llm_insight_run_id=llm_insight_run_id,
            title=f"Route recommendation — {cand.action}",
            body=cand.rationale,
            severity="info" if cand.action != "new_route_or_dial_a_ride" else "warn",
            citations={
                "kind": "route_recommendation",
                "module": "ai3",
                "candidate_id": cand.candidate_id,
                "geoid": cand.geoid,
                "county_fips": cand.county_fips,
                "population": cand.population,
                "score": cand.score,
                "nearest_stop_m": cand.nearest_stop_m,
                "nearest_stop_km": cand.nearest_stop_km,
                "nearest_stop_id": cand.nearest_stop_id,
                "nearest_route_id": cand.nearest_route_id,
                "action": cand.action,
                "analysis_run_id": str(analysis_run_id),
            },
        )
        db.add(insight)
        inserted.append(insight)

    llm_row = _maybe_llm_overview(candidates, model_label)
    if llm_row is not None:
        title, body, severity = llm_row
        ranked_overview = models.Insight(
            llm_insight_run_id=llm_insight_run_id,
            title=title,
            body=body,
            severity=severity,
            citations={
                "kind": "route_recommendation_overview",
                "module": "ai3",
                "candidate_ids": [c.candidate_id for c in candidates],
                "analysis_run_id": str(analysis_run_id),
            },
        )
        db.add(ranked_overview)
        inserted.append(ranked_overview)
    return inserted


def _maybe_llm_overview(
    candidates: list[RouteRecommendation], model_label: str | None
) -> tuple[str, str, str] | None:
    if not candidates:
        return None
    settings = get_settings()
    if not settings.openai_api_key:
        return None
    payload = {
        "candidates": [
            {
                "candidate_id": c.candidate_id,
                "geoid": c.geoid,
                "population": c.population,
                "nearest_stop_m": c.nearest_stop_m,
                "nearest_stop_km": c.nearest_stop_km,
                "nearest_route_id": c.nearest_route_id,
                "action": c.action,
            }
            for c in candidates
        ]
    }
    system = (
        "You are a transit planner. Rank the supplied candidates from highest to "
        "lowest priority. You may ONLY refer to candidates by their candidate_id. "
        "Do not invent new locations. Cite the specific metrics (population, "
        "nearest stop distance, route_id) that justify each ranking. "
        "Keep it under 8 sentences."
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
                    "temperature": 0.1,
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
        return ("Ranked route recommendations", body, "info")
    except Exception:
        logger.exception("AI3 LLM overview failed")
        return None
