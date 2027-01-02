import type { NextConfig } from "next";

// On Vercel, /api/* is served by the Python functions in api/.
// Locally, `next dev` doesn't run them: start `python scripts/dev_api.py` and
// requests to /api/* are forwarded to it.
const devApi = process.env.PULSE_DEV_API_URL ?? "http://127.0.0.1:8001";

const nextConfig: NextConfig = {
  poweredByHeader: false,
  devIndicators: false,
  // Don't write AGENTS.md (agent rules, upgrade reminders) into the repository.
  agentRules: false,
  experimental: { agentUpgrade: false },
  allowedDevOrigins: ["127.0.0.1"],
  async rewrites() {
    if (process.env.NODE_ENV !== "development") return [];
    return [{ source: "/api/:path*", destination: `${devApi}/api/:path*` }];
  },
  async headers() {
    return [
      {
        source: "/:path*",
        headers: [
          { key: "X-Content-Type-Options", value: "nosniff" },
          { key: "Referrer-Policy", value: "no-referrer" },
          { key: "X-Frame-Options", value: "DENY" },
        ],
      },
    ];
  },
};

export default nextConfig;
