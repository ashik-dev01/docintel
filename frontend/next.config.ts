import type { NextConfig } from "next";

/**
 * The browser only talks to this Next.js server. Requests to /api/v1/* are forwarded
 * to the FastAPI backend by the route handler in src/app/api/v1/[...path]/route.ts,
 * which also attaches the API key server-side (the key never reaches the browser).
 */
const nextConfig: NextConfig = {
  // Docker builds set NEXT_OUTPUT=standalone for a minimal runtime image.
  output: process.env.NEXT_OUTPUT === "standalone" ? "standalone" : undefined,
  poweredByHeader: false,
  reactStrictMode: true,
  async headers() {
    return [
      {
        source: "/(.*)",
        headers: [
          { key: "X-Content-Type-Options", value: "nosniff" },
          { key: "Referrer-Policy", value: "no-referrer" },
          { key: "X-Frame-Options", value: "SAMEORIGIN" },
        ],
      },
    ];
  },
};

export default nextConfig;
