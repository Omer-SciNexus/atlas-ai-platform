import { ChevronRight } from "lucide-react";
import type { ReactNode } from "react";

import { cn } from "@/lib/cn";

/** A box that opens and closes, built on <details> so it works with the keyboard as is. */
export function Disclosure({
  summary,
  aside,
  defaultOpen = false,
  className,
  children,
}: {
  summary: ReactNode;
  /** Shown at the right of the summary line. */
  aside?: ReactNode;
  defaultOpen?: boolean;
  className?: string;
  children: ReactNode;
}) {
  return (
    <details open={defaultOpen} className={cn("group rounded-xl border border-line bg-surface", className)}>
      <summary className="flex list-none items-center gap-2 rounded-xl px-3.5 py-2.5 text-[13px] font-medium select-none hover:bg-subtle/70 [&::-webkit-details-marker]:hidden">
        <ChevronRight aria-hidden className="size-3.5 shrink-0 text-faint transition-transform group-open:rotate-90" />
        <span className="min-w-0 flex-1">{summary}</span>
        {aside}
      </summary>
      <div className="border-t border-line px-3.5 py-3">{children}</div>
    </details>
  );
}
