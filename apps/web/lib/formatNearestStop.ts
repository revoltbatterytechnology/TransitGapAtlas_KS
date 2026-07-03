export const NEAREST_STOP_MAX_M = 50_000;

function formatKm(n: number): string {
  return `${n.toFixed(2)} km`;
}

/** Format nearest-stop distance; prefix with "more" when at the 50 km search cap. */
export function formatNearestStopDistance(
  meters: number | null,
  km: number | null,
): string {
  if (meters == null && km == null) return "—";
  const atCap =
    (meters != null && meters >= NEAREST_STOP_MAX_M) ||
    (km != null && km >= NEAREST_STOP_MAX_M / 1000);
  const prefix = atCap ? "more " : "";
  if (meters != null) {
    const kmValue = km ?? meters / 1000;
    return `${prefix}${Math.round(meters).toLocaleString()} m · ${formatKm(kmValue)}`;
  }
  return `${prefix}${formatKm(km!)}`;
}
