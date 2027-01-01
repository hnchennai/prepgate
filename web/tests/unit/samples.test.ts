import { mkdir, readdir, readFile, rename, rm, symlink, writeFile } from "node:fs/promises";
import path from "node:path";
import { afterEach, beforeEach, describe, expect, it } from "vitest";
import { SAMPLES } from "@/lib/samples";
import { readSamples } from "@/lib/server/samples";
import { uploadRun, type UploadDeps } from "@/lib/server/upload";
import { MAX_UPLOAD_BYTES } from "@/lib/upload-rules";
import { startFakeEngine, type FakeEngine } from "../helpers/fake-engine";
import { makeHome } from "../helpers/fixtures";
import { SAMPLE_BYTES, SAMPLE_CELL, writeSamples } from "../helpers/samples";
import { read, REPO } from "../helpers/source";

// Slice 6, part B (D75) on the server: what the page offers, and an upload that names a sample.

const RUN_ID = "9a8b7c6d5e4f30211203f4e5d6c7b8a9";
let home: string;
let samples: string;
let engine: FakeEngine;
let deps: UploadDeps;

beforeEach(async () => {
  home = await makeHome();
  samples = await writeSamples(home);
  engine = await startFakeEngine("0.1.0", 5_000, { home });
  deps = { home, env: { PREPGATE_ENGINE_URL: engine.url }, newRunId: () => RUN_ID };
});
afterEach(async () => {
  await engine.close();
  await rm(home, { recursive: true, force: true });
});

function form(sample: string | string[] | null, more: Record<string, string | File> = {}): FormData {
  const data = new FormData();
  const fields = { dataset_name: "Sample book", source_system: "Generator", owner: "Demo", as_of: "2026-10-31", use_cases: "credit_model", outcome_column: "converted_flag", outcome_meaning: "converted", synthetic: "yes", ...more };
  for (const [k, v] of Object.entries(fields)) data.append(k, v);
  for (const word of sample === null ? [] : [sample].flat()) data.append("sample", word);
  return data;
}
const runs = () => readdir(path.join(home, "runs")).catch(() => [] as string[]);
const file = (word: "nbfc" | "psb") => path.join(samples, SAMPLES[word].file);

describe("what the upload page offers (item 6)", () => {
  it("both samples, with the facts the generator's manifest gives", async () => {
    expect(await readSamples(home)).toEqual([
      { word: "nbfc", size: SAMPLE_BYTES.nbfc.length, asOf: "2026-10-31", outcomeColumn: "converted_flag", outcomeMeaning: "converted" },
      { word: "psb", size: SAMPLE_BYTES.psb.length, asOf: "2026-10-31", outcomeColumn: "CONVERTED_FLG", outcomeMeaning: "converted" },
    ]);
  });

  it("nothing when there are none, or while they are being made", async () => {
    await rename(samples, path.join(home, "samples.making.77"));
    expect(await readSamples(home)).toEqual([]);
  });

  it.each([
    ["the file is gone", () => rm(file("nbfc"))],
    ["the file has another size", () => writeFile(file("nbfc"), "x")],
    ["the file is a link", async () => (await rename(file("nbfc"), path.join(home, "real.csv")), symlink(path.join(home, "real.csv"), file("nbfc")))],
    ["the manifest names another file", () => writeSamples(home, { nbfc: { name: "../runs/x.csv" } })],
    ["the manifest says more than the cap", () => writeSamples(home, { nbfc: { bytes: MAX_UPLOAD_BYTES + 1 } })],
    ["the manifest has no outcome", () => writeSamples(home, { nbfc: { outcome: null } })],
    ["the outcome's meaning is not one of ours", () => writeSamples(home, { nbfc: { outcome: { column: "c", meaning: "won" } } })],
  ])("not a sample when %s, and the other one still", async (_, spoil) => {
    await spoil();
    expect((await readSamples(home)).map((s) => s.word)).toEqual(["psb"]);
  });

  it("nothing when the samples folder is a link", async () => {
    await rename(samples, path.join(home, "elsewhere"));
    await symlink(path.join(home, "elsewhere"), samples);
    expect(await readSamples(home)).toEqual([]);
    expect(await uploadRun(form("nbfc"), deps)).toMatchObject({ kind: "refused", reason: "file" });
  });

  it("the facts are typed nowhere in the web app or the start command", () => {
    const sources = ["web/lib/samples.ts", "web/lib/server/samples.ts", "web/app/upload/upload-form.tsx", "tools/prepare.mjs", "tools/common.mjs"].map((f) => read(path.join(REPO, f))).join("\n");
    expect(sources).not.toMatch(/converted_f|2026-10-31/i);
  });

  it("the start command makes the same two files the web app offers", async () => {
    const { SAMPLE_FILES, SAMPLES_DIR } = (await import(path.join(REPO, "tools", "common.mjs"))) as { SAMPLE_FILES: string[]; SAMPLES_DIR: string };
    expect(Object.values(SAMPLES).map((s) => s.file)).toEqual(SAMPLE_FILES);
    expect(path.basename(samples)).toBe(SAMPLES_DIR);
  });
});

describe("uploading a sample (item 7)", () => {
  it.each([
    ["nbfc", "upload.csv"],
    ["psb", "upload.xlsx"],
  ] as const)("%s: the same steps as an upload, stored as raw/%s, and the sample stays", async (word, rawName) => {
    expect(await uploadRun(form(word), deps)).toEqual({ kind: "stored", runId: RUN_ID });
    expect(engine.requests.map((r) => `${r.method} ${r.path.replace(RUN_ID, "<run>")}`)).toEqual(["GET /health", "POST /runs/<run>/sheets", "POST /runs/<run>/inspect"]);
    const raw = path.join(home, "runs", RUN_ID, "raw");
    expect(await readdir(raw)).toEqual([rawName]);
    expect(await readFile(path.join(raw, rawName))).toEqual(SAMPLE_BYTES[word]);
    expect(await readFile(file(word))).toEqual(SAMPLE_BYTES[word]);
    for (const record of ["run.json", "inputs.json"]) {
      const text = await readFile(path.join(home, "runs", RUN_ID, record), "utf8");
      expect(text).not.toContain(SAMPLE_CELL);
      expect(text).not.toContain(SAMPLES[word].file);
    }
  });

  it("the run's copy is its own file: deleting it leaves the sample", async () => {
    await uploadRun(form("nbfc"), deps);
    await writeFile(path.join(home, "runs", RUN_ID, "raw", "upload.csv"), "gone");
    expect(await readFile(file("nbfc"))).toEqual(SAMPLE_BYTES.nbfc);
  });

  it.each(["../runs", "nbfc_retail_100k.csv", "/etc/hosts", "NBFC", "", "__proto__", "constructor"])("refuses the word %j, and asks and stores nothing", async (word) => {
    const result = await uploadRun(form(word), deps);
    expect(result).toEqual({ kind: "refused", reason: "file", message: "That sample file is not known. Nothing was stored. Reload the page and choose again." });
    expect(engine.requests).toEqual([]);
    expect(await runs()).toEqual([]);
  });

  it("refuses two samples, and a sample with a file", async () => {
    expect(await uploadRun(form(["nbfc", "psb"]), deps)).toMatchObject({ kind: "refused", reason: "file" });
    const both = await uploadRun(form("nbfc", { file: new File(["a,b\n"], "own.csv") }), deps);
    expect(both).toMatchObject({ kind: "refused", message: "Choose a sample file or a file of your own, not both. Nothing was stored." });
    expect(await runs()).toEqual([]);
  });

  it("the form is checked as for any upload, and the engine is asked before the sample is read", async () => {
    expect(await uploadRun(form("nbfc", { dataset_name: "" }), deps)).toMatchObject({ kind: "invalid", errors: { datasetName: "Give the dataset a name." } });
    await engine.close();
    await rm(file("nbfc"));
    expect(await uploadRun(form("nbfc"), deps)).toMatchObject({ kind: "refused", reason: "engine_down" });
    expect(await runs()).toEqual([]);
  });

  it.each([
    ["missing", () => rm(file("nbfc"))],
    ["changed, at the same size", () => writeFile(file("nbfc"), Buffer.alloc(SAMPLE_BYTES.nbfc.length, "x"))],
    ["a link to another file of the same bytes", async () => (await rename(file("nbfc"), path.join(home, "real.csv")), symlink(path.join(home, "real.csv"), file("nbfc")))],
    ["a folder", async () => (await rm(file("nbfc")), mkdir(file("nbfc")))],
  ])("refuses a sample that is %s, in a fixed sentence", async (_, spoil) => {
    await spoil();
    expect(await uploadRun(form("nbfc"), deps)).toEqual({
      kind: "refused",
      reason: "file",
      message: "The sample file is missing or was changed. Nothing was stored. Stop PrepGate and start it again: it makes the sample files again.",
    });
    expect(await runs()).toEqual([]);
  });
});
