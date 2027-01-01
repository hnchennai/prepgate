import "server-only";
import { constants, type Dirent } from "node:fs";
import { lstat, open, readdir } from "node:fs/promises";
import path from "node:path";
import { isIsoDate, isIsoInstant } from "@/lib/format";
import { isRunId } from "@/lib/run-id";
import { parseScores, type ScoresRead } from "@/lib/readiness-view";
import { parseExpired, parseJob, parseSheets, type Expired, type Sheet } from "@/lib/run-records";
import { deriveStage, type Job, type Stage } from "@/lib/stage";

type Env = Readonly<Record<string, string | undefined>>;

// The local run store (0b contract, spec D31). Read only, from the server only.
// A run folder is <home>/runs/<run_id>/ with run.json (web), job.json and bundle/ (engine).

const MAX_RECORD_BYTES = 64 * 1024;
// Bundle files the pages read (profile.json, findings.json, columns.json). A 1,000-column file
// writes a few MB; this is well above that and still a bound.
const MAX_BUNDLE_BYTES = 32 * 1024 * 1024;
// scores.json (slice 4b). Measured on 24 Dec 2026: a 1,000-column synthetic tape scored for all
// three use cases writes 1,277,743 bytes; the 42-column demo tape writes 148,258. The cap is
// about six times the large case. A file over it is not read at all.
export const MAX_SCORES_BYTES = 8 * 1024 * 1024;
// Run folders read at once. A store with many runs must not open hundreds of files together.
const READ_CONCURRENCY = 16;

export interface RunSummary {
  runId: string;
  datasetName: string;
  createdAt: string;
  stage: Stage;
}

export interface RunDetail extends RunSummary {
  sourceSystem: string;
  owner: string;
  asOf: string;
}

/**
 * run.json is there but bad. `jobMayRun`: job.json says a job runs, or cannot be read either, so
 * nothing that needs an idle run may be offered (fix round 1 of 5b, item 3).
 */
type Unreadable = { kind: "unreadable"; jobMayRun: boolean };

/** found: a good record. missing: no such run, or no run.json yet. */
export type RunLookup = { kind: "found"; run: RunDetail } | { kind: "missing" } | Unreadable;

export interface RunList {
  runs: RunSummary[];
  /** run.json files that could not be read or did not hold a valid record. */
  unreadable: number;
}

/**
 * PREPGATE_HOME, or <repo>/.local/prepgate beside web/. Set it as an absolute path: the engine
 * refuses a relative one. A relative value is still read from web/ here, so the page does not break.
 */
export function resolveHome(env: Env = process.env, webDir: string = process.cwd()): string {
  const configured = env.PREPGATE_HOME?.trim();
  if (configured) return path.resolve(webDir, configured);
  return path.resolve(webDir, "..", ".local", "prepgate");
}

/** Runs fn over items with at most `limit` calls in flight. Results keep the items' order. */
export async function mapWithLimit<T, R>(items: readonly T[], limit: number, fn: (item: T) => Promise<R>): Promise<R[]> {
  const results = new Array<R>(items.length);
  let next = 0;
  async function worker() {
    while (next < items.length) {
      const i = next++;
      results[i] = await fn(items[i]!);
    }
  }
  await Promise.all(Array.from({ length: Math.min(limit, items.length) }, worker));
  return results;
}

/** ok: parsed JSON. missing: nothing is there. unreadable: something is, but not a small JSON file. */
export type RecordRead = { kind: "ok"; value: unknown } | { kind: "missing" } | { kind: "unreadable" };

/**
 * One read of a small JSON file. It is opened once, a link refused and a named pipe not waited for,
 * and all that is checked is checked on the open file. The engine replaces a record by moving a new
 * file over it, so a size taken from the name before the open can be the old file's.
 */
async function readRecordOnce(file: string, max: number): Promise<RecordRead> {
  try {
    const handle = await open(file, constants.O_RDONLY | constants.O_NOFOLLOW | constants.O_NONBLOCK);
    try {
      const info = await handle.stat();
      if (!info.isFile() || info.size > max) return { kind: "unreadable" };
      const buffer = Buffer.alloc(info.size + 1);
      const { bytesRead } = await handle.read(buffer, 0, buffer.length, 0);
      if (bytesRead !== info.size) return { kind: "unreadable" };
      return { kind: "ok", value: JSON.parse(buffer.subarray(0, bytesRead).toString("utf8")) as unknown };
    } finally {
      await handle.close();
    }
  } catch (error) {
    // Never pass on the error: a parse error message can quote the file's text.
    return { kind: (error as NodeJS.ErrnoException)?.code === "ENOENT" ? "missing" : "unreadable" };
  }
}

/** A small record in a run folder or beside it. Read a second time when the first did not work. */
export async function readRecord(file: string, max = MAX_RECORD_BYTES): Promise<RecordRead> {
  const first = await readRecordOnce(file, max);
  return first.kind === "unreadable" ? readRecordOnce(file, max) : first;
}

/** The record's JSON, or undefined for anything else: missing, a folder, a link, too big, not JSON. */
export async function readSmallJson(file: string, max = MAX_RECORD_BYTES): Promise<unknown> {
  const read = await readRecord(file, max);
  return read.kind === "ok" ? read.value : undefined;
}

const isRecord = (v: unknown): v is Record<string, unknown> => typeof v === "object" && v !== null && !Array.isArray(v);
const isText = (v: unknown, max = 200): v is string => typeof v === "string" && v.length <= max;

function parseRunRecord(runId: string, raw: unknown): Omit<RunDetail, "stage"> | null {
  if (!isRecord(raw) || raw.schema !== 1 || raw.run_id !== runId) return null;
  const { created_at, dataset_name, source_system, owner, as_of } = raw;
  if (!isText(created_at, 40) || !isIsoInstant(created_at)) return null;
  if (!isText(dataset_name) || dataset_name.trim() === "") return null;
  if (!isText(source_system) || !isText(owner)) return null;
  if (!isText(as_of, 10) || !isIsoDate(as_of)) return null;
  return { runId, createdAt: created_at, datasetName: dataset_name, sourceSystem: source_system, owner, asOf: as_of };
}

/**
 * Regular files in a folder, null when the folder is not there, "unreadable" when it is and cannot
 * be looked in: that is never taken for an empty folder. Links are not files.
 */
async function fileNames(dir: string): Promise<string[] | null | "unreadable"> {
  try {
    const entries = await readdir(dir, { withFileTypes: true });
    return entries.filter((e) => e.isFile()).map((e) => e.name);
  } catch (error) {
    return (error as NodeJS.ErrnoException)?.code === "ENOENT" ? null : "unreadable";
  }
}

/** Everything in a run folder the run page reads (2b contract), beside run.json. */
export interface RunFiles {
  job: Job | null;
  /** job.json is there and is not a job record: what the run is doing is not known. */
  jobUnreadable: boolean;
  expired: Expired | null;
  sheets: Sheet[] | null;
  /** sheet_index from inputs.json, when it is a whole number from 1. Nothing else is read there. */
  chosenSheet: number | null;
  hasRawFile: boolean;
  /** raw/ is there and cannot be read: whether the upload is still in it is not known. */
  rawUnreadable: boolean;
  /** raw/ is there: the web stored an upload, whatever the engine has done to it since. */
  uploaded: boolean;
  bundleFiles: string[];
}

function chosenSheetOf(inputs: unknown): number | null {
  if (typeof inputs !== "object" || inputs === null || Array.isArray(inputs)) return null;
  const index = (inputs as Record<string, unknown>).sheet_index;
  return typeof index === "number" && Number.isSafeInteger(index) && index >= 1 ? index : null;
}

/** job.json, or that it is there and cannot be read. A record off its shape is not readable either. */
async function readJob(runDir: string): Promise<{ job: Job | null; jobUnreadable: boolean }> {
  const read = await readRecord(path.join(runDir, "job.json"));
  const job = read.kind === "ok" ? parseJob(read.value) : null;
  return { job, jobUnreadable: job === null && read.kind !== "missing" };
}

async function readRunFiles(runDir: string): Promise<RunFiles> {
  const [{ job, jobUnreadable }, expired, sheets, chosenSheet, rawFiles, bundleFiles] = await Promise.all([
    readJob(runDir),
    readRecord(path.join(runDir, "expired.json")),
    readSmallJson(path.join(runDir, "sheets.json"), 4 * 1024 * 1024).then(parseSheets),
    readSmallJson(path.join(runDir, "inputs.json")).then(chosenSheetOf),
    fileNames(path.join(runDir, "raw")),
    fileNames(path.join(runDir, "bundle")),
  ]);
  return {
    job,
    jobUnreadable,
    // Its presence is what counts (2b contract), even when it cannot be read.
    expired: expired.kind === "missing" ? null : parseExpired(expired.kind === "ok" ? expired.value : undefined),
    sheets,
    chosenSheet,
    hasRawFile: Array.isArray(rawFiles) && rawFiles.length > 0,
    rawUnreadable: rawFiles === "unreadable",
    uploaded: rawFiles !== null,
    bundleFiles: Array.isArray(bundleFiles) ? bundleFiles : [],
  };
}

function stageOf(files: RunFiles): Stage {
  return deriveStage({
    hasRawFile: files.hasRawFile,
    job: files.job,
    jobUnreadable: files.jobUnreadable,
    bundleFiles: files.bundleFiles,
    expired: files.expired !== null,
    uploaded: files.uploaded,
  });
}

/** Reads one run folder whose name is already a valid run id. */
async function readRunFolder(runsDir: string, runId: string): Promise<RunLookup> {
  const state = await readRunStateFolder(runsDir, runId);
  return state.kind === "found" ? { kind: "found", run: state.state.run } : state;
}

async function readRunStateFolder(runsDir: string, runId: string): Promise<RunStateLookup> {
  const runDir = path.join(runsDir, runId);
  const recordFile = path.join(runDir, "run.json");
  const read = await readRecord(recordFile);
  // No run.json yet: a run still being created. Not a run, and not an unreadable one.
  if (read.kind === "missing") return { kind: "missing" };
  const record = parseRunRecord(runId, read.kind === "ok" ? read.value : undefined);
  if (!record) {
    const { job, jobUnreadable } = await readJob(runDir);
    return { kind: "unreadable", jobMayRun: jobUnreadable || job?.state === "running" };
  }
  const files = await readRunFiles(runDir);
  return { kind: "found", state: { ...files, run: { ...record, stage: stageOf(files) } } };
}

export interface RunState extends RunFiles {
  run: RunDetail;
}

export type RunStateLookup = { kind: "found"; state: RunState } | { kind: "missing" } | Unreadable;

const newestFirst = (a: RunSummary, b: RunSummary) =>
  Date.parse(b.createdAt) - Date.parse(a.createdAt) || a.runId.localeCompare(b.runId);

export async function listRuns(home: string): Promise<RunList> {
  const runsDir = path.join(home, "runs");
  let entries: Dirent[];
  try {
    entries = await readdir(runsDir, { withFileTypes: true });
  } catch {
    return { runs: [], unreadable: 0 };
  }
  // Only real folders named as run ids. A link, a file or any other name is not a run.
  const ids = entries.filter((e) => e.isDirectory() && isRunId(e.name)).map((e) => e.name);
  const results = await mapWithLimit(ids, READ_CONCURRENCY, (id) => readRunFolder(runsDir, id));
  const runs: RunSummary[] = [];
  let unreadable = 0;
  for (const result of results) {
    if (result.kind === "unreadable") unreadable++;
    if (result.kind !== "found") continue;
    const { runId, datasetName, createdAt, stage } = result.run;
    runs.push({ runId, datasetName, createdAt, stage });
  }
  return { runs: runs.sort(newestFirst), unreadable };
}

/** True when <home>/runs/<runId> is a real folder and the id is valid. Checked before any path is used. */
async function isRunFolder(home: string, runId: string): Promise<boolean> {
  if (!isRunId(runId)) return false;
  try {
    return (await lstat(path.join(home, "runs", runId))).isDirectory();
  } catch {
    return false;
  }
}

/** One run. Missing when the id is invalid or unknown; unreadable when its record is bad. */
export async function readRun(home: string, runId: string): Promise<RunLookup> {
  // The id is checked before any path is built from it.
  if (!(await isRunFolder(home, runId))) return { kind: "missing" };
  return readRunFolder(path.join(home, "runs"), runId);
}

/** One run with every record the run page reads. */
export async function readRunState(home: string, runId: string): Promise<RunStateLookup> {
  if (!(await isRunFolder(home, runId))) return { kind: "missing" };
  return readRunStateFolder(path.join(home, "runs"), runId);
}

/**
 * A JSON file of a run's bundle, parsed, or undefined when it is not there or not readable. The
 * name is one of a fixed list, never from a request. Only the engine writes bundle/.
 */
export async function readBundleJson(home: string, runId: string, name: "profile.json" | "findings.json" | "columns.json"): Promise<unknown> {
  if (!(await isRunFolder(home, runId))) return undefined;
  return readSmallJson(path.join(home, "runs", runId, "bundle", name), MAX_BUNDLE_BYTES);
}

/**
 * bundle/scores.json (slice 4b): missing when it is not there; unreadable when it is there but is
 * not a regular file, is over MAX_SCORES_BYTES, is not JSON, or is not a scores file. Never a
 * partial read, and never an error text: a parse error can quote the file.
 */
export async function readScores(home: string, runId: string, max = MAX_SCORES_BYTES): Promise<ScoresRead> {
  if (!(await isRunFolder(home, runId))) return { kind: "missing" };
  const read = await readRecord(path.join(home, "runs", runId, "bundle", "scores.json"), max);
  if (read.kind === "missing") return { kind: "missing" };
  const parsed = parseScores(read.kind === "ok" ? read.value : undefined);
  return parsed === null ? { kind: "unreadable" } : { kind: "ok", scores: parsed };
}
