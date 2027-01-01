import { rm, writeFile } from "node:fs/promises";
import path from "node:path";
import { afterAll, beforeAll, beforeEach, describe, expect, it } from "vitest";
import { draftBody, draftFromReview, parseReview, withRole, withText } from "@/lib/review-view";
import { actionId, postAction } from "../helpers/actions";
import { bannedWordsIn } from "../helpers/banned";
import { SENTINELS, writeBundle } from "../helpers/bundle";
import { startFakeEngine, type FakeEngine } from "../helpers/fake-engine";
import { makeHome, runRecord, writeRun } from "../helpers/fixtures";
import { serverMarkersIn } from "../helpers/markers";
import { startNextServer, visibleText, type NextServer } from "../helpers/next-server";
import { REVIEW_COLUMNS_JSON, reviewBody, reviewColumn, TYPED_CANARY } from "../helpers/review";

// Slice 3b-2 on the built app: the review page (criteria 1 to 12), the profile gated by the review
// (criterion 13), the outcome tag after Apply (criterion 14) and the safety canaries (criterion 15),
// against the fake engine answering as the 3b contract says.

const READY = "c3d4e5f60718293a4b5c6d7e8f90a1b2";
const SAVES = "d4e5f60718293a4b5c6d7e8f90a1b2c3";
const LOCKS = "e5f60718293a4b5c6d7e8f90a1b2c3d4";
const APPLY = "f60718293a4b5c6d7e8f90a1b2c3d4e5";
const BLOCKED = "0718293a4b5c6d7e8f90a1b2c3d4e5f6";
const PROFILED = "18293a4b5c6d7e8f90a1b2c3d4e5f607";
const APPLIED_OFF = "293a4b5c6d7e8f90a1b2c3d4e5f60718";
const APPLIED_ON = "3a4b5c6d7e8f90a1b2c3d4e5f6071829";
const LARGE = "4b5c6d7e8f90a1b2c3d4e5f60718293a";
const UNKNOWN = "5c6d7e8f90a1b2c3d4e5f60718293a4b";
const CANARIED = "6d7e8f90a1b2c3d4e5f60718293a4b5c";
const APPLYING = "7e8f90a1b2c3d4e5f60718293a4b5c6d";

const job = (kind: "inspect" | "apply", state: "running" | "done") => ({
  schema: 1,
  job: kind,
  state,
  error_code: null,
  started_at: "2026-12-11T09:00:00+00:00",
  finished_at: state === "done" ? "2026-12-11T09:01:00+00:00" : null,
  step: state === "running" ? "standardise" : null,
  rows: 2001,
  pid: null,
});

function expectSafe(html: string, home: string, engineUrl: string) {
  expect(bannedWordsIn(html)).toEqual([]);
  expect(serverMarkersIn(html, [home, engineUrl])).toEqual([]);
  for (const sentinel of [...SENTINELS, TYPED_CANARY]) expect(html).not.toContain(sentinel);
  expect(html).not.toContain("\u2014");
}

/** D54: every text node that is exactly `name` sits in a mono element, and there is at least one. */
function expectMonoEverywhere(page: string, name: string) {
  const html = page.replace(/<span[^>]*data-testid="pii-tag"[^>]*>[^<]*<\/span>/g, "").replace(/<option[^>]*>[^<]*<\/option>/g, "");
  const escaped = name.replace(/[.*+?^${}()|[\]\\]/g, "\\$&");
  const all = html.match(new RegExp(`>${escaped}<`, "g")) ?? [];
  const mono = html.match(new RegExp(`<[a-z]+ (?:[a-z-]+="[^"]*" )*class="[^"]*\\bfont-mono\\b[^"]*"[^>]*>${escaped}<`, "g")) ?? [];
  expect(all.length, name).toBeGreaterThan(0);
  expect(mono.length, name).toBe(all.length);
}

/** The HTML of one column's row on the review page. */
function rowHtml(html: string, position: number): string {
  const start = html.indexOf(`data-testid="review-row-${position}"`);
  expect(start, `row ${position}`).toBeGreaterThan(-1);
  const end = html.indexOf("</li>", start);
  return html.slice(start, end);
}

const outsideDialogs = (html: string) => html.replace(/<dialog[\s\S]*?<\/dialog>/g, "");
const runCalls = (engine: FakeEngine, runId: string) =>
  engine.requests.filter((r) => r.path.startsWith("/runs/")).map((r) => `${r.method} ${r.path.replace(runId, "<run>")}`);
const draftWith = (edit: (d: ReturnType<typeof draftFromReview>) => ReturnType<typeof draftFromReview>) => draftBody(edit(draftFromReview(parseReview(reviewBody())!)));

describe("the review page (slice 3b-2)", () => {
  let engine: FakeEngine;
  let home: string;
  let server: NextServer;
  let saveId: string;
  let applyId: string;

  beforeAll(async () => {
    home = await makeHome();
    engine = await startFakeEngine("0.1.0", 5_000, { home });
    for (const id of [READY, SAVES, LOCKS, APPLY, BLOCKED, LARGE, CANARIED]) {
      const dir = await writeRun(home, id, runRecord(id, { dataset_name: "Reviewed synthetic book" }), { raw: true, job: job("inspect", "done") });
      await writeBundle(dir);
      await writeFile(path.join(dir, "bundle", "columns.json"), JSON.stringify(REVIEW_COLUMNS_JSON));
    }
    const profiled = await writeRun(home, PROFILED, runRecord(PROFILED, { dataset_name: "Profiled synthetic book" }), { raw: true, job: job("inspect", "done") });
    await writeBundle(profiled);
    for (const [id, isProtected] of [[APPLIED_OFF, false], [APPLIED_ON, true]] as const) {
      const dir = await writeRun(home, id, runRecord(id, { dataset_name: "Applied synthetic book" }), { job: job("apply", "done") });
      await writeBundle(dir);
      // What Apply wrote: the outcome column's protected flag reset, or set by a header keyword.
      const columns = structuredClone(REVIEW_COLUMNS_JSON) as Record<string, Record<string, unknown>>;
      columns.converted_flag!.protected = isProtected;
      await writeFile(path.join(dir, "bundle", "columns.json"), JSON.stringify(columns));
      for (const file of ["dataset.parquet", "masked.csv", "scores.json", "evidence_pack.pdf"]) await writeFile(path.join(dir, "bundle", file), "");
    }
    // Item 19: Apply still running. Its columns.json is Inspect's, which says nothing of the review.
    const applying = await writeRun(home, APPLYING, runRecord(APPLYING, { dataset_name: "Applying synthetic book" }), { job: job("apply", "running") });
    await writeBundle(applying);
    await writeFile(path.join(applying, "bundle", "columns.json"), JSON.stringify(REVIEW_COLUMNS_JSON));
    server = await startNextServer({ PREPGATE_HOME: home, PREPGATE_ENGINE_URL: engine.url });
    saveId = actionId("saveReviewDraft");
    applyId = actionId("applyReview");
  });

  afterAll(async () => {
    // Criterion 15: typed text never reaches a log line of the web app.
    expect(server?.output() ?? "").not.toContain(TYPED_CANARY);
    await server?.stop();
    await engine?.close();
    await rm(home, { recursive: true, force: true });
  });

  beforeEach(() => {
    engine.requests.length = 0;
    engine.setSave({ kind: "merge" });
    engine.setApply("start");
    for (const id of [READY, SAVES, LOCKS, APPLY]) engine.setReview(id, { body: reviewBody() });
  });

  it("criterion 1 (D43): the run page links to the review while Mask reads Ready for review", async () => {
    const { html } = await server.get(`/runs/${READY}`);
    expect(visibleText(html)).toContain("Ready for review");
    expect(html).toContain(`href="/runs/${READY}/review"`);
    const applied = await server.get(`/runs/${APPLIED_OFF}`);
    expect(applied.html).not.toContain(`href="/runs/${APPLIED_OFF}/review"`);
  });

  it("criteria 1 to 3 and 5: reads GET /review, joins names by position in mono, two groups, roles from the dictionary", async () => {
    const { status, html } = await server.get(`/runs/${READY}/review`);
    expect(status).toBe(200);
    expect(runCalls(engine, READY)).toEqual(["GET /runs/<run>/review"]);
    const text = visibleText(html);
    expect(text.indexOf("Needs a decision")).toBeGreaterThan(-1);
    expect(text.indexOf("Needs a decision")).toBeLessThan(text.indexOf("Every other column"));
    for (const name of ["column_001", "PAN", "Disbursed Amt", "collector_remarks", "converted_flag"]) expectMonoEverywhere(html, name);
    // Roles from config/dictionary/loan_tape.yaml, read on the server. The outcome role is not offered.
    for (const label of ["Loan id", "Days past due", "Sanctioned amount"]) expect(text).toContain(label);
    expect(html).not.toMatch(/<option[^>]*value="outcome"/);
    expect(rowHtml(html, 7)).not.toContain('data-field="role"');
    expect(visibleText(rowHtml(html, 7))).toContain("Outcome");
    // D63: consequence lines, no verdict.
    expect(text).toContain("The residual scan also redacts 312 cells.");
    expect(text).toContain("Confirm high-confidence roles (2)");
    // One primary button on the screen: Apply.
    expect(outsideDialogs(html).match(/bg-accent text-white/g)).toHaveLength(1);
    expect(text).toContain("The raw file is deleted at the end.");
    expectSafe(html, home, engine.url);
  });

  it("criterion 1: an unknown run's review page is a 404, and asks the engine nothing", async () => {
    expect((await server.get(`/runs/${UNKNOWN}/review`)).status).toBe(404);
    expect((await server.get("/runs/not-a-run/review")).status).toBe(404);
    expect(runCalls(engine, UNKNOWN)).toEqual([]);
  });

  it("criterion 1: a review larger than 256 KiB is read whole (the 4 MiB cap of this route)", async () => {
    const columns = Array.from({ length: 1000 }, (_, i) => reviewColumn(i + 1, { description: `Synthetic note ${"z".repeat(300)}` }));
    const body = reviewBody({ outcome_position: null, summary: { columns: 1000, masked: 0, kept_with_reason: 0, dropped: 0, roles_confirmed: 0 } }, columns);
    expect(Buffer.byteLength(JSON.stringify(body))).toBeGreaterThan(256 * 1024);
    engine.setReview(LARGE, { body });
    const { status, html } = await server.get(`/runs/${LARGE}/review`);
    expect(status).toBe(200);
    expect(html).toContain('data-testid="review-row-1000"');
    expect(html).not.toContain('data-testid="review-unread"');
  });

  it("criteria 8 and 15: a save sends the whole draft with PUT; typed text goes in the body only", async () => {
    const draft = draftWith((d) => withText(withRole(d, 4, "sanction_date"), 3, "description", TYPED_CANARY));
    const res = await postAction(server.url, `/runs/${SAVES}/review`, saveId, [SAVES, draft]);
    expect(res.status).toBe(200);
    expect(res.body).toContain('"kind":"saved"');
    const puts = engine.requests.filter((r) => r.method === "PUT");
    expect(puts).toHaveLength(1);
    expect(puts[0]!.path).toBe(`/runs/${SAVES}/review`);
    expect(JSON.parse(puts[0]!.body)).toEqual(draft);
    for (const r of engine.requests) expect(r.path).not.toContain(TYPED_CANARY);
    expect(res.redirect ?? "").not.toContain(TYPED_CANARY);
  });

  it("criterion 9: a refused save answers each problem by position, field and code, never with the typed text", async () => {
    engine.setSave({ kind: "refuse", problems: [{ position: 3, field: "description", code: "DESCRIPTION_HAS_PII" }] });
    const draft = draftWith((d) => withText(d, 3, "description", TYPED_CANARY));
    const res = await postAction(server.url, `/runs/${SAVES}/review`, saveId, [SAVES, draft]);
    expect(res.body).toContain('"kind":"refused"');
    expect(res.body).toContain("DESCRIPTION_HAS_PII");
    expect(res.body).not.toContain(TYPED_CANARY);
  });

  it("criterion 8: a draft off the contract's shape is refused before the engine is asked", async () => {
    const res = await postAction(server.url, `/runs/${SAVES}/review`, saveId, [SAVES, { schema: 1, columns: [{ position: 1, name: "PAN" }] }]);
    expect(res.body).toContain('"kind":"failed"');
    expect(engine.requests.filter((r) => r.method === "PUT")).toEqual([]);
  });

  it("criterion 11: a save answered 409 answers with the review read again; the page is read-only", async () => {
    engine.setSave({ kind: "conflict", because: "applied" });
    const res = await postAction(server.url, `/runs/${LOCKS}/review`, saveId, [LOCKS, draftWith((d) => withRole(d, 4, "sanction_date"))]);
    expect(res.body).toContain('"kind":"read_only"');
    expect(runCalls(engine, LOCKS)).toEqual(["PUT /runs/<run>/review", "GET /runs/<run>/review"]);
    const { html } = await server.get(`/runs/${LOCKS}/review`);
    const text = visibleText(html);
    expect(text).toContain("Apply has started. The review can no longer change.");
    expect(text).not.toMatch(/finished/i);
    expect(html).not.toContain('aria-haspopup="dialog"');
    expect(text).not.toContain("Confirm high-confidence roles");
    const controls = html.match(/<(select|input)\b[^>]*>/g) ?? [];
    expect(controls.length).toBeGreaterThan(0);
    for (const c of controls) expect(c).toMatch(/\sdisabled=""/);
  });

  it("criterion 11: an expired run's review says so in the run page's words", async () => {
    engine.setReview(READY, { body: reviewBody({ editable: false, not_editable_because: "expired" }) });
    const text = visibleText((await server.get(`/runs/${READY}/review`)).html);
    expect(text).toContain("This run has expired. Apply is not offered. To mask this file, start a new run with it.");
  });

  it("criterion 12: Apply starts through POST /apply and lands on the run page with Apply running", async () => {
    const res = await postAction(server.url, `/runs/${APPLY}/review`, applyId, [APPLY]);
    expect(res.redirect).toContain(`/runs/${APPLY}`);
    expect(res.redirect).not.toContain("/review");
    expect(runCalls(engine, APPLY)).toEqual(["POST /runs/<run>/apply"]);
    const text = visibleText((await server.get(`/runs/${APPLY}`)).html);
    expect(text).toContain("Apply is running");
  });

  it("criterion 12: while something blocks, the blocks are listed at the top, linked to their rows; 409 REVIEW_INCOMPLETE reads the review again", async () => {
    engine.setReview(BLOCKED, { body: reviewBody({ blocking: [{ position: 2, code: "KEEP_NEEDS_REASON", field: "keep_reason" }] }) });
    const { html } = await server.get(`/runs/${BLOCKED}/review`);
    const text = visibleText(html);
    // Item 8: the opener stays enabled; pressing it shows what blocks instead of the dialog.
    expect(html).toMatch(/<button[^>]*aria-haspopup="dialog"(?![^>]*disabled)[^>]*>/);
    expect(text).toContain("Apply starts once each item listed at the top is fixed.");
    expect(text).toContain("Keep needs a reason.");
    expect(html).toContain('href="#col-2"');
    expect(html).toContain('id="col-2"');
    engine.requests.length = 0;
    const res = await postAction(server.url, `/runs/${BLOCKED}/review`, applyId, [BLOCKED]);
    expect(res.redirect).toBeNull();
    expect(res.body).toContain('"kind":"incomplete"');
    expect(runCalls(engine, BLOCKED)).toEqual(["POST /runs/<run>/apply", "GET /runs/<run>/review"]);
  });

  it("criterion 13 (D58): the profile shows percentiles only for a column the review shows as cleared", async () => {
    engine.setReview(PROFILED, { body: reviewBody({}, [reviewColumn(3, { cleared: false }), reviewColumn(4, { cleared: true })]) });
    const text = visibleText((await server.get(`/runs/${PROFILED}/profile`)).html);
    expect(text).not.toContain("15,00,000");
    expect(text).toContain("Dec 2023");
    expect(text).not.toContain("The review could not be read");
  });

  it("criterion 13: fails closed: no review, no percentiles, said in one line", async () => {
    engine.setReview(PROFILED, { status: 500, code: "HTTP_INTERNAL_ERROR" });
    const { html } = await server.get(`/runs/${PROFILED}/profile`);
    const text = visibleText(html);
    expect(text).not.toContain("15,00,000");
    expect(text).not.toContain("Dec 2023");
    expect(text.match(/The review could not be read, so no column shows percentiles\./g)).toHaveLength(1);
  });

  it("criterion 14: after Apply, the outcome column's protected tag is the one Apply wrote", async () => {
    const stale = reviewBody({ editable: false, not_editable_because: "applied" }, [
      reviewColumn(1),
      reviewColumn(7, { role: "outcome", group: "decision", why: ["protected"] }),
    ]);
    engine.setReview(APPLIED_OFF, { body: stale });
    engine.setReview(APPLIED_ON, { body: stale });
    expect(rowHtml((await server.get(`/runs/${APPLIED_OFF}/review`)).html, 7)).not.toContain('data-why="protected"');
    expect(rowHtml((await server.get(`/runs/${APPLIED_ON}/review`)).html, 7)).toContain('data-why="protected"');
  });

  it("item 19: while Apply runs, the outcome column shows the GET's protected tag (a header keyword set it)", async () => {
    engine.setReview(APPLYING, { body: reviewBody({ editable: false, not_editable_because: "job_running" }, [reviewColumn(1), reviewColumn(7, { role: "outcome", group: "decision", why: ["protected"] })]) });
    expect(rowHtml((await server.get(`/runs/${APPLYING}/review`)).html, 7)).toContain('data-why="protected"');
  });

  describe("item 14: the profile fails closed on the built app", () => {
    it.each([
      ["the connection dropped (engine down)", { hangUp: true as const }],
      ["a 200 that is not JSON", { raw: "<html>not a review</html>" }],
      ["a 200 that is not a review", { raw: JSON.stringify({ schema: 1 }) }],
      ["a 409", { status: 409, code: "HTTP_CONFLICT" }],
    ])("%s: no percentiles, said in one line", async (_label, behaviour) => {
      engine.setReview(PROFILED, behaviour);
      const text = visibleText((await server.get(`/runs/${PROFILED}/profile`)).html);
      expect(text).not.toContain("15,00,000");
      expect(text).not.toContain("Dec 2023");
      expect(text.match(/The review could not be read, so no column shows percentiles\./g)).toHaveLength(1);
    });

    it("an answer later than the engine timeout: no percentiles, said in one line", { timeout: 30_000 }, async () => {
      engine.setReview(PROFILED, { delayMs: 11_000, body: reviewBody({}, [reviewColumn(3, { cleared: true }), reviewColumn(4, { cleared: true })]) });
      const text = visibleText((await server.get(`/runs/${PROFILED}/profile`)).html);
      expect(text).not.toContain("15,00,000");
      expect(text).not.toContain("Dec 2023");
      expect(text.match(/The review could not be read, so no column shows percentiles\./g)).toHaveLength(1);
    });

    it("control: the same profile shows percentiles once the review clears the columns", async () => {
      engine.setReview(PROFILED, { body: reviewBody({}, [reviewColumn(3, { cleared: true }), reviewColumn(4, { cleared: true })]) });
      const text = visibleText((await server.get(`/runs/${PROFILED}/profile`)).html);
      expect(text).toContain("15,00,000");
      expect(text).toContain("Dec 2023");
    });
  });

  describe("item 13: typed text the engine repeats back goes no further", () => {
    const canaryDraft = () => draftWith((d) => withText(withText(d, 3, "description", TYPED_CANARY), 1, "description", `${TYPED_CANARY}-two`));

    it("control: the fake engine does repeat the typed text in its refusals", async () => {
      engine.setSave({ kind: "refuse", problems: [{ position: 3, field: "description", code: "DESCRIPTION_HAS_PII" }] });
      const direct = await fetch(`${engine.url}/runs/${SAVES}/review`, { method: "PUT", body: JSON.stringify(canaryDraft()) });
      expect(await direct.text()).toContain(TYPED_CANARY);
    });

    it.each([
      ["a 422", { kind: "refuse" as const, problems: [{ position: 3, field: "description", code: "DESCRIPTION_HAS_PII" }] }, '"kind":"refused"'],
      ["a 409", { kind: "conflict" as const, because: "busy" as const }, '"kind":"read_only"'],
      ["a JSON 500", { kind: "fail" as const, json: true }, '"kind":"failed"'],
      ["a text 500", { kind: "fail" as const, json: false }, '"kind":"failed"'],
    ])("%s: the action's answer holds none of it", async (_label, behaviour, kind) => {
      engine.setSave(behaviour);
      const res = await postAction(server.url, `/runs/${SAVES}/review`, saveId, [SAVES, canaryDraft()]);
      expect(res.body).toContain(kind);
      expect(res.body).not.toContain(TYPED_CANARY);
      expect(server.output()).not.toContain(TYPED_CANARY);
    });

    it("positive path: once saved, the page holds the text only in that input's value and its client prop", async () => {
      engine.setReview(CANARIED, { body: reviewBody() });
      const draft = draftWith((d) => withText(d, 3, "description", TYPED_CANARY));
      const res = await postAction(server.url, `/runs/${CANARIED}/review`, saveId, [CANARIED, draft]);
      expect(res.body).toContain('"kind":"saved"');
      const { html } = await server.get(`/runs/${CANARIED}/review`);
      const scripts = html.match(/<script\b[^>]*>[\s\S]*?<\/script>/g) ?? [];
      const outsideScripts = html.replace(/<script\b[^>]*>[\s\S]*?<\/script>/g, "");
      expect(outsideScripts.split(TYPED_CANARY)).toHaveLength(2);
      expect(rowHtml(outsideScripts, 3)).toMatch(new RegExp(`<input[^>]*data-field="description"[^>]*value="${TYPED_CANARY}"|<input[^>]*value="${TYPED_CANARY}"[^>]*data-field="description"`));
      // The client prop: the review the page hands the screen, in the RSC payload.
      expect(scripts.filter((s) => s.includes(TYPED_CANARY)).length).toBeGreaterThan(0);
      expect(scripts.every((s) => !s.includes(TYPED_CANARY) || s.includes("self.__next_f"))).toBe(true);
    });
  });

  it("says when the review cannot be read, in fixed words", async () => {
    engine.setReview(READY, { status: 500, code: "HTTP_INTERNAL_ERROR" });
    const { status, html } = await server.get(`/runs/${READY}/review`);
    expect(status).toBe(200);
    expect(visibleText(html)).toContain("The review of this run could not be read.");
    expect(html).not.toContain("The engine's own sentence");
  });
});
