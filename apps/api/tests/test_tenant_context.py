"""Unit tests for PoC tenant context helpers."""

from __future__ import annotations

import uuid

from app.services.tenant_context import organization_filter_clause


def test_organization_filter_clause_empty_when_unset() -> None:
    sql, params = organization_filter_clause(None)
    assert sql == ""
    assert params == {}


def test_organization_filter_clause_scopes_to_org() -> None:
    org_id = uuid.uuid4()
    sql, params = organization_filter_clause(org_id)
    assert "organization_id" in sql
    assert params["organization_id"] == org_id
