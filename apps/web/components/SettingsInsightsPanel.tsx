"use client";

import { useEffect, useState } from "react";
import {
  DEFAULT_INSIGHT_CONFIG,
  type InsightConfig,
  readStoredInsightConfig,
  writeStoredInsightConfig,
} from "@/lib/api";

function NumberRow({
  label,
  value,
  min,
  max,
  step,
  onChange,
}: {
  label: string;
  value: number;
  min: number;
  max: number;
  step: number;
  onChange: (v: number) => void;
}) {
  return (
    <label className="flex flex-col text-[11px] text-fg-muted">
      <span className="flex items-baseline justify-between">
        <span className="uppercase tracking-wide">{label}</span>
        <span className="font-mono text-fg-soft">{value}</span>
      </span>
      <input
        type="range"
        min={min}
        max={max}
        step={step}
        value={value}
        onChange={(e) => onChange(Number(e.target.value))}
        className="mt-1 accent-accent"
      />
    </label>
  );
}

export function SettingsInsightsPanel({ embedded = false }: { embedded?: boolean }) {
  const [config, setConfig] = useState<InsightConfig>(() => ({
    ...DEFAULT_INSIGHT_CONFIG,
  }));
  const [saved, setSaved] = useState<string | null>(null);

  useEffect(() => {
    setConfig(readStoredInsightConfig());
  }, []);

  function updateField<K extends keyof InsightConfig>(
    key: K,
    value: InsightConfig[K],
  ) {
    setConfig((prev) => ({ ...prev, [key]: value }));
  }

  function saveConfig() {
    writeStoredInsightConfig(config);
    setSaved(new Date().toLocaleTimeString());
  }

  function resetDefaults() {
    setConfig({ ...DEFAULT_INSIGHT_CONFIG });
    writeStoredInsightConfig({ ...DEFAULT_INSIGHT_CONFIG });
    setSaved(new Date().toLocaleTimeString());
  }

  const header = (
    <div className="flex flex-wrap items-baseline justify-between gap-3 border-b border-surface-border pb-3">
      {!embedded ? (
        <h2 className="text-xs font-semibold uppercase tracking-wider text-fg-muted">
          AI Insights · KPI &amp; anomaly config
        </h2>
      ) : (
        <span className="text-[10px] font-semibold uppercase tracking-wider text-fg-muted">
          KPI &amp; anomaly
        </span>
      )}
      <div className="flex flex-wrap gap-2 text-xs">
        {saved ? (
          <span className="self-center text-[11px] text-accent-muted">
            Saved at {saved}
          </span>
        ) : null}
        <button
          type="button"
          onClick={saveConfig}
          className="rounded-md border border-surface-border bg-surface-base px-3 py-1 text-fg-secondary hover:border-accent hover:text-accent"
        >
          Save
        </button>
        <button
          type="button"
          onClick={resetDefaults}
          className="rounded-md border border-surface-border bg-surface-base px-3 py-1 text-fg-muted hover:border-accent hover:text-accent"
        >
          Reset
        </button>
      </div>
    </div>
  );

  const body = (
    <div className="grid gap-4 md:grid-cols-2">
        <NumberRow
          label="Reachability budget (minutes)"
          value={config.reachability_minutes}
          min={30}
          max={300}
          step={10}
          onChange={(v) => updateField("reachability_minutes", v)}
        />
        <NumberRow
          label="Regional city population min"
          value={config.regional_city_population_min}
          min={1000}
          max={500000}
          step={1000}
          onChange={(v) => updateField("regional_city_population_min", v)}
        />
        <NumberRow
          label="Walk threshold (m)"
          value={config.walk_threshold_m}
          min={200}
          max={2500}
          step={50}
          onChange={(v) => updateField("walk_threshold_m", v)}
        />
        <NumberRow
          label="Service corridor buffer (m)"
          value={config.corridor_buffer_m}
          min={200}
          max={5000}
          step={100}
          onChange={(v) => updateField("corridor_buffer_m", v)}
        />
        <NumberRow
          label="Shape jump threshold (m)"
          value={config.anomaly_shape_jump_m}
          min={250}
          max={10000}
          step={250}
          onChange={(v) => updateField("anomaly_shape_jump_m", v)}
        />
        <NumberRow
          label="Dwell-outlier MAD threshold"
          value={config.anomaly_dwell_mad_threshold}
          min={1}
          max={10}
          step={0.5}
          onChange={(v) => updateField("anomaly_dwell_mad_threshold", v)}
        />
        <label className="flex items-center gap-2 text-[11px] text-fg-muted">
          <input
            type="checkbox"
            checked={config.fetch_census_api_probe}
            onChange={(e) =>
              updateField("fetch_census_api_probe", e.target.checked)
            }
            className="accent-accent"
          />
          <span className="uppercase tracking-wide text-fg-soft">
            Census API diagnostic probe
          </span>
        </label>
    </div>
  );

  if (embedded) {
    return (
      <div className="space-y-4">
        {header}
        {body}
      </div>
    );
  }

  return (
    <div className="w-full space-y-4 rounded-lg border border-surface-border bg-surface-raised p-5">
      {header}
      {body}
    </div>
  );
}
