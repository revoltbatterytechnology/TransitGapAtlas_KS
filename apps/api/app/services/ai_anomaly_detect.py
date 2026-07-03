"""AI2 — Anomaly detection wrapper.

Reuses the deterministic ``anomalies.run_anomaly_scan`` rule engine and writes
a single summary ``Insight`` per insight run so the UI can show counts next
to the AI1 narratives. Persisted findings still live in ``data_anomalies``.
"""

from __future__ import annotations

import logging
import uuid
from typing import Any

from sqlalchemy.orm import Session

from app.db import models
from app.schemas.analyses import InsightConfig
from app.services.anomalies import run_anomaly_scan

logger = logging.getLogger(__name__)


def run_anomaly_module(
    db: Session,
    *,
    llm_insight_run_id: uuid.UUID,
    feed_import_id: uuid.UUID | None,
    feed_id: uuid.UUID | None,
    rules: list[str] | None = None,
    config: InsightConfig | None = None,
) -> dict[str, Any]:
    """Run anomaly rules and persist an ``Insight`` summary row."""
    resolved, counts, rules_run = run_anomaly_scan(
        db,
        feed_import_id=feed_import_id,
        feed_id=feed_id,
        rules=rules,
        config=config,
    )
    grand_total = sum(counts.values())
    severity = "info"
    if grand_total >= 200:
        severity = "error"
    elif grand_total >= 50:
        severity = "warn"

    body_lines = [f"Total findings: {grand_total}.", "By rule:"]
    for rule_id, n in sorted(counts.items(), key=lambda kv: kv[1], reverse=True):
        body_lines.append(f"  {rule_id}: {n}")
    db.add(
        models.Insight(
            llm_insight_run_id=llm_insight_run_id,
            title="GTFS anomaly scan (AI2)",
            body="\n".join(body_lines),
            severity=severity,
            citations={
                "kind": "anomaly_summary",
                "module": "ai2",
                "feed_import_id": str(resolved) if resolved else None,
                "rules_run": rules_run,
                "counts_by_rule": counts,
                "grand_total": grand_total,
            },
        )
    )
    return {
        "feed_import_id": str(resolved) if resolved else None,
        "rules_run": rules_run,
        "counts_by_rule": counts,
        "grand_total": grand_total,
    }
