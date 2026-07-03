"use client";

import {
  createContext,
  useCallback,
  useContext,
  useEffect,
  useMemo,
  useState,
} from "react";
import useSWR from "swr";
import { API_BASE_URL } from "@/lib/api";

export const STATE_SCOPE_STORAGE_KEY = "transit-state-fips";
export const STATE_SCOPE_CHANGE_EVENT = "transit-state-fips-change";

export type StateRow = {
  code: string;
  fips: string;
  name: string;
  is_default: boolean;
  bbox: [number, number, number, number] | null;
};

export type StateScope = {
  fips: string;
  state: StateRow | null;
  states: StateRow[];
  isLoading: boolean;
  setStateFips: (fips: string) => void;
};

export const DEFAULT_FALLBACK_FIPS = "20"; // Kansas

export const StateScopeContext = createContext<StateScope | null>(null);

function readStored(): string | null {
  if (typeof window === "undefined") return null;
  try {
    return window.localStorage.getItem(STATE_SCOPE_STORAGE_KEY);
  } catch {
    return null;
  }
}

function writeStored(fips: string) {
  if (typeof window === "undefined") return;
  try {
    window.localStorage.setItem(STATE_SCOPE_STORAGE_KEY, fips);
  } catch {
    /* ignore */
  }
  window.dispatchEvent(
    new CustomEvent(STATE_SCOPE_CHANGE_EVENT, { detail: { fips } }),
  );
}

async function fetchStates(): Promise<StateRow[]> {
  const res = await fetch(`${API_BASE_URL}/states`, { cache: "no-store" });
  if (!res.ok) throw new Error(`states fetch failed: ${res.status}`);
  return (await res.json()) as StateRow[];
}

export function useStateScopeValue(): StateScope {
  const { data, isLoading } = useSWR<StateRow[]>("/states", fetchStates, {
    revalidateOnFocus: false,
    revalidateIfStale: false,
  });
  const states = useMemo(() => data ?? [], [data]);
  const [fips, setFips] = useState<string>(DEFAULT_FALLBACK_FIPS);

  useEffect(() => {
    const stored = readStored();
    if (stored) {
      setFips(stored);
      return;
    }
    const def = states.find((s) => s.is_default);
    if (def) {
      setFips(def.fips);
    }
  }, [states]);

  useEffect(() => {
    function onStorage(e: StorageEvent) {
      if (e.key !== STATE_SCOPE_STORAGE_KEY) return;
      const next = e.newValue;
      if (next) setFips(next);
    }
    function onChange(e: Event) {
      const detail = (e as CustomEvent<{ fips?: string }>).detail;
      if (detail?.fips) setFips(detail.fips);
    }
    window.addEventListener("storage", onStorage);
    window.addEventListener(STATE_SCOPE_CHANGE_EVENT, onChange as EventListener);
    return () => {
      window.removeEventListener("storage", onStorage);
      window.removeEventListener(STATE_SCOPE_CHANGE_EVENT, onChange as EventListener);
    };
  }, []);

  const setStateFips = useCallback((next: string) => {
    setFips(next);
    writeStored(next);
  }, []);

  const state = useMemo(
    () => states.find((s) => s.fips === fips) ?? null,
    [states, fips],
  );

  return { fips, state, states, isLoading, setStateFips };
}

export function useStateScope(): StateScope {
  const ctx = useContext(StateScopeContext);
  if (!ctx) {
    return {
      fips: DEFAULT_FALLBACK_FIPS,
      state: null,
      states: [],
      isLoading: false,
      setStateFips: () => undefined,
    };
  }
  return ctx;
}

export function withStateParams(
  params: URLSearchParams,
  fips?: string | null,
): URLSearchParams {
  if (fips && fips.trim() && !params.has("state_fips")) {
    params.set("state_fips", fips.trim());
  }
  return params;
}

export function withFeedImportParams(
  params: URLSearchParams,
  feedImportId?: string | null,
): URLSearchParams {
  if (feedImportId && feedImportId.trim() && !params.has("feed_import_id")) {
    params.set("feed_import_id", feedImportId.trim());
  }
  return params;
}
