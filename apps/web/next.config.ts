import path from "node:path";

import type { NextConfig } from "next";

/**
 * The browser never calls the API cross-origin: every `/api/v1/*` request is
 * proxied from the same origin, so the session cookie stays SameSite=Lax and
 * no CORS pre-flight is needed in production.
 */
const apiOrigin = process.env.RANKSEO_API_ORIGIN ?? "http://127.0.0.1:8000";

const config: NextConfig = {
  reactStrictMode: true,
  poweredByHeader: false,
  // Docker builds only ./apps/web, so the monorepo root above it never
  // enters the build context and tracing root detection has nothing to walk
  // up to. Pointing it at this project's own directory keeps `next build`
  // from logging a root-inference warning in that context, and is a no-op
  // when building from the full monorepo checkout.
  outputFileTracingRoot: path.join(__dirname),
  // Produces .next/standalone, a self-contained server the Dockerfile copies
  // instead of shipping the full node_modules tree. See apps/web/Dockerfile.
  output: "standalone",
  async rewrites() {
    return [{ source: "/api/v1/:path*", destination: `${apiOrigin}/api/v1/:path*` }];
  },
  async headers() {
    return [
      {
        source: "/(.*)",
        headers: [
          { key: "X-Content-Type-Options", value: "nosniff" },
          { key: "Referrer-Policy", value: "strict-origin-when-cross-origin" },
          { key: "X-Frame-Options", value: "DENY" },
          { key: "Permissions-Policy", value: "geolocation=(), microphone=(), camera=()" },
        ],
      },
    ];
  },
};

export default config;
