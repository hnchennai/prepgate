import { rm } from "node:fs/promises";
import { afterAll, beforeAll, describe, expect, it } from "vitest";
import { bannedWordsIn } from "../helpers/banned";
import { freePort, startFakeEngine, type FakeEngine } from "../helpers/fake-engine";
import { makeHome, makeMixedHome, RUN_A, RUN_B, RUN_BAD_JSON, RUN_BLANK, RUN_C, RUN_NO_RECORD } from "../helpers/fixtures";
import { rawGet, rawRequest } from "../helpers/raw-http";
import { serverMarkersIn } from "../helpers/markers";
import { checkEngineActionId, startNextServer, visibleText, type NextServer } from "../helpers/next-server";
import { externalLoads } from "../helpers/urls";

const FOOTER = "Pre-flight check. Not a certification.";
const DESKTOP_NOTE = "Upload and masking setup are desktop tasks.";

/**
 * Checks every rendered page must pass, whatever it shows. The banned-word scan covers PrepGate's
 * own words: these fixtures hold no file-supplied name with such a word. Under D54 a name from the
 * uploaded file is data, shown in mono as the file has it, and is not held to the rule.
 */
function expectSafePage(html: string, home: string, engineUrl: string) {
  expect(bannedWordsIn(html)).toEqual([]);
  expect(externalLoads(html)).toEqual([]);
  expect(serverMarkersIn(html, [home, engineUrl])).toEqual([]);
  expect(visibleText(html)).toContain(FOOTER);
  expect(html).toContain(DESKTOP_NOTE);
}

describe("with runs and the engine up", () => {
  let engine: FakeEngine;
  let home: string;
  let server: NextServer;

  beforeAll(async () => {
    engine = await startFakeEngine("0.1.0");
    home = await makeMixedHome();
    server = await startNextServer({ PREPGATE_HOME: home, PREPGATE_ENGINE_URL: engine.url });
  });

  afterAll(async () => {
    await server?.stop();
    await engine?.close();
    await rm(home, { recursive: true, force: true });
  });

  it("lists runs newest first with name, short id, IST time and stage (AC 4)", async () => {
    const { status, html } = await server.get("/");
    expect(status).toBe(200);
    const text = visibleText(html);
    const order = ["Newest synthetic book", "Middle synthetic book", "Oldest synthetic book"].map((n) => text.indexOf(n));
    expect(order.every((i) => i >= 0)).toBe(true);
    expect([...order].sort((a, b) => a - b)).toEqual(order);
    expect(text).toContain(RUN_B.slice(0, 8));
    expect(text).not.toContain(RUN_B.slice(0, 9));
    expect(text).toContain("2 Nov 2026, 15:45 IST");
    expect(text).toContain("Profile: running");
    expect(text).toContain("Upload: next");
    expect(text).toContain("Mask: ready for review");
    expect(html).toContain(`href="/runs/${RUN_C}"`);
    expectSafePage(html, home, engine.url);
  });

  it("says how many records could not be read (AC 4)", async () => {
    const text = visibleText((await server.get("/")).html);
    expect(text).toContain("3 run records could not be read and are not listed. Nothing was changed.");
  });

  it("streams the engine status in from the server (AC 6)", async () => {
    const before = engine.requests.length;
    const text = visibleText((await server.get("/")).html);
    expect(text).toContain("Engine running, version 0.1.0");
    const calls = engine.requests.slice(before);
    expect(calls.length).toBeGreaterThan(0);
    expect(calls.every((c) => c.path === "/health" && c.origin === undefined)).toBe(true);
  });

  it("shows the run head and the stepper for a run (AC 5)", async () => {
    const { status, html } = await server.get(`/runs/${RUN_B}`);
    expect(status).toBe(200);
    const text = visibleText(html);
    expect(text).toContain("Newest synthetic book");
    expect(text).toContain(`Run ${RUN_B.slice(0, 8)}`);
    expect(text).toContain("2 Nov 2026, 15:45 IST");
    expect(text).toContain("As of 31 Oct 2026");
    for (const step of ["Upload", "Profile", "Mask", "Score", "Evidence"]) expect(text).toContain(step);
    expect(html).toContain('aria-label="Run progress"');
    expect(html).toMatch(/aria-current="step"[^>]*>[\s\S]*?Profile[\s\S]*?Running/);
    expectSafePage(html, home, engine.url);
  });

  it.each([
    ["an invalid run id", "/runs/not-a-run"],
    ["an upper case run id", `/runs/${RUN_A.toUpperCase()}`],
    ["a run id with a path in it", "/runs/..%2F..%2Fetc"],
    ["an unknown run id", "/runs/ffffffffffffffffffffffffffffffff"],
    ["a run folder with no record yet", `/runs/${RUN_NO_RECORD}`],
    ["an address with no page", "/no-such-page"],
    // Slice 3b-2: the review page of a run that is not there.
    ["the review of an unknown run", "/runs/ffffffffffffffffffffffffffffffff/review"],
    ["the review of an invalid run id", "/runs/not-a-run/review"],
  ])("gives a plain not-found page for %s (AC 5)", async (_label, pathname) => {
    const { status, html } = await server.get(pathname);
    expect(status).toBe(404);
    const text = visibleText(html);
    expect(text).toContain("There is no run or page at this address.");
    expect(text).not.toContain("synthetic book");
    expectSafePage(html, home, engine.url);
  });
});

describe("run records that are not whole (fix round 1, items 8 and 9)", () => {
  let engine: FakeEngine;
  let home: string;
  let server: NextServer;

  beforeAll(async () => {
    engine = await startFakeEngine("0.1.0");
    home = await makeMixedHome();
    server = await startNextServer({ PREPGATE_HOME: home, PREPGATE_ENGINE_URL: engine.url });
  });

  afterAll(async () => {
    await server?.stop();
    await engine?.close();
    await rm(home, { recursive: true, force: true });
  });

  it("says an unreadable record could not be read, not that there is no run", async () => {
    const { html } = await server.get(`/runs/${RUN_BAD_JSON}`);
    const text = visibleText(html);
    expect(text).toContain("This run's record could not be read. Nothing was changed.");
    expect(text).not.toContain("There is no run or page at this address.");
    expectSafePage(html, home, engine.url);
  });

  it("writes Not given for an empty source system or owner", async () => {
    const text = visibleText((await server.get(`/runs/${RUN_BLANK}`)).html);
    expect(text).toContain("Source system: Not given");
    expect(text).toContain("Owner: Not given");
    expect(text).toContain("Ready for review");
  });
});

describe("Host check and framing (fix round 1, item 3)", () => {
  let engine: FakeEngine;
  let home: string;
  let server: NextServer;
  let port: number;
  let actionId: string;

  beforeAll(async () => {
    engine = await startFakeEngine("0.1.0");
    home = await makeMixedHome();
    server = await startNextServer({ PREPGATE_HOME: home, PREPGATE_ENGINE_URL: engine.url });
    port = Number(new URL(server.url).port);
    actionId = checkEngineActionId();
  });

  afterAll(async () => {
    await server?.stop();
    await engine?.close();
    await rm(home, { recursive: true, force: true });
  });

  const REFUSAL = "Refused. This app answers on 127.0.0.1 and localhost only.\n";

  it.each(["evil.example", "127.0.0.1.evil.example", "localhost.evil.example"])("refuses a page load with Host %s", async (name) => {
    const res = await rawGet(port, "/", { host: `${name}:${port}` });
    expect(res.status).toBe(403);
    expect(res.body).toBe(REFUSAL);
    expect(res.headers["content-type"]).toMatch(/^text\/plain/);
  });

  it("refuses a page load with the right name and the wrong port", async () => {
    expect((await rawGet(port, "/", { host: `127.0.0.1:${port + 1}` })).status).toBe(403);
  });

  it.each(["/runs/" + RUN_B, "/_next/static/chunks/x.js", "/no-such-page"])("refuses %s with a foreign Host too", async (p) => {
    expect((await rawGet(port, p, { host: `evil.example:${port}` })).status).toBe(403);
  });

  it("refuses a server action posted with a foreign Host and a matching Origin", async () => {
    const before = engine.requests.length;
    const res = await rawRequest(port, "POST", "/", {
      host: `evil.example:${port}`,
      origin: `http://evil.example:${port}`,
      "next-action": actionId,
      "content-type": "text/plain;charset=UTF-8",
      accept: "text/x-component",
    }, "[]");
    expect(res.status).toBe(403);
    expect(res.body).toBe(REFUSAL);
    expect(engine.requests.length).toBe(before);
  });

  it("control: the same server action posted to 127.0.0.1 runs", async () => {
    const before = engine.requests.length;
    const res = await rawRequest(port, "POST", "/", {
      host: `127.0.0.1:${port}`,
      origin: `http://127.0.0.1:${port}`,
      "next-action": actionId,
      "content-type": "text/plain;charset=UTF-8",
      accept: "text/x-component",
    }, "[]");
    expect(res.status).toBe(200);
    expect(res.body).toContain("0.1.0");
    expect(engine.requests.length).toBeGreaterThan(before);
  });

  // Fix round 2, item 2: Next trusts X-Forwarded-Host, so a foreign one is refused like a foreign Host.
  it("refuses a server action posted with a foreign X-Forwarded-Host", async () => {
    const before = engine.requests.length;
    const res = await rawRequest(port, "POST", "/", {
      host: `127.0.0.1:${port}`,
      "x-forwarded-host": `evil.example:${port}`,
      origin: `http://evil.example:${port}`,
      "next-action": actionId,
      "content-type": "text/plain;charset=UTF-8",
      accept: "text/x-component",
    }, "[]");
    expect(res.status).toBe(403);
    expect(res.body).toBe(REFUSAL);
    expect(engine.requests.length).toBe(before);
  });

  it("control: the same server action with an allowed X-Forwarded-Host runs", async () => {
    const before = engine.requests.length;
    const res = await rawRequest(port, "POST", "/", {
      host: `127.0.0.1:${port}`,
      "x-forwarded-host": `localhost:${port}`,
      origin: `http://localhost:${port}`,
      "next-action": actionId,
      "content-type": "text/plain;charset=UTF-8",
      accept: "text/x-component",
    }, "[]");
    expect(res.status).toBe(200);
    expect(res.body).toContain("0.1.0");
    expect(engine.requests.length).toBeGreaterThan(before);
  });

  it("refuses a page load with a foreign X-Forwarded-Host", async () => {
    const res = await rawGet(port, "/", { host: `127.0.0.1:${port}`, "x-forwarded-host": `evil.example:${port}` });
    expect(res.status).toBe(403);
    expect(res.body).toBe(REFUSAL);
  });

  it.each(["localhost", "127.0.0.1"])("serves the app on %s", async (name) => {
    expect((await rawGet(port, "/", { host: `${name}:${port}` })).status).toBe(200);
  });

  it.each([
    ["the runs page", "/", "127.0.0.1"],
    ["a run page", `/runs/${RUN_B}`, "127.0.0.1"],
    ["the not-found page", "/no-such-page", "127.0.0.1"],
    ["the refusal", "/", "evil.example"],
  ])("forbids framing on %s", async (_label, p, name) => {
    const res = await rawGet(port, p, { host: `${name}:${port}` });
    expect(res.headers["x-frame-options"]).toBe("DENY");
    expect(res.headers["content-security-policy"]).toContain("frame-ancestors 'none'");
  });

  it("forbids framing on a static file", async () => {
    const html = (await rawGet(port, "/", { host: `127.0.0.1:${port}` })).body;
    const chunk = /\/_next\/static\/chunks\/[^"]+\.js/.exec(html)?.[0];
    expect(chunk).toBeDefined();
    const res = await rawGet(port, chunk!, { host: `127.0.0.1:${port}` });
    expect(res.status).toBe(200);
    expect(res.headers["x-frame-options"]).toBe("DENY");
  });
});

describe("a slow engine (fix round 1, item 13)", () => {
  let engine: FakeEngine;
  let home: string;
  let server: NextServer;

  beforeAll(async () => {
    engine = await startFakeEngine("0.1.0", 3_000);
    engine.setMode("slow");
    home = await makeMixedHome();
    server = await startNextServer({ PREPGATE_HOME: home, PREPGATE_ENGINE_URL: engine.url });
  });

  afterAll(async () => {
    await server?.stop();
    await engine?.close();
    await rm(home, { recursive: true, force: true });
  });

  it("sends the page with the status placeholder before the engine answers", async () => {
    const port = Number(new URL(server.url).port);
    const started = Date.now();
    const PLACEHOLDER = 'data-testid="engine-status-placeholder"';
    const RUNS = "Newest synthetic book";
    const ANSWER = "Engine not running.";
    const res = await rawGet(port, "/", { host: `127.0.0.1:${port}` }, [PLACEHOLDER, RUNS, ANSWER]);
    const at = (m: string) => res.markersAt[m]! - started;
    // The placeholder and the runs list arrive well before the engine's 3 s answer and the 1.5 s timeout.
    expect(at(PLACEHOLDER)).toBeLessThan(1_000);
    expect(at(RUNS)).toBeLessThan(1_000);
    // The status line streams in last, once the health call gives up.
    expect(at(ANSWER)).toBeGreaterThanOrEqual(1_400);
    expect(at(ANSWER)).toBeGreaterThan(at(RUNS));
    expect(Date.now() - started).toBeLessThan(3_000);
  });
});

describe("with no runs and the engine down", () => {
  let home: string;
  let server: NextServer;
  let engineUrl: string;

  beforeAll(async () => {
    home = await makeHome();
    engineUrl = `http://127.0.0.1:${await freePort()}`;
    server = await startNextServer({ PREPGATE_HOME: home, PREPGATE_ENGINE_URL: engineUrl });
  });

  afterAll(async () => {
    await server?.stop();
    await rm(home, { recursive: true, force: true });
  });

  it("shows the empty state (AC 4)", async () => {
    const { status, html } = await server.get("/");
    expect(status).toBe(200);
    const text = visibleText(html);
    expect(text).toContain("No runs yet");
    expect(text).not.toContain("could not be read");
    expectSafePage(html, home, engineUrl);
  });

  it("says the engine is not running and gives the start command (AC 6)", async () => {
    const text = visibleText((await server.get("/")).html);
    expect(text).toContain("Engine not running.");
    expect(text).toContain("Start PrepGate again from its folder with ./prepgate");
    expect(text).toContain("Check again");
  });
});
