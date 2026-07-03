"use client";

import type { ReactNode } from "react";
import clsx from "clsx";

export function SettingsCollapsibleBlock({
  title,
  blockId,
  open,
  defaultOpen = true,
  onOpenChange,
  children,
}: {
  title: string;
  blockId?: string;
  open?: boolean;
  defaultOpen?: boolean;
  onOpenChange?: (open: boolean) => void;
  children: ReactNode;
}) {
  const isControlled = open !== undefined;

  return (
    <details
      {...(isControlled ? { open } : { defaultOpen })}
      data-settings-block={blockId}
      className="group overflow-hidden rounded-lg border border-surface-border bg-surface-raised"
    >
      <summary
        onClick={(e) => {
          if (!isControlled || !onOpenChange) return;
          e.preventDefault();
          onOpenChange(!open);
        }}
        className={clsx(
          "flex cursor-pointer list-none items-center justify-between gap-3 px-5 py-4",
          "text-sm font-semibold uppercase tracking-wider text-fg-muted",
          "marker:content-none [&::-webkit-details-marker]:hidden",
          "hover:bg-surface-base/40",
        )}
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
      <div className="border-t border-surface-border [&>*]:rounded-none [&>*]:border-0 [&>*]:bg-transparent">
        {children}
      </div>
    </details>
  );
}
