import { type NextRequest, NextResponse } from "next/server";

import { config as settings } from "@/lib/config";
import { contentSecurityPolicy, newNonce } from "@/lib/csp";

/**
 * Sets a Content-Security-Policy with a fresh nonce on every page. Next.js reads the nonce
 * from the request's policy header and adds it to its scripts; the root layout reads
 * `x-nonce` for the theme script. A nonce needs a page rendered per request, so every page
 * is dynamic.
 */
export function proxy(request: NextRequest) {
  const nonce = newNonce();
  const policy = contentSecurityPolicy({
    nonce,
    dev: process.env.NODE_ENV === "development",
    apiUrl: settings.apiUrl,
    oidcAuthority: settings.oidcAuthority,
    frameable: request.nextUrl.pathname === "/auth/callback",
  });

  const headers = new Headers(request.headers);
  headers.set("x-nonce", nonce);
  headers.set("Content-Security-Policy", policy);
  const response = NextResponse.next({ request: { headers } });
  response.headers.set("Content-Security-Policy", policy);
  return response;
}

export const config = {
  matcher: [
    {
      // Pages only: built files and images need no policy of their own.
      source: "/((?!_next/static|_next/image|favicon.ico|icon.svg|images/).*)",
      // Prefetches return data, not a page.
      missing: [
        { type: "header", key: "next-router-prefetch" },
        { type: "header", key: "purpose", value: "prefetch" },
      ],
    },
  ],
};
