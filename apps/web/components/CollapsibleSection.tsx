import { useEffect, useRef, type ReactNode } from "react";

export function CollapsibleSection({
  title,
  defaultOpen = false,
  open: openProp,
  onOpenChange,
  className,
  summaryClassName,
  contentClassName,
  children,
}: {
  title: string | ReactNode;
  defaultOpen?: boolean;
  /** Controlled open state. When provided, syncs imperatively to the details element. */
  open?: boolean;
  onOpenChange?: (open: boolean) => void;
  className?: string;
  summaryClassName?: string;
  contentClassName?: string;
  children: ReactNode;
}) {
  const detailsRef = useRef<HTMLDetailsElement>(null);

  useEffect(() => {
    if (openProp === undefined || !detailsRef.current) return;
    if (detailsRef.current.open !== openProp) {
      detailsRef.current.open = openProp;
    }
  }, [openProp]);

  return (
    <details
      ref={detailsRef}
      open={openProp !== undefined ? openProp : defaultOpen}
      className={`group rounded-lg border border-surface-border bg-surface-base/40 ${className ?? ""}`.trim()}
      onToggle={(e) => onOpenChange?.((e.currentTarget as HTMLDetailsElement).open)}
    >
      <summary
        className={`flex cursor-pointer list-none items-center justify-between gap-2 border-b border-surface-border px-4 py-3 text-sm font-semibold uppercase tracking-wider text-fg-muted marker:content-none [&::-webkit-details-marker]:hidden ${summaryClassName ?? ""}`.trim()}
      >
        <span>{title}</span>
        <span
          aria-hidden
          className="text-xs font-bold leading-none text-fg-muted group-open:hidden"
        >
          ▶
        </span>
        <span
          aria-hidden
          className="hidden text-xs font-bold leading-none text-fg-muted group-open:inline"
        >
          ▼
        </span>
      </summary>
      <div className={`px-4 pb-4 pt-3 ${contentClassName ?? ""}`.trim()}>
        {children}
      </div>
    </details>
  );
}
