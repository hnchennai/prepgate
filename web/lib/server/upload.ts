import "server-only";
import { randomUUID } from "node:crypto";
import { isRunId } from "@/lib/run-id";
import { isRecord, parseSheetList } from "@/lib/run-records";
import { isSampleWord, SAMPLES } from "@/lib/samples";
import { checkRunForm, fileRefusal, MAX_UPLOAD_BYTES, readRunForm, type FieldErrors } from "@/lib/upload-rules";
import { engineCode, getEngineStatus, postEngine, SHEETS_TIMEOUT_MS } from "./engine";
import { readRunState } from "./run-store";
import { createRun, readSheetIndex, setSheetIndex } from "./run-writer";
import { readSampleBytes } from "./samples";

type Env = Readonly<Record<string, string | undefined>>;

// "Upload and inspect" on the server (D45, 2b contract). The web never reads the file's contents:
// it checks the size, stores the bytes, and asks the engine.

export interface UploadDeps {
  home: string;
  env: Env;
  now?: () => Date;
  newRunId?: () => string;
  /** How long a run-route call to the engine may take. Ten seconds unless a test says less. */
  postTimeoutMs?: number;
}

export type UploadResult =
  | { kind: "invalid"; errors: FieldErrors }
  /** Nothing was stored. The message is a fixed sentence. */
  | { kind: "refused"; reason: "file" | "engine_down" | "store_failed"; message: string }
  /**
   * Stored. `problem`, when there, is why Inspect did not start: an engine code, or WEB_ENGINE_DOWN
   * or WEB_NO_ANSWER. A plain token, carried to the run page, which shows its sentence (S6).
   */
  | { kind: "stored"; runId: string; problem?: string };

export type ContinueResult =
  | { kind: "started" }
  | { kind: "needs_sheet" }
  /** The engine refused the file at the sheets call. It failed the run in job.json. */
  | { kind: "refused_file" }
  | { kind: "engine_down" }
  /** The engine did not answer in time. It may have acted: the outcome is not known (S2). */
  | { kind: "no_answer" }
  /** The run expired at its idle limit before the press reached the engine (engine 2b-1). */
  | { kind: "expired" }
  /** The engine answered with a refusal. The code is a plain token, mapped to words by the page. */
  | { kind: "engine_error"; code: string }
  /** The run cannot go on from here: unknown, no file, a job already, or a sheet it does not have. */
  | { kind: "not_ready" };

const ENGINE_DOWN = "The engine is not running, so nothing was stored. Start it, then upload again.";
const STORE_FAILED = "The file could not be stored. Nothing was stored. Check the disk has room, then upload again.";

const SAMPLE_NOT_KNOWN = "That sample file is not known. Nothing was stored. Reload the page and choose again.";
const SAMPLE_AND_FILE = "Choose a sample file or a file of your own, not both. Nothing was stored.";
const SAMPLE_NOT_READY = "The sample file is missing or was changed. Nothing was stored. Stop PrepGate and start it again: it makes the sample files again.";

/** ISO 8601 in UTC with an offset and whole seconds, as the engine writes times (ADR rule 12). */
function utcStamp(date: Date): string {
  return `${date.toISOString().slice(0, 19)}+00:00`;
}

/** The raw file's name: by the upload's extension only. The engine reads the bytes, not the name. */
function rawName(uploaded: string): string {
  const lower = uploaded.toLowerCase();
  if (lower.endsWith(".xlsx")) return "upload.xlsx";
  if (lower.endsWith(".csv")) return "upload.csv";
  return "upload";
}

export async function uploadRun(data: FormData, deps: UploadDeps): Promise<UploadResult> {
  const entry = data.get("file");
  // An input with no file chosen still posts an empty, unnamed file.
  const file = entry instanceof File && !(entry.name === "" && entry.size === 0) ? entry : null;
  // T3: over the cap is refused before anything else happens, the engine not even asked.
  if (file !== null && file.size > MAX_UPLOAD_BYTES) return { kind: "refused", reason: "file", message: fileRefusal(file.size)! };
  // D75: a sample is named by one word of a closed list. The path is made here, never sent.
  const words = data.getAll("sample");
  const word = words[0] ?? null;
  if (words.length > 1 || (word !== null && !isSampleWord(word))) return { kind: "refused", reason: "file", message: SAMPLE_NOT_KNOWN };
  if (word !== null && file !== null) return { kind: "refused", reason: "file", message: SAMPLE_AND_FILE };

  const checked = checkRunForm(readRunForm(data));
  const errors: FieldErrors = checked.ok ? {} : { ...checked.errors };
  const fileProblem = word !== null ? null : fileRefusal(file?.size ?? null);
  if (fileProblem !== null) errors.file = fileProblem;
  if (!checked.ok || fileProblem !== null) return { kind: "invalid", errors };
  const details = checked.value;

  // The engine is asked before anything is written: an upload it cannot inspect is not stored.
  if (!(await getEngineStatus(deps.env)).running) return { kind: "refused", reason: "engine_down", message: ENGINE_DOWN };

  // From here on a sample is an upload like any other: the same record, the same raw/ name, the
  // same deletion after Apply. The caps held when it was read, and only a copy is taken.
  let bytes: Uint8Array;
  if (word !== null) {
    const sample = await readSampleBytes(deps.home, word);
    if (sample === null) return { kind: "refused", reason: "file", message: SAMPLE_NOT_READY };
    bytes = sample;
  } else bytes = new Uint8Array(await file!.arrayBuffer());

  const runId = (deps.newRunId ?? (() => randomUUID().replaceAll("-", "")))();
  if (!isRunId(runId)) return { kind: "refused", reason: "store_failed", message: STORE_FAILED };
  const inputs: Record<string, unknown> = {
    as_of_date: details.asOf,
    dataset_name: details.datasetName,
    source_system: details.sourceSystem,
    owner: details.owner,
    use_cases: details.useCases,
    // D51: what the person said about the data. The pack says so too.
    synthetic: details.synthetic,
  };
  if (details.outcome) {
    inputs.outcome_column = details.outcome.column;
    inputs.outcome_meaning = details.outcome.meaning;
  }
  // D53: optional. Left out when blank, and the pack then prints "not given".
  if (details.purpose !== null) inputs.purpose = details.purpose;
  if (details.retention !== null) inputs.retention = details.retention;
  try {
    await createRun(deps.home, runId, {
      record: {
        schema: 1,
        run_id: runId,
        created_at: utcStamp((deps.now ?? (() => new Date()))()),
        dataset_name: details.datasetName,
        source_system: details.sourceSystem,
        owner: details.owner,
        as_of: details.asOf,
      },
      inputs,
      rawName: rawName(word !== null ? SAMPLES[word].file : file!.name),
      bytes,
    });
  } catch {
    // The error is not passed on: its message names paths.
    return { kind: "refused", reason: "store_failed", message: STORE_FAILED };
  }

  // Stored. The run page shows what the engine said: from the run's records, or by the problem token.
  const next = await continueRun(runId, null, deps);
  const problem = next.kind === "engine_down" ? "WEB_ENGINE_DOWN" : next.kind === "no_answer" ? "WEB_NO_ANSWER" : next.kind === "engine_error" ? next.code : null;
  return problem === null ? { kind: "stored", runId } : { kind: "stored", runId, problem };
}

/**
 * One continueRun at a time per run, in this server process (S1). The web app is one process on
 * this laptop, so two tabs pressing at once are put in line here, and the second sees what the
 * first wrote.
 */
const inLine = new Map<string, Promise<unknown>>();
function oneAtATime<T>(runId: string, work: () => Promise<T>): Promise<T> {
  const before = inLine.get(runId) ?? Promise.resolve();
  const mine = before.then(work, work);
  const tail = mine.catch(() => undefined);
  inLine.set(runId, tail);
  void tail.then(() => {
    if (inLine.get(runId) === tail) inLine.delete(runId);
  });
  return mine;
}

/**
 * The engine refuses Inspect and sheets on an expired run with 409 HTTP_CONFLICT, the code it uses
 * for a busy run too (2b-1). So a 409 is read with the run's records: expired.json says which.
 */
async function refusal(runId: string, status: number, body: Record<string, unknown> | null, deps: UploadDeps): Promise<ContinueResult> {
  const code = engineCode(body);
  if (status === 409 && code === "HTTP_CONFLICT") {
    const after = await readRunState(deps.home, runId);
    if (after.kind === "found" && after.state.expired !== null) return { kind: "expired" };
  }
  return { kind: "engine_error", code };
}

function notReached(answer: { why: "refused" | "timed_out" | "dropped" }): ContinueResult {
  return answer.why === "timed_out" ? { kind: "no_answer" } : { kind: "engine_down" };
}

/**
 * Takes a stored run on to Inspect (D45). With no sheet given: asks the engine for the sheets
 * once, stops if there is more than one, else starts Inspect. With a sheet: writes sheet_index
 * into inputs.json once (S1), then starts Inspect. A run with a job already is left alone, and a
 * sheet other than the one written is refused.
 */
export function continueRun(runId: string, sheetIndex: number | null, deps: UploadDeps): Promise<ContinueResult> {
  if (!isRunId(runId)) return Promise.resolve({ kind: "not_ready" });
  return oneAtATime(runId, () => continueInLine(runId, sheetIndex, deps));
}

async function continueInLine(runId: string, sheetIndex: number | null, deps: UploadDeps): Promise<ContinueResult> {
  const lookup = await readRunState(deps.home, runId);
  if (lookup.kind !== "found") return { kind: "not_ready" };
  const { state } = lookup;
  if (sheetIndex !== null) {
    const written = await readSheetIndex(deps.home, runId);
    if (written === undefined || (written !== null && written !== sheetIndex)) return { kind: "not_ready" };
  }
  if (state.job !== null) return { kind: "started" };
  if (state.expired !== null) return { kind: "expired" };
  if (!state.hasRawFile) return { kind: "not_ready" };
  const timeout = { timeoutMs: deps.postTimeoutMs };

  if (sheetIndex !== null) {
    if (!state.sheets?.some((s) => s.index === sheetIndex)) return { kind: "not_ready" };
    if (!(await setSheetIndex(deps.home, runId, sheetIndex))) return { kind: "not_ready" };
  } else {
    let sheets = state.sheets;
    if (sheets === null) {
      const answer = await postEngine(`/runs/${runId}/sheets`, deps.env, { timeoutMs: deps.postTimeoutMs ?? SHEETS_TIMEOUT_MS });
      if (!answer.reached) return notReached(answer);
      if (answer.status === 422) return { kind: "refused_file" };
      if (answer.status !== 200) return refusal(runId, answer.status, answer.body, deps);
      sheets = isRecord(answer.body) ? parseSheetList(answer.body.sheets) : null;
      if (sheets === null) return { kind: "engine_error", code: "UNEXPECTED_ERROR" };
    }
    if (sheets.length > 1) return { kind: "needs_sheet" };
  }

  const answer = await postEngine(`/runs/${runId}/inspect`, deps.env, timeout);
  if (!answer.reached) return notReached(answer);
  if (answer.status === 202) return { kind: "started" };
  return refusal(runId, answer.status, answer.body, deps);
}

/** Asks the engine to cancel the run's job (0b ADR). 202, or 409 when nothing is running. */
export async function cancelRun(
  runId: string,
  deps: UploadDeps,
): Promise<{ kind: "asked" } | { kind: "engine_down" } | { kind: "no_answer" } | { kind: "engine_error"; code: string } | { kind: "not_ready" }> {
  const lookup = await readRunState(deps.home, runId);
  if (lookup.kind !== "found" || lookup.state.job?.state !== "running") return { kind: "not_ready" };
  const answer = await postEngine(`/runs/${runId}/cancel`, deps.env, { timeoutMs: deps.postTimeoutMs });
  if (!answer.reached) return answer.why === "timed_out" ? { kind: "no_answer" } : { kind: "engine_down" };
  // 409: the job ended on its own meanwhile. The page shows how it ended.
  if (answer.status === 202 || answer.status === 409) return { kind: "asked" };
  return { kind: "engine_error", code: engineCode(answer.body) };
}
