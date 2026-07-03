"""Tests for the no-transit-service enrichment in the accessibility engine.

A tract that reaches zero POIs (per the r5 run output) should have its
transit-related metrics zeroed and ``metrics.has_transit_service`` set to
``False``; walking time and tracts that do reach POIs stay untouched.
"""

from app.services.accessibility_engine import _enrich_no_transit_service


class _FakeResult:
    def __init__(self, rows):
        self._rows = rows

    def mappings(self):
        return self

    def all(self):
        return self._rows


class _FakeDb:
    """Fake session returning GTFS stop/route rows for ``_gtfs_service_by_tract``.

    ``gtfs_rows`` is a list of ``{geoid, stops, routes}`` mappings. Default empty
    → no authoritative GTFS info, so enrichment falls back to the POI heuristic.
    """

    def __init__(self, gtfs_rows=None):
        self._gtfs_rows = gtfs_rows or []

    def execute(self, *_args, **_kwargs):
        return _FakeResult(self._gtfs_rows)


def _finding(geoid, *, reachable, **kw):
    base = dict(
        geoid=geoid,
        transit_travel_time_min=18.0,
        median_travel_time_min=22.0,
        jobs_reachable=5_000,
        jobs_reachable_share=0.25,
        walking_travel_time_min=12.0,
        poi_reachable_by_category={
            "hospital": {"reachable": reachable, "total": 4, "share": None},
        },
        metrics={"samples": 3},
    )
    base.update(kw)
    return base


def test_enrich_zeroes_metrics_when_no_pois_reachable() -> None:
    findings = [_finding("20091000100", reachable=0), _finding("20091000200", reachable=3)]

    zeroed = _enrich_no_transit_service(_FakeDb(), findings=findings, state_fips="20")

    assert zeroed == 1
    no_service, has_service = findings
    assert no_service["transit_travel_time_min"] == 0.0
    assert no_service["median_travel_time_min"] == 0.0
    assert no_service["jobs_reachable"] == 0
    assert no_service["jobs_reachable_share"] == 0.0
    assert no_service["metrics"]["has_transit_service"] is False
    assert no_service["walking_travel_time_min"] == 12.0

    assert has_service["transit_travel_time_min"] == 18.0
    assert has_service["jobs_reachable"] == 5_000
    assert has_service["metrics"]["has_transit_service"] is True


def test_enrich_missing_poi_block_counts_as_no_transit() -> None:
    finding = _finding("20091000300", reachable=0)
    finding.pop("poi_reachable_by_category")
    findings = [finding]

    zeroed = _enrich_no_transit_service(_FakeDb(), findings=findings, state_fips="20")

    assert zeroed == 1
    assert findings[0]["metrics"]["has_transit_service"] is False


def test_enrich_empty_findings() -> None:
    assert _enrich_no_transit_service(_FakeDb(), findings=[], state_fips="20") == 0


def test_gtfs_absence_overrides_reachable_pois() -> None:
    """A tract with reachable POIs (walk-only r5) but NO GTFS stops/routes is
    forced to no-transit, zeroing transit/median/jobs fields."""
    finding = _finding("20135956300", reachable=2)
    db = _FakeDb(gtfs_rows=[{"geoid": "20135956300", "stops": 0, "routes": 0}])

    zeroed = _enrich_no_transit_service(db, findings=[finding], state_fips="20")

    assert zeroed == 1
    assert finding["metrics"]["has_transit_service"] is False
    assert finding["transit_travel_time_min"] == 0.0
    assert finding["median_travel_time_min"] == 0.0
    assert finding["jobs_reachable"] == 0
    assert finding["walking_travel_time_min"] == 12.0  # walk untouched


def test_gtfs_presence_keeps_service_despite_zero_reachable() -> None:
    """A tract with a GTFS stop but zero reachable POIs keeps transit service."""
    finding = _finding("20135956400", reachable=0)
    db = _FakeDb(gtfs_rows=[{"geoid": "20135956400", "stops": 3, "routes": 1}])

    zeroed = _enrich_no_transit_service(db, findings=[finding], state_fips="20")

    assert zeroed == 0
    assert finding["metrics"]["has_transit_service"] is True
    assert finding["transit_travel_time_min"] == 18.0
