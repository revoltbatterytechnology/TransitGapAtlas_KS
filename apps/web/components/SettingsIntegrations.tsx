"use client";

import useSWR from "swr";
import { API_BASE_URL, fetchServicesHealth, type ServiceHealthItem } from "@/lib/api";
import { SettingsSectionTitle } from "@/components/SettingsSectionTitle";

function statusDot(status: string): string {
  switch (status) {
    case "ok":
      return "bg-accent";
    case "degraded":
      return "bg-amber-400";
    case "not_configured":
      return "bg-surface-border";
    case "unavailable":
      return "bg-rose-500";
    default:
      return "bg-amber-400";
  }
}

function statusLabel(status: string): string {
  switch (status) {
    case "ok":
      return "OK";
    case "degraded":
      return "Needs data";
    case "not_configured":
      return "Not configured";
    case "unavailable":
      return "Unavailable";
    default:
      return status;
  }
}

function ServiceTile({ service }: { service: ServiceHealthItem }) {
  return (
    <div className="rounded-lg border border-surface-border bg-surface-base/50 px-3 py-2.5 dark:bg-surface-base/30">
      <div className="flex items-start justify-between gap-2">
        <p className="text-[10px] font-semibold uppercase tracking-wide text-fg-muted">
          {service.label}
        </p>
        <span className="inline-flex shrink-0 items-center gap-1.5 text-[10px] font-medium text-fg-soft">
          <span className={`h-2 w-2 rounded-full ${statusDot(service.status)}`} />
          {statusLabel(service.status)}
        </span>
      </div>
      {service.detail ? (
        <p className="mt-1.5 text-[11px] leading-snug text-fg-secondary">{service.detail}</p>
      ) : null}
    </div>
  );
}

export function SettingsIntegrations({ embedded = false }: { embedded?: boolean }) {
  const { data, error, isLoading } = useSWR(
    "services-health",
    fetchServicesHealth,
    { refreshInterval: 60_000 },
  );

  return (
    <div className={embedded ? "w-full space-y-4 p-5" : "w-full space-y-4 rounded-lg border border-surface-border bg-surface-raised p-5"}>
      <div className="flex flex-wrap items-baseline justify-between gap-3 border-b border-surface-border pb-3">
        {!embedded ? (
          <SettingsSectionTitle className="text-fg-muted">
            Platform services
          </SettingsSectionTitle>
        ) : (
          <span className="sr-only">Platform services</span>
        )}
        <div className="flex flex-wrap gap-x-4 gap-y-2 text-sm">
          <a
            href={`${API_BASE_URL}/docs`}
            className="text-accent hover:text-accent-muted"
            target="_blank"
            rel="noreferrer"
          >
            OpenAPI
          </a>
          <a
            href={`${API_BASE_URL}/health/db`}
            className="text-accent hover:text-accent-muted"
            target="_blank"
            rel="noreferrer"
          >
            Health
          </a>
        </div>
      </div>

      <div className="grid gap-2 sm:grid-cols-2 lg:grid-cols-3">
        <div className="rounded-lg border border-surface-border bg-surface-base/50 px-3 py-2.5 dark:bg-surface-base/30">
          <p className="text-[10px] font-semibold uppercase tracking-wide text-fg-muted">
            NEXT_PUBLIC_API_BASE_URL
          </p>
          <p className="mt-1.5 break-all font-mono text-[11px] leading-snug text-fg-secondary">
            {API_BASE_URL}
          </p>
        </div>
        <div className="rounded-lg border border-surface-border bg-surface-base/50 px-3 py-2.5 dark:bg-surface-base/30">
          <p className="text-[10px] font-semibold uppercase tracking-wide text-fg-muted">
            PostGIS
          </p>
          <p className="mt-1.5 font-mono text-[11px] text-fg-secondary">
            {error
              ? "unavailable"
              : data?.postgis
                ? data.postgis.split(" ")[0]
                : isLoading
                  ? "…"
                  : "—"}
          </p>
        </div>
        <div className="rounded-lg border border-surface-border bg-surface-base/50 px-3 py-2.5 dark:bg-surface-base/30">
          <p className="text-[10px] font-semibold uppercase tracking-wide text-fg-muted">
            CENSUS_ACS_VINTAGE
          </p>
          <p className="mt-1.5 font-mono text-[11px] tabular-nums text-fg-secondary">
            {error ? "—" : data?.census_acs_vintage ?? (isLoading ? "…" : "—")}
          </p>
        </div>
      </div>

      {error ? (
        <p className="text-sm text-rose-400 p-5">Could not load service status from the API.</p>
      ) : isLoading && !data ? (
        <p className="text-sm text-fg-muted p-5">Loading service status…</p>
      ) : data?.services?.length ? (
        <div className="grid gap-2 sm:grid-cols-2 lg:grid-cols-3">
          {data.services.map((service) => (
            <ServiceTile key={service.id} service={service} />
          ))}
        </div>
      ) : null}
    </div>
  );
}
