"use server";

import { redirect, RedirectType } from "next/navigation";
import { resolveHome } from "@/lib/server/run-store";
import { uploadRun } from "@/lib/server/upload";
import type { FieldErrors } from "@/lib/upload-rules";

/** What the form shows when the upload did not go through. Fixed sentences only. */
export type UploadProblem = { kind: "invalid"; errors: FieldErrors } | { kind: "refused"; reason: "file" | "engine_down" | "store_failed"; message: string };

/**
 * "Upload and inspect" (D45). Checks, stores and asks the engine; then opens the run page, which
 * shows whatever the engine said. Returns only when nothing was stored.
 */
export async function uploadAndInspect(data: FormData): Promise<UploadProblem> {
  const result = await uploadRun(data, { home: resolveHome(), env: process.env });
  // S6: why Inspect did not start goes with the run page, as a plain token. Never a cell value or a name.
  if (result.kind === "stored") redirect(`/runs/${result.runId}${result.problem ? `?problem=${result.problem}` : ""}`, RedirectType.push);
  return result;
}
