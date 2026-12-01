import { Lock } from "lucide-react";
import type { ReactNode } from "react";

/** In place of a page the user's role cannot use. */
export function Locked({ title, children }: { title: string; children: ReactNode }) {
  return (
    <div className="flex flex-col items-center rounded-xl border border-line px-6 py-14 text-center">
      <Lock aria-hidden className="size-5 text-faint" />
      <p className="mt-3 text-sm font-medium">{title}</p>
      <p className="mt-1 max-w-sm text-[13px] leading-5 text-muted">{children}</p>
    </div>
  );
}
