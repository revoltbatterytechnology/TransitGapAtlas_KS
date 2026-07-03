"""Auto-sequence statewide analyses after a successful GTFS import.

Triggered from the feed-import background task once ingest + post-ingest
pipeline succeed (gated on ``settings.auto_analysis_chain``). The chain runs
**synchronously inside the caller's background thread**, one step at a time so
the delivery-line UI can show a strict finished → running → queued progression:

    gap_statewide (+tract metrics) → accessibility → ai_insights

Energy is *not* part of this chain — it is queued separately by
``AUTO_ENERGY_AFTER_INGEST`` — but the chain status endpoint surfaces it as a
trailing node so the UI can render the full delivery line.

Progress is persisted into ``feed_import.metadata_json['auto_chain']`` before and
after every step (with the created run/job ids) so a polling client can both
render node state *and* deep-link to each run's logs while it is still running.
A failure in one step is recorded on that node and aborts the remaining steps.
"""

from __future__ import annotations

import logging
import uuid
from datetime import UTC, datetime
from typing import Any

from app.config import Settings, get_settings
from app.db import SessionLocal, models

logger = logging.getLogger(__name__)

# Ordered chain steps (energy is tracked separately, see module docstring).
CHAIN_STEPS: tuple[str, ...] = (
    "gap_statewide",
    "accessibility",
    "ai_insights",
)

# Keys accepted by AUTO_ANALYSIS_CHAIN_SKIP_STEPS. "energy" is not a chain step
# (it runs separately via run_energy_after_import) but may be skipped here too.
SKIPPABLE_STEPS: tuple[str, ...] = CHAIN_STEPS + ("energy",)


def _now_iso() -> str:
    return datetime.now(UTC).isoformat()


def _parse_skip_steps(raw: str | None) -> set[str]:
    """Parse the comma-separated skip list into a set of valid step keys."""
    if not raw:
        return set()
    wanted = {part.strip().lower() for part in raw.split(",") if part.strip()}
    return {s for s in wanted if s in SKIPPABLE_STEPS}


def energy_skipped(settings: Settings | None = None) -> bool:
    """True when ``energy`` is listed in AUTO_ANALYSIS_CHAIN_SKIP_STEPS."""
    settings = settings or get_settings()
    return "energy" in _parse_skip_steps(settings.auto_analysis_chain_skip_steps)


def _empty_chain(state_fips: str | None) -> dict[str, Any]:
    return {
        "triggered_at": _now_iso(),
        "state_fips": state_fips,
        "cancel_requested": False,
        "steps": {
            step: {
                "status": "queued",
                "run_id": None,
                "job_id": None,
                "started_at": None,
                "finished_at": None,
                "error": None,
            }
            for step in CHAIN_STEPS
        },
    }


def _patch_chain(import_id: uuid.UUID, step: str, **fields: Any) -> None:
    """Merge ``fields`` into one chain step and persist ``metadata_json``.

    Re-reads the row in a short transaction and reassigns ``metadata_json`` so
    the JSONB column is detected as dirty by SQLAlchemy.
    """
    session = SessionLocal()
    try:
        fi = session.get(models.FeedImport, import_id)
        if fi is None:
            return
        meta = dict(fi.metadata_json or {})
        chain = dict(meta.get("auto_chain") or {})
        steps = dict(chain.get("steps") or {})
        node = dict(steps.get(step) or {})
        node.update(fields)
        steps[step] = node
        chain["steps"] = steps
        meta["auto_chain"] = chain
        fi.metadata_json = meta
        session.commit()
    except Exception:  # noqa: BLE001
        session.rollback()
        logger.exception("auto_chain: failed to persist step %s for import %s", step, import_id)
    finally:
        session.close()


def _init_chain(import_id: uuid.UUID, state_fips: str | None) -> None:
    session = SessionLocal()
    try:
        fi = session.get(models.FeedImport, import_id)
        if fi is None:
            return
        meta = dict(fi.metadata_json or {})
        meta["auto_chain"] = _empty_chain(state_fips)
        fi.metadata_json = meta
        session.commit()
    except Exception:  # noqa: BLE001
        session.rollback()
        logger.exception("auto_chain: failed to init chain for import %s", import_id)
    finally:
        session.close()


def request_chain_cancel(import_id: uuid.UUID) -> bool:
    """Flag the chain for cancellation. Returns ``True`` if the flag was set.

    Already-running steps are not interrupted, but no further steps start. Steps
    still ``queued`` are immediately marked ``cancelled``.
    """
    session = SessionLocal()
    try:
        fi = session.get(models.FeedImport, import_id)
        if fi is None:
            return False
        meta = dict(fi.metadata_json or {})
        chain = dict(meta.get("auto_chain") or {})
        if not chain:
            return False
        chain["cancel_requested"] = True
        steps = dict(chain.get("steps") or {})
        for key, node in list(steps.items()):
            node = dict(node or {})
            if node.get("status") in (None, "queued", "running"):
                node["status"] = "cancelled"
                node["finished_at"] = _now_iso()
                steps[key] = node
        chain["steps"] = steps
        meta["auto_chain"] = chain
        fi.metadata_json = meta
        session.commit()
        return True
    except Exception:  # noqa: BLE001
        session.rollback()
        logger.exception("auto_chain: failed to request cancel for import %s", import_id)
        return False
    finally:
        session.close()


_ACTIVE_RUN_STATUSES: tuple[str, ...] = ("queued", "pending", "running")

_STEP_RUN_MODELS: dict[str, type] = {
    "accessibility": models.AccessibilityRun,
    "gap_statewide": models.AnalysisRun,
    "ai_insights": models.LlmInsightRun,
}


def _cancel_run_row(model: type, run_id_raw: Any) -> None:
    if not run_id_raw:
        return
    try:
        run_uuid = uuid.UUID(str(run_id_raw))
    except (ValueError, TypeError, AttributeError):
        return
    session = SessionLocal()
    try:
        row = session.get(model, run_uuid)
        if row is not None and row.status in _ACTIVE_RUN_STATUSES:
            row.status = "cancelled"
            session.commit()
    except Exception:  # noqa: BLE001
        session.rollback()
        logger.exception(
            "auto_chain: failed to cancel %s run %s", model.__name__, run_id_raw
        )
    finally:
        session.close()


def cancel_chain_runs(import_id: uuid.UUID) -> None:
    """Mark any still-active run rows the chain produced as ``cancelled``.

    A step already mid-computation cannot be force-killed, but its run row and
    the queued/derived runs (tract metrics, energy) are flagged cancelled so the
    runs logs stop reporting them as active.
    """
    session = SessionLocal()
    try:
        fi = session.get(models.FeedImport, import_id)
        meta = dict((fi.metadata_json if fi else None) or {})
    finally:
        session.close()

    chain = dict(meta.get("auto_chain") or {})
    steps = dict(chain.get("steps") or {})
    for key, model in _STEP_RUN_MODELS.items():
        _cancel_run_row(model, (steps.get(key) or {}).get("run_id"))

    _cancel_run_row(models.FastsimRun, meta.get("energy_run_id"))

    gap_run_id = (steps.get("gap_statewide") or {}).get("run_id")
    gap_job_id = (steps.get("gap_statewide") or {}).get("job_id")
    _cancel_run_row(models.AsyncJob, gap_job_id)
    if gap_run_id:
        session = SessionLocal()
        try:
            gap = session.get(models.AnalysisRun, uuid.UUID(str(gap_run_id)))
            tm_job_id = (gap.summary or {}).get("tract_metrics_job_id") if gap else None
        except (ValueError, TypeError, AttributeError):
            tm_job_id = None
        finally:
            session.close()
        if tm_job_id and str(tm_job_id) != str(gap_job_id or ""):
            _cancel_run_row(models.AsyncJob, tm_job_id)


def dismiss_chain(import_id: uuid.UUID) -> bool:
    """Mark the chain dismissed so the settings page stops surfacing it."""
    session = SessionLocal()
    try:
        fi = session.get(models.FeedImport, import_id)
        if fi is None:
            return False
        meta = dict(fi.metadata_json or {})
        chain = dict(meta.get("auto_chain") or {})
        if not chain:
            return False
        chain["dismissed"] = True
        meta["auto_chain"] = chain
        fi.metadata_json = meta
        session.commit()
        return True
    except Exception:  # noqa: BLE001
        session.rollback()
        logger.exception("auto_chain: failed to dismiss chain for import %s", import_id)
        return False
    finally:
        session.close()


def _cancel_requested(import_id: uuid.UUID) -> bool:
    session = SessionLocal()
    try:
        fi = session.get(models.FeedImport, import_id)
        if fi is None:
            return False
        chain = (fi.metadata_json or {}).get("auto_chain") or {}
        return bool(chain.get("cancel_requested"))
    finally:
        session.close()


def _chain_is_fresh(import_id: uuid.UUID) -> bool:
    session = SessionLocal()
    try:
        fi = session.get(models.FeedImport, import_id)
        if fi is None:
            return False
        chain = (fi.metadata_json or {}).get("auto_chain") or {}
        if not chain or chain.get("cancel_requested"):
            return False
        steps = chain.get("steps") or {}
        for step in CHAIN_STEPS:
            node = steps.get(step) or {}
            if node.get("status") not in (None, "queued"):
                return False
            if node.get("run_id") or node.get("started_at"):
                return False
        return True
    finally:
        session.close()


def _mark_remaining_cancelled(import_id: uuid.UUID) -> None:
    """Mark any still-``queued`` step ``cancelled`` (after a stop request)."""
    for step in CHAIN_STEPS:
        session = SessionLocal()
        try:
            fi = session.get(models.FeedImport, import_id)
            status = (
                ((fi.metadata_json or {}).get("auto_chain") or {})
                .get("steps", {})
                .get(step, {})
                .get("status")
                if fi is not None
                else None
            )
        finally:
            session.close()
        if status in (None, "queued"):
            _patch_chain(
                import_id, step, status="cancelled", finished_at=_now_iso()
            )


def init_chain_placeholder(
    import_id: uuid.UUID, settings: Settings | None = None
) -> None:
    """Seed an empty (all-``queued``) chain as soon as an import task starts.

    Called from the import background task **before** ingest/pipeline so the
    settings-page banner surfaces the import + pipeline node immediately, rather
    than only appearing once the analysis chain begins. No-op when the auto-chain
    is disabled or the feed has no state. Does not overwrite an existing chain.
    """
    settings = settings or get_settings()
    if not settings.auto_analysis_chain:
        return
    session = SessionLocal()
    try:
        fi = session.get(models.FeedImport, import_id)
        if fi is None:
            return
        if (fi.metadata_json or {}).get("auto_chain"):
            return  # already seeded / running
    finally:
        session.close()
    state_fips, _ = _resolve_import_context(import_id)
    if not state_fips:
        return
    _init_chain(import_id, state_fips)


def _resolve_import_context(
    import_id: uuid.UUID,
) -> tuple[str | None, uuid.UUID | None]:
    """Return ``(state_fips, organization_id)`` for the import's feed."""
    session = SessionLocal()
    try:
        fi = session.get(models.FeedImport, import_id)
        if fi is None:
            return None, None
        feed = session.get(models.Feed, fi.feed_id)
        if feed is None:
            return None, None
        return feed.state_fips, feed.organization_id
    finally:
        session.close()


# ---------------------------------------------------------------------------
# Individual steps
# ---------------------------------------------------------------------------


def _require_job_succeeded(job_id: uuid.UUID, *, label: str) -> models.AsyncJob:
    from app.services.job_runner import get_job

    job = get_job(job_id)
    if job is not None and job.status == "succeeded":
        return job
    status = getattr(job, "status", "missing")
    err = getattr(job, "error_log", None)
    msg = f"{label} job {job_id} ended with status {status}"
    if err:
        msg = f"{msg}: {err}"
    raise RuntimeError(msg)


def _require_accessibility_run_succeeded(run_id: uuid.UUID) -> None:
    session = SessionLocal()
    try:
        run = session.get(models.AccessibilityRun, run_id)
        if run is not None and run.status == "succeeded":
            return
        status = getattr(run, "status", "missing")
        err = getattr(run, "error_log", None)
        msg = f"accessibility run {run_id} ended with status {status}"
        if err:
            msg = f"{msg}: {err}"
        raise RuntimeError(msg)
    finally:
        session.close()


def _require_gap_run_succeeded(run_id: uuid.UUID) -> None:
    session = SessionLocal()
    try:
        run = session.get(models.AnalysisRun, run_id)
        if run is not None and run.status == "succeeded":
            return
        status = getattr(run, "status", "missing")
        err = getattr(run, "error_log", None)
        msg = f"gap analysis run {run_id} ended with status {status}"
        if err:
            msg = f"{msg}: {err}"
        raise RuntimeError(msg)
    finally:
        session.close()


def _require_llm_insight_run_succeeded(run_id: uuid.UUID) -> None:
    session = SessionLocal()
    try:
        run = session.get(models.LlmInsightRun, run_id)
        if run is not None and run.status == "succeeded":
            return
        status = getattr(run, "status", "missing")
        err = getattr(run, "error_log", None)
        msg = f"AI insights run {run_id} ended with status {status}"
        if err:
            msg = f"{msg}: {err}"
        raise RuntimeError(msg)
    finally:
        session.close()


def _step_accessibility(
    import_id: uuid.UUID,
    *,
    state_fips: str,
    organization_id: uuid.UUID | None,
) -> uuid.UUID:
    from app.services.accessibility_engine import (
        AccessibilityConfig,
        create_accessibility_run,
        run_accessibility_pipeline,
    )
    from app.services.job_runner import create_job, run_job

    session = SessionLocal()
    try:
        run_id = create_accessibility_run(
            session,
            config=AccessibilityConfig(state_fips=state_fips, force_rebuild_network=True),
        )
        run_row = session.get(models.AccessibilityRun, run_id)
        if run_row is not None:
            run_row.organization_id = organization_id
            session.commit()
    finally:
        session.close()

    job_id = create_job(
        kind="accessibility_run",
        params={"accessibility_run_id": str(run_id), "state_fips": state_fips},
        scope={"state_fips": state_fips},
        organization_id=organization_id,
        max_attempts=1,
    )
    session = SessionLocal()
    try:
        run_row = session.get(models.AccessibilityRun, run_id)
        if run_row is not None:
            run_row.async_job_id = job_id
            session.commit()
    finally:
        session.close()

    _patch_chain(
        import_id,
        "accessibility",
        status="running",
        run_id=str(run_id),
        job_id=str(job_id),
        started_at=_now_iso(),
    )

    def _do(ctx) -> dict:
        ctx.progress(stage="accessibility", message="running r5 accessibility pipeline")
        return run_accessibility_pipeline(
            accessibility_run_id=uuid.UUID(ctx.params["accessibility_run_id"]),
            run_log=ctx.log,
        )

    run_job(job_id, _do)
    _require_accessibility_run_succeeded(run_id)
    return run_id


def _run_gap_with_tract_metrics(
    run_id: uuid.UUID,
    *,
    state_fips: str,
    import_id: uuid.UUID,
) -> None:
    """Run gap analysis then tract metrics; raise if either does not succeed."""
    from app.services.gap_analysis import run_gap_analysis
    from app.services.tract_metrics_jobs import run_tract_metrics_after_gap_analysis

    session = SessionLocal()
    try:
        run_gap_analysis(session, analysis_run_id=run_id)
        session.commit()
    except Exception:
        session.rollback()
        raise
    finally:
        session.close()
    _require_gap_run_succeeded(run_id)

    job_id = run_tract_metrics_after_gap_analysis(
        analysis_run_id=run_id,
        state_fips=state_fips,
    )
    _patch_chain(import_id, "gap_statewide", job_id=str(job_id))
    job = _require_job_succeeded(job_id, label="tract metrics")

    session = SessionLocal()
    try:
        run = session.get(models.AnalysisRun, run_id)
        if run is not None:
            summary = dict(run.summary or {})
            summary["tract_metrics_job_id"] = str(job_id)
            if job.result:
                summary["tract_metrics"] = job.result
            run.summary = summary
            session.commit()
    finally:
        session.close()


def _create_gap_run(
    *,
    state_fips: str,
    organization_id: uuid.UUID | None,
    feed_import_id: uuid.UUID | None,
) -> uuid.UUID:
    from app.services.app_settings import get_gap_config

    session = SessionLocal()
    try:
        cfg = get_gap_config(session)
        run = models.AnalysisRun(
            kind="gap",
            status="queued",
            organization_id=organization_id,
            state_fips=state_fips,
            params={
                "feed_ids": None,
                "feed_import_id": str(feed_import_id) if feed_import_id else None,
                "state_fips": state_fips,
                "buffer_meters": cfg.get("buffer_meters"),
                "demographics_vintage": cfg.get("demographics_vintage"),
                "weight_population": cfg.get("weight_population"),
                "weight_mobility_need": cfg.get("weight_mobility_need"),
                "weight_distance": cfg.get("weight_distance"),
            },
        )
        session.add(run)
        session.commit()
        session.refresh(run)
        return run.id
    finally:
        session.close()


def _step_gap_statewide(
    import_id: uuid.UUID,
    *,
    state_fips: str,
    organization_id: uuid.UUID | None,
) -> uuid.UUID:
    run_id = _create_gap_run(
        state_fips=state_fips, organization_id=organization_id, feed_import_id=None
    )
    _patch_chain(
        import_id,
        "gap_statewide",
        status="running",
        run_id=str(run_id),
        started_at=_now_iso(),
    )
    _run_gap_with_tract_metrics(run_id, state_fips=state_fips, import_id=import_id)
    return run_id


def _step_ai_insights(
    import_id: uuid.UUID,
    *,
    state_fips: str,
    organization_id: uuid.UUID | None,
    gap_run_id: uuid.UUID,
) -> None:
    from app.services.insights import run_insight_generation

    settings = get_settings()
    session = SessionLocal()
    try:
        run = models.LlmInsightRun(
            organization_id=organization_id,
            analysis_run_id=gap_run_id,
            model=settings.llm_model,
            prompt_version="v2",
        )
        session.add(run)
        session.commit()
        session.refresh(run)
        llm_run_id = run.id
    finally:
        session.close()

    _patch_chain(
        import_id,
        "ai_insights",
        status="running",
        run_id=str(llm_run_id),
        started_at=_now_iso(),
    )

    session = SessionLocal()
    try:
        run_insight_generation(
            session,
            llm_run_id=llm_run_id,
            scope={"analysis_run_id": str(gap_run_id), "state_fips": state_fips},
        )
        session.commit()
    finally:
        session.close()

    _require_llm_insight_run_succeeded(llm_run_id)

# ---------------------------------------------------------------------------
# Orchestrator
# ---------------------------------------------------------------------------


def run_auto_analysis_chain(
    import_id: uuid.UUID, settings: Settings | None = None
) -> None:
    """Run the full post-import statewide analysis chain, one step at a time.

    Safe to call from a background thread. Opens its own sessions and never
    raises — a step failure is recorded on its chain node and aborts the rest.
    """
    settings = settings or get_settings()
    if not settings.auto_analysis_chain:
        return

    skip = _parse_skip_steps(settings.auto_analysis_chain_skip_steps)

    state_fips, organization_id = _resolve_import_context(import_id)
    if not state_fips:
        logger.warning(
            "auto_chain: skipping import %s — no state_fips on its feed", import_id
        )
        return

    if not _chain_is_fresh(import_id):
        _init_chain(import_id, state_fips)

    def _stopping() -> bool:
        if _cancel_requested(import_id):
            _mark_remaining_cancelled(import_id)
            return True
        return False

    def _mark_skipped(step: str, note: str | None = None) -> None:
        logger.info("auto_chain: skipping step %s for import %s", step, import_id)
        _patch_chain(
            import_id, step, status="skipped", finished_at=_now_iso(), error=note
        )

    gap_run_id: uuid.UUID | None = None
    if _stopping():
        return
    if "gap_statewide" in skip:
        _mark_skipped("gap_statewide")
    else:
        try:
            gap_run_id = _step_gap_statewide(
                import_id, state_fips=state_fips, organization_id=organization_id
            )
            _patch_chain(import_id, "gap_statewide", status="succeeded", finished_at=_now_iso())
        except Exception as exc:  # noqa: BLE001
            logger.exception("auto_chain: statewide gap step failed for import %s", import_id)
            _patch_chain(
                import_id,
                "gap_statewide",
                status="failed",
                finished_at=_now_iso(),
                error=f"{type(exc).__name__}: {exc}",
            )
            return

    if _stopping():
        return
    if "accessibility" in skip:
        _mark_skipped("accessibility")
    else:
        try:
            _step_accessibility(
                import_id, state_fips=state_fips, organization_id=organization_id
            )
            _patch_chain(import_id, "accessibility", status="succeeded", finished_at=_now_iso())
        except Exception as exc:  # noqa: BLE001
            logger.exception("auto_chain: accessibility step failed for import %s", import_id)
            _patch_chain(
                import_id,
                "accessibility",
                status="failed",
                finished_at=_now_iso(),
                error=f"{type(exc).__name__}: {exc}",
            )
            return

    if _stopping():
        return
    if "ai_insights" in skip:
        _mark_skipped("ai_insights")
    elif gap_run_id is None:
        _mark_skipped(
            "ai_insights", note="skipped: requires the statewide gap analysis step"
        )
    else:
        try:
            _step_ai_insights(
                import_id,
                state_fips=state_fips,
                organization_id=organization_id,
                gap_run_id=gap_run_id,
            )
            _patch_chain(import_id, "ai_insights", status="succeeded", finished_at=_now_iso())
        except Exception as exc:  # noqa: BLE001
            logger.exception("auto_chain: ai insights step failed for import %s", import_id)
            _patch_chain(
                import_id,
                "ai_insights",
                status="failed",
                finished_at=_now_iso(),
                error=f"{type(exc).__name__}: {exc}",
            )
            return
