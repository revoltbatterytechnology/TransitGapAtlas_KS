"use client";

import { CollapsibleSection } from "@/components/CollapsibleSection";
import { InsightsRunsLog } from "@/components/InsightsRunsLog";
import { SettingsInsightsPanel } from "@/components/SettingsInsightsPanel";
import { SettingsSectionTitle } from "@/components/SettingsSectionTitle";

export function AiInsightsSettingsSection({ embedded = false }: { embedded?: boolean }) {
  return (
    <div className={embedded ? "space-y-4 p-5" : "space-y-4 rounded-lg border border-surface-border bg-surface-raised p-5"}>
      {!embedded ? (
        <SettingsSectionTitle>AI Insights</SettingsSectionTitle>
      ) : null}

      <CollapsibleSection title="Filters" defaultOpen={false}>
        <SettingsInsightsPanel embedded />
      </CollapsibleSection>

      <InsightsRunsLog embedded />
    </div>
  );
}
