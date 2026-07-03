import type { AgencyImportSummary, FeedImportListItem } from "@/lib/api";

export type FeedInfo = {
  feed_publisher_name?: string | null;
  feed_publisher_url?: string | null;
  feed_lang?: string | null;
  feed_version?: string | null;
  feed_start_date?: string | null;
  feed_end_date?: string | null;
};

export function readFeedInfo(
  im: Pick<FeedImportListItem, "metadata_json">,
): FeedInfo | null {
  const raw = im.metadata_json?.feed_info;
  if (!raw || typeof raw !== "object") return null;
  return raw as FeedInfo;
}

export function formatGtfsDate(raw: string | null | undefined): string {
  if (!raw) return "—";
  const t = raw.trim();
  if (t.length === 8 && /^\d{8}$/.test(t)) {
    return `${t.slice(0, 4)}-${t.slice(4, 6)}-${t.slice(6, 8)}`;
  }
  return t;
}

export function formatFeedValidity(
  im: Pick<
    FeedImportListItem,
    "feed_start_date" | "feed_end_date" | "metadata_json"
  >,
): string {
  const fi = readFeedInfo(im);
  const start =
    im.feed_start_date ?? formatGtfsDate(fi?.feed_start_date ?? null);
  const end = im.feed_end_date ?? formatGtfsDate(fi?.feed_end_date ?? null);
  if (start === "—" && end === "—") return "—";
  if (start !== "—" && end !== "—") return `${start} → ${end}`;
  return start !== "—" ? `from ${start}` : `until ${end}`;
}

export function feedInfoPublisherLabel(
  im: Pick<FeedImportListItem, "metadata_json">,
): string {
  const fi = readFeedInfo(im);
  return fi?.feed_publisher_name?.trim() || "—";
}

export function feedInfoVersionLabel(
  im: Pick<FeedImportListItem, "metadata_json">,
): string {
  const fi = readFeedInfo(im);
  return fi?.feed_version?.trim() || "—";
}

export function metadataEnergyRunId(
  im: Pick<FeedImportListItem, "metadata_json">,
): string | null {
  const raw = im.metadata_json?.energy_run_id;
  return typeof raw === "string" && raw.trim() ? raw.trim() : null;
}

export function formatImportAgenciesLabel(
  agencies: AgencyImportSummary[] | undefined,
): string {
  if (!agencies?.length) return "—";
  return agencies
    .filter((a) => a.route_count > 0)
    .map((a) => `${a.name} (${a.route_count})`)
    .join(", ");
}

/** HTTP(S) source URI for URL imports; ``—`` when the GTFS came from a ZIP upload. */
export function importSourceUriLabel(
  im: Pick<FeedImportListItem, "source_uri">,
): string {
  const uri = im.source_uri?.trim();
  if (!uri) return "—";
  if (/^https?:\/\//i.test(uri)) return uri;
  return "—";
}
