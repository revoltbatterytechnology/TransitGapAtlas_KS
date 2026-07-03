"""Single OpenAI Chat Completions helper for the AI insight pipeline.

Replaces the per-module ``_maybe_llm_overview`` copies that previously lived in
``ai_insight_gen``/``ai_route_recommend``/``ai_connectivity_recommend``. Every
analytical stage (``ai_step1_summary`` … ``ai_step3_recommendations``) calls
:func:`complete_json`, which:

* gates on ``settings.openai_api_key`` (deterministic-first: returns ``None``
  when no key is configured so callers degrade to deterministic rows);
* requests ``response_format={"type": "json_object"}``;
* enforces the standard response envelope::

      {"results": [ {...}, ... ], "confidence_score": 0.0-1.0}

* returns ``None`` on *any* failure (no key, HTTP != 200, malformed JSON, bad
  envelope shape, confidence out of range).

The LLM never sorts/ranks/aggregates — the system prompt the callers supply is
appended with :data:`ENVELOPE_INSTRUCTIONS` so every stage gets the same
guardrails.
"""

from __future__ import annotations

import json
import logging
import time
import uuid
from decimal import Decimal
from typing import Any

import httpx

from app.config import get_settings
from app.services.llm_call_log import log_llm_call

logger = logging.getLogger(__name__)

_OPENAI_CHAT_URL = "https://api.openai.com/v1/chat/completions"

ENVELOPE_INSTRUCTIONS = (
    "Return a SINGLE JSON object with exactly two top-level keys: "
    '"results" (a JSON array of objects) and "confidence_score" (a number '
    "between 0 and 1 expressing your overall confidence in the response).\n"
    "The input data is ALREADY ranked, capped, and aggregated. Do NOT reorder "
    "it, do NOT add entities that are not present, and do NOT recompute or "
    "invent numbers. Reference entities only by the ids provided in the input "
    "(e.g. fips, route_id, destination_id, cluster_id). Quote figures verbatim. "
    "Your job is to interpret, explain, prioritize, diagnose, and recommend — "
    "never to calculate, sort, or cluster."
)


def _json_safe(value: Any) -> Any:
    """Coerce Decimal / nested containers so ``json.dumps`` never raises."""
    if isinstance(value, Decimal):
        return float(value)
    if isinstance(value, dict):
        return {k: _json_safe(v) for k, v in value.items()}
    if isinstance(value, (list, tuple)):
        return [_json_safe(v) for v in value]
    return value


def _validate_envelope(content: str) -> dict[str, Any] | None:
    """Parse + validate the ``{results, confidence_score}`` envelope."""
    try:
        data = json.loads(content)
    except (json.JSONDecodeError, TypeError):
        logger.warning("LLM response was not valid JSON")
        return None
    if not isinstance(data, dict):
        return None
    results = data.get("results")
    if not isinstance(results, list):
        logger.warning("LLM response missing list 'results'")
        return None
    try:
        confidence = float(data.get("confidence_score"))
    except (TypeError, ValueError):
        logger.warning("LLM response missing numeric 'confidence_score'")
        return None
    if not 0.0 <= confidence <= 1.0:
        logger.warning("LLM confidence_score out of range: %s", confidence)
        return None
    return {"results": results, "confidence_score": round(confidence, 4)}


def complete_json(
    *,
    system: str,
    payload: Any,
    model: str | None = None,
    temperature: float = 0.1,
    timeout: float = 30.0,
    stage: str | None = None,
    run_id: str | uuid.UUID | None = None,
) -> dict[str, Any] | None:
    """Call OpenAI and return the validated ``{results, confidence_score}`` dict.

    Returns ``None`` whenever the call cannot be completed or the response does
    not match the required envelope, so every caller can fall back to its
    deterministic rows without special-casing. Every outcome (incl. failures) is
    appended to the dedicated LLM call log via :func:`log_llm_call` with input,
    output, model, duration, and token usage.

    ``stage`` / ``run_id`` are used only for log attribution.
    """
    settings = get_settings()
    resolved_model = model or settings.llm_model
    full_system = f"{system.strip()}\n\n{ENVELOPE_INSTRUCTIONS}"

    if not settings.openai_api_key:
        log_llm_call(
            run_id=run_id, stage=stage, model=resolved_model, status="no_key",
            duration_ms=0, system=full_system, payload=payload,
        )
        return None

    body = {
        "model": resolved_model,
        "temperature": temperature,
        "response_format": {"type": "json_object"},
        "messages": [
            {"role": "system", "content": full_system},
            {"role": "user", "content": json.dumps(_json_safe(payload))},
        ],
    }
    started = time.monotonic()
    try:
        with httpx.Client(timeout=timeout) as client:
            resp = client.post(
                _OPENAI_CHAT_URL,
                headers={
                    "Authorization": f"Bearer {settings.openai_api_key}",
                    "Content-Type": "application/json",
                },
                json=body,
            )
        duration_ms = int((time.monotonic() - started) * 1000)
        if resp.status_code != 200:
            logger.warning("LLM call failed: HTTP %s", resp.status_code)
            log_llm_call(
                run_id=run_id, stage=stage, model=resolved_model, status="http_error",
                duration_ms=duration_ms, system=full_system, payload=payload,
                raw_output=resp.text[:2000], error=f"HTTP {resp.status_code}",
            )
            return None
        data = resp.json()
        usage = data.get("usage")
        content = (data["choices"][0]["message"]["content"] or "").strip()
    except Exception as exc:  # noqa: BLE001
        logger.exception("LLM call raised")
        log_llm_call(
            run_id=run_id, stage=stage, model=resolved_model, status="exception",
            duration_ms=int((time.monotonic() - started) * 1000),
            system=full_system, payload=payload, error=f"{type(exc).__name__}: {exc}",
        )
        return None

    parsed = _validate_envelope(content)
    log_llm_call(
        run_id=run_id, stage=stage, model=resolved_model,
        status="ok" if parsed is not None else "invalid_envelope",
        duration_ms=duration_ms, system=full_system, payload=payload,
        raw_output=content, parsed=parsed, usage=usage,
    )
    return parsed
