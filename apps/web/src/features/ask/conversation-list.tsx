"use client";

import { useMutation, useQueryClient } from "@tanstack/react-query";
import { MessageSquarePlus, Trash2, X } from "lucide-react";
import { useRef, useState } from "react";

import { Button } from "@/components/ui/button";
import { ConfirmDialog } from "@/components/ui/confirm-dialog";
import { ErrorNotice } from "@/components/ui/notice";
import { Spinner } from "@/components/ui/spinner";
import { deleteConversation } from "@/lib/api/endpoints";
import { queryKeys, useConversations } from "@/lib/api/hooks";
import type { Conversation } from "@/lib/api/types";
import { cn } from "@/lib/cn";
import { formatDateTime, formatRelativeTime } from "@/lib/format";
import { useDismiss, useModalFocus } from "@/lib/overlay";

import { useAsk } from "./ask-provider";

function ListBody({
  onPicked,
  onDelete,
}: {
  onPicked: () => void;
  onDelete: (conversation: Conversation) => void;
}) {
  const { conversationId, opening, open, clear } = useAsk();
  const conversations = useConversations();
  const items = conversations.data ?? [];

  return (
    <>
      <div className="p-2">
        <Button
          variant="secondary"
          className="w-full justify-start"
          onClick={() => {
            clear();
            onPicked();
          }}
        >
          <MessageSquarePlus aria-hidden className="size-4" />
          New conversation
        </Button>
      </div>

      <div className="min-h-0 flex-1 overflow-y-auto px-2 pb-2">
        <h2 className="px-2 pt-2 pb-1.5 text-xs font-medium text-faint">Recent</h2>
        {conversations.isPending && (
          <p className="flex items-center gap-2 px-2 py-3 text-[13px] text-muted" role="status">
            <Spinner className="size-3.5" /> Loading…
          </p>
        )}
        {conversations.isError && <ErrorNotice error={conversations.error} className="mx-1" />}
        {conversations.isSuccess && items.length === 0 && (
          <p className="px-2 py-1 text-[13px] leading-5 text-muted">
            Your questions are saved here, so you can come back to them.
          </p>
        )}
        <ul className="space-y-px">
          {items.map((conversation) => {
            const current = conversation.id === (opening ?? conversationId);
            return (
              <li key={conversation.id} className="group relative">
                <button
                  type="button"
                  aria-current={current ? "true" : undefined}
                  onClick={() => {
                    if (conversation.id !== conversationId) open(conversation.id);
                    onPicked();
                  }}
                  className={cn(
                    "flex w-full flex-col rounded-md py-1.5 pr-9 pl-2 text-left transition-colors",
                    current ? "bg-raised" : "hover:bg-raised/60",
                  )}
                >
                  <span className="truncate text-[13px] leading-5 font-medium" title={conversation.title}>
                    {conversation.title}
                  </span>
                  <time
                    dateTime={conversation.updated_at}
                    title={formatDateTime(conversation.updated_at)}
                    className="text-xs leading-4 text-muted"
                  >
                    {formatRelativeTime(conversation.updated_at)}
                  </time>
                </button>
                <Button
                  variant="ghost"
                  size="icon"
                  aria-label={`Delete "${conversation.title}"`}
                  onClick={() => onDelete(conversation)}
                  // Always visible on touch screens, where there is no hover.
                  className="absolute top-1/2 right-1 size-7 -translate-y-1/2 hover:bg-danger-soft hover:text-danger lg:opacity-0 lg:group-focus-within:opacity-100 lg:group-hover:opacity-100"
                >
                  <Trash2 aria-hidden className="size-3.5" />
                </Button>
              </li>
            );
          })}
        </ul>
      </div>

      <p className="border-t border-line px-4 py-3 text-xs leading-4 text-faint">
        Only you can see your conversations.
      </p>
    </>
  );
}

/** The list on screens below `xl`: a modal drawer over the thread. */
function ConversationDrawer({
  onClose,
  onDelete,
}: {
  onClose: () => void;
  onDelete: (conversation: Conversation) => void;
}) {
  const panel = useRef<HTMLElement>(null);
  useDismiss(true, onClose);
  useModalFocus(true, panel);

  return (
    <>
      <div aria-hidden onClick={onClose} className="fixed inset-0 z-20 bg-black/40 xl:hidden" />
      <aside
        ref={panel}
        role="dialog"
        aria-modal
        aria-label="Conversations"
        tabIndex={-1}
        className="fixed inset-y-0 left-0 z-30 flex w-[min(20rem,88vw)] animate-rise flex-col border-r border-line bg-subtle shadow-pop outline-none xl:hidden"
      >
        <header className="flex h-12 shrink-0 items-center justify-between border-b border-line pr-2 pl-4">
          <h2 className="text-[13px] font-semibold">Conversations</h2>
          <Button variant="ghost" size="icon" aria-label="Close conversations" onClick={onClose}>
            <X aria-hidden className="size-4" />
          </Button>
        </header>
        <ListBody onPicked={onClose} onDelete={onDelete} />
      </aside>
    </>
  );
}

/**
 * The user's saved conversations. A column next to the thread on wide screens; on smaller
 * ones a drawer that the thread's header opens.
 */
export function ConversationPanel({
  drawerOpen,
  onCloseDrawer,
}: {
  drawerOpen: boolean;
  onCloseDrawer: () => void;
}) {
  const { conversationId, clear } = useAsk();
  const queryClient = useQueryClient();
  const [toDelete, setToDelete] = useState<Conversation | null>(null);

  const remove = useMutation({
    mutationFn: (conversation: Conversation) => deleteConversation(conversation.id),
    onSuccess: (_, conversation) => {
      if (conversation.id === conversationId) clear();
      setToDelete(null);
    },
    onSettled: () => queryClient.invalidateQueries({ queryKey: queryKeys.conversations }),
  });

  const onDelete = (conversation: Conversation) => {
    remove.reset();
    setToDelete(conversation);
  };

  return (
    <>
      <aside
        aria-label="Conversations"
        className="hidden w-64 shrink-0 flex-col border-r border-line xl:flex"
      >
        <ListBody onPicked={() => undefined} onDelete={onDelete} />
      </aside>

      {drawerOpen && <ConversationDrawer onClose={onCloseDrawer} onDelete={onDelete} />}

      <ConfirmDialog
        open={toDelete !== null}
        title="Delete this conversation?"
        confirmLabel="Delete"
        busy={remove.isPending}
        onCancel={() => setToDelete(null)}
        onConfirm={() => toDelete && remove.mutate(toDelete)}
      >
        <p>
          <span className="font-medium text-ink">{toDelete?.title}</span> and its answers will be
          removed. This cannot be undone.
        </p>
        {remove.isError && <ErrorNotice error={remove.error} className="mt-3" />}
      </ConfirmDialog>
    </>
  );
}
