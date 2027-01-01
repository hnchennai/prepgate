import http from "node:http";
import type { AddressInfo } from "node:net";
import { rm } from "node:fs/promises";
import { afterAll, beforeAll, beforeEach, describe, expect, it } from "vitest";
import { draftBody, draftFromReview, parseReview, withRole, withText } from "@/lib/review-view";
import { answerCap, callEngine, MAX_ANSWER_BYTES, MAX_REVIEW_ANSWER_BYTES, postEngine } from "@/lib/server/engine";
import { checkDraft, readReview, saveReview, startApply } from "@/lib/server/review";
import { freePort, startFakeEngine, type FakeEngine } from "../helpers/fake-engine";
import { makeHome, runRecord, writeRun } from "../helpers/fixtures";
import { reviewBody, TYPED_CANARY } from "../helpers/review";

// Slice 3b-2: the server side of the review page. The engine is read through lib/server/engine.ts,
// with a 4 MiB read cap for the review route only (criterion 1), and every answer is mapped by its
// status and code, never by the engine's sentence. Typed text never reaches a URL or an error.

const RUN = "8a9b0c1d2e3f405162738495a6b7c8d9";
const DONE_INSPECT = { schema: 1, job: "inspect", state: "done", error_code: null, started_at: "2026-12-11T09:00:00+00:00", finished_at: "2026-12-11T09:01:00+00:00", step: null, rows: 2001 };

describe("the read cap is 4 MiB for the review route only (criterion 1)", () => {
  let server: http.Server;
  let base: string;
  let size = 0;
  beforeAll(async () => {
    server = http.createServer((req, res) => {
      req.resume();
      req.on("end", () => {
        // A JSON object of exactly `size` bytes.
        const filler = "x".repeat(Math.max(0, size - '{"pad":""}'.length));
        res.writeHead(200, { "content-type": "application/json" });
        res.end(`{"pad":"${filler}"}`);
      });
    });
    await new Promise<void>((resolve) => server.listen(0, "127.0.0.1", resolve));
    base = `http://127.0.0.1:${(server.address() as AddressInfo).port}`;
  });
  afterAll(() => new Promise<void>((resolve) => server.close(() => resolve())));
  const env = () => ({ PREPGATE_ENGINE_URL: base });

  it("states the two caps", () => {
    expect(MAX_ANSWER_BYTES).toBe(256 * 1024);
    expect(MAX_REVIEW_ANSWER_BYTES).toBe(4 * 1024 * 1024);
    expect(answerCap(`/runs/${RUN}/review`)).toBe(MAX_REVIEW_ANSWER_BYTES);
    for (const route of [`/runs/${RUN}/inspect`, `/runs/${RUN}/apply`, `/runs/${RUN}/sheets`, `/runs/${RUN}/cancel`, `/runs/${RUN}/reviewx`, `/runs/${RUN}/review/x`, `/runs/x/review`]) {
      expect(answerCap(route), route).toBe(MAX_ANSWER_BYTES);
    }
  });

  it("reads a 3 MiB review answer whole, and refuses one past 4 MiB", async () => {
    size = 3 * 1024 * 1024;
    const read = await callEngine("GET", `/runs/${RUN}/review`, env());
    expect(read).toMatchObject({ reached: true, status: 200 });
    expect(read.reached && read.body !== null).toBe(true);
    size = MAX_REVIEW_ANSWER_BYTES + 1;
    expect(await callEngine("GET", `/runs/${RUN}/review`, env())).toEqual({ reached: true, status: 200, body: null });
    expect(await callEngine("PUT", `/runs/${RUN}/review`, env(), { body: "{}" })).toEqual({ reached: true, status: 200, body: null });
  });

  it("keeps 256 KiB on every other route", async () => {
    size = MAX_ANSWER_BYTES;
    const atCap = await postEngine(`/runs/${RUN}/inspect`, env());
    expect(atCap.reached && atCap.body !== null).toBe(true);
    size = MAX_ANSWER_BYTES + 1;
    expect(await postEngine(`/runs/${RUN}/inspect`, env())).toEqual({ reached: true, status: 200, body: null });
    expect(await postEngine(`/runs/${RUN}/apply`, env())).toEqual({ reached: true, status: 200, body: null });
  });
});

describe("readReview, saveReview and startApply against the fake engine", () => {
  let engine: FakeEngine;
  let home: string;
  const env = () => ({ PREPGATE_ENGINE_URL: engine.url });
  const draft = () => draftBody(withRole(draftFromReview(parseReview(reviewBody())!), 1, "loan_id"));
  const runCalls = () => engine.requests.filter((r) => r.path.startsWith("/runs/"));

  beforeAll(async () => {
    home = await makeHome();
    engine = await startFakeEngine("0.1.0", 5_000, { home });
  });
  afterAll(async () => {
    await engine.close();
    await rm(home, { recursive: true, force: true });
  });
  beforeEach(async () => {
    await rm(home, { recursive: true, force: true });
    await writeRun(home, RUN, runRecord(RUN), { raw: true, job: DONE_INSPECT });
    engine.requests.length = 0;
    engine.setReview(RUN, { body: reviewBody() });
    engine.setSave({ kind: "merge" });
    engine.setApply("start");
  });

  it("reads the review", async () => {
    const read = await readReview(RUN, env());
    expect(read.kind).toBe("ok");
    expect(read.kind === "ok" && read.review.columns).toHaveLength(7);
    expect(runCalls().map((r) => `${r.method} ${r.path}`)).toEqual([`GET /runs/${RUN}/review`]);
  });

  it.each([
    ["no finished Inspect (409)", { status: 409, code: "HTTP_CONFLICT" }, "not_ready"],
    ["a review it cannot read (500)", { status: 500, code: "HTTP_INTERNAL_ERROR" }, "unreadable"],
  ] as const)("maps %s", async (_label, behaviour, kind) => {
    engine.setReview(RUN, behaviour);
    expect((await readReview(RUN, env())).kind).toBe(kind);
  });

  it("reads a body off the contract's shape as unreadable", async () => {
    engine.setReview(RUN, { body: { schema: 2 } });
    expect((await readReview(RUN, env())).kind).toBe("unreadable");
  });

  it("says the engine is down when nothing listens, and asks nothing for a bad run id", async () => {
    expect((await readReview(RUN, { PREPGATE_ENGINE_URL: `http://127.0.0.1:${await freePort()}` })).kind).toBe("engine_down");
    expect((await readReview("not-a-run", env())).kind).toBe("not_ready");
    expect(runCalls()).toEqual([]);
  });

  it("saves the whole draft with PUT and answers with the state just saved", async () => {
    const result = await saveReview(RUN, draft(), env());
    expect(result.kind).toBe("saved");
    expect(result.kind === "saved" && result.review.columns[0]!.role).toBe("loan_id");
    const [put] = runCalls();
    expect(put).toMatchObject({ method: "PUT", path: `/runs/${RUN}/review` });
    expect(JSON.parse(put!.body)).toEqual(draft());
  });

  it("sends typed text in the body only, never in the address", async () => {
    const body = draftBody(withText(draftFromReview(parseReview(reviewBody())!), 3, "description", TYPED_CANARY));
    await saveReview(RUN, body, env());
    const [put] = runCalls();
    expect(put!.path).not.toContain(TYPED_CANARY);
    expect(put!.body).toContain(TYPED_CANARY);
  });

  it("a refused save (422) gives each problem by position, field and code, and never the typed text", async () => {
    engine.setSave({
      kind: "refuse",
      problems: [
        { position: 3, field: "description", code: "DESCRIPTION_HAS_PII" },
        { position: null, field: null, code: "REVIEW_INVALID" },
        { position: 2, field: "<b>", code: "not a code" },
      ],
    });
    const body = draftBody(withText(draftFromReview(parseReview(reviewBody())!), 3, "description", TYPED_CANARY));
    const result = await saveReview(RUN, body, env());
    expect(result).toEqual({
      kind: "refused",
      problems: [
        { position: 3, field: "description", code: "DESCRIPTION_HAS_PII" },
        { position: null, field: null, code: "REVIEW_INVALID" },
        // A field or code that is not a plain token reads as a problem with the whole review.
        { position: 2, field: null, code: "REVIEW_INVALID" },
      ],
    });
    expect(JSON.stringify(result)).not.toContain(TYPED_CANARY);
  });

  it("a save answered 409 reads the review again, now read-only", async () => {
    engine.setSave({ kind: "conflict", because: "applied" });
    const result = await saveReview(RUN, draft(), env());
    expect(result.kind).toBe("read_only");
    expect(result.kind === "read_only" && result.review?.not_editable_because).toBe("applied");
    expect(runCalls().map((r) => r.method)).toEqual(["PUT", "GET"]);
  });

  it.each([
    ["not an object", "x"],
    ["another schema", { schema: 2, columns: [] }],
    ["a key it does not know", { schema: 1, columns: [], extra: 1 }],
    ["an entry with a key it does not know", { schema: 1, columns: [{ position: 1, role: null, pii_class: null, masking_action: null, keep_reason: null, description: null, pii_cleared: null, name: "x" }] }],
    ["a position that is not a whole number", { schema: 1, columns: [{ position: 1.5, role: null, pii_class: null, masking_action: null, keep_reason: null, description: null, pii_cleared: null }] }],
    ["a role that is not a token", { schema: 1, columns: [{ position: 1, role: "Loan Id", pii_class: null, masking_action: null, keep_reason: null, description: null, pii_cleared: null }] }],
    ["pii_cleared true", { schema: 1, columns: [{ position: 1, role: null, pii_class: null, masking_action: null, keep_reason: null, description: null, pii_cleared: true }] }],
    ["typed text far past any cap", { schema: 1, columns: [{ position: 1, role: null, pii_class: null, masking_action: null, keep_reason: null, description: "x".repeat(5000), pii_cleared: null }] }],
    ["more columns than any file has", { schema: 1, columns: Array.from({ length: 1001 }, (_, i) => ({ position: i + 1, role: "none", pii_class: null, masking_action: null, keep_reason: null, description: null, pii_cleared: null })) }],
    // Fix round 1, item 15: each text under its cap, the whole over the engine's 4 MiB body cap.
    ["a body over 4 MiB in UTF-8 bytes", { schema: 1, columns: Array.from({ length: 1000 }, (_, i) => ({ position: i + 1, role: null, pii_class: null, masking_action: "keep", keep_reason: "\u0b85".repeat(1000), description: "\u0b85".repeat(1000), pii_cleared: null })) }],
  ])("refuses a draft with %s before the engine is asked", async (_label, input) => {
    expect(checkDraft(input)).toBeNull();
    expect((await saveReview(RUN, input, env())).kind).toBe("invalid");
    expect(runCalls()).toEqual([]);
  });

  it("item 15: counts bytes, not characters: the same draft in ASCII fits", () => {
    const entry = (i: number, ch: string) => ({ position: i + 1, role: null, pii_class: null, masking_action: "keep", keep_reason: ch.repeat(1000), description: ch.repeat(1000), pii_cleared: null });
    const ascii = { schema: 1, columns: Array.from({ length: 1000 }, (_, i) => entry(i, "a")) };
    expect(new TextEncoder().encode(JSON.stringify(ascii)).length).toBeLessThan(4 * 1024 * 1024);
    expect(checkDraft(ascii)).not.toBeNull();
    const tamil = { schema: 1, columns: Array.from({ length: 1000 }, (_, i) => entry(i, "\u0b85")) };
    expect(JSON.stringify(tamil).length).toBeLessThan(4 * 1024 * 1024);
    expect(checkDraft(tamil)).toBeNull();
  });

  it("says the engine is down, and that a save with no answer has an unknown outcome", async () => {
    expect((await saveReview(RUN, draft(), { PREPGATE_ENGINE_URL: `http://127.0.0.1:${await freePort()}` })).kind).toBe("engine_down");
    engine.setSave({ kind: "merge", delayMs: 400 });
    expect((await saveReview(RUN, draft(), env(), { timeoutMs: 100 })).kind).toBe("no_answer");
  });

  it("starts Apply", async () => {
    expect((await startApply(RUN, env())).kind).toBe("started");
    expect(runCalls().map((r) => `${r.method} ${r.path}`)).toEqual([`POST /runs/${RUN}/apply`]);
  });

  it("a 409 REVIEW_INCOMPLETE reads the review again to show what blocks", async () => {
    engine.setReview(RUN, { body: reviewBody({ blocking: [{ position: 2, code: "KEEP_NEEDS_REASON", field: "keep_reason" }] }) });
    const result = await startApply(RUN, env());
    expect(result.kind).toBe("incomplete");
    expect(result.kind === "incomplete" && result.review?.blocking).toEqual([{ position: 2, code: "KEEP_NEEDS_REASON", field: "keep_reason" }]);
    expect(runCalls().map((r) => r.method)).toEqual(["POST", "GET"]);
  });

  it("any other refusal reads the review again too, and gives the code", async () => {
    engine.setApply({ status: 409, code: "HTTP_CONFLICT" });
    const result = await startApply(RUN, env());
    expect(result).toMatchObject({ kind: "refused", code: "HTTP_CONFLICT" });
    expect(runCalls().map((r) => r.method)).toEqual(["POST", "GET"]);
  });

  it("starts nothing for a bad run id, and says when the engine is down", async () => {
    expect((await startApply("not-a-run", env())).kind).toBe("refused");
    expect((await startApply(RUN, { PREPGATE_ENGINE_URL: `http://127.0.0.1:${await freePort()}` })).kind).toBe("engine_down");
    expect(runCalls()).toEqual([]);
  });
});
