import { readdir, readFile, rm, writeFile } from "node:fs/promises";
import path from "node:path";
import { afterAll, beforeAll, beforeEach, describe, expect, it } from "vitest";
import { describeCode } from "@/lib/error-codes";
import { MAX_REQUEST_BYTES, MAX_UPLOAD_BYTES } from "@/lib/upload-rules";
import { actionId, postAction } from "../helpers/actions";
import { bannedWordsIn } from "../helpers/banned";
import { FINDINGS, SENTINELS, writeBundle } from "../helpers/bundle";
import { freePort, startFakeEngine, type FakeEngine } from "../helpers/fake-engine";
import { makeHome, runRecord, writeRun } from "../helpers/fixtures";
import { reviewBody } from "../helpers/review";
import { serverMarkersIn } from "../helpers/markers";
import { startNextServer, visibleText, type NextServer } from "../helpers/next-server";
import { rawRequest } from "../helpers/raw-http";

// Slice 2b-2 on the built app: upload (D45, AC 1 to 3, T3), the run page (D46, scenarios 7 to
// 10), profile (AC 4, D21, D26) and checks (AC 5, D29), against a fake engine that follows the
// 2b contract.

const FILE_NAME = "Ravi_Kumar_PAN_list.csv";
const CELL = "SENTINELCELLVALUE77";

function expectSafe(html: string, home: string, engineUrl: string) {
  expect(bannedWordsIn(html)).toEqual([]);
  expect(serverMarkersIn(html, [home, engineUrl])).toEqual([]);
  for (const sentinel of [...SENTINELS, CELL, "Ravi"]) expect(html).not.toContain(sentinel);
}

function uploadForm(file: File, overrides: Record<string, string> = {}): FormData {
  const data = new FormData();
  data.append("file", file);
  const fields: Record<string, string> = {
    dataset_name: "Synthetic retail book",
    source_system: "Synthetic LOS",
    owner: "Demo owner",
    as_of: "2026-10-31",
    outcome_column: "",
    outcome_meaning: "",
    ...overrides,
  };
  for (const [k, v] of Object.entries(fields)) data.append(k, v);
  data.append("use_cases", "credit_model");
  data.append("use_cases", "collections_bot");
  return data;
}

const csv = () => new File([`loan_id,remark\nSYN0001,${CELL}\n`], FILE_NAME, { type: "text/csv" });
/** The engine calls on run routes, in order. GET /health is left out: every page asks it for the status line. */
const runCalls = (engine: FakeEngine, runId: string) =>
  engine.requests.filter((r) => r.path.startsWith("/runs/")).map((r) => `${r.method} ${r.path.replace(runId, "<run>")}`);
/**
 * D54: every text node that is exactly `name` sits in a mono element, and there is at least one.
 * A PII pill holds PrepGate's own class label (for example "PAN"), not a name from the file, so
 * pills are left out first.
 */
function expectMonoEverywhere(page: string, name: string) {
  const html = page.replace(/<span[^>]*data-testid="pii-tag"[^>]*>[^<]*<\/span>/g, "");
  const escaped = name.replace(/[.*+?^${}()|[\]\\]/g, "\\$&");
  const all = html.match(new RegExp(`>${escaped}<`, "g")) ?? [];
  const mono = html.match(new RegExp(`<[a-z]+ class="[^"]*\\bfont-mono\\b[^"]*"[^>]*>${escaped}<`, "g")) ?? [];
  expect(all.length, name).toBeGreaterThan(0);
  expect(mono.length, name).toBe(all.length);
}

const runsIn = async (home: string) => (await readdir(path.join(home, "runs")).catch(() => [] as string[])).filter((n) => /^[0-9a-f]{32}$/.test(n));

describe("upload (D45, AC 1 to 3, T3)", () => {
  let engine: FakeEngine;
  let home: string;
  let server: NextServer;
  let uploadId: string;

  beforeAll(async () => {
    home = await makeHome();
    engine = await startFakeEngine("0.1.0", 5_000, { home });
    server = await startNextServer({ PREPGATE_HOME: home, PREPGATE_ENGINE_URL: engine.url });
    uploadId = actionId("uploadAndInspect");
  });

  afterAll(async () => {
    await server?.stop();
    await engine?.close();
    await rm(home, { recursive: true, force: true });
  });

  beforeEach(async () => {
    await rm(path.join(home, "runs"), { recursive: true, force: true });
    engine.requests.length = 0;
    engine.setSheets({ sheets: [] });
    engine.setInspect("start");
  });

  it("shows one form with every field of AC 3 and one primary button", async () => {
    const { status, html } = await server.get("/upload");
    expect(status).toBe(200);
    const text = visibleText(html);
    for (const label of ["File", "Dataset name", "Source system", "Data owner", "As-of date", "Use cases", "Credit model", "RAG and LLM context", "Collections bot", "Outcome column (optional)", "What the outcome records", "Converted", "Churned", "Topped up", "Defaulted", "Other"]) {
      expect(text, label).toContain(label);
    }
    expect(text).toContain("Upload and inspect");
    expect(html.match(/bg-accent text-white/g)).toHaveLength(1);
    expect(html).toContain('href="/upload"');
    expect(text).toContain("New run");
    expectSafe(html, home, engine.url);
  });

  it("stores a CSV, asks the engine for sheets and starts Inspect, then opens the run page", async () => {
    const res = await postAction(server.url, "/upload", uploadId, [uploadForm(csv())]);
    const runs = await runsIn(home);
    expect(runs).toHaveLength(1);
    expect(res.redirect).toContain(`/runs/${runs[0]}`);
    // The engine is asked it is up before anything is written, then the run routes in order.
    expect(engine.requests[0]?.path).toBe("/health");
    expect(runCalls(engine, runs[0]!)).toEqual(["POST /runs/<run>/sheets", "POST /runs/<run>/inspect"]);
    const dir = path.join(home, "runs", runs[0]!);
    expect(await readdir(path.join(dir, "raw"))).toEqual(["upload.csv"]);
    for (const record of ["run.json", "inputs.json"]) expect(await readFile(path.join(dir, record), "utf8")).not.toContain("Ravi");
    expect(res.body).not.toContain(CELL);
  });

  it("S6: a run whose Inspect did not start opens with the engine's reason, in fixed words", async () => {
    engine.setSheets({ status: 500 });
    try {
      const res = await postAction(server.url, "/upload", uploadId, [uploadForm(csv())]);
      const runs = await runsIn(home);
      const runId = runs.find((r) => res.redirect?.includes(r))!;
      expect(res.redirect).toContain(`/runs/${runId}?problem=HTTP_INTERNAL_ERROR`);
      const text = visibleText((await server.get(`/runs/${runId}?problem=HTTP_INTERNAL_ERROR`)).html);
      expect(text).toContain("Inspect has not started");
      expect(text).toContain(describeCode("HTTP_INTERNAL_ERROR").what);
      // Engine review: a 500 from /sheets leaves the run untouched, so Start Inspect lists again.
      expect(text).toContain("The engine has not listed its sheets or started Inspect. Start Inspect tries both again.");
      expect(text).toContain("Start Inspect");
      // A token that is not a code shows nothing.
      const odd = visibleText((await server.get(`/runs/${runId}?problem=%3Cb%3E`)).html);
      expect(odd).not.toContain(describeCode("HTTP_INTERNAL_ERROR").what);
    } finally {
      engine.setSheets({ sheets: [] });
    }
  });

  it("stores nothing when the engine is down, and says how to start it", async () => {
    const down = await startNextServer({ PREPGATE_HOME: home, PREPGATE_ENGINE_URL: `http://127.0.0.1:${await freePort()}` });
    try {
      const res = await postAction(down.url, "/upload", uploadId, [uploadForm(csv())]);
      expect(res.redirect).toBeNull();
      expect(res.body).toContain("The engine is not running, so nothing was stored. Start it, then upload again.");
      expect(await runsIn(home)).toEqual([]);
    } finally {
      await down.stop();
    }
  });

  it("refuses a file one byte over 50 MB on the server, before anything is written", async () => {
    const big = new File([new Uint8Array(MAX_UPLOAD_BYTES + 1)], "big.csv");
    const res = await postAction(server.url, "/upload", uploadId, [uploadForm(big)]);
    expect(res.body).toContain("This file is 50.1 MB. The limit is 50 MB. Nothing was stored.");
    expect(await runsIn(home)).toEqual([]);
    expect(engine.requests).toEqual([]);
  });

  it("refuses a request larger than any upload before any route sees it (proxy, T3)", async () => {
    const port = Number(new URL(server.url).port);
    const body = "x".repeat(MAX_REQUEST_BYTES + 1024 * 1024);
    const res = await rawRequest(port, "POST", "/upload", { host: `127.0.0.1:${port}`, "content-length": String(body.length), "next-action": uploadId }, body);
    expect(res.status).toBe(413);
    expect(res.body).toBe("Refused. This upload is over the 50 MB limit. Nothing was stored.\n");
    expect(await runsIn(home)).toEqual([]);
  });

  it("stops a workbook with three sheets on the run page, then inspects the sheet picked (AC 2)", async () => {
    engine.setSheets({ sheets: ["Summary", "Loans", "Notes"], hidden: [3] });
    const xlsx = new File(["PK\u0003\u0004 synthetic"], "book.xlsx");
    await postAction(server.url, "/upload", uploadId, [uploadForm(xlsx)]);
    const [runId] = await runsIn(home);
    expect(engine.requests.some((r) => r.path.endsWith("/inspect"))).toBe(false);

    const page = visibleText((await server.get(`/runs/${runId}`)).html);
    expect(page).toContain("This workbook has 3 sheets");
    expect(page).toContain("Loans");
    expect(page).toContain("Inspect this sheet");
    // Engine review: a hidden sheet is marked, and still offered.
    expect(page).toContain("Notes (hidden in Excel)");
    expect(page.match(/hidden in Excel/g)).toHaveLength(1);

    const res = await postAction(server.url, `/runs/${runId}`, actionId("startInspect"), [runId, 2]);
    expect(res.redirect).toContain(`/runs/${runId}`);
    const inputs = JSON.parse(await readFile(path.join(home, "runs", runId!, "inputs.json"), "utf8")) as Record<string, unknown>;
    expect(inputs.sheet_index).toBe(2);
    expect(runCalls(engine, runId!)).toEqual(["POST /runs/<run>/sheets", "POST /runs/<run>/inspect"]);
  });

  it("fix round 2: a sheet chosen whose Inspect call failed comes back preselected, the only one offered", async () => {
    engine.setSheets({ sheets: ["Summary", "Loans", "Notes"] });
    engine.setInspect({ status: 500, code: "HTTP_INTERNAL_ERROR" });
    const xlsx = new File(["PK\u0003\u0004 synthetic"], "book.xlsx");
    await postAction(server.url, "/upload", uploadId, [uploadForm(xlsx)]);
    const [runId] = await runsIn(home);
    await postAction(server.url, `/runs/${runId}`, actionId("startInspect"), [runId, 2]);
    const inputs = JSON.parse(await readFile(path.join(home, "runs", runId!, "inputs.json"), "utf8")) as Record<string, unknown>;
    expect(inputs.sheet_index).toBe(2);

    const { html } = await server.get(`/runs/${runId}`);
    expect(visibleText(html)).toContain("Sheet 2 is the sheet chosen for this run.");
    expect(html.match(/type="radio"/g)).toHaveLength(3);
    expect(html.match(/type="radio"[^>]*disabled=""/g)).toHaveLength(2);
    expect(html).toMatch(/type="radio"[^>]*checked=""[^>]*value="2"|type="radio"[^>]*value="2"[^>]*checked=""/);
  });

  it("shows a refused workbook in the engine's code, mapped to fixed words, with the file deleted (scenario 9)", async () => {
    engine.setSheets({ refuse: "WORKBOOK_ENCRYPTED" });
    await postAction(server.url, "/upload", uploadId, [uploadForm(new File(["PK"], "locked.xlsx"))]);
    const [runId] = await runsIn(home);
    const { html } = await server.get(`/runs/${runId}`);
    const text = visibleText(html);
    expect(text).toContain("Inspect failed");
    expect(text).toContain("This workbook is password-protected.");
    expect(text).toContain("The uploaded file was deleted, and the engine checked it is gone.");
    expect(text).toContain("Remove the password, save the workbook, and start a new run with it.");
    expect(text).not.toContain("which the web never shows");
    expectSafe(html, home, engine.url);
  });
});

const RUNNING = "a1b2c3d4e5f60718293a4b5c6d7e8f90";
const DONE = "b2c3d4e5f60718293a4b5c6d7e8f90a1";
const EXPIRED = "c3d4e5f60718293a4b5c6d7e8f90a1b2";
const STORED = "d4e5f60718293a4b5c6d7e8f90a1b2c3";
const NEVER = "e5f60718293a4b5c6d7e8f90a1b2c3d4";
const EXPIRED_DELETING = "f60718293a4b5c6d7e8f90a1b2c3d4e5";
const EXPIRED_UNCONFIRMED = "0718293a4b5c6d7e8f90a1b2c3d4e5f6";

const job = (state: string, extra: Record<string, unknown> = {}) => ({
  schema: 1,
  job: "inspect",
  state,
  error_code: null,
  started_at: "2026-12-11T04:00:00+00:00",
  finished_at: state === "running" ? null : "2026-12-11T04:01:00+00:00",
  step: null,
  rows: null,
  pid: null,
  ...extra,
});

describe("run, profile and checks pages (D46, scenarios 7 to 10, AC 4, AC 5)", () => {
  let engine: FakeEngine;
  let home: string;
  let server: NextServer;

  beforeAll(async () => {
    home = await makeHome();
    engine = await startFakeEngine("0.1.0", 5_000, { home });
    await writeRun(home, RUNNING, runRecord(RUNNING, { dataset_name: "Running synthetic book" }), {
      raw: true,
      job: job("running", { step: "detect_pii", rows: 100000, pid: 4242 }),
    });
    const done = await writeRun(home, DONE, runRecord(DONE, { dataset_name: "Inspected synthetic book" }), { raw: true, job: job("done") });
    await writeBundle(done);
    // Slice 3b-2 (D58): the profile shows percentiles for a column the review shows as cleared.
    engine.setReview(DONE, { body: reviewBody() });
    const expired = await writeRun(home, EXPIRED, runRecord(EXPIRED, { dataset_name: "Expired synthetic book" }), { job: job("done") });
    await writeBundle(expired);
    await writeFile(path.join(expired, "expired.json"), JSON.stringify({ schema: 1, expired_at: "2026-12-11T06:01:00+00:00", idle_limit_minutes: 120, raw_deleted: true }));
    // The record the engine writes when its idle sweep deletes a file and there is no intact lineage.
    await writeFile(
      path.join(expired, "raw_deletion.json"),
      JSON.stringify({ schema: 1, job: "inspect", when: "idle_limit", deleted_at: "2026-12-11T06:01:00+00:00", sha256: "0".repeat(64), size_bytes: 10, verified_absent: true, reason: null }),
    );
    // Fix round 3: raw_deleted null (deletion in progress) and false (an attempt failed) keep raw/.
    for (const [id, rawDeleted] of [[EXPIRED_DELETING, null], [EXPIRED_UNCONFIRMED, false]] as const) {
      const dir = await writeRun(home, id, runRecord(id, { dataset_name: "Expired synthetic book" }), { raw: true, job: job("done") });
      await writeBundle(dir);
      await writeFile(path.join(dir, "expired.json"), JSON.stringify({ schema: 1, expired_at: "2026-12-11T06:01:00+00:00", idle_limit_minutes: 120, raw_deleted: rawDeleted }));
    }
    await writeRun(home, STORED, runRecord(STORED, { dataset_name: "Stored synthetic book" }), { raw: true });
    server = await startNextServer({ PREPGATE_HOME: home, PREPGATE_ENGINE_URL: engine.url });
  });

  afterAll(async () => {
    await server?.stop();
    await engine?.close();
    await rm(home, { recursive: true, force: true });
  });

  it("shows a running Inspect: the engine step and rows on the stepper, the still-working line kept in place, Cancel", async () => {
    const { html } = await server.get(`/runs/${RUNNING}`);
    const text = visibleText(html);
    expect(text).toContain("Inspect is running");
    expect(text).toContain("Finding PII, 1,00,000 data rows");
    expect(html).toContain('data-testid="still-working"');
    expect(text).toContain("Cancel Inspect");
    expect(html).toContain('aria-haspopup="dialog"');
    expectSafe(html, home, engine.url);
  });

  it("cancels through the engine, by the confirm dialog's action", async () => {
    const res = await postAction(server.url, `/runs/${RUNNING}`, actionId("cancelJob"), [RUNNING]);
    expect(res.redirect).toContain(`/runs/${RUNNING}`);
    expect(engine.requests.filter((r) => r.path.startsWith("/runs/"))).toEqual([
      expect.objectContaining({ method: "POST", path: `/runs/${RUNNING}/cancel`, bodyBytes: 0, origin: undefined }),
    ]);
  });

  it("shows the short summary after Inspect, with links to Profile and Checks (D46)", async () => {
    const { html } = await server.get(`/runs/${DONE}`);
    const text = visibleText(html);
    expect(text).toContain("Inspect is done");
    expect(text).toMatch(/Columns profiled\s+5/);
    expect(text).toMatch(/Columns tagged PII\s+1/);
    expect(text).toMatch(/Checks with findings\s+3/);
    expect(html).toContain(`href="/runs/${DONE}/profile"`);
    expect(html).toContain(`href="/runs/${DONE}/checks"`);
    expectSafe(html, home, engine.url);
  });

  it("shows an expired run with the contract's words and offers no Apply (scenario 8)", async () => {
    const { html } = await server.get(`/runs/${EXPIRED}`);
    const text = visibleText(html);
    expect(text).toContain("Expired, raw file deleted");
    expect(text).toContain("Apply is not offered.");
    expect(text).not.toMatch(/Ready for review/);
    const list = visibleText((await server.get("/")).html);
    expect(list).toContain("Mask: expired");
  });

  it.each([
    ["null", () => EXPIRED_DELETING, "Expired, raw file still in the run folder"],
    ["true", () => EXPIRED, "Expired, raw file deleted"],
    ["false", () => EXPIRED_UNCONFIRMED, "Expired, raw file still in the run folder"],
  ])("fix round 3: raw_deleted %s shows its own line, Mask: expired, and no Apply", async (_value, id, line) => {
    const { html } = await server.get(`/runs/${id()}`);
    const text = visibleText(html);
    expect(text).toContain(line);
    for (const other of ["Expired, raw file still in the run folder", "Expired, raw file deleted", "Expired, raw file could not be confirmed deleted"]) {
      if (other !== line) expect(text).not.toContain(other);
    }
    expect(text).toContain("Apply is not offered.");
    expect(text).not.toMatch(/Ready for review/);
    expect(html).toMatch(/Mask[\s\S]{0,400}Expired/);
  });

  it("offers Start Inspect for a stored file whose Inspect never started", async () => {
    const text = visibleText((await server.get(`/runs/${STORED}`)).html);
    expect(text).toContain("Inspect has not started");
    expect(text).toContain("Start Inspect");
  });

  it("shows the profile: one row per column, PII tags, percentiles for cleared columns only, no value (AC 4, D21, D26)", async () => {
    const { status, html } = await server.get(`/runs/${DONE}/profile`);
    expect(status).toBe(200);
    const text = visibleText(html);
    expect(html.match(/data-testid="profile-row"/g)).toHaveLength(5);
    expect(html.match(/data-testid="pii-tag"/g)).toHaveLength(2);
    expect(text).toContain("Header not shown");
    expect(text).toContain("15,00,000");
    expect(text).toContain("Dec 2023");
    expect(text).toContain("Withheld: few distinct values");
    expect(text).toContain("AAAAA9999A");
    expect(html).toContain("sticky top-0");
    // D54 (fix round 2): the column names from the file render in mono.
    for (const name of ["PAN", "Disbursed Amt", "Sanction Date", "Date of Birth"]) expectMonoEverywhere(html, name);
    // N1: the count as well as the share. N5: the Column cell sticks on the left.
    expect(text).toContain("40 rows missing, 1.9%");
    expect(html.match(/data-testid="profile-column-cell"/g)).toHaveLength(5);
    expect(html).toMatch(/class="sticky left-0[^"]*" data-testid="profile-column-cell"/);
    expectSafe(html, home, engine.url);
  });

  it("shows every check result with id, name, column, count, pass share and status (AC 5), and the rows left out (D29)", async () => {
    const { status, html } = await server.get(`/runs/${DONE}/checks`);
    expect(status).toBe(200);
    const text = visibleText(html);
    expect(html.match(/data-testid="check-row"/g)).toHaveLength(FINDINGS.findings.length);
    expect(text).toContain("EXD-001");
    expect(text).toContain("Excel scientific notation");
    expect(text).toContain("30 of 2,001 cells");
    expect(text).toContain("98.5%");
    expect(text).toContain("1 total row was left out of row counts: row 2,002.");
    expect(text).toContain("What it counts: Columns whose header cell is empty after trimming.");
    // D49: why it matters comes first, then what it counts.
    const why = "Why it matters: A column with no header cannot be mapped to a role";
    expect(text).toContain(why);
    expect(text.indexOf(why)).toBeLessThan(text.indexOf("What it counts: Columns whose header cell is empty"));
    expect(text).toContain("This check is not built yet.");
    // D54 (fix round 2): the column names from the file render in mono.
    for (const name of ["PAN", "Disbursed Amt"]) expectMonoEverywhere(html, name);
    // D52: EXD-001 found 30 at 98.5% pass, so Minor with its count; STR-001 at 80% is a Warning.
    expect(text).toContain("Minor (30)");
    for (const word of ["Warning", "Passed", "Not run", "Could not check"]) expect(text).toContain(word);
    expectSafe(html, home, engine.url);
  });

  it("answers 404 for the profile and checks of a run that does not exist", async () => {
    for (const p of [`/runs/${NEVER}/profile`, `/runs/${NEVER}/checks`, "/runs/not-a-run/profile", "/runs/not-a-run/checks"]) {
      expect((await server.get(p)).status, p).toBe(404);
    }
  });

  it("says the profile and checks are not ready before Inspect has written them", async () => {
    expect(visibleText((await server.get(`/runs/${STORED}/profile`)).html)).toContain("The profile is not ready");
    expect(visibleText((await server.get(`/runs/${STORED}/checks`)).html)).toContain("The checks are not ready");
  });
});
