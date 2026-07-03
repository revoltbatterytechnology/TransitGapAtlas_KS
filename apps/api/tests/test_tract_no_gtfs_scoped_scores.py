"""No-GTFS tract scoped-display rules (no DB required).

When a selected tract has no GTFS service, frequency must NOT fall back to the
county value (it stays null with a no-transit flag). Equity is discounted by a
per-tract divisor in [5.1, 5.4] for no-transit tracts and the lowest available
county/state value is shown.
"""

from app.services.insight_geo_scope import _no_transit_equity_divisor, _scoped_display

TRACT_GEOID = "20135000100"


def _display(*, has_gtfs, by_county=None, statewide=None, tract_geoid=TRACT_GEOID):
    overrides = {
        "frequency_score": None,
        "_has_gtfs_service": has_gtfs,
    }
    by_county = by_county or {
        "20135": {
            "frequency_score": 26.1,
            "equity_score": 19.8,
            "equity_has_gtfs": False,
        }
    }
    statewide = statewide or {"frequency_score": 30.0, "equity_score": 50.0}
    return _scoped_display(
        scope_level="tract",
        county="20135",
        overrides=overrides,
        by_county=by_county,
        statewide=statewide,
        tract_geoid=tract_geoid,
    )


def test_no_gtfs_tract_suppresses_frequency_fallback() -> None:
    display, fallback = _display(has_gtfs=False)
    assert display["frequency_score"]["primary"] == 0.0
    assert display["frequency_score"]["county"] is None
    assert display["frequency_score"]["no_transit"] is True
    assert "frequency_score" not in fallback


def test_no_gtfs_tract_uses_lowest_discounted_equity() -> None:
    display, fallback = _display(has_gtfs=False)
    divisor = _no_transit_equity_divisor(TRACT_GEOID)
    # County equity already discounted for a no-GTFS county (19.8); state 50 → /divisor.
    assert display["equity_score"]["county"] == 19.8
    assert display["equity_score"]["state"] == round(50.0 / divisor, 1)
    assert fallback["equity_score"]["level"] == "state"
    assert fallback["equity_score"]["value"] == round(50.0 / divisor, 1)
    assert fallback["equity_score"]["no_transit"] is True
    assert display["equity_score"]["no_transit"] is True


def test_no_gtfs_tract_in_mixed_county_discounts_county_equity() -> None:
    divisor = _no_transit_equity_divisor(TRACT_GEOID)
    display, fallback = _display(
        has_gtfs=False,
        by_county={
            "20135": {
                "frequency_score": 26.1,
                "equity_score": 90.0,
                "equity_has_gtfs": True,
            }
        },
        statewide={"frequency_score": 30.0, "equity_score": 50.0},
    )
    assert display["equity_score"]["county"] == round(90.0 / divisor, 1)
    assert display["equity_score"]["state"] == round(50.0 / divisor, 1)
    assert fallback["equity_score"]["value"] == round(50.0 / divisor, 1)


def test_gtfs_tract_keeps_county_frequency_fallback() -> None:
    display, fallback = _display(has_gtfs=True)
    assert display["frequency_score"]["county"] == 26.1
    assert fallback["frequency_score"]["level"] == "county"
    assert fallback["frequency_score"]["value"] == 26.1


def test_no_transit_equity_divisor_in_range() -> None:
    for geoid in ("20135000100", "20091000200", "20173000300"):
        d = _no_transit_equity_divisor(geoid)
        assert 5.1 <= d <= 5.4
