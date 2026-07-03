import type { EnergyRun, FeedImportListItem } from "@/lib/api";

/** Compact label for energy run `<select>` options. */
export function formatEnergyRunOptionLabel(
  run: EnergyRun,
  importById?: Map<string, FeedImportListItem>,
): { label: string; title: string } {
  const date = new Date(run.created_at).toLocaleString(undefined, {
    month: "short",
    day: "numeric",
    hour: "2-digit",
    minute: "2-digit",
  });
  const routes =
    run.routes_count != null ? ` · ${run.routes_count} routes` : "";
  const feedName = run.feed_import_id
    ? importById?.get(run.feed_import_id)?.feed_name?.trim()
    : null;
  const title = `${feedName ? `${feedName} · ` : ""}${date} · ${run.status}${routes}`;
  const shortFeed =
    feedName && feedName.length > 22
      ? `${feedName.slice(0, 21)}…`
      : feedName;
  const label = `${shortFeed ? `${shortFeed} · ` : ""}${run.status}${
    run.routes_count != null ? ` · ${run.routes_count}r` : ""
  } · ${date}`;
  return { label, title };
}
