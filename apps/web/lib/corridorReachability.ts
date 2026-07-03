import type {
  FeatureCollection,
  GeoJSONFeature,
  InsightRunScores,
  UnreachableDestination,
} from "@/lib/api";

/** Normalize UUIDs from GeoJSON vs insight snapshot for consistent lookup. */
export function normalizeDestinationId(id: string | null | undefined): string {
  if (id == null || id === "") return "";
  return String(id).trim().toLowerCase();
}

export function lookupDestinationReachability(
  reachability: Record<string, boolean> | null | undefined,
  rawId: string,
): boolean | undefined {
  if (reachability == null) return undefined;
  const id = normalizeDestinationId(rawId);
  if (!id) return undefined;
  return reachability[id];
}

/** Changes when reachability data loads or updates — use in GeoJSON `key` to refresh pin rings. */
export function reachabilityLayerKey(
  reachability: Record<string, boolean> | null | undefined,
): string {
  if (reachability == null) return "loading";
  let reachable = 0;
  let total = 0;
  for (const v of Object.values(reachability)) {
    total += 1;
    if (v) reachable += 1;
  }
  return `r${reachable}-t${total}`;
}

function destinationFeatureId(feature: GeoJSONFeature): string {
  const props = feature.properties as Record<string, unknown> | undefined;
  if (props?.id != null && String(props.id)) {
    return normalizeDestinationId(String(props.id));
  }
  if (feature.id != null && String(feature.id)) {
    return normalizeDestinationId(String(feature.id));
  }
  return "";
}

function applyPins(
  result: Record<string, boolean>,
  pins: UnreachableDestination[] | undefined,
  reachable: boolean,
) {
  for (const pin of pins ?? []) {
    const id = normalizeDestinationId(pin.id);
    if (id) result[id] = reachable;
  }
}

function collectIds(pins: UnreachableDestination[] | undefined): Set<string> {
  const ids = new Set<string>();
  for (const pin of pins ?? []) {
    const id = normalizeDestinationId(pin.id);
    if (id) ids.add(id);
  }
  return ids;
}

export function buildCorridorReachability(
  scores: InsightRunScores | undefined,
  planning: FeatureCollection | null | undefined,
  critical: FeatureCollection | null | undefined,
): Record<string, boolean> | undefined {
  if (!scores) return undefined;

  const result: Record<string, boolean> = {};
  const planningCov = scores.service_corridor_coverage?.planning;
  const criticalCov = scores.service_corridor_coverage?.critical_infrastructure;

  const reachablePlanning = planningCov?.reachable_destinations;
  const unreachablePlanning = planningCov?.unreachable_destinations;
  const reachableCritical = criticalCov?.reachable;
  const unreachableCritical = criticalCov?.unreachable;

  applyPins(result, reachablePlanning, true);
  applyPins(result, reachableCritical, true);
  applyPins(result, unreachablePlanning, false);
  applyPins(result, unreachableCritical, false);

  const reachableIds = new Set([
    ...collectIds(reachablePlanning),
    ...collectIds(reachableCritical),
  ]);
  const unreachableIds = new Set([
    ...collectIds(unreachablePlanning),
    ...collectIds(unreachableCritical),
  ]);
  const hasReachableIndex = reachableIds.size > 0;

  const assignFeature = (feature: GeoJSONFeature) => {
    const id = destinationFeatureId(feature);
    if (!id || id in result) return;
    if (unreachableIds.has(id)) {
      result[id] = false;
      return;
    }
    if (hasReachableIndex) {
      result[id] = reachableIds.has(id);
      return;
    }
    if (unreachableIds.size > 0) {
      result[id] = true;
      return;
    }
    result[id] = false;
  };

  for (const f of planning?.features ?? []) assignFeature(f);
  for (const f of critical?.features ?? []) assignFeature(f);

  return result;
}
