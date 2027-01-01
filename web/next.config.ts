import type { NextConfig } from "next";

const nextConfig: NextConfig = {
  // The demo runs on one laptop with the network off (spec D30, D31).
  poweredByHeader: false,
  images: { unoptimized: true },
  experimental: {
    // An upload is a 50 MB file and a few short fields (spec section 4). proxy.ts refuses a larger
    // request by its declared length before any of it is read; these let a full one through whole.
    // Both are MAX_REQUEST_BYTES of lib/upload-rules.ts (tests/unit/upload-limits.test.ts).
    serverActions: { bodySizeLimit: "51mb" },
    proxyClientMaxBodySize: "51mb",
  },
};

export default nextConfig;
