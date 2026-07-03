export function AboutContent() {
  return (
    <>
      <header className="mb-8">
        <div className="flex flex-col gap-1.5">
          <h1 className="text-3xl font-semibold tracking-tight text-fg-display">
            About
          </h1>
          <p className="text-xs font-semibold uppercase tracking-[0.2em] text-accent-muted">
            Kansas Transit Intelligence Platform Data
          </p>
        </div>
      </header>

      <article className="mx-auto max-w-3xl space-y-10 rounded-lg border border-surface-border bg-white p-6 text-fg-soft shadow-sm dark:bg-surface-raised sm:p-8">
        <section className="space-y-4">
          <p className="text-base leading-relaxed">
            The Kansas Transit Intelligence Platform provides a comprehensive
            transit dataset focused exclusively on the State of Kansas,
            including transit stops, routes, schedules, service frequency, and
            related mobility infrastructure across urban and rural communities.
          </p>
          <p className="text-base leading-relaxed">
            The platform aggregates publicly available General Transit Feed
            Specification (GTFS) data from Kansas transit agencies and
            supplements missing information through published schedules, route
            maps, and regional transportation datasets. Spatial and operational
            data are limited to Kansas-based transit systems and geographic
            boundaries.
          </p>
        </section>

        <section className="space-y-4">
          <h2 className="text-xl font-semibold tracking-tight text-fg-secondary">
            Kansas Transit Intelligence Performance Score
          </h2>
          <p className="text-base leading-relaxed">
            The Kansas Transit Intelligence Performance Score measures more than
            basic transit access. The score evaluates transit effectiveness
            across Kansas communities by analyzing factors such as:
          </p>
          <ul className="list-disc space-y-2 pl-6 text-base leading-relaxed">
            <li>Connectivity between transit routes</li>
            <li>
              Accessibility to employment centers within a 30-minute transit
              trip
            </li>
            <li>Transit service frequency and coverage</li>
            <li>Workforce utilization of transit services</li>
            <li>Regional mobility connectivity</li>
          </ul>
          <p className="text-base leading-relaxed">
            Communities and neighborhoods within Kansas are evaluated and
            assigned comparative performance scores to support statewide
            transportation planning, transit investment prioritization, and
            mobility equity analysis.
          </p>
        </section>

        <section className="space-y-4">
          <h2 className="text-xl font-semibold tracking-tight text-fg-secondary">
            Kansas Transit Intelligence Metrics
          </h2>
          <p className="text-base leading-relaxed">
            The platform provides a comprehensive set of transit and mobility
            metrics for Kansas cities, counties, metropolitan regions, rural
            communities, transportation analysis zones (TAZs), and other planning
            geographies.
          </p>
          <p className="text-base leading-relaxed">
            The Kansas Transit Intelligence Platform enables planners, agencies,
            and policymakers to evaluate:
          </p>
          <ul className="list-disc space-y-2 pl-6 text-base leading-relaxed">
            <li>Transit accessibility</li>
            <li>Job and workforce connectivity</li>
            <li>Transit service quality</li>
            <li>Equity and underserved population impacts</li>
            <li>Economic development potential</li>
            <li>Public health and mobility outcomes</li>
            <li>Rural and urban transportation gaps</li>
          </ul>
          <p className="text-base leading-relaxed">
            The platform delivers a statewide snapshot of transit system
            performance and mobility conditions across Kansas while supporting
            data-driven transportation planning and infrastructure
            decision-making.
          </p>
        </section>
      </article>
    </>
  );
}
