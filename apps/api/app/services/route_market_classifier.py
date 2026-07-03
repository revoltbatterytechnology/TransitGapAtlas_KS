"""Route-level intracity vs intercity labeling after GTFS ingest."""

from __future__ import annotations

import json
import logging
from pathlib import Path
from typing import Any
from uuid import UUID

import httpx
from sqlalchemy import text
from sqlalchemy.orm import Session

from app.config import Settings
from app.db import models
from app.services.pipeline_log import write_pipeline_log
from app.services.route_market_heuristic import heuristic_route_market_segment

logger = logging.getLogger(__name__)

_AI_BATCH = 35


def _route_rows(db: Session, *, feed_id: UUID, feed_import_id: UUID) -> list[dict[str, Any]]:
    rows = list(
        db.execute(
            text(
                """
                SELECT
                    r.pk AS route_pk,
                    r.route_id AS route_id,
                    r.short_name AS short_name,
                    r.long_name AS long_name,
                    COUNT(DISTINCT t.trip_id) AS trip_count,
                    COALESCE(SUM(ST_Length(s.geom::geography)) / 1000.0, 0) AS distance_km,
                    COUNT(DISTINCT st.stop_id) AS stop_count
                FROM routes r
                JOIN trips t
                  ON t.feed_id = r.feed_id
                 AND t.feed_import_id = r.feed_import_id
                 AND t.route_id = r.route_id
                LEFT JOIN shapes s
                  ON s.feed_id = t.feed_id
                 AND s.feed_import_id = t.feed_import_id
                 AND s.shape_id = t.shape_id
                LEFT JOIN stop_times st
                  ON st.feed_id = t.feed_id
                 AND st.feed_import_id = t.feed_import_id
                 AND st.trip_id = t.trip_id
                WHERE r.feed_id = :fid AND r.feed_import_id = :iid
                GROUP BY r.pk, r.route_id, r.short_name, r.long_name
                """
            ),
            {"fid": feed_id, "iid": feed_import_id},
        ).mappings()
    )
    return [dict(r) for r in rows]


def _openai_classify_batch(
    *,
    agency_name: str,
    routes_slice: list[dict[str, Any]],
    settings: Settings,
) -> dict[str, dict[str, Any]]:
    api_key = settings.openai_api_key
    if not api_key:
        return {}

    compact = [
        {
            "route_id": r["route_id"],
            "short_name": r.get("short_name"),
            "long_name": r.get("long_name"),
            "distance_km": round(float(r.get("distance_km") or 0.0), 3),
            "trip_count": int(r.get("trip_count") or 0),
            "stop_count": int(r.get("stop_count") or 0),
        }
        for r in routes_slice
    ]

    prompt = (
        "You classify fixed-route transit GTFS corridors as intracity (urban/local fixed-route, "
        "many stops in one metro) vs intercity (long-distance coaches connecting cities).\n"
        "The same feed may include both — decide each route individually from its metrics.\n"
        f"Agency name: {agency_name}\n"
        "Routes (JSON):\n"
        f"{json.dumps(compact)}\n\n"
        'Respond ONLY valid JSON: {"routes":[{"route_id":"...","segment":"intracity"|"intercity",'
        '"confidence":0.0-1.0,"rationale":"short"}]} covering every route_id exactly once.'
    )

    url = "https://api.openai.com/v1/chat/completions"
    headers = {"Authorization": f"Bearer {api_key}", "Content-Type": "application/json"}
    body = {
        "model": settings.llm_model,
        "temperature": 0.15,
        "response_format": {"type": "json_object"},
        "messages": [{"role": "user", "content": prompt}],
    }

    try:
        with httpx.Client(timeout=120.0) as client:
            resp = client.post(url, headers=headers, json=body)
            resp.raise_for_status()
            data = resp.json()
        content = data["choices"][0]["message"]["content"]
        parsed = json.loads(content)
        out: dict[str, dict[str, Any]] = {}
        for item in parsed.get("routes") or []:
            rid = str(item.get("route_id") or "").strip()
            seg = str(item.get("segment") or "").strip().lower()
            if rid and seg in {"intracity", "intercity"}:
                out[rid] = {
                    "segment": seg,
                    "confidence": float(item.get("confidence") or 0.5),
                    "source": "openai",
                    "rationale": str(item.get("rationale") or "")[:400],
                    "model": settings.llm_model,
                }
        return out
    except Exception as exc:
        logger.warning("route AI classification batch failed: %s", exc)
        return {}


def run_route_market_classification(
    db: Session,
    *,
    feed_import: models.FeedImport,
    agency_feed: models.Feed,
    settings: Settings,
    data_dir: Path,
) -> None:
    imp_id = feed_import.id
    rows = _route_rows(db, feed_id=agency_feed.id, feed_import_id=feed_import.id)
    write_pipeline_log(
        data_dir,
        imp_id,
        stage=5,
        step="route_market_start",
        message="classify routes intracity/intercity",
        count=len(rows),
    )

    ai_labels: dict[str, dict[str, Any]] = {}
    if settings.ingest_route_ai_classify and settings.openai_api_key:
        for i in range(0, len(rows), _AI_BATCH):
            batch = rows[i : i + _AI_BATCH]
            ai_labels.update(
                _openai_classify_batch(
                    agency_name=agency_feed.name,
                    routes_slice=batch,
                    settings=settings,
                )
            )
    else:
        skip_msg = (
            "INGEST_ROUTE_AI_CLASSIFY=false"
            if not settings.ingest_route_ai_classify
            else "OPENAI_API_KEY unset"
        )
        write_pipeline_log(
            data_dir,
            imp_id,
            stage=5,
            step="route_market_ai_skip",
            message=skip_msg,
        )

    updated = 0
    for r in rows:
        rid = str(r["route_id"])
        hr = heuristic_route_market_segment(
            distance_km=float(r.get("distance_km") or 0.0),
            stop_count=int(r.get("stop_count") or 0),
            trip_count=int(r.get("trip_count") or 0),
        )
        label = ai_labels.get(rid, hr)

        route = db.get(models.Route, r["route_pk"])
        if route is None:
            continue
        sem = dict(route.semantic or {})
        sem["ai_route_market"] = {
            **label,
            "distance_km": float(r.get("distance_km") or 0.0),
            "stop_count": int(r.get("stop_count") or 0),
            "trip_count": int(r.get("trip_count") or 0),
        }
        route.semantic = sem
        updated += 1

    db.flush()
    write_pipeline_log(
        data_dir,
        imp_id,
        stage=5,
        step="route_market_complete",
        message="semantic.ai_route_market updated",
        count=updated,
        ai_hits=len(ai_labels),
    )
