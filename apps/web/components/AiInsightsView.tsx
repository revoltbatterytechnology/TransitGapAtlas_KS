"use client";

import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import { usePathname } from "next/navigation";
import useSWR from "swr";
import { AiInsightsAnomaliesPanel } from "@/components/AiInsightsAnomaliesPanel";
import {
  AiInsightsMapPanel,
  type AccessibilityMetric,
  PLANNING_TYPES_EXPORT,
  CRITICAL_TYPES_EXPORT,
} from "@/components/AiInsightsMapPanel";
import {
  AiInsightsRunSelectors,
} from "@/components/AiInsightsRunSelectors";
import { SaveFiltersToggle } from "@/components/SaveFiltersToggle";
import {
  pickDefaultRunId,
  readSavedFilter,
  useSaveFilters,
  writeSavedFilter,
} from "@/lib/savedFilters";
import { CountyInsightsPanel } from "@/components/CountyInsightsPanel";
import { CountyRecommendationsPanel } from "@/components/CountyRecommendationsPanel";
import { CountyRankingsPanel } from "@/components/CountyRankingsPanel";
import { InsightsPanel } from "@/components/InsightsPanel";
import { KpiScorecard } from "@/components/KpiScorecard";
import { ServiceCorridorCoveragePanel } from "@/components/ServiceCorridorCoveragePanel";
import { SettingsCollapsibleBlock } from "@/components/SettingsCollapsibleBlock";
import {
  fetchAccessibilityRuns,
  fetchInsightRunScores,
  insightRunsApiUrl,
  swrFetcher,
  type InsightRunScores,
  type InsightRunSummary,
} from "@/lib/api";
import { useStateScope } from "@/lib/useStateScope";
import { readGeoSelection, writeGeoSelection } from "@/lib/geoSelection";

const fetcher = swrFetcher;

const SECTION_IDS = [
  "service_corridor",
  "kpi",
  "county",
  "narrative",
  "rankings",
  "anomalies",
] as const;
type SectionId = (typeof SECTION_IDS)[number];

const DEFAULT_OPEN: Record<SectionId, boolean> = {
  service_corridor: true,
  kpi: true,
  rankings: false,
  narrative: false,
  county: false,
  anomalies: false,
};

const SECTION_TITLES: Record<SectionId, string> = {
  service_corridor: "Service Corridor Coverage",
  kpi: "KPI Scores",
  rankings: "County Rankings",
  narrative: "Narrative Insights",
  county: "County Insights",
  anomalies: "GTFS Anomalies",
};

const GEO_SCOPED_SECTIONS: SectionId[] = ["county", "narrative"];

const PAGE = "ai-insights";

export function AiInsightsView() {
  const pathname = usePathname();
  const { fips: stateFips, state } = useStateScope();
  const runsUrl = insightRunsApiUrl(25, stateFips);
  const { data: runs, mutate: mutateInsightRuns } = useSWR<InsightRunSummary[]>(runsUrl, fetcher, {
    refreshInterval: 15_000,
  });

  const insightRuns = runs ?? [];
  const accessibilityRunsKey = stateFips ? `accessibility-runs-${stateFips}` : "accessibility-runs";
  const { data: accessibilityRunsData, mutate: mutateAccessibilityRuns } = useSWR(
    accessibilityRunsKey,
    () => fetchAccessibilityRuns(stateFips),
    { refreshInterval: 20_000 },
  );
  const accessibilityRuns = useMemo(
    () => accessibilityRunsData ?? [],
    [accessibilityRunsData],
  );

  const [selectedRunId, setSelectedRunId] = useState<string | null>(null);
  const [accessibilityRunId, setAccessibilityRunId] = useState<string | null>(null);
  const insightManualRef = useRef(false);
  const accessibilityManualRef = useRef(false);
  const { saveFilters, setSaveFilters, ready: saveReady } = useSaveFilters(PAGE);
  const [selectedTractGeoid, setSelectedTractGeoid] = useState<string | null>(null);
  const [selectedCountyOnly, setSelectedCountyOnly] = useState<string | null>(null);
  const selectedCountyFips = selectedTractGeoid
    ? selectedTractGeoid.slice(0, 5)
    : selectedCountyOnly;
  const [filtersOpen, setFiltersOpen] = useState(false);
  const [accessibilityMetric, setAccessibilityMetric] = useState<AccessibilityMetric>("transit_connectivity_score");
  const [planningEnabled, setPlanningEnabled] = useState<Set<string>>(() => new Set(PLANNING_TYPES_EXPORT));
  const [criticalEnabled, setCriticalEnabled] = useState<Set<string>>(() => new Set(CRITICAL_TYPES_EXPORT));
  const [showReachablePois, setShowReachablePois] = useState(true);
  const [showUnreachablePois, setShowUnreachablePois] = useState(true);
  const [sectionOpen, setSectionOpen] = useState<Record<SectionId, boolean>>(DEFAULT_OPEN);
  const [mountedSections, setMountedSections] = useState<Set<SectionId>>(
    () => new Set(SECTION_IDS.filter((id) => DEFAULT_OPEN[id])),
  );

  useEffect(() => {
    if (selectedCountyFips) {
      setMountedSections((m) => {
        const next = new Set(m);
        for (const id of GEO_SCOPED_SECTIONS) next.add(id);
        return next;
      });
      setSectionOpen((prev) => {
        const allOpen = GEO_SCOPED_SECTIONS.every((id) => prev[id]);
        if (allOpen) return prev;
        return {
          ...prev,
          ...Object.fromEntries(GEO_SCOPED_SECTIONS.map((id) => [id, true])),
        };
      });
    } else {
      setSectionOpen((prev) => {
        const anyOpen = GEO_SCOPED_SECTIONS.some((id) => prev[id]);
        if (!anyOpen) return prev;
        return {
          ...prev,
          ...Object.fromEntries(GEO_SCOPED_SECTIONS.map((id) => [id, false])),
        };
      });
    }
  }, [selectedCountyFips]);

  useEffect(() => {
    insightManualRef.current = false;
    accessibilityManualRef.current = false;
  }, [pathname, stateFips]);

  useEffect(() => {
    if (!saveReady || saveFilters) return;
    void mutateInsightRuns();
    void mutateAccessibilityRuns();
  }, [pathname, saveReady, saveFilters, mutateInsightRuns, mutateAccessibilityRuns]);

  useEffect(() => {
    setSelectedRunId(null);
    setAccessibilityRunId(null);
    insightManualRef.current = false;
    accessibilityManualRef.current = false;
    const stored = readGeoSelection(stateFips);
    if (stored?.tractGeoid) {
      setSelectedTractGeoid(stored.tractGeoid);
      setSelectedCountyOnly(null);
    } else if (stored?.countyFips) {
      setSelectedTractGeoid(null);
      setSelectedCountyOnly(stored.countyFips);
    } else {
      setSelectedTractGeoid(null);
      setSelectedCountyOnly(null);
    }
  }, [stateFips]);

  const handleTractGeoidChange = useCallback(
    (geoid: string | null) => {
      setSelectedTractGeoid(geoid);
      if (geoid) {
        setSelectedCountyOnly(null);
        writeGeoSelection(stateFips, {
          geoMode: "tract",
          countyFips: geoid.slice(0, 5),
          tractGeoid: geoid,
          label: `Tract ${geoid}`,
        });
      } else if (selectedCountyOnly) {
        writeGeoSelection(stateFips, {
          geoMode: "county",
          countyFips: selectedCountyOnly,
          tractGeoid: null,
          label: null,
        });
      } else {
        writeGeoSelection(stateFips, {
          geoMode: "county",
          countyFips: null,
          tractGeoid: null,
          label: null,
        });
      }
    },
    [stateFips, selectedCountyOnly],
  );

  useEffect(() => {
    if (!saveReady) return;
    if (!insightRuns.length) {
      if (selectedRunId !== null) setSelectedRunId(null);
      return;
    }
    if (saveFilters) {
      if (selectedRunId && insightRuns.some((r) => r.id === selectedRunId)) return;
      const stored = readSavedFilter(PAGE, `insight-run:${stateFips}`);
      if (stored && insightRuns.some((r) => r.id === stored)) {
        setSelectedRunId(stored);
        return;
      }
    } else if (insightManualRef.current) {
      if (selectedRunId && insightRuns.some((r) => r.id === selectedRunId)) return;
    }
    const nextId = pickDefaultRunId(insightRuns);
    if (nextId !== selectedRunId) setSelectedRunId(nextId);
  }, [insightRuns, stateFips, selectedRunId, saveFilters, saveReady, pathname]);

  useEffect(() => {
    if (!saveReady) return;
    if (!accessibilityRuns.length) {
      if (accessibilityRunId !== null) setAccessibilityRunId(null);
      return;
    }
    if (accessibilityManualRef.current) {
      if (
        accessibilityRunId &&
        accessibilityRuns.some((r) => r.id === accessibilityRunId)
      ) {
        return;
      }
    } else if (saveFilters) {
      const stored = readSavedFilter(PAGE, `acc-run:${stateFips}`);
      if (stored && accessibilityRuns.some((r) => r.id === stored)) {
        setAccessibilityRunId(stored);
        return;
      }
    }
    const nextId = pickDefaultRunId(accessibilityRuns);
    if (nextId !== accessibilityRunId) setAccessibilityRunId(nextId);
  }, [accessibilityRuns, accessibilityRunId, saveFilters, saveReady, stateFips, pathname]);

  const clearGeoSelection = useCallback(() => {
    setSelectedTractGeoid(null);
    setSelectedCountyOnly(null);
    writeGeoSelection(stateFips, {
      geoMode: "county",
      countyFips: null,
      tractGeoid: null,
      label: null,
    });
  }, [stateFips]);

  const handleCountyFipsChange = useCallback(
    (fips: string | null) => {
      setSelectedCountyOnly(fips);
      setSelectedTractGeoid(null);
      writeGeoSelection(stateFips, {
        geoMode: "county",
        countyFips: fips,
        tractGeoid: null,
        label: fips ? `County ${fips}` : null,
      });
    },
    [stateFips],
  );

  const handleInsightRunIdChange = useCallback(
    (id: string | null) => {
      insightManualRef.current = id != null;
      setSelectedRunId(id);
      if (saveFilters) writeSavedFilter(PAGE, `insight-run:${stateFips}`, id);
    },
    [saveFilters, stateFips],
  );

  const handleAccessibilityRunIdChange = useCallback(
    (id: string | null) => {
      accessibilityManualRef.current = id != null;
      setAccessibilityRunId(id);
      if (saveFilters) writeSavedFilter(PAGE, `acc-run:${stateFips}`, id);
    },
    [saveFilters, stateFips],
  );

  const handleSaveFiltersChange = useCallback(
    (next: boolean) => {
      setSaveFilters(next);
      writeSavedFilter(PAGE, `insight-run:${stateFips}`, next ? selectedRunId : null);
      writeSavedFilter(PAGE, `acc-run:${stateFips}`, next ? accessibilityRunId : null);
    },
    [setSaveFilters, stateFips, selectedRunId, accessibilityRunId],
  );

  const selectedRun = useMemo(
    () => insightRuns.find((r) => r.id === selectedRunId) ?? null,
    [insightRuns, selectedRunId],
  );

  const canShowRunData =
    selectedRun != null &&
    (selectedRun.status === "succeeded" || selectedRun.status === "running");

  const { data: runScores } = useSWR<InsightRunScores>(
    canShowRunData && selectedRunId ? `insight-scores-${selectedRunId}` : null,
    () => fetchInsightRunScores(selectedRunId as string),
  );
  const hasCorridorData = Boolean(runScores?.service_corridor_coverage);

  const toggleSection = useCallback((id: SectionId) => {
    setSectionOpen((prev) => {
      const opening = !prev[id];
      if (opening) {
        setMountedSections((m) => {
          const next = new Set(m);
          next.add(id);
          return next;
        });
      }
      return { ...prev, [id]: opening };
    });
  }, []);

  const openAll = useCallback(() => {
    setMountedSections(new Set(SECTION_IDS));
    setSectionOpen(
      Object.fromEntries(SECTION_IDS.map((id) => [id, true])) as Record<SectionId, boolean>,
    );
  }, []);

  const closeAll = useCallback(() => {
    setSectionOpen(
      Object.fromEntries(SECTION_IDS.map((id) => [id, false])) as Record<SectionId, boolean>,
    );
  }, []);

  const btn =
    "rounded-md border border-surface-border bg-white px-3 py-1.5 text-xs font-semibold uppercase tracking-wider text-fg-secondary shadow-sm hover:border-accent/40 hover:text-fg-default dark:bg-surface-raised dark:shadow-none";

  return (
    <>
      <header className="mb-6 flex flex-wrap items-end justify-between gap-3">
        <div>
          <h1 className="text-3xl font-semibold tracking-tight text-fg-display">
            AI Insights
          </h1>
          {state ? (
            <p className="mt-1 text-sm text-fg-muted">
              {state.code} — {state.name}
            </p>
          ) : null}
        </div>
        <div className="flex items-center gap-3">
          <p className="text-xs text-fg-muted">
            {insightRuns.length} run{insightRuns.length === 1 ? "" : "s"}
          </p>
          <button type="button" onClick={openAll} className={btn}>
            Open ALL
          </button>
          <button type="button" onClick={closeAll} className={btn}>
            Close ALL
          </button>
        </div>
      </header>

      <div key={stateFips} className="space-y-4">
        <section className="relative">
          <AiInsightsMapPanel
            insightRunId={canShowRunData ? selectedRunId ?? undefined : undefined}
            analysisRunId={selectedRun?.analysis_run_id ?? undefined}
            accessibilityRunId={accessibilityRunId}
            selectedCountyFips={selectedCountyFips ?? undefined}
            selectedTractGeoid={selectedTractGeoid ?? undefined}
            onTractGeoidChange={handleTractGeoidChange}
            onClearGeoSelection={clearGeoSelection}
            onCountyFipsChange={handleCountyFipsChange}
            accessibilityMetric={accessibilityMetric}
            onAccessibilityMetricChange={setAccessibilityMetric}
            planningEnabled={planningEnabled}
            onPlanningEnabledChange={setPlanningEnabled}
            criticalEnabled={criticalEnabled}
            onCriticalEnabledChange={setCriticalEnabled}
            showReachablePois={showReachablePois}
            onShowReachablePoisChange={setShowReachablePois}
            showUnreachablePois={showUnreachablePois}
            onShowUnreachablePoisChange={setShowUnreachablePois}
          />
        </section>

        {/* Filters — collapsed by default */}
        <SettingsCollapsibleBlock
          title="Filters"
          open={filtersOpen}
          onOpenChange={(o) => setFiltersOpen(o)}
        >
          <div className="p-4 space-y-4">
            <div className="flex justify-end">
              <SaveFiltersToggle
                checked={saveFilters}
                onChange={handleSaveFiltersChange}
              />
            </div>
            <AiInsightsRunSelectors
              selectedInsightRunId={selectedRunId}
              onInsightRunIdChange={handleInsightRunIdChange}
              accessibilityRunId={accessibilityRunId}
              onAccessibilityRunIdChange={handleAccessibilityRunIdChange}
            />

          </div>
        </SettingsCollapsibleBlock>

        {hasCorridorData ? (
          <SettingsCollapsibleBlock
            title={SECTION_TITLES.service_corridor}
            open={sectionOpen.service_corridor}
            onOpenChange={() => toggleSection("service_corridor")}
          >
            {mountedSections.has("service_corridor") ? (
              <ServiceCorridorCoveragePanel
                runId={canShowRunData ? selectedRunId ?? undefined : undefined}
                countyFips={selectedCountyFips ?? undefined}
                tractGeoid={selectedTractGeoid ?? undefined}
              />
            ) : null}
          </SettingsCollapsibleBlock>
        ) : null}

        <SettingsCollapsibleBlock
          title={SECTION_TITLES.kpi}
          open={sectionOpen.kpi}
          onOpenChange={() => toggleSection("kpi")}
        >
          {mountedSections.has("kpi") ? (
            <KpiScorecard
              runId={selectedRunId ?? undefined}
              countyFips={selectedCountyFips ?? undefined}
              tractGeoid={selectedTractGeoid ?? undefined}
              accessibilityRunId={accessibilityRunId ?? undefined}
            />
          ) : null}
        </SettingsCollapsibleBlock>

        <SettingsCollapsibleBlock
          title={SECTION_TITLES.county}
          open={sectionOpen.county}
          onOpenChange={() => toggleSection("county")}
        >
          {mountedSections.has("county") ? (
            <div className="p-4">
              <CountyInsightsPanel
                runId={selectedRunId ?? undefined}
                countyFips={selectedCountyFips ?? undefined}
                tractGeoid={selectedTractGeoid ?? undefined}
              />
            </div>
          ) : null}
        </SettingsCollapsibleBlock>

        <SettingsCollapsibleBlock
          title={SECTION_TITLES.narrative}
          open={sectionOpen.narrative}
          onOpenChange={() => toggleSection("narrative")}
        >
          {mountedSections.has("narrative") ? (
            <div className="p-4">
              <CountyRecommendationsPanel
                runId={selectedRunId ?? undefined}
                countyFips={selectedCountyFips ?? undefined}
                tractGeoid={selectedTractGeoid ?? undefined}
              />
              <InsightsPanel
                llmRunId={selectedRunId ?? undefined}
                countyFips={selectedCountyFips ?? undefined}
                tractGeoid={selectedTractGeoid ?? undefined}
                excludeModules={["step3"]}
              />
            </div>
          ) : null}
        </SettingsCollapsibleBlock>

        {selectedCountyFips ? (
          <SettingsCollapsibleBlock
            title={SECTION_TITLES.rankings}
            open={sectionOpen.rankings}
            onOpenChange={() => toggleSection("rankings")}
          >
            {mountedSections.has("rankings") ? (
              <CountyRankingsPanel
                runId={canShowRunData ? selectedRunId ?? undefined : undefined}
                selectedCountyFips={selectedCountyFips ?? undefined}
                onCountyFipsChange={handleCountyFipsChange}
              />
            ) : null}
          </SettingsCollapsibleBlock>
        ) : null}

        <SettingsCollapsibleBlock
          title={SECTION_TITLES.anomalies}
          open={sectionOpen.anomalies}
          onOpenChange={() => toggleSection("anomalies")}
        >
          {mountedSections.has("anomalies") ? (
            <AiInsightsAnomaliesPanel
              runId={selectedRunId ?? undefined}
              scoped={Boolean(selectedCountyFips)}
            />
          ) : null}
        </SettingsCollapsibleBlock>
      </div>
    </>
  );
}
