/** Stable key for matching a GTFS route across map layers and energy results. */
export function routeSelectionKey(parts: {
  feed_id: string;
  feed_import_id?: string | null;
  route_id: string;
}): string {
  const fi = (parts.feed_import_id ?? "").trim();
  return `${parts.feed_id}:${fi}:${parts.route_id}`;
}

export function routeSelectionKeyFromProps(
  props: Record<string, unknown> | null | undefined,
): string | null {
  if (!props) return null;
  const feedId = props.feed_id;
  const routeId = props.route_id;
  if (feedId == null || routeId == null) return null;
  return routeSelectionKey({
    feed_id: String(feedId),
    feed_import_id:
      typeof props.feed_import_id === "string" ? props.feed_import_id : null,
    route_id: String(routeId),
  });
}
