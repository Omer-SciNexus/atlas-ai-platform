import { accessToken, renewedAccessToken, userManager } from "@/lib/auth/manager";
import { config } from "@/lib/config";

/** A failed API call. `message` is safe to show; `requestId` is for support. */
export class ApiError extends Error {
  constructor(
    readonly status: number,
    message: string,
    readonly requestId: string | null = null,
    /** Seconds to wait before trying again, from the Retry-After header. */
    readonly retryAfter: number | null = null,
  ) {
    super(message);
    this.name = "ApiError";
  }
}

const FALLBACK_MESSAGES: Record<number, string> = {
  401: "Your session has ended. Sign in again.",
  403: "You do not have permission to do this.",
  404: "Not found.",
  413: "The file is too large.",
  429: "Too many requests. Try again in a moment.",
};

function isRecord(value: unknown): value is Record<string, unknown> {
  return typeof value === "object" && value !== null;
}

/** Retry-After is either a number of seconds or an HTTP date. `now` is a parameter for tests. */
export function parseRetryAfter(value: string | null, now: number = Date.now()): number | null {
  if (!value) return null;
  const text = value.trim();
  if (/^\d+$/.test(text)) return Number(text);
  const date = Date.parse(text);
  if (Number.isNaN(date)) return null;
  return Math.max(0, Math.ceil((date - now) / 1000));
}

/** "Try again in 42 seconds." A daily budget can mean hours, so larger waits use bigger units. */
export function retryHint(seconds: number): string {
  const plural = (n: number, unit: string) => `${n} ${unit}${n === 1 ? "" : "s"}`;
  if (seconds < 90) return `Try again in ${plural(Math.max(1, seconds), "second")}.`;
  if (seconds < 90 * 60) return `Try again in ${plural(Math.round(seconds / 60), "minute")}.`;
  return `Try again in ${plural(Math.round(seconds / 3600), "hour")}.`;
}

/** Add the wait time to a 429 message. A vague "try again" sentence in it is replaced. */
export function withRetryHint(message: string, seconds: number): string {
  const base = message.replace(/\s*[^.]*\btry again\b[^.]*\.?\s*$/i, "").trim();
  return base ? `${base} ${retryHint(seconds)}` : retryHint(seconds);
}

/** Read an RFC 9457 problem+json body; fall back to a message for the status code. */
export async function errorFromResponse(response: Response): Promise<ApiError> {
  let detail: string | null = null;
  let requestId = response.headers.get("X-Request-ID");
  try {
    const body: unknown = await response.json();
    if (isRecord(body)) {
      if (typeof body.detail === "string" && body.detail) detail = body.detail;
      if (typeof body.request_id === "string") requestId = body.request_id;
    }
  } catch {
    // Not JSON (a proxy error page, for example).
  }
  const fallback =
    FALLBACK_MESSAGES[response.status] ??
    (response.status >= 500 ? "The server had a problem. Try again." : "The request failed.");
  let message = detail ?? fallback;
  const retryAfter = parseRetryAfter(response.headers.get("Retry-After"));
  if (response.status === 429 && retryAfter !== null) message = withRetryHint(message, retryAfter);
  return new ApiError(response.status, message, requestId, retryAfter);
}

export function errorMessage(error: unknown): string {
  if (error instanceof ApiError) return error.message;
  return "Something went wrong. Try again.";
}

async function send(path: string, init: RequestInit, token: string): Promise<Response> {
  const headers = new Headers(init.headers);
  headers.set("Authorization", `Bearer ${token}`);
  try {
    return await fetch(`${config.apiUrl}${path}`, { ...init, headers });
  } catch (error) {
    if (init.signal?.aborted) throw error;
    throw new ApiError(0, "Cannot reach the Atlas API. Check that it is running.");
  }
}

/** A stream can be read only once, so a request with a stream body cannot be sent again. */
function canResend(init: RequestInit): boolean {
  return !(init.body instanceof ReadableStream);
}

/**
 * Call the API as the signed-in user. Throws ApiError for anything but a 2xx response.
 *
 * On a 401 the token is renewed once and the request is sent again. This happens before the
 * response is returned, so a streamed answer is never sent twice: once its body is being
 * read, the request is finished here.
 */
export async function apiFetch(path: string, init: RequestInit = {}): Promise<Response> {
  const token = await accessToken();
  if (!token) throw new ApiError(401, FALLBACK_MESSAGES[401]!);

  let response = await send(path, init, token);
  if (response.status === 401 && canResend(init)) {
    // The token can be revoked or expire early (a clock that is off, for example).
    await response.body?.cancel().catch(() => undefined);
    const renewed = await renewedAccessToken();
    if (renewed) response = await send(path, init, renewed);
  }
  if (response.status === 401) {
    // The API still does not accept the token: drop it, which shows the sign-in screen.
    await userManager().removeUser();
  }
  if (!response.ok) throw await errorFromResponse(response);
  return response;
}

export async function apiJson<T>(path: string, init?: RequestInit): Promise<T> {
  const response = await apiFetch(path, init);
  return (await response.json()) as T;
}

export function jsonBody(body: unknown): RequestInit {
  return {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify(body),
  };
}
