"use client";

import { useRef, useState } from "react";
import useSWR from "swr";
import { API_BASE_URL, type AgencyRow } from "@/lib/api";
import { useStateScope } from "@/lib/useStateScope";

const fetcher = (url: string) => fetch(url).then((r) => r.json());

export function AgenciesPanel() {
  const { fips: stateFips } = useStateScope();
  const url = stateFips
    ? `${API_BASE_URL}/agencies?state_fips=${encodeURIComponent(stateFips)}`
    : `${API_BASE_URL}/agencies`;
  const { data, error, isLoading, mutate } = useSWR<AgencyRow[]>(url, fetcher);

  const [editingId, setEditingId] = useState<string | null>(null);
  const [editName, setEditName] = useState("");
  const [saving, setSaving] = useState(false);
  const [deleting, setDeleting] = useState<string | null>(null);
  const inputRef = useRef<HTMLInputElement>(null);

  function startEdit(agency: AgencyRow) {
    setEditingId(agency.id);
    setEditName(agency.name);
    setTimeout(() => inputRef.current?.select(), 0);
  }

  function cancelEdit() {
    setEditingId(null);
    setEditName("");
  }

  async function saveRename(agency: AgencyRow) {
    const trimmed = editName.trim();
    if (!trimmed || trimmed === agency.name) { cancelEdit(); return; }
    setSaving(true);
    try {
      const res = await fetch(`${API_BASE_URL}/agencies/${agency.id}`, {
        method: "PATCH",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ name: trimmed, feed_id: agency.feed_id ?? null }),
      });
      if (!res.ok) {
        const body = await res.json().catch(() => ({}));
        alert(body.detail ?? "Failed to rename agency.");
        return;
      }
      await mutate();
      cancelEdit();
    } finally {
      setSaving(false);
    }
  }

  async function deleteAgency(agency: AgencyRow) {
    if (!confirm(`Delete "${agency.name}"? This cannot be undone.`)) return;
    setDeleting(agency.id);
    try {
      const res = await fetch(`${API_BASE_URL}/agencies/${agency.id}`, {
        method: "DELETE",
      });
      if (!res.ok) {
        const body = await res.json().catch(() => ({}));
        alert(body.detail ?? "Failed to delete agency.");
        return;
      }
      await mutate();
    } finally {
      setDeleting(null);
    }
  }

  if (isLoading) {
    return <p className="text-sm text-fg-muted">Loading agencies…</p>;
  }
  if (error) {
    return (
      <p className="text-sm text-rose-700 dark:text-rose-400">
        Failed to load agencies: {(error as Error).message}
      </p>
    );
  }
  if (!data || data.length === 0) {
    return (
      <p className="text-sm text-fg-muted">
        No agency operators in the database yet. Import a GTFS feed or upload an
        operator catalog via Settings.
      </p>
    );
  }

  return (
    <div className="overflow-hidden rounded-2xl border border-surface-border bg-surface-raised shadow-md shadow-black/[0.06] dark:shadow-black/25">
      <div className="border-b border-surface-border bg-white px-4 py-2.5 shadow-[0_1px_0_0_var(--surface-border)] dark:bg-surface-raised">
        <h3 className="text-xs font-medium uppercase tracking-wide text-fg-secondary dark:text-fg-muted">
          Agencies
        </h3>
        <p className="mt-1 text-[11px] font-normal normal-case leading-snug text-fg-muted">
          Transit operators (from GTFS <code>agency.txt</code> or catalog import)
        </p>
      </div>
      <ul className="divide-y divide-surface-border bg-surface-raised">
        {data.map((agency) => {
          const isEditing = editingId === agency.id;
          const isDeleting = deleting === agency.id;
          const canDelete = (agency.route_count ?? 0) === 0;

          return (
            <li
              key={agency.id}
              className="flex flex-col gap-2 px-4 py-3 text-sm sm:flex-row sm:items-start sm:justify-between"
            >
              <div className="min-w-0 flex-1">
                {isEditing ? (
                  <div className="flex items-center gap-2">
                    <input
                      ref={inputRef}
                      value={editName}
                      onChange={(e) => setEditName(e.target.value)}
                      onKeyDown={(e) => {
                        if (e.key === "Enter") saveRename(agency);
                        if (e.key === "Escape") cancelEdit();
                      }}
                      disabled={saving}
                      className="flex-1 rounded border border-surface-border bg-surface-input px-2 py-0.5 text-sm text-fg-default focus:border-accent focus:outline-none"
                    />
                    <button
                      type="button"
                      onClick={() => saveRename(agency)}
                      disabled={saving || !editName.trim()}
                      className="rounded bg-accent px-2.5 py-0.5 text-[11px] font-semibold text-white disabled:opacity-50"
                    >
                      Save
                    </button>
                    <button
                      type="button"
                      onClick={cancelEdit}
                      disabled={saving}
                      className="rounded border border-surface-border px-2.5 py-0.5 text-[11px] font-semibold text-fg-secondary hover:text-fg disabled:opacity-50"
                    >
                      Cancel
                    </button>
                  </div>
                ) : (
                  <div className="flex items-center gap-2">
                    <p className="font-medium text-fg">{agency.name}</p>
                    <button
                      type="button"
                      title="Rename"
                      onClick={() => startEdit(agency)}
                      className="shrink-0 text-fg-muted hover:text-fg-secondary"
                    >
                      <svg xmlns="http://www.w3.org/2000/svg" className="h-3.5 w-3.5" viewBox="0 0 20 20" fill="currentColor">
                        <path d="M13.586 3.586a2 2 0 112.828 2.828l-.793.793-2.828-2.828.793-.793zM11.379 5.793L3 14.172V17h2.828l8.38-8.379-2.83-2.828z" />
                      </svg>
                    </button>
                  </div>
                )}
                <p className="mt-0.5 break-all font-mono text-[10px] text-fg-dim">
                  {agency.id}
                </p>
                <p className="mt-0.5 text-xs text-fg-muted">
                  {agency.gtfs_agency_id ? (
                    <>
                      GTFS id:{" "}
                      <span className="font-mono text-fg-subtle">
                        {agency.gtfs_agency_id}
                      </span>
                    </>
                  ) : (
                    "no GTFS agency id"
                  )}
                </p>
              </div>
              <div className="flex shrink-0 items-start gap-2 self-start">
                <span
                  className={`rounded-full px-2 py-0.5 text-xs ${
                    agency.feed_id
                      ? "bg-accent-dim/40 text-accent"
                      : "bg-surface-border text-fg-muted"
                  }`}
                >
                  {agency.feed_id ? "linked feed" : agency.data_source ?? "catalog"}
                </span>
                {canDelete && !isEditing ? (
                  <button
                    type="button"
                    title="Delete agency"
                    onClick={() => deleteAgency(agency)}
                    disabled={isDeleting}
                    className="text-fg-muted hover:text-rose-600 disabled:opacity-40 dark:hover:text-rose-400"
                  >
                    {isDeleting ? (
                      <svg xmlns="http://www.w3.org/2000/svg" className="h-4 w-4 animate-spin" fill="none" viewBox="0 0 24 24" stroke="currentColor">
                        <path strokeLinecap="round" strokeLinejoin="round" strokeWidth={2} d="M4 12a8 8 0 018-8v8H4z" />
                      </svg>
                    ) : (
                      <svg xmlns="http://www.w3.org/2000/svg" className="h-4 w-4" viewBox="0 0 20 20" fill="currentColor">
                        <path fillRule="evenodd" d="M9 2a1 1 0 00-.894.553L7.382 4H4a1 1 0 000 2v10a2 2 0 002 2h8a2 2 0 002-2V6a1 1 0 100-2h-3.382l-.724-1.447A1 1 0 0011 2H9zM7 8a1 1 0 012 0v6a1 1 0 11-2 0V8zm5-1a1 1 0 00-1 1v6a1 1 0 102 0V8a1 1 0 00-1-1z" clipRule="evenodd" />
                      </svg>
                    )}
                  </button>
                ) : null}
              </div>
            </li>
          );
        })}
      </ul>
    </div>
  );
}
