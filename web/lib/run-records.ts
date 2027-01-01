// Readers for the small records in a run folder (0b ADR and the 2b contract). Each takes parsed
// JSON and returns a typed record with the known keys only, or null when the record is not one.
// Unknown keys are ignored (2b contract: the web must ignore keys it does not know).

import { isIsoInstant } from "@/lib/format";
import type { Job } from "@/lib/stage";

export const isRecord = (v: unknown): v is Record<string, unknown> => typeof v === "object" && v !== null && !Array.isArray(v);
const isText = (v: unknown, max = 200): v is string => typeof v === "string" && v.length <= max;
const isCount = (v: unknown): v is number => typeof v === "number" && Number.isSafeInteger(v) && v >= 0;

/** An engine code or step name: a plain token, never free text. */
const CODE = /^[A-Z][A-Z0-9_]{0,63}$/;
const STEP = /^[a-z][a-z0-9_]{0,31}$/;
const HIDDEN = /[\p{Cc}\p{Cf}\p{Cs}]/u;

const JOB_KINDS = new Set(["inspect", "apply"]);
const JOB_STATES = new Set(["running", "done", "failed", "cancelled"]);

/** job.json, with the 2b keys `step` and `rows`. `pid` is the engine's and is not read. */
export function parseJob(raw: unknown): Job | null {
  if (!isRecord(raw) || raw.schema !== 1) return null;
  if (!JOB_KINDS.has(raw.job as string) || !JOB_STATES.has(raw.state as string)) return null;
  if (raw.error_code !== null && !(isText(raw.error_code, 64) && CODE.test(raw.error_code))) return null;
  if (!isText(raw.started_at, 40) || !(raw.finished_at === null || isText(raw.finished_at, 40))) return null;
  // Absent (an engine from before 2b) reads as null. Present, it must be the right kind.
  const step = raw.step ?? null;
  const rows = raw.rows ?? null;
  if (step !== null && !(typeof step === "string" && STEP.test(step))) return null;
  if (rows !== null && !isCount(rows)) return null;
  return {
    schema: 1,
    job: raw.job as Job["job"],
    state: raw.state as Job["state"],
    error_code: raw.error_code as string | null,
    started_at: raw.started_at,
    finished_at: raw.finished_at as string | null,
    step: step as string | null,
    rows: rows as number | null,
  };
}

export interface Expired {
  expiredAt: string | null;
  /** idle_limit_minutes, or null when the record does not say. */
  idleLimitMinutes: number | null;
  /**
   * raw_deleted (2b contract, fix round 3). true: the raw file is gone. null: the deletion is in
   * progress. false: an attempt failed, or the record does not say: nothing is claimed.
   */
  rawDeleted: boolean | null;
}

/**
 * expired.json (2b contract). Its presence means the run is expired, so a record that cannot be
 * read still counts as expired, with the deletion not confirmed: the page must never offer Apply
 * on a run the engine has expired.
 */
export function parseExpired(raw: unknown): Expired {
  if (!isRecord(raw) || raw.schema !== 1) return { expiredAt: null, idleLimitMinutes: null, rawDeleted: false };
  const at = isText(raw.expired_at, 40) && isIsoInstant(raw.expired_at) ? raw.expired_at : null;
  const rawDeleted = raw.raw_deleted === true ? true : raw.raw_deleted === null ? null : false;
  const minutes = isCount(raw.idle_limit_minutes) && raw.idle_limit_minutes > 0 ? raw.idle_limit_minutes : null;
  return { expiredAt: at, idleLimitMinutes: minutes, rawDeleted };
}

export interface Sheet {
  index: number;
  name: string;
  /** Hidden in Excel (engine review, 11 Dec 2026). Still offered: the person may want it. */
  hidden: boolean;
}

/** The sheets list, from sheets.json or from the sheets route. Names are workbook metadata. */
export function parseSheetList(raw: unknown): Sheet[] | null {
  if (!Array.isArray(raw) || raw.length > 10_000) return null;
  const sheets: Sheet[] = [];
  for (const entry of raw) {
    if (!isRecord(entry) || !isCount(entry.index) || entry.index < 1 || !isText(entry.name, 256)) return null;
    // A name with a hidden or control character is not shown: the sheet goes by its number.
    const name = HIDDEN.test(entry.name) || entry.name.trim() === "" ? "" : entry.name;
    sheets.push({ index: entry.index, name, hidden: entry.hidden === true });
  }
  return sheets;
}

export function parseSheets(raw: unknown): Sheet[] | null {
  if (!isRecord(raw) || raw.schema !== 1) return null;
  return parseSheetList(raw.sheets);
}
