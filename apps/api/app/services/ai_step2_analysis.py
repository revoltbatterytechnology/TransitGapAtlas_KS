"""Stage 2 — root-cause, spatial, equity, and infrastructure-failure analysis.

Deterministic-first: writes one explanation row per pre-computed risk cluster,
plus summary rows for neighbor regions, equity disparities, and destination
failures. The LLM *diagnoses* the pre-built clusters/regions — it does not build
them. Envelope: ``{results:[{cluster_id|fips, root_cause, spillover_explanation,
equity_implication}], confidence_score}``.
"""

from __future__ import annotations

import logging
import uuid
from typing import Any

from sqlalchemy.orm import Session

from app.db import models
from app.services.llm_client import complete_json

logger = logging.getLogger(__name__)

_MODULE = "step2"

_SYSTEM = (
    "You are a transit-equity analyst. You are given pre-computed risk "
    "clusters, contiguous failure regions, equity quintiles, and destination "
    "failures. For each cluster or region, return an object with "
    "{\"cluster_id\" (or \"fips\"), \"root_cause\", \"spillover_explanation\", "
    "\"equity_implication\"}. Explain WHY each grouping matters and the regional "
    "spillover; do not redefine membership, reorder, or compute new numbers."
)

_COUNTY_BATCH_SIZE = 15

_COUNTY_SYSTEM = (
    "You are a transit-equity analyst writing a per-county diagnosis. For each "
    "county in the batch you are given its service metrics, its affected "
    "populations (elderly, low-income, veteran, and disabled residents), every "
    "pre-computed risk cluster it belongs to, any contiguous underserved region "
    "it is part of, and its unreachable critical destinations. Return "
    "{\"results\": [{\"fips\", \"root_cause\", \"spillover_explanation\", "
    "\"equity_implication\"}], \"confidence_score\"}. Diagnose WHY this specific "
    "county is at risk across all of its clusters, the regional spillover, and "
    "the equity implication for its vulnerable populations. Do not redefine "
    "cluster membership, reorder, invent counties, or compute new numbers."
)


def _chunk(seq: list[dict[str, Any]], size: int) -> list[list[dict[str, Any]]]:
    if size <= 0:
        return [list(seq)] if seq else []
    return [seq[i : i + size] for i in range(0, len(seq), size)]


def _diagnose_counties(
    *,
    llm_insight_run_id: uuid.UUID,
    step2_input: dict[str, Any],
    model_label: str | None,
    run_log: Any = None,
) -> tuple[dict[str, dict[str, Any]], float | None]:
    """Per-county LLM diagnosis, batched 15 counties/call.

    Each county that belongs to at least one risk cluster gets a payload bundling
    its metrics, populations, clusters, region, and destination failures; the LLM
    returns one {root_cause, spillover_explanation, equity_implication} per county
    covering all of its clusters. Keyed by normalized FIPS.
    """
    rankings = step2_input.get("county_rankings") or {}
    all_items: list[dict[str, Any]] = rankings.get("all_items") or rankings.get("items") or []
    if not all_items:
        return {}, None

    risk_clusters = step2_input.get("risk_clusters", {}).get("items", [])
    regions = step2_input.get("neighbor_clusters", {}).get("items", [])
    dest_items = step2_input.get("destination_failures", {}).get("items", [])

    clusters_by_fips: dict[str, list[dict[str, Any]]] = {}
    for cluster in risk_clusters:
        for member in cluster.get("member_fips") or []:
            clusters_by_fips.setdefault(_normalize_fips(member), []).append({
                "cluster_id": cluster["cluster_id"],
                "label": cluster["label"],
                "criteria": cluster["criteria"],
                "affected_population": cluster.get("affected_population"),
            })
    regions_by_fips: dict[str, list[dict[str, Any]]] = {}
    for region in regions:
        members = region.get("member_fips") or []
        if len(members) < 2:
            continue
        for member in members:
            regions_by_fips.setdefault(_normalize_fips(member), []).append({
                "member_fips": members,
                "affected_population": region.get("affected_population"),
            })
    dests_by_fips: dict[str, list[dict[str, Any]]] = {}
    for dest in dest_items:
        key = _normalize_fips(dest.get("fips"))
        if key:
            dests_by_fips.setdefault(key, []).append({
                "destination_type": dest.get("destination_type"),
                "destination_name": dest.get("destination_name"),
            })

    payloads: list[dict[str, Any]] = []
    for record in all_items:
        fips = _normalize_fips(record.get("fips"))
        if not fips:
            continue
        county_clusters = clusters_by_fips.get(fips) or []
        if not county_clusters:
            continue
        payloads.append({
            "fips": fips,
            "county_name": record.get("county_name"),
            "metrics": {
                "composite_score": record.get("composite_score"),
                "connectivity_score": record.get("connectivity_score"),
                "accessibility_score": (
                    record.get("transit_connectivity_score")
                    if record.get("transit_connectivity_score") is not None
                    else record.get("accessibility_score")
                ),
                "frequency_score": record.get("frequency_score"),
                "need_score": record.get("need_score"),
                "equity_score": record.get("equity_score"),
                "population_at_risk": record.get("population_at_risk"),
                "gap_count": record.get("gap_count"),
            },
            "populations": record.get("populations"),
            "clusters": county_clusters,
            "regions": regions_by_fips.get(fips) or [],
            "destinations": dests_by_fips.get(fips) or [],
        })

    if not payloads:
        return {}, None

    valid_fips = {p["fips"] for p in payloads}
    batches = _chunk(payloads, _COUNTY_BATCH_SIZE)
    diagnosis: dict[str, dict[str, Any]] = {}
    confidences: list[float] = []
    if run_log:
        run_log.info(
            "step2_county_llm_start",
            "calling LLM for per-county diagnosis in batches",
            {"counties": len(payloads), "batches": len(batches), "model": model_label},
        )
    for batch_index, batch in enumerate(batches, start=1):
        envelope = complete_json(
            system=_COUNTY_SYSTEM,
            payload={
                "batch_index": batch_index,
                "batch_count": len(batches),
                "counties": batch,
            },
            model=model_label,
            stage=_MODULE,
            run_id=llm_insight_run_id,
        )
        if envelope is None:
            continue
        if envelope.get("confidence_score") is not None:
            confidences.append(float(envelope["confidence_score"]))
        for res in envelope.get("results", []):
            key = _normalize_fips(res.get("fips"))
            if key in valid_fips:
                diagnosis[key] = res
    confidence = round(sum(confidences) / len(confidences), 2) if confidences else None
    if run_log:
        run_log.info(
            "step2_county_llm_done",
            "per-county diagnosis received",
            {"diagnosed_counties": len(diagnosis), "confidence_score": confidence},
        )
    return diagnosis, confidence


def run(
    db: Session,
    *,
    llm_insight_run_id: uuid.UUID,
    step2_input: dict[str, Any],
    model_label: str | None = None,
    run_log: Any = None,
) -> tuple[list[models.Insight], dict[str, Any]]:
    risk_clusters = step2_input.get("risk_clusters", {}).get("items", [])
    neighbor = step2_input.get("neighbor_clusters", {})
    equity = step2_input.get("equity_quintiles", {})
    destinations = step2_input.get("destination_failures", {})
    anomalies = step2_input.get("anomaly_summary", {})

    inserted: list[models.Insight] = []

    diagnosis: dict[str, dict[str, Any]] = {}
    confidence: float | None = None
    if run_log:
        run_log.info(
            "step2_llm_start",
            "calling LLM for cluster / region diagnosis",
            {
                "risk_clusters": len(risk_clusters),
                "regions": len(neighbor.get("items", [])),
                "destination_failures": len(destinations.get("items", [])),
                "model": model_label,
            },
        )
    envelope = complete_json(
        system=_SYSTEM,
        payload={
            "risk_clusters": risk_clusters,
            "neighbor_clusters": neighbor,
            "equity_quintiles": equity,
            "destination_failures": destinations,
            "anomaly_summary": anomalies,
        },
        model=model_label,
        stage=_MODULE,
        run_id=llm_insight_run_id,
    )
    if run_log:
        if envelope is None:
            run_log.info(
                "step2_llm_skip",
                "LLM unavailable or response rejected; using deterministic rows",
            )
        else:
            run_log.info(
                "step2_llm_done",
                "LLM diagnosis received",
                {
                    "results": len(envelope["results"]),
                    "confidence_score": envelope["confidence_score"],
                },
            )
    valid_keys = {c["cluster_id"] for c in risk_clusters}
    if envelope is not None:
        confidence = envelope["confidence_score"]
        for res in envelope["results"]:
            key = res.get("cluster_id") or res.get("fips")
            if key in valid_keys:
                diagnosis[key] = res

    for cluster in risk_clusters:
        diag = diagnosis.get(cluster["cluster_id"])
        citations = {
            "kind": "risk_cluster",
            "module": _MODULE,
            "cluster_id": cluster["cluster_id"],
            "member_fips": cluster["member_fips"],
            "criteria": cluster["criteria"],
            "affected_population": cluster["affected_population"],
        }
        if diag is not None and confidence is not None:
            citations["confidence_score"] = confidence
        inserted.append(
            models.Insight(
                llm_insight_run_id=llm_insight_run_id,
                title=f"Risk cluster — {cluster['label']}",
                body=_cluster_body(cluster, diag),
                severity=cluster.get("severity", "warn"),
                citations=citations,
            )
        )

    regions = neighbor.get("items", [])
    if regions:
        inserted.append(
            models.Insight(
                llm_insight_run_id=llm_insight_run_id,
                title="Contiguous underserved regions",
                body=_regions_body(regions),
                severity="warn",
                citations={
                    "kind": "neighbor_clusters",
                    "module": _MODULE,
                    "regions": [
                        {"member_fips": r["member_fips"], "affected_population": r["affected_population"]}
                        for r in regions
                    ],
                    "edge_count": neighbor.get("edge_count"),
                },
            )
        )

    quintiles = equity.get("quintiles", [])
    if quintiles:
        inserted.append(
            models.Insight(
                llm_insight_run_id=llm_insight_run_id,
                title="Statewide equity distribution (Q1–Q5)",
                body=_equity_body(equity),
                severity="info",
                citations={
                    "kind": "equity_quintiles",
                    "module": _MODULE,
                    "disparities": equity.get("disparities"),
                    "equity_gap_findings": equity.get("equity_gap_findings", {}).get("items", []),
                },
            )
        )

    dest_items = destinations.get("items", [])
    if dest_items:
        inserted.append(
            models.Insight(
                llm_insight_run_id=llm_insight_run_id,
                title="Critical destination access failures",
                body=_destinations_body(destinations),
                severity="error" if any(d["severity_rank"] >= 3 for d in dest_items) else "warn",
                citations={
                    "kind": "destination_failures",
                    "module": _MODULE,
                    "failures": dest_items,
                    "aggregate": destinations.get("aggregate"),
                },
            )
        )

    county_diagnosis, county_confidence = _diagnose_counties(
        llm_insight_run_id=llm_insight_run_id,
        step2_input=step2_input,
        model_label=model_label,
        run_log=run_log,
    )

    county_rows = _append_county_block_insights(
        inserted,
        step2_input=step2_input,
        county_diagnosis=county_diagnosis,
        confidence=county_confidence,
        llm_insight_run_id=llm_insight_run_id,
    )

    for ins in inserted:
        db.add(ins)

    return inserted, {
        "insight_count": len(inserted),
        "county_block_rows": county_rows,
        "confidence_score": confidence,
        "diagnosed_clusters": len(diagnosis),
        "diagnosed_counties": len(county_diagnosis),
        "county_confidence_score": county_confidence,
        "model": model_label,
    }


def _normalize_fips(fips: str | None) -> str | None:
    if not fips:
        return None
    return str(fips).zfill(5)


_CLUSTER_DIAGNOSIS_TEMPLATES: dict[str, dict[str, str]] = {
    "severe_gap_concentration": {
        "root_cause": (
            "This cluster is characterized by a high number of service gaps or a "
            "large population at risk ({criteria}). The affected population is "
            "{affected:,}, indicating a significant transit service deficiency."
        ),
        "spillover_explanation": (
            "The large population affected by service gaps can lead to increased "
            "congestion on alternative routes and modes of transport, potentially "
            "impacting neighboring regions not directly within the cluster."
        ),
        "equity_implication": (
            "The elevated severity and large population at risk highlight "
            "significant equity concerns, as these areas may have limited access to "
            "essential services, disproportionately affecting vulnerable "
            "populations."
        ),
    },
    "high_pop_low_access": {
        "root_cause": (
            "This cluster includes areas with a high population (above the 75th "
            "percentile) but low accessibility (below the 25th percentile), "
            "affecting {affected:,} people. This indicates a mismatch between "
            "population density and transit service availability."
        ),
        "spillover_explanation": (
            "Limited accessibility in densely populated areas can lead to increased "
            "reliance on personal vehicles, exacerbating traffic congestion and "
            "environmental impacts in surrounding areas."
        ),
        "equity_implication": (
            "The disparity between population density and transit access suggests "
            "that residents in these areas may face barriers to employment, "
            "education, and healthcare, exacerbating social inequities."
        ),
    },
    "hospital_inaccessible": {
        "root_cause": (
            "This cluster is defined by counties with unreachable hospitals or "
            "emergency facilities, with a population at risk of {affected:,}."
        ),
        "spillover_explanation": (
            "Inaccessibility to critical healthcare facilities can lead to "
            "increased pressure on emergency services in neighboring regions, as "
            "residents may seek alternatives outside their immediate area."
        ),
        "equity_implication": (
            "The inability to access healthcare facilities poses severe risks to "
            "public health and safety, particularly for low-income and vulnerable "
            "populations who may lack alternative transportation options."
        ),
    },
    "no_transit_service": {
        "root_cause": (
            "This cluster covers areas with no active fixed-route transit service "
            "(operational connectivity of 0), leaving {affected:,} residents without "
            "a transit option ({criteria})."
        ),
        "spillover_explanation": (
            "With no local service, residents depend on cars or on transit in "
            "adjacent counties, shifting demand and travel burden onto neighboring "
            "areas."
        ),
        "equity_implication": (
            "Households without a car — disproportionately low-income, elderly, "
            "disabled, or veteran residents — are effectively stranded, a severe "
            "equity and access gap."
        ),
    },
    "zero_connectivity_high_need": {
        "root_cause": (
            "This cluster combines near-zero transit connectivity with above-median "
            "need ({criteria}), affecting {affected:,} people who need transit most "
            "but have the least of it."
        ),
        "spillover_explanation": (
            "High-need residents with no usable service travel farther or rely on "
            "neighboring systems, concentrating demand on adjacent areas."
        ),
        "equity_implication": (
            "Need and service move in opposite directions here, so the residents who "
            "most depend on transit receive almost none — a critical equity failure."
        ),
    },
    "high_need_poor_service": {
        "root_cause": (
            "This cluster is characterized by high need (above the 75th percentile) "
            "and poor service connectivity (below the 25th percentile), affecting "
            "{affected:,} people. This indicates a critical gap between service "
            "demand and availability."
        ),
        "spillover_explanation": (
            "Poor service in high-need areas can lead to increased demand on "
            "neighboring regions' transit systems, as residents may travel further "
            "to access necessary services."
        ),
        "equity_implication": (
            "The combination of high need and poor service exacerbates existing "
            "inequities, limiting opportunities for economic mobility and access to "
            "essential services for affected populations."
        ),
    },
}


def _deterministic_cluster_diagnosis(cluster: dict[str, Any]) -> dict[str, Any] | None:
    """Rule-based {root_cause, spillover_explanation, equity_implication} for a
    statewide cluster, generated without the LLM."""
    template = _CLUSTER_DIAGNOSIS_TEMPLATES.get(cluster.get("cluster_id"))
    if template is None:
        return None
    ctx = {
        "criteria": cluster.get("criteria", ""),
        "affected": int(cluster.get("affected_population") or 0),
        "member_count": int(cluster.get("member_count") or 0),
    }
    return {key: text.format(**ctx) for key, text in template.items()}


def _deterministic_county_cluster_diagnosis(
    cluster: dict[str, Any],
    record: dict[str, Any],
) -> dict[str, Any] | None:
    """County-tailored deterministic cluster diagnosis.

    Same narrative as :func:`_deterministic_cluster_diagnosis`, but the
    root-cause sentence is grounded in the specific county's own figures so the
    per-county analysis block reads as county-specific.
    """
    base = _deterministic_cluster_diagnosis(cluster)
    if base is None:
        return None
    name = record.get("county_name") or record.get("fips")
    county_at_risk = int(record.get("population_at_risk") or 0)
    lead = (
        f"{name} meets this cluster's criteria ({cluster.get('criteria', '')}), "
        f"with {county_at_risk:,} residents at risk locally."
    )
    return {**base, "root_cause": f"{lead} {base['root_cause']}"}


def _diag_prefix(diag: dict[str, Any] | None) -> str:
    """Render the three-part narrative (root cause / spillover / equity) as a
    block of prefixed lines, or '' when no diagnosis is available."""
    if not diag:
        return ""
    extra: list[str] = []
    if diag.get("root_cause"):
        extra.append(f"Root cause: {diag['root_cause']}")
    if diag.get("spillover_explanation"):
        extra.append(f"Spillover: {diag['spillover_explanation']}")
    if diag.get("equity_implication"):
        extra.append(f"Equity implication: {diag['equity_implication']}")
    return "\n".join(extra)


def _with_diag(diag: dict[str, Any] | None, lines: list[str]) -> str:
    """Prepend the narrative block to the deterministic metric lines."""
    prefix = _diag_prefix(diag)
    body = "\n".join(lines)
    return f"{prefix}\n\n{body}" if prefix else body


def _normal_range_diagnosis(record: dict[str, Any]) -> dict[str, Any]:
    """Deterministic narrative for a county that matches no risk cluster, so that
    EVERY county carries a risk narrative."""
    name = record.get("county_name") or record.get("fips")
    bits: list[str] = []
    if record.get("composite_score") is not None:
        bits.append(f"composite {record['composite_score']}")
    if record.get("need_score") is not None:
        bits.append(f"need {record['need_score']}")
    if record.get("connectivity_score") is not None:
        bits.append(f"connectivity {record['connectivity_score']}")
    metrics_txt = f" ({', '.join(bits)})" if bits else ""

    conn = record.get("connectivity_score")
    # A connectivity of 0 (no active GTFS) or near-0 is NOT "within normal range",
    # even if percentile-based clusters did not flag it — flag it explicitly.
    if conn is not None and conn <= 5:
        no_service = conn <= 0
        head = (
            f"{name} has no active transit service (connectivity 0)"
            if no_service
            else f"{name} has near-zero transit connectivity ({conn})"
        )
        return {
            "root_cause": (
                f"{head}{metrics_txt}. This is not within the normal statewide "
                "range: residents have little or no fixed-route transit access."
            ),
            "spillover_explanation": (
                f"Residents of {name} must rely on cars or services in adjacent "
                "counties, shifting demand and travel burden onto neighboring areas."
            ),
            "equity_implication": (
                "Households without a car — disproportionately low-income, elderly, "
                "disabled, or veteran residents — are effectively stranded, a severe "
                "equity gap."
            ),
        }
    return {
        "root_cause": (
            f"{name} does not meet any critical risk-cluster threshold{metrics_txt}; "
            "its service metrics fall within the normal statewide range."
        ),
        "spillover_explanation": (
            f"With no concentrated service deficiency, {name} is unlikely to "
            "propagate transit strain to neighboring counties."
        ),
        "equity_implication": (
            "No acute equity gap is flagged here, though routine monitoring should "
            "continue so emerging need is caught early."
        ),
    }


def _equity_diagnosis(
    equity: dict[str, Any],
    *,
    scope: str,
    name: str | None = None,
    gap: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Deterministic narrative for an equity (Q1–Q5) block.

    ``scope`` is ``"state"`` (quintiles over counties) or ``"county"`` (quintiles
    over the county's own tracts). ``gap`` is the optional high-need/poor-service
    flag for the county.
    """
    disp = equity.get("disparities") or {}
    stop_gap = disp.get("stop_distance_q5_minus_q1")
    conn_gap = disp.get("connectivity_q1_minus_q5")
    unit = "counties" if scope == "state" else "tracts"
    where = "across the state" if scope == "state" else f"within {name}"
    gap_txt = ""
    if stop_gap is not None:
        gap_txt = (
            f" The highest-need quintile sits {stop_gap} m further from the nearest "
            "stop than the lowest-need quintile"
        )
        if conn_gap is not None:
            gap_txt += f", with a connectivity gap of {conn_gap}"
        gap_txt += "."
    root = (
        f"Transit service is distributed unevenly across need quintiles {where} "
        f"(Q1 = lowest need, Q5 = highest), grouped over {unit}.{gap_txt}"
    )
    if scope == "county" and gap:
        root += (
            f" {name} is itself flagged for high need with poor connectivity "
            f"(need {gap.get('need_score')}, connectivity {gap.get('connectivity_score')})."
        )
    return {
        "root_cause": root,
        "spillover_explanation": (
            "Concentrating the weakest service in the highest-need areas pushes "
            "those residents toward longer trips or car dependence, shifting demand "
            "onto adjacent areas and modes."
        ),
        "equity_implication": (
            "Need and service quality move in opposite directions, so the residents "
            "who most depend on transit receive the least, deepening existing "
            "inequities."
        ),
    }


def _destinations_diagnosis(
    *,
    scope: str,
    total: int,
    by_type: dict[str, int] | None,
    name: str | None = None,
    tail_count: int = 0,
) -> dict[str, Any]:
    """Deterministic narrative for a destination-failures block."""
    by_type = by_type or {}
    type_txt = ""
    if by_type:
        top = sorted(by_type.items(), key=lambda kv: kv[1], reverse=True)
        type_txt = ", led by " + ", ".join(f"{t} ({c})" for t, c in top[:3])
    if scope == "state":
        root = (
            f"{total:,} critical destinations cannot be reached by transit{type_txt}."
        )
        if tail_count:
            root += f" {tail_count:,} further failures fall beyond the top-priority list."
    else:
        root = (
            f"{name} has {total:,} unreachable destination(s){type_txt}, "
            "leaving residents without a transit path to them."
        )
    return {
        "root_cause": root,
        "spillover_explanation": (
            "Unreachable hospitals and emergency facilities push trips onto services "
            "in neighboring counties, raising regional load and travel times."
        ),
        "equity_implication": (
            "Residents without a car — often low-income, elderly, disabled, or "
            "veteran — lose access to essential healthcare and services, a severe "
            "equity and safety risk."
        ),
    }


def _regions_diagnosis(
    regions: list[dict[str, Any]],
    *,
    scope: str,
    name: str | None = None,
) -> dict[str, Any]:
    """Deterministic narrative for a contiguous-underserved-regions block."""
    affected = int(sum(r.get("affected_population") or 0 for r in regions))
    if scope == "state":
        root = (
            f"{len(regions)} contiguous underserved region(s) span multiple adjacent "
            f"counties ({affected:,} residents at risk region-wide); gaps compound "
            "across shared boundaries rather than stopping at county lines."
        )
    else:
        root = (
            f"{name} sits within a contiguous underserved region; its service gaps "
            "are shared with directly adjacent counties rather than isolated."
        )
    return {
        "root_cause": root,
        "spillover_explanation": (
            "Adjacent underservice means residents cannot escape gaps by crossing a "
            "county line; demand and congestion spill across the whole region."
        ),
        "equity_implication": (
            "Multi-county underservice concentrates disadvantage regionally, limiting "
            "access to jobs, healthcare, and education across a wide area."
        ),
    }


def _county_citation(record: dict[str, Any]) -> dict[str, Any]:
    fips = _normalize_fips(record.get("fips"))
    state_fips = fips[:2] if fips and len(fips) >= 2 else None
    return {
        "scope_level": "county",
        "county_fips": fips,
        "fips": fips,
        "county_name": record.get("county_name") or fips,
        "state_fips": state_fips,
        "module": _MODULE,
    }


def _append_county_block_insights(
    inserted: list[models.Insight],
    *,
    step2_input: dict[str, Any],
    county_diagnosis: dict[str, dict[str, Any]],
    confidence: float | None,
    llm_insight_run_id: uuid.UUID,
) -> int:
    """One block-analysis row per county for narrative insights (geo-scoped UI)."""
    rankings = step2_input.get("county_rankings") or {}
    all_items: list[dict[str, Any]] = rankings.get("all_items") or rankings.get("items") or []
    if not all_items:
        return 0

    risk_clusters = step2_input.get("risk_clusters", {}).get("items", [])
    regions = step2_input.get("neighbor_clusters", {}).get("items", [])
    tract_by_county = step2_input.get("tract_analysis_by_county") or {}
    equity = step2_input.get("equity_quintiles", {})
    gap_by_fips = {
        _normalize_fips(g.get("fips")): g
        for g in equity.get("equity_gap_findings", {}).get("items", [])
        if g.get("fips")
    }
    destinations = step2_input.get("destination_failures", {})
    dest_summary_by_county = destinations.get("by_county") or {}
    dest_by_fips: dict[str, list[dict[str, Any]]] = {}
    for item in destinations.get("items", []):
        key = _normalize_fips(item.get("fips"))
        if key:
            dest_by_fips.setdefault(key, []).append(item)

    written = 0
    for record in all_items:
        fips = _normalize_fips(record.get("fips"))
        if not fips:
            continue
        base = _county_citation(record)

        diag = county_diagnosis.get(fips)
        matched_cluster = False
        for cluster in risk_clusters:
            members = {_normalize_fips(m) for m in cluster.get("member_fips") or []}
            if fips not in members:
                continue
            matched_cluster = True
            citations = {
                **base,
                "kind": "risk_cluster",
                "cluster_id": cluster["cluster_id"],
                "member_fips": cluster["member_fips"],
                "criteria": cluster["criteria"],
                "affected_population": cluster["affected_population"],
            }
            if diag is not None and confidence is not None:
                citations["confidence_score"] = confidence
            inserted.append(
                models.Insight(
                    llm_insight_run_id=llm_insight_run_id,
                    title=f"Risk cluster — {cluster['label']}",
                    body=_county_cluster_body(cluster, diag, record),
                    severity=cluster.get("severity", "warn"),
                    citations=citations,
                )
            )
            written += 1

        if not matched_cluster:
            conn = record.get("connectivity_score")
            low_conn = conn is not None and conn <= 5
            inserted.append(
                models.Insight(
                    llm_insight_run_id=llm_insight_run_id,
                    title=(
                        "Risk cluster — No active transit service"
                        if low_conn
                        else "Risk cluster — Within normal range"
                    ),
                    body=_county_normal_range_body(record),
                    severity="warn" if low_conn else "info",
                    citations={
                        **base,
                        "kind": "risk_cluster",
                        "cluster_id": (
                            "no_transit_service" if low_conn else "within_normal_range"
                        ),
                    },
                )
            )
            written += 1

        county_regions = [
            r for r in regions
            if fips in {_normalize_fips(m) for m in r.get("member_fips") or []}
            and len(r.get("member_fips") or []) >= 2
        ]
        if county_regions:
            inserted.append(
                models.Insight(
                    llm_insight_run_id=llm_insight_run_id,
                    title="Contiguous underserved regions",
                    body=_county_regions_body(county_regions, record),
                    severity="warn",
                    citations={
                        **base,
                        "kind": "neighbor_clusters",
                        "regions": [
                            {
                                "member_fips": r["member_fips"],
                                "affected_population": r["affected_population"],
                            }
                            for r in county_regions
                        ],
                    },
                )
            )
            written += 1

        county_equity = (tract_by_county.get(fips) or {}).get("equity_quintiles") or {}
        county_quintiles = county_equity.get("quintiles") or []
        if county_quintiles:
            gap = gap_by_fips.get(fips)
            inserted.append(
                models.Insight(
                    llm_insight_run_id=llm_insight_run_id,
                    title="Equity distribution (Q1–Q5)",
                    body=_county_equity_body(county_equity, record, gap),
                    severity="info" if gap is None else "warn",
                    citations={
                        **base,
                        "kind": "equity_quintiles",
                        "disparities": county_equity.get("disparities"),
                        "equity_gap_finding": gap,
                    },
                )
            )
            written += 1

        county_dests = dest_by_fips.get(fips, [])
        dest_summary = dest_summary_by_county.get(fips)
        if county_dests or dest_summary:
            sev_rank = max(
                [d.get("severity_rank", 0) for d in county_dests]
                + [int((dest_summary or {}).get("max_severity_rank") or 0)]
            )
            inserted.append(
                models.Insight(
                    llm_insight_run_id=llm_insight_run_id,
                    title="Critical destination access failures",
                    body=_county_destinations_body(county_dests, dest_summary, record),
                    severity="error" if sev_rank >= 3 else "warn",
                    citations={
                        **base,
                        "kind": "destination_failures",
                        "failures": county_dests,
                        "summary": dest_summary,
                    },
                )
            )
            written += 1

    return written


def _cluster_body(cluster: dict[str, Any], diag: dict[str, Any] | None) -> str:
    lines = [
        f"Criteria: {cluster['criteria']}.",
        f"Members ({cluster['member_count']}): {', '.join(cluster['member_fips'][:12])}"
        + ("…" if cluster["member_count"] > 12 else "") + ".",
        f"Population at risk: {cluster['affected_population']:,}.",
    ]
    stats = cluster.get("stats") or {}
    if stats.get("median_composite") is not None:
        lines.append(f"Median composite score: {stats['median_composite']}.")
    if diag is None:
        diag = _deterministic_cluster_diagnosis(cluster)
    return _with_diag(diag, lines)


def _regions_body(regions: list[dict[str, Any]], diag: dict[str, Any] | None = None) -> str:
    lines = ["Adjacent counties that are jointly underserved (spillover risk):"]
    for r in regions:
        lines.append(
            f"  • {', '.join(r['member_fips'])} — {r['affected_population']:,} at risk, "
            f"regional composite {r.get('regional_avg_composite')}"
        )
    if diag is None:
        diag = _regions_diagnosis(regions, scope="state")
    return _with_diag(diag, lines)


def _equity_body(equity: dict[str, Any], diag: dict[str, Any] | None = None) -> str:
    lines = [
        "Median service metrics by county need quintile "
        "(Q1=lowest need, Q5=highest):"
    ]
    for q in equity.get("quintiles", []):
        access = q.get("median_accessibility")
        access_txt = f", accessibility {access}" if access is not None else ""
        lines.append(
            f"  Q{q['quintile']} ({q.get('county_count', 0)} counties): "
            f"stop {q.get('median_stop_distance_m')} m, "
            f"connectivity {q.get('median_connectivity')}{access_txt}, "
            f"pop {q.get('population', 0):,}"
        )
    disp = equity.get("disparities") or {}
    if disp:
        lines.append(
            f"Q5−Q1 stop-distance gap: {disp.get('stop_distance_q5_minus_q1')} m; "
            f"Q1−Q5 connectivity gap: {disp.get('connectivity_q1_minus_q5')}."
        )
    if diag is None:
        diag = _equity_diagnosis(equity, scope="state")
    return _with_diag(diag, lines)


def _county_cluster_body(
    cluster: dict[str, Any],
    diag: dict[str, Any] | None,
    record: dict[str, Any],
) -> str:
    name = record.get("county_name") or record.get("fips")
    lines = [
        f"{name} is a member of this cluster ({cluster['criteria']}).",
        f"County population at risk: {record.get('population_at_risk', 0):,}.",
    ]
    if record.get("composite_score") is not None:
        lines.append(f"County composite score: {record['composite_score']}.")
    if diag is None:
        diag = _deterministic_county_cluster_diagnosis(cluster, record)
    return _with_diag(diag, lines)


def _county_normal_range_body(record: dict[str, Any]) -> str:
    name = record.get("county_name") or record.get("fips")
    conn = record.get("connectivity_score")
    if conn is not None and conn <= 5:
        lead = (
            f"{name} has no active transit service (connectivity 0)."
            if conn <= 0
            else f"{name} has near-zero transit connectivity ({conn})."
        )
        lines = [lead]
    else:
        lines = [
            f"{name} is within the normal statewide range — no critical risk cluster."
        ]
    if record.get("composite_score") is not None:
        lines.append(f"County composite score: {record['composite_score']}.")
    if record.get("population_at_risk") is not None:
        lines.append(f"County population at risk: {record.get('population_at_risk', 0):,}.")
    return _with_diag(_normal_range_diagnosis(record), lines)


def _county_regions_body(
    regions: list[dict[str, Any]],
    record: dict[str, Any],
) -> str:
    name = record.get("county_name") or record.get("fips")
    lines = [f"{name} is part of a contiguous underserved region (spillover risk):"]
    for r in regions:
        neighbors = [
            m for m in r.get("member_fips") or []
            if _normalize_fips(m) != _normalize_fips(record.get("fips"))
        ]
        neighbor_txt = ", ".join(neighbors[:8]) + ("…" if len(neighbors) > 8 else "")
        lines.append(
            f"  • Adjacent to {neighbor_txt} — {r['affected_population']:,} at risk region-wide, "
            f"regional composite {r.get('regional_avg_composite')}"
        )
    return _with_diag(_regions_diagnosis(regions, scope="county", name=name), lines)


def _county_equity_body(
    county_equity: dict[str, Any],
    record: dict[str, Any],
    gap: dict[str, Any] | None,
) -> str:
    name = record.get("county_name") or record.get("fips")
    lines = [
        "Median service metrics by need quintile "
        f"(Q1=lowest need, Q5=highest; within {name}):"
    ]
    for q in county_equity.get("quintiles", []):
        headway = q.get("median_headway_min")
        headway_txt = f", headway {headway} min" if headway is not None else ""
        lines.append(
            f"  Q{q['quintile']}: stop {q.get('median_stop_distance_m')} m, "
            f"connectivity {q.get('median_connectivity')}{headway_txt}"
        )
    disp = county_equity.get("disparities") or {}
    if disp:
        lines.append(
            f"Q5−Q1 stop-distance gap: {disp.get('stop_distance_q5_minus_q1')} m; "
            f"Q1−Q5 connectivity gap: {disp.get('connectivity_q1_minus_q5')}."
        )
    if gap:
        lines.append(
            f"{name} is flagged for high need with poor connectivity "
            f"(need {gap.get('need_score')}, connectivity {gap.get('connectivity_score')}, "
            f"disparity {gap.get('disparity')})."
        )
    elif record.get("need_score") is not None and record.get("connectivity_score") is not None:
        lines.append(
            f"{name} county context: need {record.get('need_score')}, "
            f"connectivity {record.get('connectivity_score')}."
        )
    diag = _equity_diagnosis(county_equity, scope="county", name=name, gap=gap)
    return _with_diag(diag, lines)


def _county_destinations_body(
    items: list[dict[str, Any]],
    summary: dict[str, Any] | None,
    record: dict[str, Any],
) -> str:
    """Per-county unreachable-destination block.

    Uses the route-grounded ``items`` (from the statewide top-priority list) when
    this county appears there; otherwise falls back to the per-county ``summary``
    (total + count-by-type + a few example names) so EVERY county with failures
    gets a block. ``summary`` also supplies the deterministic narrative counts.
    """
    name = record.get("county_name") or record.get("fips")
    lines = ["Highest-priority unreachable destinations:"]
    listed = items or (summary or {}).get("examples") or []
    for d in listed:
        route = d.get("nearest_route_id")
        dist_m = d.get("nearest_route_distance_m")
        if route and dist_m is not None:
            route_txt = f" (nearest route {route} at {dist_m:.1f} m)"
        elif route:
            route_txt = f" (nearest route {route})"
        elif "nearest_route_id" in d:
            route_txt = " (no nearby route)"
        else:
            route_txt = ""
        lines.append(f"  • {d['destination_type']}: {d['destination_name']}{route_txt}")
    total = int((summary or {}).get("total") or len(listed))
    by_type = (summary or {}).get("by_type")
    if total > len(listed):
        lines.append(f"…and {total - len(listed):,} more unreachable destinations.")
    diag = _destinations_diagnosis(
        scope="county", total=total, by_type=by_type, name=name
    )
    return _with_diag(diag, lines)


def _destinations_body(destinations: dict[str, Any]) -> str:
    lines = ["Highest-priority unreachable destinations:"]
    for d in destinations.get("items", []):
        route = d.get("nearest_route_id")
        dist_m = d.get("nearest_route_distance_m")
        if route and dist_m is not None:
            route_txt = f" (nearest route {route} at {dist_m:.1f} m)"
        elif route:
            route_txt = f" (nearest route {route})"
        else:
            route_txt = " (no nearby route)"
        lines.append(
            f"  • {d['destination_type']}: {d['destination_name']} "
            f"in county {d['fips']}{route_txt}"
        )
    agg = destinations.get("aggregate") or {}
    if agg.get("tail_count"):
        lines.append(
            f"…and {agg['tail_count']} more failures "
            f"({agg.get('tail_failure_count_by_type')})."
        )
    items = destinations.get("items", [])
    total = len(items) + int(agg.get("tail_count") or 0)
    by_type: dict[str, int] = dict(agg.get("tail_failure_count_by_type") or {})
    for d in items:
        by_type[d["destination_type"]] = by_type.get(d["destination_type"], 0) + 1
    diag = _destinations_diagnosis(
        scope="state", total=total, by_type=by_type, tail_count=int(agg.get("tail_count") or 0)
    )
    return _with_diag(diag, lines)
