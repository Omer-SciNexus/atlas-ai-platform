import type { NextConfig } from "next";

// The Content-Security-Policy is set per request in src/proxy.ts, because it carries a nonce.
const securityHeaders = [
  { key: "X-Content-Type-Options", value: "nosniff" },
  { key: "Referrer-Policy", value: "strict-origin-when-cross-origin" },
  { key: "Permissions-Policy", value: "camera=(), microphone=(), geolocation=()" },
];

const nextConfig: NextConfig = {
  reactStrictMode: true,
  poweredByHeader: false,
  // Do not write an AGENTS.md into the app on `next dev`.
  agentRules: false,
  // The default corner is where the sidebar has the sign-out button.
  devIndicators: { position: "bottom-right" },
  async headers() {
    return [
      { source: "/:path*", headers: securityHeaders },
      // No page may be framed, except the sign-in callback by this app: a silent token
      // renewal without a refresh token loads it in a hidden iframe.
      { source: "/((?!auth/callback).*)", headers: [{ key: "X-Frame-Options", value: "DENY" }] },
      { source: "/auth/callback", headers: [{ key: "X-Frame-Options", value: "SAMEORIGIN" }] },
    ];
  },
};

export default nextConfig;
