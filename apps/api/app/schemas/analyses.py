from __future__ import annotations

import uuid
from datetime import datetime
from decimal import Decimal
from typing import Any

from pydantic import BaseModel, Field, field_validator, model_validator

from app.schemas.common import ORMModel


class GapAnalysisCreate(BaseModel):
    feed_ids: list[uuid.UUID] | None = Field(
        default=None,
        description="If omitted, analyse all active feeds in the org.",
    )
    feed_import_id: uuid.UUID | None = Field(
        default=None,
        description="Single feed import to scope the run to. Mutually exclusive with feed_ids.",
    )
    state_fips: str | None = Field(
        default=None,
        max_length=2,
        description="Optional state FIPS to limit tract analysis (defaults to all states).",
    )
    buffer_meters: float = Field(default=400.0, ge=50, le=5000)
    demographics_vintage: int = Field(default=2022, ge=2010, le=2030)
    taz_vintage: int | None = Field(
        default=None,
        ge=2000,
        le=2030,
        description="TAZ boundary vintage (disabled in gap pipeline pending KDOT data).",
    )
    weight_population: float = Field(default=0.55, ge=0.0, le=1.0)
    weight_mobility_need: float = Field(default=0.35, ge=0.0, le=1.0)
    weight_distance: float | None = Field(
        default=None,
        ge=0.0,
        le=1.0,
        description="Distance weight; remainder after pop+need if omitted.",
    )
    health_priority_enabled: bool = Field(
        default=False,
        description="When true, elevated CDC PLACES health burden can flag priority communities.",
    )
    health_priority_threshold: float = Field(
        default=0.35,
        ge=0.0,
        le=1.0,
        description="Minimum health_burden_score for priority community when enabled.",
    )

    @model_validator(mode="after")
    def normalize_weights(self) -> GapAnalysisCreate:
        w_pop = float(self.weight_population)
        w_need = float(self.weight_mobility_need)
        w_dist = (
            float(self.weight_distance)
            if self.weight_distance is not None
            else max(0.0, 1.0 - w_pop - w_need)
        )
        total = w_pop + w_need + w_dist
        if total <= 0:
            raise ValueError(
                "weight_population, weight_mobility_need, and weight_distance must sum to > 0."
            )
        self.weight_population = w_pop / total
        self.weight_mobility_need = w_need / total
        self.weight_distance = w_dist / total
        return self

    @model_validator(mode="after")
    def feed_scope_xor(self) -> GapAnalysisCreate:
        if self.feed_import_id is not None and self.feed_ids:
            raise ValueError(
                "Provide feed_ids OR feed_import_id, not both."
            )
        return self


class GapCountyAggregate(BaseModel):
    county_fips: str
    gap_count: int
    population_uncovered: int
    avg_score: float | None = None
    county_name: str | None = None
    population: int | None = None
    average_health_burden: float | None = None
    average_composite_need: float | None = None
    average_jobs_reachable_share: float | None = None
    jobs_density_per_capita: float | None = None


class TazGapSummary(BaseModel):
    gap_count: int = 0
    population_uncovered: int = 0
    average_score: float | None = None
    by_severity: dict[str, int] = Field(default_factory=dict)


class BlockGroupGapSummary(BaseModel):
    gap_count: int = 0
    covered_count: int = 0
    total_count: int = 0
    population_uncovered: int = 0
    average_score: float | None = None
    by_severity: dict[str, int] = Field(default_factory=dict)


class GapTopTract(BaseModel):
    geoid: str
    population_uncovered: int = 0
    score: float | None = None
    severity: str | None = None
    nearest_stop_km: float | None = None


class GapWeightsSnapshot(BaseModel):
    weight_population: float
    weight_mobility_need: float
    weight_distance: float


class GapAnalysisSummary(BaseModel):
    run_id: uuid.UUID
    status: str
    buffer_meters: float | None = None
    state_fips: str | None = None
    feed_import_id: uuid.UUID | None = None
    tract_count: int = 0
    county_count: int = 0
    covered_count: int = 0
    gap_count: int = 0
    population_uncovered: int = 0
    population_total: int = 0
    average_score: float | None = None
    by_severity: dict[str, int] = Field(default_factory=dict)
    counties: list[GapCountyAggregate] = Field(default_factory=list)
    block_groups: BlockGroupGapSummary | None = None
    block_group_count: int = 0
    weights: GapWeightsSnapshot | None = None
    top_tracts: list[GapTopTract] = Field(default_factory=list)
    taz: TazGapSummary | None = None


class AnalysisRunRead(ORMModel):
    id: uuid.UUID
    kind: str
    status: str
    params: dict[str, Any]
    summary: dict[str, Any]
    error_log: str | None
    started_at: datetime | None
    finished_at: datetime | None
    created_at: datetime


class EnergyRunCreate(BaseModel):
    feed_import_id: uuid.UUID | None = None
    feed_id: uuid.UUID | None = None
    vehicle_template_id: uuid.UUID | None = None
    route_ids: list[str] | None = None
    fastsim_cycle_resource: str | None = None
    fastsim_vehicle_specs: list[dict[str, str]] | None = None

    @model_validator(mode="after")
    def require_feed_scope(self) -> EnergyRunCreate:
        has_feed = self.feed_import_id is not None or self.feed_id is not None
        has_routes = bool(self.route_ids and any(str(x).strip() for x in self.route_ids))
        if not has_feed and not has_routes:
            raise ValueError(
                "Provide feed_import_id, feed_id, or a non-empty route_ids list "
                "(unique feed+import for those routes)."
            )
        return self


class EnergyRunRead(ORMModel):
    id: uuid.UUID
    feed_import_id: uuid.UUID | None = None
    vehicle_template_id: uuid.UUID | None = None
    status: str
    config_snapshot: dict[str, Any]
    error_log: str | None
    started_at: datetime | None
    finished_at: datetime | None
    created_at: datetime
    routes_count: int | None = None


class FastsimResourceFile(BaseModel):
    role: str
    configured: str
    path: str
    exists: bool


class FastsimVehicleSpecEntry(BaseModel):
    key: str
    vehicle_ref: str
    vehicle_ref_exists: bool


class FastsimResourcesRead(BaseModel):
    data_dir: str
    simulation_mode: str
    dual_spec_ready: bool
    files: list[FastsimResourceFile]
    vehicle_specs: list[FastsimVehicleSpecEntry]
    cycle_resource: str
    cycle_path: str
    cycle_exists: bool
    notes: list[str] = Field(default_factory=list)


class RouteEnergyResultRead(ORMModel):
    id: uuid.UUID
    fastsim_run_id: uuid.UUID
    feed_id: uuid.UUID
    feed_import_id: uuid.UUID | None = None
    route_pk: uuid.UUID | None = None
    route_id: str
    route_short_name: str | None = None
    route_long_name: str | None = None
    trip_count: int | None = None
    distance_km: float | None = None
    energy_kwh: float | None = None
    energy_per_km_kwh: float | None = None
    co2_kg: float | None = None
    raw_result: dict[str, Any]

    @field_validator("co2_kg", "energy_kwh", "energy_per_km_kwh", "distance_km", mode="before")
    @classmethod
    def decimal_to_float(cls, v: Any) -> Any:
        if v is None:
            return None
        if isinstance(v, Decimal):
            return float(v)
        return v


class FleetEnergyTotals(BaseModel):
    route_count: int = Field(ge=0)
    diesel_kwh_total: float | None = None
    bev_kwh_total: float | None = None


class PaginatedRouteEnergyResults(BaseModel):
    items: list[RouteEnergyResultRead]
    total: int = Field(ge=0)
    limit: int = Field(ge=1)
    offset: int = Field(ge=0)
    fastsim_run_id: uuid.UUID | None = Field(default=None)
    fleet_totals: FleetEnergyTotals | None = Field(default=None)


class InsightRead(ORMModel):
    id: uuid.UUID
    title: str
    body: str
    severity: str
    citations: dict[str, Any]
    created_at: datetime


class StudyAreaScope(BaseModel):
    """Optional study-area scope (city + radius) for KPI runs."""

    city_label: str | None = Field(default=None, max_length=200)
    center_lon: float | None = Field(default=None, ge=-180, le=180)
    center_lat: float | None = Field(default=None, ge=-90, le=90)
    radius_m: float | None = Field(default=None, ge=500, le=300_000)

    @model_validator(mode="after")
    def require_full_when_partial(self) -> StudyAreaScope:
        coords = (self.center_lon, self.center_lat, self.radius_m)
        if any(v is not None for v in coords) and not all(v is not None for v in coords):
            raise ValueError(
                "Provide center_lon, center_lat, and radius_m together, or leave all empty."
            )
        return self

    def is_set(self) -> bool:
        return (
            self.center_lon is not None
            and self.center_lat is not None
            and self.radius_m is not None
        )


class InsightScope(BaseModel):
    """Insight run scope: optional study area, optional feed filter, optional analysis link."""

    study_area: StudyAreaScope | None = None
    feed_ids: list[uuid.UUID] | None = None
    feed_import_id: uuid.UUID | None = None
    analysis_run_id: uuid.UUID | None = None
    state_fips: str | None = Field(
        default=None,
        max_length=2,
        description="Optional state FIPS used by AI1/AI4 to scope county rollups.",
    )

    @model_validator(mode="after")
    def feed_scope_xor(self) -> InsightScope:
        if self.feed_import_id is not None and self.feed_ids:
            raise ValueError(
                "Provide feed_ids OR feed_import_id, not both."
            )
        return self


class InsightConfig(BaseModel):
    """User-tunable inputs for KPI engine + anomaly thresholds.

    Bus-only Kansas PoC: hub stops are always those served by ``route_type = 3``
    (bus). No configurable route-type list or route_id allowlist.

    The default reachability budget is 30 minutes (the headline product
    "30-minute transit accessibility" metric). Connectivity uses the heuristic
    walk+transit straight-line proxy; schedule-aware r5 metrics live in the
    accessibility pipeline instead.
    """

    reachability_minutes: int = Field(default=90, ge=10, le=480)
    regional_city_population_min: int = Field(default=25_000, ge=1_000, le=10_000_000)
    walk_threshold_m: float = Field(default=800.0, ge=100, le=5_000)
    corridor_buffer_m: float = Field(
        default=1600.0,
        ge=100,
        le=5_000,
        description=(
            "Distance (m) used to build the service corridor and to score "
            "destination reachability from corridor-served route stops."
        ),
    )
    anomaly_shape_jump_m: float = Field(default=2_000.0, ge=100, le=50_000)
    anomaly_dwell_mad_threshold: float = Field(default=4.0, ge=1.0, le=20.0)
    fetch_census_api_probe: bool = Field(
        default=True,
        description="Issue a live diagnostic call to the Census ACS5 endpoint during the run; logged only.",
    )


class InsightCreate(BaseModel):
    """POST /insights/runs body."""

    scope: InsightScope | None = None
    config: InsightConfig | None = None
    include_anomalies: bool = True


class CategoryReachability(BaseModel):
    category: str
    total_count: int = Field(ge=0)
    reachable_count: int = Field(ge=0)
    reachable_share: float | None = None


class ScoreSet(BaseModel):
    """Numeric KPI snapshot persisted on LlmInsightRun.input_snapshot.

    Version 2 adds the unified ``performance_score`` (0-100 composite) and a
    ``performance_components`` breakdown so the dashboard can attribute the
    composite back to its underlying KPIs. The legacy six scores are kept for
    drill-down.
    """

    version: str = "kpi.v2"
    performance_score: float | None = None
    performance_components: dict[str, float | None] = Field(default_factory=dict)
    connectivity_score: float | None = None
    transit_connectivity_score: float | None = None
    connectivity_by_category: list[CategoryReachability] = Field(default_factory=list)
    need_score: float | None = None
    equity_score: float | None = None
    frequency_score: float | None = None
    travel_time_score: float | None = None
    transit_travel_time_score: float | None = None
    walking_travel_time_score: float | None = None
    accessibility_score: float | None = None
    coverage_score: float | None = None
    jobs_access_score: float | None = None
    routing_source: str | None = None
    details: dict[str, Any] = Field(default_factory=dict)


class AnomalyRead(ORMModel):
    id: uuid.UUID
    feed_import_id: uuid.UUID | None
    entity_type: str
    entity_id: str | None
    rule: str
    score: float | None
    severity: str
    details: dict[str, Any]
    detected_at: datetime


class AnomalyRunCreate(BaseModel):
    """POST /anomalies/scan body."""

    feed_import_id: uuid.UUID | None = None
    feed_id: uuid.UUID | None = None
    rules: list[str] | None = Field(
        default=None,
        description="Optional subset of rule ids to run; defaults to all registered rules.",
    )
    config: InsightConfig | None = None

    @model_validator(mode="after")
    def require_some_scope(self) -> AnomalyRunCreate:
        if self.feed_import_id is None and self.feed_id is None:
            raise ValueError("Provide feed_import_id or feed_id.")
        return self


class AnomalyRunResult(BaseModel):
    feed_import_id: uuid.UUID | None
    feed_id: uuid.UUID | None
    rules_run: list[str]
    counts_by_rule: dict[str, int]
    total: int
