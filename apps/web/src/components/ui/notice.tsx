import { CircleAlert, Info, TriangleAlert } from "lucide-react";
import type { ReactNode } from "react";

import { ApiError, errorMessage } from "@/lib/api/client";
import { cn } from "@/lib/cn";

const TONES = {
  info: { icon: Info, box: "border-line bg-subtle", mark: "text-muted" },
  warn: { icon: TriangleAlert, box: "border-warn/25 bg-warn-soft", mark: "text-warn" },
  danger: { icon: CircleAlert, box: "border-danger/25 bg-danger-soft", mark: "text-danger" },
} as const;

export function Notice({
  tone = "info",
  className,
  children,
}: {
  tone?: keyof typeof TONES;
  className?: string;
  children: ReactNode;
}) {
  const { icon: Icon, box, mark } = TONES[tone];
  return (
    <div
      role={tone === "info" ? "status" : "alert"}
      className={cn(
        "flex items-start gap-2.5 rounded-lg border px-3 py-2.5 text-[13px] leading-5 text-ink",
        box,
        className,
      )}
    >
      <Icon aria-hidden className={cn("mt-0.5 size-4 shrink-0", mark)} />
      <div className="min-w-0 flex-1">{children}</div>
    </div>
  );
}

/** An API failure, with the request id to quote when asking for help. */
export function ErrorNotice({ error, className }: { error: unknown; className?: string }) {
  const requestId = error instanceof ApiError ? error.requestId : null;
  return (
    <Notice tone="danger" className={className}>
      <p>{errorMessage(error)}</p>
      {requestId && <p className="mt-1 font-mono text-xs text-muted">Request {requestId}</p>}
    </Notice>
  );
}
