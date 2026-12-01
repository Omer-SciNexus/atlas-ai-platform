import type { Metadata } from "next";
import { Suspense } from "react";

import { AgentsView } from "@/features/agents/agents-view";

export const metadata: Metadata = { title: "Agents" };

export default function AgentsPage() {
  // The open run is in the address (?run=), which is only known in the browser.
  return (
    <Suspense>
      <AgentsView />
    </Suspense>
  );
}
