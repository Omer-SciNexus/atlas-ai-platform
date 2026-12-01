"use client";

import { useQuery } from "@tanstack/react-query";
import { Search } from "lucide-react";
import { usePathname, useRouter, useSearchParams } from "next/navigation";
import { useState } from "react";

import { Page } from "@/components/shell";
import { SourceCard } from "@/components/source-card";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { ErrorNotice, Notice } from "@/components/ui/notice";
import { Segmented } from "@/components/ui/segmented";
import { Spinner } from "@/components/ui/spinner";
import { searchPassages } from "@/lib/api/endpoints";
import { queryKeys } from "@/lib/api/hooks";
import type { SearchMode } from "@/lib/api/types";

import { DEFAULT_MODE, formatTimings, MODES, parseMode, scoreMeaning } from "./modes";

/** The API accepts queries up to this length. */
const MAX_QUERY_CHARS = 2000;

function addressFor(pathname: string, query: string, mode: SearchMode): string {
  const params = new URLSearchParams();
  if (query) params.set("q", query);
  if (mode !== DEFAULT_MODE) params.set("mode", mode);
  const search = params.toString();
  return search ? `${pathname}?${search}` : pathname;
}

export function SearchView() {
  const router = useRouter();
  const pathname = usePathname();
  const params = useSearchParams();
  // The query and mode live in the address, so a search can be linked to and survives a reload.
  const query = (params.get("q") ?? "").trim().slice(0, MAX_QUERY_CHARS);
  const mode = parseMode(params.get("mode"));
  const [text, setText] = useState(query);

  const results = useQuery({
    queryKey: queryKeys.search(query, mode),
    queryFn: ({ signal }) => searchPassages(query, mode, signal),
    enabled: query.length > 0,
  });
  const explanation = MODES.find((m) => m.value === mode)?.explanation;

  return (
    <Page
      title="Search"
      description="The passages Atlas would read for a question. No answer is written."
    >
      <form
        role="search"
        className="flex gap-2"
        onSubmit={(event) => {
          event.preventDefault();
          router.replace(addressFor(pathname, text.trim(), mode));
        }}
      >
        <div className="relative flex-1">
          <Search
            aria-hidden
            className="pointer-events-none absolute top-1/2 left-3 size-4 -translate-y-1/2 text-faint"
          />
          <input
            type="search"
            aria-label="Search your documents"
            value={text}
            maxLength={MAX_QUERY_CHARS}
            autoFocus
            onChange={(event) => setText(event.target.value)}
            placeholder="Words or a question"
            className="h-10 w-full rounded-lg border border-line-strong bg-surface pr-3 pl-9 text-sm transition-colors outline-none placeholder:text-faint focus:border-ink/45"
          />
        </div>
        <Button type="submit" size="lg" disabled={!text.trim()}>
          Search
        </Button>
      </form>

      <div className="mt-3 flex flex-col gap-2 sm:flex-row sm:items-center sm:gap-3">
        <Segmented
          label="How to search"
          options={MODES}
          value={mode}
          // Changing the mode searches the query on screen again, the way the address says.
          onChange={(next) => router.replace(addressFor(pathname, query, next))}
        />
        <p className="text-xs leading-5 text-muted">{explanation}</p>
      </div>

      <div className="mt-6 space-y-3">
        {query && results.isPending && (
          <p className="flex items-center gap-2 text-[13px] text-muted" role="status">
            <Spinner className="size-3.5" /> Searching…
          </p>
        )}
        {results.isError && <ErrorNotice error={results.error} />}
        {results.isSuccess && results.data.results.length === 0 && (
          <Notice>No passage matches this. Try other words, or upload a document that covers it.</Notice>
        )}
        {results.isSuccess && results.data.results.length > 0 && (
          <>
            <div className="flex flex-wrap items-center gap-x-3 gap-y-1.5 text-xs text-muted">
              <span>
                {results.data.results.length}{" "}
                {results.data.results.length === 1 ? "passage" : "passages"}, best match first
              </span>
              {results.data.reranked && (
                <span title="A second model read the query with each candidate and put them in a new order">
                  <Badge>Reranked</Badge>
                </span>
              )}
              {formatTimings(results.data.timings_ms) && (
                <span className="font-mono text-[11px] text-faint" title="Time each step took on the server">
                  {formatTimings(results.data.timings_ms)}
                </span>
              )}
            </div>
            <ol className="space-y-2.5">
              {results.data.results.map((source) => (
                <li key={source.chunk_id}>
                  <SourceCard
                    source={source}
                    collapsible
                    scoreTitle={scoreMeaning(results.data.mode, results.data.reranked)}
                  />
                </li>
              ))}
            </ol>
          </>
        )}
      </div>
    </Page>
  );
}
