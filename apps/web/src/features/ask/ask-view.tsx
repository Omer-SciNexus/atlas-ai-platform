"use client";

import { History, Plus } from "lucide-react";
import Link from "next/link";
import { useCallback, useEffect, useRef, useState } from "react";

import { Button } from "@/components/ui/button";
import { ErrorNotice } from "@/components/ui/notice";
import { Spinner } from "@/components/ui/spinner";
import { useCan, useConversations, useDocuments } from "@/lib/api/hooks";

import { useAsk } from "./ask-provider";
import { Composer, DEFAULT_HINT } from "./composer";
import { ConversationPanel } from "./conversation-list";
import { SourcesPanel } from "./sources-panel";
import { TurnView } from "./turn-view";

/** Which answer's sources are open, and which source is in focus. */
interface Selection {
  turnId: string;
  source: number | null;
}

const LINK = "font-medium text-ink underline decoration-line-strong underline-offset-4 hover:decoration-ink";

/** What there is to answer from, shown under the first question box. */
function LibraryHint() {
  const documents = useDocuments();
  const canUpload = useCan("documents:write");
  if (!documents.isSuccess) return <p>{DEFAULT_HINT}</p>;

  const ready = documents.data.pages
    .flatMap((page) => page.items)
    .filter((document) => document.status === "ready").length;

  if (ready === 0) {
    return (
      <p>
        There are no documents ready to answer from yet.{" "}
        <Link href="/documents" className={LINK}>
          {canUpload ? "Upload a document" : "See documents"}
        </Link>
      </p>
    );
  }
  return (
    <p className="inline-flex flex-wrap items-center justify-center gap-x-2 gap-y-1">
      <span aria-hidden className="size-1.5 rounded-full bg-ok" />
      <span>
        Answering from{" "}
        <Link href="/documents" className={LINK}>
          {/* Only the first page of documents is loaded here, so a longer list is "20+". */}
          {ready}
          {documents.hasNextPage ? "+" : ""} {ready === 1 ? "document" : "documents"}
        </Link>
        . You can ask follow-up questions.
      </span>
    </p>
  );
}

/** The thread's title: the stored conversation's, or the first question while it is new. */
function useThreadTitle(): string {
  const { conversationId, turns } = useAsk();
  const conversations = useConversations();
  const stored = conversations.data?.find((c) => c.id === conversationId);
  return stored?.title ?? turns[0]?.question ?? "New conversation";
}

export function AskView() {
  const { turns, busy, opening, openError, ask, stop, clear } = useAsk();
  const [selection, setSelection] = useState<Selection | null>(null);
  const [drawerOpen, setDrawerOpen] = useState(false);
  const title = useThreadTitle();
  const scroller = useRef<HTMLDivElement>(null);
  // Follow the answer as it grows, unless the user has scrolled up to read.
  const following = useRef(true);

  useEffect(() => {
    const element = scroller.current;
    if (element && following.current) element.scrollTop = element.scrollHeight;
  }, [turns]);

  const closeSources = useCallback(() => setSelection(null), []);
  const closeDrawer = useCallback(() => setDrawerOpen(false), []);
  const selectedTurn = selection ? turns.find((t) => t.id === selection.turnId) : undefined;
  const empty = turns.length === 0 && !opening;

  const onAsk = (question: string) => {
    following.current = true;
    ask(question);
  };

  return (
    <div className="flex min-h-0 flex-1">
      <ConversationPanel drawerOpen={drawerOpen} onCloseDrawer={closeDrawer} />

      <section className="flex min-w-0 flex-1 flex-col">
        {/* On a wide screen a new thread needs no header: the list is beside it. */}
        <div
          className={`flex h-12 shrink-0 items-center gap-2 border-b border-line px-2 md:px-6 ${empty ? "xl:hidden" : ""}`}
        >
          <Button
            variant="ghost"
            size="icon"
            aria-label="Show conversations"
            title="Conversations"
            onClick={() => setDrawerOpen(true)}
            className="xl:hidden"
          >
            <History aria-hidden className="size-4" />
          </Button>
          <p className="min-w-0 flex-1 truncate text-[13px] text-muted xl:pl-2" title={empty ? undefined : title}>
            {empty ? "New conversation" : title}
          </p>
          {!empty && (
            <Button
              variant="secondary"
              size="sm"
              onClick={() => {
                clear();
                setSelection(null);
              }}
            >
              <Plus aria-hidden className="size-3.5" />
              New<span className="hidden sm:inline"> conversation</span>
            </Button>
          )}
        </div>

        {empty ? (
          <div className="flex-1 overflow-y-auto">
            <div className="mx-auto flex min-h-full w-full max-w-2xl flex-col justify-center px-4 pt-10 pb-[14vh] md:px-8">
              <h1 className="text-center text-[28px] leading-9 font-semibold tracking-tight sm:text-[32px] sm:leading-10">
                Ask your documents
              </h1>
              <p className="mx-auto mt-3 max-w-md text-center text-sm leading-6 text-balance text-muted">
                Atlas answers from your organization&apos;s documents and shows the quote behind each
                statement.
              </p>
              {openError !== null && <ErrorNotice error={openError} className="mt-6" />}
              <div className="mt-8">
                <Composer busy={busy} onStop={stop} onAsk={onAsk} hint={<LibraryHint />} />
              </div>
            </div>
          </div>
        ) : (
          <>
            <div
              ref={scroller}
              className="min-h-0 flex-1 overflow-y-auto px-4 md:px-8"
              onScroll={(event) => {
                const element = event.currentTarget;
                following.current =
                  element.scrollHeight - element.scrollTop - element.clientHeight < 80;
              }}
            >
              {opening ? (
                <p className="flex items-center justify-center gap-2 py-16 text-[13px] text-muted" role="status">
                  <Spinner className="size-3.5" /> Opening the conversation…
                </p>
              ) : (
                <div className="mx-auto w-full max-w-3xl divide-y divide-line pb-4">
                  {turns.map((turn) => (
                    <TurnView
                      key={turn.id}
                      turn={turn}
                      focusedSource={selection?.turnId === turn.id ? selection.source : null}
                      onOpenSource={(source) => setSelection({ turnId: turn.id, source })}
                    />
                  ))}
                </div>
              )}
            </div>
            <div className="shrink-0 px-4 pb-4 md:px-8">
              <div className="mx-auto w-full max-w-3xl">
                {openError !== null && <ErrorNotice error={openError} className="mb-3" />}
                <Composer busy={busy} onStop={stop} onAsk={onAsk} />
              </div>
            </div>
          </>
        )}
      </section>

      {selectedTurn && selection && (
        <SourcesPanel turn={selectedTurn} focusedSource={selection.source} onClose={closeSources} />
      )}
    </div>
  );
}
