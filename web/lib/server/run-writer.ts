import "server-only";
import { access, mkdir, readFile, rename, rm, writeFile } from "node:fs/promises";
import path from "node:path";
import { isRunId } from "@/lib/run-id";
import { isRecord } from "@/lib/run-records";

// What the web writes in a run folder (0b ADR, 2b contract): run.json, inputs.json and raw/.
// Everything else there is the engine's. Folders are 0700 and files 0600: they are this user's.

const DIR_MODE = 0o700;
const FILE_MODE = 0o600;

/** Writes JSON so a reader never sees half a file: to a new temporary name, then renamed over. */
async function writeJsonAtomic(file: string, value: unknown): Promise<void> {
  const temp = `${file}.${process.pid}.${Date.now()}.tmp`;
  try {
    await writeFile(temp, `${JSON.stringify(value, null, 2)}\n`, { flag: "wx", mode: FILE_MODE });
    await rename(temp, file);
  } catch (error) {
    await rm(temp, { force: true });
    throw error;
  }
}

export interface NewRun {
  record: Record<string, unknown>;
  inputs: Record<string, unknown>;
  /** The raw file's name in raw/: a fixed word and the extension. Never the uploaded name. */
  rawName: string;
  bytes: Uint8Array;
}

/**
 * Creates <home>/runs/<runId>/ and writes, in this order, run.json, inputs.json and raw/<name>
 * (2b contract). The folder must not exist. If any write fails the whole folder is removed, so
 * a failed upload leaves nothing behind, and the error goes to the caller without its message.
 */
export async function createRun(home: string, runId: string, run: NewRun): Promise<void> {
  if (!isRunId(runId) || !/^upload(\.(csv|xlsx))?$/.test(run.rawName)) throw new Error("Refused.");
  const runs = path.join(home, "runs");
  const dir = path.join(runs, runId);
  await mkdir(runs, { recursive: true, mode: DIR_MODE });
  // Not recursive: an existing folder is an error, never written into.
  await mkdir(dir, { mode: DIR_MODE });
  try {
    await writeJsonAtomic(path.join(dir, "run.json"), run.record);
    await writeJsonAtomic(path.join(dir, "inputs.json"), run.inputs);
    await mkdir(path.join(dir, "raw"), { mode: DIR_MODE });
    // N3: written under a temporary name in raw/, then renamed, so the engine never finds a
    // half-written file under the name it reads. A failure removes the whole folder below.
    const final = path.join(dir, "raw", run.rawName);
    const temp = `${final}.${process.pid}.${Date.now()}.tmp`;
    await writeFile(temp, run.bytes, { flag: "wx", mode: FILE_MODE });
    await rename(temp, final);
  } catch (error) {
    await rm(dir, { recursive: true, force: true });
    throw error;
  }
}

async function readInputs(home: string, runId: string): Promise<Record<string, unknown> | null> {
  try {
    const inputs = JSON.parse(await readFile(path.join(home, "runs", runId, "inputs.json"), "utf8")) as unknown;
    return isRecord(inputs) ? inputs : null;
  } catch {
    return null;
  }
}

/** The sheet_index in a run's inputs.json: a number, null when none is set, undefined when unreadable. */
export async function readSheetIndex(home: string, runId: string): Promise<number | null | undefined> {
  if (!isRunId(runId)) return undefined;
  const inputs = await readInputs(home, runId);
  if (inputs === null) return undefined;
  const index = inputs.sheet_index;
  if (index === undefined || index === null) return null;
  return Number.isSafeInteger(index) && (index as number) >= 1 ? (index as number) : undefined;
}

/**
 * Sets sheet_index in a run's inputs.json (2b contract), keeping every other key. Written once
 * (S1): a different sheet after one is set is refused, the same sheet again changes nothing. Not
 * written once job.json exists: the engine has started, and reads inputs.json as it was.
 */
export async function setSheetIndex(home: string, runId: string, sheetIndex: number): Promise<boolean> {
  if (!isRunId(runId) || !Number.isSafeInteger(sheetIndex) || sheetIndex < 1) return false;
  const dir = path.join(home, "runs", runId);
  const inputs = await readInputs(home, runId);
  if (inputs === null) return false;
  if (inputs.sheet_index !== undefined && inputs.sheet_index !== null) return inputs.sheet_index === sheetIndex;
  // The engine refuses a sheet name and a sheet index together.
  const next: Record<string, unknown> = { ...inputs, sheet_index: sheetIndex };
  delete next.sheet_name;
  // Checked right before the write: a job that started meanwhile keeps the inputs it read.
  const jobStarted = await access(path.join(dir, "job.json")).then(
    () => true,
    () => false,
  );
  if (jobStarted) return false;
  try {
    await writeJsonAtomic(path.join(dir, "inputs.json"), next);
    return true;
  } catch {
    return false;
  }
}
