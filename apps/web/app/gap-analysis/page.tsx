import { Suspense } from "react";
import { GapAnalysisView } from "@/components/GapAnalysisView";

export default function GapAnalysisPage() {
  return (
    <Suspense fallback={<p className="p-4 text-sm text-fg-muted">Loading gap analysis…</p>}>
      <GapAnalysisView />
    </Suspense>
  );
}
