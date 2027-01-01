import { afterAll, beforeAll, describe, expect, it } from "vitest";
import { engineBaseUrl, getEngineStatus } from "@/lib/server/engine";
import { freePort, startFakeEngine, type FakeEngine } from "../helpers/fake-engine";

let engine: FakeEngine;

beforeAll(async () => {
  engine = await startFakeEngine("0.1.0");
});

afterAll(async () => {
  await engine.close();
});

describe("engineBaseUrl", () => {
  it("defaults to 127.0.0.1:8787", () => {
    expect(engineBaseUrl({})).toBe("http://127.0.0.1:8787");
  });

  it.each(["http://127.0.0.1:9000", "http://127.0.0.1:8787/"])("accepts the address %s", (url) => {
    expect(engineBaseUrl({ PREPGATE_ENGINE_URL: url })).toBe(url.replace(/\/$/, ""));
  });

  it.each([
    // The engine binds 127.0.0.1. localhost may resolve to ::1, so it is refused too.
    "http://localhost:8787",
    "http://[::1]:8787",
    "http://example.org:8787",
    "https://127.0.0.1:8787",
    "http://10.0.0.5:8787",
    "http://127.0.0.1.example.org:8787",
    "http://user@127.0.0.1:8787",
    "http://127.0.0.1:8787/prefix",
    "not a url",
  ])("refuses %s", (url) => {
    expect(engineBaseUrl({ PREPGATE_ENGINE_URL: url })).toBeNull();
  });
});

describe("getEngineStatus", () => {
  it("reports the version when the engine answers", async () => {
    engine.setMode("ok");
    expect(await getEngineStatus({ PREPGATE_ENGINE_URL: engine.url })).toEqual({ running: true, version: "0.1.0" });
    const last = engine.requests.at(-1);
    expect(last).toMatchObject({ method: "GET", path: "/health", host: `127.0.0.1:${engine.port}` });
    // The engine refuses any Origin other than the web app's. A server-side call sends none.
    expect(last?.origin).toBeUndefined();
  });

  it("reports not running when nothing listens", async () => {
    const port = await freePort();
    expect(await getEngineStatus({ PREPGATE_ENGINE_URL: `http://127.0.0.1:${port}` })).toEqual({ running: false });
  });

  it("gives up after a short timeout", async () => {
    engine.setMode("slow");
    const started = Date.now();
    expect(await getEngineStatus({ PREPGATE_ENGINE_URL: engine.url })).toEqual({ running: false });
    expect(Date.now() - started).toBeLessThan(3_000);
  });

  it.each(["bad-body", "error-status", "redirect"] as const)("reports not running for %s", async (mode) => {
    engine.setMode(mode);
    expect(await getEngineStatus({ PREPGATE_ENGINE_URL: engine.url })).toEqual({ running: false });
  });

  it("reads at most 4 KB of the health answer", async () => {
    engine.setMode("huge");
    expect(await getEngineStatus({ PREPGATE_ENGINE_URL: engine.url })).toEqual({ running: false });
  });

  it("does not show a version that is not a plain version string", async () => {
    const odd = await startFakeEngine("<b>1.0</b> with spaces");
    try {
      expect(await getEngineStatus({ PREPGATE_ENGINE_URL: odd.url })).toEqual({ running: false });
    } finally {
      await odd.close();
    }
  });

  it("calls nothing when the engine address is not loopback", async () => {
    const before = engine.requests.length;
    expect(await getEngineStatus({ PREPGATE_ENGINE_URL: "http://example.org:8787" })).toEqual({ running: false });
    expect(engine.requests.length).toBe(before);
  });
});
