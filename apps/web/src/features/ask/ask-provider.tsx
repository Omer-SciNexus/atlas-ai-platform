"use client";

import { useQueryClient } from "@tanstack/react-query";
import {
  createContext,
  type ReactNode,
  useCallback,
  useContext,
  useEffect,
  useMemo,
  useReducer,
  useRef,
  useState,
} from "react";

import { ApiError, errorMessage } from "@/lib/api/client";
import { askStream, getConversation } from "@/lib/api/endpoints";
import { queryKeys } from "@/lib/api/hooks";

import { EMPTY_THREAD, isActive, threadReducer, type Turn } from "./thread";

interface AskContextValue {
  turns: Turn[];
  /** The stored conversation the thread belongs to; null for a new one. */
  conversationId: string | null;
  /** True while an answer is being written. */
  busy: boolean;
  /** The conversation being loaded, if any. */
  opening: string | null;
  /** Why the last conversation could not be loaded. */
  openError: unknown;
  ask: (question: string) => void;
  stop: () => void;
  /** Start a new conversation. */
  clear: () => void;
  /** Load a stored conversation into the thread. */
  open: (conversationId: string) => void;
}

const AskContext = createContext<AskContextValue | null>(null);

/**
 * Holds the thread above the pages, so an answer keeps streaming (and the thread is still
 * there) when the user looks at another page. The API stores each conversation, so an old
 * one can be opened again from the list.
 */
export function AskProvider({ children }: { children: ReactNode }) {
  const [thread, dispatch] = useReducer(threadReducer, EMPTY_THREAD);
  const [opening, setOpening] = useState<string | null>(null);
  const [openError, setOpenError] = useState<unknown>(null);
  const queryClient = useQueryClient();
  const running = useRef<AbortController | null>(null);
  const loading = useRef<AbortController | null>(null);
  const counter = useRef(0);
  const { conversationId } = thread;

  const stop = useCallback(() => running.current?.abort(), []);

  const ask = useCallback(
    (question: string) => {
      running.current?.abort();
      // A question asked while a conversation is loading belongs to the thread on screen.
      loading.current?.abort();
      loading.current = null;
      setOpening(null);
      // An old failure to open a conversation does not belong next to a new question.
      setOpenError(null);
      const controller = new AbortController();
      running.current = controller;
      counter.current += 1;
      const id = `turn-${counter.current}`;
      dispatch({ type: "asked", id, question });

      void (async () => {
        try {
          for await (const event of askStream(question, conversationId, controller.signal)) {
            dispatch({ type: "event", id, event });
          }
          dispatch({ type: "closed", id });
        } catch (error) {
          if (controller.signal.aborted) {
            dispatch({ type: "stopped", id });
          } else {
            dispatch({
              type: "failed",
              id,
              message: errorMessage(error),
              status: error instanceof ApiError ? error.status : null,
            });
          }
        } finally {
          if (running.current === controller) running.current = null;
          // A new conversation appears in the list; an old one moves to the top.
          void queryClient.invalidateQueries({ queryKey: queryKeys.conversations });
        }
      })();
    },
    [conversationId, queryClient],
  );

  const clear = useCallback(() => {
    running.current?.abort();
    loading.current?.abort();
    setOpening(null);
    setOpenError(null);
    dispatch({ type: "cleared" });
  }, []);

  const open = useCallback((id: string) => {
    running.current?.abort();
    loading.current?.abort();
    const controller = new AbortController();
    loading.current = controller;
    setOpening(id);
    setOpenError(null);

    void getConversation(id, controller.signal)
      .then((detail) => {
        if (controller.signal.aborted) return;
        dispatch({ type: "loaded", conversationId: detail.id, messages: detail.messages });
      })
      .catch((error: unknown) => {
        if (!controller.signal.aborted) setOpenError(error);
      })
      .finally(() => {
        if (loading.current === controller) {
          loading.current = null;
          setOpening(null);
        }
      });
  }, []);

  // Leaving the app (sign-out) stops a running answer.
  useEffect(
    () => () => {
      running.current?.abort();
      loading.current?.abort();
    },
    [],
  );

  const value = useMemo<AskContextValue>(() => {
    const last = thread.turns.at(-1);
    return {
      turns: thread.turns,
      conversationId,
      busy: last ? isActive(last) : false,
      opening,
      openError,
      ask,
      stop,
      clear,
      open,
    };
  }, [thread.turns, conversationId, opening, openError, ask, stop, clear, open]);

  return <AskContext.Provider value={value}>{children}</AskContext.Provider>;
}

export function useAsk(): AskContextValue {
  const value = useContext(AskContext);
  if (!value) throw new Error("useAsk must be used inside AskProvider");
  return value;
}
