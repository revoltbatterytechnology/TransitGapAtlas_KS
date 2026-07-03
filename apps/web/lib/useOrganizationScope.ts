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

export const ORG_SCOPE_STORAGE_KEY = "transit-organization-id";
export const ORG_SCOPE_CHANGE_EVENT = "transit-organization-id-change";

export type OrganizationRow = {
  id: string;
  name: string;
  slug: string;
  default_state_fips: string | null;
};

export type OrganizationScope = {
  id: string | null;
  organization: OrganizationRow | null;
  organizations: OrganizationRow[];
  isLoading: boolean;
  setOrganizationId: (id: string) => void;
};

export const OrganizationScopeContext = createContext<OrganizationScope | null>(
  null,
);

function readStored(): string | null {
  if (typeof window === "undefined") return null;
  try {
    return window.localStorage.getItem(ORG_SCOPE_STORAGE_KEY);
  } catch {
    return null;
  }
}

function writeStored(id: string) {
  if (typeof window === "undefined") return;
  try {
    window.localStorage.setItem(ORG_SCOPE_STORAGE_KEY, id);
  } catch {
    /* ignore */
  }
  window.dispatchEvent(
    new CustomEvent(ORG_SCOPE_CHANGE_EVENT, { detail: { id } }),
  );
}

async function fetchOrganizations(): Promise<OrganizationRow[]> {
  const res = await fetch(`${API_BASE_URL}/organizations`, { cache: "no-store" });
  if (!res.ok) throw new Error(`organizations fetch failed: ${res.status}`);
  return (await res.json()) as OrganizationRow[];
}

export function useOrganizationScopeValue(): OrganizationScope {
  const { data, isLoading } = useSWR<OrganizationRow[]>(
    "/organizations",
    fetchOrganizations,
    { revalidateOnFocus: false },
  );
  const organizations = useMemo(() => data ?? [], [data]);
  const [id, setId] = useState<string | null>(null);

  useEffect(() => {
    const stored = readStored();
    if (stored) {
      setId(stored);
      return;
    }
    const kansas = organizations.find((o) => o.slug === "kansas-dot");
    if (kansas) setId(kansas.id);
    else if (organizations[0]) setId(organizations[0].id);
  }, [organizations]);

  useEffect(() => {
    function onStorage(e: StorageEvent) {
      if (e.key !== ORG_SCOPE_STORAGE_KEY) return;
      setId(e.newValue);
    }
    function onChange(e: Event) {
      const detail = (e as CustomEvent<{ id?: string }>).detail;
      if (detail?.id) setId(detail.id);
    }
    window.addEventListener("storage", onStorage);
    window.addEventListener(ORG_SCOPE_CHANGE_EVENT, onChange as EventListener);
    return () => {
      window.removeEventListener("storage", onStorage);
      window.removeEventListener(
        ORG_SCOPE_CHANGE_EVENT,
        onChange as EventListener,
      );
    };
  }, []);

  const setOrganizationId = useCallback((next: string) => {
    setId(next);
    writeStored(next);
  }, []);

  const organization = useMemo(
    () => organizations.find((o) => o.id === id) ?? null,
    [organizations, id],
  );

  return { id, organization, organizations, isLoading, setOrganizationId };
}

export function useOrganizationScope(): OrganizationScope {
  const ctx = useContext(OrganizationScopeContext);
  if (!ctx) {
    return {
      id: null,
      organization: null,
      organizations: [],
      isLoading: false,
      setOrganizationId: () => undefined,
    };
  }
  return ctx;
}

export function readStoredOrganizationId(): string | null {
  return readStored();
}
