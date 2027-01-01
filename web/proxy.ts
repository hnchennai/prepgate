import { NextResponse, type NextRequest } from "next/server";
import { contentPolicy, newNonce, NONCE_HEADER } from "@/lib/server/content-policy";
import { isAllowedRequest } from "@/lib/server/host";
import { readRun, resolveHome } from "@/lib/server/run-store";
import { MAX_REQUEST_BYTES } from "@/lib/upload-rules";

// Runs on every request, static files included. Two answers of Next.js itself come before it: the 308
// for an address with a slash too many, which leads to a path of this app, and the 500 for TRACE.
// 1. Host check against DNS rebinding: only 127.0.0.1:<port> and localhost:<port> are served.
//    An X-Forwarded-Host, if sent, must pass the same check: Next trusts it.
// 2. No page of this app may be framed by another page, or load from or send to another host
//    (lib/server/content-policy.ts).
// 3. A run page for an invalid or unknown run id answers 404 with the plain not-found page. It is
//    checked here, before the page streams its loading state: once streaming starts the status is
//    200. The page checks again itself; this gets the status right. The same for every address
//    under a run, its downloads included, so a new page is covered without being listed here.
// 4. A request body declared larger than an upload can be is refused before any of it is read
//    (spec section 4, T3). Nothing is written: no route sees it.

const REFUSAL = "Refused. This app answers on 127.0.0.1 and localhost only.\n";
const TOO_LARGE = "Refused. This upload is over the 50 MB limit. Nothing was stored.\n";

function runIdOf(pathname: string): string | null {
  const match = /^\/runs\/([^/]+)(?:\/.*)?$/.exec(pathname);
  if (!match) return null;
  try {
    return decodeURIComponent(match[1]!);
  } catch {
    return "";
  }
}

export async function proxy(request: NextRequest) {
  const nonce = newNonce();
  const policy = contentPolicy(nonce);
  const withHeaders = (response: NextResponse | Response) => {
    response.headers.set("X-Frame-Options", "DENY");
    response.headers.set("Content-Security-Policy", policy);
    return response;
  };
  if (!isAllowedRequest(request.headers)) {
    return withHeaders(new Response(REFUSAL, { status: 403, headers: { "Content-Type": "text/plain; charset=utf-8" } }));
  }

  const declared = Number(request.headers.get("content-length") ?? "0");
  if (!Number.isFinite(declared) || declared > MAX_REQUEST_BYTES) {
    return withHeaders(new Response(TOO_LARGE, { status: 413, headers: { "Content-Type": "text/plain; charset=utf-8" } }));
  }

  // Next.js reads the nonce from the request's copy of the policy, as its guide sets it. (16.5.1 finds
  // it on the response as well.) One a caller sent is replaced.
  const headers = new Headers(request.headers);
  headers.set("Content-Security-Policy", policy);
  headers.set(NONCE_HEADER, nonce);

  // Only page loads. A server action posts to the page it was pressed on, and must reach it.
  const isPageLoad = request.method === "GET" || request.method === "HEAD";
  const runId = isPageLoad ? runIdOf(request.nextUrl.pathname) : null;
  if (runId !== null && (await readRun(resolveHome(), runId)).kind === "missing") {
    // No route matches this path, so Next.js answers 404 with app/not-found.tsx.
    return withHeaders(NextResponse.rewrite(new URL("/_run-not-found", request.url), { request: { headers } }));
  }
  return withHeaders(NextResponse.next({ request: { headers } }));
}
