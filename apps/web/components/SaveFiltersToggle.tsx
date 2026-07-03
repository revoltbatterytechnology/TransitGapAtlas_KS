"use client";

export function SaveFiltersToggle({
  checked,
  onChange,
  className,
}: {
  checked: boolean;
  onChange: (next: boolean) => void;
  className?: string;
}) {
  return (
    <label
      className={`inline-flex cursor-pointer select-none items-center gap-2 text-xs font-medium text-fg-secondary ${className ?? ""}`}
    >
      <input
        type="checkbox"
        checked={checked}
        onChange={(e) => onChange(e.target.checked)}
        className="h-3.5 w-3.5 rounded border-surface-border accent-accent"
      />
      <span>Save filters</span>
    </label>
  );
}
