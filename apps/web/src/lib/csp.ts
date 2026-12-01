/**
 * The Content-Security-Policy of the web app. Scripts run only when they carry the nonce
 * of the request (Next.js adds it to its own scripts); 'strict-dynamic' lets those scripts
 * load the rest of the bundle. The browser may talk only to this app, the API and the
 * identity provider.
 */

export interface CspOptions {
  nonce: string;
  /** Development needs 'unsafe-eval': React rebuilds error stacks with eval. */
  dev: boolean;
  apiUrl: string;
  oidcAuthority: string;
  /**
   * The sign-in callback page may be framed by this app: a silent token renewal without a
   * refresh token loads it in a hidden iframe. Every other page may not be framed at all.
   */
  frameable?: boolean;
}

/** The origin of a URL ("https://id.example.com"), or null if it is not a URL. */
export function originOf(url: string): string | null {
  try {
    return new URL(url).origin;
  } catch {
    return null;
  }
}

function sources(...values: Array<string | null | false>): string {
  return [...new Set(values.filter((value): value is string => Boolean(value)))].join(" ");
}

export function contentSecurityPolicy(options: CspOptions): string {
  const api = originOf(options.apiUrl);
  const identity = originOf(options.oidcAuthority);
  const directives: Array<[string, string]> = [
    ["default-src", "'self'"],
    ["script-src", sources("'self'", `'nonce-${options.nonce}'`, "'strict-dynamic'", options.dev && "'unsafe-eval'")],
    // Inline style attributes (chart sizes, the meter) need 'unsafe-inline'; styles cannot run code.
    ["style-src", "'self' 'unsafe-inline'"],
    ["img-src", "'self' data: blob:"],
    ["font-src", "'self'"],
    ["connect-src", sources("'self'", api, identity)],
    // The renewal iframe opens the identity provider, which sends it back to /auth/callback.
    ["frame-src", sources("'self'", identity)],
    ["frame-ancestors", options.frameable ? "'self'" : "'none'"],
    ["base-uri", "'self'"],
    ["form-action", sources("'self'", identity)],
    ["object-src", "'none'"],
  ];
  return directives.map(([name, value]) => `${name} ${value}`).join("; ");
}

/** 128 random bits, base64. A new one for every request. */
export function newNonce(): string {
  const bytes = crypto.getRandomValues(new Uint8Array(16));
  return btoa(String.fromCharCode(...bytes));
}
