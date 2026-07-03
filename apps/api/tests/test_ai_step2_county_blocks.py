"""Per-county block analysis rows for narrative insights."""

from __future__ import annotations

import uuid

from app.services import ai_step2_analysis as step2


class _FakeDB:
    def add(self, _obj) -> None:  # noqa: ANN001
        pass


def _county(i: int, *, gap: int = 0, at_risk: int = 0) -> dict:
    fips = f"20{i:03d}"
    return {
        "fips": fips,
        "county_name": f"County {i}",
        "rank": i,
        "severity": "warn",
        "severity_rank": 2,
        "composite_score": 40.0 - i,
        "connectivity_score": 30.0,
        "need_score": 70.0,
        "population": 10_000,
        "population_at_risk": at_risk,
        "gap_count": gap,
    }


def test_county_block_insights_for_all_counties(monkeypatch) -> None:
    monkeypatch.setattr(step2, "complete_json", lambda **_kw: None)

    counties = [_county(1, gap=120, at_risk=60_000), _county(2, gap=5, at_risk=1000)]
    step2_input = {
        "county_rankings": {"all_items": counties, "items": counties, "county_count": 2},
        "risk_clusters": {
            "items": [
                {
                    "cluster_id": "severe_gap_concentration",
                    "label": "Severe Gap Concentration",
                    "criteria": "Gap count >= P90",
                    "member_fips": ["20001"],
                    "member_count": 1,
                    "severity": "critical",
                    "affected_population": 60_000,
                    "stats": {"median_composite": 35.0},
                }
            ]
        },
        "neighbor_clusters": {
            "items": [
                {
                    "member_fips": ["20001", "20002"],
                    "affected_population": 61_000,
                    "regional_avg_composite": 38.0,
                }
            ]
        },
        "equity_quintiles": {
            "quintiles": [
                {"quintile": 1, "median_stop_distance_m": 100, "median_connectivity": 80},
                {"quintile": 5, "median_stop_distance_m": 400, "median_connectivity": 40},
            ],
            "disparities": {
                "stop_distance_q5_minus_q1": 300,
                "connectivity_q1_minus_q5": 40,
            },
            "equity_gap_findings": {
                "items": [
                    {
                        "fips": "20001",
                        "need_score": 70.0,
                        "connectivity_score": 30.0,
                        "disparity": 40.0,
                    }
                ]
            },
        },
        "tract_analysis_by_county": {
            "20001": {
                "equity_quintiles": {
                    "quintiles": [
                        {
                            "quintile": 1,
                            "median_stop_distance_m": 200,
                            "median_connectivity": 60,
                            "median_headway_min": 20,
                        },
                        {
                            "quintile": 5,
                            "median_stop_distance_m": 800,
                            "median_connectivity": 10,
                            "median_headway_min": 45,
                        },
                    ],
                    "disparities": {
                        "stop_distance_q5_minus_q1": 600,
                        "connectivity_q1_minus_q5": 50,
                    },
                },
            },
            "20002": {
                "equity_quintiles": {
                    "quintiles": [
                        {
                            "quintile": 1,
                            "median_stop_distance_m": 50,
                            "median_connectivity": 90,
                            "median_headway_min": 15,
                        },
                        {
                            "quintile": 5,
                            "median_stop_distance_m": 300,
                            "median_connectivity": 55,
                            "median_headway_min": 35,
                        },
                    ],
                    "disparities": {
                        "stop_distance_q5_minus_q1": 250,
                        "connectivity_q1_minus_q5": 35,
                    },
                },
            },
        },
        "destination_failures": {
            "items": [
                {
                    "fips": "20001",
                    "destination_type": "hospital",
                    "destination_name": "Memorial",
                    "severity_rank": 3,
                }
            ]
        },
        "anomaly_summary": {},
    }

    inserted, meta = step2.run(
        _FakeDB(),
        llm_insight_run_id=uuid.uuid4(),
        step2_input=step2_input,
    )

    county_rows = [
        r
        for r in inserted
        if (r.citations or {}).get("scope_level") == "county"
    ]
    assert meta["county_block_rows"] == len(county_rows)
    assert meta["county_block_rows"] == 7

    by_fips: dict[str, list[str]] = {}
    for row in county_rows:
        fips = row.citations["county_fips"]
        by_fips.setdefault(fips, []).append(row.title)

    assert "Risk cluster — Severe Gap Concentration" in by_fips["20001"]
    assert "Contiguous underserved regions" in by_fips["20001"]
    assert "Critical destination access failures" in by_fips["20001"]
    assert "Equity distribution (Q1–Q5)" in by_fips["20001"]
    assert "Risk cluster — Within normal range" not in by_fips["20001"]

    assert "Risk cluster — Severe Gap Concentration" not in by_fips.get("20002", [])
    assert "Risk cluster — Within normal range" in by_fips["20002"]
    assert "Contiguous underserved regions" in by_fips["20002"]
    assert "Equity distribution (Q1–Q5)" in by_fips["20002"]
    assert "Critical destination access failures" not in by_fips.get("20002", [])

    for row in county_rows:
        body = row.body
        assert "Root cause:" in body
        assert "Spillover:" in body
        assert "Equity implication:" in body
