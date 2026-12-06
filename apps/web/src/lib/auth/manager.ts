/**
 * Sign-in with the identity provider (OpenID Connect, authorization code flow with PKCE).
 *
 * The web app is a public client: it has no secret. Tokens are kept in sessionStorage, so
 * they survive a reload but are gone when the tab closes, and they are never sent to the
 * Next.js server. The access token is short-lived and is renewed with the refresh token.
 */
import { type User, UserManager, WebStorageStateStore } from "oidc-client-ts";

import { config } from "@/lib/config";

let manager: UserManager | null = null;

export function userManager(): UserManager {
  if (typeof window === "undefined") {
    throw new Error("Sign-in runs in the browser only");
  }
  manager ??= new UserManager({
    authority: config.oidcAuthority,
    client_id: config.oidcClientId,
    redirect_uri: `${window.location.origin}/auth/callback`,
    post_logout_redirect_uri: `${window.location.origin}/`,
    response_type: "code",
    scope: "openid profile email",
    automaticSilentRenew: true,
    // Sent only when set, so the local Keycloak sign-in is unchanged.
    ...(config.oidcAudience ? { extraQueryParams: { audience: config.oidcAudience } } : {}),
    userStore: new WebStorageStateStore({ store: window.sessionStorage }),
  });
  return manager;
}

/**
 * Renew this long before the access token expires. A token that is about to expire can
 * still pass the check here and then be rejected by the API a moment later.
 */
export const RENEW_EARLY_SECONDS = 30;

/** True when the token has expired or has fewer than 30 seconds left. `now` is for tests. */
export function expiresSoon(user: Pick<User, "expires_at">, now: number = Date.now()): boolean {
  if (user.expires_at === undefined) return false; // the token has no expiry
  return user.expires_at - now / 1000 < RENEW_EARLY_SECONDS;
}

let renewal: Promise<User | null> | null = null;

/**
 * Get a new access token without a page change. Several callers can ask at the same moment
 * (requests that find the token expired, a 401, the expiry event); they share one renewal.
 * If it fails, the user is removed, which shows the sign-in screen.
 */
function renew(): Promise<User | null> {
  const mgr = userManager();
  renewal ??= mgr
    .signinSilent()
    .catch(async () => {
      await mgr.removeUser();
      return null;
    })
    .finally(() => {
      renewal = null;
    });
  return renewal;
}

/** The signed-in user with a valid access token, or null. Renews a token that is about to expire. */
export async function currentUser(): Promise<User | null> {
  const user = await userManager().getUser();
  if (!user) return null;
  if (!expiresSoon(user)) return user;
  return renew();
}

export async function accessToken(): Promise<string | null> {
  return (await currentUser())?.access_token ?? null;
}

/** A new access token after the API rejected the current one, or null if renewal failed. */
export async function renewedAccessToken(): Promise<string | null> {
  return (await renew())?.access_token ?? null;
}
