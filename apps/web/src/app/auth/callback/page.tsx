"use client";

import { useRouter } from "next/navigation";
import { useEffect, useState } from "react";

import { AtlasMark } from "@/components/atlas-mark";
import { Button } from "@/components/ui/button";
import { Spinner } from "@/components/ui/spinner";
import { userManager } from "@/lib/auth/manager";
import { safeReturnTo } from "@/lib/auth/return-to";

// The authorization code can be exchanged only once, but React runs effects twice in
// development. Keeping the promise here makes both runs share one exchange.
let exchange: Promise<string | null> | null = null;

/** Where to go next, or null when this page runs in the hidden iframe of a silent renewal. */
function completeSignIn(): Promise<string | null> {
  exchange ??= userManager()
    .signinCallback()
    .then((user) => {
      // A silent renewal hands the result to the app in the parent window and returns no
      // user. The iframe must stay where it is: it is removed when the renewal is done.
      if (!user) return null;
      const state = user.state as { returnTo?: unknown } | undefined;
      return safeReturnTo(state?.returnTo);
    });
  return exchange;
}

export default function SignInCallbackPage() {
  const router = useRouter();
  const [failed, setFailed] = useState(false);

  useEffect(() => {
    completeSignIn().then(
      (returnTo) => {
        if (returnTo) router.replace(returnTo);
      },
      () => setFailed(true),
    );
  }, [router]);

  return (
    <main className="flex min-h-dvh flex-col items-center justify-center gap-4 p-6 text-center">
      <AtlasMark className="size-9" />
      {failed ? (
        <>
          <h1 className="text-lg font-semibold tracking-tight">Sign-in did not finish</h1>
          <p className="max-w-sm text-sm text-muted">
            The sign-in link was already used or has expired. Start again.
          </p>
          <Button
            onClick={() => {
              exchange = null;
              router.replace("/ask");
            }}
          >
            Back to sign in
          </Button>
        </>
      ) : (
        <p className="flex items-center gap-2 text-[13px] text-muted" role="status">
          <Spinner className="size-3.5" /> Signing you in…
        </p>
      )}
    </main>
  );
}
