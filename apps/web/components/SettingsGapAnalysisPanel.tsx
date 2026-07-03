"use client";

import { useEffect, useState } from "react";
import {
  DEFAULT_GAP_ANALYSIS_CONFIG,
  type GapAnalysisConfig,
  fetchGapConfig,
  saveGapConfig,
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

function parseFloatOrNull(text: string): number | null {
  const t = text.trim();
  if (!t) return null;
  const n = Number(t);
  return Number.isFinite(n) ? n : null;
}

export function SettingsGapAnalysisPanel({ embedded = false }: { embedded?: boolean }) {
  const [config, setConfig] = useState<GapAnalysisConfig>(() => ({
    ...DEFAULT_GAP_ANALYSIS_CONFIG,
  }));
  const [cityLabel, setCityLabel] = useState("");
  const [centerLonText, setCenterLonText] = useState("");
  const [centerLatText, setCenterLatText] = useState("");
  const [radiusText, setRadiusText] = useState("");
  const [saved, setSaved] = useState<string | null>(null);
  const [err, setErr] = useState<string | null>(null);

  useEffect(() => {
    let cancelled = false;
    fetchGapConfig().then((stored) => {
      if (cancelled) return;
      setConfig(stored);
      setCityLabel(stored.city_label ?? "");
      setCenterLonText(
        stored.center_lon != null ? String(stored.center_lon) : "",
      );
      setCenterLatText(
        stored.center_lat != null ? String(stored.center_lat) : "",
      );
      setRadiusText(stored.radius_m != null ? String(stored.radius_m) : "");
    });
    return () => {
      cancelled = true;
    };
  }, []);

  function updateField<K extends keyof GapAnalysisConfig>(
    key: K,
    value: GapAnalysisConfig[K],
  ) {
    setConfig((prev) => ({ ...prev, [key]: value }));
  }

  async function saveConfig() {
    setErr(null);
    const lon = parseFloatOrNull(centerLonText);
    const lat = parseFloatOrNull(centerLatText);
    const radius = parseFloatOrNull(radiusText);
    const provided = [lon, lat, radius].filter((v) => v !== null);
    if (provided.length > 0 && provided.length < 3) {
      setErr("Provide center_lon, center_lat, and radius_m together, or leave all blank.");
      return;
    }
    const next: GapAnalysisConfig = {
      ...config,
      city_label: cityLabel.trim() || null,
      center_lon: lon,
      center_lat: lat,
      radius_m: radius,
    };
    try {
      await saveGapConfig(next);
      setConfig(next);
      setSaved(new Date().toLocaleTimeString());
    } catch (e) {
      setErr((e as Error).message);
    }
  }

  async function resetDefaults() {
    setErr(null);
    setConfig({ ...DEFAULT_GAP_ANALYSIS_CONFIG });
    setCityLabel("");
    setCenterLonText("");
    setCenterLatText("");
    setRadiusText("");
    try {
      await saveGapConfig({ ...DEFAULT_GAP_ANALYSIS_CONFIG });
      setSaved(new Date().toLocaleTimeString());
    } catch (e) {
      setErr((e as Error).message);
    }
  }

  const header = (
    <div className="flex flex-wrap items-baseline justify-between gap-3 border-b border-surface-border pb-3">
      {!embedded ? (
        <h2 className="text-xs font-semibold uppercase tracking-wider text-fg-muted">
          Gap Analysis · geometric config
        </h2>
      ) : (
        <span className="text-[10px] font-semibold uppercase tracking-wider text-fg-muted">
          Geometric config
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
    <>
      <div className="grid gap-3 md:grid-cols-2">
        <label className="flex flex-col text-[11px] text-fg-muted">
          <span className="uppercase tracking-wide">Study area · city label</span>
          <input
            value={cityLabel}
            onChange={(e) => setCityLabel(e.target.value)}
            placeholder="e.g. Wichita"
            className="mt-1 rounded-md border border-surface-border bg-surface-base px-2 py-1.5 text-sm text-fg-secondary"
          />
        </label>
        <label className="flex flex-col text-[11px] text-fg-muted">
          <span className="uppercase tracking-wide">Center longitude</span>
          <input
            value={centerLonText}
            onChange={(e) => setCenterLonText(e.target.value)}
            placeholder="-97.337"
            className="mt-1 rounded-md border border-surface-border bg-surface-base px-2 py-1.5 font-mono text-sm text-fg-secondary"
          />
        </label>
        <label className="flex flex-col text-[11px] text-fg-muted">
          <span className="uppercase tracking-wide">Center latitude</span>
          <input
            value={centerLatText}
            onChange={(e) => setCenterLatText(e.target.value)}
            placeholder="37.687"
            className="mt-1 rounded-md border border-surface-border bg-surface-base px-2 py-1.5 font-mono text-sm text-fg-secondary"
          />
        </label>
        <label className="flex flex-col text-[11px] text-fg-muted">
          <span className="uppercase tracking-wide">Radius (m)</span>
          <input
            value={radiusText}
            onChange={(e) => setRadiusText(e.target.value)}
            placeholder="20000"
            className="mt-1 rounded-md border border-surface-border bg-surface-base px-2 py-1.5 font-mono text-sm text-fg-secondary"
          />
        </label>
      </div>

      <div className="grid gap-4 md:grid-cols-2">
        <NumberRow
          label="Walk threshold (m)"
          value={config.walk_threshold_m}
          min={200}
          max={2500}
          step={50}
          onChange={(v) => updateField("walk_threshold_m", v)}
        />
        <NumberRow
          label="Route corridor width (m)"
          value={config.route_corridor_width_m}
          min={100}
          max={3000}
          step={50}
          onChange={(v) => updateField("route_corridor_width_m", v)}
        />
        <NumberRow
          label="Stop buffer (m)"
          value={config.buffer_meters}
          min={100}
          max={3000}
          step={50}
          onChange={(v) => updateField("buffer_meters", v)}
        />
        <NumberRow
          label="Demographics vintage"
          value={config.demographics_vintage}
          min={2018}
          max={2024}
          step={1}
          onChange={(v) => updateField("demographics_vintage", v)}
        />
        <NumberRow
          label="Weight · population"
          value={config.weight_population}
          min={0}
          max={1}
          step={0.05}
          onChange={(v) => updateField("weight_population", v)}
        />
        <NumberRow
          label="Weight · mobility need"
          value={config.weight_mobility_need}
          min={0}
          max={1}
          step={0.05}
          onChange={(v) => updateField("weight_mobility_need", v)}
        />
        <label className="flex flex-col text-[11px] text-fg-muted">
          <span className="uppercase tracking-wide">Weight · distance (optional)</span>
          <input
            type="number"
            min={0}
            max={1}
            step={0.05}
            value={config.weight_distance ?? ""}
            placeholder="Auto (remainder)"
            onChange={(e) => {
              const raw = e.target.value.trim();
              updateField(
                "weight_distance",
                raw === "" ? null : Number(raw),
              );
            }}
            className="mt-1 rounded-md border border-surface-border bg-surface-base px-2 py-1.5 font-mono text-sm text-fg-secondary"
          />
        </label>
      </div>

      {err ? <p className="text-sm text-rose-400">{err}</p> : null}
    </>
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
