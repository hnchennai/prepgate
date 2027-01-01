import "server-only";
import { connection } from "next/server";
import { cache } from "react";
import { parseColumnNames, parseColumnsPii, parseFindings, parseProfile, type ColumnName, type ColumnPii, type Findings, type Profile } from "@/lib/inspect-view";
import type { ScoresRead } from "@/lib/readiness-view";
import { readCatalogue, type CatalogueEntry } from "./catalogue";
import { readRoles, type Role } from "./dictionary";
import { readDownloads } from "./downloads";
import { readRawRecord } from "./raw-record";
import { readDeletedRun, readUnfinishedDeletes } from "./run-delete";
import { readReview, type ReviewRead } from "./review";
import { readNeedsFor, type ConfigNeeds } from "./readiness-config";
import { rawFileView, type RawFileView } from "@/lib/raw-record";
import { readSamples } from "./samples";
import { listRuns, readBundleJson, readRun, readRunState, readScores, resolveHome, type RunState } from "./run-store";

// Page-facing reads. connection() keeps them out of the build: the run store is read per request.

export async function loadRuns() {
  await connection();
  return listRuns(resolveHome());
}

/** The sample files the upload page offers (slice 6, D75). Empty when they are not there. */
export async function loadSamples() {
  await connection();
  return readSamples(resolveHome());
}

/** What the runs list says of a run just deleted, from the engine's record. The id is from the address. */
export async function loadDeletedRun(runId: unknown) {
  await connection();
  return readDeletedRun(resolveHome(), runId);
}

/** Every delete that has not ended, for the runs list (fix round 1 of 5b, item 26). */
export async function loadUnfinishedDeletes() {
  await connection();
  return readUnfinishedDeletes(resolveHome());
}

export async function loadRun(runId: string) {
  await connection();
  return readRun(resolveHome(), runId);
}

/** One run with every record the run page reads. Shared by the page and its metadata in one request. */
export const loadRunState = cache(async (runId: string) => {
  await connection();
  return readRunState(resolveHome(), runId);
});

export interface InspectBundle {
  profile: Profile | null;
  pii: Map<number, ColumnPii> | null;
  findings: Findings | null;
}

/** The three Inspect files, read side by side. A file that is missing or not readable is null. */
export async function loadInspect(runId: string): Promise<InspectBundle> {
  await connection();
  const home = resolveHome();
  const [profileRaw, columnsRaw, findingsRaw] = await Promise.all([
    readBundleJson(home, runId, "profile.json"),
    readBundleJson(home, runId, "columns.json"),
    readBundleJson(home, runId, "findings.json"),
  ]);
  const pii = parseColumnsPii(columnsRaw);
  return { profile: parseProfile(profileRaw, pii), pii, findings: parseFindings(findingsRaw) };
}

/** Why each check matters and what it counts, from the check catalogue. Read once per server process. */
let catalogue: Map<string, CatalogueEntry> | null = null;
export async function loadCatalogue(): Promise<Map<string, CatalogueEntry>> {
  if (catalogue) return catalogue;
  const read = await readCatalogue();
  // An unreadable catalogue is read again next time, not kept empty.
  if (read.size > 0) catalogue = read;
  return read;
}

/** The review state, from the engine (3b contract). Per request: it changes with every save. */
export const loadReview = cache(async (runId: string): Promise<ReviewRead> => {
  await connection();
  return readReview(runId);
});

/** Column names by position, from bundle/columns.json: the review page joins them to positions. */
export async function loadColumnNames(runId: string): Promise<Map<number, ColumnName> | null> {
  await connection();
  return parseColumnNames(await readBundleJson(resolveHome(), runId, "columns.json"));
}

/** The column roles, from the role dictionary. Read once per server process, as the catalogue is. */
let roles: Role[] | null = null;
export async function loadRoles(): Promise<Role[]> {
  if (roles) return roles;
  const read = await readRoles();
  if (read.length > 0) roles = read;
  return read;
}

/** bundle/scores.json (slice 4b), per request: Apply rewrites it. Shared by a page and its parts. */
export const loadScores = cache(async (runId: string): Promise<ScoresRead> => {
  await connection();
  return readScores(resolveHome(), runId);
});

/** What the pages say became of the uploaded file (slice 5b), or null when there is nothing to say. */
export async function loadRawFile(state: RunState): Promise<RawFileView | null> {
  await connection();
  return rawFileView(state, await readRawRecord(resolveHome(), state.run.runId));
}

/** The pack and the masked file a finished Apply left, with their sizes (slice 5b). */
export async function loadDownloads(runId: string) {
  await connection();
  return readDownloads(resolveHome(), runId);
}

/**
 * One readiness config's "what it needs" lines (D69), with the hash of the bytes read, by the file
 * name scores.json gives. Read again when the file changes (readNeedsFor).
 */
export async function loadNeedsFor(file: string): Promise<ConfigNeeds | null> {
  return readNeedsFor(process.cwd(), file);
}
