"use client";

import { useCallback, useEffect, useState } from "react";
import {
  DEFAULT_REGION,
  REGION_PRESETS,
  findRegion,
  type RegionPreset,
} from "@/lib/regions";

export const REGION_STORAGE_KEY = "ks-transit-region";
export const REGION_CHANGE_EVENT = "ks-transit-region-change";

function readStoredRegion(): RegionPreset {
  if (typeof window === "undefined") return DEFAULT_REGION;
  try {
    const slug = window.localStorage.getItem(REGION_STORAGE_KEY);
    return findRegion(slug) ?? DEFAULT_REGION;
  } catch {
    return DEFAULT_REGION;
  }
}

export function useRegion(): {
  region: RegionPreset;
  setRegion: (preset: RegionPreset) => void;
  presets: readonly RegionPreset[];
} {
  const [region, setRegionState] = useState<RegionPreset>(DEFAULT_REGION);

  useEffect(() => {
    setRegionState(readStoredRegion());
    const onStorage = (e: StorageEvent) => {
      if (e.key !== REGION_STORAGE_KEY) return;
      setRegionState(findRegion(e.newValue) ?? DEFAULT_REGION);
    };
    const onChange = (e: Event) => {
      const detail = (e as CustomEvent<{ slug?: string | null }>).detail;
      setRegionState(findRegion(detail?.slug ?? null) ?? DEFAULT_REGION);
    };
    window.addEventListener("storage", onStorage);
    window.addEventListener(REGION_CHANGE_EVENT, onChange as EventListener);
    return () => {
      window.removeEventListener("storage", onStorage);
      window.removeEventListener(REGION_CHANGE_EVENT, onChange as EventListener);
    };
  }, []);

  const setRegion = useCallback((preset: RegionPreset) => {
    setRegionState(preset);
    try {
      window.localStorage.setItem(REGION_STORAGE_KEY, preset.slug);
    } catch {
      /* ignore */
    }
    window.dispatchEvent(
      new CustomEvent(REGION_CHANGE_EVENT, { detail: { slug: preset.slug } }),
    );
  }, []);

  return { region, setRegion, presets: REGION_PRESETS };
}
