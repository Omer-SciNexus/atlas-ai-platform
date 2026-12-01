"use client";

/**
 * Shared behavior of popups and of the panels that cover the page on small screens: close
 * on Escape (or a click outside), and keep keyboard focus inside a panel while it covers
 * the page.
 */
import { type RefObject, useCallback, useEffect, useSyncExternalStore } from "react";

/**
 * True while a native <dialog> is open, such as a confirmation asked from inside a panel.
 * Its Escape and Tab keys belong to it: the panel behind must not react to them as well.
 */
function nativeDialogOpen(): boolean {
  return document.querySelector("dialog[open]") !== null;
}

/** Close a popup on Escape, and on a press outside `root` when it is given. */
export function useDismiss(open: boolean, close: () => void, root?: RefObject<HTMLElement | null>) {
  useEffect(() => {
    if (!open) return;
    const onPointerDown = (event: PointerEvent) => {
      if (root && !root.current?.contains(event.target as Node)) close();
    };
    const onKeyDown = (event: KeyboardEvent) => {
      if (event.key === "Escape" && !event.defaultPrevented && !nativeDialogOpen()) close();
    };
    document.addEventListener("pointerdown", onPointerDown);
    document.addEventListener("keydown", onKeyDown);
    return () => {
      document.removeEventListener("pointerdown", onPointerDown);
      document.removeEventListener("keydown", onKeyDown);
    };
  }, [open, root, close]);
}

const FOCUSABLE =
  'a[href], button:not([disabled]), input:not([disabled]), textarea:not([disabled]), select:not([disabled]), summary, [tabindex]:not([tabindex="-1"])';

/** The elements Tab can reach in `root`. Hidden ones (in a closed <details>) have no box. */
function focusables(root: HTMLElement): HTMLElement[] {
  return [...root.querySelectorAll<HTMLElement>(FOCUSABLE)].filter((el) => el.getClientRects().length > 0);
}

/**
 * While `active`, a panel acts as a modal: focus moves into it, Tab and Shift+Tab stay
 * inside it, and focus goes back to where it was (the button that opened it) afterwards.
 * The panel needs tabIndex={-1} so that it can take the focus itself.
 */
export function useModalFocus(active: boolean, panel: RefObject<HTMLElement | null>) {
  useEffect(() => {
    const root = panel.current;
    if (!active || !root) return;
    const previous = document.activeElement instanceof HTMLElement ? document.activeElement : null;
    root.focus();

    const onKeyDown = (event: KeyboardEvent) => {
      if (event.key !== "Tab" || nativeDialogOpen()) return;
      const items = focusables(root);
      const first = items[0];
      const last = items.at(-1);
      const current = document.activeElement;
      if (!first || !last) {
        event.preventDefault();
        return;
      }
      const outside = !root.contains(current) || current === root;
      if (event.shiftKey && (current === first || outside)) {
        event.preventDefault();
        last.focus();
      } else if (!event.shiftKey && (current === last || outside)) {
        event.preventDefault();
        first.focus();
      }
    };
    document.addEventListener("keydown", onKeyDown);
    return () => {
      document.removeEventListener("keydown", onKeyDown);
      if (previous?.isConnected) previous.focus();
    };
  }, [active, panel]);
}

/** Whether a media query matches, kept up to date. False on the server. */
export function useMediaQuery(query: string): boolean {
  const subscribe = useCallback(
    (onChange: () => void) => {
      const list = window.matchMedia(query);
      list.addEventListener("change", onChange);
      return () => list.removeEventListener("change", onChange);
    },
    [query],
  );
  return useSyncExternalStore(subscribe, () => window.matchMedia(query).matches, () => false);
}
