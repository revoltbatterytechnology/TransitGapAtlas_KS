"use client";

import useSWR from "swr";
import { API_BASE_URL } from "@/lib/api";

const fetcher = (url: string) => fetch(url).then((r) => r.json());

export function HealthBadge() {
  const { data, error, isLoading } = useSWR<{ status: string; postgis?: string }>(
    `${API_BASE_URL}/health/db`,
    fetcher,
    { refreshInterval: 30_000 },
  );

  let label = "checking…";
  let color = "bg-amber-400";
  if (error) {
    label = "API offline";
    color = "bg-rose-500";
  } else if (data?.status === "ok") {
    label = data.postgis ? `API · PostGIS ${data.postgis.split(" ")[0]}` : "API ok";
    color = "bg-accent";
  } else if (isLoading) {
    label = "checking…";
  }

  return (
    <span className="inline-flex items-center gap-2 rounded-full border border-surface-border bg-surface-raised px-3 py-1 text-xs font-medium text-fg-soft">
      <span className={`h-2 w-2 rounded-full ${color}`} />
      {label}
    </span>
  );
}
