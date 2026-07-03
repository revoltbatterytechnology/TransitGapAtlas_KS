"""State scoping for legacy runs (unset scope treated as Kansas PoC)."""

from app.services.state_scope import record_belongs_to_state, resolve_recorded_state_fips


def test_legacy_unset_scope_counts_as_kansas() -> None:
    assert resolve_recorded_state_fips() == "20"
    assert record_belongs_to_state(requested_state_fips="20")
    assert not record_belongs_to_state(requested_state_fips="29")


def test_explicit_state_wins_over_legacy_default() -> None:
    assert resolve_recorded_state_fips(params_state_fips="29") == "29"
    assert record_belongs_to_state(
        requested_state_fips="29",
        params_state_fips="29",
    )
    assert not record_belongs_to_state(
        requested_state_fips="20",
        params_state_fips="29",
    )


def test_column_state_used_for_analysis_runs() -> None:
    assert record_belongs_to_state(
        requested_state_fips="17",
        state_fips="17",
    )
    assert not record_belongs_to_state(
        requested_state_fips="20",
        state_fips="17",
    )
