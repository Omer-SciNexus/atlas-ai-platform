import { describe, expect, it } from "vitest";

import { contentSecurityPolicy, newNonce, originOf } from "./csp";

const BASE = {
  nonce: "abc123",
  dev: false,
  apiUrl: "https://api.atlas.example/v1-ignored",
  oidcAuthority: "https://id.example.com/realms/atlas",
};

function directives(policy: string): Record<string, string> {
  return Object.fromEntries(
    policy.split("; ").map((part) => {
      const [name, ...values] = part.split(" ");
      return [name!, values.join(" ")];
    }),
  );
}

describe("contentSecurityPolicy", () => {
  it("allows scripts with the nonce only, and no eval in production", () => {
    const policy = directives(contentSecurityPolicy(BASE));
    expect(policy["script-src"]).toBe("'self' 'nonce-abc123' 'strict-dynamic'");
    expect(policy["object-src"]).toBe("'none'");
    expect(policy["base-uri"]).toBe("'self'");
  });

  it("allows eval in development", () => {
    expect(directives(contentSecurityPolicy({ ...BASE, dev: true }))["script-src"]).toContain("'unsafe-eval'");
  });

  it("lets the browser reach the API and the identity provider by origin", () => {
    const policy = directives(contentSecurityPolicy(BASE));
    expect(policy["connect-src"]).toBe("'self' https://api.atlas.example https://id.example.com");
    expect(policy["frame-src"]).toBe("'self' https://id.example.com");
    expect(policy["form-action"]).toBe("'self' https://id.example.com");
  });

  it("lists an origin once when the API and identity provider share it", () => {
    const policy = directives(
      contentSecurityPolicy({ ...BASE, apiUrl: "http://localhost:8000", oidcAuthority: "http://localhost:8000/id" }),
    );
    expect(policy["connect-src"]).toBe("'self' http://localhost:8000");
  });

  it("forbids framing except for the sign-in callback, which only this app may frame", () => {
    expect(directives(contentSecurityPolicy(BASE))["frame-ancestors"]).toBe("'none'");
    expect(directives(contentSecurityPolicy({ ...BASE, frameable: true }))["frame-ancestors"]).toBe("'self'");
  });

  it("skips a setting that is not a URL", () => {
    expect(originOf("not a url")).toBeNull();
    const policy = directives(contentSecurityPolicy({ ...BASE, apiUrl: "nope" }));
    expect(policy["connect-src"]).toBe("'self' https://id.example.com");
  });
});

describe("newNonce", () => {
  it("is base64 and new each time", () => {
    const a = newNonce();
    expect(a).toMatch(/^[A-Za-z0-9+/]{22}==$/);
    expect(newNonce()).not.toBe(a);
  });
});
