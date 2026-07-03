const EN_US = "en-US";

export function formatCount(value: number | null | undefined): string {
  if (value == null || Number.isNaN(value)) return "—";
  return Math.round(value).toLocaleString(EN_US);
}

export function formatPopulation(value: number | null | undefined): string {
  if (value == null || Number.isNaN(value)) return "—";
  if (value === 0) return "< 100";
  return Math.round(value).toLocaleString(EN_US);
}

export function formatShare(fraction: number | null | undefined, digits = 1): string {
  if (fraction == null || Number.isNaN(fraction)) return "—";
  return `${(fraction * 100).toFixed(digits)}%`;
}

/** Share as percent; extra precision when values are small (e.g. LEHD regional pool). */
export function formatShareFine(fraction: number | null | undefined): string {
  if (fraction == null || Number.isNaN(fraction)) return "—";
  const pct = fraction <= 1 ? fraction * 100 : fraction;
  const digits = pct > 0 && pct < 10 ? 2 : 1;
  return `${pct.toFixed(digits)}%`;
}

export const formatPct = formatShare;

/** CDC PLACES crude prevalence columns are already 0–100 percent points. */
export function formatPrevalencePct(
  points: number | null | undefined,
  digits = 1,
): string {
  if (points == null || Number.isNaN(points)) return "—";
  return `${points.toFixed(digits)}%`;
}

export function formatScore(
  value: number | null | undefined,
  scale: "0-1" | "0-100" = "0-100",
  digits = 2,
): string {
  if (value == null || Number.isNaN(value)) return "—";
  const display = scale === "0-1" ? value * 100 : value;
  return display.toLocaleString(EN_US, { maximumFractionDigits: digits });
}

export function formatCurrency(value: number | null | undefined): string {
  if (value == null || Number.isNaN(value) || value <= 0) return "—";
  return `$${Math.round(value).toLocaleString(EN_US)}`;
}

export function formatDecimal(
  value: number | null | undefined,
  digits = 2,
): string {
  if (value == null || Number.isNaN(value)) return "—";
  return value.toLocaleString(EN_US, { maximumFractionDigits: digits });
}

export function shortId(value: string | null | undefined): string {
  if (!value) return "—";
  return value.length > 8 ? value.slice(0, 8) : value;
}

export function priorityTierLabel(tier: string | null | undefined): string {
  switch (tier) {
    case "critical":
      return "High priority";
    case "elevated":
      return "Elevated";
    case "normal":
      return "Normal";
    default:
      return tier ?? "—";
  }
}

export function formatHighMobilityNeed(
  score: number | null | undefined,
): string {
  return formatShare(score);
}

export function underservedLabel(severity: string | null | undefined): "Yes" | "No" {
  const s = String(severity ?? "").toLowerCase();
  return s === "high" || s === "medium" ? "Yes" : "No";
}
