"use client";

import { ArrowUp, Square } from "lucide-react";
import { type KeyboardEvent, type ReactNode, useLayoutEffect, useRef, useState } from "react";

import { Button } from "@/components/ui/button";
import { cn } from "@/lib/cn";

/** The API accepts questions up to this length. */
export const MAX_QUESTION_CHARS = 4000;

interface ComposerProps {
  busy: boolean;
  onAsk: (question: string) => void;
  onStop: () => void;
  /** The line under the box. A question that is too long replaces it with the reason. */
  hint?: ReactNode;
}

export const DEFAULT_HINT =
  "Answers use only your organization's documents. Each question is answered on its own.";

export function Composer({ busy, onAsk, onStop, hint = DEFAULT_HINT }: ComposerProps) {
  const [text, setText] = useState("");
  const textarea = useRef<HTMLTextAreaElement>(null);
  const question = text.trim();
  const tooLong = question.length > MAX_QUESTION_CHARS;
  const canSend = !busy && question.length > 0 && !tooLong;

  // Grow with the text, up to the CSS max height.
  useLayoutEffect(() => {
    const element = textarea.current;
    if (!element) return;
    element.style.height = "auto";
    element.style.height = `${element.scrollHeight}px`;
  }, [text]);

  function send() {
    if (!canSend) return;
    onAsk(question);
    setText("");
  }

  function onKeyDown(event: KeyboardEvent<HTMLTextAreaElement>) {
    // Enter sends; Shift+Enter adds a line. Enter while composing (IME) belongs to the IME.
    if (event.key === "Enter" && !event.shiftKey && !event.nativeEvent.isComposing) {
      event.preventDefault();
      send();
    }
  }

  return (
    <form
      className="w-full"
      onSubmit={(event) => {
        event.preventDefault();
        send();
      }}
    >
      <div
        // A click on the padding around the text still starts typing.
        onClick={() => textarea.current?.focus()}
        className={cn(
          "cursor-text rounded-xl border bg-surface shadow-pop transition-colors",
          tooLong ? "border-danger" : "border-line-strong focus-within:border-ink/45",
        )}
      >
        <label htmlFor="question" className="sr-only">
          Question
        </label>
        <textarea
          id="question"
          ref={textarea}
          rows={1}
          value={text}
          autoFocus
          onChange={(event) => setText(event.target.value)}
          onKeyDown={onKeyDown}
          placeholder="Ask a question about your documents"
          className="block max-h-48 min-h-6 w-full resize-none bg-transparent px-4 pt-3.5 text-[15px] leading-6 outline-none placeholder:text-faint"
        />
        <div className="flex items-center justify-between gap-3 py-2 pr-2 pl-4">
          <p className="hidden text-xs text-faint sm:block">
            <kbd className="font-sans">Enter</kbd> to send, <kbd className="font-sans">Shift + Enter</kbd>{" "}
            for a new line
          </p>
          {busy ? (
            <Button
              variant="secondary"
              size="icon"
              aria-label="Stop the answer"
              onClick={onStop}
              className="ml-auto"
            >
              <Square aria-hidden className="size-3 fill-current" />
            </Button>
          ) : (
            <Button type="submit" size="icon" aria-label="Ask" disabled={!canSend} className="ml-auto">
              <ArrowUp aria-hidden className="size-4" strokeWidth={2.25} />
            </Button>
          )}
        </div>
      </div>
      <div className={cn("mt-2.5 text-center text-xs", tooLong ? "text-danger" : "text-muted")}>
        {tooLong
          ? `The question is ${question.length - MAX_QUESTION_CHARS} characters too long.`
          : hint}
      </div>
    </form>
  );
}
