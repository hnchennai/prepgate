import { createHash } from "node:crypto";
import { mkdir, writeFile } from "node:fs/promises";
import path from "node:path";

/** Lineage lines in the engine's own form (lineage.py): keys sorted, no white space, chained. */
const canonical = (v: unknown): string =>
  Array.isArray(v)
    ? `[${v.map(canonical).join(",")}]`
    : typeof v === "object" && v !== null
      ? `{${Object.keys(v).sort().map((k) => `${JSON.stringify(k)}:${canonical((v as Record<string, unknown>)[k])}`).join(",")}}`
      : JSON.stringify(v);

export interface Event {
  step: string;
  operation: string;
  parameters: Record<string, unknown>;
}

export const deleted = (overrides: Record<string, unknown> = {}): Event => ({
  step: "raw_file",
  operation: "raw_file_deleted",
  parameters: { sha256: "a".repeat(64), size_bytes: 40_826_453, verified_absent: true, when: "end_of_apply", retention: "delete", deleted_at: "2026-12-26T16:14:38+00:00", ...overrides },
});
export const notDeleted = (reason: string, when: string | null = "after_job"): Event => ({
  step: "raw_file",
  operation: "raw_file_not_deleted",
  parameters: { reason, retention: "delete", ...(when === null ? {} : { when }) },
});
export const other = (n = 0): Event => ({ step: "pack", operation: "pack_file", parameters: { n, note: "x".repeat(200) } });

export function lineageOf(...events: Event[]): string {
  let prev = "0".repeat(64);
  return events
    .map((event, seq) => {
      const body = { ...event, seq, run_id: "f".repeat(32), column: null, rows_affected: 0, engine_version: "0.1.0", timestamp: "2026-12-26T16:14:38.089678+00:00", config_hashes: { "a.yaml": "b".repeat(64) }, prev_hash: prev };
      prev = createHash("sha256").update(canonical(body)).digest("hex");
      return `${canonical({ ...body, hash: prev })}\n`;
    })
    .join("");
}

export async function writeLineage(runDir: string, text: string) {
  await mkdir(path.join(runDir, "bundle"), { recursive: true });
  await writeFile(path.join(runDir, "bundle", "lineage.jsonl"), text);
}
