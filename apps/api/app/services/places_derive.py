"""Derive health indicator ratios and health_burden_score from CDC PLACES source pct columns."""

from __future__ import annotations

import logging
from datetime import UTC, datetime
from typing import Any

from sqlalchemy import text
from sqlalchemy.orm import Session

logger = logging.getLogger(__name__)

PCT_COLUMNS = [
    "adult_diabetes_prevalence_pct",
    "adult_obesity_prevalence_pct",
    "adult_high_blood_pressure_prevalence_pct",
    "adult_no_health_insurance_prevalence_pct",
    "adult_disability_prevalence_pct",
    "adult_frequent_mental_distress_prevalence_pct",
]

RATIO_COLUMNS = [c.replace("_pct", "_ratio") for c in PCT_COLUMNS]


def derive_health_indicators_for_state(
    db: Session,
    *,
    state_fips: str,
    vintage: int | None = None,
) -> int:
    params: dict[str, Any] = {"state_fips": state_fips.zfill(2)}
    vintage_clause = ""
    if vintage is not None:
        vintage_clause = "AND vintage = :vintage"
        params["vintage"] = vintage

    rows = db.execute(
        text(
            f"""
            SELECT id,
                   adult_diabetes_prevalence_pct,
                   adult_obesity_prevalence_pct,
                   adult_high_blood_pressure_prevalence_pct,
                   adult_no_health_insurance_prevalence_pct,
                   adult_disability_prevalence_pct,
                   adult_frequent_mental_distress_prevalence_pct
              FROM health_indicators
             WHERE state_fips = :state_fips
               {vintage_clause}
            """
        ),
        params,
    ).mappings().all()

    now = datetime.now(UTC)
    updated = 0
    for row in rows:
        ratios = []
        ratio_values: dict[str, float | None] = {}
        for pct_col, ratio_col in zip(PCT_COLUMNS, RATIO_COLUMNS, strict=True):
            pct = row[pct_col]
            ratio = (float(pct) / 100.0) if pct is not None else None
            ratio_values[ratio_col] = ratio
            if ratio is not None:
                ratios.append(ratio)
        burden = sum(ratios) / len(ratios) if ratios else None
        db.execute(
            text(
                """
                UPDATE health_indicators
                   SET adult_diabetes_prevalence_ratio = :adult_diabetes_prevalence_ratio,
                       adult_obesity_prevalence_ratio = :adult_obesity_prevalence_ratio,
                       adult_high_blood_pressure_prevalence_ratio = :adult_high_blood_pressure_prevalence_ratio,
                       adult_no_health_insurance_prevalence_ratio = :adult_no_health_insurance_prevalence_ratio,
                       adult_disability_prevalence_ratio = :adult_disability_prevalence_ratio,
                       adult_frequent_mental_distress_prevalence_ratio = :adult_frequent_mental_distress_prevalence_ratio,
                       health_burden_score = :health_burden_score,
                       derived_at = :derived_at
                 WHERE id = :id
                """
            ),
            {"id": row["id"], "derived_at": now, "health_burden_score": burden, **ratio_values},
        )
        updated += 1
    db.commit()
    return updated
