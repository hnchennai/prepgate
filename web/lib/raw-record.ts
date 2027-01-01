// What the engine's own record says became of the uploaded file (slice 5b; 0b ADR rule 19). Pure:
// takes parsed JSON, checks every field, and returns fixed kinds. Never a file name or a value.

import { formatFileSize, formatIndianNumber, isIsoInstant } from "@/lib/format";
import { isRecord, type Expired } from "@/lib/run-records";
import type { Job } from "@/lib/stage";

const WHENS = ["end_of_apply", "after_failure", "after_job", "idle_limit", "run_deleted"] as const;
export type RawWhen = (typeof WHENS)[number];
const SHA256 = /^[0-9a-f]{64}$/;
const REASON = /^[a-z][a-z_]{0,63}$/;
const ALREADY_ABSENT = "already_absent";

export type RawRecord =
  | { kind: "deleted"; sha256: string; sizeBytes: number; deletedAt: string; when: RawWhen }
  /** More than one file was deleted, so there is no one hash or size. */
  | { kind: "several"; deletedAt: string; when: RawWhen }
  /** raw/ was empty when the engine came to delete the file. */
  | { kind: "already_absent" }
  /** Another program moved the file at that moment, or raw/ itself was not there (fix round 6). */
  | { kind: "moved" | "folder_missing" }
  | { kind: "not_deleted" };

/** A deletion the engine checked, or null when any field is not what it writes. */
function deletionOf(values: Record<string, unknown>): Extract<RawRecord, { kind: "deleted" | "several" }> | null {
  const { sha256, size_bytes: size, deleted_at: at, when, verified_absent: verified } = values;
  if (verified !== true || !(WHENS as readonly unknown[]).includes(when)) return null;
  if (typeof at !== "string" || at.length > 40 || !isIsoInstant(at)) return null;
  const common = { deletedAt: at, when: when as RawWhen };
  if (sha256 === null && size === null) return { kind: "several", ...common };
  if (typeof sha256 !== "string" || !SHA256.test(sha256) || typeof size !== "number" || !Number.isSafeInteger(size) || size < 0) return null;
  return { kind: "deleted", sha256, sizeBytes: size, ...common };
}

function keptAs(reason: unknown): RawRecord | null {
  if (typeof reason !== "string" || !REASON.test(reason)) return null;
  if (reason === ALREADY_ABSENT || reason === "moved") return { kind: reason };
  return { kind: reason === "raw_folder_missing" ? "folder_missing" : "not_deleted" };
}

/**
 * One answer from the `raw_file` events of an intact lineage, oldest first, and raw_deletion.json.
 * The engine's own rule (run_delete.raw_facts): the lineage first, then the file beside it, and a
 * deletion wins over a failure, as a retry that deleted comes after the failure it repairs.
 */
export function rawRecordOf(events: readonly unknown[], beside: unknown): RawRecord | null {
  const deletions: Extract<RawRecord, { kind: "deleted" | "several" }>[] = [];
  let kept: RawRecord | null = null;
  for (const event of events) {
    if (!isRecord(event) || !isRecord(event.parameters)) continue;
    if (event.operation === "raw_file_deleted") {
      const deletion = deletionOf(event.parameters);
      if (deletion) deletions.push(deletion);
    } else if (event.operation === "raw_file_not_deleted") {
      kept = keptAs(event.parameters.reason) ?? kept;
    }
  }
  const last = deletions.at(-1);
  if (last) return deletions.length === 1 ? last : { kind: "several", deletedAt: last.deletedAt, when: last.when };
  if (isRecord(beside) && beside.schema === 1) {
    // An empty raw/ is recorded as checked gone, with this reason and no hash: nothing was deleted.
    if (beside.reason === ALREADY_ABSENT) return { kind: "already_absent" };
    const deletion = deletionOf(beside);
    if (deletion) return deletion;
    if (beside.verified_absent === false) return keptAs(beside.reason) ?? kept;
  }
  return kept;
}

/** What the run folder says beside the record. */
export interface RawState {
  job: Job | null;
  expired: Expired | null;
  hasRawFile: boolean;
  /** raw/ is there and cannot be read. */
  rawUnreadable?: boolean;
  /** job.json is there and cannot be read. */
  jobUnreadable?: boolean;
  uploaded: boolean;
}

export type RawFileView =
  | { kind: "still_there" }
  /** raw/ could not be read, so nothing is claimed, whatever a record says. */
  | { kind: "unknown" }
  | { kind: "being_deleted" }
  | { kind: "no_record" }
  | { kind: "already_absent" | "moved" | "folder_missing" }
  | { kind: "not_deleted" }
  | { kind: "deleted" | "several"; sha256: string | null; sizeBytes: number | null; deletedAt: string; /** Null when the expired section already says it. */ why: string | null };

/** Why the engine expired a run whose limit passed, with the limit its own record holds. */
export function pastLimitWords(minutes: number | null): string {
  const [count, unit] = minutes === null ? [0, ""] : minutes % 60 === 0 ? [minutes / 60, "hour"] : [minutes, "minute"];
  return `This run passed its ${unit === "" ? "time" : `${formatIndianNumber(count)}-${unit}`} limit before Apply was started.`;
}

function whyWords(when: RawWhen, { job, expired }: RawState): string | null {
  if (when === "end_of_apply") return "Apply no longer needed the file.";
  // An expired run's page gives this reason once, with the limit, above.
  if (when === "idle_limit") return expired ? null : pastLimitWords(null);
  if (when === "run_deleted") return "A person asked to delete the run.";
  const word = job?.job === "apply" ? "Apply" : "Inspect";
  if (job?.state === "failed") return `${word} failed.`;
  if (job?.state === "cancelled") return `${word} was cancelled.`;
  return "The job had ended.";
}

/**
 * What to show of the uploaded file, or null when there is nothing to say: no upload, a job
 * running (its record is still being made), or a file that waits for its next step. A regular file
 * still in raw/ is never said to be deleted, whatever a record says.
 */
export function rawFileView(state: RawState, record: RawRecord | null): RawFileView | null {
  const { job, expired } = state;
  // Its record is still being made, or it is not known whether it is.
  if (job?.state === "running" || state.jobUnreadable) return null;
  if (state.rawUnreadable) return { kind: "unknown" };
  if (!state.uploaded && job === null && expired === null && record === null) return null;
  if (state.hasRawFile) {
    const waits = expired === null && (job === null || (job.job === "inspect" && job.state === "done"));
    return waits ? null : { kind: "still_there" };
  }
  if (record === null) return { kind: expired?.rawDeleted === null ? "being_deleted" : "no_record" };
  if (record.kind !== "deleted" && record.kind !== "several") return { kind: record.kind };
  const one = record.kind === "deleted" ? record : null;
  return { kind: record.kind, sha256: one?.sha256 ?? null, sizeBytes: one?.sizeBytes ?? null, deletedAt: record.deletedAt, why: whyWords(record.when, state) };
}

export const RAW_SENTENCES: Record<RawFileView["kind"], string> = {
  deleted: "The uploaded file was deleted, and the engine checked it is gone.",
  several: "This run held more than one file. All were deleted, and the engine checked they are gone. No single hash is shown.",
  still_there: "The uploaded file is still in this run's folder. The engine tries to delete it each minute while it is running. If this stays, check the run folder and delete the file by hand.",
  unknown: "The folder of the uploaded file could not be read, so whether the file is still there is not known. Check that PrepGate can open the run folder, then reload the page.",
  being_deleted: "The deletion is not confirmed yet. Reload the page to check.",
  already_absent: "The uploaded file was already gone when the engine came to delete it, so its hash and size are not known.",
  moved: "The engine could not confirm that the uploaded file was deleted. Another program moved it or gave it a second name at that moment, or this disk cannot confirm a deletion. Look for the file on this computer. If it is there, delete it by hand.",
  folder_missing: "The folder that held the uploaded file was not in this run's folder when the engine came to delete it, so the file was not deleted. If the folder is put back, the engine deletes the file. If not, look for the file on this computer and delete it by hand.",
  not_deleted: "The uploaded file is no longer in this run's folder, and the engine's record says it did not delete it.",
  no_record: "The uploaded file is no longer in this run's folder. No record of its deletion could be read.",
};

/** "38.9 MB (4,08,26,453 bytes)", or the bytes alone for a small file. */
export function sizeWords(bytes: number): string {
  const short = formatFileSize(bytes);
  return bytes < 1024 ? short : `${short} (${formatIndianNumber(bytes)} bytes)`;
}
