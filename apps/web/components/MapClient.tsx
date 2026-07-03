"use client";

import dynamic from "next/dynamic";

const mapLoading = () => (
  <div className="flex h-[min(70vh,560px)] w-full items-center justify-center rounded-lg bg-surface-raised text-sm text-fg-muted shadow-lg shadow-black/[0.08] dark:shadow-black/40">
    Loading map…
  </div>
);

export const TransitMap = dynamic(
  () => import("./TransitMap").then((m) => m.TransitMap),
  { ssr: false, loading: mapLoading },
);

export const OverviewRouteDemoMap = dynamic(
  () => import("./OverviewRouteDemoMap").then((m) => m.OverviewRouteDemoMap),
  { ssr: false, loading: mapLoading },
);

export type { SelectedRouteSummary } from "./OverviewRouteDemoMap";
export type {
  DestinationPointSelectPayload,
  GapFeatureSelectPayload,
} from "./TransitMap";
