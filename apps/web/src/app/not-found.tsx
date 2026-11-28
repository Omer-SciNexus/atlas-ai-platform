import Link from "next/link";

import { AtlasMark } from "@/components/atlas-mark";
import { buttonClass } from "@/components/ui/button";

export default function NotFound() {
  return (
    <main className="flex min-h-dvh flex-col items-center justify-center p-6 text-center">
      <AtlasMark className="size-9" />
      <p className="mt-6 font-mono text-xs text-muted">404</p>
      <h1 className="mt-1 text-2xl font-semibold tracking-tight">Page not found</h1>
      <p className="mt-2 text-sm text-muted">This address does not exist in Atlas.</p>
      <Link href="/ask" className={`${buttonClass("primary")} mt-6`}>
        Go to Ask
      </Link>
    </main>
  );
}
