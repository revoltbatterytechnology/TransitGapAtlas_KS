"use client";

import clsx from "clsx";
import { useRegion } from "@/lib/useRegion";

export function RegionSwitcher() {
  const { region, setRegion, presets } = useRegion();

  return (
    <label
      className={clsx(
        "inline-flex h-9 items-center gap-2 rounded-md border px-2 text-xs font-medium",
        "border-surface-border bg-surface-raised text-fg-soft shadow-sm",
      )}
      title="Map area · filters /routes and /stops bbox"
    >
      <span className="hidden text-fg-secondary sm:inline">Map area</span>
      <select
        value={region.slug}
        onChange={(e) => {
          const next = presets.find((p) => p.slug === e.target.value);
          if (next) setRegion(next);
        }}
        className={clsx(
          "max-w-[12rem] rounded-md bg-transparent py-1 pl-1 pr-6 text-xs font-semibold text-fg-default sm:max-w-none",
          "focus:outline-none focus:ring-1 focus:ring-accent",
        )}
        aria-label="Select map geographic area"
      >
        {presets.map((p) => (
          <option key={p.slug} value={p.slug}>
            {p.label}
          </option>
        ))}
      </select>
    </label>
  );
}
