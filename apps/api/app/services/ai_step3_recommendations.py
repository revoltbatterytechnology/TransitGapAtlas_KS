"""Stage 3 — specific, network-tied interventions for the worst counties.

Step 3 ALWAYS produces recommendations — "no failures != no problems". Two
modes, deterministic-first:

* **Case A — explicit spatial failures exist** (unreachable destinations): write
  a route-grounded recommendation per failure (add-stop / extend / new-route
  based on the nearest existing route).
* **Case B — systemic signals** (every worst county with no failure of its own):
  write a recommendation triggered by inequality signals — low connectivity,
  low frequency, high poverty, high mobility need, high gap count, or simply
  being a top-ranked priority county. These are tied to the county's real
  metrics and (when available) an existing route.

Because every worst county is itself a "top priority" trigger, the deterministic
floor guarantees a non-empty result whenever counties exist.

The LLM then adds location-specific interventions, accepted only when their ids
(fips / route_id / destination_id) exist in the input. A county-level (fips-only)
systemic recommendation is allowed; a route_id / destination_id that is *present
but unknown* is rejected.
Envelope: ``{results:[{fips, route_id?|destination_id?, intervention,
population_served}], confidence_score}``.
"""

from __future__ import annotations

import logging
import uuid
from typing import Any

from sqlalchemy.orm import Session

from app.db import models
from app.services.llm_client import complete_json

logger = logging.getLogger(__name__)

_MODULE = "step3"

# Systemic-signal thresholds (documented, deterministic — not LLM-derived).
_HIGH_POVERTY = 0.18          # pct_below_poverty (0-1)
_HIGH_MOBILITY_NEED = 0.5     # mobility-need index (0-1)
_LOW_CONNECTIVITY = 40.0      # 0-100
_LOW_FREQUENCY = 40.0         # 0-100
_HIGH_GAP_COUNT = 3           # gap tracts

_SYSTEM = (
    "You are a transit operations planner. Propose SPECIFIC, location-tied "
    "interventions for the worst counties. Two cases: (A) when a county has "
    "unreachable destinations, anchor the intervention on the nearest existing "
    "route to reach that destination; (B) when a county has NO failures but "
    "shows systemic inequality (low connectivity/frequency, high poverty, high "
    "mobility need, high gap count), propose a concrete service change tied to "
    "the county's metrics and an existing route when one is provided. Each "
    "result must be {\"fips\", optional \"route_id\" or \"destination_id\", "
    "\"intervention\", \"population_served\"}. GOOD: 'Add weekend service on "
    "Route 7 serving 4,200 residents'; 'Launch a microtransit zone in county "
    "20055 for 3,100 residents at 22% poverty'. BAD: 'Improve transit access'. "
    "Reference only provided ids; never invent routes, stops, or destinations. "
    "Every worst county should receive at least one recommendation."
)


def _suggest_action(distance_m: float | None) -> str:
    if distance_m is None:
        return "new_route_or_dial_a_ride"
    if distance_m < 800:
        return "add_stop_near_destination"
    if distance_m < 1500:
        return "extend_existing_route"
    return "new_route_or_dial_a_ride"


def _triggers(county: dict[str, Any]) -> list[tuple[str, str]]:
    """Systemic-inequality signals that fired for a county.

    The ``top_worst_ranking`` trigger always fires (these are the worst-N
    counties), so the list is never empty — that is what guarantees a
    recommendation even with full coverage and no failures.
    """
    out: list[tuple[str, str]] = []
    poverty = county.get("poverty_rate")
    mobility = county.get("mobility_need_score")
    conn = county.get("connectivity_score")
    freq = county.get("frequency_score")
    gaps = county.get("gap_count") or 0
    if poverty is not None and poverty >= _HIGH_POVERTY:
        out.append(("high_poverty", f"poverty {poverty * 100:.0f}%"))
    if mobility is not None and mobility >= _HIGH_MOBILITY_NEED:
        out.append(("high_mobility_need", f"mobility need {mobility:.2f}"))
    if conn is not None and conn <= _LOW_CONNECTIVITY:
        out.append(("low_connectivity", f"connectivity {conn:.0f}"))
    if freq is not None and freq <= _LOW_FREQUENCY:
        out.append(("low_frequency", f"frequency {freq:.0f}"))
    if gaps >= _HIGH_GAP_COUNT:
        out.append(("high_gap_count", f"{gaps} gap tracts"))
    out.append(("top_worst_ranking", f"priority rank {county.get('rank')}"))
    return out


def _systemic_action(trigger_codes: set[str], has_route: bool) -> str:
    if "low_frequency" in trigger_codes and has_route:
        return "increase_service_frequency"
    if "low_connectivity" in trigger_codes:
        return "improve_network_connectivity"
    if "high_poverty" in trigger_codes or "high_mobility_need" in trigger_codes:
        return "targeted_demand_responsive_service"
    if "high_gap_count" in trigger_codes:
        return "expand_coverage"
    return "service_quality_review"


def run(
    db: Session,
    *,
    llm_insight_run_id: uuid.UUID,
    step3_input: dict[str, Any],
    model_label: str | None = None,
    run_log: Any = None,
) -> tuple[list[models.Insight], dict[str, Any]]:
    counties = step3_input.get("worst_counties", [])
    failures = step3_input.get("unreachable_destinations", [])

    # Allowed-id sets used to validate LLM output.
    allowed_fips = {c["fips"] for c in counties}
    allowed_routes: set[str] = set()
    routes_by_fips: dict[str, list[dict[str, Any]]] = {}
    for c in counties:
        routes = c.get("existing_routes", [])
        routes_by_fips[c["fips"]] = routes
        for r in routes:
            if r.get("route_id"):
                allowed_routes.add(str(r["route_id"]))
    allowed_dest: set[str] = set()
    for f in failures:
        if f.get("nearest_route_id"):
            allowed_routes.add(str(f["nearest_route_id"]))
        if f.get("destination_id"):
            allowed_dest.add(str(f["destination_id"]))

    inserted: list[models.Insight] = []
    covered_fips: set[str] = set()

    # Case A — failure-grounded deterministic recommendations.
    for f in failures:
        action = _suggest_action(f.get("nearest_route_distance_m"))
        covered_fips.add(f["fips"])
        inserted.append(
            models.Insight(
                llm_insight_run_id=llm_insight_run_id,
                title=f"Intervention — {action} (county {f['fips']})",
                body=_failure_body(f, action),
                severity="error" if f.get("severity_rank", 1) >= 3 else "warn",
                citations={
                    "kind": "route_recommendation",
                    "module": _MODULE,
                    "basis": "destination_failure",
                    "fips": f["fips"],
                    "county_fips": f["fips"],
                    "destination_id": f.get("destination_id"),
                    "destination_name": f.get("destination_name"),
                    "destination_type": f.get("destination_type"),
                    "nearest_route_id": f.get("nearest_route_id"),
                    "nearest_route_distance_m": f.get("nearest_route_distance_m"),
                    "action": action,
                    "population_at_risk": f.get("affected_population"),
                },
            )
        )

    # Case B / coverage guarantee — systemic recommendation for every worst
    # county not already covered by a failure-based recommendation.
    systemic_count = 0
    for c in counties:
        if c["fips"] in covered_fips:
            continue
        triggers = _triggers(c)
        codes = {code for code, _ in triggers}
        routes = routes_by_fips.get(c["fips"], [])
        action = _systemic_action(codes, bool(routes))
        anchor = routes[0] if routes else None
        inserted.append(
            models.Insight(
                llm_insight_run_id=llm_insight_run_id,
                title=f"Systemic intervention — {action} (county {c['fips']})",
                body=_systemic_body(c, action, triggers, anchor),
                severity=_systemic_severity(c, codes),
                citations={
                    "kind": "systemic_recommendation",
                    "module": _MODULE,
                    "basis": "systemic_signals",
                    "fips": c["fips"],
                    "county_fips": c["fips"],
                    "triggers": [code for code, _ in triggers],
                    "action": action,
                    "anchor_route_id": anchor.get("route_id") if anchor else None,
                    "population": c.get("population"),
                    "population_at_risk": c.get("population_at_risk"),
                    "metrics": {
                        "composite_score": c.get("composite_score"),
                        "connectivity_score": c.get("connectivity_score"),
                        "frequency_score": c.get("frequency_score"),
                        "poverty_rate": c.get("poverty_rate"),
                        "mobility_need_score": c.get("mobility_need_score"),
                        "gap_count": c.get("gap_count"),
                    },
                },
            )
        )
        systemic_count += 1

    mode = "failures" if failures else ("systemic" if counties else "empty")
    if run_log:
        run_log.info(
            "step3_mode",
            f"deterministic recommendations built ({mode})",
            {
                "failures": len(failures),
                "systemic": systemic_count,
                "deterministic_rows": len(inserted),
            },
        )

    # LLM-proposed specific interventions (id-validated, additive).
    confidence: float | None = None
    accepted = 0
    rejected = 0
    if run_log:
        run_log.info(
            "step3_llm_start",
            "calling LLM for specific interventions",
            {
                "worst_counties": len(counties),
                "unreachable_destinations": len(failures),
                "mode": mode,
                "model": model_label,
            },
        )
    envelope = complete_json(
        system=_SYSTEM,
        payload={"worst_counties": counties, "unreachable_destinations": failures},
        model=model_label,
        stage=_MODULE,
        run_id=llm_insight_run_id,
    )
    if run_log:
        if envelope is None:
            run_log.info(
                "step3_llm_skip",
                "LLM unavailable or response rejected; using deterministic rows",
            )
        else:
            run_log.info(
                "step3_llm_done",
                "LLM interventions received",
                {
                    "results": len(envelope["results"]),
                    "confidence_score": envelope["confidence_score"],
                },
            )
    if envelope is not None:
        confidence = envelope["confidence_score"]
        for res in envelope["results"]:
            fips = res.get("fips")
            route_id = res.get("route_id")
            dest_id = res.get("destination_id")
            intervention = (res.get("intervention") or "").strip()
            # fips + non-empty text required; if a route/destination id is
            # supplied it must be a known one (reject hallucinated references).
            id_ok = (
                fips in allowed_fips
                and bool(intervention)
                and (route_id is None or str(route_id) in allowed_routes)
                and (dest_id is None or str(dest_id) in allowed_dest)
            )
            if not id_ok:
                rejected += 1
                continue
            accepted += 1
            inserted.append(
                models.Insight(
                    llm_insight_run_id=llm_insight_run_id,
                    title=f"Proposed intervention — county {fips}",
                    body=intervention,
                    severity="info",
                    citations={
                        "kind": "route_recommendation_llm",
                        "module": _MODULE,
                        "fips": fips,
                        "county_fips": fips,
                        "route_id": route_id,
                        "destination_id": dest_id,
                        "population_served": res.get("population_served"),
                        "confidence_score": confidence,
                    },
                )
            )

    for ins in inserted:
        db.add(ins)

    return inserted, {
        "insight_count": len(inserted),
        "mode": mode,
        "failure_recommendations": len(failures),
        "systemic_recommendations": systemic_count,
        "confidence_score": confidence,
        "llm_accepted": accepted,
        "llm_rejected": rejected,
        "model": model_label,
    }


def _failure_body(failure: dict[str, Any], action: str) -> str:
    name = failure.get("destination_name") or "(unnamed)"
    lines = [
        f"County {failure['fips']} cannot reach {failure.get('destination_type')} "
        f"\"{name}\" within the transit corridor.",
        f"Population at risk in county: {failure.get('affected_population', 0):,}.",
    ]
    route = failure.get("nearest_route_id")
    dist = failure.get("nearest_route_distance_m")
    if route:
        lines.append(
            f"Nearest existing route: {route} at {dist} m → suggested action: {action}."
        )
    else:
        lines.append(f"No nearby route → suggested action: {action}.")
    if failure.get("lat") is not None and failure.get("lon") is not None:
        lines.append(f"Destination location: ({failure['lat']}, {failure['lon']}).")
    return "\n".join(lines)


def _systemic_body(
    county: dict[str, Any],
    action: str,
    triggers: list[tuple[str, str]],
    anchor: dict[str, Any] | None,
) -> str:
    name = county.get("county_name") or county["fips"]
    signal_text = "; ".join(label for _, label in triggers)
    lines = [
        f"County {name} ({county['fips']}) is a top-ranked priority county "
        f"(rank {county.get('rank')}, composite {county.get('composite_score')}).",
        "Coverage may exist, but systemic accessibility signals remain: "
        f"{signal_text}.",
        f"Population {county.get('population', 0):,}; "
        f"{county.get('population_at_risk', 0):,} residents at risk across "
        f"{county.get('gap_count', 0)} gap tracts.",
    ]
    if anchor and anchor.get("route_id"):
        route_label = anchor.get("short_name") or anchor.get("route_id")
        lines.append(
            f"Suggested action: {action} (anchor on existing Route {route_label})."
        )
    else:
        lines.append(f"Suggested action: {action}.")
    return "\n".join(lines)


def _systemic_severity(county: dict[str, Any], trigger_codes: set[str]) -> str:
    rank = county.get("severity_rank")
    if isinstance(rank, (int, float)):
        if rank >= 3:
            return "error"
        if rank >= 2:
            return "warn"
    # Fall back to signal density when no county severity is available.
    hard = trigger_codes - {"top_worst_ranking"}
    if len(hard) >= 3:
        return "error"
    if hard:
        return "warn"
    return "info"
