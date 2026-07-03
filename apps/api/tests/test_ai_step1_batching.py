"""County-narrative batching: all counties + statewide narrative."""

from __future__ import annotations

import uuid

from app.services import ai_step1_summary as step1


class _FakeDB:
    def add(self, _obj) -> None:  # noqa: ANN001
        pass


def _county(i: int, *, rank: int | None = None) -> dict:
    return {
        "fips": f"20{i:03d}",
        "county_name": f"County {i}",
        "rank": rank if rank is not None else (105 - i),
        "severity": "info",
        "severity_rank": 1,
        "composite_score": float(i),
        "connectivity_score": 40.0,
        "need_score": 30.0,
        "population": 1000,
        "population_at_risk": 0,
        "gap_count": 0,
    }


def _rankings(all_items: list[dict]) -> dict:
    records = list(all_items)
    worst = list(reversed(records[:5]))
    worst_fips = {r["fips"] for r in worst}
    best = [r for r in reversed(records) if r["fips"] not in worst_fips][:5]
    return {
        "items": worst + list(reversed(best)),
        "all_items": all_items,
        "worst_items": worst,
        "best_items": best,
        "county_count": len(all_items),
    }


def test_narrate_county_batches_tail_only_first() -> None:
    all_items = [_county(i) for i in range(10)]
    ranked = _rankings(all_items)
    batches = step1._narrate_county_batches(ranked)
    assert len(batches) == 2
    assert batches[0] == ranked["worst_items"] + ranked["best_items"]
    assert sum(len(batch) for batch in batches) == 10


def test_county_narratives_generated_for_all_counties(monkeypatch) -> None:
    calls: list[dict] = []

    def fake_complete_json(*, system, payload, model=None, stage=None, run_id=None):  # noqa: ANN001, ANN003
        calls.append(payload)
        if "counties" in payload:
            return {
                "results": [
                    {
                        "fips": c["fips"],
                        "narrative": f"narrative for {c['fips']}",
                        "priority_rank": c.get("rank"),
                    }
                    for c in payload["counties"]
                ],
                "confidence_score": 0.8,
            }
        return {"narrative": "Statewide narrative prose.", "confidence_score": 0.9}

    monkeypatch.setattr(step1, "complete_json", fake_complete_json)

    all_items = [_county(i) for i in range(105)]
    rankings = _rankings(all_items)
    step1_input = {
        "scope_label": "Kansas",
        "statewide_scores": {},
        "gap_summary": {},
        "county_rankings": rankings,
    }

    inserted, meta = step1.run(
        _FakeDB(), llm_insight_run_id=uuid.uuid4(), step1_input=step1_input
    )

    county_calls = [p for p in calls if "counties" in p]
    first_batch = county_calls[0]["counties"]
    assert len(first_batch) == 10
    assert {c["fips"] for c in first_batch} == {
        r["fips"] for r in rankings["worst_items"] + rankings["best_items"]
    }
    assert len(county_calls) == 8
    assert sum(len(p["counties"]) for p in county_calls) == 105
    assert meta["batches"] == 8
    assert meta["batches_narrated"] == 8
    assert meta["counties_narrated"] == 105
    assert meta["counties_total"] == 105
    assert meta["llm_narrated_counties"] == 105
    assert meta["county_kpi_rows"] == 105
    assert meta["county_analysis_rows"] == 105
    assert meta["state_narrated"] is True
    assert meta["insight_count"] == 1 + 105 + 105


def test_falls_back_to_capped_items_without_all_items(monkeypatch) -> None:
    calls: list[dict] = []

    def fake_complete_json(*, system, payload, model=None, stage=None, run_id=None):  # noqa: ANN001, ANN003
        calls.append(payload)
        return None

    monkeypatch.setattr(step1, "complete_json", fake_complete_json)

    items = [_county(i) for i in range(15)]
    step1_input = {
        "scope_label": "Kansas",
        "statewide_scores": {},
        "county_rankings": {"items": items},
    }
    inserted, meta = step1.run(
        _FakeDB(), llm_insight_run_id=uuid.uuid4(), step1_input=step1_input
    )
    county_calls = [p for p in calls if "counties" in p]
    assert len(county_calls) == 1
    assert len(county_calls[0]["counties"]) == 15
    assert meta["batches_narrated"] == 0
    assert meta["llm_narrated_counties"] == 0
    assert meta["county_analysis_rows"] == 0
    assert meta["county_kpi_rows"] == 15
    assert meta["insight_count"] == 1 + 15
