from __future__ import annotations

from typing import Annotated, Any

from fastapi import HTTPException, Query
from pydantic import BaseModel


class GapGeoScope(BaseModel):
    county_fips: str | None = None
    tract_geoid: str | None = None
    geoid: str | None = None

    @property
    def effective_county_fips(self) -> str | None:
        if self.geoid:
            return self.geoid[:5]
        if self.tract_geoid:
            return self.tract_geoid[:5]
        return self.county_fips

    @property
    def effective_tract_geoid(self) -> str | None:
        if self.geoid:
            return self.geoid[:11]
        return self.tract_geoid

    def is_active(self) -> bool:
        return bool(self.county_fips or self.tract_geoid or self.geoid)

    def tract_sql_clauses(self) -> tuple[list[str], dict[str, Any]]:
        clauses: list[str] = []
        params: dict[str, Any] = {}
        tract = self.effective_tract_geoid
        if tract is not None:
            clauses.append("metrics->>'geoid' = :scope_tract")
            params["scope_tract"] = tract
        elif self.county_fips is not None:
            clauses.append("metrics->>'county_fips' = :scope_county")
            params["scope_county"] = self.county_fips
        return clauses, params

    def block_group_sql_clauses(self) -> tuple[list[str], dict[str, Any]]:
        clauses: list[str] = []
        params: dict[str, Any] = {}
        if self.geoid is not None:
            clauses.append("geoid = :scope_bg")
            params["scope_bg"] = self.geoid
        elif self.tract_geoid is not None:
            clauses.append("LEFT(geoid, 11) = :scope_tract")
            params["scope_tract"] = self.tract_geoid
        elif self.county_fips is not None:
            clauses.append("LEFT(geoid, 5) = :scope_county")
            params["scope_county"] = self.county_fips
        return clauses, params


def gap_geo_scope_dep(
    county_fips: Annotated[
        str | None, Query(description="5-digit state+county FIPS.")
    ] = None,
    tract_geoid: Annotated[
        str | None, Query(description="11-digit tract GEOID.")
    ] = None,
    geoid: Annotated[
        str | None, Query(description="12-digit block-group GEOID.")
    ] = None,
) -> GapGeoScope:
    def _digits(name: str, value: str | None, length: int) -> str | None:
        if value is None:
            return None
        value = value.strip()
        if not value:
            return None
        if len(value) != length or not value.isdigit():
            raise HTTPException(
                status_code=400,
                detail=f"{name} must be {length} digits.",
            )
        return value

    county_fips = _digits("county_fips", county_fips, 5)
    tract_geoid = _digits("tract_geoid", tract_geoid, 11)
    geoid = _digits("geoid", geoid, 12)

    if geoid is not None:
        if tract_geoid is not None and geoid[:11] != tract_geoid:
            raise HTTPException(
                status_code=400,
                detail="geoid is not within tract_geoid.",
            )
        if county_fips is not None and geoid[:5] != county_fips:
            raise HTTPException(
                status_code=400,
                detail="geoid is not within county_fips.",
            )
    elif tract_geoid is not None:
        if county_fips is not None and tract_geoid[:5] != county_fips:
            raise HTTPException(
                status_code=400,
                detail="tract_geoid is not within county_fips.",
            )

    return GapGeoScope(county_fips=county_fips, tract_geoid=tract_geoid, geoid=geoid)
