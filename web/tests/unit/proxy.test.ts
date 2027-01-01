import { readdirSync, statSync } from "node:fs";
import { rm } from "node:fs/promises";
import path from "node:path";
import { NextRequest } from "next/server";
import { afterAll, beforeAll, describe, expect, it, vi } from "vitest";
import { proxy } from "@/proxy";
import { makeHome, RUN_A, runRecord, writeRun } from "../helpers/fixtures";
import { WEB } from "../helpers/source";

// Slice 5b, criterion 16: an unknown run answers 404 on every address under a run, not only on the
// ones someone remembered to list. The folders are walked, so a new page is covered the day it is made.

const RUN_DIR = path.join(WEB, "app", "runs", "[runId]");
const UNKNOWN = "f".repeat(32);

/** Every folder under app/runs/[runId] that answers a request, as an address with its own parts filled in. */
function routesUnderARun(dir = RUN_DIR): string[] {
  const names = readdirSync(dir);
  const out = names.some((n) => /^(page|route)\.(tsx|ts|jsx|js)$/.test(n)) ? [path.relative(RUN_DIR, dir)] : [];
  for (const name of names) {
    const full = path.join(dir, name);
    if (statSync(full).isDirectory()) out.push(...routesUnderARun(full));
  }
  return out;
}
const address = (runId: string, route: string) => ["/runs", runId, ...route.split(path.sep).filter(Boolean).map((part) => (part.startsWith("[") ? "pack" : part))].join("/");

async function ask(pathname: string, method = "GET") {
  return proxy(new NextRequest(`http://127.0.0.1:3000${pathname}`, { method, headers: { host: "127.0.0.1:3000" } }));
}
const goesToNotFound = (res: Response) => new URL(res.headers.get("x-middleware-rewrite") ?? "http://none/").pathname === "/_run-not-found";

describe("the proxy answers 404 for an unknown run (criterion 16)", () => {
  let home: string;
  beforeAll(async () => {
    home = await makeHome();
    await writeRun(home, RUN_A, runRecord(RUN_A));
    vi.stubEnv("PREPGATE_HOME", home);
  });
  afterAll(async () => {
    vi.unstubAllEnvs();
    await rm(home, { recursive: true, force: true });
  });

  it("finds the routes under a run", () => {
    expect(routesUnderARun()).toEqual(expect.arrayContaining(["", "profile", "checks", "review", "readiness"]));
  });

  it.each(routesUnderARun().map((r) => [r || "(the run page)", r]))("%s", async (_label, route) => {
    for (const method of ["GET", "HEAD"]) {
      expect(goesToNotFound(await ask(address(UNKNOWN, route), method))).toBe(true);
      expect(goesToNotFound(await ask(address("not-a-run", route), method))).toBe(true);
      expect(goesToNotFound(await ask(address(RUN_A, route), method))).toBe(false);
    }
  });

  it("leaves a server action alone: it posts to the page it was pressed on and must reach it", async () => {
    expect(goesToNotFound(await ask(`/runs/${UNKNOWN}`, "POST"))).toBe(false);
  });
});
