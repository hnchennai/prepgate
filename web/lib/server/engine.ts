import "server-only";
import type { EngineStatus } from "@/lib/engine-status";

type Env = Readonly<Record<string, string | undefined>>;

// The engine HTTP API (0b contract). Called from the server only: the browser never calls it.

const DEFAULT_ENGINE_URL = "http://127.0.0.1:8787";
const HEALTH_TIMEOUT_MS = 1500;
// The engine binds 127.0.0.1 only. localhost may resolve to ::1, so it is not accepted.
const ENGINE_HOST = "127.0.0.1";
const MAX_HEALTH_BYTES = 4096;
const VERSION = /^[0-9A-Za-z][0-9A-Za-z.+-]{0,31}$/;

/** PREPGATE_ENGINE_URL, or the default. Null unless it is a plain http address on 127.0.0.1. */
export function engineBaseUrl(env: Env = process.env): string | null {
  const configured = env.PREPGATE_ENGINE_URL?.trim() || DEFAULT_ENGINE_URL;
  let url: URL;
  try {
    url = new URL(configured);
  } catch {
    return null;
  }
  const plain = url.protocol === "http:" && !url.username && !url.password && !url.search && !url.hash;
  if (!plain || url.hostname !== ENGINE_HOST || (url.pathname !== "/" && url.pathname !== "")) return null;
  return url.origin;
}

/** The body as text, or null when it is longer than `max` bytes. Stops reading at the cap. */
async function readCapped(response: Response, max: number): Promise<string | null> {
  if (!response.body) return "";
  const reader = response.body.getReader();
  const chunks: Uint8Array[] = [];
  let size = 0;
  for (;;) {
    const { done, value } = await reader.read();
    if (done) break;
    size += value.byteLength;
    if (size > max) {
      await reader.cancel();
      return null;
    }
    chunks.push(value);
  }
  return Buffer.concat(chunks).toString("utf8");
}

/** GET /health with a short timeout. Any failure reads as "not running". */
export async function getEngineStatus(env: Env = process.env): Promise<EngineStatus> {
  const base = engineBaseUrl(env);
  if (!base) return { running: false };
  try {
    const response = await fetch(`${base}/health`, {
      cache: "no-store",
      redirect: "error",
      signal: AbortSignal.timeout(HEALTH_TIMEOUT_MS),
    });
    if (!response.ok) return { running: false };
    const text = await readCapped(response, MAX_HEALTH_BYTES);
    if (text === null) return { running: false };
    const body = JSON.parse(text) as unknown;
    if (typeof body !== "object" || body === null) return { running: false };
    const { status, engine_version: version } = body as Record<string, unknown>;
    if (status !== "ok" || typeof version !== "string" || !VERSION.test(version)) return { running: false };
    return { running: true, version };
  } catch {
    return { running: false };
  }
}

const POST_TIMEOUT_MS = 10_000;
/** The sheets call: the engine gives its child 30 s to list a workbook, so the web waits 35 s. */
export const SHEETS_TIMEOUT_MS = 35_000;
/** What the web reads of an engine answer on every route but the review route. */
export const MAX_ANSWER_BYTES = 256 * 1024;
/**
 * The review route's read cap (slice 3b-1 contract): the largest GET body at the caps measures
 * 2,148,131 bytes, and the engine states 4 MiB as its maximum (`MAX_GET_BODY_BYTES`). A PUT that
 * saves answers with the same body. For this route only.
 */
export const MAX_REVIEW_ANSWER_BYTES = 4 * 1024 * 1024;
const REVIEW_ROUTE = /^\/runs\/[0-9a-f]{32}\/review$/;
// An engine error code is a plain token (an ErrorCode value or HTTP_*). Anything else is not shown.
const CODE = /^[A-Z][A-Z0-9_]{0,63}$/;

/** How much of the engine's answer the web reads on a route. */
export const answerCap = (route: string) => (REVIEW_ROUTE.test(route) ? MAX_REVIEW_ANSWER_BYTES : MAX_ANSWER_BYTES);

/**
 * What the engine answered: its status and JSON body, or that it was not reached. Not reached is
 * either refused (nothing listens, or the address is not allowed: nothing was changed), timed out,
 * or dropped before an answer (the engine may have acted: the outcome is not known). S2 of slice
 * 2b-2 fix round 1; `dropped` is slice 5b.
 */
export type EngineAnswer = { reached: true; status: number; body: Record<string, unknown> | null } | { reached: false; why: "refused" | "timed_out" | "dropped" };

/** A code from an engine answer, when it is a plain token. Never the engine's message text. */
export function engineCode(body: Record<string, unknown> | null): string {
  const code = body?.error_code;
  return typeof code === "string" && CODE.test(code) ? code : "UNEXPECTED_ERROR";
}

/**
 * A call to a run route of the engine (2b and 3b contracts), with no Origin. Only `PUT /review`
 * sends a body, as JSON. A failure to connect reads as refused; no answer within the timeout reads
 * as timed out; a connection that ended first, or a redirect, reads as dropped. The answer is read up to the route's cap and parsed as JSON.
 */
export async function callEngine(
  method: "GET" | "POST" | "PUT" | "DELETE",
  route: string,
  env: Env = process.env,
  options: { timeoutMs?: number; body?: string } = {},
): Promise<EngineAnswer> {
  const base = engineBaseUrl(env);
  if (!base) return { reached: false, why: "refused" };
  let response: Response;
  try {
    response = await fetch(`${base}${route}`, {
      method,
      cache: "no-store",
      redirect: "error",
      signal: AbortSignal.timeout(options.timeoutMs ?? POST_TIMEOUT_MS),
      ...(options.body === undefined ? {} : { body: options.body, headers: { "content-type": "application/json" } }),
    });
  } catch (error) {
    // Only the error's name and the system's code are read, never a message.
    if (error instanceof Error && error.name === "TimeoutError") return { reached: false, why: "timed_out" };
    const cause = error instanceof Error ? (error.cause as { code?: unknown } | undefined) : undefined;
    return { reached: false, why: cause?.code === "ECONNREFUSED" ? "refused" : "dropped" };
  }
  try {
    const text = await readCapped(response, answerCap(route));
    const parsed = text === null || text === "" ? null : (JSON.parse(text) as unknown);
    const body = typeof parsed === "object" && parsed !== null && !Array.isArray(parsed) ? (parsed as Record<string, unknown>) : null;
    return { reached: true, status: response.status, body };
  } catch {
    // A body that is not JSON, or one cut short. Its text is never passed on.
    return { reached: true, status: response.status, body: null };
  }
}

/** POST to a run route of the engine (2b contract): no body, no Origin. */
export function postEngine(route: string, env: Env = process.env, options: { timeoutMs?: number } = {}): Promise<EngineAnswer> {
  return callEngine("POST", route, env, options);
}
