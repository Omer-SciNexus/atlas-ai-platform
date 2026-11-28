"use client";

import {
  ChevronsUpDown,
  FileText,
  LogOut,
  type LucideIcon,
  MessagesSquare,
  Moon,
  ScrollText,
  Search,
  Sun,
} from "lucide-react";
import Link from "next/link";
import { usePathname } from "next/navigation";
import { type ReactNode, useEffect, useId, useRef, useState, useSyncExternalStore } from "react";

import { AtlasMark } from "@/components/atlas-mark";
import { ThemeToggle } from "@/components/theme-toggle";
import { Button } from "@/components/ui/button";
import { useMe } from "@/lib/api/hooks";
import type { Permission } from "@/lib/api/types";
import { useAuth } from "@/lib/auth/auth-provider";
import { cn } from "@/lib/cn";
import { isDark, setDark, subscribeToTheme } from "@/lib/theme";

interface NavItem {
  href: string;
  label: string;
  icon: LucideIcon;
  permission?: Permission;
}

const NAV: NavItem[] = [
  { href: "/ask", label: "Ask", icon: MessagesSquare },
  { href: "/documents", label: "Documents", icon: FileText },
  { href: "/search", label: "Search", icon: Search },
  { href: "/audit", label: "Audit log", icon: ScrollText, permission: "audit:read" },
];

function initials(name: string): string {
  const words = name.trim().split(/\s+/);
  return ((words[0]?.[0] ?? "") + (words.length > 1 ? (words.at(-1)?.[0] ?? "") : "")).toUpperCase();
}

const MENU_ITEM =
  "flex h-8 w-full items-center gap-2.5 rounded-md px-2 text-[13px] text-ink hover:bg-raised";

/** The signed-in user at the foot of the sidebar. Opens the theme switch and sign-out. */
function AccountMenu({
  name,
  detail,
  onSignOut,
}: {
  name: string;
  detail: string;
  onSignOut: () => void;
}) {
  const [open, setOpen] = useState(false);
  const root = useRef<HTMLDivElement>(null);
  const panelId = useId();
  // The server does not know the theme; it renders the light label and the browser corrects it.
  const dark = useSyncExternalStore(subscribeToTheme, isDark, () => false);

  useEffect(() => {
    if (!open) return;
    const onPointerDown = (event: PointerEvent) => {
      if (!root.current?.contains(event.target as Node)) setOpen(false);
    };
    const onKeyDown = (event: KeyboardEvent) => {
      if (event.key === "Escape") setOpen(false);
    };
    document.addEventListener("pointerdown", onPointerDown);
    document.addEventListener("keydown", onKeyDown);
    return () => {
      document.removeEventListener("pointerdown", onPointerDown);
      document.removeEventListener("keydown", onKeyDown);
    };
  }, [open]);

  return (
    <div ref={root} className="relative">
      <button
        type="button"
        aria-expanded={open}
        aria-controls={panelId}
        onClick={() => setOpen((value) => !value)}
        className={cn(
          "flex w-full items-center gap-2.5 rounded-lg p-2 text-left transition-colors hover:bg-raised",
          open && "bg-raised",
        )}
      >
        <span
          aria-hidden
          className="flex size-7 shrink-0 items-center justify-center rounded-full bg-ink text-[10px] font-semibold tracking-wide text-bg"
        >
          {initials(name)}
        </span>
        <span className="min-w-0 flex-1">
          <span className="block truncate text-[13px] leading-4 font-medium" title={name}>
            {name}
          </span>
          <span className="mt-0.5 block truncate text-xs leading-4 text-muted" title={detail}>
            {detail}
          </span>
        </span>
        <ChevronsUpDown aria-hidden className="size-3.5 shrink-0 text-faint" />
      </button>

      {open && (
        <div
          id={panelId}
          className="absolute inset-x-0 bottom-full z-10 mb-1.5 animate-rise rounded-lg border border-line bg-surface p-1 shadow-pop"
        >
          <button type="button" className={MENU_ITEM} onClick={() => setDark(!dark)}>
            {dark ? (
              <Sun aria-hidden className="size-4 text-muted" />
            ) : (
              <Moon aria-hidden className="size-4 text-muted" />
            )}
            {dark ? "Light theme" : "Dark theme"}
          </button>
          <button type="button" className={MENU_ITEM} onClick={onSignOut}>
            <LogOut aria-hidden className="size-4 text-muted" />
            Sign out
          </button>
        </div>
      )}
    </div>
  );
}

export function Shell({ children }: { children: ReactNode }) {
  const pathname = usePathname();
  const { signOut } = useAuth();
  const me = useMe().data;
  if (!me) return null;

  const items = NAV.filter((item) => !item.permission || me.permissions.includes(item.permission));
  const name = me.display_name ?? me.email ?? "Signed in";
  const role = me.role.charAt(0).toUpperCase() + me.role.slice(1);
  const isCurrent = (href: string) => pathname === href || pathname.startsWith(`${href}/`);

  return (
    <div className="flex h-dvh">
      <aside className="hidden w-58 shrink-0 flex-col border-r border-line bg-subtle md:flex">
        <div className="flex h-14 items-center gap-2 px-4">
          <AtlasMark className="size-6" />
          <span className="text-[15px] font-semibold tracking-tight">Atlas</span>
        </div>

        <nav aria-label="Main" className="flex-1 space-y-0.5 px-2 py-1">
          {items.map(({ href, label, icon: Icon }) => (
            <Link
              key={href}
              href={href}
              aria-current={isCurrent(href) ? "page" : undefined}
              className={cn(
                "flex h-8 items-center gap-2.5 rounded-md px-2 text-[13px] font-medium transition-colors",
                isCurrent(href)
                  ? "bg-raised text-ink"
                  : "text-muted hover:bg-raised/60 hover:text-ink",
              )}
            >
              <Icon aria-hidden className="size-4" strokeWidth={1.75} />
              {label}
            </Link>
          ))}
        </nav>

        <div className="p-2">
          <AccountMenu
            name={name}
            detail={`${me.tenant.name} · ${role}`}
            onSignOut={() => void signOut()}
          />
        </div>
      </aside>

      <div className="flex min-w-0 flex-1 flex-col">
        <header className="flex h-13 shrink-0 items-center gap-2.5 border-b border-line bg-subtle px-4 md:hidden">
          <AtlasMark className="size-6" />
          <div className="min-w-0 flex-1 leading-tight">
            <p className="text-sm font-semibold tracking-tight">Atlas</p>
            <p className="truncate text-xs text-muted">{me.tenant.name}</p>
          </div>
          <ThemeToggle />
          <Button variant="ghost" size="icon" aria-label="Sign out" onClick={() => void signOut()}>
            <LogOut aria-hidden className="size-4" />
          </Button>
        </header>

        <main className="flex min-h-0 flex-1 flex-col">{children}</main>

        <nav
          aria-label="Main"
          className="flex shrink-0 border-t border-line bg-subtle pb-[env(safe-area-inset-bottom)] md:hidden"
        >
          {items.map(({ href, label, icon: Icon }) => (
            <Link
              key={href}
              href={href}
              aria-current={isCurrent(href) ? "page" : undefined}
              className={cn(
                "flex flex-1 flex-col items-center gap-1 py-2 text-[11px] font-medium",
                isCurrent(href) ? "text-ink" : "text-muted",
              )}
            >
              <Icon aria-hidden className="size-5" strokeWidth={isCurrent(href) ? 2 : 1.75} />
              {label}
            </Link>
          ))}
        </nav>
      </div>
    </div>
  );
}

/** The standard page body: scrolls, with a centered column. */
export function Page({
  title,
  description,
  actions,
  children,
}: {
  title: string;
  description: string;
  actions?: ReactNode;
  children: ReactNode;
}) {
  return (
    <div className="flex-1 overflow-y-auto">
      <div className="mx-auto w-full max-w-4xl px-4 py-7 md:px-10 md:py-12">
        <div className="flex flex-wrap items-end justify-between gap-3">
          <div>
            <h1 className="text-[22px] leading-7 font-semibold tracking-tight">{title}</h1>
            <p className="mt-1 text-sm text-muted">{description}</p>
          </div>
          {actions}
        </div>
        <div className="mt-7">{children}</div>
      </div>
    </div>
  );
}
