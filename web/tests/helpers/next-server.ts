import { spawn, type ChildProcess } from "node:child_process";
import { existsSync, readFileSync } from "node:fs";
import path from "node:path";
import { freePort } from "./fake-engine";
import { WEB } from "./source";

export interface NextServer {
  url: string;
  get(pathname: string): Promise<{ status: number; html: string }>;
  /** Everything the server wrote to stdout and stderr so far: for log canaries. */
  output(): string;
  stop(): Promise<void>;
}

export function assertBuilt(): void {
  if (!existsSync(path.join(WEB, ".next", "BUILD_ID"))) {
    throw new Error("No build found. Run `pnpm build` before `pnpm test:built`.");
  }
}

/** Starts the built app with `next start` on a free loopback port, with the given environment. */
export async function startNextServer(env: Record<string, string>): Promise<NextServer> {
  assertBuilt();
  const port = await freePort();
  const child: ChildProcess = spawn(
    process.execPath,
    [path.join(WEB, "node_modules", "next", "dist", "bin", "next"), "start", "--hostname", "127.0.0.1", "--port", String(port)],
    { cwd: WEB, env: { ...process.env, NEXT_TELEMETRY_DISABLED: "1", ...env }, stdio: ["ignore", "pipe", "pipe"] },
  );
  let output = "";
  child.stdout?.on("data", (d) => (output += String(d)));
  child.stderr?.on("data", (d) => (output += String(d)));
  const url = `http://127.0.0.1:${port}`;
  const deadline = Date.now() + 30_000;
  for (;;) {
    try {
      const res = await fetch(`${url}/`, { signal: AbortSignal.timeout(5_000) });
      await res.text();
      break;
    } catch {
      if (Date.now() > deadline || child.exitCode !== null) throw new Error(`next start did not come up:\n${output}`);
      await new Promise((r) => setTimeout(r, 200));
    }
  }
  return {
    url,
    async get(pathname) {
      const res = await fetch(`${url}${pathname}`, { signal: AbortSignal.timeout(15_000) });
      return { status: res.status, html: await res.text() };
    },
    output: () => output,
    stop: () =>
      new Promise<void>((resolve) => {
        if (child.exitCode !== null) return resolve();
        child.once("exit", () => resolve());
        child.kill("SIGTERM");
      }),
  };
}

/** The visible text of an HTML page, roughly: tags and scripts removed. */
export function visibleText(html: string): string {
  return html
    .replace(/<!--[\s\S]*?-->/g, "")
    .replace(/<script[\s\S]*?<\/script>/gi, " ")
    .replace(/<style[\s\S]*?<\/style>/gi, " ")
    .replace(/<[^>]+>/g, " ")
    .replace(/&amp;/g, "&")
    .replace(/&#x27;|&#39;/g, "'")
    .replace(/&quot;/g, '"')
    .replace(/\s+/g, " ");
}

/** The id of the "Check again" server action, from the build's manifest. */
export function checkEngineActionId(): string {
  const manifest = JSON.parse(readFileSync(path.join(WEB, ".next", "server", "server-reference-manifest.json"), "utf8")) as {
    node: Record<string, { exportedName: string }>;
  };
  const id = Object.entries(manifest.node).find(([, v]) => v.exportedName === "checkEngine")?.[0];
  if (!id) throw new Error("checkEngine is not in the server reference manifest.");
  return id;
}
