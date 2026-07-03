export type GeoSelectionMode = "county" | "tract" | "block_group";

const VALID_MODES: ReadonlySet<string> = new Set([
  "county",
  "tract",
  "block_group",
]);

export type StoredGeoSelection = {
  geoMode: GeoSelectionMode;
  countyFips: string | null;
  tractGeoid: string | null;
  /** 12-digit block-group GEOID, only set when geoMode is "block_group". */
  blockGroupGeoid?: string | null;
  label: string | null;
};

function storageKey(stateFips: string): string {
  return `geo-selection:${stateFips}`;
}

export function readGeoSelection(
  stateFips: string | undefined,
): StoredGeoSelection | null {
  if (!stateFips || typeof window === "undefined") return null;
  try {
    const raw = window.localStorage.getItem(storageKey(stateFips));
    if (!raw) return null;
    const parsed = JSON.parse(raw) as StoredGeoSelection;
    if (!VALID_MODES.has(parsed.geoMode)) return null;
    return {
      geoMode: parsed.geoMode,
      countyFips: parsed.countyFips ?? null,
      tractGeoid: parsed.tractGeoid ?? null,
      blockGroupGeoid: parsed.blockGroupGeoid ?? null,
      label: parsed.label ?? null,
    };
  } catch {
    return null;
  }
}

export function writeGeoSelection(
  stateFips: string | undefined,
  value: StoredGeoSelection,
): void {
  if (!stateFips || typeof window === "undefined") return;
  try {
    if (!value.countyFips && !value.tractGeoid) {
      window.localStorage.removeItem(storageKey(stateFips));
      return;
    }
    window.localStorage.setItem(storageKey(stateFips), JSON.stringify(value));
  } catch {}
}

export function clearGeoSelection(stateFips: string | undefined): void {
  if (!stateFips || typeof window === "undefined") return;
  try {
    window.localStorage.removeItem(storageKey(stateFips));
  } catch {}
}
