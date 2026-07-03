"""Tests for the shared LLM JSON-envelope validator."""

from app.services.llm_client import _validate_envelope


def test_valid_envelope() -> None:
    out = _validate_envelope('{"results": [{"fips": "20001"}], "confidence_score": 0.92}')
    assert out is not None
    assert out["confidence_score"] == 0.92
    assert out["results"] == [{"fips": "20001"}]


def test_empty_results_is_valid() -> None:
    out = _validate_envelope('{"results": [], "confidence_score": 0}')
    assert out == {"results": [], "confidence_score": 0.0}


def test_results_must_be_list() -> None:
    assert _validate_envelope('{"results": "nope", "confidence_score": 0.5}') is None


def test_confidence_out_of_range_rejected() -> None:
    assert _validate_envelope('{"results": [], "confidence_score": 1.2}') is None
    assert _validate_envelope('{"results": [], "confidence_score": -0.1}') is None


def test_missing_confidence_rejected() -> None:
    assert _validate_envelope('{"results": []}') is None


def test_malformed_json_rejected() -> None:
    assert _validate_envelope("not json") is None
    assert _validate_envelope('{"results": [],}') is None
