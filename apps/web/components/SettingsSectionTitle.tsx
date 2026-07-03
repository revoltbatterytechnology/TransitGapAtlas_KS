import type { ReactNode } from "react";

/** Primary heading for a Settings page card/block. */
export function SettingsSectionTitle({
  children,
  className = "",
}: {
  children: ReactNode;
  className?: string;
}) {
  return (
    <h2
      className={`text-lg font-semibold uppercase tracking-wider text-fg-secondary ${className}`}
    >
      {children}
    </h2>
  );
}

/** Subheading inside a settings block (runs, ingest steps, etc.). */
export function SettingsSubsectionTitle({
  children,
  className = "",
}: {
  children: ReactNode;
  className?: string;
}) {
  return (
    <h3
      className={`text-sm font-semibold uppercase tracking-wider text-fg-soft ${className}`}
    >
      {children}
    </h3>
  );
}

/** Divides a settings card into inventory, ingest/action, or runs/log slices. */
export function SettingsPanelSection({
  title,
  children,
  className = "",
}: {
  title: string;
  children: ReactNode;
  className?: string;
}) {
  return (
    <section
      className={`pt-6 first:border-t-0 first:pt-0 ${className}`}
    >
      <SettingsSubsectionTitle className="mb-3">{title}</SettingsSubsectionTitle>
      {children}
    </section>
  );
}

/** Top-level group on the Settings page (GTFS, reference data, runs, platform). */
export function SettingsPageGroup({
  title,
  children,
}: {
  title: string;
  children: ReactNode;
}) {
  return (
    <section className="space-y-4">
      <div className="border-b border-surface-border pb-3">
        <h2 className="text-[11px] font-semibold uppercase tracking-[0.22em] text-fg-muted">
          {title}
        </h2>
      </div>
      <div className="space-y-4">{children}</div>
    </section>
  );
}
