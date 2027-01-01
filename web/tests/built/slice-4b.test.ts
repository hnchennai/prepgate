import { readFileSync } from "node:fs";
import { rm, writeFile } from "node:fs/promises";
import path from "node:path";
import { afterAll, beforeAll, describe, expect, it } from "vitest";
import { CHECKS_NOTE, NEEDS_STALE, PANEL_WORDS, UNREADABLE_NEXT } from "@/lib/readiness-words";
import { bannedWordsIn } from "../helpers/banned";
import { SENTINELS, writeBundle } from "../helpers/bundle";
import { startFakeEngine, type FakeEngine } from "../helpers/fake-engine";
import { makeHome, runRecord, writeRun } from "../helpers/fixtures";
import { serverMarkersIn } from "../helpers/markers";
import { startNextServer, visibleText, type NextServer } from "../helpers/next-server";
import { WEB } from "../helpers/source";

// Slice 4b on the built app: the readiness page, the run page's readiness lines, the Score step's
// link and the checks page's anchors, on scores.json files the real engine wrote.

const DEFAULTS = "8a9b0c1d2e3f405162738495a6b7c8d9";
const REVIEWED = "9b0c1d2e3f405162738495a6b7c8d9e0";
const CANARIED = "a0b1c2d3e4f5061728394a5b6c7d8e9f";
const INSPECTED = "b1c2d3e4f5061728394a5b6c7d8e9fa0";
const APPLYING = "c2d3e4f5061728394a5b6c7d8e9fa0b1";
const FAILED = "d3e4f5061728394a5b6c7d8e9fa0b1c2";
const BROKEN = "e4f5061728394a5b6c7d8e9fa0b1c2d3";
const OVERRULED = "f5061728394a5b6c7d8e9fa0b1c2d3e4";
const STALE = "061728394a5b6c7d8e9fa0b1c2d3e4f5";

const FIXTURES = path.join(WEB, "tests", "fixtures", "readiness");
const fixture = (name: "defaults" | "reviewed", file: string) => readFileSync(path.join(FIXTURES, name, file), "utf8");

const job = (kind: "inspect" | "apply", state: "running" | "done" | "failed") => ({
  schema: 1,
  job: kind,
  state,
  error_code: state === "failed" ? "ENGINE_INTERNAL" : null,
  started_at: "2026-12-24T09:00:00+00:00",
  finished_at: state === "running" ? null : "2026-12-24T09:01:00+00:00",
  step: state === "running" ? "score" : null,
  rows: 400,
  pid: null,
});

function expectSafe(html: string, home: string, engineUrl: string) {
  expect(bannedWordsIn(html)).toEqual([]);
  expect(serverMarkersIn(html, [home, engineUrl])).toEqual([]);
  for (const sentinel of SENTINELS) expect(html).not.toContain(sentinel);
  expect(html).not.toContain("\u2014");
}

/** Every text node that is exactly `name` sits in a mono element, and there is at least one (D54). */
function expectMono(html: string, name: string) {
  const all = html.match(new RegExp(`>${name}<`, "g")) ?? [];
  const mono = html.match(new RegExp(`<span class="font-mono text-mono">${name}<`, "g")) ?? [];
  expect(all.length, name).toBeGreaterThan(0);
  expect(mono.length, name).toBe(all.length);
}

type Edit = { results: { use_case: string; verdict: string; verdict_reasons: string[]; config: { sha256: string } }[] };
/** The reviewed file with the credit verdict written as not_ready, every gate still met: the page must not recompute it. */
function overruled(): string {
  const doc = JSON.parse(fixture("reviewed", "scores.json")) as Edit;
  const credit = doc.results.find((r) => r.use_case === "credit_model")!;
  credit.verdict = "not_ready";
  credit.verdict_reasons = [];
  return JSON.stringify(doc);
}
/** The defaults file scored with a config that has changed since: another SHA-256. */
function stale(): string {
  const doc = JSON.parse(fixture("defaults", "scores.json")) as Edit;
  doc.results.find((r) => r.use_case === "credit_model")!.config.sha256 = "0".repeat(64);
  return JSON.stringify(doc);
}

/** A scores.json carrying sentinels in every place the page must not read. */
function canaried(): string {
  type Col = { column?: string };
  type Doc = {
    what_this_is?: string;
    inputs?: unknown;
    results: {
      verdict_label?: string;
      gates: { detail: Record<string, unknown>; evidence: string[]; columns: Col[] }[];
      warnings: { columns: Col[] }[];
      score: { after: { not_scored: Col[] } };
    }[];
  };
  const doc = JSON.parse(fixture("defaults", "scores.json")) as Doc;
  doc.what_this_is = SENTINELS[0];
  doc.inputs = { source: SENTINELS[1] };
  for (const result of doc.results) {
    result.verdict_label = SENTINELS[2];
    for (const gate of result.gates) {
      gate.detail.cell_value = SENTINELS[3];
      gate.evidence = [SENTINELS[4]];
      for (const column of gate.columns) column.column = SENTINELS[1];
    }
    for (const warning of result.warnings) for (const column of warning.columns) column.column = SENTINELS[1];
    for (const item of result.score.after.not_scored) item.column = SENTINELS[1];
  }
  return JSON.stringify(doc);
}

describe("the readiness page (slice 4b)", () => {
  let engine: FakeEngine;
  let home: string;
  let server: NextServer;

  beforeAll(async () => {
    home = await makeHome();
    engine = await startFakeEngine("0.1.0", 5_000, { home });
    const applied: [string, "defaults" | "reviewed", string | null][] = [
      [DEFAULTS, "defaults", null],
      [REVIEWED, "reviewed", null],
      [CANARIED, "defaults", canaried()],
      [BROKEN, "defaults", "{not json"],
      [OVERRULED, "reviewed", overruled()],
      [STALE, "defaults", stale()],
    ];
    for (const [id, name, scores] of applied) {
      const dir = await writeRun(home, id, runRecord(id, { dataset_name: "Scored synthetic book" }), { job: job("apply", "done") });
      await writeBundle(dir);
      for (const file of ["columns.json", "findings.json"]) await writeFile(path.join(dir, "bundle", file), fixture(name, file));
      await writeFile(path.join(dir, "bundle", "scores.json"), scores ?? fixture(name, "scores.json"));
      for (const file of ["dataset.parquet", "masked.csv", "evidence_pack.pdf"]) await writeFile(path.join(dir, "bundle", file), "");
    }
    const inspected = await writeRun(home, INSPECTED, runRecord(INSPECTED), { raw: true, job: job("inspect", "done") });
    await writeBundle(inspected);
    for (const [id, state] of [[APPLYING, "running"], [FAILED, "failed"]] as const) {
      const dir = await writeRun(home, id, runRecord(id), { job: job("apply", state) });
      await writeBundle(dir);
      // A stale file from an earlier Apply: never shown while this one runs or after it failed.
      await writeFile(path.join(dir, "bundle", "scores.json"), fixture("defaults", "scores.json"));
    }
    server = await startNextServer({ PREPGATE_HOME: home, PREPGATE_ENGINE_URL: engine.url });
  });

  afterAll(async () => {
    // Criterion 12: no column name reaches a log line of the web app.
    const log = server?.output() ?? "";
    for (const name of ["loanAccountNumber", "gender", "collectorRemarks", ...SENTINELS]) expect(log).not.toContain(name);
    await server?.stop();
    await engine?.close();
    await rm(home, { recursive: true, force: true });
  });

  it("criterion 1 (D68): the run page names each use case's verdict and links to the page; Score links when done", async () => {
    const { html } = await server.get(`/runs/${DEFAULTS}`);
    const lines = [...html.matchAll(/data-testid="readiness-line" data-use-case="([a-z_]+)"/g)].map((m) => m[1]);
    expect(lines).toEqual(["credit_model", "rag_llm", "collections_bot"]);
    const start = html.indexOf('data-testid="readiness-summary"');
    const summary = visibleText(html.slice(start, html.indexOf("Open readiness", start)));
    expect(summary).toContain("Credit model: Not ready");
    expect(summary).toContain("Collections bot: Ready");
    expect(html).toContain(`href="/runs/${DEFAULTS}/readiness"`);
    const step = /<a [^>]*data-testid="step-link-Score"[^>]*>Score<\/a>/.exec(html)?.[0] ?? "";
    expect(step).toContain(`href="/runs/${DEFAULTS}/readiness"`);
    expect(step).toContain("underline");
    expect(/<a [^>]*data-testid="readiness-link"[^>]*>/.exec(html)?.[0]).toContain("underline");
    const inspected = await server.get(`/runs/${INSPECTED}`);
    expect(inspected.html).not.toContain("step-link-Score");
    expect(inspected.html).not.toContain("readiness-summary");
  });

  it("criterion 2: before a finished Apply, one line on when readiness is scored, and no verdict", async () => {
    for (const [id, kind] of [
      [INSPECTED, "not_applied"],
      [APPLYING, "applying"],
      [FAILED, "apply_failed"],
      [BROKEN, "unreadable"],
    ] as const) {
      const { status, html } = await server.get(`/runs/${id}/readiness`);
      expect(status).toBe(200);
      expect(html).toContain(`data-state="${kind}"`);
      expect(visibleText(html)).toContain(PANEL_WORDS[kind]);
      expect(html).not.toContain('data-testid="readiness-card"');
      expect(html).not.toContain('data-testid="verdict"');
    }
  });

  it("criteria 3, 4, 10, 11 (D36): on defaults the credit card is Not ready with the unique-key gate first", async () => {
    const { status, html } = await server.get(`/runs/${DEFAULTS}/readiness`);
    expect(status).toBe(200);
    const cards = [...html.matchAll(/data-testid="readiness-card" data-use-case="([a-z_]+)"/g)].map((m) => m[1]);
    expect(cards).toEqual(["credit_model", "rag_llm", "collections_bot"]);
    const credit = html.slice(html.indexOf('data-use-case="credit_model"'), html.indexOf('data-use-case="rag_llm"'));
    expect(credit).toContain('data-verdict="not_ready"');
    const gates = [...credit.matchAll(/data-testid="gate" data-gate="([a-z_]+)" data-met="(true|false)"/g)].map((m) => [m[1], m[2]]);
    expect(gates[0]).toEqual(["unique_loan_key", "false"]);
    expect(gates[1]).toEqual(["core_fields", "false"]);
    expect(gates.slice(2).every(([, met]) => met === "true")).toBe(true);
    const text = visibleText(credit);
    expect(text).toContain("What it needs: A loan id column with almost no repeated or emptied keys in the export.");
    expect(text).toContain("Repeated or emptied keys: 10.0%. Allowed: at most 0.5%.");
    expect(text).toContain("2 gates not met. First: A unique loan key with 0.5% or fewer duplicates.");
    expect(credit).not.toContain(NEEDS_STALE.replace(/'/g, "&#x27;"));
    expect(text).toContain("40 of 400 keys are repeated or emptied in the export");
    expect(text).toMatch(/readiness\/credit_model\.yaml , version 0\.1\.0 , SHA-256 [0-9a-f]{12}/);
    expectMono(html, "loanAccountNumber");
    expectSafe(html, home, engine.url);
  });

  it("criteria 6, 7 (D70): Ready with fixes says why; lost points link to the checks page's rows", async () => {
    const { html } = await server.get(`/runs/${REVIEWED}/readiness`);
    const credit = html.slice(html.indexOf('data-use-case="credit_model"'), html.indexOf('data-use-case="rag_llm"'));
    expect(credit).toContain('data-verdict="ready_with_fixes"');
    const why = visibleText(credit.slice(credit.indexOf('data-testid="fix-reasons"'), credit.indexOf('data-testid="cannot-tell"')));
    expect(why).toContain("2 protected attributes were kept by the default choice, not by a person:");
    for (const name of ["gender", "maritalStatus", "collectionStatus", "writeOffDate", "closureDate", "settlementFlag"]) {
      expect(why).toContain(name);
      expectMono(html, name);
    }
    expect(visibleText(credit)).toContain("99.96 after Apply, out of 100.");
    expect(credit).toMatch(new RegExp(`data-testid="lost-point" data-check="CMP-001"[\\s\\S]*?href="/runs/${REVIEWED}/checks#check-CMP-001"[^>]*>[\\s\\S]*?Missing values</a>`));
    expectSafe(html, home, engine.url);
  });

  it("criterion 9: cannot-tell lines, and the collections export mark", async () => {
    const { html } = await server.get(`/runs/${DEFAULTS}/readiness`);
    const collections = visibleText(html.slice(html.indexOf('data-use-case="collections_bot"')));
    expect(collections).toContain("Cannot tell from this file");
    expect(collections).toContain("The masked export is marked not for live outreach.");
    expect(visibleText(html)).toContain("The RBI draft's data quality dimensions this file cannot show: accuracy, relevance and reliability.");
  });

  it("criterion 8: the checks page has one anchor per row, on the row, and says once its results are from Inspect", async () => {
    const { html } = await server.get(`/runs/${DEFAULTS}/checks`);
    expect(html).toContain('id="check-CMP-001"');
    expect(html).toContain('id="check-UNQ-002"');
    const ids = [...html.matchAll(/ id="(check-[^"]+)"/g)].map((m) => m[1]);
    expect(new Set(ids).size).toBe(ids.length);
    // Every id is on a row, and every row has one.
    const rows = [...html.matchAll(/<details [^>]*>/g)].map((m) => m[0]).filter((tag) => tag.includes('data-testid="check-row"'));
    expect(rows.length).toBe(ids.length);
    for (const tag of rows) expect(tag).toMatch(/ id="check-[^"]+"/);
    expect(html).not.toMatch(/<span [^>]*id="check-/);
    const note = html.slice(html.indexOf('data-testid="from-inspect"'), html.indexOf("</p>", html.indexOf('data-testid="from-inspect"')));
    expect(visibleText(note).replace(/\s+/g, " ")).toContain("readiness page");
    expect(note).toContain(`href="/runs/${DEFAULTS}/readiness"`);
    expect(html.split('data-testid="from-inspect"').length - 1).toBe(1);
    expect(visibleText(html).replace(/\s+/g, " ")).toContain(CHECKS_NOTE[0].trim());
    expectSafe(html, home, engine.url);
    const inspected = await server.get(`/runs/${INSPECTED}/checks`);
    expect(inspected.html).not.toContain('data-testid="from-inspect"');
    // The readiness page's gate links land on an anchor the checks page has.
    const page = await server.get(`/runs/${DEFAULTS}/readiness`);
    const links = [...page.html.matchAll(new RegExp(`href="/runs/${DEFAULTS}/checks#([^"]+)"`, "g"))].map((m) => m[1]);
    expect(links.length).toBeGreaterThan(0);
    for (const anchor of new Set(links)) expect(ids, anchor).toContain(anchor);
  });

  it("criteria 12 and 14: unread fields with sentinels never reach the page; an unreadable file shows a fixed sentence", async () => {
    const { status, html } = await server.get(`/runs/${CANARIED}/readiness`);
    expect(status).toBe(200);
    expect(html).toContain('data-testid="readiness-card"');
    expectSafe(html, home, engine.url);
    const broken = await server.get(`/runs/${BROKEN}/readiness`);
    expect(visibleText(broken.html)).toContain(PANEL_WORDS.unreadable);
    expect(broken.html).not.toContain("{not json");
    expectSafe(broken.html, home, engine.url);
    expect(visibleText(broken.html)).toContain(UNREADABLE_NEXT);
    expect(visibleText(broken.html)).not.toContain("Reload the page to try again.");
    const run = await server.get(`/runs/${BROKEN}`);
    expectSafe(run.html, home, engine.url);
  });

  it("the verdict is never recomputed: not_ready with every gate met stays Not ready on the card and the run page", async () => {
    const page = await server.get(`/runs/${OVERRULED}/readiness`);
    const credit = page.html.slice(page.html.indexOf('data-use-case="credit_model"'), page.html.indexOf('data-use-case="rag_llm"'));
    expect(credit).toContain('data-verdict="not_ready"');
    expect(credit).not.toContain('data-met="false"');
    const run = await server.get(`/runs/${OVERRULED}`);
    const line = /data-testid="readiness-line" data-use-case="credit_model"[\s\S]*?<\/li>/.exec(run.html)?.[0] ?? "";
    expect(line).toContain('data-verdict="not_ready"');
    expect(visibleText(line)).toContain("Not ready");
  });

  it("fix round 1 item 1: a config changed since the run shows no needs line, and says so once", async () => {
    const { html } = await server.get(`/runs/${STALE}/readiness`);
    const credit = html.slice(html.indexOf('data-use-case="credit_model"'), html.indexOf('data-use-case="rag_llm"'));
    expect(credit).not.toContain('data-testid="gate-needs"');
    expect(credit.split(NEEDS_STALE.replace(/'/g, "&#x27;")).length - 1).toBe(1);
    // The other cards' configs did not change: their failed gates still say what they need.
    const rag = html.slice(html.indexOf('data-use-case="rag_llm"'), html.indexOf('data-use-case="collections_bot"'));
    expect(rag).toContain('data-testid="gate-needs"');
  });
});
