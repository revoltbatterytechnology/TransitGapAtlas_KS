"""Stage 1 — executive summary + ranked-county narratives.

Deterministic-first: writes a statewide summary row plus one narrative row per
ranked county (already ordered upstream). When an OpenAI key is configured, the
LLM *interprets* those pre-ranked counties — it does not reorder or recompute.
The returned envelope is ``{results:[{fips,narrative,priority_rank}], confidence_score}``.
"""

from __future__ import annotations

import logging
import uuid
from typing import Any

from sqlalchemy.orm import Session

from app.db import models
from app.services.llm_client import complete_json

logger = logging.getLogger(__name__)

_MODULE = "step1"

_COUNTY_BATCH_SIZE = 15

_SYSTEM = (
    "You are a transit-planning analyst writing an executive briefing. Each "
    "county in the batch is either a highest-priority (worst-performing) or "
    "strongest-performing (best) county; keep the input order. For each county "
    "return an object {\"fips\", \"narrative\", \"priority_rank\"} where "
    "priority_rank equals each county's rank in the input (rank 1 = best "
    "overall performance, higher rank numbers = worse performance). "
    "Write the narrative as 1-2 sentences of qualitative analytical prose that "
    "describe the county's transit conditions and their implications for "
    "residents. Do NOT mention any numbers: no KPI scores, percentages, ranks, "
    "population counts, travel times, headways, or other quantitative metrics — "
    "write words only, with no digits at all. Make each county's narrative "
    "DISTINCT by grounding it in that county's specific tract pattern: use the "
    "operational_kpi block and the tract_rankings (top_tracts / bottom_tracts) "
    "to contrast its strongest and weakest areas in qualitative terms. When the "
    "county's populations block shows a notable share of elderly, low-income, "
    "veteran, or disabled residents, reference WHO is most affected by transit "
    "conditions in qualitative words (never cite the percentages themselves). For "
    "best-performing counties emphasize strengths and remaining gaps; for "
    "worst-performing counties emphasize service deficits and resident impact. "
    "Do not invent counties or tracts, and do not reorder the counties. "
    "You MUST return exactly one narrative object for EVERY county in the "
    "batch — including strongest-performing counties — with no omissions."
)

_STATE_SYSTEM = (
    "You are a transit-planning analyst writing a statewide executive narrative "
    "for Kansas transit performance. Return "
    "{\"narrative\", \"confidence_score\"}. Write 3-5 sentences of qualitative "
    "analytical prose summarizing statewide transit conditions, the contrast "
    "between the strongest and weakest counties, and implications for residents. "
    "Do NOT mention any numbers: no KPI scores, percentages, ranks, population "
    "counts, travel times, headways, or other quantitative metrics — words only, "
    "with no digits at all. Ground the narrative in the statewide scores and "
    "the worst/best county summaries supplied in the input."
)


def _county_tail_items(rankings: dict[str, Any]) -> list[dict[str, Any]]:
    """Worst 5 + best 5 counties, deduped, for a dedicated first LLM batch."""
    all_items = list(rankings.get("all_items") or rankings.get("items") or [])
    worst = list(rankings.get("worst_items") or all_items[:5])
    best = list(rankings.get("best_items") or [])
    if not best:
        worst_fips = {r["fips"] for r in worst}
        best = [r for r in reversed(all_items) if r["fips"] not in worst_fips][:5]

    tail: list[dict[str, Any]] = []
    seen: set[str] = set()
    for item in worst + best:
        fips = item["fips"]
        if fips in seen:
            continue
        seen.add(fips)
        tail.append(item)
    return tail


def _narrate_county_batches(rankings: dict[str, Any]) -> list[list[dict[str, Any]]]:
    """Tail counties get their own batch; remaining counties follow in groups."""
    all_items = list(rankings.get("all_items") or rankings.get("items") or [])
    tail = _county_tail_items(rankings)
    tail_fips = {r["fips"] for r in tail}
    rest = [r for r in all_items if r["fips"] not in tail_fips]
    batches: list[list[dict[str, Any]]] = []
    if tail:
        batches.append(tail)
    batches.extend(_chunk(rest, _COUNTY_BATCH_SIZE))
    return batches


def run(
    db: Session,
    *,
    llm_insight_run_id: uuid.UUID,
    step1_input: dict[str, Any],
    model_label: str | None = None,
    run_log: Any = None,
) -> tuple[list[models.Insight], dict[str, Any]]:
    rankings = step1_input.get("county_rankings", {})
    items: list[dict[str, Any]] = rankings.get("items", [])
    kpi_items: list[dict[str, Any]] = rankings.get("all_items") or items
    tail_items = _county_tail_items(rankings)
    batches = _narrate_county_batches(rankings)
    narrate_items: list[dict[str, Any]] = [item for batch in batches for item in batch]
    inserted: list[models.Insight] = []

    state_narrative: str | None = None
    state_confidence: float | None = None
    state_envelope = complete_json(
        system=_STATE_SYSTEM,
        payload={
            "scope_label": step1_input.get("scope_label"),
            "statewide_scores": step1_input.get("statewide_scores"),
            "gap_summary": step1_input.get("gap_summary"),
            "worst_counties": rankings.get("worst_items") or tail_items[:5],
            "best_counties": rankings.get("best_items") or tail_items[5:10],
            "county_count": rankings.get("county_count", len(kpi_items)),
        },
        model=model_label,
        stage=_MODULE,
        run_id=llm_insight_run_id,
    )
    if state_envelope is not None:
        state_narrative = (state_envelope.get("narrative") or "").strip() or None
        if state_envelope.get("confidence_score") is not None:
            state_confidence = float(state_envelope["confidence_score"])

    inserted.append(
        models.Insight(
            llm_insight_run_id=llm_insight_run_id,
            title=f"Statewide — {step1_input.get('scope_label', 'Kansas')}",
            body=state_narrative or _executive_body(step1_input),
            severity=_worst_severity(rankings.get("worst_items") or items[:5]),
            citations={
                "kind": "state_analysis",
                "module": _MODULE,
                "scope_level": "state",
                "scores": step1_input.get("statewide_scores"),
                "ranking_aggregate": rankings.get("aggregate"),
                **({"confidence_score": state_confidence} if state_confidence is not None else {}),
                **({"llm_narrated": True} if state_narrative else {}),
            },
        )
    )

    narratives: dict[str, str] = {}
    confidence: float | None = None
    batch_count = len(batches)
    if run_log:
        run_log.info(
            "step1_llm_start",
            "calling LLM for county narratives in batches",
            {
                "counties": len(narrate_items),
                "batches": batch_count,
                "batch_size": _COUNTY_BATCH_SIZE,
                "model": model_label,
            },
        )
    confidences: list[float] = []
    batches_narrated = 0
    for batch_index, batch in enumerate(batches, start=1):
        envelope = complete_json(
            system=_SYSTEM,
            payload={
                "scope_label": step1_input.get("scope_label"),
                "statewide_scores": step1_input.get("statewide_scores"),
                "batch_index": batch_index,
                "batch_count": batch_count,
                "counties": batch,
            },
            model=model_label,
            stage=_MODULE,
            run_id=llm_insight_run_id,
        )
        if envelope is None:
            if run_log:
                run_log.info(
                    "step1_llm_skip",
                    f"batch {batch_index}/{batch_count}: LLM unavailable; "
                    "using deterministic rows for this batch",
                )
            continue
        batches_narrated += 1
        if envelope.get("confidence_score") is not None:
            confidences.append(float(envelope["confidence_score"]))
        for res in envelope["results"]:
            fips = res.get("fips")
            narrative = (res.get("narrative") or "").strip()
            if not fips or not narrative:
                continue
            key = str(fips).zfill(5)
            if key in {str(it["fips"]).zfill(5) for it in narrate_items}:
                narratives[key] = narrative
        if run_log:
            run_log.info(
                "step1_llm_batch_done",
                f"batch {batch_index}/{batch_count} narrated",
                {
                    "results": len(envelope["results"]),
                    "confidence_score": envelope.get("confidence_score"),
                },
            )
    if confidences:
        confidence = round(sum(confidences) / len(confidences), 2)

    analysis_count = 0
    for item in kpi_items:
        fips = item["fips"]
        county_name = item.get("county_name") or fips
        state_fips = fips[:2] if isinstance(fips, str) and len(fips) >= 2 else None
        base_citation = {
            "fips": fips,
            "county_fips": fips,
            "county_name": county_name,
            "state_fips": state_fips,
            "rank": item.get("rank"),
            "scope_level": "county",
        }

        inserted.append(
            models.Insight(
                llm_insight_run_id=llm_insight_run_id,
                title=f"{county_name} — KPI snapshot",
                body=_county_body(item, None),
                severity=item.get("severity", "info"),
                citations={
                    **base_citation,
                    "kind": "county_kpi",
                    "module": "baseline",
                    "metrics": item,
                },
            )
        )

        llm_text = narratives.get(str(fips).zfill(5))
        if llm_text:
            analysis_count += 1
            citations = {
                **base_citation,
                "kind": "county_analysis",
                "module": "step2",
                "metrics": item,
                "llm_narrated": True,
            }
            if confidence is not None:
                citations["confidence_score"] = confidence
            inserted.append(
                models.Insight(
                    llm_insight_run_id=llm_insight_run_id,
                    title=f"{county_name} — Analysis",
                    body=llm_text,
                    severity=item.get("severity", "info"),
                    citations=citations,
                )
            )

    for ins in inserted:
        db.add(ins)

    return inserted, {
        "insight_count": len(inserted),
        "confidence_score": confidence,
        "state_narrated": state_narrative is not None,
        "state_confidence_score": state_confidence,
        "llm_narrated_counties": len(narratives),
        "county_kpi_rows": len(kpi_items),
        "county_analysis_rows": analysis_count,
        "counties_narrated": len(narrate_items),
        "counties_total": len(kpi_items),
        "batches": batch_count,
        "batches_narrated": batches_narrated,
        "batch_size": _COUNTY_BATCH_SIZE,
        "tail_batch_counties": len(tail_items),
        "narratives": narratives,
        "model": model_label,
    }


def _chunk(seq: list[dict[str, Any]], size: int) -> list[list[dict[str, Any]]]:
    """Split a list into consecutive chunks of at most ``size`` items."""
    if size <= 0:
        return [list(seq)] if seq else []
    return [seq[i : i + size] for i in range(0, len(seq), size)]


def _executive_body(step1_input: dict[str, Any]) -> str:
    scores = step1_input.get("statewide_scores") or {}
    rankings = step1_input.get("county_rankings") or {}
    items = rankings.get("items", [])
    gap = step1_input.get("gap_summary") or {}
    lines = [
        # f"Performance score: {_fmt(scores.get('performance_score'))} (0-100).",
        f"Connectivity {_fmt(scores.get('connectivity_score'))} · "
        f"Frequency {_fmt(scores.get('frequency_score'))} · "
        f"Accessibility {_fmt(scores.get('transit_connectivity_score') if scores.get('transit_connectivity_score') is not None else scores.get('accessibility_score'))} · "
        f"Equity {_fmt(scores.get('equity_score'))}.",
        f"Counties analysed: {rankings.get('county_count', len(items))}.",
    ]
    if gap.get("gap_count"):
        lines.append(
            f"Linked gap analysis: {int(gap['gap_count'])} gap polygons, "
            f"{int(gap.get('uncovered_population') or 0):,} residents uncovered."
        )
    if items:
        worst = rankings.get("worst_items") or items[:5]
        best = rankings.get("best_items") or []
        lines.append("Highest-priority counties:")
        for it in worst[:5]:
            lines.append(
                f"  {it.get('rank', '—')}. {it.get('county_name') or it['fips']} — "
                f"composite {_fmt(it.get('composite_score'))}, "
                f"{it.get('population_at_risk', 0):,} at risk"
            )
        if best:
            lines.append("Strongest-performing counties:")
            for it in best[:5]:
                lines.append(
                    f"  {it.get('rank', '—')}. {it.get('county_name') or it['fips']} — "
                    f"composite {_fmt(it.get('composite_score'))}"
                )
    return "\n".join(lines)


def _county_body(item: dict[str, Any], llm_text: str | None) -> str:
    if llm_text:
        return llm_text
    facts = [
        f"Composite score: {_fmt(item.get('composite_score'))} (0-100, higher is better).",
        f"Connectivity {_fmt(item.get('connectivity_score'))} · "
        f"Frequency {_fmt(item.get('frequency_score'))} · "
        f"Accessibility {_fmt(item.get('transit_connectivity_score') if item.get('transit_connectivity_score') is not None else item.get('accessibility_score'))}.",
        f"Need {_fmt(item.get('need_score'))} · Equity {_fmt(item.get('equity_score'))}.",
        f"Population {item.get('population', 0):,}; "
        f"{item.get('population_at_risk', 0):,} at risk across "
        f"{item.get('gap_count', 0)} gap tracts.",
    ]
    return "\n".join(facts)


def _worst_severity(items: list[dict[str, Any]]) -> str:
    ranks = [it.get("severity_rank", 1) for it in items]
    top = max(ranks) if ranks else 1
    return {3: "critical", 2: "elevated", 1: "info"}.get(top, "info")


def _fmt(value: Any) -> str:
    if value is None:
        return "n/a"
    return f"{float(value):.1f}"
