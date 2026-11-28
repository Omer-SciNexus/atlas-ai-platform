"use client";

import { Library, Search, ShieldAlert, ShieldCheck } from "lucide-react";
import Link from "next/link";

import { Button } from "@/components/ui/button";
import { CopyButton } from "@/components/ui/copy-button";
import { Notice } from "@/components/ui/notice";
import { Spinner } from "@/components/ui/spinner";
import { cn } from "@/lib/cn";

import { citedSources, isActive, rewrittenQuery, type Turn } from "./thread";

interface TurnViewProps {
  turn: Turn;
  /** The source shown in the side panel for this turn, if any. */
  focusedSource: number | null;
  onOpenSource: (source: number | null) => void;
}

/** A question longer than this is set in body size, so it does not fill the screen. */
const HEADING_MAX_CHARS = 140;

function CitationChip({
  turn,
  source,
  focused,
  onOpen,
}: {
  turn: Turn;
  source: number;
  focused: boolean;
  onOpen: () => void;
}) {
  const title = turn.sources[source]?.document_title ?? "Source";
  return (
    <button
      type="button"
      onClick={onOpen}
      title={title}
      aria-label={`Source ${source + 1}: ${title}`}
      className={cn(
        "mx-0.5 inline-flex h-[18px] min-w-[18px] -translate-y-px items-center justify-center rounded-[5px] px-1 align-baseline font-mono text-[11px] font-semibold transition-colors",
        focused
          ? "bg-accent text-accent-ink"
          : "bg-accent-soft text-accent hover:bg-accent hover:text-accent-ink",
      )}
    >
      {source + 1}
    </button>
  );
}

const GROUNDING = "inline-flex items-center gap-1.5 text-[13px] font-medium";

function Grounding({ cited, turn }: { cited: number; turn: Turn }) {
  if (turn.refused) return null;
  if (turn.sources.length === 0) {
    return <span className={cn(GROUNDING, "text-muted")}>No matching passages</span>;
  }
  if (turn.grounded) {
    return (
      <span className={cn(GROUNDING, "text-ok")}>
        <ShieldCheck aria-hidden className="size-4" />
        Grounded in {cited} {cited === 1 ? "source" : "sources"}
      </span>
    );
  }
  return (
    <span className={cn(GROUNDING, "text-warn")}>
      <ShieldAlert aria-hidden className="size-4" />
      No supporting quote
    </span>
  );
}

export function TurnView({ turn, focusedSource, onOpenSource }: TurnViewProps) {
  const active = isActive(turn);
  const text = turn.segments.map((s) => s.text).join("");
  const hasText = text.trim().length > 0;
  const cited = [...new Set(turn.segments.flatMap(citedSources))].sort((a, b) => a - b);
  const longQuestion = turn.question.length > HEADING_MAX_CHARS || turn.question.includes("\n");
  const searched = rewrittenQuery(turn);

  return (
    <article className="animate-rise py-8">
      <h2
        className={cn(
          "font-semibold tracking-tight whitespace-pre-wrap",
          longQuestion ? "text-base leading-6" : "text-[22px] leading-8 text-balance",
        )}
      >
        {turn.question}
      </h2>
      {searched && (
        // A follow-up is searched as a standalone question; show what was searched for.
        <p className="mt-1.5 flex items-start gap-1.5 text-[13px] leading-5 text-muted">
          <Search aria-hidden className="mt-0.5 size-3.5 shrink-0 text-faint" />
          <span>
            Searched for: <span className="text-ink/80">{searched}</span>
          </span>
        </p>
      )}

      <div className="mt-4 space-y-4">
        {turn.phase === "retrieving" && (
          <p className="flex items-center gap-2 text-sm text-muted" role="status">
            <Spinner className="size-3.5" /> Searching your documents…
          </p>
        )}
        {turn.phase === "answering" && !hasText && (
          <p className="flex items-center gap-2 text-sm text-muted" role="status">
            <Spinner className="size-3.5" /> Reading {turn.sources.length}{" "}
            {turn.sources.length === 1 ? "passage" : "passages"}…
          </p>
        )}

        {hasText && (
          <div
            className="text-[15px] leading-7 whitespace-pre-wrap text-ink/90"
            // Announce the finished answer once, not every streamed word.
            aria-live="polite"
            aria-busy={active}
          >
            {turn.segments.map((segment, index) => (
              <span key={index}>
                {segment.text}
                {citedSources(segment).map((source) => (
                  <CitationChip
                    key={source}
                    turn={turn}
                    source={source}
                    focused={focusedSource === source}
                    onOpen={() => onOpenSource(source)}
                  />
                ))}
              </span>
            ))}
            {active && (
              <span aria-hidden className="ml-0.5 inline-block h-4 w-0.5 animate-blink bg-ink align-middle" />
            )}
          </div>
        )}

        {turn.phase === "stopped" && <p className="text-sm text-muted">Stopped.</p>}

        {turn.phase === "failed" && (
          <Notice tone="danger">
            <p>{turn.error}</p>
            {turn.errorStatus === 503 && (
              <p className="mt-1">
                You can still{" "}
                <Link
                  href={`/search?q=${encodeURIComponent(turn.question)}`}
                  className="font-medium underline underline-offset-2"
                >
                  search the passages
                </Link>{" "}
                for this question.
              </p>
            )}
          </Notice>
        )}

        {turn.phase === "done" && !turn.grounded && !turn.refused && turn.sources.length > 0 && (
          <Notice tone="warn">
            Nothing in this answer is backed by a quote from your documents. Check it before
            you rely on it.
          </Notice>
        )}

        {turn.phase === "done" && cited.length > 0 && (
          <ul aria-label="Cited documents" className="flex flex-wrap gap-1.5">
            {cited.map((index) => {
              const source = turn.sources[index];
              if (!source) return null;
              return (
                <li key={index} className="min-w-0">
                  <button
                    type="button"
                    onClick={() => onOpenSource(index)}
                    className={cn(
                      "flex h-7 max-w-full items-center gap-2 rounded-lg border bg-surface pr-2.5 pl-1 text-xs transition-colors",
                      focusedSource === index
                        ? "border-accent"
                        : "border-line hover:border-line-strong hover:bg-subtle",
                    )}
                  >
                    <span className="flex h-[18px] min-w-[18px] items-center justify-center rounded-[5px] bg-accent-soft px-1 font-mono text-[11px] font-semibold text-accent">
                      {index + 1}
                    </span>
                    <span className="truncate font-medium">{source.document_title}</span>
                    {source.page !== null && (
                      <span className="shrink-0 text-muted">p. {source.page}</span>
                    )}
                  </button>
                </li>
              );
            })}
          </ul>
        )}

        {turn.phase === "done" && (
          <div className="flex flex-wrap items-center gap-x-1 gap-y-1.5">
            <span className="mr-2 empty:hidden">
              <Grounding cited={cited.length} turn={turn} />
            </span>
            {turn.sources.length > 0 && (
              <Button variant="ghost" size="sm" onClick={() => onOpenSource(null)}>
                <Library aria-hidden className="size-3.5" />
                {turn.sources.length} {turn.sources.length === 1 ? "passage" : "passages"} read
              </Button>
            )}
            {hasText && <CopyButton text={text.trim()} />}
            {/* A stored answer has its model but not its token counts. */}
            {turn.model && (
              <span className="ml-auto font-mono text-[11px] text-muted">
                {turn.model}
                {turn.usage &&
                  ` · ${turn.usage.input_tokens.toLocaleString("en")} in / ${turn.usage.output_tokens.toLocaleString("en")} out`}
              </span>
            )}
          </div>
        )}
      </div>
    </article>
  );
}
