// What a person gives at upload (spec AC 3, D45) and the limits it is held to. Shared by the
// browser, which checks before it sends anything, and the server, which checks again before
// it writes anything. The limits are the engine's: tests/unit/upload-rules.test.ts holds them
// to config/ingest/ingest.yaml and run_inputs.py.

import { isIsoDate } from "@/lib/format";
import { holdsBannedWord } from "@/lib/wording";

/** 50 MB, config/ingest/ingest.yaml caps.max_bytes (spec section 4). */
export const MAX_UPLOAD_BYTES = 52_428_800;
/** A whole upload request: the file and its form fields. 51 MB, next.config.ts. */
export const MAX_REQUEST_BYTES = MAX_UPLOAD_BYTES + 1024 * 1024;
/** Dataset name, source system, owner, purpose and retention (run_inputs.max_text_chars). */
export const MAX_TEXT_CHARS = 120;
/** A column name given by a person (run_inputs.py MAX_NAME_CHARS). */
export const MAX_OUTCOME_COLUMN_CHARS = 256;

/** The three use cases (config/ingest/ingest.yaml), titled as config/readiness names them. */
export const USE_CASES = [
  { id: "credit_model", label: "Credit model" },
  { id: "rag_llm", label: "RAG and LLM context" },
  { id: "collections_bot", label: "Collections bot" },
] as const;

/** What the outcome column records (config/ingest/ingest.yaml outcome_meanings). */
export const OUTCOME_MEANINGS = [
  { id: "converted", label: "Converted" },
  { id: "churned", label: "Churned" },
  { id: "topped_up", label: "Topped up" },
  { id: "defaulted", label: "Defaulted" },
  { id: "other", label: "Other" },
] as const;

export type UseCaseId = (typeof USE_CASES)[number]["id"];
export type OutcomeMeaningId = (typeof OUTCOME_MEANINGS)[number]["id"];

/** The form as typed. Every field is text; nothing is checked yet. */
export interface RunForm {
  datasetName: string;
  sourceSystem: string;
  owner: string;
  asOf: string;
  useCases: string[];
  outcomeColumn: string;
  outcomeMeaning: string;
  /** D53: optional. */
  purpose: string;
  retention: string;
  /** D51: the "This file is synthetic test data" box. */
  synthetic: boolean;
}

export interface RunDetails {
  datasetName: string;
  sourceSystem: string;
  owner: string;
  asOf: string;
  useCases: UseCaseId[];
  outcome: { column: string; meaning: OutcomeMeaningId } | null;
  purpose: string | null;
  retention: string | null;
  synthetic: boolean;
}

export type FieldName = Exclude<keyof RunForm, "synthetic"> | "file";
export type FieldErrors = Partial<Record<FieldName, string>>;

// A control or format character (a tab, a soft hyphen, a zero-width space). The engine refuses
// them in run inputs, and a format character can hide a word from the word check.
const HIDDEN = /[\p{Cc}\p{Cf}\p{Cs}]/u;

const USE_CASE_IDS = new Set<string>(USE_CASES.map((u) => u.id));
const MEANING_IDS = new Set<string>(OUTCOME_MEANINGS.map((m) => m.id));

function text(value: string, limit: number, missing: string): { value: string } | { error: string } {
  const trimmed = value.trim();
  if (trimmed === "") return { error: missing };
  if (HIDDEN.test(trimmed)) return { error: "Remove the hidden or control characters." };
  if (trimmed.length > limit) return { error: `Use ${limit} characters or fewer.` };
  if (holdsBannedWord(trimmed)) return { error: "Use other words. A pre-flight check cannot make that claim." };
  return { value: trimmed };
}

export function checkRunForm(form: RunForm): { ok: true; value: RunDetails } | { ok: false; errors: FieldErrors } {
  const errors: FieldErrors = {};
  const pick = (field: FieldName, result: { value: string } | { error: string }) => {
    if ("error" in result) {
      errors[field] = result.error;
      return "";
    }
    return result.value;
  };

  const datasetName = pick("datasetName", text(form.datasetName, MAX_TEXT_CHARS, "Give the dataset a name."));
  const sourceSystem = pick("sourceSystem", text(form.sourceSystem, MAX_TEXT_CHARS, "Name the source system."));
  const owner = pick("owner", text(form.owner, MAX_TEXT_CHARS, "Name the data owner."));
  // D53: purpose and retention may be left empty. Typed, they meet the same rules.
  const optional = (field: "purpose" | "retention") => (form[field].trim() === "" ? null : pick(field, text(form[field], MAX_TEXT_CHARS, "")));
  const purpose = optional("purpose");
  const retention = optional("retention");
  const asOf = form.asOf.trim();
  if (!isIsoDate(asOf)) errors.asOf = "Give the as-of date.";

  if (form.useCases.length === 0) errors.useCases = "Pick at least one use case.";
  else if (new Set(form.useCases).size !== form.useCases.length || !form.useCases.every((u) => USE_CASE_IDS.has(u))) {
    errors.useCases = "Pick from the use cases listed.";
  }

  // A meaning needs a column, and a column needs a meaning (run_inputs.py).
  let outcome: RunDetails["outcome"] = null;
  const column = form.outcomeColumn.trim();
  const meaning = form.outcomeMeaning.trim();
  if (column === "" && meaning !== "") {
    errors.outcomeColumn = "Name the outcome column, or leave its meaning empty.";
  } else if (column !== "") {
    if (HIDDEN.test(column)) errors.outcomeColumn = "Remove the hidden or control characters.";
    else if (column.length > MAX_OUTCOME_COLUMN_CHARS) errors.outcomeColumn = `Use ${MAX_OUTCOME_COLUMN_CHARS} characters or fewer.`;
    if (!MEANING_IDS.has(meaning)) errors.outcomeMeaning = "Say what the outcome column means.";
    else outcome = { column, meaning: meaning as OutcomeMeaningId };
  }

  if (Object.keys(errors).length > 0) return { ok: false, errors };
  return { ok: true, value: { datasetName, sourceSystem, owner, asOf, useCases: form.useCases as UseCaseId[], outcome, purpose, retention, synthetic: form.synthetic } };
}

const MB = 1024 * 1024;

/**
 * Why a file of this size cannot be uploaded, or null when it can (T3, scenario 9). The size is
 * rounded up to a tenth, so a file just over the cap never reads as 50.0 MB.
 */
export function fileRefusal(size: number | null): string | null {
  if (size === null) return "Choose a CSV or XLSX file.";
  if (size === 0) return "This file is empty. Nothing was stored.";
  if (size > MAX_UPLOAD_BYTES) {
    const tenths = Math.ceil((size / MB) * 10) / 10;
    return `This file is ${tenths.toFixed(1)} MB. The limit is ${MAX_UPLOAD_BYTES / MB} MB. Nothing was stored.`;
  }
  return null;
}

/** The form's fields from posted form data. Anything missing reads as empty. */
export function readRunForm(data: FormData): RunForm {
  const field = (name: string) => {
    const value = data.get(name);
    return typeof value === "string" ? value : "";
  };
  return {
    datasetName: field("dataset_name"),
    sourceSystem: field("source_system"),
    owner: field("owner"),
    asOf: field("as_of"),
    useCases: data.getAll("use_cases").filter((v): v is string => typeof v === "string"),
    outcomeColumn: field("outcome_column"),
    outcomeMeaning: field("outcome_meaning"),
    purpose: field("purpose"),
    retention: field("retention"),
    // A ticked box posts its value. An unticked one posts nothing.
    synthetic: data.get("synthetic") === "yes",
  };
}
