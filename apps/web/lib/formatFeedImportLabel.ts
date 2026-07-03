import type { FeedImportListItem } from "@/lib/api";

/** Compact label for import `<select>` options (avoids stretching the control). */
export function formatFeedImportOptionLabel(
  im: FeedImportListItem,
  opts?: { maxNameLen?: number },
): { label: string; title: string } {
  const maxNameLen = opts?.maxNameLen ?? 28;
  const fullName = im.feed_name.trim();
  const shortName =
    fullName.length > maxNameLen
      ? `${fullName.slice(0, maxNameLen - 1)}…`
      : fullName;
  const date = new Date(im.created_at).toLocaleString(undefined, {
    month: "short",
    day: "numeric",
    hour: "2-digit",
    minute: "2-digit",
  });
  const routes =
    (im.routes_count ?? 0) > 0 ? ` · ${im.routes_count} routes` : "";
  const title = `${fullName} · ${date} · ${im.status}${routes}`;
  const label = `${shortName} · ${im.status}${routes ? ` · ${im.routes_count}r` : ""}`;
  return { label, title };
}
