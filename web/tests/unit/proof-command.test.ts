import { mkdirSync, readdirSync, readFileSync, rmSync, symlinkSync, writeFileSync } from "node:fs";
import os from "node:os";
import path from "node:path";
import { afterAll, beforeAll, beforeEach, describe, expect, it } from "vitest";
import { makeFakeRepo, type FakeRepo } from "../helpers/fake-repo";
import { read, REPO } from "../helpers/source";

// Slice 6, part C (D76): `./prepgate proof`, with a stand-in for the engine's gate. tests/offline
// runs it on the real gate, after a real Apply of the sample.

const RUN = "9a8b7c6d5e4f30211203f4e5d6c7b8a9";
const OLDER = "1b2c3d4e5f60718293a4b5c6d7e8f9a0";
const COLUMN = "borrower_secret_column";

const row = (cls: string, level: string, planted: number, found: number, alarms = 0, precision: number | null = 1) => ({ class: cls, level, planted, found, missed: planted - found, false_alarms: alarms, precision });
const REPORT = {
  passed: true,
  rows: [row("aadhaar", "columns", 1, 1), row("aadhaar", "structured_cells", 96_843, 96_840), row("aadhaar", "text_spans", 40, 40, 100, 40 / 140), row("aadhaar", "cells_and_spans", 96_883, 96_880, 100, 0.99897), row("name", "columns", 2, 2)],
  missed_why: [{ class: "aadhaar", level: "structured_cells", reason: "partial_cover", count: 3 }],
  false_alarm_why: [{ class: "aadhaar", level: "text_spans", reason: "lookalike:ticket_12_digits", count: 100 }],
  not_gated: [{ item: "name_in_text", outcome: "not_masked", count: 1500 }, { item: "bank_account_bare_in_text", outcome: "masked", count: 60 }],
};

let repo: FakeRepo;
beforeAll(async () => {
  repo = await makeFakeRepo();
  await repo.run(["prepare"]);
});
afterAll(() => repo.remove());

function writeRun(id: string, createdAt: string, sample: string | null, { applied = false } = {}) {
  const dir = path.join(repo.store, "runs", id);
  mkdirSync(path.join(dir, "bundle"), { recursive: true });
  const sha = sample === null ? "0".repeat(64) : (JSON.parse(read(path.join(repo.store, "samples", `${sample}.manifest.json`))) as { file: { sha256: string } }).file.sha256;
  writeFileSync(path.join(dir, "run.json"), JSON.stringify({ created_at: createdAt }));
  writeFileSync(path.join(dir, "bundle", "profile.json"), JSON.stringify({ file: { raw_sha256: sha } }));
  writeFileSync(path.join(dir, "bundle", "columns.json"), applied ? "after apply" : `inspect ${COLUMN}`);
  if (applied) writeFileSync(path.join(dir, "inspect_columns.json"), `inspect ${COLUMN}`);
  return dir;
}
beforeEach(() => {
  rmSync(path.join(repo.store, "runs"), { recursive: true, force: true });
  repo.forgetCalls();
});

const proof = (args: string[] = [], report: unknown = REPORT) => repo.run(["proof", ...args], { TMPDIR: tmp(), ...(report === null ? {} : { FAKE_REPORT: JSON.stringify(report) }) });
const tmp = () => {
  const dir = path.join(repo.dir, "tmp");
  mkdirSync(dir, { recursive: true });
  return dir;
};
const gateCall = () => JSON.parse(repo.calls().find((c) => c.startsWith("gate "))!.slice(5)) as { python: string[]; bundle: string; manifest: string; files: string[]; columns: string };
const everyFile = (dir: string): string[] => readdirSync(dir, { recursive: true, withFileTypes: true }).filter((e) => e.isFile()).map((e) => `${path.join(e.parentPath, e.name)}: ${readFileSync(path.join(e.parentPath, e.name), "utf8")}`).sort();

describe("./prepgate proof", { timeout: 30_000 }, () => {
  it("prints planted, found and missed per class, and why in words", async () => {
    writeRun(RUN, "2026-12-27T10:00:00+00:00", "nbfc_retail_100k");
    const { code, output } = await proof();
    expect(code).toBe(0);
    expect(output).toMatch(/Aadhaar +1 +1 +0 +96,843 +96,840 +3\n/);
    expect(output).toMatch(/Name +2 +2 +0 +whole column\n/);
    expect(output).toContain("Aadhaar: 3. Why: only part of the value was marked.");
  });

  it("shows free text on its own, with its low share, and says what is not looked for", async () => {
    writeRun(RUN, "2026-12-27T10:00:00+00:00", "nbfc_retail_100k");
    const { output } = await proof();
    expect(output).toMatch(/Aadhaar +40 +40 +0 +100 +28%\n/);
    expect(output).not.toContain("99%");
    expect(output).toContain("Aadhaar: 100. What they were: 12-digit ticket numbers.");
    expect(output).toContain("Names of people inside free text: 1,500");
    expect(output).not.toContain("Bank account numbers alone");
  });

  it("never prints a column name, an engine word or a path, and has no em dash", async () => {
    writeRun(RUN, "2026-12-27T10:00:00+00:00", "nbfc_retail_100k");
    const { output } = await proof([], { ...REPORT, missed_why: [{ class: COLUMN, reason: COLUMN, count: 1 }], false_alarm_why: [{ class: "pan", reason: `unlabelled:${COLUMN}`, count: 1 }], not_gated: [{ item: COLUMN, outcome: "not_masked", count: 1 }] });
    for (const text of [COLUMN, repo.dir, "unlabelled", "SECRET", "\u2014"]) expect(output).not.toContain(text);
  });

  it("before Apply reads the bundle's columns, after Apply the ones Inspect left beside it", async () => {
    writeRun(RUN, "2026-12-27T10:00:00+00:00", "nbfc_retail_100k");
    await proof();
    expect(gateCall()).toMatchObject({ files: ["columns.json", "profile.json"], columns: `inspect ${COLUMN}`, manifest: path.join(repo.store, "samples", "nbfc_retail_100k.manifest.json") });
    repo.forgetCalls();
    writeRun(RUN, "2026-12-27T10:00:00+00:00", "psb_mis_extract", { applied: true });
    expect((await proof()).output).toContain("Sample file: psb_mis_extract.xlsx.");
    expect(gateCall()).toMatchObject({ columns: `inspect ${COLUMN}`, manifest: path.join(repo.store, "samples", "psb_mis_extract.manifest.json") });
  });

  // -I: Python reads no code from the folder it is started in, nor what the shell's PYTHON variables name.
  it("starts the engine's gate cut off from the folder and the shell", async () => {
    writeRun(RUN, "2026-12-27T10:00:00+00:00", "nbfc_retail_100k");
    await proof();
    expect(gateCall().python).toEqual(["-I"]);
  });

  it("writes nothing into the run, and leaves no copy behind", async () => {
    const dir = writeRun(RUN, "2026-12-27T10:00:00+00:00", "nbfc_retail_100k", { applied: true });
    const before = everyFile(dir);
    await proof();
    await proof([], null);
    expect(everyFile(dir)).toEqual(before);
    expect(gateCall().bundle.startsWith(repo.store)).toBe(false);
    expect(readdirSync(tmp())).toEqual([]);
    expect(readdirSync(os.tmpdir()).filter((n) => n.startsWith("prepgate-proof-"))).toEqual([]);
  });

  it("takes the newest run, or the one named", async () => {
    writeRun(OLDER, "2026-12-27T09:00:00+00:00", "nbfc_retail_100k");
    writeRun(RUN, "2026-12-27T10:00:00+00:00", "psb_mis_extract");
    expect((await proof()).output).toContain("psb_mis_extract.xlsx");
    expect((await proof([OLDER])).output).toContain("nbfc_retail_100k.csv");
  });

  it("a count below its limit is said, and the command fails", async () => {
    writeRun(RUN, "2026-12-27T10:00:00+00:00", "nbfc_retail_100k");
    const { code, output } = await proof([], { ...REPORT, passed: false });
    expect(code).toBe(1);
    expect(output).toContain("This is below the limits in config/pii/gate.yaml.");
  });

  it("says so, in one sentence, when there is nothing to compare", async () => {
    const say = async (args: string[], report: unknown, sentence: string) => {
      const { code, output } = await proof(args, report);
      expect(code, sentence).toBe(1);
      expect(output).toContain(sentence);
      expect(output.trim().split("\n")).toHaveLength(1);
      expect(output).not.toContain("SECRET");
    };
    await say([], REPORT, "There is no run yet.");
    writeRun(RUN, "2026-12-27T10:00:00+00:00", null);
    await say([], REPORT, "This run is not of a sample file");
    await say(["../../etc"], REPORT, "A run id is 32 letters and digits.");
    await say([OLDER], REPORT, "There is no run with that id");
    rmSync(path.join(repo.store, "runs", RUN, "bundle"), { recursive: true });
    await say([], REPORT, "This run has no finished Inspect.");
    writeRun(RUN, "2026-12-27T10:00:00+00:00", "nbfc_retail_100k");
    await say([], null, "The comparison could not be made.");
  });

  it("does not follow a link in place of a run or its records", async () => {
    const real = writeRun(RUN, "2026-12-27T10:00:00+00:00", "nbfc_retail_100k");
    symlinkSync(real, path.join(repo.store, "runs", OLDER));
    expect((await proof([OLDER])).output).toContain("There is no run with that id");
    rmSync(path.join(real, "bundle", "profile.json"));
    writeFileSync(path.join(repo.dir, "p.json"), "{}");
    symlinkSync(path.join(repo.dir, "p.json"), path.join(real, "bundle", "profile.json"));
    expect((await proof()).output).toContain("This run has no finished Inspect.");
  });

  it("has words for every class, miss and item the gate can report", () => {
    const source = read(path.join(REPO, "tools", "proof.mjs"));
    const gate = read(path.join(REPO, "engine/src/prepgate_engine/pii/gate.py"));
    const config = read(path.join(REPO, "config/pii/gate.yaml"));
    const words = (line: RegExp) => line.exec(config)![1]!.split(",").map((w) => w.trim());
    const known = [...words(/not_gated_items: \[(.*)\]/), ...words(/masking: \[(.*)\]/), ...[...gate.matchAll(/^MISS_\w+ = "(\w+)"/gm)].map((m) => m[1]!)];
    expect(known).toHaveLength(18);
    for (const word of known) expect(source).toMatch(new RegExp(`\\b${word}: "`));
  });
});
