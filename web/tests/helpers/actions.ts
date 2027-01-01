import { readFileSync } from "node:fs";
import { createRequire } from "node:module";
import path from "node:path";
import { WEB } from "./source";

// Posting a server action the way the browser does: the arguments encoded by React's own
// encodeReply, the action named by its id from the build's manifest.

const require = createRequire(import.meta.url);
const { encodeReply } = require(path.join(WEB, "node_modules", "next", "dist", "compiled", "react-server-dom-turbopack", "client.node.js")) as {
  encodeReply: (args: unknown[]) => Promise<string | FormData>;
};

export function actionId(exportedName: string, file?: string): string {
  const manifest = JSON.parse(readFileSync(path.join(WEB, ".next", "server", "server-reference-manifest.json"), "utf8")) as {
    node: Record<string, { exportedName: string; filename?: string }>;
  };
  const hits = Object.entries(manifest.node).filter(([, v]) => v.exportedName === exportedName && (file === undefined || (v.filename ?? "").includes(file)));
  if (hits.length !== 1) throw new Error(`${exportedName} is in the server reference manifest ${hits.length} times.`);
  return hits[0]![0];
}

export interface ActionResponse {
  status: number;
  redirect: string | null;
  body: string;
}

/** Calls a server action of the built app at `page`, with Origin and Host of the app itself. */
export async function postAction(baseUrl: string, page: string, id: string, args: unknown[]): Promise<ActionResponse> {
  const body = await encodeReply(args);
  const res = await fetch(`${baseUrl}${page}`, {
    method: "POST",
    headers: { "next-action": id, accept: "text/x-component", origin: baseUrl },
    body,
    redirect: "manual",
    signal: AbortSignal.timeout(30_000),
  });
  return { status: res.status, redirect: res.headers.get("x-action-redirect"), body: await res.text() };
}
