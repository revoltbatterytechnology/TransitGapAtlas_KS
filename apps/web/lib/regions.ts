export type RegionBBox = readonly [number, number, number, number];

export type RegionPreset = {
  slug: string;
  label: string;
  description: string;
  bbox: RegionBBox;
  center: readonly [number, number];
  zoom: number;
  isDefault?: boolean;
  isExperimental?: boolean;
};

export const KANSAS_BBOX: RegionBBox = [-102.05, 36.99, -94.59, 40.0];

function centerOf(bbox: RegionBBox): readonly [number, number] {
  return [(bbox[1] + bbox[3]) / 2, (bbox[0] + bbox[2]) / 2];
}

export const USA_BBOX: RegionBBox = [-125.0, 24.0, -66.5, 49.5];

export const KANSAS_REGION: RegionPreset = {
  slug: "kansas",
  label: "Kansas",
  description: "Statewide Kansas bounding box.",
  bbox: KANSAS_BBOX,
  center: centerOf(KANSAS_BBOX),
  zoom: 7,
  isDefault: true,
};

export const USA_REGION: RegionPreset = {
  slug: "us-conus",
  label: "United States (full)",
  description: "Continental US bounding box for national-scope map data.",
  bbox: USA_BBOX,
  center: centerOf(USA_BBOX),
  zoom: 4,
};

export const REGION_PRESETS: readonly RegionPreset[] = [KANSAS_REGION, USA_REGION];

export const DEFAULT_REGION = KANSAS_REGION;

export function findRegion(slug: string | null | undefined): RegionPreset | null {
  if (!slug) return null;
  return REGION_PRESETS.find((p) => p.slug === slug) ?? null;
}

export function bboxToQueryParam(bbox: RegionBBox): string {
  return bbox.join(",");
}

export function bboxToLeafletBounds(
  bbox: RegionBBox,
): [[number, number], [number, number]] {
  return [
    [bbox[1], bbox[0]],
    [bbox[3], bbox[2]],
  ];
}
