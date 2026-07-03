export const API_BASE_URL =
  process.env.NEXT_PUBLIC_API_BASE_URL ?? "http://localhost:8000";

const ORG_STORAGE_KEY = "transit-organization-id";

function readStoredOrganizationId(): string | null {
  if (typeof window === "undefined") return null;
  try {
    return window.localStorage.getItem(ORG_STORAGE_KEY);
  } catch {
    return null;
  }
}

function tenantHeaders(init?: RequestInit): Headers {
  const headers = new Headers(init?.headers);
  const orgId = readStoredOrganizationId();
  if (orgId?.trim()) {
    headers.set("X-Organization-Id", orgId.trim());
  }
  return headers;
}

export function scopedPath(path: string, stateFips?: string | null): string {
  if (!stateFips?.trim()) return path;
  const [base, query = ""] = path.split("?");
  const params = new URLSearchParams(query);
  if (!params.has("state_fips")) {
    params.set("state_fips", stateFips.trim());
  }
  const qs = params.toString();
  return qs ? `${base}?${qs}` : base;
}

export function insightRunsApiUrl(
  limit: number,
  stateFips?: string | null,
): string {
  return `${API_BASE_URL}${scopedPath(`/insights/runs?limit=${limit}`, stateFips)}`;
}

/** SWR fetcher that applies tenant headers and accepts full API URLs or paths. */
export async function swrFetcher<T = unknown>(url: string): Promise<T> {
  const path = url.startsWith(API_BASE_URL)
    ? url.slice(API_BASE_URL.length)
    : url;
  return apiFetch<T>(path);
}

export async function apiFetch<T = unknown>(
  path: string,
  init?: RequestInit,
): Promise<T> {
  const headers = tenantHeaders(init);
  if (
    init?.body !== undefined &&
    init.body !== null &&
    !headers.has("Content-Type")
  ) {
    headers.set("Content-Type", "application/json");
  }
  const res = await fetch(`${API_BASE_URL}${path}`, {
    ...init,
    headers,
    cache: "no-store",
  });
  if (!res.ok) {
    const text = await res.text().catch(() => "");
    throw new Error(`API ${res.status} ${res.statusText}: ${text}`);
  }
  if (res.status === 204) {
    return undefined as T;
  }
  return res.json() as Promise<T>;
}

export async function apiPost<T = unknown>(
  path: string,
  body?: unknown,
  init?: RequestInit,
): Promise<T> {
  return apiFetch<T>(path, {
    ...init,
    method: "POST",
    body: body === undefined ? undefined : JSON.stringify(body),
  });
}

export async function apiDelete<T = unknown>(
  path: string,
  init?: RequestInit,
): Promise<T | undefined> {
  const headers = tenantHeaders(init);
  const res = await fetch(`${API_BASE_URL}${path}`, {
    ...init,
    headers,
    method: "DELETE",
    cache: "no-store",
  });
  if (!res.ok) {
    const text = await res.text().catch(() => "");
    throw new Error(`API ${res.status} ${res.statusText}: ${text}`);
  }
  if (res.status === 204) {
    return undefined as T;
  }
  return res.json() as Promise<T>;
}

export async function reloadFeedImport(
  importId: string,
  scope: "pipeline" | "gtfs",
): Promise<{ import_id: string; scope: string; status: string }> {
  const q = new URLSearchParams({ scope });
  return apiFetch(`/feeds/imports/${importId}/reload?${q}`, {
    method: "POST",
  });
}

export type AgencyRow = {
  id: string;
  name: string;
  gtfs_agency_id: string | null;
  feed_id: string | null;
  data_source: string | null;
  source_date_note?: string | null;
  download_date_note?: string | null;
  catalog_url?: string | null;
  route_count?: number;
  metadata_json: Record<string, unknown>;
  created_at?: string;
  updated_at?: string;
};

export type FeedRow = {
  id: string;
  name: string;
  short_name: string | null;
  is_active: boolean;
  gtfs_url?: string | null;
  route_count?: number;
  latest_import_status?: string | null;
  latest_import_id?: string | null;
  latest_import_at?: string | null;
};

export type AgencyGeoCard = {
  id: string;
  name: string;
  gtfs_agency_id: string | null;
  feed_id: string | null;
  feed_import_id: string;
  census_year: number;
  route_count: number;
  counties_served: string[];
  tracts_served: string[];
  latest_import_status: string | null;
  computed_at: string;
  cache_hit: boolean;
  feed_info: {
    feed_version?: string | null;
    feed_publisher_name?: string | null;
    feed_publisher_url?: string | null;
    feed_lang?: string | null;
    feed_start_date?: string | null;
    feed_end_date?: string | null;
  } | null;
};

/** Full feed record from `GET /feeds` / `POST /feeds`. */
export type AgencyFeed = {
  id: string;
  name: string;
  short_name: string | null;
  gtfs_url: string | null;
  is_active: boolean;
  created_at: string;
};

export type FeedImport = {
  id: string;
  feed_id: string;
  source_uri: string | null;
  storage_uri: string | null;
  checksum: string | null;
  status: string;
  error_log: string | null;
  feed_start_date: string | null;
  feed_end_date: string | null;
  metadata_json: Record<string, unknown>;
  imported_at: string | null;
  created_at: string;
};

export type FeedImportListItem = FeedImport & {
  feed_name: string;
  routes_count?: number;
  stops_count?: number;
  shapes_count?: number;
  agencies?: AgencyImportSummary[];
};

export type AgencyImportSummary = {
  id: string;
  name: string;
  gtfs_agency_id: string | null;
  feed_id: string | null;
  data_source: string | null;
  route_count: number;
};

export function fetchImportAgencies(
  feedImportId: string,
): Promise<AgencyImportSummary[]> {
  return apiFetch(`/feeds/imports/${feedImportId}/agencies`);
}

export type ImportChainNodeStatus =
  | "queued"
  | "running"
  | "succeeded"
  | "failed"
  | "cancelled"
  | "skipped";

export type ImportChainNode = {
  key: string;
  label: string;
  status: ImportChainNodeStatus;
  run_id: string | null;
  job_id?: string | null;
  started_at?: string | null;
  finished_at?: string | null;
  error?: string | null;
};

export type ImportChainStatus = {
  import_id: string;
  feed_name: string | null;
  import_status: string;
  started: boolean;
  active: boolean;
  dismissed: boolean;
  triggered_at: string | null;
  nodes: ImportChainNode[];
};

export function fetchImportChain(
  feedImportId: string,
): Promise<ImportChainStatus> {
  return apiFetch(`/feeds/imports/${feedImportId}/chain`);
}

export function stopImportChain(
  feedImportId: string,
): Promise<ImportChainStatus> {
  return apiFetch(`/feeds/imports/${feedImportId}/chain/stop`, {
    method: "POST",
  });
}

export function dismissImportChain(
  feedImportId: string,
): Promise<ImportChainStatus> {
  return apiFetch(`/feeds/imports/${feedImportId}/chain/dismiss`, {
    method: "POST",
  });
}

/** Most recent non-dismissed chain for the current state, or null. */
export function fetchActiveImportChain(
  stateFips?: string | null,
): Promise<ImportChainStatus | null> {
  return apiFetch(scopedPath("/feeds/imports/active-chain", stateFips));
}

export type LogReadResponse = {
  log_kind: string;
  feed_import_id: string | null;
  run_id?: string | null;
  file: string;
  offset: number;
  limit: number;
  count: number;
  entries: Record<string, unknown>[];
};

export async function fetchImportLogs(
  feedImportId: string,
  logKind: "pipeline" | "pipeline_detail",
  limit = 400,
): Promise<LogReadResponse | null> {
  const qs = new URLSearchParams({
    log_kind: logKind,
    feed_import_id: feedImportId,
    limit: String(limit),
  });
  const res = await fetch(`${API_BASE_URL}/logs/read?${qs}`, {
    cache: "no-store",
  });
  if (res.status === 404) return null;
  if (!res.ok) {
    const t = await res.text().catch(() => "");
    throw new Error(`API ${res.status}: ${t}`);
  }
  return res.json() as Promise<LogReadResponse>;
}

export type FastsimResourceFile = {
  role: string;
  configured: string;
  path: string;
  exists: boolean;
};

export type FastsimVehicleSpecEntry = {
  key: string;
  vehicle_ref: string;
  vehicle_ref_exists: boolean;
};

export type FastsimResources = {
  data_dir: string;
  simulation_mode: string;
  dual_spec_ready: boolean;
  files: FastsimResourceFile[];
  vehicle_specs: FastsimVehicleSpecEntry[];
  cycle_resource: string;
  cycle_path: string;
  cycle_exists: boolean;
  notes: string[];
};

export async function fetchFastsimResources(): Promise<FastsimResources> {
  return apiFetch("/energy/fastsim-resources");
}

export async function fetchEnergyLogs(
  runId: string,
  limit = 400,
): Promise<LogReadResponse | null> {
  const qs = new URLSearchParams({
    log_kind: "energy",
    run_id: runId,
    limit: String(limit),
  });
  const res = await fetch(`${API_BASE_URL}/logs/read?${qs}`, {
    cache: "no-store",
  });
  if (res.status === 404) return null;
  if (!res.ok) {
    const t = await res.text().catch(() => "");
    throw new Error(`API ${res.status}: ${t}`);
  }
  return res.json() as Promise<LogReadResponse>;
}

export async function fetchAnalysisLogs(
  runId: string,
  logKind: "insights" | "gap_analysis",
  limit = 400,
): Promise<LogReadResponse | null> {
  const qs = new URLSearchParams({
    log_kind: logKind,
    run_id: runId,
    limit: String(limit),
  });
  const res = await fetch(`${API_BASE_URL}/logs/read?${qs}`, {
    cache: "no-store",
  });
  if (res.status === 404) return null;
  if (!res.ok) {
    const t = await res.text().catch(() => "");
    throw new Error(`API ${res.status}: ${t}`);
  }
  return res.json() as Promise<LogReadResponse>;
}

export type AgencyCatalogEntry = {
  id: string;
  name: string;
  data_source: string | null;
  source_date_note: string | null;
  download_date_note: string | null;
  catalog_url: string | null;
  feed_id: string | null;
  gtfs_agency_id?: string | null;
  route_count?: number;
  metadata_json: Record<string, unknown>;
  created_at: string;
  updated_at: string;
};

export function fetchAgencies(params?: {
  stateFips?: string;
  feedId?: string;
}): Promise<AgencyRow[]> {
  const qs = new URLSearchParams();
  if (params?.stateFips) qs.set("state_fips", params.stateFips);
  if (params?.feedId) qs.set("feed_id", params.feedId);
  const suffix = qs.toString();
  return apiFetch(`/agencies${suffix ? `?${suffix}` : ""}`);
}

export function fetchAgenciesGeo(params: {
  feedImportId: string;
  censusYear: number;
  stateFips?: string;
  countyFips?: string;
  tractGeoid?: string;
}): Promise<AgencyGeoCard[]> {
  const qs = new URLSearchParams({
    feed_import_id: params.feedImportId,
    census_year: String(params.censusYear),
  });
  if (params.stateFips) qs.set("state_fips", params.stateFips);
  if (params.countyFips) qs.set("county_fips", params.countyFips);
  if (params.tractGeoid) qs.set("tract_geoid", params.tractGeoid);
  return apiFetch(`/agencies/geo?${qs.toString()}`);
}

export type GeoJSONFeature = {
  type: "Feature";
  id?: string | number;
  geometry: GeoJSON.Geometry | null;
  properties: Record<string, unknown>;
};

export type FeatureCollection = {
  type: "FeatureCollection";
  features: GeoJSONFeature[];
};

export type AnalysisRun = {
  id: string;
  kind: string;
  status: string;
  params: Record<string, unknown>;
  summary: Record<string, unknown>;
  error_log: string | null;
  started_at: string | null;
  finished_at: string | null;
  created_at: string;
};

export type GapCountyAggregate = {
  county_fips: string;
  gap_count: number;
  population_uncovered: number;
  avg_score: number | null;
  county_name?: string | null;
  population?: number | null;
  average_health_burden?: number | null;
  average_composite_need?: number | null;
  average_jobs_reachable_share?: number | null;
  jobs_density_per_capita?: number | null;
};

export type CountyInsight = {
  id: string;
  title: string;
  body: string;
  severity: string;
  county_fips: string | null;
  county_name: string | null;
  state_fips: string | null;
  metrics: Record<string, unknown>;
  created_at: string | null;
};

export function fetchCountyInsights(
  runId: string,
  options?: { countyFips?: string; tractGeoid?: string },
): Promise<CountyInsight[]> {
  const params = new URLSearchParams();
  if (options?.countyFips) params.set("county_fips", options.countyFips);
  if (options?.tractGeoid) params.set("tract_geoid", options.tractGeoid);
  const qs = params.toString();
  return apiFetch(
    `/insights/runs/${encodeURIComponent(runId)}/counties${qs ? `?${qs}` : ""}`,
  );
}

export function fetchCountyRecommendations(
  runId: string,
  options: { countyFips: string },
): Promise<Insight[]> {
  const params = new URLSearchParams({
    limit: "50",
    llm_run_id: runId,
    module: "step3",
    county_fips: options.countyFips.padStart(5, "0"),
  });
  return apiFetch(`/insights?${params.toString()}`);
}

export type BlockGroupGapSummary = {
  gap_count: number;
  covered_count: number;
  total_count: number;
  population_uncovered: number;
  average_score: number | null;
  by_severity: Record<string, number>;
};

export type GapWeightsSnapshot = {
  weight_population: number;
  weight_mobility_need: number;
  weight_distance: number;
};

export type GapTopTract = {
  geoid: string;
  population_uncovered: number;
  score: number | null;
  severity: string | null;
  nearest_stop_km: number | null;
};

export type GapAnalysisSummary = {
  run_id: string;
  status: string;
  buffer_meters: number | null;
  state_fips: string | null;
  feed_import_id: string | null;
  tract_count: number;
  county_count?: number;
  covered_count: number;
  gap_count: number;
  population_uncovered: number;
  population_total: number;
  average_score: number | null;
  by_severity: Record<string, number>;
  counties: GapCountyAggregate[];
  block_groups?: BlockGroupGapSummary | null;
  block_group_count?: number;
  weights?: GapWeightsSnapshot | null;
  top_tracts?: GapTopTract[];
};

export type GapHexFeature = {
  type: "Feature";
  geometry: GeoJSON.Geometry | null;
  properties: {
    gap_count: number;
    population_uncovered: number;
    avg_score: number | null;
  };
};

export type GapHexCollection = {
  type: "FeatureCollection";
  features: GapHexFeature[];
  metadata?: { cell_meters?: number; note?: string };
};

export type TazCollection = FeatureCollection & {
  metadata?: {
    state_fips?: string;
    vintage?: number | null;
    count?: number;
    limit?: number;
  };
};

export function fetchTazGeojson(params: {
  state_fips?: string;
  bbox?: string;
  vintage?: number;
  limit?: number;
}): Promise<TazCollection> {
  const qs = new URLSearchParams();
  if (params.state_fips) qs.set("state_fips", params.state_fips);
  if (params.bbox) qs.set("bbox", params.bbox);
  if (params.vintage != null) qs.set("vintage", String(params.vintage));
  if (params.limit != null) qs.set("limit", String(params.limit));
  const q = qs.toString();
  return apiFetch<TazCollection>(`/geographies/taz${q ? `?${q}` : ""}`);
}

export type TazSummaryRow = {
  state_fips: string;
  vintage: number;
  source: string;
  count: number;
};

export type TazIngestAccepted = {
  job_id: string;
  status: string;
  state_fips: string;
  vintage: number;
};

export function fetchTazSummary(): Promise<{ rows: TazSummaryRow[] }> {
  return apiFetch("/geographies/taz/summary");
}

export function triggerTazIngest(body: {
  state_fips?: string;
  vintage?: number;
}): Promise<TazIngestAccepted> {
  return apiPost("/geographies/taz/ingest", body);
}

export type CensusVintageCounts = {
  vintage: number;
  geography_count: number;
  indicator_count: number;
  geographies_with_geometry: number;
};

export type CensusDbSummary = {
  tract_count: number;
  tracts_with_indicators: number;
  total_population: number;
  mobility_need_score: {
    min: number | null;
    max: number | null;
    mean: number | null;
  };
  sample_tracts: Array<{
    geoid: string | null;
    population: number | null;
    mobility_need_score: number | null;
  }>;
};

export type CensusDbInfo = {
  configured_acs_vintage: number;
  latest_acs_vintage?: number;
  api_key_configured: boolean;
  geography_count: number;
  geographies_with_geometry: number;
  indicator_count: number;
  census_areas_count: number;
  available_vintages?: number[];
  by_vintage: CensusVintageCounts[];
  by_geo_type: Record<string, number>;
  by_source: Record<string, number>;
  summary_vintage: number;
  summary: CensusDbSummary;
  expected_counts?: {
    county: number | null;
    tract: number | null;
    block_group: number | null;
  } | null;
  completeness_warnings?: Array<{
    geo_type: string;
    loaded: number;
    expected: number | null;
    message: string;
  }>;
};

export type CountyDemographics = {
  county_fips: string;
  name: string | null;
  state_fips: string | null;
  vintage: number;
  population: number | null;
  households_total: number | null;
  median_household_income: number | null;
  pct_age_under_18: number | null;
  pct_age_18_64: number | null;
  pct_age_65_plus: number | null;
  pct_below_poverty: number | null;
  pct_no_vehicle: number | null;
  mobility_need_score: number | null;
  health_burden_score: number | null;
};

export type GeographyDemographics = {
  geoid: string;
  geo_type: string;
  name: string | null;
  state_fips: string | null;
  vintage: number;
  source: string;
  population: number | null;
  median_household_income: number | null;
  pct_age_under_18: number | null;
  pct_age_18_64: number | null;
  pct_age_65_plus: number | null;
  pct_no_vehicle: number | null;
  pct_below_poverty: number | null;
  mobility_need_score: number | null;
  underserved_flag: boolean | null;
  raw: Record<string, number | null>;
};

export function fetchCountyDemographics(
  countyFips: string,
  vintage?: number,
): Promise<CountyDemographics> {
  const qs =
    vintage != null ? `?vintage=${encodeURIComponent(String(vintage))}` : "";
  return apiFetch(`/census/counties/${encodeURIComponent(countyFips)}${qs}`);
}

export function fetchGeographyDemographics(
  geoid: string,
  options?: {
    vintage?: number;
    geoType?: "tract" | "block group";
    stateFips?: string;
  },
): Promise<GeographyDemographics> {
  const params = new URLSearchParams();
  if (options?.vintage != null) {
    params.set("vintage", String(options.vintage));
  }
  if (options?.geoType != null) {
    params.set("geo_type", options.geoType);
  }
  if (options?.stateFips) {
    params.set("state_fips", options.stateFips);
  }
  const qs = params.toString();
  return apiFetch(
    `/census/geographies/${encodeURIComponent(geoid)}${qs ? `?${qs}` : ""}`,
  );
}

export function fetchCensusInfo(
  stateFips: string,
  vintage?: number,
): Promise<CensusDbInfo> {
  const params = new URLSearchParams({ state_fips: stateFips });
  if (vintage != null) params.set("vintage", String(vintage));
  return apiFetch(`/census?${params}`);
}

export type TractProfile = {
  geoid: string;
  name: string | null;
  state_fips: string;
  gap: Record<string, unknown> | null;
  demographics: { source: Record<string, unknown>; derived: Record<string, unknown> };
  health: { source: Record<string, unknown>; derived: Record<string, unknown> };
  operational: { source: Record<string, unknown>; derived: Record<string, unknown> };
  energy: { routes: Array<Record<string, unknown>> };
  ai_analysis: { insights: unknown[] };
};

export function fetchTractProfile(
  geoid: string,
  options: {
    stateFips: string;
    analysisRunId?: string;
    accessibilityRunId?: string;
    demographicsVintage?: number;
  },
): Promise<TractProfile> {
  const params = new URLSearchParams({ state_fips: options.stateFips });
  if (options.analysisRunId) params.set("analysis_run_id", options.analysisRunId);
  if (options.accessibilityRunId) {
    params.set("accessibility_run_id", options.accessibilityRunId);
  }
  if (options.demographicsVintage != null) {
    params.set("demographics_vintage", String(options.demographicsVintage));
  }
  return apiFetch(`/tracts/${encodeURIComponent(geoid)}/profile?${params}`);
}

export type EmploymentSummary = {
  rows: number;
  total_jobs: number;
  state_count: number;
  latest_vintage: number | null;
  with_centroid: number;
  by_state: Array<Record<string, unknown>>;
};

export function fetchEmploymentSummary(stateFips: string): Promise<EmploymentSummary> {
  return apiFetch(scopedPath(`/employment/summary?state_fips=${stateFips}`, stateFips));
}

export function triggerEmploymentIngest(body: {
  state_fips: string;
  vintage?: number;
  geo_type?: string;
}): Promise<{ job_id: string; status: string; state_fips: string; vintage: number }> {
  return apiPost("/employment/ingest", body);
}

export type PlacesInfo = {
  state_fips: string;
  indicator_count: number;
  tract_count: number;
  latest_release_year: number | null;
};

export function fetchPlacesInfo(stateFips: string): Promise<PlacesInfo> {
  return apiFetch(`/places/info?state_fips=${encodeURIComponent(stateFips)}`);
}

export function triggerPlacesIngest(body: {
  state_fips: string;
  release_year?: number;
}): Promise<{ job_id: string; status: string; state_fips: string; release_year: number }> {
  return apiPost("/places/ingest", body);
}

export function triggerAccessibilityRun(body: {
  state_fips: string;
  cutoff_min?: number;
  ensure_employment?: boolean;
}): Promise<{ run_id: string; job_id: string; status: string }> {
  return apiPost("/accessibility/runs", body);
}

export type AccessibilityRunDeleteResult = {
  job_id: string | null;
  run_id: string | null;
  findings_deleted: number;
  isochrones_deleted: number;
  tract_metrics_deleted: number;
  runs_deleted: number;
};

export async function deleteAccessibilityIngestJob(
  jobId: string,
): Promise<AccessibilityRunDeleteResult> {
  const result = await apiDelete<AccessibilityRunDeleteResult>(
    `/accessibility/ingest/jobs/${jobId}`,
  );
  if (!result) {
    throw new Error("Delete accessibility job returned no response body");
  }
  return result;
}

export type EmploymentIngestJobDeleteResult = {
  job_id: string;
  rows_deleted: number;
};

export async function deleteEmploymentIngestJob(
  jobId: string,
): Promise<EmploymentIngestJobDeleteResult> {
  const result = await apiDelete<EmploymentIngestJobDeleteResult>(
    `/employment/ingest/runs/${jobId}`,
  );
  if (!result) {
    throw new Error("Delete employment ingest job returned no response body");
  }
  return result;
}

export type TractMetricsJobDeleteResult = {
  job_id: string;
  rows_deleted: number;
};

export async function deleteTractMetricsComputeJob(
  jobId: string,
): Promise<TractMetricsJobDeleteResult> {
  const result = await apiDelete<TractMetricsJobDeleteResult>(
    `/tract-metrics/runs/${jobId}`,
  );
  if (!result) {
    throw new Error("Delete tract metrics job returned no response body");
  }
  return result;
}

export type PlacesIngestJobDeleteResult = {
  job_id: string;
  indicators_deleted: number;
};

export async function deletePlacesIngestJob(
  jobId: string,
): Promise<PlacesIngestJobDeleteResult> {
  const result = await apiDelete<PlacesIngestJobDeleteResult>(
    `/places/ingest/runs/${jobId}`,
  );
  if (!result) {
    throw new Error("Delete PLACES ingest job returned no response body");
  }
  return result;
}

export function triggerTractMetricsCompute(body: {
  state_fips: string;
  analysis_run_id: string;
  accessibility_run_id?: string;
}): Promise<{ job_id: string; status: string }> {
  return apiPost("/tract-metrics/compute", body);
}

export function fetchCensusChoropleth(
  stateFips: string,
  metric = "population_density",
  options?: { vintage?: number; geoType?: "tract" | "county" },
): Promise<FeatureCollection> {
  const params = new URLSearchParams({
    state_fips: stateFips,
    metric,
  });
  if (options?.vintage != null) {
    params.set("vintage", String(options.vintage));
  }
  if (options?.geoType) params.set("geo_type", options.geoType);
  return apiFetch(`/census/choropleth?${params}`);
}

export type CensusIngestAccepted = {
  job_id: string;
  status: string;
  state_fips: string;
  vintage: number;
};

export function triggerCensusIngest(body?: {
  state_fips?: string;
  vintage?: number;
  overwrite?: boolean;
  include_geometry?: boolean;
  dry_run?: boolean;
}): Promise<CensusIngestAccepted> {
  return apiPost("/census/ingest", body ?? {});
}

export type CensusIngestJobDeleteResult = {
  job_id: string;
  data_purged: boolean;
  purged_vintage: number | null;
  indicators_deleted: number;
  geographies_deleted: number;
  health_reanchored: number;
};

export async function deleteCensusIngestJob(
  jobId: string,
  options?: { purgeData?: boolean },
): Promise<CensusIngestJobDeleteResult> {
  const qs = options?.purgeData ? "?purge_data=true" : "";
  const result = await apiDelete<CensusIngestJobDeleteResult>(
    `/census/ingest/runs/${jobId}${qs}`,
  );
  if (!result) {
    throw new Error("Delete census ingest job returned no response body");
  }
  return result;
}

export type ServiceHealthItem = {
  id: string;
  label: string;
  status: "ok" | "degraded" | "unavailable" | "not_configured" | string;
  detail?: string | null;
  counts?: Record<string, number | boolean | null>;
};

export type ServicesHealthResponse = {
  api_status: string;
  postgis: string | null;
  census_acs_vintage: number;
  census_api_key_configured: boolean;
  services: ServiceHealthItem[];
};

export function fetchServicesHealth(): Promise<ServicesHealthResponse> {
  return apiFetch("/health/services");
}

export type AsyncJob = {
  id: string;
  kind: string;
  status: string;
  params: Record<string, unknown>;
  scope: Record<string, unknown>;
  progress: Record<string, unknown>;
  result: Record<string, unknown>;
  error_log: string | null;
  started_at: string | null;
  finished_at: string | null;
  created_at: string;
};

export function listJobs(params?: {
  kind?: string;
  status?: string;
  state_fips?: string;
  limit?: number;
}): Promise<AsyncJob[]> {
  const qs = new URLSearchParams();
  if (params?.kind) qs.set("kind", params.kind);
  if (params?.status) qs.set("status", params.status);
  if (params?.state_fips) qs.set("state_fips", params.state_fips);
  if (params?.limit != null) qs.set("limit", String(params.limit));
  const q = qs.toString();
  return apiFetch(`/jobs${q ? `?${q}` : ""}`);
}

export type EnergyRun = {
  id: string;
  feed_import_id: string | null;
  vehicle_template_id: string | null;
  status: string;
  config_snapshot: Record<string, unknown>;
  error_log: string | null;
  started_at: string | null;
  finished_at: string | null;
  created_at: string;
  routes_count?: number | null;
};

export type RouteEnergyResultRow = {
  id: string;
  fastsim_run_id: string;
  feed_id: string;
  feed_import_id: string | null;
  route_pk: string | null;
  route_id: string;
  route_short_name: string | null;
  route_long_name: string | null;
  trip_count: number | null;
  distance_km: number | null;
  energy_kwh: number | null;
  energy_per_km_kwh: number | null;
  co2_kg: number | null;
  raw_result: Record<string, unknown>;
};

export type FleetEnergyTotals = {
  route_count: number;
  diesel_kwh_total: number | null;
  bev_kwh_total: number | null;
};

export type PaginatedEnergyResults = {
  items: RouteEnergyResultRow[];
  total: number;
  limit: number;
  offset: number;
  fastsim_run_id: string | null;
  fleet_totals?: FleetEnergyTotals | null;
};

export type EnergySpec = {
  key: string;
  drivetrain?: string;
  energy_kwh?: number;
  energy_per_km_kwh?: number;
  co2_kg?: number;
  vehicle_ref?: string;
  cycle_resource?: string;
  /** Terminal energy from FASTSim baseline run (J) */
  energy_joules?: number;
  baseline_energy_joules?: number;
  baseline_cycle_distance_m?: number;
  scale_vs_baseline?: number;
  fastsim?: boolean;
};

export type EnergyRawResult = {
  fastsim?: boolean;
  placeholder?: boolean;
  cycle_resource?: string;
  co2_kg_per_kwh?: number;
  primary_spec_key?: string;
  specs?: Record<string, EnergySpec>;
};

function asNumber(v: unknown): number | undefined {
  if (typeof v === "number" && Number.isFinite(v)) return v;
  if (typeof v === "string") {
    const n = Number(v);
    return Number.isFinite(n) ? n : undefined;
  }
  return undefined;
}

function asString(v: unknown): string | undefined {
  return typeof v === "string" && v.length > 0 ? v : undefined;
}

function asBool(v: unknown): boolean | undefined {
  if (typeof v === "boolean") return v;
  return undefined;
}

export function readEnergySpec(
  raw: Record<string, unknown> | null | undefined,
  key: string,
): EnergySpec | null {
  if (!raw) return null;
  const specs = (raw as EnergyRawResult).specs;
  if (!specs || typeof specs !== "object") return null;
  const entry = specs[key];
  if (!entry || typeof entry !== "object") return null;
  const o = entry as Record<string, unknown>;
  return {
    key,
    drivetrain: asString(o.drivetrain),
    energy_kwh: asNumber(o.energy_kwh),
    energy_per_km_kwh: asNumber(o.energy_per_km_kwh),
    co2_kg: asNumber(o.co2_kg),
    vehicle_ref: asString(o.vehicle_ref),
    cycle_resource: asString(o.cycle_resource),
    energy_joules: asNumber(o.energy_joules),
    baseline_energy_joules: asNumber(o.baseline_energy_joules),
    baseline_cycle_distance_m: asNumber(o.baseline_cycle_distance_m),
    scale_vs_baseline: asNumber(o.scale_vs_baseline),
    fastsim: asBool(o.fastsim),
  };
}

export type BevVsDieselRouteComparison = {
  delta_kwh: number;
  pct_less_vs_diesel: number;
};

export function compareBevVsDieselRoute(
  dieselKwh: number | null | undefined,
  bevKwh: number | null | undefined,
): BevVsDieselRouteComparison | null {
  if (dieselKwh == null || bevKwh == null) return null;
  if (!Number.isFinite(dieselKwh) || !Number.isFinite(bevKwh)) return null;
  if (dieselKwh <= 0) return null;
  const delta_kwh = dieselKwh - bevKwh;
  const pct_less_vs_diesel = (100 * delta_kwh) / dieselKwh;
  return { delta_kwh, pct_less_vs_diesel };
}

export function readCycleLabel(
  raw: Record<string, unknown> | null | undefined,
): string | null {
  if (!raw) return null;
  const top = asString((raw as EnergyRawResult).cycle_resource);
  const specs = (raw as EnergyRawResult).specs ?? {};
  const fallback = Object.values(specs).find((s) => s?.cycle_resource)
    ?.cycle_resource;
  const ref = top ?? asString(fallback);
  if (!ref) return null;
  const base = ref.split("/").pop() ?? ref;
  return base.replace(/\.(csv|ya?ml|json)$/i, "");
}

export type Insight = {
  id: string;
  title: string;
  body: string;
  severity: string;
  citations: Record<string, unknown>;
  created_at: string;
};

export type StudyAreaScope = {
  city_label: string | null;
  center_lon: number | null;
  center_lat: number | null;
  radius_m: number | null;
};

export type InsightScope = {
  study_area?: StudyAreaScope | null;
  feed_ids?: string[] | null;
  feed_import_id?: string | null;
  analysis_run_id?: string | null;
  state_fips?: string | null;
};

export type InsightConfig = {
  reachability_minutes: number;
  regional_city_population_min: number;
  walk_threshold_m: number;
  corridor_buffer_m: number;
  anomaly_shape_jump_m: number;
  anomaly_dwell_mad_threshold: number;
  fetch_census_api_probe: boolean;
};

export const DEFAULT_INSIGHT_CONFIG: InsightConfig = {
  reachability_minutes: 90,
  regional_city_population_min: 25000,
  walk_threshold_m: 800,
  corridor_buffer_m: 1600,
  anomaly_shape_jump_m: 2000,
  anomaly_dwell_mad_threshold: 4.0,
  fetch_census_api_probe: true,
};

export type GapAnalysisConfig = {
  city_label: string | null;
  center_lon: number | null;
  center_lat: number | null;
  radius_m: number | null;
  walk_threshold_m: number;
  route_corridor_width_m: number;
  buffer_meters: number;
  demographics_vintage: number;
  weight_population: number;
  weight_mobility_need: number;
  weight_distance: number | null;
};

export const DEFAULT_GAP_ANALYSIS_CONFIG: GapAnalysisConfig = {
  city_label: null,
  center_lon: null,
  center_lat: null,
  radius_m: null,
  walk_threshold_m: 800,
  route_corridor_width_m: 600,
  buffer_meters: 400,
  demographics_vintage: 2022,
  weight_population: 0.55,
  weight_mobility_need: 0.35,
  weight_distance: null,
};

export type GapGeoScope = {
  county_fips?: string | null;
  tract_geoid?: string | null;
  geoid?: string | null;
};

export function appendGapScope(qs: URLSearchParams, scope?: GapGeoScope): void {
  if (scope?.geoid) qs.set("geoid", scope.geoid);
  else if (scope?.tract_geoid) qs.set("tract_geoid", scope.tract_geoid);
  else if (scope?.county_fips) qs.set("county_fips", scope.county_fips);
}

export function fetchBlockGroupGaps(
  runId: string,
  params?: {
    severity?: string[];
    scope?: GapGeoScope;
    score_min?: number;
    limit?: number;
  },
): Promise<FeatureCollection> {
  const qs = new URLSearchParams();
  for (const s of params?.severity ?? []) qs.append("severity", s);
  appendGapScope(qs, params?.scope);
  if (params?.score_min != null && params.score_min > 0) {
    qs.set("score_min", String(params.score_min));
  }
  if (params?.limit != null) qs.set("limit", String(params.limit));
  const q = qs.toString();
  return apiFetch<FeatureCollection>(
    `/analyses/${runId}/gaps/block_groups${q ? `?${q}` : ""}`,
  );
}

export function fetchGapAnalysisSummary(
  runId: string,
  scope?: GapGeoScope,
): Promise<GapAnalysisSummary> {
  const qs = new URLSearchParams();
  appendGapScope(qs, scope);
  const q = qs.toString();
  return apiFetch<GapAnalysisSummary>(
    `/analyses/${runId}/summary${q ? `?${q}` : ""}`,
  );
}

export type CategoryReachability = {
  category: string;
  total_count: number;
  reachable_count: number;
  reachable_share: number | null;
};

export type ScoreSet = {
  version: string;
  connectivity_score: number | null;
  transit_connectivity_score: number | null;
  connectivity_by_category: CategoryReachability[];
  need_score: number | null;
  equity_score: number | null;
  frequency_score: number | null;
  travel_time_score: number | null;
  transit_travel_time_score: number | null;
  walking_travel_time_score: number | null;
  accessibility_score: number | null;
  details: Record<string, unknown>;
};

export type CensusSummary = {
  tract_count: number;
  tracts_with_indicators: number;
  total_population: number;
  mobility_need_score?: {
    min: number | null;
    max: number | null;
    mean: number | null;
  };
  sample_tracts?: Array<{
    geoid: string | null;
    population: number | null;
    mobility_need_score: number | null;
  }>;
};

export type UnreachableDestination = {
  id: string;
  type: string;
  name: string | null;
  lat: number;
  lon: number;
  metadata?: Record<string, unknown>;
};

export type CountyPlanningCoverage = {
  county_fips: string;
  score: number;
  raw_score: number;
  reachable_count: number;
  total_count: number;
  reachable_share: number | null;
  by_category: Record<string, number>;
  reachable_destinations?: UnreachableDestination[];
  unreachable_destinations: UnreachableDestination[];
};

export type CountyCriticalCoverage = {
  county_fips: string;
  coverage_score: number | null;
  reachable_count: number;
  total_count: number;
  scope_total_count?: number;
  in_corridor_count?: number;
  unreachable_count?: number;
  unreachable_in_corridor_count?: number;
  by_type: Record<string, number>;
  reachable?: UnreachableDestination[];
  unreachable: UnreachableDestination[];
  unreachable_in_corridor?: UnreachableDestination[];
};

export type ServiceCorridorCoverage = {
  planning?: {
    score: number | null;
    reachable_count: number;
    total_count: number;
    reachable_share: number | null;
    by_category?: Record<string, number>;
    reachable_destinations?: UnreachableDestination[];
    unreachable_destinations?: UnreachableDestination[];
    by_county?: CountyPlanningCoverage[];
    delta_vs_prev: number | null;
  };
  critical_infrastructure?: {
    coverage_score: number | null;
    reachable_count: number;
    total_count: number;
    scope_total_count?: number;
    in_corridor_count?: number;
    unreachable_count?: number;
    unreachable_in_corridor_count?: number;
    by_type?: Record<string, number>;
    reachable?: UnreachableDestination[];
    unreachable?: UnreachableDestination[];
    unreachable_in_corridor?: UnreachableDestination[];
    by_county?: CountyCriticalCoverage[];
  };
  corridor_meta?: {
    buffer_m: number;
    corridor_area_km2: number | null;
    destinations_in_corridor: number;
    critical_in_corridor: number;
  };
};

export type InsightRunDetail = {
  id: string;
  analysis_run_id: string | null;
  model: string;
  prompt_version: string;
  status: string;
  input_snapshot: {
    scope?: InsightScope;
    config?: InsightConfig;
    scores?: ScoreSet;
    gap_summary?: Record<string, unknown>;
    anomaly_summary?: Record<string, unknown>;
    destinations?: {
      from_cache?: boolean;
      endpoint?: string | null;
      error?: string | null;
      counts?: Record<string, number>;
    };
    census?: {
      vintage?: number;
      summary?: CensusSummary;
      api_probe?: Record<string, unknown> | null;
    };
    hub_definition?: string;
    service_corridor_coverage?: ServiceCorridorCoverage;
  } | null;
  error_log: string | null;
  created_at: string | null;
  finished_at: string | null;
};

export type ConnectivityHistoryPoint = {
  run_id: string;
  created_at: string | null;
  official_score: number | null;
  planning_score: number | null;
};

export type InsightRunScores = {
  run_id: string;
  status: string;
  scope: InsightScope;
  scores?: ScoreSet & {
    performance_score?: number | null;
    performance_components?: Record<string, number | null>;
  };
  is_scoped?: boolean;
  scope_level?: "state" | "county" | "tract";
  /** Score dimensions actually recomputed for the active geography; every other
   * dimension in `scores` is a statewide fallback value. */
  scoped_dims?: string[];
  fallback_dims?: Record<
    string,
    { level: "county" | "state"; value: number | null; no_transit?: boolean }
  >;
  display_values?: Record<
    string,
    {
      primary?: number | null;
      primary_level?: "tract" | "county" | "state" | null;
      tract?: number | null;
      county?: number | null;
      state?: number | null;
      no_transit?: boolean;
    }
  >;
  /** False when the selected tract has no GTFS stops/routes (no transit service). */
  has_gtfs_service?: boolean;
  geo_scope?: { county_fips?: string | null; tract_geoid?: string | null };
  connectivity: {
    score: number | null;
    by_category: Record<string, number>;
    connectivity_by_category: CategoryReachability[];
    source: "osm_travel_time";
  };
  service_corridor_coverage: {
    planning: {
      score: number | null;
      reachable_count: number;
      total_count: number;
      in_corridor_count?: number | null;
      unreachable_count?: number | null;
      reachable_share: number | null;
      by_category?: Record<string, number>;
      reachable_destinations?: UnreachableDestination[];
      unreachable_destinations?: UnreachableDestination[];
      delta_vs_prev: number | null;
      source: "service_corridor";
    };
    critical_infrastructure: {
      coverage_score: number | null;
      reachable_count: number;
      total_count: number;
      scope_total_count?: number | null;
      in_corridor_count?: number | null;
      unreachable_count?: number | null;
      unreachable_in_corridor_count?: number | null;
      by_type?: Record<string, number>;
      reachable?: UnreachableDestination[];
      unreachable?: UnreachableDestination[];
      unreachable_in_corridor?: UnreachableDestination[];
      source: "service_corridor";
    };
    corridor_meta?: ServiceCorridorCoverage["corridor_meta"];
  } | null;
  connectivity_history: ConnectivityHistoryPoint[];
};

export type DestinationsIngestSource =
  | "cms_hospitals"
  | "osm_universities"
  | "osm_planning"
  | "osm_emergency"
  | "osm_health_social";

export type DestinationsIngestAccepted = {
  job_id: string;
  status: string;
  state_fips: string;
};

export type JobLogsResponse = {
  job_id: string;
  lines: string[];
};

export type CriticalInfrastructureSummary = {
  state_fips: string;
  county_fips?: string | null;
  total: number;
  by_type: Record<string, number>;
};

export type CriticalInfrastructureCoverage = {
  state_fips: string;
  county_fips?: string | null;
  coverage_score: number | null;
  reachable_count: number;
  total_count: number;
  scope_total_count: number;
  unreachable_count: number;
  by_type: Record<string, number>;
  reachable: UnreachableDestination[];
  unreachable: UnreachableDestination[];
  source: "live";
};

export type DestinationsSummary = {
  state_fips: string;
  county_fips?: string | null;
  total: number;
  by_type: Record<string, number>;
};

export type DestinationRow = {
  id: string;
  type: string;
  name: string | null;
  lat: number;
  lon: number;
  weight: number;
  source: string;
  external_id: string | null;
  created_at: string | null;
};

export type DestinationsListResponse = {
  state_fips: string;
  total: number;
  limit: number;
  offset: number;
  items: DestinationRow[];
};

export function fetchDestinationsSummary(
  stateFips?: string,
  countyFips?: string,
): Promise<DestinationsSummary> {
  const params = new URLSearchParams();
  if (stateFips) params.set("state_fips", stateFips);
  if (countyFips) params.set("county_fips", countyFips);
  const qs = params.toString();
  return apiFetch(`/destinations/summary${qs ? `?${qs}` : ""}`);
}

export function listDestinations(options?: {
  stateFips?: string;
  type?: string;
  limit?: number;
  offset?: number;
}): Promise<DestinationsListResponse> {
  const params = new URLSearchParams();
  if (options?.stateFips) params.set("state_fips", options.stateFips);
  if (options?.type) params.set("type", options.type);
  if (options?.limit != null) params.set("limit", String(options.limit));
  if (options?.offset != null) params.set("offset", String(options.offset));
  const qs = params.toString();
  return apiFetch(`/destinations${qs ? `?${qs}` : ""}`);
}

export function deleteDestination(id: string): Promise<void> {
  return apiDelete(`/destinations/${id}`);
}

export function fetchCriticalInfrastructureSummary(
  stateFips?: string,
  countyFips?: string,
): Promise<CriticalInfrastructureSummary> {
  const params = new URLSearchParams();
  if (stateFips) params.set("state_fips", stateFips);
  if (countyFips) params.set("county_fips", countyFips);
  const qs = params.toString();
  return apiFetch(`/critical-infrastructure/summary${qs ? `?${qs}` : ""}`);
}

export function fetchCriticalInfrastructureCoverage(
  stateFips?: string,
  countyFips?: string,
): Promise<CriticalInfrastructureCoverage> {
  const params = new URLSearchParams();
  if (stateFips) params.set("state_fips", stateFips);
  if (countyFips) params.set("county_fips", countyFips);
  const qs = params.toString();
  return apiFetch(`/critical-infrastructure/coverage${qs ? `?${qs}` : ""}`);
}

export type DestinationsIngestJobDeleteResult = {
  job_id: string;
  data_purged: boolean;
  destinations_deleted: number;
  critical_deleted: number;
};

export async function deleteDestinationsIngestJob(
  jobId: string,
  options?: { purgeData?: boolean },
): Promise<DestinationsIngestJobDeleteResult> {
  const qs = options?.purgeData ? "?purge_data=true" : "";
  const result = await apiDelete<DestinationsIngestJobDeleteResult>(
    `/destinations/ingest/jobs/${jobId}${qs}`,
  );
  if (!result) {
    throw new Error("Delete ingest job returned no response body");
  }
  return result;
}

export function triggerDestinationsIngest(body: {
  state_fips?: string;
  population_min?: number;
  source?: DestinationsIngestSource;
  enable_cms?: boolean;
  enable_hifld?: boolean;
  enable_osm?: boolean;
}): Promise<DestinationsIngestAccepted> {
  return apiPost("/destinations/ingest", body);
}

export function fetchJobLogs(
  jobId: string,
  tail = 400,
): Promise<JobLogsResponse> {
  return apiFetch(`/jobs/${jobId}/logs?tail=${tail}`);
}

export function fetchInsightRunDetail(runId: string): Promise<InsightRunDetail> {
  return apiFetch(`/insights/runs/${encodeURIComponent(runId)}`);
}

export type AccessibilityRun = {
  id: string;
  status: string;
  state_fips: string | null;
  async_job_id: string | null;
  params: Record<string, unknown>;
  summary: Record<string, unknown>;
  error_log: string | null;
  started_at: string | null;
  finished_at: string | null;
  created_at: string;
  findings?: Array<Record<string, unknown>> | null;
};

export function fetchAccessibilityRuns(
  stateFips?: string | null,
): Promise<AccessibilityRun[]> {
  const qs = new URLSearchParams({ limit: "25" });
  if (stateFips?.trim()) qs.set("state_fips", stateFips.trim());
  return apiFetch(`/accessibility/runs?${qs.toString()}`);
}

export function fetchAccessibilityRun(
  runId: string,
  options?: { includeFindings?: boolean },
): Promise<AccessibilityRun> {
  const qs = new URLSearchParams();
  if (options?.includeFindings) qs.set("include_findings", "true");
  const q = qs.toString();
  return apiFetch(
    `/accessibility/runs/${encodeURIComponent(runId)}${q ? `?${q}` : ""}`,
  );
}

export function fetchAccessibilityGeojson(
  runId: string,
  options?: {
    layer?: "findings" | "isochrones";
    metric?: string;
    countyFips?: string;
  },
): Promise<FeatureCollection> {
  const qs = new URLSearchParams();
  qs.set("layer", options?.layer ?? "findings");
  if (options?.metric) qs.set("metric", options.metric);
  if (options?.countyFips) qs.set("county_fips", options.countyFips);
  return apiFetch(
    `/accessibility/runs/${encodeURIComponent(runId)}/geojson?${qs.toString()}`,
  );
}

export function fetchRankingsGeojson(params: {
  analysisRunId?: string;
  accessibilityRunId?: string;
  llmRunId?: string;
  stateFips?: string;
  metric?: string;
}): Promise<FeatureCollection> {
  const qs = new URLSearchParams({ scope: "counties" });
  if (params.analysisRunId) qs.set("analysis_run_id", params.analysisRunId);
  if (params.accessibilityRunId) {
    qs.set("accessibility_run_id", params.accessibilityRunId);
  }
  if (params.llmRunId) qs.set("llm_run_id", params.llmRunId);
  if (params.stateFips) qs.set("state_fips", params.stateFips);
  qs.set("metric", params.metric ?? "jobs_reachable_share");
  return apiFetch(`/rankings/geojson?${qs.toString()}`);
}

export function fetchAnomalies(params?: {
  stateFips?: string;
  agencyFeedId?: string;
  limit?: number;
}): Promise<Anomaly[]> {
  const qs = new URLSearchParams({ limit: String(params?.limit ?? 50) });
  if (params?.agencyFeedId) qs.set("feed_id", params.agencyFeedId);
  else if (params?.stateFips) qs.set("state_fips", params.stateFips);
  return apiFetch(`/anomalies?${qs.toString()}`);
}

export function fetchAnomalyRules(): Promise<string[]> {
  return apiFetch("/anomalies/rules");
}

export type InsightGeoScope = {
  countyFips?: string | null;
  tractGeoid?: string | null;
};

export function appendInsightScope(
  qs: URLSearchParams,
  scope?: InsightGeoScope,
): void {
  if (!scope) return;
  if (scope.tractGeoid) {
    qs.set("tract_geoid", scope.tractGeoid);
  } else if (scope.countyFips) {
    qs.set("county_fips", scope.countyFips);
  }
}

export async function fetchInsightRunScores(
  runId: string,
  options?: { countyFips?: string; tractGeoid?: string } | InsightGeoScope,
): Promise<InsightRunScores> {
  const url = new URL(`${API_BASE_URL}/insights/runs/${runId}/scores`);
  appendInsightScope(url.searchParams, options);
  const res = await fetch(url.toString(), {
    headers: tenantHeaders(),
    cache: "no-store",
  });
  if (!res.ok) {
    throw new Error(`Failed to fetch scores (${res.status})`);
  }
  return (await res.json()) as InsightRunScores;
}

export type CountyRankingItem = {
  fips: string;
  county_name: string | null;
  rank?: number;
  summary?: string | null;
  composite_score: number | null;
  connectivity_score: number | null;
  frequency_score: number | null;
  equity_score: number | null;
  need_score: number | null;
  accessibility_score?: number | null;
  gap_count?: number | null;
  population_at_risk: number | null;
  severity?: string | null;
};

export type InsightRunRankings = {
  run_id: string;
  status: string;
  mode?: "statewide" | "adjacent";
  selected_county_fips?: string | null;
  items: CountyRankingItem[];
  best_items?: CountyRankingItem[];
  worst_items?: CountyRankingItem[];
  metrics_columns?: string[];
  adjacency_available?: boolean;
  aggregate?: {
    tail_count?: number;
    tail_population_at_risk?: number;
    tail_median_composite?: number | null;
  } | null;
  county_count: number | null;
};

export async function fetchInsightRunRankings(
  runId: string,
  countyFips?: string | null,
): Promise<InsightRunRankings> {
  const qs = countyFips
    ? `?county_fips=${encodeURIComponent(countyFips)}`
    : "";
  const res = await fetch(
    `${API_BASE_URL}/insights/runs/${runId}/rankings${qs}`,
    {
      headers: tenantHeaders(),
      cache: "no-store",
    },
  );
  if (!res.ok) {
    throw new Error(`Failed to fetch rankings (${res.status})`);
  }
  return (await res.json()) as InsightRunRankings;
}

export type TractRiskCluster = {
  cluster_id: string;
  label: string;
  criteria: string;
  member_geoids: string[];
  member_count: number;
  severity: string;
  population_at_risk: number;
  stats?: { median_composite?: number | null; median_connectivity?: number | null };
};

export type TractEquityQuintile = {
  quintile: number;
  tract_count: number;
  median_stop_distance_m: number | null;
  median_connectivity: number | null;
  median_need: number | null;
  population: number;
};

export type TractDestinationFailure = {
  geoid: string;
  reasons: string[];
  population_at_risk: number;
};

export type CountyTractAnalysis = {
  run_id: string;
  status: string;
  county_fips: string;
  tract_count: number;
  risk_clusters: { items: TractRiskCluster[]; aggregate?: Record<string, unknown> };
  equity_quintiles: {
    quintiles: TractEquityQuintile[];
    disparities?: Record<string, number | null>;
  };
  destination_failures: {
    items: TractDestinationFailure[];
    totals_by_type?: Record<string, number>;
    aggregate?: Record<string, unknown>;
  };
};

export async function fetchCountyTractAnalysis(
  runId: string,
  countyFips: string,
): Promise<CountyTractAnalysis | null> {
  const res = await fetch(
    `${API_BASE_URL}/insights/runs/${runId}/county-tract-analysis?county_fips=${encodeURIComponent(countyFips)}`,
    { headers: tenantHeaders(), cache: "no-store" },
  );
  if (res.status === 404) return null;
  if (!res.ok) {
    throw new Error(`Failed to fetch county tract analysis (${res.status})`);
  }
  return (await res.json()) as CountyTractAnalysis;
}

export type InsightRunSummary = {
  id: string;
  analysis_run_id: string | null;
  model: string;
  status: string;
  created_at: string | null;
  finished_at: string | null;
};

export function insightRunCanStop(status: string): boolean {
  const s = status.toLowerCase();
  return s === "pending" || s === "queued" || s === "running";
}

export function stopInsightRun(
  runId: string,
): Promise<{ id: string; status: string; error_log: string | null }> {
  return apiPost(`/insights/runs/${runId}/stop`, {});
}

export type Anomaly = {
  id: string;
  feed_import_id: string | null;
  entity_type: string;
  entity_id: string | null;
  rule: string;
  score: number | null;
  severity: string;
  details: Record<string, unknown>;
  detected_at: string;
};

export type AnomalyScanResult = {
  feed_import_id: string | null;
  feed_id: string | null;
  rules_run: string[];
  counts_by_rule: Record<string, number>;
  total: number;
};

export const INSIGHT_CONFIG_STORAGE_KEY = "ks-transit.insight-config.v1";
export const INSIGHT_SCOPE_STORAGE_KEY = "ks-transit.insight-scope.v1";

export function readStoredInsightConfig(): InsightConfig {
  if (typeof window === "undefined") return { ...DEFAULT_INSIGHT_CONFIG };
  try {
    const raw = window.localStorage.getItem(INSIGHT_CONFIG_STORAGE_KEY);
    if (!raw) return { ...DEFAULT_INSIGHT_CONFIG };
    const parsed = JSON.parse(raw) as Partial<InsightConfig> &
      Record<string, unknown>;
    // Strip legacy keys that no longer exist on the schema.
    delete parsed.intercity_route_types;
    delete parsed.intercity_route_id_allowlist;
    return { ...DEFAULT_INSIGHT_CONFIG, ...parsed };
  } catch {
    return { ...DEFAULT_INSIGHT_CONFIG };
  }
}

export function writeStoredInsightConfig(config: InsightConfig): void {
  if (typeof window === "undefined") return;
  try {
    window.localStorage.setItem(
      INSIGHT_CONFIG_STORAGE_KEY,
      JSON.stringify(config),
    );
  } catch {
    /* ignore quota or privacy errors */
  }
}

export function readStoredInsightScope(): InsightScope | null {
  if (typeof window === "undefined") return null;
  try {
    const raw = window.localStorage.getItem(INSIGHT_SCOPE_STORAGE_KEY);
    if (!raw) return null;
    return JSON.parse(raw) as InsightScope;
  } catch {
    return null;
  }
}

export function writeStoredInsightScope(scope: InsightScope | null): void {
  if (typeof window === "undefined") return;
  try {
    if (scope == null) {
      window.localStorage.removeItem(INSIGHT_SCOPE_STORAGE_KEY);
    } else {
      window.localStorage.setItem(
        INSIGHT_SCOPE_STORAGE_KEY,
        JSON.stringify(scope),
      );
    }
  } catch {
    /* ignore */
  }
}

export async function fetchGapConfig(): Promise<GapAnalysisConfig> {
  try {
    const cfg = await apiFetch<GapAnalysisConfig>("/settings/gap-analysis");
    return { ...DEFAULT_GAP_ANALYSIS_CONFIG, ...cfg };
  } catch {
    return { ...DEFAULT_GAP_ANALYSIS_CONFIG };
  }
}

export async function saveGapConfig(
  config: GapAnalysisConfig,
): Promise<GapAnalysisConfig> {
  return apiFetch<GapAnalysisConfig>("/settings/gap-analysis", {
    method: "PUT",
    body: JSON.stringify(config),
  });
}

export type FeedScopeStored = {
  kind: "feed_id" | "feed_import_id";
  value: string;
} | null;

export async function fetchGapScope(): Promise<FeedScopeStored> {
  try {
    return await apiFetch<FeedScopeStored>("/settings/gap-scope");
  } catch {
    return null;
  }
}

export async function saveGapScope(scope: FeedScopeStored): Promise<void> {
  await apiFetch("/settings/gap-scope", {
    method: "PUT",
    body: JSON.stringify({ scope }),
  });
}
