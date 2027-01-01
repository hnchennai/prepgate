import { readdir, readFile, rm, stat } from "node:fs/promises";
import path from "node:path";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { makeHome } from "../helpers/fixtures";

// N3 (slice 2b-2 fix round 1): the raw file is written under a temporary name in raw/ and then
// renamed into place, so the engine never finds a half-written upload under its final name.

const calls: { op: "write" | "rename"; from: string; to?: string }[] = [];

vi.mock("node:fs/promises", async (importOriginal) => {
  const real = await importOriginal<typeof import("node:fs/promises")>();
  return {
    ...real,
    writeFile: vi.fn(async (...args: Parameters<typeof real.writeFile>) => {
      calls.push({ op: "write", from: String(args[0]) });
      return real.writeFile(...args);
    }),
    rename: vi.fn(async (from: string, to: string) => {
      calls.push({ op: "rename", from: String(from), to: String(to) });
      return real.rename(from, to);
    }),
  };
});

const RUN_ID = "9a8b7c6d5e4f30211203f4e5d6c7b8a9";
let home: string;

beforeEach(async () => {
  home = await makeHome();
  calls.length = 0;
});
afterEach(async () => {
  await rm(home, { recursive: true, force: true });
});

describe("createRun writes the raw file whole or not at all", () => {
  it("writes raw/ under a temporary name, then renames it to upload.csv", async () => {
    const { createRun } = await import("@/lib/server/run-writer");
    await createRun(home, RUN_ID, { record: { schema: 1 }, inputs: {}, rawName: "upload.csv", bytes: new TextEncoder().encode("loan_id\nSYN1\n") });
    const raw = path.join(home, "runs", RUN_ID, "raw");
    const final = path.join(raw, "upload.csv");
    const written = calls.filter((c) => c.op === "write" && path.dirname(c.from) === raw);
    expect(written).toHaveLength(1);
    expect(written[0]!.from).not.toBe(final);
    expect(calls).toContainEqual({ op: "rename", from: written[0]!.from, to: final });
    expect(await readdir(raw)).toEqual(["upload.csv"]);
    expect(await readFile(final, "utf8")).toBe("loan_id\nSYN1\n");
    expect((await stat(final)).mode & 0o777).toBe(0o600);
  });
});

describe("setSheetIndex writes sheet_index once (S1, fix round 2), apart from continueRun", () => {
  const inputsPath = () => path.join(home, "runs", RUN_ID, "inputs.json");
  const inputs = async () => JSON.parse(await readFile(inputsPath(), "utf8")) as Record<string, unknown>;
  const writesTo = (file: string) => calls.filter((c) => c.op === "write" && c.from.startsWith(file)).length;

  beforeEach(async () => {
    const { createRun } = await import("@/lib/server/run-writer");
    await createRun(home, RUN_ID, { record: { schema: 1 }, inputs: { as_of_date: "2026-10-31", sheet_name: "x" }, rawName: "upload.xlsx", bytes: new Uint8Array([1]) });
    calls.length = 0;
  });

  it("writes the first index, and drops a sheet_name beside it", async () => {
    const { setSheetIndex } = await import("@/lib/server/run-writer");
    expect(await setSheetIndex(home, RUN_ID, 2)).toBe(true);
    expect(await inputs()).toEqual({ as_of_date: "2026-10-31", sheet_index: 2 });
  });

  it("answers yes to the same index again, and writes nothing", async () => {
    const { setSheetIndex } = await import("@/lib/server/run-writer");
    await setSheetIndex(home, RUN_ID, 2);
    calls.length = 0;
    expect(await setSheetIndex(home, RUN_ID, 2)).toBe(true);
    expect(writesTo(inputsPath())).toBe(0);
  });

  it("refuses a different index once one is written, and leaves inputs.json as it was", async () => {
    const { setSheetIndex } = await import("@/lib/server/run-writer");
    await setSheetIndex(home, RUN_ID, 2);
    const before = await readFile(inputsPath(), "utf8");
    calls.length = 0;
    expect(await setSheetIndex(home, RUN_ID, 3)).toBe(false);
    expect(await readFile(inputsPath(), "utf8")).toBe(before);
    expect(writesTo(inputsPath())).toBe(0);
  });

  it("refuses when a job has started, and writes nothing", async () => {
    const { setSheetIndex } = await import("@/lib/server/run-writer");
    await (await import("node:fs/promises")).writeFile(path.join(home, "runs", RUN_ID, "job.json"), "{}");
    calls.length = 0;
    expect(await setSheetIndex(home, RUN_ID, 2)).toBe(false);
    expect((await inputs()).sheet_index).toBeUndefined();
    expect(writesTo(inputsPath())).toBe(0);
  });

  it("refuses an index that is not a whole number from 1, and a run with no inputs", async () => {
    const { setSheetIndex } = await import("@/lib/server/run-writer");
    for (const bad of [0, -1, 1.5, Number.NaN]) expect(await setSheetIndex(home, RUN_ID, bad)).toBe(false);
    expect(await setSheetIndex(home, "0".repeat(32), 1)).toBe(false);
    expect((await inputs()).sheet_index).toBeUndefined();
  });
});
