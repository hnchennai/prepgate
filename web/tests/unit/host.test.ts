import { describe, expect, it } from "vitest";
import { isAllowedHost, isAllowedRequest, webPort } from "@/lib/server/host";

describe("Host check against DNS rebinding", () => {
  it("defaults to port 3000", () => {
    expect(webPort({})).toBe("3000");
    expect(webPort({ PORT: "4123" })).toBe("4123");
  });

  it.each(["127.0.0.1:3000", "localhost:3000"])("accepts %s", (host) => {
    expect(isAllowedHost(host, {})).toBe(true);
  });

  it.each([
    null,
    "",
    "evil.example:3000",
    "127.0.0.1",
    "localhost",
    "127.0.0.1:3001",
    "127.0.0.1:3000.evil.example",
    "LOCALHOST:3000",
    "[::1]:3000",
    "0.0.0.0:3000",
  ])("refuses %j", (host) => {
    expect(isAllowedHost(host, {})).toBe(false);
  });

  it("uses the configured port", () => {
    expect(isAllowedHost("127.0.0.1:4123", { PORT: "4123" })).toBe(true);
    expect(isAllowedHost("127.0.0.1:3000", { PORT: "4123" })).toBe(false);
  });
});

// Fix round 2, item 2: Next trusts X-Forwarded-Host, so it is held to the same rule as Host.
describe("X-Forwarded-Host", () => {
  const headers = (h: Record<string, string>) => new Headers(h);

  it("accepts a request with an allowed Host and no X-Forwarded-Host", () => {
    expect(isAllowedRequest(headers({ host: "127.0.0.1:3000" }), {})).toBe(true);
  });

  it.each(["127.0.0.1:3000", "localhost:3000"])("accepts an X-Forwarded-Host of %s", (forwarded) => {
    expect(isAllowedRequest(headers({ host: "127.0.0.1:3000", "x-forwarded-host": forwarded }), {})).toBe(true);
  });

  it.each(["evil.example:3000", "evil.example", "", "127.0.0.1:3000, evil.example:3000", "127.0.0.1:3001"])(
    "refuses an X-Forwarded-Host of %j",
    (forwarded) => {
      expect(isAllowedRequest(headers({ host: "127.0.0.1:3000", "x-forwarded-host": forwarded }), {})).toBe(false);
    },
  );

  it("still refuses a foreign Host with an allowed X-Forwarded-Host", () => {
    expect(isAllowedRequest(headers({ host: "evil.example:3000", "x-forwarded-host": "127.0.0.1:3000" }), {})).toBe(false);
  });
});
