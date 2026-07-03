import type { ScoreSet } from "@/lib/api";

export type KpiTileMeta = {
  formula: string;
  detail: string | null;
};

function pctShare(fraction: number | null | undefined): string {
  if (fraction == null || Number.isNaN(fraction)) return "—";
  const n = fraction <= 1 ? fraction * 100 : fraction;
  return `${n.toFixed(1)}%`;
}

export function getKpiTileMeta(
  key: keyof ScoreSet,
  scores: ScoreSet,
  reachabilityMinutes: number | undefined,
): KpiTileMeta {
  const details = scores.details ?? {};

  switch (key) {
    case "connectivity_score": {
      return {
        formula:
          "50% × stop coverage (pop within 500 m of a stop ÷ pop) + 50% × normalized route count",
        detail:
          "County/state: SUM(pop within 500 m) ÷ SUM(pop) and SUM(routes) normalized 0–100. Tract: its own coverage_500m_pct + routes serving the tract.",
      };
    }

    case "need_score": {
      const need = details.need as Record<string, unknown> | undefined;
      const samples = need?.samples;
      return {
        formula:
          "100 × population-weighted mean(composite need, else ACS mobility need)",
        detail:
          typeof samples === "number"
            ? `${samples} tracts with need data in scope`
            : null,
      };
    }

    case "frequency_score": {
      const freq = details.frequency as Record<string, unknown> | undefined;
      const source = String(freq?.source ?? "");

      const rawFreq = freq?.raw_frequency_score;
      const connFactor = freq?.connectivity_factor;
      const adjusted = rawFreq != null && connFactor != null;
      const multNote = adjusted
        ? `raw ${Number(rawFreq).toFixed(0)} × ${Number(connFactor).toFixed(2)} connectivity`
        : null;
      const withMult = (base: string | null): string | null => {
        if (!multNote) return base;
        return base ? `${base} · ${multNote}` : multNote;
      };

      if (source === "tract_pop_weighted") {
        const tracts = freq?.tracts_evaluated;
        return {
          formula:
            "NULL if no stops · 10 if ≤2 weekday departures · else headway score → county/state pop-weighted average",
          detail: withMult(
            tracts != null ? `${tracts} tracts with stop-derived frequency` : null,
          ),
        };
      }
      if (source === "schedule") {
        const headway = freq?.average_median_peak_headway_min;
        const feeds = freq?.feeds_evaluated;
        return {
          formula:
            "Mean per-feed AM-peak headway score, then × (0.5 + 0.5 × connectivity)",
          detail: withMult(
            headway != null
              ? `Avg peak headway ${Number(headway).toFixed(1)} min · ${feeds ?? "?"} feeds`
              : feeds != null
                ? `${feeds} feeds evaluated`
                : null,
          ),
        };
      }
      if (source === "trips_per_stop_percentile") {
        const median = freq?.median_trips_per_stop;
        const pct = freq?.percentile_rank;
        const stops = freq?.stop_count;
        return {
          formula:
            "Percentile rank of median trips/stop, then × (0.5 + 0.5 × connectivity)",
          detail: withMult(
            median != null && stops != null
              ? `Median ${Number(median).toFixed(1)} trips/stop · ${stops} stops${pct != null ? ` · P${(Number(pct) * 100).toFixed(0)}` : ""}`
              : null,
          ),
        };
      }
      const median = freq?.median_trips_per_stop ?? freq?.avg_trips_per_stop;
      const stops = freq?.stop_count;
      return {
        formula:
          "Percentile rank of median trips/stop (fallback when no tract metrics exist)",
        detail: withMult(
          median != null && stops != null
            ? `Median ${Number(median).toFixed(1)} trips/stop · ${stops} stops`
            : null,
        ),
      };
    }

    case "equity_score": {
      const eq = details.equity as Record<string, unknown> | undefined;
      const source = String(eq?.source ?? "heuristic");
      const gap = eq?.absolute_gap ?? eq?.gap;
      const gapPct =
        gap != null && !Number.isNaN(Number(gap))
          ? (Number(gap) * 100).toFixed(1)
          : null;

      if (source === "r5_gap" || source === "r5_accessibility") {
        const low = eq?.low_need_jobs_share ?? eq?.low_need_share ?? eq?.low_need_access;
        const high = eq?.high_need_jobs_share ?? eq?.high_need_share ?? eq?.high_need_access;
        return {
          formula:
            "100 × (1 − |high_need_access − low_need_access| ÷ max(high, low, 0.01))",
          detail:
            low != null && high != null
              ? `Low-need ${pctShare(Number(low))} · high-need ${pctShare(Number(high))}${gapPct != null ? ` · gap ${gapPct}%` : ""} · r5`
              : gapPct != null
                ? `Reachability gap ${gapPct}% · r5 accessibility run`
                : "Uses latest r5 accessibility run",
        };
      }

      const low = eq?.low_need_share ?? eq?.low_need_access;
      const high = eq?.high_need_share ?? eq?.high_need_access;
      return {
        formula:
          "100 × (1 − max(0, low_need_access − high_need_access))",
        detail:
          low != null && high != null
            ? `Lower-need tracts ${pctShare(Number(low))} reachable · upper ${pctShare(Number(high))}${gapPct != null ? ` · gap ${gapPct}%` : ""}`
            : gapPct != null
              ? `Reachability gap ${gapPct}%`
              : reachabilityMinutes
                ? `${reachabilityMinutes} min destination budget`
                : null,
      };
    }

    case "travel_time_score":
    case "transit_travel_time_score": {
      const tt = (details.transit_travel_time ?? details.travel_time) as Record<string, unknown> | undefined;
      const budget = tt?.budget_minutes ?? reachabilityMinutes ?? null;
      const median = tt?.actual_median_minutes;
      const source = String(tt?.source ?? "");
      const meeting = tt?.tracts_meeting_budget;
      const total = tt?.tracts_total ?? tt?.samples;
      const noTransit = tt?.tracts_no_transit;
      const meets = tt?.meets_budget;

      let medianVsBudget: string | null = null;
      if (median != null && budget != null) {
        const cmp =
          typeof meets === "boolean"
            ? meets ? "<" : ">"
            : Number(median) <= Number(budget) ? "<" : ">";
        medianVsBudget = `${Number(median).toFixed(0)} min ${cmp} ${budget} min`;
      }

      const parts: string[] = [];
      if (medianVsBudget) parts.push(medianVsBudget);
      if (meeting != null && total != null)
        parts.push(`${meeting}/${total} tracts meet budget`);
      if (noTransit != null && Number(noTransit) > 0)
        parts.push(`${noTransit} tracts no transit`);
      if (source === "r5_accessibility") parts.push("r5");

      return {
        formula: "% of all tracts where transit travel time ≤ budget (0 = no transit route)",
        detail:
          parts.length > 0
            ? parts.join(" · ")
            : reachabilityMinutes
              ? `Budget ${reachabilityMinutes} min`
              : null,
      };
    }

    case "walking_travel_time_score": {
      const wt = details.walking_travel_time as Record<string, unknown> | undefined;
      const budget = wt?.budget_minutes ?? reachabilityMinutes ?? null;
      const median = wt?.actual_median_minutes;
      const source = String(wt?.source ?? "");
      const meeting = wt?.tracts_meeting_budget;
      const total = wt?.tracts_total ?? wt?.samples;
      const meets = wt?.meets_budget;

      let medianVsBudget: string | null = null;
      if (median != null && budget != null) {
        const cmp =
          typeof meets === "boolean"
            ? meets ? "<" : ">"
            : Number(median) <= Number(budget) ? "<" : ">";
        medianVsBudget = `${Number(median).toFixed(0)} min ${cmp} ${budget} min`;
      }

      const parts: string[] = [];
      if (medianVsBudget) parts.push(medianVsBudget);
      if (meeting != null && total != null)
        parts.push(`${meeting}/${total} tracts meet budget`);
      if (source === "r5_accessibility") parts.push("r5");

      return {
        formula: "% of tracts where straight-line walking time ≤ budget (always computed)",
        detail:
          parts.length > 0
            ? parts.join(" · ")
            : reachabilityMinutes
              ? `Budget ${reachabilityMinutes} min`
              : null,
      };
    }

    case "transit_connectivity_score": {
      const tcs = details.transit_connectivity as Record<string, unknown> | undefined;
      const reachable = tcs?.poi_reachable_60min;
      const total = tcs?.poi_total_county;
      return {
        formula: "100 × (POIs reachable within 60 min ÷ total POIs in county)",
        detail:
          reachable != null && total != null
            ? `${reachable}/${total} county POIs within 60 min · r5`
            : "Uses latest r5 accessibility run",
      };
    }

    case "accessibility_score": {
      const acc = details.accessibility as Record<string, unknown> | undefined;
      const source = String(acc?.source ?? "");
      if (source === "r5_accessibility") {
        const tracts = acc?.n_tracts;
        return {
          formula:
            "Population-weighted mean(connectivity_score); null tracts count as 0",
          detail:
            tracts != null
              ? `${tracts} tracts in r5 accessibility run`
              : "Uses latest r5 accessibility run",
        };
      }
      const mean = acc?.weighted_mean_km;
      const hubs = acc?.hub_stop_count;
      const tracts = acc?.tract_count;
      return {
        formula:
          "100 ÷ (1 + log(1 + pop-weighted km to nearest bus hub))",
        detail:
          mean != null
            ? `Mean ${Number(mean).toFixed(2)} km · hub stops (route_type 3): ${hubs ?? "?"} · ${tracts ?? "?"} tracts`
            : "Nearest hub = GTFS bus (route_type 3)",
      };
    }

    default:
      return { formula: "", detail: null };
  }
}
