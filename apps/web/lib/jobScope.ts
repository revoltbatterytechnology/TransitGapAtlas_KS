import type { AsyncJob } from "@/lib/api";
import { DEFAULT_FALLBACK_FIPS } from "@/lib/useStateScope";

/** Effective state FIPS for a job; legacy PoC rows without scope count as Kansas. */
export function resolveJobStateFips(job: AsyncJob): string | null {
  const raw = job.params?.state_fips ?? job.scope?.state_fips;
  if (raw == null || raw === "") return null;
  const s = String(raw).trim();
  return s ? s.padStart(2, "0") : null;
}

export function jobMatchesStateScope(
  job: AsyncJob,
  stateFips: string | null | undefined,
): boolean {
  if (!stateFips?.trim()) return true;
  const requested = stateFips.trim().padStart(2, "0");
  const jobFips = resolveJobStateFips(job) ?? DEFAULT_FALLBACK_FIPS;
  return jobFips === requested;
}

export function filterAsyncJobsByState(
  jobs: AsyncJob[],
  stateFips: string | null | undefined,
): AsyncJob[] {
  if (!stateFips?.trim()) return jobs;
  return jobs.filter((job) => jobMatchesStateScope(job, stateFips));
}

export function formatJobStateFips(job: AsyncJob): string {
  return resolveJobStateFips(job) ?? "—";
}
