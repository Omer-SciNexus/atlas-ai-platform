"use client";

import { RotateCcw } from "lucide-react";

import { Page } from "@/components/shell";
import { Button } from "@/components/ui/button";
import { ErrorNotice } from "@/components/ui/notice";

/**
 * Shown in place of a page that failed while it rendered. The sidebar stays, so the user can
 * go to another page or try this one again.
 */
export default function AppError({ error, retry }: { error: unknown; retry: () => void }) {
  return (
    <Page title="Something went wrong" description="This page stopped working. The other pages still work.">
      <ErrorNotice error={error} />
      <Button className="mt-4" onClick={() => retry()}>
        <RotateCcw aria-hidden className="size-3.5" />
        Try again
      </Button>
    </Page>
  );
}
