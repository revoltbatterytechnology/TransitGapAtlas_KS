"use client";

import { Fragment, useCallback, useEffect, useState, type ReactNode } from "react";
import {
  deleteDestinationsIngestJob,
  fetchCriticalInfrastructureSummary,
  fetchDestinationsSummary,
  fetchJobLogs,
  listJobs,
  triggerDestinationsIngest,
  type AsyncJob,
  type CriticalInfrastructureSummary,
  type DestinationsIngestSource,
  type DestinationsSummary,
  type JobLogsResponse,
} from "@/lib/api";
import { ConfirmDeleteModal } from "@/components/ConfirmDeleteModal";
import {
  SettingsPanelSection,
  SettingsSectionTitle,
  SettingsSubsectionTitle,
} from "@/components/SettingsSectionTitle";
import { filterAsyncJobsByState, formatJobStateFips } from "@/lib/jobScope";
import { useStateScope } from "@/lib/useStateScope";

const PLANNING_LABELS: Record<string, string> = {
  university: "Universities",
  university_building: "University buildings",
  government: "Government",
  city: "Cities",
  health_social: "Health & Social"
};

const CRITICAL_LABELS: Record<string, string> = {
  hospital: "Hospitals",
  police: "Police",
  fire_station: "Fire station",
  ambulance_station: "Ambulance",
};

type SourceConfig = {
  id: DestinationsIngestSource;
  label: string;
  target: string;
  description: string;
  receives: string[];
};

const SOURCES: SourceConfig[] = [
  {
    id: "cms_hospitals",
    label: "CMS hospitals",
    target: "critical_infrastructure",
    description: "CMS Provider Data hospital listings for the selected state.",
    receives: [
      "Hospital name, CMS facility ID, address",
      "Lat/lon (geocoded when coordinates missing)",
      "Stored as type hospital in critical_infrastructure",
    ],
  },
  {
    id: "osm_universities",
    label: "OSM universities",
    target: "destinations",
    description: "OpenStreetMap university campuses and campus buildings via Overpass.",
    receives: [
      "Campuses (amenity=university) and buildings (building=university)",
      "Centroid lat/lon per feature",
      "Stored as type university and university_building",
    ],
  },
  {
    id: "osm_planning",
    label: "OSM planning",
    target: "destinations",
    description: "OpenStreetMap POIs for cities and government offices.",
    receives: [
      "Cities (pop ≥ threshold), government offices",
      "Planning POIs → destinations (government, city)",
    ],
  },
  {
    id: "osm_emergency",
    label: "OSM emergency",
    target: "critical_infrastructure",
    description: "Fire stations, police, ambulance stations (separate run).",
    receives: [
      "Fire stations, police stations, ambulance stations",
      "Stored as type police, fire_station, or ambulance_station",
    ],
  },
  {
    id: "osm_health_social",
    label: "OSM health & social",
    target: "destinations",
    description: "Clinics, doctors, and social facilities.",
    receives: [
      "Clinics, doctors offices",
      "Social facilities",
      "Stored as type health_social in destinations",
    ],
  },
];

function statusClass(status: string): string {
  const s = status.toLowerCase();
  if (s === "succeeded") return "text-emerald-800 dark:text-emerald-400";
  if (s === "failed") return "text-rose-700 dark:text-rose-400";
  if (s === "running" || s === "queued")
    return "text-amber-800 dark:text-amber-300";
  return "text-fg-default";
}

function formatJobSource(job: AsyncJob): string {
  const source = job.params?.source;
  if (typeof source === "string" && source) return source;
  if (job.params?.enable_cms && !job.params?.enable_hifld && !job.params?.enable_osm) {
    return "cms_hospitals";
  }
  if (!job.params?.enable_cms && job.params?.enable_hifld && !job.params?.enable_osm) {
    return "osm_universities";
  }
  if (!job.params?.enable_cms && !job.params?.enable_hifld && job.params?.enable_osm) {
    return "osm_planning";
  }
  return "all";
}

function formatClassification(
  byType: Record<string, number> | undefined,
  labels: Record<string, string>,
): string {
  if (!byType || !Object.keys(byType).length) return "";
  return Object.entries(byType)
    .sort((a, b) => b[1] - a[1])
    .map(([type, count]) => `${labels[type] ?? type}: ${count}`)
    .join(", ");
}

function formatSourceResult(job: AsyncJob): string {
  const sources = job.result?.sources;
  if (!Array.isArray(sources) || !sources.length) {
    return job.error_log ? job.error_log.slice(0, 80) : "—";
  }
  return sources
    .map((src) => {
      const row = src as Record<string, unknown>;
      const label = String(row.label ?? "?");
      const fetched = row.fetched ?? 0;
      const inserted = row.inserted ?? 0;
      const updated = row.updated ?? 0;
      const skipped = row.skipped ?? 0;
      const byType = row.by_type as Record<string, number> | undefined;
      const target = String(row.target ?? "");
      const labelMap =
        target === "critical_infrastructure" ? CRITICAL_LABELS : PLANNING_LABELS;
      const classification = formatClassification(byType, labelMap);
      const err = row.error;
      if (err) return `${label}: ${String(err).slice(0, 40)}`;
      const received = `received ${fetched}`;
      const classified = classification ? ` · ${classification}` : "";
      const persisted = ` · saved ${inserted} new, ${updated} updated, ${skipped} skipped`;
      return `${label}: ${received}${classified}${persisted}`;
    })
    .join(" · ");
}

function JobLogLines({ data }: { data: JobLogsResponse | null | undefined }) {
  if (data === undefined) {
    return <p className="mt-2 text-xs text-fg-muted">Loading log…</p>;
  }
  if (data === null || !data.lines.length) {
    return <p className="mt-2 text-xs text-fg-dim">No log entries.</p>;
  }
  return (
    <div className="mt-2 max-h-56 space-y-1 overflow-y-auto rounded border border-surface-border bg-surface-base/60 p-2">
      {data.lines.map((line, i) => {
        let text = line;
        try {
          text = JSON.stringify(JSON.parse(line), null, 2);
        } catch {
          /* raw line */
        }
        return (
          <pre
            key={i}
            className="whitespace-pre-wrap break-all font-mono text-[10px] text-fg-subtle"
          >
            {text}
          </pre>
        );
      })}
    </div>
  );
}

function StatChip({ label, count }: { label: string; count: number }) {
  if (count === 0) return null;
  return (
    <span className="rounded-md border border-surface-border bg-surface-base/60 px-2.5 py-1 text-xs text-fg-secondary">
      {label}:{" "}
      <span className="font-mono tabular-nums text-fg-default">
        {count.toLocaleString("en-US")}
      </span>
    </span>
  );
}

function InventoryCard({
  title,
  loading,
  empty,
  total,
  chips,
}: {
  title: string;
  loading: boolean;
  empty?: string;
  total: number;
  chips: ReactNode;
}) {
  return (
    <div className="rounded-md border border-surface-border bg-surface-base/40 px-4 py-3">
      <p className="text-xs font-semibold uppercase tracking-wider text-fg-soft">
        {title}
      </p>
      {loading ? (
        <p className="mt-2 text-sm text-fg-secondary">Loading…</p>
      ) : total <= 0 ? (
        <p className="mt-2 text-sm text-amber-800 dark:text-amber-300">
          {empty ?? "Nothing loaded yet."}
        </p>
      ) : (
        <>
          <p className="mt-2 text-sm text-fg-default">
            <span className="font-mono tabular-nums">{total.toLocaleString("en-US")}</span>{" "}
            points loaded
          </p>
          <div className="mt-2 flex flex-wrap gap-2">{chips}</div>
        </>
      )}
    </div>
  );
}

export function DestinationsIngestPanel({ embedded = false }: { embedded?: boolean }) {
  const { fips: stateFips, state } = useStateScope();
  const [populationMin, setPopulationMin] = useState(5_000);
  const [busySource, setBusySource] = useState<DestinationsIngestSource | null>(null);
  const [err, setErr] = useState<string | null>(null);
  const [jobs, setJobs] = useState<AsyncJob[] | null>(null);
  const [jobsLoading, setJobsLoading] = useState(false);
  const [expandedId, setExpandedId] = useState<string | null>(null);
  const [logCache, setLogCache] = useState<
    Record<string, JobLogsResponse | null | undefined>
  >({});
  const [criticalSummary, setCriticalSummary] =
    useState<CriticalInfrastructureSummary | null>(null);
  const [criticalLoading, setCriticalLoading] = useState(false);
  const [planningSummary, setPlanningSummary] =
    useState<DestinationsSummary | null>(null);
  const [planningLoading, setPlanningLoading] = useState(false);
  const [pendingDeleteJob, setPendingDeleteJob] = useState<AsyncJob | null>(null);
  const [purgeData, setPurgeData] = useState(false);
  const [deleteJobBusy, setDeleteJobBusy] = useState(false);
  const [deleteJobErr, setDeleteJobErr] = useState<string | null>(null);

  const reloadPlanningSummary = useCallback(async () => {
    setPlanningLoading(true);
    try {
      const data = await fetchDestinationsSummary(stateFips ?? undefined);
      setPlanningSummary(data);
    } catch {
      setPlanningSummary(null);
    } finally {
      setPlanningLoading(false);
    }
  }, [stateFips]);

  const reloadCriticalSummary = useCallback(async () => {
    setCriticalLoading(true);
    try {
      const data = await fetchCriticalInfrastructureSummary(stateFips ?? undefined);
      setCriticalSummary(data);
    } catch {
      setCriticalSummary(null);
    } finally {
      setCriticalLoading(false);
    }
  }, [stateFips]);

  const reloadJobs = useCallback(async () => {
    setJobsLoading(true);
    try {
      const data = await listJobs({
        kind: "destinations_ingest",
        limit: 30,
        state_fips: stateFips ?? undefined,
      });
      setJobs(data);
    } catch (ex) {
      setErr(ex instanceof Error ? ex.message : "Failed to load jobs");
    } finally {
      setJobsLoading(false);
    }
  }, [stateFips]);

  useEffect(() => {
    void reloadJobs();
    void reloadCriticalSummary();
    void reloadPlanningSummary();
  }, [reloadJobs, reloadCriticalSummary, reloadPlanningSummary]);

  async function queueSource(source: DestinationsIngestSource) {
    setErr(null);
    setBusySource(source);
    try {
      await triggerDestinationsIngest({
        state_fips: stateFips ?? undefined,
        source,
        population_min: source === "osm_planning" ? populationMin : undefined,
      });
      await Promise.all([
        reloadJobs(),
        reloadCriticalSummary(),
        reloadPlanningSummary(),
      ]);
    } catch (ex) {
      setErr(ex instanceof Error ? ex.message : "Ingest failed");
    } finally {
      setBusySource(null);
    }
  }

  async function reloadJobsAndLogs() {
    await reloadJobs();
  }

  async function toggleExpand(jobId: string) {
    if (expandedId === jobId) {
      setExpandedId(null);
      setLogCache((prev) => {
        const next = { ...prev };
        delete next[jobId];
        return next;
      });
      return;
    }
    setExpandedId(jobId);
    setLogCache((prev) => ({ ...prev, [jobId]: undefined }));
    try {
      const log = await fetchJobLogs(jobId);
      setLogCache((prev) => ({ ...prev, [jobId]: log }));
    } catch {
      setLogCache((prev) => ({ ...prev, [jobId]: null }));
    }
  }

  function requestDeleteIngestJob(job: AsyncJob) {
    if (job.status === "running" || job.status === "queued") {
      setErr("Wait until the job finishes before deleting.");
      return;
    }
    setDeleteJobErr(null);
    setPurgeData(false);
    setPendingDeleteJob(job);
  }

  async function confirmDeleteIngestJob() {
    if (!pendingDeleteJob) return;
    setDeleteJobBusy(true);
    setDeleteJobErr(null);
    try {
      await deleteDestinationsIngestJob(pendingDeleteJob.id, { purgeData });
      if (expandedId === pendingDeleteJob.id) {
        setExpandedId(null);
      }
      setLogCache((prev) => {
        const next = { ...prev };
        delete next[pendingDeleteJob.id];
        return next;
      });
      setPendingDeleteJob(null);
      await Promise.all([
        reloadJobs(),
        ...(purgeData
          ? [reloadCriticalSummary(), reloadPlanningSummary()]
          : []),
      ]);
    } catch (ex) {
      setDeleteJobErr(ex instanceof Error ? ex.message : "Delete failed");
    } finally {
      setDeleteJobBusy(false);
    }
  }

  const ingestJobs = filterAsyncJobsByState(jobs ?? [], stateFips);
  const jobsLoaded = jobs !== null;
  const stateLabel = state?.name ?? "selected state";

  const shell = embedded
    ? "p-5"
    : "rounded-lg border border-surface-border bg-surface-raised p-5";

  return (
    <div className={shell}>
      {!embedded ? (
        <SettingsSectionTitle>Destinations ingest</SettingsSectionTitle>
      ) : null}

      <SettingsPanelSection
        title="Loaded data">
      <div className="grid gap-3 lg:grid-cols-2">
        <InventoryCard
          title={`Planning destinations · ${stateLabel}`}
          loading={planningLoading}
          empty="No planning destinations loaded yet."
          total={planningSummary?.total ?? 0}
          chips={Object.entries(PLANNING_LABELS).map(([key, label]) => (
            <StatChip
              key={key}
              label={label}
              count={planningSummary?.by_type[key] ?? 0}
            />
          ))}
        />
        <InventoryCard
          title={`Critical infrastructure · ${stateLabel}`}
          loading={criticalLoading}
          empty="No critical infrastructure loaded yet."
          total={criticalSummary?.total ?? 0}
          chips={Object.entries(CRITICAL_LABELS).map(([key, label]) => (
            <StatChip
              key={key}
              label={label}
              count={criticalSummary?.by_type[key] ?? 0}
            />
          ))}
        />
      </div>
      </SettingsPanelSection>

      <SettingsPanelSection
        title="Run ingest">
      <div className="space-y-3">
        {SOURCES.map((src) => (
          <div
            key={src.id}
            className="rounded-md border border-surface-border bg-surface-base/40 p-4"
          >
            <div className="flex flex-wrap items-start justify-between gap-3">
              <div className="min-w-0 flex-1">
                <p className="text-sm font-medium text-fg-default">{src.label}</p>
                <p className="mt-0.5 text-xs text-fg-muted">{src.description}</p>
                <p className="mt-1 font-mono text-[10px] text-fg-dim">
                  → {src.target}
                </p>
              </div>
              <div className="flex flex-wrap items-end gap-2">
                {src.id === "osm_planning" ? (
                  <label className="flex min-w-[120px] flex-col gap-1 text-xs font-medium text-fg-soft">
                    City pop. min
                    <input
                      type="number"
                      min={0}
                      step={1000}
                      value={populationMin}
                      onChange={(e) =>
                        setPopulationMin(parseInt(e.target.value, 10) || 0)
                      }
                      className="rounded-md border border-surface-border bg-surface-input px-3 py-2 font-mono text-sm text-fg-default"
                    />
                  </label>
                ) : null}
                <button
                  type="button"
                  onClick={() => void queueSource(src.id)}
                  disabled={busySource !== null}
                  className="rounded-md bg-accent px-4 py-2 text-sm font-medium text-surface-base hover:bg-accent-muted disabled:opacity-50"
                >
                  {busySource === src.id ? "Queueing…" : "Run ingest"}
                </button>
              </div>
            </div>
          </div>
        ))}
      </div>

      {err ? <p className="mt-3 text-sm text-rose-400">{err}</p> : null}
      </SettingsPanelSection>

      <SettingsPanelSection title="Ingest runs">
        <div className="mb-3 flex flex-wrap items-center gap-2 border-b border-surface-border pb-3">
          <SettingsSubsectionTitle className="mb-0 border-0 pb-0">
            Job log
          </SettingsSubsectionTitle>
          <button
            type="button"
            onClick={() => void reloadJobsAndLogs()}
            disabled={jobsLoading}
            className="rounded-md border border-surface-border bg-surface-base px-2.5 py-1 text-[11px] font-medium text-fg-secondary hover:border-accent/40 hover:text-fg-default disabled:opacity-50"
          >
            {jobsLoading ? "Reloading…" : "Reload"}
          </button>
        </div>
        {jobsLoading && !jobsLoaded ? (
          <p className="text-sm text-fg-secondary">Loading jobs…</p>
        ) : !ingestJobs.length ? (
          <p className="text-sm text-fg-secondary">No ingest jobs yet.</p>
        ) : (
          <div className="overflow-x-auto rounded-lg border border-surface-border">
            <table className="w-full min-w-[720px] text-left text-sm">
              <thead className="border-b border-surface-border bg-surface-base text-xs font-semibold uppercase tracking-wide text-fg-secondary">
                <tr>
                  <th className="px-3 py-2">Created</th>
                  <th className="px-3 py-2">Source</th>
                  <th className="px-3 py-2">Status</th>
                  <th className="px-3 py-2">Result</th>
                  <th className="px-3 py-2 text-right">Actions</th>
                </tr>
              </thead>
              <tbody className="divide-y divide-surface-border">
                {ingestJobs.map((job) => {
                  const expanded = expandedId === job.id;
                  const jobActive =
                    job.status === "running" || job.status === "queued";
                  return (
                    <Fragment key={job.id}>
                      <tr className="bg-surface-base/50">
                        <td className="whitespace-nowrap px-3 py-2 text-xs tabular-nums text-fg-secondary">
                          {new Date(job.created_at).toLocaleString()}
                        </td>
                        <td className="px-3 py-2 font-mono text-xs text-fg-muted">
                          {formatJobSource(job)}
                        </td>
                        <td
                          className={`px-3 py-2 text-xs ${statusClass(job.status)}`}
                        >
                          {job.status}
                        </td>
                        <td className="max-w-md px-3 py-2 text-xs text-fg-muted">
                          {formatSourceResult(job)}
                        </td>
                        <td className="px-3 py-2 text-right">
                          <div className="flex flex-wrap justify-end gap-1.5">
                            <button
                              type="button"
                              onClick={() => void toggleExpand(job.id)}
                              className="rounded border border-surface-border px-2 py-1 text-[11px] font-medium text-fg-secondary hover:border-accent/50 hover:text-fg-default"
                            >
                              {expanded ? "Hide log" : "View log"}
                            </button>
                            <button
                              type="button"
                              onClick={() => requestDeleteIngestJob(job)}
                              disabled={jobActive}
                              title={
                                jobActive
                                  ? "Cannot delete while job is queued or running"
                                  : "Delete job record; optionally remove related map points"
                              }
                              className="rounded border border-rose-600/35 px-2 py-1 text-[11px] font-medium text-rose-800 hover:border-rose-500/50 disabled:opacity-50 dark:border-rose-500/40 dark:text-rose-200"
                            >
                              Delete
                            </button>
                          </div>
                        </td>
                      </tr>
                      {expanded ? (
                        <tr>
                          <td colSpan={5} className="bg-surface-base/30 px-3 py-2">
                            <JobLogLines data={logCache[job.id]} />
                          </td>
                        </tr>
                      ) : null}
                    </Fragment>
                  );
                })}
              </tbody>
            </table>
          </div>
        )}
      </SettingsPanelSection>

      {pendingDeleteJob ? (
        <ConfirmDeleteModal
          title="Delete this ingest job?"
          description={
            <>
              <p>{formatJobSource(pendingDeleteJob)}</p>
              <p className="font-mono text-[10px] text-fg-muted">
                {pendingDeleteJob.id}
              </p>
              <label className="mt-3 flex items-start gap-2 rounded-md border border-surface-border bg-surface-base px-3 py-2 text-xs text-fg-soft">
                <input
                  type="checkbox"
                  checked={purgeData}
                  onChange={(e) => setPurgeData(e.target.checked)}
                  className="mt-0.5 h-3.5 w-3.5"
                />
                <span>
                  Also remove planning destinations and critical infrastructure
                  points loaded or updated by this job for {stateLabel}.
                </span>
              </label>
              <p className="mt-2 text-xs text-rose-300/90">
                {purgeData
                  ? "The job record, its log file, and related map points will be permanently deleted."
                  : "The job record and its log file will be removed. Loaded map points stay in the database."}
              </p>
            </>
          }
          confirmLabel={purgeData ? "Delete job + POIs" : "Delete job"}
          busy={deleteJobBusy}
          error={deleteJobErr}
          onClose={() => {
            if (deleteJobBusy) return;
            setPendingDeleteJob(null);
            setDeleteJobErr(null);
          }}
          onConfirm={() => void confirmDeleteIngestJob()}
        />
      ) : null}
    </div>
  );
}
