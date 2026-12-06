import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import { expiresSoon, RENEW_EARLY_SECONDS } from "@/lib/auth/manager";

import { apiFetch, ApiError } from "./client";

const auth = vi.hoisted(() => ({
  accessToken: vi.fn<() => Promise<string | null>>(),
  renewedAccessToken: vi.fn<() => Promise<string | null>>(),
  removeUser: vi.fn<() => Promise<void>>(),
}));

vi.mock("@/lib/auth/manager", async (importOriginal) => ({
  ...(await importOriginal<typeof import("@/lib/auth/manager")>()),
  accessToken: auth.accessToken,
  renewedAccessToken: auth.renewedAccessToken,
  userManager: () => ({ removeUser: auth.removeUser }),
}));

const fetchMock = vi.fn<typeof fetch>();

function authorization(call: number): string | null {
  const init = fetchMock.mock.calls[call]?.[1];
  return new Headers(init?.headers).get("Authorization");
}

beforeEach(() => {
  vi.stubGlobal("fetch", fetchMock);
  auth.accessToken.mockResolvedValue("old");
  auth.renewedAccessToken.mockResolvedValue("new");
  auth.removeUser.mockResolvedValue(undefined);
});

afterEach(() => {
  vi.unstubAllGlobals();
  vi.resetAllMocks();
});

describe("expiresSoon", () => {
  const now = Date.parse("2026-12-01T12:00:00Z");
  const at = (secondsLeft: number) => ({ expires_at: now / 1000 + secondsLeft });

  it("renews a token with less than 30 seconds left", () => {
    expect(RENEW_EARLY_SECONDS).toBe(30);
    expect(expiresSoon(at(29), now)).toBe(true);
    expect(expiresSoon(at(-5), now)).toBe(true);
    expect(expiresSoon(at(30), now)).toBe(false);
    expect(expiresSoon(at(600), now)).toBe(false);
  });

  it("keeps a token that has no expiry", () => {
    expect(expiresSoon({ expires_at: undefined }, now)).toBe(false);
  });
});

describe("apiFetch", () => {
  it("renews the token once after a 401 and sends the request again", async () => {
    fetchMock
      .mockResolvedValueOnce(new Response(null, { status: 401 }))
      .mockResolvedValueOnce(new Response("{}", { status: 200 }));

    const response = await apiFetch("/v1/me");

    expect(response.status).toBe(200);
    expect(fetchMock).toHaveBeenCalledTimes(2);
    expect(authorization(0)).toBe("Bearer old");
    expect(authorization(1)).toBe("Bearer new");
    expect(auth.removeUser).not.toHaveBeenCalled();
  });

  it("signs out when the renewed token is refused too", async () => {
    fetchMock.mockImplementation(async () => new Response(null, { status: 401 }));

    await expect(apiFetch("/v1/me")).rejects.toMatchObject({ status: 401 });
    expect(fetchMock).toHaveBeenCalledTimes(2);
    expect(auth.removeUser).toHaveBeenCalled();
  });

  it("does not send again when the renewal fails", async () => {
    fetchMock.mockResolvedValueOnce(new Response(null, { status: 401 }));
    auth.renewedAccessToken.mockResolvedValue(null);

    await expect(apiFetch("/v1/me")).rejects.toBeInstanceOf(ApiError);
    expect(fetchMock).toHaveBeenCalledTimes(1);
    expect(auth.removeUser).toHaveBeenCalled();
  });

  it("does not send a stream body twice", async () => {
    fetchMock.mockResolvedValueOnce(new Response(null, { status: 401 }));
    const body = new ReadableStream<Uint8Array>();

    await expect(apiFetch("/v1/documents", { method: "POST", body })).rejects.toMatchObject({ status: 401 });
    expect(fetchMock).toHaveBeenCalledTimes(1);
    expect(auth.renewedAccessToken).not.toHaveBeenCalled();
  });

  it("returns a streamed answer as it is, without a second request", async () => {
    fetchMock.mockResolvedValueOnce(
      new Response("data: {}\n\n", { status: 200, headers: { "Content-Type": "text/event-stream" } }),
    );

    const response = await apiFetch("/v1/ask", { method: "POST", body: "{}" });

    expect(await response.text()).toBe("data: {}\n\n");
    expect(fetchMock).toHaveBeenCalledTimes(1);
  });
});
