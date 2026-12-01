"use client";

import { ArrowRight, ShieldCheck } from "lucide-react";
import { useState } from "react";

import { AtlasMark } from "@/components/atlas-mark";
import { Button } from "@/components/ui/button";
import { Notice } from "@/components/ui/notice";
import { Spinner } from "@/components/ui/spinner";
import { useAuth } from "@/lib/auth/auth-provider";
import { config } from "@/lib/config";

const POINTS = [
  {
    title: "Every statement shows its source",
    text: "Answers come with the exact quote from your document that supports them.",
  },
  {
    title: "Your organization's data only",
    text: "The database itself keeps each organization's documents apart.",
  },
  {
    title: "A record of what happened",
    text: "Uploads, deletions and questions are written to an audit log that cannot be edited.",
  },
];

const DEMO_USERS = [
  { name: "alice", organization: "Acme Financial", role: "admin" },
  { name: "bob", organization: "Acme Financial", role: "viewer" },
  { name: "carol", organization: "Globex Retail", role: "owner" },
];

function Chip({ children }: { children: number }) {
  return (
    <span className="mx-0.5 inline-flex h-[18px] min-w-[18px] -translate-y-px items-center justify-center rounded-[5px] bg-accent-soft px-1 font-mono text-[11px] font-semibold text-accent">
      {children}
    </span>
  );
}

/** A still picture of an answer with its source. It shows the product; it is not real data. */
function AnswerPreview() {
  return (
    <div aria-hidden className="relative select-none">
      <div className="rounded-xl border border-line bg-surface shadow-pop">
        <div className="p-6">
          <p className="font-mono text-[11px] tracking-wide text-faint uppercase">Example</p>
          <p className="mt-2 text-lg leading-7 font-semibold tracking-tight">
            How much cash did we hold at the end of the year?
          </p>
          <p className="mt-3 text-sm leading-6 text-ink/85">
            Cash and cash equivalents were $412.6 million at year end, up from $318.2 million a
            year earlier.
            <Chip>{1}</Chip> The increase came mainly from operating cash flow.
            <Chip>{1}</Chip>
            <Chip>{2}</Chip>
          </p>
          <p className="mt-4 flex items-center gap-1.5 text-[13px] font-medium text-ok">
            <ShieldCheck className="size-4" />
            Grounded in 2 sources
          </p>
        </div>
        <div className="rounded-b-xl border-t border-line bg-subtle p-4">
          <div className="rounded-lg border border-line bg-surface p-3.5">
            <div className="flex items-center gap-2.5">
              <span className="flex h-5 min-w-5 items-center justify-center rounded-[5px] bg-accent-soft px-1 font-mono text-[11px] font-semibold text-accent">
                1
              </span>
              <p className="flex-1 truncate text-[13px] font-medium">Annual report 2025</p>
              <span className="text-xs text-muted">Page 41</span>
            </div>
            <p className="mt-2.5 text-[13px] leading-6 text-ink/80">
              As of December 31, <mark>we had cash and cash equivalents of $412.6 million</mark>,
              compared with $318.2 million a year earlier. The increase was driven primarily by
              operating cash flow.
            </p>
          </div>
        </div>
      </div>
    </div>
  );
}

export function SignInScreen() {
  const { signIn } = useAuth();
  const [state, setState] = useState<"idle" | "redirecting" | "failed">("idle");

  async function start() {
    setState("redirecting");
    try {
      await signIn(window.location.pathname + window.location.search);
    } catch {
      // The identity provider could not be reached, so no redirect happened.
      setState("failed");
    }
  }

  return (
    <div className="grid min-h-dvh lg:grid-cols-[minmax(26rem,2fr)_3fr]">
      <section className="flex flex-col px-6 py-6 sm:px-10 sm:py-8">
        <div className="flex items-center gap-2">
          <AtlasMark className="size-6" />
          <span className="text-[15px] font-semibold tracking-tight">Atlas</span>
        </div>

        <div className="flex flex-1 items-center py-12">
          <div className="mx-auto w-full max-w-sm">
            <h1 className="text-2xl font-semibold tracking-tight">Sign in to Atlas</h1>
            <p className="mt-2 text-sm leading-6 text-muted">
              Use your organization account. You will be sent to your identity provider and back.
            </p>
            <Button
              size="lg"
              className="mt-7 w-full"
              onClick={() => void start()}
              disabled={state === "redirecting"}
            >
              {state === "redirecting" ? <Spinner /> : null}
              Continue with single sign-on
              {state !== "redirecting" && <ArrowRight aria-hidden className="size-4" />}
            </Button>
            {state === "failed" && (
              <Notice tone="danger" className="mt-4">
                The identity provider could not be reached. Check that it is running, then try again.
              </Notice>
            )}

            {config.showDemoUsers && (
              <div className="mt-10">
                <div className="flex items-baseline justify-between">
                  <p className="text-xs font-medium text-ink">Local demo accounts</p>
                  <p className="text-xs text-muted">Password = user name</p>
                </div>
                <table className="mt-2.5 w-full border-t border-line text-[13px]">
                  <tbody className="divide-y divide-line">
                    {DEMO_USERS.map((user) => (
                      <tr key={user.name}>
                        <td className="py-2 font-mono text-xs">{user.name}</td>
                        <td className="py-2 text-muted">{user.organization}</td>
                        <td className="py-2 text-right text-muted">{user.role}</td>
                      </tr>
                    ))}
                  </tbody>
                </table>
              </div>
            )}
          </div>
        </div>

        <p className="text-xs text-muted">Multi-tenant AI knowledge platform</p>
      </section>

      <section className="relative hidden overflow-hidden border-l border-line bg-subtle lg:flex lg:items-center lg:justify-center">
        <div aria-hidden className="dot-grid absolute inset-0" />
        <div className="relative w-full max-w-xl px-10 py-12">
          <h2 className="text-[28px] leading-9 font-semibold tracking-tight text-balance">
            Answers from your company&apos;s documents, with the proof attached.
          </h2>
          <div className="mt-8">
            <AnswerPreview />
          </div>
          <ul className="mt-9 grid gap-x-6 gap-y-5 sm:grid-cols-3">
            {POINTS.map(({ title, text }) => (
              <li key={title} className="border-t border-line-strong pt-3">
                <p className="text-[13px] leading-5 font-medium">{title}</p>
                <p className="mt-1 text-xs leading-5 text-muted">{text}</p>
              </li>
            ))}
          </ul>
        </div>
      </section>
    </div>
  );
}
