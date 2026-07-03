from functools import lru_cache

from pydantic import Field, field_validator
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    """Runtime configuration loaded from environment variables."""

    model_config = SettingsConfigDict(env_file=".env", extra="ignore")

    database_url: str = Field(
        default="postgresql+psycopg://transit:transit@db:5432/transit",
        alias="DATABASE_URL",
    )

    @field_validator("database_url", mode="before")
    @classmethod
    def normalize_database_url(cls, v: object) -> object:
        """Railway/Heroku-style URLs use postgres:// or postgresql://; SQLAlchemy+psycopg3 needs +psycopg."""
        if not isinstance(v, str):
            return v
        if v.startswith("postgres://"):
            return "postgresql+psycopg://" + v.removeprefix("postgres://")
        if v.startswith("postgresql://"):
            return "postgresql+psycopg://" + v.removeprefix("postgresql://")
        return v

    api_cors_origins: str = Field(default="http://localhost:3000", alias="API_CORS_ORIGINS")
    api_log_level: str = Field(default="info", alias="API_LOG_LEVEL")

    openai_api_key: str | None = Field(default=None, alias="OPENAI_API_KEY")
    anthropic_api_key: str | None = Field(default=None, alias="ANTHROPIC_API_KEY")
    llm_model: str = Field(default="gpt-4o-mini", alias="LLM_MODEL")
    # Per-stage models for the AI insight pipeline. Step 1 (executive narrative)
    # uses a cheaper model; steps 2-3 (analysis + interventions) use a stronger
    # one. Override per environment via the aliases below.
    llm_model_step1: str = Field(default="gpt-4o-mini", alias="LLM_MODEL_STEP1")
    llm_model_step2: str = Field(default="gpt-4o", alias="LLM_MODEL_STEP2")
    llm_model_step3: str = Field(default="gpt-4o", alias="LLM_MODEL_STEP3")
    llm_call_log_enabled: bool = Field(
        default=True,
        alias="LLM_CALL_LOG_ENABLED",
        description="Append every LLM call (input, output, model, time, tokens) to logs/llm_{run_id}.ndjson.",
    )

    data_dir: str = Field(default="/app/data", alias="DATA_DIR")

    gtfs_upload_max_bytes: int = Field(
        default=100 * 1024 * 1024,
        alias="GTFS_UPLOAD_MAX_BYTES",
        description="Max size for multipart GTFS ZIP uploads (stored under DATA_DIR/uploads).",
    )

    gtfs_ingest_stop_times_batch_size: int = Field(
        default=3000,
        alias="GTFS_INGEST_STOP_TIMES_BATCH_SIZE",
        ge=100,
        le=50_000,
        description="Rows per SQLAlchemy bulk batch for stop_times (smaller may smooth IO/WAL slightly on tiny Postgres SKUs).",
    )
    gtfs_ingest_batch_pause_seconds: float = Field(
        default=0.0,
        alias="GTFS_INGEST_BATCH_PAUSE_SECONDS",
        ge=0.0,
        le=60.0,
        description="Optional sleep after each stop_times batch to throttle load (e.g. 0.05 on constrained DB).",
    )
    gtfs_ingest_chunked_transactions: bool = Field(
        default=True,
        alias="GTFS_INGEST_CHUNKED_TRANSACTIONS",
        description=(
            "Commit GTFS ingest in short phases (after core tables, each N stop_times batches, "
            "shapes, audit) so one import does not hold a single huge transaction."
        ),
    )
    gtfs_ingest_commit_every_stop_time_batches: int = Field(
        default=1,
        alias="GTFS_INGEST_COMMIT_EVERY_STOP_TIME_BATCHES",
        ge=0,
        le=500,
        description=(
            "When chunked transactions are on: commit after this many stop_times bulk batches "
            "(1 = each batch). 0 = load all stop_times in one transaction before the shapes phase."
        ),
    )

    ingest_audit_external: bool = Field(default=True, alias="INGEST_AUDIT_EXTERNAL")
    census_api_key: str | None = Field(default=None, alias="CENSUS_API_KEY")
    census_acs_vintage: int = Field(default=2022, alias="CENSUS_ACS_VINTAGE")
    census_retain_source_payload: bool = Field(
        default=False, alias="CENSUS_RETAIN_SOURCE_PAYLOAD"
    )
    places_release_year: int = Field(default=2022, alias="PLACES_RELEASE_YEAR")

    fastsim_vehicle_resource: str = Field(
        default="2012_Ford_Fusion.yaml",
        alias="FASTSIM_VEHICLE_RESOURCE",
    )
    fastsim_diesel_vehicle: str = Field(
        default="fastsim_vehicles/example_40ft_diesel_transit_bus.yaml",
        alias="FASTSIM_DIESEL_VEHICLE",
    )
    fastsim_bev_vehicle: str = Field(
        default="fastsim_vehicles/example_40ft_battery_electric_transit_bus.yaml",
        alias="FASTSIM_BEV_VEHICLE",
    )
    fastsim_cycle_resource: str = Field(
        default="fastsim_cycles/octa_like_transit_bus.csv",
        alias="FASTSIM_CYCLE_RESOURCE",
    )
    pipeline_enabled: bool = Field(
        default=True,
        alias="PIPELINE_ENABLED",
        description="Post-GTFS pipeline only (normalize, semantic, PostGIS, route labeling). FASTSim is queued separately via POST /energy/runs.",
    )
    pipeline_fetch_external: bool = Field(default=True, alias="PIPELINE_FETCH_EXTERNAL")
    pipeline_detail_log: bool = Field(
        default=True,
        alias="PIPELINE_DETAIL_LOG",
        description="Append truncated I/O traces to logs/pipeline_detail_{import_id}.ndjson",
    )
    auto_energy_after_ingest: bool = Field(
        default=True,
        alias="AUTO_ENERGY_AFTER_INGEST",
        description=(
            "After a GTFS import + pipeline succeed, automatically queue a FASTSim energy "
            "run for the new feed_import_id. Set false to skip the auto-run."
        ),
    )
    auto_analysis_chain: bool = Field(
        default=True,
        alias="AUTO_ANALYSIS_CHAIN",
        description=(
            "After a GTFS import + pipeline succeed, automatically sequence the statewide "
            "analysis chain for the new feed_import: statewide gap analysis (with tract "
            "metrics), accessibility run, then statewide AI insights. The gap step "
            "includes tract metrics and only marks succeeded after both finish. Energy runs separately "
            "via AUTO_ENERGY_AFTER_INGEST. Set false to skip the auto-chain."
        ),
    )
    auto_analysis_chain_skip_steps: str = Field(
        default="",
        alias="AUTO_ANALYSIS_CHAIN_SKIP_STEPS",
        description=(
            "Comma-separated steps to skip (default empty = run all). Valid keys: "
            "accessibility, gap_statewide, ai_insights, energy. "
            "Skipped steps are marked 'skipped' and do not run. Note: ai_insights is "
            "auto-skipped if gap_statewide is skipped (it depends on the statewide gap run). "
            "gap_statewide includes tract metrics and only succeeds after both finish. "
            "'energy' skips the post-import FASTSim run (same effect as AUTO_ENERGY_AFTER_INGEST=false)."
        ),
    )
    routing_backend: str = Field(
        default="osrm_public",
        alias="ROUTING_BACKEND",
        description=(
            "Routing backend for GTFS shape synthesis. "
            "'osrm_public' uses the public router.project-osrm.org (PoC only); "
            "'osrm_self_hosted' targets ``OSRM_BASE_URL``."
        ),
    )
    osrm_base_url: str = Field(
        default="https://router.project-osrm.org",
        alias="OSRM_BASE_URL",
        description="Base URL for the OSRM routing service (public PoC default).",
    )
    shape_synthesis_enabled: bool = Field(
        default=True,
        alias="SHAPE_SYNTHESIS_ENABLED",
        description=(
            "When a GTFS import has no ``shapes.txt`` rows, synthesize shapes from stop "
            "sequences via the configured routing backend after ingest."
        ),
    )
    ingest_route_ai_classify: bool = Field(
        default=True,
        alias="INGEST_ROUTE_AI_CLASSIFY",
        description="Use OpenAI batched labels when OPENAI_API_KEY is set. Heuristic intracity/intercity is always written to routes.semantic.ai_route_market; set false to skip only the LLM calls.",
    )
    r5_data_dir: str | None = Field(
        default=None,
        alias="R5_DATA_DIR",
        description="Where r5py caches the merged GTFS + OSM TransportNetwork. Defaults to {DATA_DIR}/r5.",
    )
    r5_osm_pbf_path: str | None = Field(
        default=None,
        alias="R5_OSM_PBF_PATH",
        description=(
            "Path to the OpenStreetMap PBF extract used by r5py (e.g. Geofabrik "
            "kansas-latest.osm.pbf). When unset the router endpoints return 503."
        ),
    )
    r5_graph_build_on_ingest: bool = Field(
        default=False,
        alias="R5_GRAPH_BUILD_ON_INGEST",
        description=(
            "Legacy toggle; graph builds are manual via POST /routing/network/rebuild. "
            "When true, a successful GTFS import also queues an r5_graph_build job."
        ),
    )
    r5_default_departure: str = Field(
        default="2025-09-09T07:30:00",
        alias="R5_DEFAULT_DEPARTURE",
        description=(
            "ISO 8601 default departure timestamp (representative weekday AM peak). "
            "Overridable per request."
        ),
    )
    r5_departure_time_window_minutes: int = Field(
        default=60,
        alias="R5_DEPARTURE_TIME_WINDOW_MINUTES",
        ge=1,
        le=240,
        description="Default time window (minutes) handed to r5py.RegionalTask.departure_time_window.",
    )
    r5_max_time_minutes: int = Field(
        default=60,
        alias="R5_MAX_TIME_MINUTES",
        ge=5,
        le=240,
        description="Default upper bound for travel time in matrices/isochrones (minutes).",
    )
    r5_default_cutoffs_minutes: str = Field(
        default="30",
        alias="R5_DEFAULT_CUTOFFS_MINUTES",
        description="Comma-separated isochrone cutoff minutes used as the API default.",
    )
    r5_max_matrix_cells: int = Field(
        default=250_000,
        alias="R5_MAX_MATRIX_CELLS",
        ge=1_000,
        le=10_000_000,
        description="Upper cap on origins×destinations cells per matrix job (PoC safety guard).",
    )

    @property
    def cors_origin_list(self) -> list[str]:
        return [origin.strip() for origin in self.api_cors_origins.split(",") if origin.strip()]

    @property
    def r5_data_dir_resolved(self) -> str:
        if self.r5_data_dir:
            return self.r5_data_dir
        return f"{self.data_dir.rstrip('/')}/r5"

    @property
    def r5_default_cutoffs(self) -> list[int]:
        out: list[int] = []
        for token in (self.r5_default_cutoffs_minutes or "").split(","):
            token = token.strip()
            if not token:
                continue
            try:
                value = int(token)
            except ValueError:
                continue
            if value > 0:
                out.append(value)
        return sorted({v for v in out}) or [30]


@lru_cache
def get_settings() -> Settings:
    return Settings()
