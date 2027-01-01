import { createHash } from "node:crypto";
import { execFile } from "node:child_process";
import { createReadStream, existsSync } from "node:fs";
import { mkdir, mkdtemp, readdir, readFile, rm, writeFile } from "node:fs/promises";
import { cpus, tmpdir } from "node:os";
import path from "node:path";
import { createInterface } from "node:readline";
import { promisify } from "node:util";
import { JSDOM } from "jsdom";
import { afterAll, beforeAll, expect, it } from "vitest";
import { freePort } from "../helpers/fake-engine";
import { REPO, WEB } from "../helpers/source";
import { offOrigin } from "../helpers/urls";
import { atWork, isQuiet, lookNow, rangeFor, type Readings } from "./quiet";
import { checkTryIt, placeOf, words, type Timing, type View } from "./try-it";
import { command, confirmHighRoles, draftFromReview, keepWithReason, Running, type Page } from "./walk";
import { onceOnlyRoles, readRoles } from "@/lib/server/dictionary";
import { readSamples } from "@/lib/server/samples";
import type { Sample, SampleWord } from "@/lib/samples";

// The whole flow on the real engine and the built web app, with the network off (spec AC 28), and
// the walk of docs/try-it.md, step by step. run.sh puts up the wall and starts this file. The tests
// follow one another: each is a step of the document, and what the step opened is kept under its
// number, in the order a person opens it, so the last tests can walk the document over it.

const seen: Record<string, View[]> = {};
const show = (step: number, ...views: (Page | string)[]) => void (seen[step] ??= []).push(...views.map((view) => (typeof view === "string" ? words(view) : viewOf(view))));
function viewOf(page: Page): View {
  const { document } = new JSDOM(page.html).window;
  return { path: placeOf(page.path), text: page.text, links: [...document.querySelectorAll("a[href]")].map((a) => [a.textContent!.trim(), placeOf(a.getAttribute("href")!)] as const) };
}
const took: string[] = [];
const seconds: Record<string, number> = {};
const readings = { idle: [] as number[], during: [] as number[], processors: cpus().length, ci: Boolean(process.env.CI) } satisfies Readings;

let home: string;
let store: string;
let env: Record<string, string>;
let app: Running;
let samples: Sample[];
let first: string;
let kept: string;
let bank: string;

const sampleOf = (word: SampleWord) => samples.find((s) => s.word === word)!;
const sha256 = (bytes: Uint8Array) => createHash("sha256").update(bytes).digest("hex");
const bundle = (runId: string, name: string) => path.join(store, "runs", runId, "bundle", name);

async function timed<T>(what: string, work: () => Promise<T>): Promise<T> {
  const from = Date.now();
  const result = await work();
  seconds[what] = (Date.now() - from) / 1000;
  took.push(`${what} ${seconds[what]!.toFixed(1)} s`);
  return result;
}

beforeAll(async () => {
  if (!process.env.PREPGATE_WALL) throw new Error("Start this with `pnpm test:offline`. It turns the network off first.");
  home = await mkdtemp(path.join(tmpdir(), "prepgate-walk-"));
  store = path.join(home, "store");
  env = { PREPGATE_HOME: store, PREPGATE_KEY_DIR: path.join(home, "keys") };
  await mkdir(env.PREPGATE_KEY_DIR!, { mode: 0o700 });
  app = await timed("start, samples made too", async () => Running.start(await freePort(), await freePort(), env));
  samples = await readSamples(store);
});

afterAll(async () => {
  console.log(`MEASURED ${took.join(", ")}`);
  await app?.stop();
  await rm(home, { recursive: true, force: true });
});

it("steps 1 and 2: no run yet, and both samples are offered", async () => {
  show(1, await app.open("/"));
  const upload = await app.open("/upload");
  show(2, upload, "1,00,000 rows");
  expect(samples.map((s) => s.word)).toEqual(["nbfc", "psb"]);
  const manifest = JSON.parse(await readFile(path.join(store, "samples", "nbfc_retail_100k.manifest.json"), "utf8"));
  expect(manifest.file.data_rows).toBe(100_000);
  for (const label of ["Retail loan book (CSV)", "Bank MIS extract (Excel)"]) expect(upload.text).toContain(label);
});

it("steps 3 and 4: Inspect finds the PII columns, and no page shows a cell value", async () => {
  readings.idle.push(await lookNow());
  const clocks = cpus();
  first = await app.uploadSample(sampleOf("nbfc"));
  const run = await timed("Inspect", () => app.untilDone(first, "Inspect is done"));
  readings.during.push(atWork(clocks, cpus()));
  readings.idle.push(await lookNow());
  show(3, run);
  show(4, await app.open(`/runs/${first}/profile`), run, await app.open(`/runs/${first}/checks`));
  expect(await readdir(path.join(store, "runs", first, "raw"))).toEqual(["upload.csv"]);
});

it("step 5: on defaults the credit model is Not ready, by the loan key first", async () => {
  show(5, await app.open(`/runs/${first}`), await app.open(`/runs/${first}/review`));
  readings.idle.push(await lookNow());
  const clocks = cpus();
  await app.apply(first);
  const page = await timed("Apply", () => app.untilDone(first, "Open readiness"));
  readings.during.push(atWork(clocks, cpus()));
  readings.idle.push(await lookNow());
  const readiness = await app.open(`/runs/${first}/readiness`);
  expect(page.text).toContain("Credit model: Not ready");
  expect(readiness.text).toContain("First: A unique loan key with 0.5% or fewer duplicates.");
  show(5, page, readiness);
  // What the document says about the loan numbers, from the sample itself.
  show(5, await loanNumberLength());
});

/** "12 digits", when more than 90 in 100 loan numbers of the sample have them. */
async function loanNumberLength(): Promise<string> {
  let twelve = 0;
  let rows = 0;
  for await (const line of createInterface({ input: createReadStream(path.join(store, "samples", "nbfc_retail_100k.csv")) })) {
    if (/^\d{12},/.test(line)) twelve += 1;
    rows += 1;
  }
  expect(twelve).toBeGreaterThan(rows * 0.9);
  return "12 digits. More than 90 in 100 rows.";
}

it("step 6: a person keeps the loan number with a reason and confirms the roles", async () => {
  kept = await app.uploadSample(sampleOf("nbfc"));
  show(6, await app.open("/upload"), await app.untilDone(kept, "Inspect is done"), await app.open(`/runs/${kept}/review`));
  const review = await app.review(kept);
  const header = (await readFile(path.join(store, "samples", "nbfc_retail_100k.manifest.json"), "utf8")).includes('"loan_account_no"');
  expect(header).toBe(true);
  // The first column of the file. The review names columns by place only.
  let draft = keepWithReason(draftFromReview(review), 1, "Our own loan number, needed to join tables");
  await app.save(kept, draft);
  show(6, await app.open(`/runs/${kept}/review`));
  draft = confirmHighRoles(review, draft, new Set(onceOnlyRoles(await readRoles(WEB)))).draft;
  await app.save(kept, draft);
  show(6, await app.open(`/runs/${kept}/review`));
  await app.apply(kept);
});

it("steps 7 and 8: three verdicts, and the uploaded file is gone with its fingerprint kept", async () => {
  const page = await app.untilDone(kept, "Open readiness");
  show(7, page, await app.open(`/runs/${kept}/readiness`));
  show(8, page);
  expect(page.text).toContain("Credit model: Ready with fixes");
  const sample = await readFile(path.join(store, "samples", "nbfc_retail_100k.csv"));
  expect(page.text).toContain(sha256(sample));
  for (const id of [first, kept]) expect(await readdir(path.join(store, "runs", id, "raw"))).toEqual([]);
});

it("step 9: both downloads are the files the manifest names", async () => {
  const manifest = await readFile(bundle(kept, "manifest.json"), "utf8");
  for (const [word, name] of [["pack", "evidence_pack.pdf"], ["masked", "masked.csv"]] as const) {
    const res = await fetch(`${app.url}/runs/${kept}/download/${word}`);
    expect(res.status).toBe(200);
    const bytes = new Uint8Array(await res.arrayBuffer());
    expect(sha256(bytes)).toBe(sha256(await readFile(bundle(kept, name))));
    expect(manifest).toContain(sha256(bytes));
    await writeFile(path.join(home, name), bytes);
  }
  // The pack's own words, read by the engine's test tool for PDFs.
  const read = "import sys, pypdf; print('\\f'.join(p.extract_text() for p in pypdf.PdfReader(sys.argv[1]).pages))";
  const { stdout } = await promisify(execFile)(path.join(REPO, "engine", ".venv", "bin", "python"), ["-I", "-c", read, path.join(home, "evidence_pack.pdf")], { maxBuffer: 64 * 1024 * 1024 });
  const cover = stdout.split("\f")[0]!;
  for (const text of ["Pre-flight check. Not a certification.", "Run id", "Upload SHA-256", "Config files of the run"]) expect(cover).toContain(text);
  // One id for the run: its first 8 letters on the page, all of it in the address and on the pack's
  // cover (fix round 1, item 4).
  expect(seen[8]![0]!.text).toContain(`Run ${kept.slice(0, 8)}`);
  expect(cover.replace(/\s/g, "")).toContain(kept);
  show(9, cover);
  seen[9]!.push(...seen[8]!);
  // The columns the document says hold tokens do, and nothing the raw column held is left in them.
  const header = (await readFile(path.join(home, "masked.csv"), "utf8")).split("\r\n", 2);
  const names = header[0]!.replace(/^\ufeff/, "").split(",");
  const cells = header[1]!.split(",");
  // Step 7 says how many remarks were hidden whole: counted in the file itself.
  const [head, ...rows] = parseCsv(await readFile(path.join(home, "masked.csv"), "utf8"));
  const remarks = head!.indexOf("collector_remarks");
  show(7, `${rows.filter((row) => row[remarks] === "[REDACTED]").length} of the remarks`);
  for (const name of ["customer_name", "pan_no", "aadhaar_no", "mobile_no", "email_id", "bank_account_no"]) expect(cells[names.indexOf(name)]).toMatch(/^[A-Z]{3}_[a-z2-7]{12}$/);
});

it("step 10: the proof of detection, on the real gate after Apply", async () => {
  const { code, out } = await timed("proof", () => command(["proof"], env));
  expect(code).toBe(0);
  show(10, out);
  const row = out.split("\n").filter((l) => /^ {2}Aadhaar /.test(l))[1]!;
  expect(row.trim().split(/\s+/)).toEqual(["Aadhaar", "40", "40", "0", "100", "28%"]);
});

it("steps 12 to 14: the Excel sample, its damage and its verdict", async () => {
  bank = await app.uploadSample(sampleOf("psb"));
  const run = await app.untilDone(bank, "Inspect is done");
  // The profile names the columns. The step speaks of them, and does not go there.
  show(12, await app.open("/upload"), run, (await app.open(`/runs/${bank}/profile`)).text);
  show(13, await app.open(`/runs/${bank}/checks`));
  show(14, run, await app.open(`/runs/${bank}/review`));
  await app.apply(bank);
  show(14, await app.untilDone(bank, "Open readiness"), await app.open(`/runs/${bank}/readiness`));
  const { code, out } = await command(["proof", bank], env);
  expect(code).toBe(0);
  expect(out).toContain("Nothing PrepGate looks for was missed.");
});

it("no page, and nothing ./prepgate wrote, holds a cell of the PII columns", async () => {
  const columns = JSON.parse(await readFile(bundle(kept, "columns.json"), "utf8")) as Record<string, { pii_class: string | null }>;
  const names = (await firstLine(path.join(store, "samples", "nbfc_retail_100k.csv"))).split(",");
  const watched = names.flatMap((name, i) => (columns[name]!.pii_class !== null || name === "loan_account_no" ? [i] : []));
  expect(watched.length).toBeGreaterThanOrEqual(10);
  const cells = new Set<string>();
  for (const row of parseCsv(await readFile(path.join(store, "samples", "nbfc_retail_100k.csv"), "utf8"))) {
    for (const i of watched) if ((row[i] ?? "").trim().length >= 6) cells.add(row[i]!.trim());
  }
  for (const name of names) cells.delete(name);
  expect(cells.size).toBeGreaterThan(500_000);
  // The control: the search finds a cell in markup, in text and in a script.
  const [one] = cells;
  for (const text of [`<td>${one}</td>`, `about ${one} here`, `["$","p",null,{"children":"${one}"}]`]) expect(cellsIn(text, cells)).toBe(1);
  // How many, never which: a failure here must not print a cell.
  const found = app.pages.map((p) => `${p.path.replace(/[0-9a-f]{32}/, "<run>")}: ${cellsIn(p.html, cells) + cellsIn(p.text, cells)}`).filter((l) => !l.endsWith(": 0"));
  expect(found).toEqual([]);
  expect(cellsIn(app.said() + seen[10]![0]!.text, cells)).toBe(0);
});

it("every page loads from its own address only, and each file it loads is there", async () => {
  expect(app.pages.length).toBeGreaterThan(15);
  expect(app.pages.flatMap((p) => offOrigin(p.html, p.link, app.url))).toEqual([]);
  expect(await app.loadEverything()).toEqual([]);
});

it("step 11: each run is deleted, its folder is gone, and the samples stay", async () => {
  show(11, await app.open(`/runs/${kept}`));
  for (const id of [kept, first, bank]) {
    const list = await app.open(await app.remove(id));
    expect(list.text).toContain(`Run ${id.slice(0, 8)} was deleted.`);
    expect(existsSync(path.join(store, "runs", id))).toBe(false);
    show(11, list);
  }
  expect((await readSamples(store)).length).toBe(2);
});

// Not that each number stands in its right place: two right numbers of one step, swapped, pass.
it("docs/try-it.md: every label in it is on the page the person is on, and every number is one its step showed", async () => {
  // The document may say half the time measured here, up to three times it. With other work on the
  // machine, or on CI, a job takes longer: then a time that is too short is not looked for.
  const range = rangeFor(readings);
  const at = (list: number[]) => list.map((n) => n.toFixed(1)).join(", ");
  console.log(`TIMES ${isQuiet(readings) ? "checked both ways" : "too short is NOT checked: this machine was busy, or is CI"}. Processors at work, of ${readings.processors}: idle ${at(readings.idle)}; during ${at(readings.during)}.`);
  const timings: Record<string, Timing> = { "3": { seconds: seconds["Inspect"]!, ...range }, "5": { seconds: seconds["Apply"]!, ...range } };
  if (process.env.WALK_DUMP) await writeFile(process.env.WALK_DUMP, JSON.stringify({ seen, said: app.said(), timings }));
  const text = await readFile(path.join(REPO, "docs", "try-it.md"), "utf8");
  expect(checkTryIt(text, seen, app.said(), timings)).toEqual([]);
  // The controls: versions that say something else than this run showed.
  const others: [string, string][] = [
    ["have 12 digits", "have 10 digits"],
    ["Press **Open readiness** to see why.", "Press **Open the checks** to see why."],
    ["press **Open the review**. Change nothing yet.", "press **Start Inspect**. Change nothing yet."],
    ["**10,550 cells emptied", "**10,551 cells emptied"],
    ["This one takes about 3 minutes.", "This one takes about 10 minutes."],
    ["**The samples are not offered.** Stop", "**The samples are not offered.** You see **hidden (77)**. Stop"],
    ["20 of the remarks", "21 of the remarks"],
  ];
  // On a busy machine a short time is within the range, so these two are tried on the time a laptop takes.
  const laptop = { "3": { seconds: 8, from: 0.5, to: 3 }, "5": { seconds: 12, from: 0.5, to: 3 } };
  others.push(["Inspect takes about 10 seconds", "Inspect takes about 3 seconds"], ["Apply takes about 12 seconds", "Apply takes about 3 seconds"]);
  for (const [from, to] of others) {
    expect(text).toContain(from);
    expect(checkTryIt(text.replace(from, to), seen, app.said(), laptop), to).not.toEqual([]);
  }
});

it("Ctrl-C stops both, and a later start is quick", async () => {
  expect(await app.stop()).toBe(0);
  expect(app.said().trimEnd().endsWith("Stopped.")).toBe(true);
  const again = await timed("a later start", async () => Running.start(await freePort(), await freePort(), env));
  expect(await again.stop()).toBe(0);
});

async function firstLine(file: string): Promise<string> {
  for await (const line of createInterface({ input: createReadStream(file) })) return line.replace(/^\ufeff/, "");
  return "";
}

function* parseCsv(text: string): Generator<string[]> {
  let row: string[] = [];
  for (const [, quoted, plain, end] of text.matchAll(/(?:"((?:[^"]|"")*)"|([^",\r\n]*))(,|\r?\n|$)/g)) {
    row.push(quoted === undefined ? plain! : quoted.replaceAll('""', '"'));
    if (end !== ",") {
      yield row;
      row = [];
    }
  }
}

/** How many times a whole cell stands in the text: between tags or quotes, or as 1 to 4 words. */
function cellsIn(text: string, cells: ReadonlySet<string>): number {
  let count = 0;
  for (const part of text.split(/[<>"\\\n]+/)) {
    const words = part.trim().split(/\s+/);
    if (words.length > 4 && cells.has(part.trim())) count += 1;
    for (let i = 0; i < words.length; i += 1) for (let n = 1; n <= 4 && i + n <= words.length; n += 1) if (cells.has(words.slice(i, i + n).join(" "))) count += 1;
  }
  return count;
}
