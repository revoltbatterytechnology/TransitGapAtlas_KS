from __future__ import annotations

from pydantic import BaseModel, Field


class CensusMobilityNeedStats(BaseModel):
    min: float | None = None
    max: float | None = None
    mean: float | None = None


class CensusSampleTract(BaseModel):
    geoid: str | None = None
    population: int | None = None
    mobility_need_score: float | None = None


class CensusVintageCounts(BaseModel):
    vintage: int
    geography_count: int
    indicator_count: int
    geographies_with_geometry: int


class CensusDbSummary(BaseModel):
    tract_count: int
    tracts_with_indicators: int
    total_population: int
    mobility_need_score: CensusMobilityNeedStats
    sample_tracts: list[CensusSampleTract] = Field(default_factory=list)


class CensusExpectedCounts(BaseModel):
    county: int | None = None
    tract: int | None = None
    block_group: int | None = None


class CensusCompletenessWarning(BaseModel):
    geo_type: str
    loaded: int
    expected: int | None = None
    message: str


class CountyDemographics(BaseModel):
    county_fips: str
    name: str | None = None
    state_fips: str | None = None
    vintage: int
    population: int | None = None
    households_total: int | None = None
    median_household_income: int | None = None
    pct_age_under_18: float | None = None
    pct_age_18_64: float | None = None
    pct_age_65_plus: float | None = None
    pct_below_poverty: float | None = None
    pct_no_vehicle: float | None = None
    mobility_need_score: float | None = None
    health_burden_score: float | None = None


class GeographyDemographics(BaseModel):
    geoid: str
    geo_type: str
    name: str | None = None
    state_fips: str | None = None
    vintage: int
    source: str = "acs5"
    population: int | None = None
    median_household_income: int | None = None
    pct_age_under_18: float | None = None
    pct_age_18_64: float | None = None
    pct_age_65_plus: float | None = None
    pct_no_vehicle: float | None = None
    pct_below_poverty: float | None = None
    mobility_need_score: float | None = None
    underserved_flag: bool | None = None
    raw: dict[str, int | None] = Field(default_factory=dict)


class CensusDbInfo(BaseModel):
    state_fips: str | None = None
    configured_acs_vintage: int
    latest_acs_vintage: int = 2024
    api_key_configured: bool
    geography_count: int
    geographies_with_geometry: int
    indicator_count: int
    census_areas_count: int
    available_vintages: list[int] = Field(default_factory=list)
    by_vintage: list[CensusVintageCounts]
    by_geo_type: dict[str, int]
    by_source: dict[str, int]
    summary_vintage: int
    summary: CensusDbSummary
    expected_counts: CensusExpectedCounts | None = None
    completeness_warnings: list[CensusCompletenessWarning] = Field(default_factory=list)
