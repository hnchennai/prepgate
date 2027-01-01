import { mkdir, readdir, readFile, rename, rm, symlink, truncate, writeFile } from "node:fs/promises";
import path from "node:path";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { GET } from "@/app/runs/[runId]/download/[file]/route";
import { readDownloads } from "@/lib/server/downloads";
import { bannedWordsIn } from "../helpers/banned";
import { MASKED_BYTES, PACK_BYTES, writeExports } from "../helpers/downloads";
import { makeHome, RUN_A, RUN_B, runRecord, writeRun } from "../helpers/fixtures";

// Slice 5b, part A: one GET route serves the pack and the masked file, by a word from a closed list.

const job = (kind: string, state: string) => ({ schema: 1, job: kind, state, error_code: null, started_at: "2026-12-26T09:00:00+00:00", finished_at: null });
const DONE = job("apply", "done");

let home: string;
beforeEach(async () => {
  home = await makeHome();
  vi.stubEnv("PREPGATE_HOME", home);
});
afterEach(async () => {
  vi.unstubAllEnvs();
  await rm(home, { recursive: true, force: true });
});

const get = (runId: string, file: string, headers: Record<string, string> = {}, method = "GET") =>
  GET(new Request(`http://127.0.0.1:3000/runs/${runId}/download/${file}`, { method, headers }), { params: Promise.resolve({ runId, file }) });

async function applied(runId = RUN_A, files?: Record<string, string>) {
  const dir = await writeRun(home, runId, runRecord(runId, { dataset_name: "Private book name" }), { job: DONE });
  await writeExports(dir, files);
  return dir;
}

/** The status of an answer whose body the test does not read. */
async function statusOf(response: Promise<Response>) {
  const { status, body } = await response;
  await body?.cancel();
  return status;
}

/** A refusal: its status, a fixed readable page, no file bytes, nothing about the run but its address. */
async function expectRefused(response: Response, status: number, sentence: string) {
  expect(response.status).toBe(status);
  expect(response.headers.get("content-type")).toBe("text/html; charset=utf-8");
  expect(response.headers.get("content-disposition")).toBeNull();
  expect(response.headers.get("cache-control")).toBe("no-store");
  expect(response.headers.get("x-content-type-options")).toBe("nosniff");
  const html = await response.text();
  expect(html).toContain(sentence);
  expect(html).toContain("<h1");
  for (const leak of ["SYN0001", "%PDF", "Private book name", home, "evidence_pack.pdf", "masked.csv"]) expect(html).not.toContain(leak);
  expect(bannedWordsIn(html)).toEqual([]);
  expect(html).not.toContain("\u2014");
}
const NOT_READY = "This run has no such file to download.";
const NOT_MATCHING = "The file was not sent.";

describe("criteria 3 and 5: what the route sends", () => {
  it("sends the pack whole, as a file to save", async () => {
    await applied();
    const response = await get(RUN_A, "pack");
    expect(response.status).toBe(200);
    expect(Object.fromEntries(response.headers)).toEqual({
      "content-type": "application/pdf",
      "content-disposition": `attachment; filename="prepgate-evidence-pack-${RUN_A.slice(0, 8)}.pdf"`,
      "x-content-type-options": "nosniff",
      "cache-control": "no-store, no-transform",
    });
    expect(await response.text()).toBe(PACK_BYTES);
  });

  it("sends the masked file the run wrote, CSV or XLSX", async () => {
    await applied(RUN_A);
    const csv = await get(RUN_A, "masked");
    expect(csv.headers.get("content-type")).toBe("text/csv; charset=utf-8");
    expect(csv.headers.get("content-disposition")).toBe(`attachment; filename="prepgate-masked-file-${RUN_A.slice(0, 8)}.csv"`);
    expect(await csv.text()).toBe(MASKED_BYTES);
    await applied(RUN_B, { "evidence_pack.pdf": PACK_BYTES, "masked.xlsx": "PK synthetic workbook" });
    const xlsx = await get(RUN_B, "masked");
    expect(xlsx.headers.get("content-type")).toBe("application/vnd.openxmlformats-officedocument.spreadsheetml.sheet");
    expect(xlsx.headers.get("content-disposition")).toBe(`attachment; filename="prepgate-masked-file-${RUN_B.slice(0, 8)}.xlsx"`);
    expect(await xlsx.text()).toBe("PK synthetic workbook");
  });

  it("a file larger than one read arrives whole", async () => {
    const big = "0123456789abcdef".repeat(200_000);
    await applied(RUN_A, { "evidence_pack.pdf": PACK_BYTES, "masked.csv": big });
    expect((await (await get(RUN_A, "masked")).text()) === big).toBe(true);
  });

  it("HEAD answers with the same headers and no body", async () => {
    await applied();
    const response = await get(RUN_A, "pack", {}, "HEAD");
    expect(response.status).toBe(200);
    expect(response.headers.get("content-type")).toBe("application/pdf");
    expect(response.body).toBeNull();
  });

  it("a visitor who leaves closes the file: before the body starts, part way, and after an early goodbye", async () => {
    const big = "0123456789abcdef".repeat(100_000);
    await applied(RUN_A, { "evidence_pack.pdf": PACK_BYTES, "masked.csv": big });
    const openFiles = async () => (await readdir("/dev/fd")).length;
    const before = await openFiles();
    const ask = async (leave: AbortController) =>
      GET(new Request(`http://127.0.0.1:3000/runs/${RUN_A}/download/masked`, { signal: leave.signal }), { params: Promise.resolve({ runId: RUN_A, file: "masked" }) });
    const unread = new AbortController();
    await ask(unread);
    unread.abort();
    const partWay = new AbortController();
    const reader = (await ask(partWay)).body!.getReader();
    await reader.read();
    partWay.abort();
    await expect(reader.read().then(() => reader.read())).rejects.toThrow("The file could not be read to its end.");
    const gone = new AbortController();
    gone.abort();
    await ask(gone);
    const cancelled = await ask(new AbortController());
    await cancelled.body!.cancel();
    await vi.waitFor(async () => expect(await openFiles()).toBe(before));
  });

  it("sends whatever the verdicts are: a scores.json that cannot be read changes nothing (D72)", async () => {
    const dir = await applied();
    await writeFile(path.join(dir, "bundle", "scores.json"), "{not json");
    expect(await statusOf(get(RUN_A, "pack"))).toBe(200);
    expect(await statusOf(get(RUN_A, "masked"))).toBe(200);
  });
});

describe("criterion 3: every other state is a 404 with a fixed sentence", () => {
  it.each([
    ["no job", undefined],
    ["Inspect done", job("inspect", "done")],
    ["Apply running", job("apply", "running")],
    ["Apply failed", { ...job("apply", "failed"), error_code: "ENGINE_INTERNAL" }],
    ["Apply cancelled", job("apply", "cancelled")],
    ["a job.json off its shape", { schema: 1, job: "apply", state: "finished" }],
  ])("%s, whatever the bundle holds", async (_, state) => {
    const dir = await writeRun(home, RUN_A, runRecord(RUN_A), { raw: true, job: state });
    await writeExports(dir);
    for (const file of ["pack", "masked"]) await expectRefused(await get(RUN_A, file), 404, NOT_READY);
  });

  it.each(["evidence_pack.pdf", "masked.csv", "manifest.json", "PACK", "..%2Frun.json", "../manifest.json", "constructor", "__proto__", "lineage", ""])(
    "only the two words of the closed list: %s is refused",
    async (word) => {
      await applied();
      await expectRefused(await get(RUN_A, word), 404, NOT_READY);
    },
  );

  it.each(["", "x", RUN_A.toUpperCase(), `../runs/${RUN_A}`, RUN_B])("an id that is no run: %s", async (runId) => {
    await applied();
    await expectRefused(await get(runId, "pack"), 404, NOT_READY);
  });

  it("a file that is not there, a link, or a folder is not served; nor is a bundle that is a link", async () => {
    const dir = await applied();
    const pack = path.join(dir, "bundle", "evidence_pack.pdf");
    const outside = path.join(home, "outside.pdf");
    await rename(pack, outside);
    await expectRefused(await get(RUN_A, "pack"), 404, NOT_READY);
    await symlink(outside, pack);
    await expectRefused(await get(RUN_A, "pack"), 404, NOT_READY);
    await rm(pack);
    await mkdir(pack);
    await expectRefused(await get(RUN_A, "pack"), 404, NOT_READY);
    expect(await statusOf(get(RUN_A, "masked"))).toBe(200);
    await rename(path.join(dir, "bundle"), path.join(home, "bundle-elsewhere"));
    await symlink(path.join(home, "bundle-elsewhere"), path.join(dir, "bundle"));
    await expectRefused(await get(RUN_A, "masked"), 404, NOT_READY);
  });
});

describe("criterion 4: the bytes are checked against the manifest first", () => {
  it("one byte changed, cut short or grown: refused, nothing sent", async () => {
    const dir = await applied();
    const masked = path.join(dir, "bundle", "masked.csv");
    await writeFile(masked, MASKED_BYTES.replace("tok_a1b2", "tok_a1b3"));
    await expectRefused(await get(RUN_A, "masked"), 500, NOT_MATCHING);
    await writeFile(masked, MASKED_BYTES);
    await truncate(masked, 10);
    await expectRefused(await get(RUN_A, "masked"), 500, NOT_MATCHING);
    await writeFile(masked, `${MASKED_BYTES}more\n`);
    await expectRefused(await get(RUN_A, "masked"), 500, NOT_MATCHING);
  });

  it.each([
    ["not JSON", "{"],
    ["not an object", "[]"],
    ["no files", "{}"],
    ["the file is not listed", '{"files": {}}'],
    ["a size that is no number", JSON.stringify({ files: { "masked.csv": { sha256: "a".repeat(64), size: "30" } } })],
    ["a hash that is no hash", JSON.stringify({ files: { "masked.csv": { sha256: "zz", size: MASKED_BYTES.length } } })],
  ])("a manifest that cannot say: %s", async (_, body) => {
    const dir = await applied();
    await writeFile(path.join(dir, "bundle", "manifest.json"), body);
    await expectRefused(await get(RUN_A, "masked"), 500, NOT_MATCHING);
  });

  it("no manifest at all is refused too", async () => {
    const dir = await applied();
    await rm(path.join(dir, "bundle", "manifest.json"));
    await expectRefused(await get(RUN_A, "pack"), 500, NOT_MATCHING);
  });

  it("the bytes checked are the bytes sent: a file put in its place meanwhile is not", async () => {
    const dir = await applied();
    const masked = path.join(dir, "bundle", "masked.csv");
    const response = await get(RUN_A, "masked");
    await rename(masked, `${masked}.old`);
    await writeFile(masked, "another file\n");
    expect(await response.text()).toBe(MASKED_BYTES);
    expect(await readFile(masked, "utf8")).toBe("another file\n");
  });
});

describe("criterion 5: another site cannot start a download", () => {
  it.each(["cross-site", "same-site", "SAME-ORIGIN", ""])("Sec-Fetch-Site %j is refused", async (site) => {
    await applied();
    await expectRefused(await get(RUN_A, "masked", { "sec-fetch-site": site }), 403, "The file was not sent.");
  });
  it.each(["same-origin", "none"])("Sec-Fetch-Site %s is served", async (site) => {
    await applied();
    expect(await statusOf(get(RUN_A, "masked", { "sec-fetch-site": site }))).toBe(200);
  });
});

describe("criterion 1: what the run page offers", () => {
  it("each file with its size, and the masked file's format", async () => {
    await applied(RUN_A);
    expect(await readDownloads(home, RUN_A)).toEqual({ pack: PACK_BYTES.length, masked: { format: "CSV", size: MASKED_BYTES.length } });
    const dir = await applied(RUN_B, { "masked.xlsx": "PK synthetic workbook" });
    expect(await readDownloads(home, RUN_B)).toEqual({ pack: null, masked: { format: "XLSX", size: 21 } });
    await rm(path.join(dir, "bundle", "masked.xlsx"));
    await symlink(path.join(home, "runs", RUN_A, "bundle", "masked.csv"), path.join(dir, "bundle", "masked.csv"));
    expect(await readDownloads(home, RUN_B)).toEqual({ pack: null, masked: null });
  });
});
