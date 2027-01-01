import { mkdir, readdir, readFile, rename, rm, writeFile } from "node:fs/promises";
import http from "node:http";
import type { AddressInfo } from "node:net";
import path from "node:path";

export type FakeEngineMode = "ok" | "slow" | "bad-body" | "error-status" | "redirect" | "huge";

/** What POST /runs/{id}/sheets answers: a list of sheet names, a refusal with an engine code, or a bare status. */
export type SheetsBehaviour = { sheets: string[]; hidden?: number[] } | { refuse: string } | { status: number };
/** What POST /runs/{id}/inspect answers: start a job, never answer, or this status and code. */
export type InspectBehaviour = "start" | "hang" | { status: number; code: string };

export interface FakeRequest {
  method: string;
  path: string;
  host: string | undefined;
  origin: string | undefined;
  secFetchSite: string | undefined;
  bodyBytes: number;
  /** The request body as text: only PUT /review has one. */
  body: string;
}

/**
 * What GET /runs/{id}/review answers (3b contract): a body, or a refusal. PUT merges the draft into
 * the body it holds, unless a save behaviour says otherwise.
 */
export type ReviewBehaviour =
  | { body: Record<string, unknown> }
  | { status: number; code: string }
  // Fix round 1, item 14: an answer that is not a review, a connection dropped, a slow answer.
  | { raw: string; status?: number }
  | { hangUp: true }
  | { delayMs: number; body: Record<string, unknown> };
/** What PUT /review answers: merge the draft and answer 200, or this status, after a delay if given. */
export type SaveBehaviour =
  | { kind: "merge"; delayMs?: number }
  | { kind: "refuse"; problems: { position: number | null; field: string | null; code: string }[]; delayMs?: number }
  | { kind: "conflict"; because: "expired" | "job_running" | "applied" | "busy"; delayMs?: number }
  // Fix round 1, item 13: a 500, as JSON or as text.
  | { kind: "fail"; json: boolean; delayMs?: number };
/** What POST /apply answers: start (unless the saved review blocks), or this status and code. */
export type ApplyBehaviour = "start" | { status: number; code: string };

/**
 * What DELETE /runs/{id} answers (slice 5b): delete the folder and write its record; never answer;
 * drop the connection part way; leave something behind (500, the record not finished, the folder
 * moved out of runs/); or this status and code, with nothing touched.
 */
export type DeleteBehaviour = "delete" | "hang" | "drop" | "unfinished" | { status: number; code: string };

export interface FakeEngine {
  url: string;
  port: number;
  requests: FakeRequest[];
  setMode(mode: FakeEngineMode): void;
  setSheets(behaviour: SheetsBehaviour): void;
  setInspect(behaviour: InspectBehaviour): void;
  /** The idle sweep runs on this run just before the next call to it (engine 2b-1, T1 and D47). */
  /** The idle sweep runs before the next call on this run. raw_deleted defaults to true. */
  expireOnNextCall(runId: string, rawDeleted?: boolean | null): void;
  /** The review the engine holds for a run (3b contract). */
  setReview(runId: string, behaviour: ReviewBehaviour): void;
  /** The review body the engine holds now, after any saves. */
  review(runId: string): Record<string, unknown> | undefined;
  setSave(behaviour: SaveBehaviour): void;
  setApply(behaviour: ApplyBehaviour): void;
  setDelete(behaviour: DeleteBehaviour): void;
  close(): Promise<void>;
}

const DELETE_ROUTE = /^\/runs\/([0-9a-f]{32})$/;
const RUN_ROUTE = /^\/runs\/([0-9a-f]{32})\/(sheets|inspect|cancel|job|review|apply)$/;

/**
 * A draft merged into a GET body the way the engine shows it, roughly: a fake, not the engine's
 * rules. A role, class or action given is shown as chosen; a keep on a column with a class needs a
 * reason, and blocks Apply until it has one.
 */
function mergeDraft(body: Record<string, unknown>, draft: unknown): Record<string, unknown> {
  const columns = (body.columns as Record<string, unknown>[]).map((c) => ({ ...c }));
  const entries = new Map<number, Record<string, unknown>>();
  if (typeof draft === "object" && draft !== null && Array.isArray((draft as { columns?: unknown }).columns)) {
    for (const e of (draft as { columns: Record<string, unknown>[] }).columns) entries.set(e.position as number, e);
  }
  const blocking: Record<string, unknown>[] = [];
  for (const c of columns) {
    const e = entries.get(c.position as number) ?? {};
    const outcome = c.position === body.outcome_position;
    if (!outcome) c.role = (e.role as string | null) ?? null;
    c.description = (e.description as string | null) ?? null;
    c.description_withheld = false;
    if (outcome) continue;
    if (e.pii_class) {
      c.pii_class = e.pii_class;
      c.class_source = "confirmed";
      c.cleared = false;
    }
    if (e.masking_action) {
      c.masking_action = e.masking_action;
      c.action_source = "user";
    } else if (c.action_source === "user") {
      c.masking_action = c.default_action;
      c.action_source = c.pii_class ? "default" : "not_pii";
    }
    c.keep_reason = (e.keep_reason as string | null) ?? null;
    c.keep_reason_withheld = false;
    c.needs_reason = c.masking_action === "keep" && c.action_source === "user" && c.pii_class !== null;
    if (c.needs_reason && c.keep_reason === null) blocking.push({ position: c.position, code: "KEEP_NEEDS_REASON", field: "keep_reason" });
  }
  const summary = { ...(body.summary as Record<string, unknown>) };
  summary.roles_confirmed = columns.filter((c) => c.role !== null && c.role !== "none").length;
  return { ...body, columns, blocking, summary };
}
const NOW = "2026-12-11T10:00:00+00:00";

/** The record of a deleted run, as run_delete.py writes it (D73). */
export const deleteRecord = (runId: string, finished = true, overrides: Record<string, unknown> = {}) => ({
  schema: 1,
  run_id: runId,
  state: finished ? "deleted" : "not_finished",
  requested_at: NOW,
  finished_at: finished ? NOW : null,
  verified_absent: finished,
  raw_file: null,
  ...overrides,
});

async function readJsonFile(file: string): Promise<Record<string, unknown> | null> {
  try {
    const parsed = JSON.parse(await readFile(file, "utf8")) as unknown;
    return typeof parsed === "object" && parsed !== null ? (parsed as Record<string, unknown>) : null;
  } catch {
    return null;
  }
}

function json(res: http.ServerResponse, status: number, body: unknown) {
  res.writeHead(status, { "content-type": "application/json" });
  res.end(JSON.stringify(body));
}

/**
 * A stand-in for `prepgate-engine serve`, as the 0b ADR and the 2b contract say. GET /health always.
 * Given a run store home it also answers the run routes and writes what the engine writes there:
 * sheets.json, job.json (with step, rows and pid), raw_deletion.json, and empties raw/ on a refusal.
 */
export async function startFakeEngine(version = "0.1.0", slowMs = 5_000, options: { home?: string } = {}): Promise<FakeEngine> {
  let mode: FakeEngineMode = "ok";
  let sheets: SheetsBehaviour = { sheets: [] };
  let inspect: InspectBehaviour = "start";
  const requests: FakeRequest[] = [];
  const toExpire = new Map<string, boolean | null>();
  const reviews = new Map<string, ReviewBehaviour>();
  let save: SaveBehaviour = { kind: "merge" };
  let apply: ApplyBehaviour = "start";
  let remove: DeleteBehaviour = "delete";

  /**
   * What the idle sweep writes (2b-1 aa5977c, fix round 3). raw_deleted true: raw/ emptied and
   * raw_deletion.json written. null: the deletion is in progress, raw/ still holds the file. false:
   * an attempt failed, raw/ still holds it and raw_deletion.json says it is not verified absent.
   */
  async function expire(runDir: string, job: "inspect" | null, rawDeleted: boolean | null) {
    const deletion = (verified: boolean) =>
      writeFile(
        path.join(runDir, "raw_deletion.json"),
        JSON.stringify({ schema: 1, job, when: "idle_limit", deleted_at: NOW, sha256: "0".repeat(64), size_bytes: 10, verified_absent: verified, reason: verified ? null : "delete_failed" }),
      );
    if (rawDeleted === true) {
      await rm(path.join(runDir, "raw"), { recursive: true, force: true });
      await mkdir(path.join(runDir, "raw"), { recursive: true });
      await deletion(true);
    } else if (rawDeleted === false) {
      await deletion(false);
    }
    await writeFile(path.join(runDir, "expired.json"), JSON.stringify({ schema: 1, expired_at: NOW, idle_limit_minutes: 60, raw_deleted: rawDeleted }));
  }

  async function deleteRoute(runId: string, method: string, res: http.ServerResponse) {
    const home = options.home;
    const found = home ? await readdir(path.join(home, "runs", runId)).catch(() => null) : null;
    if (!home || found === null) return json(res, 404, { error_code: "HTTP_NOT_FOUND", message: "No run folder has this id." });
    if (method !== "DELETE") return json(res, 405, { error_code: "HTTP_METHOD_NOT_ALLOWED", message: "No." });
    if (remove === "hang") return;
    if (remove === "drop") return void res.socket?.destroy();
    if (typeof remove === "object") return json(res, remove.status, { error_code: remove.code, message: "The engine's own sentence, which the web never shows." });
    const finished = remove === "delete";
    const record = deleteRecord(runId, finished);
    await mkdir(path.join(home, "deleted-runs"), { recursive: true });
    await writeFile(path.join(home, "deleted-runs", `${runId}.json`), JSON.stringify(record));
    if (finished) {
      await rm(path.join(home, "runs", runId), { recursive: true });
      return json(res, 200, record);
    }
    await mkdir(path.join(home, "deleting"), { recursive: true });
    await rename(path.join(home, "runs", runId), path.join(home, "deleting", runId));
    return json(res, 500, { error_code: "HTTP_DELETE_UNFINISHED", message: "The engine's own sentence, which the web never shows." });
  }

  async function reviewRoute(runId: string, method: string, body: string, res: http.ServerResponse, expired: boolean) {
    const held = reviews.get(runId);
    if (!held) return json(res, 409, { error_code: "HTTP_CONFLICT", message: "The review needs a finished Inspect of this run." });
    if ("hangUp" in held) return void res.socket?.destroy();
    if ("raw" in held) {
      res.writeHead(held.status ?? 200, { "content-type": "application/json" });
      return void res.end(held.raw);
    }
    if ("status" in held) return json(res, held.status, { error_code: held.code, message: "The engine's own sentence, which the web never shows." });
    if ("delayMs" in held) await new Promise((r) => setTimeout(r, held.delayMs));
    // Item 13: every refusal below repeats the typed text it was sent, as a careless engine might.
    // The web must pass none of it on.
    const echo = typedIn(body);
    const current = expired ? { ...held.body, editable: false, not_editable_because: "expired" } : held.body;
    if (method === "GET") return json(res, 200, current);
    if (method !== "PUT") return json(res, 405, { error_code: "HTTP_METHOD_NOT_ALLOWED", message: "No." });
    const behaviour = save;
    if (behaviour.delayMs) await new Promise((r) => setTimeout(r, behaviour.delayMs));
    if (current.editable === false) return json(res, 409, { error_code: "HTTP_CONFLICT", message: `This run expired at its idle limit. ${echo}` });
    if (behaviour.kind === "refuse") return json(res, 422, { error_code: "REVIEW_INVALID", message: `The review was not saved. ${echo}`, problems: behaviour.problems });
    if (behaviour.kind === "conflict") {
      reviews.set(runId, { body: { ...held.body, editable: false, not_editable_because: behaviour.because } });
      return json(res, 409, { error_code: "HTTP_CONFLICT", message: `The engine's own sentence. ${echo}` });
    }
    if (behaviour.kind === "fail") {
      if (behaviour.json) return json(res, 500, { error_code: "HTTP_INTERNAL_ERROR", message: `Failed on ${echo}` });
      res.writeHead(500, { "content-type": "text/plain" });
      return void res.end(`Traceback: failed on ${echo}`);
    }
    let draft: unknown;
    try {
      draft = JSON.parse(body);
    } catch {
      return json(res, 422, { error_code: "REVIEW_INVALID", message: "The review was not saved.", problems: [{ position: null, field: null, code: "REVIEW_INVALID" }] });
    }
    const merged = mergeDraft("body" in held ? held.body : {}, draft);
    reviews.set(runId, { body: merged });
    return json(res, 200, merged);
  }

  async function runRoute(runId: string, action: string, method: string, res: http.ServerResponse, body = "") {
    const home = options.home;
    if (!home) return json(res, 404, { error_code: "HTTP_NOT_FOUND", message: "There is nothing at this address." });
    const runDir = path.join(home, "runs", runId);
    let names: string[];
    try {
      names = await readdir(runDir);
    } catch {
      return json(res, 404, { error_code: "HTTP_NOT_FOUND", message: "No run folder has this id." });
    }
    if (toExpire.has(runId)) {
      const rawDeleted = toExpire.get(runId)!;
      toExpire.delete(runId);
      // A run whose raw/ is already empty (a done Inspect) gets true once the record is made.
      const rawLeft = await readdir(path.join(runDir, "raw")).catch(() => [] as string[]);
      await expire(runDir, names.includes("job.json") ? "inspect" : null, rawLeft.length === 0 ? true : rawDeleted);
      names = await readdir(runDir);
    }
    const hasJob = names.includes("job.json");
    // 2b-1: Inspect, sheets and Apply on an expired run are refused with 409 and this sentence.
    const expired = names.includes("expired.json");
    const EXPIRED = { error_code: "HTTP_CONFLICT", message: "This run expired at its idle limit. A new upload is needed." };
    if (action === "review") return reviewRoute(runId, method, body, res, expired);
    if (action === "job") {
      if (method !== "GET") return json(res, 405, { error_code: "HTTP_METHOD_NOT_ALLOWED", message: "No." });
      return hasJob ? json(res, 200, { schema: 1 }) : json(res, 404, { error_code: "HTTP_NOT_FOUND", message: "No job." });
    }
    if (method !== "POST") return json(res, 405, { error_code: "HTTP_METHOD_NOT_ALLOWED", message: "No." });

    if (action === "sheets") {
      if (hasJob) return json(res, 409, { error_code: "HTTP_CONFLICT", message: "A job has run." });
      if (expired) return json(res, 409, EXPIRED);
      // Engine review: a spawn error, timeout or unexpected error is 500 HTTP_INTERNAL_ERROR, and
      // the run is left untouched. Only a refused file is 422, and fails the run.
      if ("status" in sheets) return json(res, sheets.status, { error_code: "HTTP_INTERNAL_ERROR", message: "Withheld." });
      if ("refuse" in sheets) {
        // The engine deletes the raw file, records it, and fails the run so nothing else starts.
        await rm(path.join(runDir, "raw"), { recursive: true, force: true });
        await mkdir(path.join(runDir, "raw"), { recursive: true });
        await writeFile(
          path.join(runDir, "raw_deletion.json"),
          JSON.stringify({ schema: 1, job: "sheets", when: "after_job", deleted_at: NOW, sha256: "0".repeat(64), size_bytes: 10, verified_absent: true, reason: null }),
        );
        await writeFile(
          path.join(runDir, "job.json"),
          JSON.stringify({ schema: 1, job: "inspect", state: "failed", error_code: sheets.refuse, started_at: NOW, finished_at: NOW, step: null, rows: null, pid: null }),
        );
        return json(res, 422, { error_code: sheets.refuse, message: "The engine's own sentence, which the web never shows." });
      }
      const hidden = new Set(sheets.hidden ?? []);
      const list = { schema: 1, sheets: sheets.sheets.map((name, i) => ({ index: i + 1, name, hidden: hidden.has(i + 1) })) };
      await writeFile(path.join(runDir, "sheets.json"), JSON.stringify(list));
      return json(res, 200, { sheets: list.sheets });
    }

    if (action === "inspect") {
      if (inspect === "hang") return; // never answers: the caller's timeout ends it
      if (inspect !== "start") return json(res, inspect.status, { error_code: inspect.code, message: "Withheld." });
      if (hasJob) return json(res, 409, { error_code: "HTTP_CONFLICT", message: "This run has had its Inspect." });
      if (expired) return json(res, 409, EXPIRED);
      // A workbook of more than one sheet with no sheet picked: the job starts, and the CLI
      // fails it at once with SHEET_CHOICE_REQUIRED (errors.py), as the real engine does.
      const listed = await readJsonFile(path.join(runDir, "sheets.json"));
      const inputs = await readJsonFile(path.join(runDir, "inputs.json"));
      const sheetCount = Array.isArray(listed?.sheets) ? listed.sheets.length : 0;
      const choiceMissing = sheetCount > 1 && (inputs?.sheet_index === undefined || inputs?.sheet_index === null);
      const job = choiceMissing
        ? { schema: 1, job: "inspect", state: "failed", error_code: "SHEET_CHOICE_REQUIRED", started_at: NOW, finished_at: NOW, step: null, rows: null, pid: null }
        : { schema: 1, job: "inspect", state: "running", error_code: null, started_at: NOW, finished_at: null, step: "ingest", rows: null, pid: 4242 };
      await writeFile(path.join(runDir, "job.json"), JSON.stringify(job));
      return json(res, 202, job);
    }

    if (action === "apply") {
      if (apply !== "start") return json(res, apply.status, { error_code: apply.code, message: "Withheld." });
      if (expired) return json(res, 409, EXPIRED);
      const last = hasJob ? await readJsonFile(path.join(runDir, "job.json")) : null;
      if (last?.job !== "inspect" || last.state !== "done") return json(res, 409, { error_code: "HTTP_CONFLICT", message: "Apply needs a finished Inspect." });
      const held = reviews.get(runId);
      // 3b-1: the saved review is judged first; a block is 409 REVIEW_INCOMPLETE, with no list.
      if (held && "body" in held && Array.isArray(held.body.blocking) && held.body.blocking.length > 0) {
        return json(res, 409, { error_code: "REVIEW_INCOMPLETE", message: "The engine's own sentence, which the web never shows." });
      }
      const job = { schema: 1, job: "apply", state: "running", error_code: null, started_at: NOW, finished_at: null, step: "standardise", rows: null, pid: 4243 };
      await writeFile(path.join(runDir, "job.json"), JSON.stringify(job));
      if (held && "body" in held) reviews.set(runId, { body: { ...held.body, editable: false, not_editable_because: "job_running" } });
      return json(res, 202, job);
    }

    // cancel, as the ADR says: 409 unless a job is running. The real engine holds an early
    // cancel and answers 202 with the state still running.
    const job = hasJob ? await readJsonFile(path.join(runDir, "job.json")) : null;
    if (job?.state !== "running") return json(res, 409, { error_code: "HTTP_CONFLICT", message: "No job is running for this run." });
    return json(res, 202, { schema: 1, state: "running" });
  }

  const server = http.createServer((req, res) => {
    const chunks: Buffer[] = [];
    req.on("data", (chunk: Buffer) => chunks.push(chunk));
    req.on("end", () => {
      const body = Buffer.concat(chunks).toString("utf8");
      requests.push({
        method: req.method ?? "",
        path: req.url ?? "",
        host: req.headers.host,
        origin: req.headers.origin,
        secFetchSite: req.headers["sec-fetch-site"] as string | undefined,
        bodyBytes: Buffer.byteLength(body),
        body,
      });
      const whole = DELETE_ROUTE.exec(req.url ?? "");
      if (whole) {
        void deleteRoute(whole[1]!, req.method ?? "", res);
        return;
      }
      const run = RUN_ROUTE.exec(req.url ?? "");
      if (run) {
        void runRoute(run[1]!, run[2]!, req.method ?? "", res, body);
        return;
      }
      if (req.method !== "GET" || req.url !== "/health") {
        json(res, 404, { error_code: "HTTP_404", message: "Not found." });
        return;
      }
      if (mode === "slow") {
        setTimeout(() => json(res, 200, { status: "ok", engine_version: version }), slowMs).unref();
        return;
      }
      if (mode === "huge") {
        // A valid answer padded past 4 KB.
        json(res, 200, { status: "ok", engine_version: version, padding: "x".repeat(5000) });
        return;
      }
      if (mode === "bad-body") {
        res.writeHead(200, { "content-type": "application/json" });
        res.end("<html>not the engine</html>");
        return;
      }
      if (mode === "error-status") {
        json(res, 500, { error_code: "UNEXPECTED_ERROR", message: "The engine failed." });
        return;
      }
      if (mode === "redirect") {
        res.writeHead(302, { location: "http://127.0.0.1:9/health" });
        res.end();
        return;
      }
      json(res, 200, { status: "ok", engine_version: version });
    });
  });
  await new Promise<void>((resolve) => server.listen(0, "127.0.0.1", resolve));
  const { port } = server.address() as AddressInfo;
  return {
    url: `http://127.0.0.1:${port}`,
    port,
    requests,
    setMode(next) {
      mode = next;
    },
    setSheets(next) {
      sheets = next;
    },
    setInspect(next) {
      inspect = next;
    },
    expireOnNextCall(runId, rawDeleted = true) {
      toExpire.set(runId, rawDeleted);
    },
    setReview(runId, behaviour) {
      reviews.set(runId, behaviour);
    },
    review(runId) {
      const held = reviews.get(runId);
      return held && "body" in held ? held.body : undefined;
    },
    setSave(next) {
      save = next;
    },
    setApply(next) {
      apply = next;
    },
    setDelete(next) {
      remove = next;
    },
    close: () =>
      new Promise<void>((resolve) => {
        server.closeAllConnections();
        server.close(() => resolve());
      }),
  };
}

/** A loopback port with nothing listening on it. */
export async function freePort(): Promise<number> {
  const server = http.createServer();
  await new Promise<void>((resolve) => server.listen(0, "127.0.0.1", resolve));
  const { port } = server.address() as AddressInfo;
  await new Promise<void>((resolve) => server.close(() => resolve()));
  return port;
}

/** Every typed text of a PUT body, joined: what a careless engine would repeat back. */
function typedIn(body: string): string {
  try {
    const parsed = JSON.parse(body) as { columns?: { keep_reason?: unknown; description?: unknown }[] };
    return (parsed.columns ?? []).flatMap((c) => [c.keep_reason, c.description]).filter((t): t is string => typeof t === "string").join(" ");
  } catch {
    return body;
  }
}
