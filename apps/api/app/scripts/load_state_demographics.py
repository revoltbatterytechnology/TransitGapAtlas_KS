"""Load census tract boundaries + ACS5 indicators for any US state.

Generalized replacement for ``load_kansas_demographics.py``. Defaults to Kansas
(``state_fips=20``) for backwards compatibility. The same code path is invoked
from ``POST /census/ingest``.

Examples::

    docker compose exec api python -m app.scripts.load_state_demographics --state 20 --vintage 2022
    docker compose exec api python -m app.scripts.load_state_demographics --state MO --vintage 2022
"""

from __future__ import annotations

import argparse
import logging

from app.constants.us_states import DEFAULT_STATE_FIPS, find_state_by_code, find_state_by_fips
from app.services.census_ingest import census_ingest_log_path, ingest_state

logger = logging.getLogger(__name__)


def _resolve_state(raw: str) -> str:
    candidate = raw.strip()
    if candidate.isalpha() and len(candidate) == 2:
        state = find_state_by_code(candidate)
        if state is None:
            raise SystemExit(f"unknown state code: {raw!r}")
        return state.fips
    fips = candidate.zfill(2)
    if find_state_by_fips(fips) is None:
        raise SystemExit(f"unknown state_fips: {raw!r}")
    return fips


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--state",
        type=str,
        default=DEFAULT_STATE_FIPS,
        help="State FIPS (e.g. '20') or USPS code (e.g. 'KS'). Default: 20 (Kansas).",
    )
    parser.add_argument("--vintage", type=int, default=2022, help="ACS vintage year")
    parser.add_argument("--limit", type=int, default=None, help="Stop after N tracts (debug)")
    parser.add_argument("--no-overwrite", action="store_true", help="Skip existing rows instead of upserting")
    parser.add_argument(
        "--no-geometry",
        action="store_true",
        help="Skip writing tract geometry on update (faster indicator-only refresh)",
    )
    parser.add_argument("--dry-run", action="store_true", help="Count tracts/ACS hits without writing")
    parser.add_argument("--verbose", "-v", action="store_true", help="Log Census/ArcGIS response previews")
    args = parser.parse_args()

    logging.basicConfig(level="INFO")
    logging.getLogger("httpx").setLevel(logging.WARNING)

    state_fips = _resolve_state(args.state)
    state = find_state_by_fips(state_fips)
    state_label = f"{state.code} ({state.name})" if state else state_fips
    logger.info("loading %s demographics for vintage %s", state_label, args.vintage)

    stats = ingest_state(
        state_fips=state_fips,
        vintage=args.vintage,
        overwrite=not args.no_overwrite,
        include_geometry=not args.no_geometry,
        dry_run=args.dry_run,
        limit=args.limit,
        verbose=args.verbose,
    )
    logger.info(
        "done: counties=%s tracts=%s block_groups=%s indicators=%s warnings=%s dry_run=%s log=%s",
        stats.counties.total,
        stats.tracts.total,
        stats.block_groups.total,
        stats.indicators_loaded,
        stats.completeness_warnings,
        stats.dry_run,
        census_ingest_log_path(),
    )


if __name__ == "__main__":
    main()
