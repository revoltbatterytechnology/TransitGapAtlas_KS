"use client";

import { useEffect, useRef, useState } from "react";
import useSWR from "swr";
import {
  dismissImportChain,
  fetchActiveImportChain,
  stopImportChain,
  type ImportChainNode,
  type ImportChainNodeStatus,
  type ImportChainStatus,
} from "@/lib/api";

const STATUS_DOT: Record<ImportChainNodeStatus, string> = {
  succeeded: "border-teal-500 bg-teal-500 text-white",
  running: "border-accent bg-accent/15 text-accent animate-pulse",
  failed: "border-rose-500 bg-rose-500 text-white",
  cancelled: "border-fg-dim bg-surface-base text-fg-muted",
  skipped: "border-dashed border-fg-dim bg-surface-base text-fg-dim",
  queued: "border-surface-border bg-surface-base text-fg-dim",
};

const STATUS_LABEL: Record<ImportChainNodeStatus, string> = {
  succeeded: "Done",
  running: "In progress",
  failed: "Failed",
  cancelled: "Cancelled",
  skipped: "Skipped",
  queued: "Queued",
};

function NodeIcon({ status }: { status: ImportChainNodeStatus }) {
  if (status === "succeeded") {
    return (
      <svg viewBox="0 0 20 20" fill="currentColor" className="h-4 w-4">
        <path
          fillRule="evenodd"
          d="M16.7 5.3a1 1 0 010 1.4l-7.5 7.5a1 1 0 01-1.4 0L3.3 9.7a1 1 0 011.4-1.4l3.1 3.1 6.8-6.8a1 1 0 011.4 0z"
          clipRule="evenodd"
        />
      </svg>
    );
  }
  if (status === "failed") {
    return (
      <svg viewBox="0 0 20 20" fill="currentColor" className="h-4 w-4">
        <path
          fillRule="evenodd"
          d="M10 18a8 8 0 100-16 8 8 0 000 16zM8.7 7.3a1 1 0 00-1.4 1.4L8.6 10l-1.3 1.3a1 1 0 101.4 1.4L10 11.4l1.3 1.3a1 1 0 001.4-1.4L11.4 10l1.3-1.3a1 1 0 00-1.4-1.4L10 8.6 8.7 7.3z"
          clipRule="evenodd"
        />
      </svg>
    );
  }
  if (status === "running") {
    return (
      <svg viewBox="0 0 24 24" fill="none" className="h-4 w-4 animate-spin">
        <circle
          cx="12"
          cy="12"
          r="9"
          stroke="currentColor"
          strokeWidth="3"
          className="opacity-25"
        />
        <path
          d="M21 12a9 9 0 00-9-9"
          stroke="currentColor"
          strokeWidth="3"
          strokeLinecap="round"
        />
      </svg>
    );
  }
  if (status === "cancelled") {
    return (
      <svg viewBox="0 0 20 20" fill="currentColor" className="h-3.5 w-3.5">
        <path
          fillRule="evenodd"
          d="M4 10a1 1 0 011-1h10a1 1 0 110 2H5a1 1 0 01-1-1z"
          clipRule="evenodd"
        />
      </svg>
    );
  }
  if (status === "skipped") {
    return (
      <svg viewBox="0 0 20 20" fill="currentColor" className="h-3.5 w-3.5">
        <path d="M4 5a1 1 0 011.6-.8L11 8.2V5a1 1 0 112 0v10a1 1 0 11-2 0v-3.2l-5.4 4A1 1 0 014 15V5z" />
      </svg>
    );
  }
  return <span className="h-1.5 w-1.5 rounded-full bg-current" />;
}

function ConnectorBar({ done }: { done: boolean }) {
  return (
    <div
      className={`mt-4 h-0.5 min-w-[1.5rem] flex-1 ${
        done ? "bg-teal-500" : "bg-surface-border"
      }`}
    />
  );
}

function ChainNodeView({ node }: { node: ImportChainNode }) {
  return (
    <div className="flex min-w-[6rem] flex-col items-center text-center">
      <div
        title={node.run_id ? `${node.label} · ${node.run_id}` : node.label}
        className={`flex h-8 w-8 items-center justify-center rounded-full border-2 ${STATUS_DOT[node.status]}`}
      >
        <NodeIcon status={node.status} />
      </div>
      <p className="mt-1.5 text-[10px] font-medium leading-tight text-fg-soft">
        {node.label}
      </p>
      <p
        className={`text-[9px] uppercase tracking-wide ${
          node.status === "failed"
            ? "text-rose-400"
            : node.status === "succeeded"
              ? "text-teal-500"
              : node.status === "running"
                ? "text-accent"
                : node.status === "cancelled" || node.status === "skipped"
                  ? "text-fg-muted"
                  : "text-fg-dim"
        }`}
      >
        {STATUS_LABEL[node.status]}
      </p>
    </div>
  );
}

/**
 * Page-level banner that auto-discovers the most recent non-dismissed import
 * analysis chain from the backend and renders its delivery line. It survives
 * reloads/navigation (state lives server-side), polls while active, and only
 * disappears once the user hides a finished/stopped/errored chain.
 */
export function ImportAutoChainBanner({
  stateFips,
}: {
  stateFips?: string | null;
}) {
  const { data, isLoading, mutate } = useSWR<ImportChainStatus | null>(
    ["active-import-chain", stateFips ?? ""],
    () => fetchActiveImportChain(stateFips),
    {
      refreshInterval: (latest) => (latest && latest.active ? 3000 : 7000),
      revalidateOnFocus: true,
      keepPreviousData: true,
    },
  );
  const [busy, setBusy] = useState(false);
  const [actionErr, setActionErr] = useState<string | null>(null);
  const blockRef = useRef<HTMLDivElement>(null);
  const seenIdRef = useRef<string | null>(null);

  useEffect(() => {
    const id = data?.import_id ?? null;
    if (id && id !== seenIdRef.current) {
      blockRef.current?.scrollIntoView({ behavior: "smooth", block: "start" });
    }
    seenIdRef.current = id;
  }, [data?.import_id]);

  if (!data) {
    if (isLoading) {
      return (
        <div className="mb-8 rounded-lg border border-surface-border bg-surface-raised p-4 shadow-sm">
          <div className="mb-3 h-3 w-48 animate-pulse rounded bg-surface-border" />
          <div className="flex items-start gap-6">
            {[0, 1, 2, 3].map((i) => (
              <div key={i} className="flex flex-col items-center gap-1.5">
                <div className="h-8 w-8 animate-pulse rounded-full bg-surface-border" />
                <div className="h-2 w-12 animate-pulse rounded bg-surface-border" />
              </div>
            ))}
          </div>
        </div>
      );
    }
    return null;
  }

  const importId = data.import_id;
  const firstError = data.nodes.find((n) => n.status === "failed" && n.error);
  const terminal = !data.active && data.started;
  const anyCancelled = data.nodes.some((n) => n.status === "cancelled");
  const importNode = data.nodes.find((n) => n.key === "import");
  const importing = importNode?.status === "running";

  async function handleStop() {
    setBusy(true);
    setActionErr(null);
    try {
      const updated = await stopImportChain(importId);
      await mutate(updated, { revalidate: false });
    } catch (e) {
      setActionErr((e as Error).message);
    } finally {
      setBusy(false);
    }
  }

  async function handleHide() {
    setBusy(true);
    setActionErr(null);
    try {
      await dismissImportChain(importId);
      await mutate(null, { revalidate: true });
    } catch (e) {
      setActionErr((e as Error).message);
    } finally {
      setBusy(false);
    }
  }

  return (
    <div
      ref={blockRef}
      className="mb-8 scroll-mt-4 rounded-lg border border-surface-border bg-surface-raised p-4 shadow-sm"
    >
      <div className="mb-3 flex flex-wrap items-center justify-between gap-2">
        <div>
          <p className="text-xs font-semibold uppercase tracking-wider text-fg-secondary">
            Post-import analysis chain
            {data.feed_name ? (
              <span className="ml-2 normal-case text-fg-muted">
                · {data.feed_name}
              </span>
            ) : null}
          </p>
          <p className="mt-0.5 text-[11px] text-fg-muted">
            {terminal
              ? firstError
                ? "Stopped — a step failed."
                : anyCancelled
                  ? "Auto-loading stopped."
                  : "All analyses finished."
              : importing
                ? "Importing GTFS & running pipeline…"
                : data.active
                  ? "Running statewide analyses for this import…"
                  : "Waiting to start…"}
          </p>
        </div>
        <div className="flex items-center gap-2">
          {data.active ? (
            <button
              type="button"
              onClick={() => void handleStop()}
              disabled={busy}
              className="rounded-md border border-rose-500/40 px-2 py-1 text-[11px] font-medium text-rose-300 hover:border-rose-400/60 hover:bg-rose-950/30 disabled:opacity-50"
            >
              {busy ? "Stopping…" : "Stop auto-loading"}
            </button>
          ) : terminal ? (
            <button
              type="button"
              onClick={() => void handleHide()}
              disabled={busy}
              className="rounded-md border border-surface-border px-2 py-1 text-[11px] text-fg-soft hover:border-accent/40 disabled:opacity-50"
            >
              {busy ? "Hiding…" : "Hide"}
            </button>
          ) : null}
        </div>
      </div>

      <div className="flex items-start overflow-x-auto pb-1">
        {data.nodes.map((node, i) => (
          <div key={node.key} className="flex flex-1 items-start">
            <ChainNodeView node={node} />
            {i < data.nodes.length - 1 ? (
              <ConnectorBar
                done={
                  node.status === "succeeded" || node.status === "skipped"
                }
              />
            ) : null}
          </div>
        ))}
      </div>

      {firstError ? (
        <p className="mt-3 break-words rounded border border-rose-500/30 bg-rose-950/20 p-2 font-mono text-[10px] text-rose-200">
          {firstError.label}: {firstError.error}
        </p>
      ) : null}
      {actionErr ? (
        <p className="mt-2 text-[11px] text-rose-400">{actionErr}</p>
      ) : null}
    </div>
  );
}
