import "server-only";

type Env = Readonly<Record<string, string | undefined>>;

/** The port the web app listens on. `next start --port` sets PORT; the scripts use 3000. */
export function webPort(env: Env = process.env): string {
  return env.PORT?.trim() || "3000";
}

/**
 * Against DNS rebinding: a page on another site whose name points at 127.0.0.1 sends its own
 * name as Host. Only the two names of this app on this laptop, with its port, are accepted.
 */
export function isAllowedHost(host: string | null, env: Env = process.env): boolean {
  if (!host) return false;
  const port = webPort(env);
  return host === `127.0.0.1:${port}` || host === `localhost:${port}`;
}

/**
 * True when the request says it comes from this app's own page: `Sec-Fetch-Site: same-origin`, or an
 * `Origin` that is this address. Next.js compares an Origin when there is one and lets a request
 * with none through, which no browser page of ours sends. For the one action that deletes a run.
 */
export function isFromOwnPage(headers: Headers, env: Env = process.env): boolean {
  const site = headers.get("sec-fetch-site");
  if (site !== null) return site === "same-origin";
  const host = headers.get("host");
  const origin = headers.get("origin");
  if (!isAllowedHost(host, env) || origin === null || !URL.canParse(origin)) return false;
  // The app is served over plain http on this laptop, and an origin is a scheme and a host.
  return new URL(origin).protocol === "http:" && new URL(origin).host === host;
}

/**
 * Next trusts X-Forwarded-Host when it builds a request's URL and checks a server action's Origin,
 * so it is held to the same rule as Host. Absent is fine; present, it must be one of the two names.
 */
export function isAllowedRequest(headers: Headers, env: Env = process.env): boolean {
  if (!isAllowedHost(headers.get("host"), env)) return false;
  const forwarded = headers.get("x-forwarded-host");
  return forwarded === null || isAllowedHost(forwarded, env);
}
