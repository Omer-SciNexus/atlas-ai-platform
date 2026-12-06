"use client";

import { X } from "lucide-react";
import { useEffect, useRef } from "react";

import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { SourceCard } from "@/components/source-card";
import { useDismiss, useMediaQuery, useModalFocus } from "@/lib/overlay";

import { quotesFrom, type Turn } from "./thread";

interface SourcesPanelProps {
  turn: Turn;
  /** The source to bring into view, or null to show the list from the top. */
  focusedSource: number | null;
  onClose: () => void;
}

/** Tailwind's `lg` breakpoint: from here on the panel is a column beside the thread. */
const WIDE = "(min-width: 64rem)";

/** The passages the answer was written from. A column on wide screens, an overlay on small ones. */
export function SourcesPanel({ turn, focusedSource, onClose }: SourcesPanelProps) {
  const focused = useRef<HTMLLIElement>(null);
  const panel = useRef<HTMLElement>(null);
  // As an overlay the panel covers the thread, so it is a modal dialog; as a column it is not.
  const overlay = !useMediaQuery(WIDE);
  useDismiss(true, onClose);
  useModalFocus(overlay, panel);

  useEffect(() => {
    focused.current?.scrollIntoView({ block: "nearest", behavior: "smooth" });
  }, [turn.id, focusedSource]);

  return (
    <>
      <div aria-hidden onClick={onClose} className="fixed inset-0 z-20 bg-black/40 lg:hidden" />
      <aside
        ref={panel}
        aria-label="Sources"
        role={overlay ? "dialog" : undefined}
        aria-modal={overlay ? true : undefined}
        tabIndex={-1}
        className="fixed inset-y-0 right-0 z-30 flex w-[min(26rem,100vw)] animate-slide-in flex-col border-l border-line bg-subtle shadow-pop outline-none lg:static lg:z-auto lg:w-[26rem] lg:shrink-0 lg:shadow-none"
      >
        <header className="flex h-12 shrink-0 items-center gap-3 border-b border-line pr-2 pl-4">
          <h2 className="text-[13px] font-semibold">Sources</h2>
          <p className="min-w-0 flex-1 truncate text-[13px] text-muted" title={turn.question}>
            {turn.question}
          </p>
          <Button variant="ghost" size="icon" aria-label="Close sources" onClick={onClose}>
            <X aria-hidden className="size-4" />
          </Button>
        </header>
        <ol className="flex-1 space-y-2.5 overflow-y-auto p-3">
          {turn.sources.map((source) => {
            const quotes = quotesFrom(turn, source.index);
            const isFocused = source.index === focusedSource;
            return (
              <li key={source.chunk_id} ref={isFocused ? focused : undefined}>
                <SourceCard
                  source={source}
                  quotes={quotes}
                  focused={isFocused}
                  // Passages the answer did not quote start folded, to keep the quoted ones in view.
                  collapsible={quotes.length === 0}
                  badge={quotes.length > 0 ? <Badge tone="accent">Quoted</Badge> : undefined}
                />
              </li>
            );
          })}
        </ol>
      </aside>
    </>
  );
}
