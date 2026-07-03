"use client";

import clsx from "clsx";
import { RegionSwitcher } from "@/components/RegionSwitcher";

export function MapControlsBar({
  className,
  children,
}: {
  className?: string;
  children?: React.ReactNode;
}) {
  return (
    <div
      className={clsx(
        "relative z-10 mb-4 flex w-full min-w-0 flex-wrap items-end gap-4",
        className,
      )}
    >
      <div className="flex min-w-0 flex-1 flex-wrap items-end gap-4">
        {children}
      </div>
      <div className="shrink-0">
        <RegionSwitcher />
      </div>
    </div>
  );
}
