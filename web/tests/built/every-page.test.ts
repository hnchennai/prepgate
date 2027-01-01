import { request } from "node:http";
import { readFileSync } from "node:fs";
import { mkdir, rm, writeFile } from "node:fs/promises";
import path from "node:path";
import { JSDOM } from "jsdom";
import { afterAll, beforeAll, describe, expect, it } from "vitest";
import { checkPage } from "../helpers/axe";
import { writeBundle } from "../helpers/bundle";
import { writeExports } from "../helpers/downloads";
import { deleteRecord, startFakeEngine, type FakeEngine, type ReviewBehaviour } from "../helpers/fake-engine";
import { makeHome, runRecord, writeRun } from "../helpers/fixtures";
import { deleted, lineageOf, notDeleted, writeLineage } from "../helpers/lineage";
import { startNextServer, type NextServer } from "../helpers/next-server";
import { REVIEW_COLUMNS_JSON, reviewBody } from "../helpers/review";
import { writeSamples } from "../helpers/samples";
import { WEB } from "../helpers/source";
import { loadsOf, offOrigin } from "../helpers/urls";

// Slice 6 on the built app, every page in every state that has its own markup:
// - it loads nothing from another address (AC 28), in its tags or in its Link header;
// - axe-core finds nothing wrong with it (D77), with every dialog closed and with each one open.
// The states only a press can reach are in tests/unit/accessibility.test.tsx.

const fixture = (name: "defaults" | "reviewed", file: string) => readFileSync(path.join(WEB, "tests", "fixtures", "readiness", name, file), "utf8");
const job = (kind: "inspect" | "apply", state: "running" | "done" | "failed" | "cancelled", more: Record<string, unknown> = {}) => ({
  schema: 1,
  job: kind,
  state,
  error_code: state === "failed" ? "ENGINE_INTERNAL" : null,
  started_at: "2026-12-26T09:00:00+00:00",
  finished_at: state === "running" ? null : "2026-12-26T09:01:00+00:00",
  step: state === "running" ? "checks" : null,
  rows: 400,
  pid: null,
  ...more,
});
const SHEETS = { schema: 1, sheets: [{ index: 1, name: "Summary", hidden: false }, { index: 2, name: "Loans", hidden: false }, { index: 3, name: "Notes", hidden: true }] };

/** A run id per name, so a state reads by name below. */
const ids = new Map<string, string>();
function id(name: string): string {
  if (!ids.has(name)) ids.set(name, (ids.size + 1).toString(16).padStart(32, "a"));
  return ids.get(name)!;
}

interface State {
  name: string;
  page: string;
  /** Text only this state shows: a state that is not reached proves nothing. */
  shows: string;
  /** Markup this state must not have, where another state of the page shows the same text. */
  lacks?: string;
  status?: number;
  dialogs?: number;
}
/** What each page shows when its results are there, and when they are not. */
const PROFILE = { ready: 'data-testid="profile-table"', not: "The profile is not ready" };
const CHECKS = { ready: 'data-testid="check-row"', not: "The checks are not ready" };
const run = (name: string, shows: string, dialogs = 1, query = ""): State => ({ name: `run, ${name}`, page: `/runs/${id(name)}${query}`, shows, dialogs });
const FULL: State[] = [
  { name: "runs, listed, with one unreadable", page: "/", shows: "unreadable-note" },
  { name: "runs, one just deleted", page: `/?deleted=${id("gone")}`, shows: 'data-testid="deleted-run" data-state="deleted"' },
  { name: "runs, a delete not finished", page: `/?deleted=${id("stuck")}`, shows: "unfinished-deletes" },
  { name: "upload, with samples", page: "/upload", shows: 'data-testid="samples"' },
  { name: "not found", page: "/nothing-here", shows: 'data-testid="not-found"', status: 404 },
  { name: "a run that is not there", page: `/runs/${id("never made")}`, shows: 'data-testid="not-found"', status: 404 },
  run("unreadable", "unreadable-run"),
  run("job unreadable", "job-unreadable", 0),
  run("inspect running", "Inspect is running"),
  run("apply running", "Apply is running"),
  run("pick a sheet", 'data-testid="pick-sheet"'),
  run("a sheet chosen", "is the sheet chosen for this run"),
  run("not started", "start-problem", 1, "?problem=HTTP_INTERNAL_ERROR"),
  run("no file", 'data-testid="no-file"'),
  run("inspected", "Inspect is done"),
  run("inspected, results unreadable", "Could not be read"),
  run("applied on defaults", 'data-testid="download-pack"'),
  run("applied after review", 'data-testid="download-pack"'),
  run("applied, scores unreadable", "could not be read"),
  run("inspect failed", "Inspect failed"),
  run("apply failed", "Apply failed"),
  run("inspect cancelled", "Inspect was cancelled"),
  run("expired", 'data-testid="expired"'),
  ...(
    [
      ["inspected", PROFILE.ready, CHECKS.ready],
      ["inspected, results unreadable", PROFILE.not, CHECKS.not],
      ["applied on defaults", PROFILE.ready, 'data-testid="from-inspect"'],
      ["not started", PROFILE.not, CHECKS.not],
    ] as const
  ).flatMap(([name, profile, checks]) => [
    { name: `profile, ${name}`, page: `/runs/${id(name)}/profile`, shows: profile },
    { name: `checks, ${name}`, page: `/runs/${id(name)}/checks`, shows: checks },
  ]),
  ...(
    [
      ["applied on defaults", "2 gates not met."],
      ["applied after review", "Ready with fixes"],
      ["applied, scores unreadable", "The readiness results of this run could not be read."],
      ["apply running", "Readiness is scored when it finishes."],
      ["apply failed", "Apply failed, so readiness was not scored."],
      ["inspected", "Apply has not run on this run."],
    ] as const
  ).map(([name, shows]) => ({ name: `readiness, ${name}`, page: `/runs/${id(name)}/readiness`, shows })),
  { name: "review, open", page: `/runs/${id("review")}/review`, shows: 'data-testid="group-decision"', dialogs: 1 },
  { name: "review, blocked", page: `/runs/${id("review blocked")}/review`, shows: 'data-testid="blocking"', dialogs: 1 },
  { name: "review, read only", page: `/runs/${id("review read only")}/review`, shows: 'data-testid="read-only"' },
  { name: "review, unreadable", page: `/runs/${id("review unreadable")}/review`, shows: "The review of this run could not be read." },
  { name: "review, not ready", page: `/runs/${id("not started")}/review`, shows: "The review is not ready" },
  { name: "download refused", page: `/runs/${id("inspected")}/download/pack`, shows: "This run has no such file to download.", status: 404 },
];
const EMPTY: State[] = [
  { name: "runs, none yet", page: "/", shows: 'data-testid="empty-state"' },
  { name: "upload, no samples", page: "/upload", shows: 'data-testid="upload-form"', lacks: 'data-testid="samples"' },
];

let engine: FakeEngine;
const homes: string[] = [];
const servers: NextServer[] = [];
let full: NextServer;
let empty: NextServer;

async function fill(home: string) {
  await writeSamples(home);
  await mkdir(path.join(home, "deleted-runs"), { recursive: true });
  for (const [name, finished] of [["gone", true], ["stuck", false], ["also stuck", false]] as const) {
    await writeFile(path.join(home, "deleted-runs", `${id(name)}.json`), JSON.stringify(deleteRecord(id(name), finished)));
  }
  const write = (name: string, extra: Parameters<typeof writeRun>[3] = {}, record: unknown = runRecord(id(name), { dataset_name: "Synthetic book" })) => writeRun(home, id(name), record, extra);
  await write("unreadable", { raw: true }, "{not json");
  await writeFile(path.join(await write("job unreadable", { raw: true }), "job.json"), "{not json");
  await write("inspect running", { raw: true, job: job("inspect", "running") });
  const bundled = async (name: string, extra: Parameters<typeof writeRun>[3]) => {
    const dir = await write(name, extra);
    await writeBundle(dir);
    return dir;
  };
  await bundled("apply running", { raw: true, job: job("apply", "running", { step: "mask" }) });
  for (const name of ["pick a sheet", "a sheet chosen"]) {
    const dir = await write(name, { raw: true });
    await writeFile(path.join(dir, "sheets.json"), JSON.stringify(SHEETS));
    if (name === "a sheet chosen") await writeFile(path.join(dir, "inputs.json"), JSON.stringify({ sheet_index: 2 }));
  }
  await write("not started", { raw: true });
  await write("no file");
  await bundled("inspected", { raw: true, job: job("inspect", "done") });
  await write("inspected, results unreadable", { raw: true, job: job("inspect", "done"), bundle: ["profile.json", "columns.json", "findings.json"] });
  for (const [name, set, scores] of [["applied on defaults", "defaults", null], ["applied after review", "reviewed", null], ["applied, scores unreadable", "defaults", "{not json"]] as const) {
    const dir = await bundled(name, { job: job("apply", "done") });
    await writeExports(dir);
    await writeFile(path.join(dir, "bundle", "scores.json"), scores ?? fixture(set, "scores.json"));
    if (set === "reviewed") for (const file of ["columns.json", "findings.json"]) await writeFile(path.join(dir, "bundle", file), fixture(set, file));
    await writeLineage(dir, lineageOf(deleted()));
    await mkdir(path.join(dir, "raw"));
  }
  await write("inspect failed", { job: job("inspect", "failed", { error_code: "WORKBOOK_ENCRYPTED" }) });
  const failed = await bundled("apply failed", { job: job("apply", "failed") });
  await writeLineage(failed, lineageOf(notDeleted("delete_failed", "after_failure")));
  await write("inspect cancelled", { job: job("inspect", "cancelled") });
  const expired = await write("expired");
  await writeFile(path.join(expired, "expired.json"), JSON.stringify({ schema: 1, expired_at: "2026-12-26T10:00:00+00:00", idle_limit_minutes: 120, raw_deleted: true }));
  const reviews: [string, ReviewBehaviour][] = [
    ["review", { body: reviewBody() }],
    ["review blocked", { body: reviewBody({ blocking: [{ position: 2, code: "KEEP_NEEDS_REASON", field: "keep_reason" }] }) }],
    ["review read only", { body: reviewBody({ editable: false, not_editable_because: "expired" }) }],
    ["review unreadable", { status: 500, code: "HTTP_INTERNAL_ERROR" }],
  ];
  for (const [name, behaviour] of reviews) {
    const dir = await bundled(name, { raw: true, job: job("inspect", "done") });
    await writeFile(path.join(dir, "bundle", "columns.json"), JSON.stringify(REVIEW_COLUMNS_JSON));
    engine.setReview(id(name), behaviour);
  }
}

beforeAll(async () => {
  homes.push(await makeHome(), await makeHome());
  engine = await startFakeEngine("0.1.0", 5_000, { home: homes[0] });
  await fill(homes[0]!);
  full = await startNextServer({ PREPGATE_HOME: homes[0]!, PREPGATE_ENGINE_URL: engine.url });
  servers.push(full);
  // Nothing listens here: the pages with no runs are also the pages with the engine stopped.
  empty = await startNextServer({ PREPGATE_HOME: homes[1]!, PREPGATE_ENGINE_URL: "http://127.0.0.1:9" });
  servers.push(empty);
});

afterAll(async () => {
  for (const server of servers) await server.stop();
  await engine?.close();
  for (const home of homes) await rm(home, { recursive: true, force: true });
});

async function open(state: State) {
  const base = (EMPTY.includes(state) ? empty : full).url;
  const response = await fetch(`${base}${state.page}`, { headers: { accept: "text/html" }, signal: AbortSignal.timeout(15_000) });
  const html = await response.text();
  expect(response.status).toBe(state.status ?? 200);
  // Markup as it is written, or words as they are read. What Next.js streams late is in the page too.
  const { document } = new JSDOM(html).window;
  for (const tag of document.querySelectorAll("script, style")) tag.remove();
  expect(document.body.innerHTML.includes(state.shows) || document.body.textContent!.includes(state.shows), `${state.shows} is not on the page`).toBe(true);
  if (state.lacks !== undefined) expect(document.body.innerHTML).not.toContain(state.lacks);
  return { base, html, link: response.headers.get("link"), policy: response.headers.get("content-security-policy") ?? "" };
}

describe.each([...FULL, ...EMPTY])("$name", (state) => {
  it("loads nothing from another address (AC 28)", async () => {
    const { base, html, link } = await open(state);
    expect(offOrigin(html, link, base)).toEqual([]);
  });

  it("tells the browser to load from, send to and be framed by this app alone (AC 28)", async () => {
    const { html, policy } = await open(state);
    const rules = Object.fromEntries(policy.split("; ").map((rule) => [rule.split(" ")[0], rule.split(" ").slice(1)]));
    const nonce = /^'nonce-([A-Za-z0-9+/=]{40,})'$/.exec(rules["script-src"]?.[1] ?? "")?.[1];
    expect(nonce).toBeDefined();
    const [own, none] = [["'self'"], ["'none'"]];
    expect(rules).toEqual({
      "default-src": own, "script-src": ["'self'", `'nonce-${nonce}'`], "style-src": ["'self'", `'nonce-${nonce}'`], "img-src": own, "font-src": own, "connect-src": own,
      "media-src": none, "object-src": none, "frame-src": none, "worker-src": none, "base-uri": none, "form-action": own, "frame-ancestors": none,
    });
    // The page works under its own rules: what is inside it carries the nonce, and no tag holds a style or a handler.
    const document = new JSDOM(html).window.document;
    const inside = [...document.querySelectorAll("script:not([src]), style")];
    expect(inside.length).toBeGreaterThan(0);
    for (const tag of inside) expect(tag.getAttribute("nonce"), tag.outerHTML.slice(0, 80)).toBe(nonce);
    expect([...document.querySelectorAll("*")].flatMap((tag) => tag.getAttributeNames()).filter((name) => name === "style" || name.startsWith("on"))).toEqual([]);
  });

  it("has nothing axe-core finds wrong, with every dialog closed and each one open (D77)", async () => {
    const { base, html } = await open(state);
    const closed = await checkPage(html, `${base}${state.page}`);
    expect(closed.problems).toEqual([]);
    expect(closed.rules).toBeGreaterThan(5);
    const dialogs = new JSDOM(html).window.document.querySelectorAll("dialog").length;
    expect(dialogs).toBe(state.dialogs ?? 0);
    for (let i = 0; i < dialogs; i++) {
      const opened = await checkPage(html, `${base}${state.page}`, (document) => document.querySelectorAll("dialog")[i]!.setAttribute("open", ""));
      expect(opened.problems).toEqual([]);
    }
  });
});

describe("what is said and where the focus lands", () => {
  // A live region is read when its words change, so it must be there before they do.
  it.each([
    ["not started", ""],
    ["inspect running", "Inspect is running."],
    ["inspected", "Inspect is done."],
    ["apply running", "Apply is running."],
    ["applied on defaults", "Apply is done."],
  ])("the page of a run (%s) has the job's state in a live region", async (name, words) => {
    const { html } = await full.get(`/runs/${id(name)}`);
    const said = [...new JSDOM(html).window.document.querySelectorAll("[role='status'].sr-only")].map((region) => region.textContent);
    expect(said).toContain(words);
  });

  // The page changes in place. An alert is said when it comes onto the page, so it must be a new element,
  // not the running panel under another name: each panel is sent with a key of its own.
  it("a job that stops is sent as a new part of the page, not as a change to the running one", async () => {
    const keyOf = async (name: string, panel: string) => {
      const sent = await (await fetch(`${full.url}/runs/${id(name)}`, { headers: { RSC: "1" }, signal: AbortSignal.timeout(15_000) })).text();
      return new RegExp(`\\["\\$","section",("[^"]*"|null),\\{[^{}]*"data-testid":"${panel}"`).exec(sent)?.[1];
    };
    expect([await keyOf("apply running", "running"), await keyOf("apply failed", "stopped")]).toEqual(['"running"', '"stopped"']);
  });

  it.each([["inspected", "Keep the run"], ["inspect running", "Keep running"]])("the dialogs of a run (%s) open on the safe button", async (name, safe) => {
    const { html } = await full.get(`/runs/${id(name)}`);
    const dialogs = [...new JSDOM(html).window.document.querySelectorAll("dialog")];
    expect(dialogs.map((dialog) => [...dialog.querySelectorAll("[autofocus]")].map((control) => control.textContent))).toEqual([[safe]]);
  });
});

// lib/server/content-policy.ts says that these two carry no policy, as they come before the proxy.
it("the two answers of Next.js itself without a policy hold no page, and lead nowhere else", async () => {
  const slash = await fetch(`${full.url}/runs/`, { redirect: "manual" });
  expect([slash.status, slash.headers.get("location"), slash.headers.get("content-security-policy")]).toEqual([308, "/runs", null]);
  expect(await slash.text()).not.toContain("<");
  const trace = await new Promise<{ status?: number; policy?: string; body: string }>((resolve, reject) => {
    const asked = request(full.url, { method: "TRACE" }, (answer) => {
      let body = "";
      answer.on("data", (part) => (body += String(part))).on("end", () => resolve({ status: answer.statusCode, policy: answer.headers["content-security-policy"] as string | undefined, body }));
    });
    asked.on("error", reject).end();
  });
  expect(trace).toEqual({ status: 500, policy: undefined, body: "Internal Server Error" });
});

describe("the page's title", () => {
  // The browser's tab, and what a screen reader says when the page changes. Fixed words: never a
  // dataset's name, which a person typed.
  it.each([
    ["/", "Runs | PrepGate"],
    ["/upload", "New run | PrepGate"],
    [`/runs/${id("inspected")}`, "Run | PrepGate"],
    [`/runs/${id("inspected")}/profile`, "Profile | PrepGate"],
    [`/runs/${id("inspected")}/checks`, "Checks | PrepGate"],
    [`/runs/${id("review")}/review`, "Review | PrepGate"],
    [`/runs/${id("applied on defaults")}/readiness`, "Readiness | PrepGate"],
    ["/nothing-here", "Not found | PrepGate"],
  ])("%s is %s", async (page, title) => {
    const { html } = await full.get(page);
    expect([...html.matchAll(/<title>([^<]*)<\/title>/g)].map((m) => m[1])).toEqual([title]);
  });
});

describe("controls", () => {
  it("the origin check reads the stylesheet, scripts and fonts of a real page", async () => {
    const { html, link } = await open(FULL[0]!);
    const loads = loadsOf(html, link);
    for (const kind of [/\.css/, /\.js/, /\.(ttf|woff2?)/]) expect(loads.some((url) => kind.test(url)), String(kind)).toBe(true);
  });

  it("axe-core reports a page with a nameless button, a repeated id and no language", async () => {
    const found = await checkPage('<!doctype html><html><head><title>x</title></head><body><main><h1>x</h1><button></button><p id="a">a</p><button aria-labelledby="a">b</button><p id="a">c</p></main></body></html>', "http://127.0.0.1/");
    for (const rule of ["button-name", "html-has-lang", "duplicate-id-aria"]) expect(found.problems.join("\n")).toContain(rule);
  });

  it("our own rules report a table that scrolls with no name, headers with no scope, a dialog that opens on its risky button and faint words", async () => {
    const table = "<table><thead><tr><th>a</th></tr></thead><tbody><tr><th>b</th><td>c</td></tr></tbody></table>";
    const found = await checkPage(`<!doctype html><html lang="en"><head><title>x</title></head><body><main><h1>x</h1><div class="overflow-x-auto">${table}</div><dialog aria-labelledby="t" aria-describedby="t"><p id="t">Sure?</p><button>Delete</button><form method="dialog"><button>Keep</button></form></dialog><button class="bg-accent text-ink">Go</button><label>c<input class="border border-rule"></label></main></body></html>`, "http://127.0.0.1/");
    for (const rule of ["scroll:", "scope=col", "scope=row", "dialog: its first control", "contrast: ink on accent", "field:"]) expect(found.problems.join("\n")).toContain(rule);
  });
});
