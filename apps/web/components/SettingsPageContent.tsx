"use client";

import { useCallback, useState, type ReactNode } from "react";
import {
  AgencyCatalogSettingsCard,
  FeedImportsSettingsCard,
  FeedsRegistrationSettingsCard,
} from "@/components/FeedsSettingsPanel";
import { AiInsightsSettingsSection } from "@/components/AiInsightsSettingsSection";
import { CensusSettingsPanel } from "@/components/CensusSettingsPanel";
import { DestinationsIngestPanel } from "@/components/DestinationsIngestPanel";
import { EnergyRunsLog } from "@/components/EnergyRunsLog";
import { GapAnalysisSettingsSection } from "@/components/GapAnalysisSettingsSection";
import { ImportAutoChainBanner } from "@/components/ImportAutoChainTracker";
import { ImportLogsPanel } from "@/components/ImportLogsPanel";
import { SettingsCollapsibleBlock } from "@/components/SettingsCollapsibleBlock";
import { AccessibilitySettingsPanel } from "@/components/AccessibilitySettingsPanel";
import { EmploymentSettingsPanel } from "@/components/EmploymentSettingsPanel";
import { PlacesSettingsPanel } from "@/components/PlacesSettingsPanel";
import { SettingsIntegrations } from "./SettingsIntegrations";
import { SettingsPageGroup } from "@/components/SettingsSectionTitle";
import { useStateScope } from "@/lib/useStateScope";

const SETTINGS_BLOCKS = [
  { id: "agency-catalog", title: "Agency catalog", defaultOpen: true },
  { id: "feeds", title: "Feeds", defaultOpen: true },
  { id: "feed-imports", title: "Feed imports", defaultOpen: true },
  { id: "import-logs", title: "Import logs", defaultOpen: false },
  { id: "census", title: "Census demographics", defaultOpen: false },
  { id: "places", title: "CDC PLACES (health)", defaultOpen: false },
  { id: "employment", title: "LEHD employment", defaultOpen: false },
  { id: "destinations", title: "Destinations ingest", defaultOpen: false },
  { id: "gap-analysis", title: "Gap analysis", defaultOpen: false },
  { id: "accessibility", title: "Accessibility runs", defaultOpen: false },
  { id: "ai-insights", title: "AI insights", defaultOpen: false },
  { id: "energy", title: "Energy runs", defaultOpen: false },
  { id: "platform", title: "Platform services", defaultOpen: true },
] as const;

const SETTINGS_GROUPS = [
  {
    title: "GTFS & routes",
    blockIds: [
      "agency-catalog",
      "feeds",
      "feed-imports",
      "import-logs",
    ] as const,
  },
  {
    title: "Reference data",
    blockIds: [
      "census",
      "places",
      "employment",
      "destinations",
    ] as const,
  },
  {
    title: "Analysis runs",
    blockIds: [
      "gap-analysis",
      "accessibility",
      "ai-insights",
      "energy",
    ] as const,
  },
  {
    title: "Platform info",
    blockIds: ["platform"] as const,
  },
] as const;

type BlockId = (typeof SETTINGS_BLOCKS)[number]["id"];

const BLOCK_META = Object.fromEntries(
  SETTINGS_BLOCKS.map((b) => [b.id, b]),
) as Record<BlockId, (typeof SETTINGS_BLOCKS)[number]>;

function initialOpenState(): Record<BlockId, boolean> {
  return SETTINGS_BLOCKS.reduce(
    (acc, block) => {
      acc[block.id] = block.defaultOpen;
      return acc;
    },
    {} as Record<BlockId, boolean>,
  );
}

function renderBlock(id: BlockId): ReactNode {
  switch (id) {
    case "agency-catalog":
      return <AgencyCatalogSettingsCard embedded />;
    case "feeds":
      return <FeedsRegistrationSettingsCard embedded />;
    case "feed-imports":
      return <FeedImportsSettingsCard embedded />;
    case "import-logs":
      return <ImportLogsPanel embedded />;
    case "census":
      return <CensusSettingsPanel embedded />;
    case "places":
      return <PlacesSettingsPanel embedded />;
    case "employment":
      return <EmploymentSettingsPanel embedded />;
    case "accessibility":
      return <AccessibilitySettingsPanel embedded />;
    case "destinations":
      return <DestinationsIngestPanel embedded />;
    case "gap-analysis":
      return <GapAnalysisSettingsSection embedded />;
    case "ai-insights":
      return <AiInsightsSettingsSection embedded />;
    case "energy":
      return <EnergyRunsLog embedded />;
    case "platform":
      return <SettingsIntegrations embedded />;
    default:
      return null;
  }
}

export function SettingsPageContent() {
  const { fips: stateFips, state } = useStateScope();
  const [openBlocks, setOpenBlocks] = useState<Record<BlockId, boolean>>(
    initialOpenState,
  );

  const setBlockOpen = useCallback((id: BlockId, open: boolean) => {
    setOpenBlocks((prev) => ({ ...prev, [id]: open }));
  }, []);

  const openAll = useCallback(() => {
    setOpenBlocks(
      SETTINGS_BLOCKS.reduce(
        (acc, block) => {
          acc[block.id] = true;
          return acc;
        },
        {} as Record<BlockId, boolean>,
      ),
    );
  }, []);

  const closeAll = useCallback(() => {
    setOpenBlocks(
      SETTINGS_BLOCKS.reduce(
        (acc, block) => {
          acc[block.id] = false;
          return acc;
        },
        {} as Record<BlockId, boolean>,
      ),
    );
  }, []);

  return (
    <>
      <header className="mb-8 flex flex-wrap items-center justify-between gap-4">
        <div>
          <h1 className="text-3xl font-semibold tracking-tight text-fg-secondary">
            Settings
          </h1>
          {state ? (
            <p className="mt-1 text-sm text-fg-muted">
              {state.code} — {state.name}
            </p>
          ) : null}
        </div>
        <div className="flex items-center gap-2">
          <button
            type="button"
            onClick={openAll}
            className="rounded-md bg-white  dark:bg-surface-raised border border-surface-border  px-3 py-1.5 text-xs font-semibold uppercase tracking-wider text-fg-secondary hover:border-accent/40 hover:text-fg-default"
          >
            Open ALL
          </button>
          <button
            type="button"
            onClick={closeAll}
            className="rounded-md bg-white dark:bg-surface-raised border border-surface-border px-3 py-1.5 text-xs font-semibold uppercase tracking-wider text-fg-secondary hover:border-accent/40 hover:text-fg-default"
          >
            Close ALL
          </button>
        </div>
      </header>

      <ImportAutoChainBanner stateFips={stateFips} />

      <div key={stateFips} className="w-full space-y-12">
        {SETTINGS_GROUPS.map((group) => (
          <SettingsPageGroup key={group.title} title={group.title}>
            {group.blockIds.map((blockId) => {
              const meta = BLOCK_META[blockId];
              return (
                <SettingsCollapsibleBlock
                  key={blockId}
                  title={meta.title}
                  blockId={blockId}
                  open={openBlocks[blockId]}
                  onOpenChange={(open) => setBlockOpen(blockId, open)}
                >
                  {renderBlock(blockId)}
                </SettingsCollapsibleBlock>
              );
            })}
          </SettingsPageGroup>
        ))}
      </div>
    </>
  );
}
