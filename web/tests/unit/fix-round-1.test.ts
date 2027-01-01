import path from "node:path";
import { rm } from "node:fs/promises";
import { afterEach, describe, expect, it } from "vitest";
import { CHECK_STATUS_WORD, checkStatus, missingWords, orderFindings, statusWords } from "@/lib/bundle-words";
import { parseColumnsPii, parseFindings, parseProfile, type Finding } from "@/lib/inspect-view";
import { startProblem } from "@/lib/run-view";
import { parseCatalogue, readCatalogue } from "@/lib/server/catalogue";
import { postEngine } from "@/lib/server/engine";
import { checkRunForm, readRunForm } from "@/lib/upload-rules";
import { bannedWordsIn } from "../helpers/banned";
import { COLUMNS, FINDINGS, PROFILE } from "../helpers/bundle";
import { freePort, startFakeEngine, type FakeEngine } from "../helpers/fake-engine";
import { makeHome } from "../helpers/fixtures";
import { read, REPO, WEB } from "../helpers/source";

// Slice 2b-2 fix round 1: the logic behind D49, D51 to D53, S2, S3, S5, S6 and N1.

const base: Finding = {
  checkId: "VAL-001",
  name: "Type conformance",
  columns: ["Disbursed Amt"],
  count: 0,
  denominator: 10_000,
  passShare: 1,
  status: "ok",
  unit: "cell",
  severity: "warning",
  reason: null,
};
const at = (count: number, passShare: number | null, denominator: number | null = 10_000): Finding => ({ ...base, count, passShare, denominator });

describe("D52: Warning under 98% pass, Minor at 98% or more with rows found, Passed when none", () => {
  it("is Warning at 97.99%", () => {
    expect(checkStatus(at(201, 0.9799))).toBe("warning");
  });
  it("is Minor at 98.00%, with the count", () => {
    const f = at(200, 0.98);
    expect(checkStatus(f)).toBe("minor");
    expect(statusWords(f)).toBe("Minor (200)");
  });
  it("is Minor at 100% when the share rounds up but rows were found", () => {
    expect(checkStatus(at(1, 1, 2_000_000))).toBe("minor");
  });
  it("is Passed when nothing was found, at zero rows too", () => {
    expect(checkStatus(at(0, 1))).toBe("passed");
    expect(checkStatus(at(0, null, 0))).toBe("passed");
    expect(statusWords(at(0, 1))).toBe("Passed");
  });
  it("is Warning when rows were found and no share was measured", () => {
    expect(checkStatus(at(3, null, null))).toBe("warning");
  });
  it("keeps Not run and Could not check", () => {
    expect(checkStatus({ ...base, status: "not_run", count: null })).toBe("not_run");
    expect(checkStatus({ ...base, status: "not_evaluable", count: null })).toBe("not_evaluable");
    expect(CHECK_STATUS_WORD.minor).toBe("Minor");
  });
  it("orders Warning before Minor, both before what could not be checked", () => {
    const warning = { ...at(500, 0.95), checkId: "VAL-002" };
    const minor = { ...at(5, 0.9995), checkId: "VAL-003" };
    const notRun = { ...base, checkId: "VAL-004", status: "not_run" as const, count: null };
    expect(orderFindings([notRun, minor, warning]).map((f) => f.checkId)).toEqual(["VAL-002", "VAL-003", "VAL-004"]);
  });
});

describe("S3: a finding on a group of columns names every column", () => {
  it("prefers columns over column when columns is a non-empty list", () => {
    // findings.py writes `column` as the first name and `columns` as the whole group.
    const group = {
      ...FINDINGS,
      findings: [{ ...FINDINGS.findings[1], check_id: "CON-001", column: "Sanction Date", columns: ["Sanction Date", "Disbursal Date"], unit: "row" }],
    };
    expect(parseFindings(group)!.findings[0]!.columns).toEqual(["Sanction Date", "Disbursal Date"]);
  });
  it("falls back to column when columns is empty", () => {
    const one = { ...FINDINGS, findings: [{ ...FINDINGS.findings[1], column: "PAN", columns: [] }] };
    expect(parseFindings(one)!.findings[0]!.columns).toEqual(["PAN"]);
  });
});

describe("S5: a value shape may hold ?, the engine's mark for any other character", () => {
  it("keeps a shape with ?", () => {
    const profile = structuredClone(PROFILE);
    profile.columns[1]!.shapes = { status: "listed", top: [{ shape: "AAAAA9999A", count: 1931 }, { shape: "AAAAA?9999A", count: 30 }], withheld_rows: 0, withheld_shapes: 0 };
    const row = parseProfile(profile, parseColumnsPii(COLUMNS))!.rows[1]!;
    expect(row.shapes && "top" in row.shapes ? row.shapes.top.map((s) => s.shape) : null).toEqual(["AAAAA9999A", "AAAAA?9999A"]);
  });
});

describe("N1: the Missing column gives the count as well as the share", () => {
  const rows = parseProfile(PROFILE, parseColumnsPii(COLUMNS))!.rows;
  it("reads the engine's missing key", () => {
    expect(rows.map((r) => r.missing)).toEqual([0, 40, 12, 0, 0]);
  });
  it("says it in words", () => {
    // 0.019990 is shown as 1.9%: shares are floored, never rounded up (format.ts).
    expect(missingWords(rows[1]!)).toBe("40 rows missing, 1.9%");
    expect(missingWords(rows[0]!)).toBe("None missing");
    expect(missingWords({ ...rows[2]!, missing: 1, missingRate: 0.0005 })).toBe("1 row missing, 0.1%");
    expect(missingWords({ ...rows[2]!, missing: null })).toBe("0.5%");
  });
});

describe("D49: each check says why it matters, from the catalogue", () => {
  it("reads why and measures for all 42 checks", async () => {
    const catalogue = await readCatalogue(WEB);
    const ids = [...read(path.join(REPO, "config", "checks", "checks.yaml")).matchAll(/^ {2}- id: (\S+)$/gm)].map((m) => m[1]!);
    expect(ids).toHaveLength(42);
    for (const id of ids) {
      const entry = catalogue.get(id);
      expect(entry?.why, id).toMatch(/^[A-Z].*\.$/);
      expect(entry?.measures, id).toMatch(/\.$/);
      expect(entry!.why!.split(/\s+/).length, id).toBeLessThan(25);
      expect(bannedWordsIn(entry!.why!), id).toEqual([]);
    }
  });
  it("keeps the two keys apart, and skips a quoted why", () => {
    const text = ["  - id: ABC-001", "    measures: Counts.", "    why: Matters.", "  - id: ABC-002", "    measures: Also.", '    why: "Quoted."'].join("\n");
    expect(parseCatalogue(text).get("ABC-001")).toEqual({ measures: "Counts.", why: "Matters." });
    expect(parseCatalogue(text).get("ABC-002")).toEqual({ measures: "Also." });
  });
});

describe("D51 and D53: the form reads synthetic, purpose and retention", () => {
  const data = (fields: Record<string, string>) => {
    const d = new FormData();
    for (const [k, v] of Object.entries({ dataset_name: "Book", source_system: "LOS", owner: "Owner", as_of: "2026-10-31", use_cases: "credit_model", ...fields })) d.append(k, v);
    return d;
  };
  it("synthetic is true only when the box was sent", () => {
    expect(readRunForm(data({ synthetic: "yes" })).synthetic).toBe(true);
    expect(readRunForm(data({})).synthetic).toBe(false);
  });
  it("purpose and retention are optional, trimmed, and checked like the other text", () => {
    const ok = checkRunForm(readRunForm(data({ purpose: " Model ", retention: "" })));
    expect(ok).toMatchObject({ ok: true, value: { purpose: "Model", retention: null, synthetic: false } });
    const banned = "guaran" + "teed";
    expect(checkRunForm(readRunForm(data({ retention: `Kept, ${banned}` })))).toMatchObject({ ok: false, errors: { retention: "Use other words. A pre-flight check cannot make that claim." } });
  });
});

describe("S6: the sentence for why Inspect did not start", () => {
  it("maps the web's own tokens and the engine's codes, and nothing else", () => {
    expect(startProblem("WEB_ENGINE_DOWN")?.what).toBe("The engine was not running when the file was stored, so Inspect did not start.");
    expect(startProblem("WEB_NO_ANSWER")?.what).toBe("The engine did not answer in time, so whether Inspect started is not known.");
    expect(startProblem("HTTP_INTERNAL_ERROR")?.what).toBeTruthy();
    expect(startProblem("<script>")).toBeNull();
    expect(startProblem(undefined)).toBeNull();
    expect(startProblem(["HTTP_CONFLICT", "X"])).toBeNull();
  });
});

describe("S2: postEngine tells a refused connection from a timeout", () => {
  let engine: FakeEngine | undefined;
  let home: string | undefined;
  afterEach(async () => {
    await engine?.close();
    if (home) await rm(home, { recursive: true, force: true });
  });
  it("a refused connection is refused", async () => {
    expect(await postEngine("/runs/x/inspect", { PREPGATE_ENGINE_URL: `http://127.0.0.1:${await freePort()}` })).toEqual({ reached: false, why: "refused" });
  });
  it("no answer in time is a timeout", async () => {
    home = await makeHome();
    engine = await startFakeEngine("0.1.0", 5_000, { home });
    engine.setInspect("hang");
    const { mkdir } = await import("node:fs/promises");
    await mkdir(path.join(home, "runs", "9a8b7c6d5e4f30211203f4e5d6c7b8a9"), { recursive: true });
    expect(await postEngine("/runs/9a8b7c6d5e4f30211203f4e5d6c7b8a9/inspect", { PREPGATE_ENGINE_URL: engine.url }, { timeoutMs: 200 })).toEqual({ reached: false, why: "timed_out" });
  });
});

describe("2b-1 engine facts (aa5977c)", () => {
  it("an Inspect refused on a run that expired meanwhile reads as expired, not busy", async () => {
    const { uploadRun, continueRun } = await import("@/lib/server/upload");
    const home = await makeHome();
    const engine = await startFakeEngine("0.1.0", 5_000, { home });
    try {
      const runId = "9a8b7c6d5e4f30211203f4e5d6c7b8a9";
      const deps = { home, env: { PREPGATE_ENGINE_URL: engine.url }, newRunId: () => runId };
      engine.setSheets({ status: 500 });
      const data = new FormData();
      for (const [k, v] of Object.entries({ dataset_name: "Book", source_system: "LOS", owner: "Owner", as_of: "2026-10-31", use_cases: "credit_model" })) data.append(k, v);
      data.append("file", new File(["loan_id\nSYN1\n"], "t.csv"));
      await uploadRun(data, deps);
      engine.setSheets({ sheets: ["Loans"] });
      // The engine's idle sweep writes expired.json between the page's read and the press.
      engine.expireOnNextCall(runId);
      expect(await continueRun(runId, null, deps)).toEqual({ kind: "expired" });
    } finally {
      await engine.close();
      await rm(home, { recursive: true, force: true });
    }
  });
});

describe("fix round 3: the fake engine writes raw_deleted as the engine does, and every value refuses", () => {
  it.each([
    [null, ["upload.csv"]],
    [true, []],
    [false, ["upload.csv"]],
  ] as const)("raw_deleted %s", async (rawDeleted, rawLeft) => {
    const { continueRun, uploadRun } = await import("@/lib/server/upload");
    const { readdir, readFile } = await import("node:fs/promises");
    const home = await makeHome();
    const engine = await startFakeEngine("0.1.0", 5_000, { home });
    try {
      const runId = "9a8b7c6d5e4f30211203f4e5d6c7b8a9";
      const deps = { home, env: { PREPGATE_ENGINE_URL: engine.url }, newRunId: () => runId };
      engine.setSheets({ status: 500 });
      const data = new FormData();
      for (const [k, v] of Object.entries({ dataset_name: "Book", source_system: "LOS", owner: "Owner", as_of: "2026-10-31", use_cases: "credit_model" })) data.append(k, v);
      data.append("file", new File(["loan_id\nSYN1\n"], "t.csv"));
      await uploadRun(data, deps);
      engine.setSheets({ sheets: ["Loans"] });
      engine.expireOnNextCall(runId, rawDeleted);
      expect(await continueRun(runId, null, deps)).toEqual({ kind: "expired" });
      const dir = path.join(home, "runs", runId);
      expect(JSON.parse(await readFile(path.join(dir, "expired.json"), "utf8")).raw_deleted).toBe(rawDeleted);
      expect(await readdir(path.join(dir, "raw"))).toEqual(rawLeft);
      // Pressed again, with the record already there: still refused, and the engine is not asked.
      const before = engine.requests.length;
      expect(await continueRun(runId, null, deps)).toEqual({ kind: "expired" });
      expect(engine.requests.length).toBe(before);
    } finally {
      await engine.close();
      await rm(home, { recursive: true, force: true });
    }
  });
});

describe("2b-1 engine facts: the records the engine now writes are read", () => {
  it("raw_deletion.json with job null (idle sweep, no job) or sheets", async () => {
    const { rawRecordOf } = await import("@/lib/raw-record");
    const base = { schema: 1, when: "idle_limit", deleted_at: "2026-12-11T10:00:00+00:00", sha256: null, size_bytes: null, verified_absent: true, reason: null };
    expect(rawRecordOf([], { ...base, job: null })).toEqual({ kind: "several", deletedAt: "2026-12-11T10:00:00+00:00", when: "idle_limit" });
    expect(rawRecordOf([], { ...base, job: "sheets", when: "after_job" })).toMatchObject({ when: "after_job" });
  });
  it("a finished job keeps rows, with step and pid back to null", async () => {
    const { parseJob } = await import("@/lib/run-records");
    const job = parseJob({ schema: 1, job: "inspect", state: "done", error_code: null, started_at: "2026-12-11T10:00:00+00:00", finished_at: "2026-12-11T10:01:00+00:00", step: null, rows: 2001, pid: null });
    expect(job).toMatchObject({ state: "done", step: null, rows: 2001 });
  });
});

describe("engine review contract changes: hidden sheets, and a sheets listing that failed", () => {
  it("reads hidden from sheets.json and the sheets route; absent or not a boolean reads as not hidden", async () => {
    const { parseSheetList } = await import("@/lib/run-records");
    expect(
      parseSheetList([
        { index: 1, name: "Loans", hidden: false },
        { index: 2, name: "Workings", hidden: true },
        { index: 3, name: "Old", hidden: "yes" },
        { index: 4, name: "Notes" },
      ]),
    ).toEqual([
      { index: 1, name: "Loans", hidden: false },
      { index: 2, name: "Workings", hidden: true },
      { index: 3, name: "Old", hidden: false },
      { index: 4, name: "Notes", hidden: false },
    ]);
  });

  it("a sheets listing the engine could not finish (500) leaves the run to list again", async () => {
    const { runPanel } = await import("@/lib/run-view");
    const base = { job: null, expired: null, rawDeletion: null, chosenSheet: null, hasRawFile: true, bundleFiles: [] as string[] };
    expect(runPanel({ ...base, sheets: null })).toEqual({ kind: "not_started", sheetsListed: false });
    expect(runPanel({ ...base, sheets: [{ index: 1, name: "Loans", hidden: false }] })).toEqual({ kind: "not_started", sheetsListed: true });
  });
});
