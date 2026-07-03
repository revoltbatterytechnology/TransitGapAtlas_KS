import type { LogReadResponse } from "@/lib/api";

/** Shared NDJSON/log JSON viewer used by Import logs UI and inspect dialog. */
export function FeedImportLogSection({
  title,
  data,
}: {
  title: string;
  data: LogReadResponse | null | undefined;
}) {
  if (data === undefined) {
    return (
      <div>
        <p className="text-xs font-medium text-fg-subtle">{title}</p>
        <p className="mt-1 text-xs text-fg-muted">Loading…</p>
      </div>
    );
  }
  if (data === null) {
    return (
      <div>
        <p className="text-xs font-medium text-fg-subtle">{title}</p>
        <p className="mt-1 text-xs text-fg-dim">No log file for this import.</p>
      </div>
    );
  }
  return (
    <div>
      <p className="text-xs font-medium text-fg-subtle">
        {title} ({data.count} entries)
      </p>
      <div className="mt-1 max-h-56 space-y-2 overflow-y-auto rounded border border-surface-border bg-surface-base/60 p-2">
        {data.entries.length === 0 ? (
          <p className="text-[10px] text-fg-dim">Empty.</p>
        ) : (
          data.entries.map((e, i) => (
            <pre
              key={i}
              className="whitespace-pre-wrap break-all font-mono text-[10px] text-fg-subtle"
            >
              {JSON.stringify(e, null, 2)}
            </pre>
          ))
        )}
      </div>
    </div>
  );
}
