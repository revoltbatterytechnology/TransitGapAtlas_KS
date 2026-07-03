"use client";

import { useCallback, useEffect, useState } from "react";

const SAVE_FILTERS_PREFIX = "ks-transit.save-filters.v1";

function enabledKey(page: string): string {
  return `${SAVE_FILTERS_PREFIX}.enabled:${page}`;
}

function valueKey(page: string, name: string): string {
  return `${SAVE_FILTERS_PREFIX}.value:${page}:${name}`;
}

export function readSavedFilter(page: string, name: string): string | null {
  if (typeof window === "undefined") return null;
  try {
    return window.localStorage.getItem(valueKey(page, name))?.trim() || null;
  } catch {
    return null;
  }
}

export function pickDefaultRunId<T extends { id: string; status: string }>(
  runs: readonly T[],
): string | null {
  if (!runs.length) return null;
  return (runs.find((r) => r.status === "succeeded") ?? runs[0]).id;
}

export function writeSavedFilter(
  page: string,
  name: string,
  value: string | null,
): void {
  if (typeof window === "undefined") return;
  try {
    if (value) {
      window.localStorage.setItem(valueKey(page, name), value);
    } else {
      window.localStorage.removeItem(valueKey(page, name));
    }
  } catch {
    /* ignore quota */
  }
}

export function useSaveFilters(page: string) {
  const [saveFilters, setSaveFiltersState] = useState(false);
  const [ready, setReady] = useState(false);

  useEffect(() => {
    if (typeof window === "undefined") return;
    try {
      setSaveFiltersState(
        window.localStorage.getItem(enabledKey(page)) === "true",
      );
    } catch {
      /* ignore */
    }
    setReady(true);
  }, [page]);

  const setSaveFilters = useCallback(
    (next: boolean) => {
      setSaveFiltersState(next);
      if (typeof window === "undefined") return;
      try {
        window.localStorage.setItem(enabledKey(page), next ? "true" : "false");
      } catch {
        /* ignore quota */
      }
    },
    [page],
  );

  return { saveFilters, setSaveFilters, ready };
}
