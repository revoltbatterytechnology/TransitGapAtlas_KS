"use client";

const SEVERITY_LEGEND = [
  { key: "high", label: "High", color: "bg-rose-500", text: "text-rose-700 dark:text-rose-300" },
  { key: "medium", label: "Medium", color: "bg-amber-400", text: "text-amber-800 dark:text-amber-300" },
  { key: "low", label: "Low", color: "bg-emerald-500", text: "text-emerald-800 dark:text-emerald-300" },
  {
    key: "covered",
    label: "Covered",
    color: "bg-slate-400",
    text: "text-slate-600 dark:text-slate-300",
  },
] as const;

export function LegendCard({
  compact = false,
  className = "",
}: {
  compact?: boolean;
  className?: string;
}) {
  const titleClass = compact
    ? "text-[9px] font-semibold uppercase tracking-wide text-fg-muted"
    : "text-[11px] font-semibold uppercase tracking-wide text-fg-muted";
  const itemClass = compact ? "text-[9px]" : "text-[11px]";
  const dotClass = compact ? "h-2 w-2" : "h-2.5 w-2.5";

  return (
    <div
      className={`rounded-md border border-surface-border bg-white px-2 py-1.5 shadow dark:bg-surface-raised ${className}`.trim()}
    >
      <p className={titleClass}>Gap severity</p>
      <ul className={`mt-1 space-y-0.5 ${itemClass}`}>
        {SEVERITY_LEGEND.map((item) => (
          <li key={item.key} className="flex items-start gap-1.5 leading-tight">
            <span className={`mt-0.5 shrink-0 rounded-full ${dotClass} ${item.color}`} />
            <span className={`shrink-0 font-medium capitalize ${item.text}`}>
              {item.label}
            </span>
            <span className="text-fg-muted">
              {item.key === "high"
                ? "score ≥ 0.65 or nearest stop > 5 km"
                : item.key === "medium"
                  ? "score ≥ 0.35 or nearest stop > 3 km"
                  : item.key === "low"
                    ? "otherwise"
                    : "within service buffer (no nearest stop)"}
            </span>
          </li>
        ))}
      </ul>
    </div>
  );
}

export function severityFillColor(severity: string): string {
  if (severity === "high") return "#f87171";
  if (severity === "medium") return "#fbbf24";
  if (severity === "covered") return "#94a3b8";
  return "#34d399";
}

export function severityStrokeColor(severity: string): string {
  if (severity === "high") return "#dc2626";
  if (severity === "medium") return "#d97706";
  if (severity === "covered") return "#64748b";
  return "#059669";
}
