import { readFileSync, truncateSync } from "node:fs";
import { access, mkdir, rm, writeFile } from "node:fs/promises";
import http from "node:http";
import path from "node:path";
import { afterAll, beforeAll, describe, expect, it } from "vitest";
import { DOWNLOAD_REFUSALS } from "@/lib/downloads";
import { bannedWordsIn } from "../helpers/banned";
import { actionId, postAction } from "../helpers/actions";
import { SENTINELS, writeBundle } from "../helpers/bundle";
import { MASKED_BYTES, PACK_BYTES, sha256Of, writeExports } from "../helpers/downloads";
import { deleteRecord, startFakeEngine, type FakeEngine } from "../helpers/fake-engine";
import { makeHome, runRecord, writeRun } from "../helpers/fixtures";
import { deleted, lineageOf, notDeleted, other, writeLineage } from "../helpers/lineage";
import { serverMarkersIn } from "../helpers/markers";
import { startNextServer, visibleText, type NextServer } from "../helpers/next-server";
import { rawRequest } from "../helpers/raw-http";
import { WEB } from "../helpers/source";

// Slice 5b on the built app: downloads, the raw file's record, and deleting a run.

const APPLIED = "8a9b0c1d2e3f405162738495a6b7c8d9";
const BROKEN_SCORES = "9b0c1d2e3f405162738495a6b7c8d9e0";
const TAMPERED = "a0b1c2d3e4f5061728394a5b6c7d8e9f";
const FAILED = "d3e4f5061728394a5b6c7d8e9fa0b1c2";
const UNKNOWN = "ffffffffffffffffffffffffffffffff";
const BIG = "b1c2d3e4f5061728394a5b6c7d8e9fa0";
const CUT = "c2d3e4f5061728394a5b6c7d8e9fa0b1";
const REFUSED = "061728394a5b6c7d8e9fa0b1c2d3e4f5";
const EXPIRED = "161728394a5b6c7d8e9fa0b1c2d3e4f5";
const NO_RECORD = "261728394a5b6c7d8e9fa0b1c2d3e4f5";
const KEPT = "361728394a5b6c7d8e9fa0b1c2d3e4f5";
const DOOMED = "461728394a5b6c7d8e9fa0b1c2d3e4f5";
const RUNNING = "561728394a5b6c7d8e9fa0b1c2d3e4f5";
const UNREADABLE = "661728394a5b6c7d8e9fa0b1c2d3e4f5";
const STUCK = "761728394a5b6c7d8e9fa0b1c2d3e4f5";
const BIG_BYTES = 40 * 1024 * 1024;

const scoresFixture = readFileSync(path.join(WEB, "tests", "fixtures", "readiness", "defaults", "scores.json"), "utf8");
const job = (kind: "inspect" | "apply", state: string) => ({
  schema: 1,
  job: kind,
  state,
  error_code: state === "failed" ? "ENGINE_INTERNAL" : null,
  started_at: "2026-12-26T09:00:00+00:00",
  finished_at: "2026-12-26T09:01:00+00:00",
  step: null,
  rows: 400,
  pid: null,
});

const SHA_FAILED = "1".repeat(64);
const SHA_REFUSED = "2".repeat(64);

let engine: FakeEngine;
let home: string;
let server: NextServer;

function expectSafe(html: string) {
  expect(bannedWordsIn(html)).toEqual([]);
  expect(serverMarkersIn(html, [home, engine.url])).toEqual([]);
  for (const sentinel of SENTINELS) expect(html).not.toContain(sentinel);
  expect(html).not.toContain("\u2014");
}

beforeAll(async () => {
  home = await makeHome();
  engine = await startFakeEngine("0.1.0", 5_000, { home });
  for (const [id, state, scores] of [[APPLIED, "done", scoresFixture], [BROKEN_SCORES, "done", "{not json"], [TAMPERED, "done", scoresFixture], [FAILED, "failed", scoresFixture]] as const) {
    const dir = await writeRun(home, id, runRecord(id, { dataset_name: "Downloaded synthetic book" }), { job: job("apply", state) });
    await writeBundle(dir);
    await writeExports(dir);
    await writeFile(path.join(dir, "bundle", "scores.json"), scores);
  }
  await writeFile(path.join(home, "runs", TAMPERED, "bundle", "masked.csv"), MASKED_BYTES.replace("tok_", "TOK_"));
  for (const id of [BIG, CUT]) {
    const big = await writeRun(home, id, runRecord(id), { job: job("apply", "done") });
    await writeExports(big, { "evidence_pack.pdf": PACK_BYTES, "masked.csv": Buffer.alloc(BIG_BYTES, "0123456789abcde\n") });
  }
  // Part B: one run for each way the uploaded file goes. raw/ is there and empty, as the engine leaves it.
  const lineageFor = [
    [APPLIED, lineageOf(other(), deleted(), other(1), other(2))],
    [FAILED, lineageOf(other(), notDeleted("delete_failed", "after_failure"), deleted({ when: "after_job", sha256: SHA_FAILED }))],
  ] as const;
  for (const [id, text] of lineageFor) {
    await writeLineage(path.join(home, "runs", id), text);
    await mkdir(path.join(home, "runs", id, "raw"));
  }
  const beside = (o: Record<string, unknown>) => JSON.stringify({ schema: 1, job: "sheets", when: "after_job", deleted_at: "2026-12-26T10:00:00+00:00", sha256: SHA_REFUSED, size_bytes: 512, verified_absent: true, reason: null, ...o });
  const refused = await writeRun(home, REFUSED, runRecord(REFUSED), { job: { ...job("inspect", "failed"), error_code: "WORKBOOK_ENCRYPTED" } });
  await writeFile(path.join(refused, "raw_deletion.json"), beside({}));
  const expired = await writeRun(home, EXPIRED, runRecord(EXPIRED));
  await writeFile(path.join(expired, "raw_deletion.json"), beside({ job: null, when: "idle_limit" }));
  await writeFile(path.join(expired, "expired.json"), JSON.stringify({ schema: 1, expired_at: "2026-12-26T10:00:00+00:00", idle_limit_minutes: 120, raw_deleted: true }));
  const noRecord = await writeRun(home, NO_RECORD, runRecord(NO_RECORD), { job: job("inspect", "cancelled") });
  for (const dir of [refused, expired, noRecord]) await mkdir(path.join(dir, "raw"));
  const doomed = await writeRun(home, DOOMED, runRecord(DOOMED, { dataset_name: "Doomed synthetic book" }), { raw: true, job: job("inspect", "done") });
  await writeBundle(doomed);
  await writeRun(home, RUNNING, runRecord(RUNNING), { raw: true, job: job("inspect", "running") });
  await writeRun(home, UNREADABLE, "{not json", { raw: true });
  await writeRun(home, STUCK, runRecord(STUCK), { raw: true });
  await writeRun(home, KEPT, runRecord(KEPT), { raw: true, job: job("inspect", "failed") });
  server = await startNextServer({ PREPGATE_HOME: home, PREPGATE_ENGINE_URL: engine.url });
});

afterAll(async () => {
  const log = server?.output() ?? "";
  for (const text of ["Downloaded synthetic book", "SYN0001", ...SENTINELS]) expect(log).not.toContain(text);
  await server?.stop();
  await engine?.close();
  await rm(home, { recursive: true, force: true });
});

const portOf = () => Number(new URL(server.url).port);
const ask = (path: string, headers: Record<string, string> = {}, method = "GET") => rawRequest(portOf(), method, path, { host: `127.0.0.1:${portOf()}`, ...headers });

describe("part A: downloads", () => {
  it("criteria 1, 2: the run page offers both files with sizes and lists each verdict once, with the outreach mark", async () => {
    const { status, html } = await server.get(`/runs/${APPLIED}`);
    expect(status).toBe(200);
    const text = visibleText(html);
    expect(text).toContain(`Evidence pack (PDF) ${PACK_BYTES.length} bytes`);
    expect(text).toContain(`Masked file (CSV) ${MASKED_BYTES.length} bytes`);
    expect(html.split('data-testid="readiness-line"').length - 1).toBe(3);
    expect(html.split('data-testid="readiness-summary"').length - 1).toBe(1);
    expect(text).toContain("The masked file is not for live outreach.");
    expectSafe(html);
  });

  it("criterion 2: with scores.json broken, the page says so and the downloads work", async () => {
    const { html } = await server.get(`/runs/${BROKEN_SCORES}`);
    expect(visibleText(html)).toContain("The readiness results of this run could not be read.");
    expect(html).toContain('data-testid="download-pack"');
    expect((await ask(`/runs/${BROKEN_SCORES}/download/pack`)).body).toBe(PACK_BYTES);
  });

  it("criteria 3 to 5: both files arrive whole, with every header, the proxy's frame headers among them", async () => {
    for (const [word, bytes, type, name] of [
      ["pack", PACK_BYTES, "application/pdf", "prepgate-evidence-pack-8a9b0c1d.pdf"],
      ["masked", MASKED_BYTES, "text/csv; charset=utf-8", "prepgate-masked-file-8a9b0c1d.csv"],
    ] as const) {
      const res = await ask(`/runs/${APPLIED}/download/${word}`, { "accept-encoding": "gzip, deflate, br" });
      expect(res.status).toBe(200);
      // The bytes checked are the bytes sent: Next.js would otherwise compress the CSV on the way.
      expect(res.headers["content-encoding"]).toBeUndefined();
      expect(res.body).toBe(bytes);
      expect(res.headers).toMatchObject({
        "content-type": type,
        "content-disposition": `attachment; filename="${name}"`,
        "x-content-type-options": "nosniff",
        "cache-control": "no-store, no-transform",
        "x-frame-options": "DENY",
        "content-security-policy": expect.stringContaining("frame-ancestors 'none'"),
      });
    }
    const head = await ask(`/runs/${APPLIED}/download/pack`, {}, "HEAD");
    expect([head.status, head.headers["content-type"], head.body]).toEqual([200, "application/pdf", ""]);
  });

  it("criterion 5: another Host, or another site, gets nothing", async () => {
    const host = await ask(`/runs/${APPLIED}/download/masked`, { host: "evil.test" });
    expect(host.status).toBe(403);
    expect(host.body).not.toContain("SYN0001");
    const site = await ask(`/runs/${APPLIED}/download/masked`, { "sec-fetch-site": "cross-site" });
    expect(site.status).toBe(403);
    expect(visibleText(site.body)).toContain(DOWNLOAD_REFUSALS.other_site.what);
  });

  it("criteria 3, 4, 6: refusals are readable pages with the right status and no byte of the file", async () => {
    for (const [address, status, words] of [
      [`/runs/${FAILED}/download/masked`, 404, DOWNLOAD_REFUSALS.missing],
      [`/runs/${APPLIED}/download/lineage`, 404, DOWNLOAD_REFUSALS.missing],
      [`/runs/${TAMPERED}/download/masked`, 500, DOWNLOAD_REFUSALS.not_matching],
    ] as const) {
      const res = await ask(address);
      expect(res.status, address).toBe(status);
      expect(res.headers["content-type"]).toBe("text/html; charset=utf-8");
      expect(res.headers["x-frame-options"]).toBe("DENY");
      expect(res.headers["content-disposition"]).toBeUndefined();
      expect(visibleText(res.body)).toContain(words.what);
      expect(res.body).not.toContain("SYN0001");
      expectSafe(res.body);
    }
    // A failed Apply left files in the bundle: the run page offers none of them.
    expect((await server.get(`/runs/${FAILED}`)).html).not.toContain("/download/");
    const unknown = await ask(`/runs/${UNKNOWN}/download/pack`);
    expect(unknown.status).toBe(404);
    expect(visibleText(unknown.body)).toContain("There is no run or page at this address.");
  });

  it("a file cut short while it is sent breaks the transfer: the browser never keeps a short file as a whole one", async () => {
    // Next.js drops Content-Length from every route handler, so this is what a short file rests on.
    const masked = path.join(home, "runs", CUT, "bundle", "masked.csv");
    const ended = await new Promise<{ complete: boolean; got: number }>((resolve, reject) => {
      const req = http.get({ host: "127.0.0.1", port: portOf(), path: `/runs/${CUT}/download/masked` }, (res) => {
        let got = 0;
        res.once("readable", () => {
          truncateSync(masked, 1024);
          res.on("data", (chunk: Buffer) => (got += chunk.length));
        });
        res.on("error", () => undefined);
        res.on("close", () => resolve({ complete: res.complete, got }));
      });
      req.on("error", reject);
    });
    expect(ended.complete).toBe(false);
    expect(ended.got).toBeLessThan(BIG_BYTES);
  });

  it("a visitor who leaves part way does not hurt the server, and a large file arrives with its own hash", async () => {
    await new Promise<void>((resolve, reject) => {
      const req = http.get({ host: "127.0.0.1", port: portOf(), path: `/runs/${BIG}/download/masked` }, (res) => {
        res.once("data", () => {
          res.destroy();
          resolve();
        });
      });
      req.on("error", reject);
    });
    const res = await fetch(`${server.url}/runs/${BIG}/download/masked`);
    const bytes = Buffer.from(await res.arrayBuffer());
    const manifest = JSON.parse(readFileSync(path.join(home, "runs", BIG, "bundle", "manifest.json"), "utf8")) as { files: Record<string, { sha256: string }> };
    expect(sha256Of(bytes)).toBe(manifest.files["masked.csv"]!.sha256);
    expect(server.output()).not.toMatch(/FileHandle|uncaught|unhandled/i);
  });
});

describe("part B: the uploaded file's record", () => {
  const panel = (html: string) => {
    const start = html.indexOf('data-testid="raw-file"');
    return start < 0 ? null : visibleText(html.slice(start - 200, html.indexOf("</section>", start))).trim();
  };

  it.each([
    ["after Apply, from lineage", APPLIED, "a".repeat(64), "Apply no longer needed the file."],
    ["a failed Apply whose retry is in lineage", FAILED, SHA_FAILED, "Apply failed."],
    ["a refused file", REFUSED, SHA_REFUSED, "Inspect failed."],
    // The page gives an expired run's reason above, once (fix round 1, item 27).
    ["the idle limit", EXPIRED, SHA_REFUSED, "(file fingerprint)"],
  ])("criteria 7, 9: %s: the whole hash, why, and that it was checked, said once", async (_, id, sha, why) => {
    const { html } = await server.get(`/runs/${id}`);
    const shown = panel(html)!;
    expect(shown).toContain("The uploaded file was deleted, and the engine checked it is gone.");
    expect(shown).toContain(sha);
    expect(shown).toContain(why);
    expect(shown).toContain("IST");
    expect(visibleText(html)).not.toContain("no longer in this run's folder");
    expect(html.split(sha).length - 1, "rendered once, and once in the page's data").toBeLessThanOrEqual(2);
    expectSafe(html);
  });

  it("criterion 7: with no record, or a file still there, it says so and shows no hash", async () => {
    const none = panel((await server.get(`/runs/${NO_RECORD}`)).html)!;
    expect(none).toContain("No record of its deletion could be read.");
    const kept = panel((await server.get(`/runs/${KEPT}`)).html)!;
    expect(kept).toContain("The uploaded file is still in this run's folder.");
    for (const shown of [none, kept]) {
      expect(shown).not.toMatch(/[0-9a-f]{64}/);
      expect(shown).not.toContain("checked");
    }
  });

  it("criterion 9: the expired line agrees with the record", async () => {
    expect(visibleText((await server.get(`/runs/${EXPIRED}`)).html)).toContain("Expired, raw file deleted");
  });
});

describe("part C: deleting a run", () => {
  const press = (id: string) => postAction(server.url, `/runs/${id}`, actionId("deleteRun"), [id]);
  const kept = (id: string) => access(path.join(home, "runs", id)).then(() => true, () => false);
  const line = (html: string) => /<div [^>]*data-testid="deleted-run"[\s\S]*?<\/div>/.exec(html)?.[0] ?? null;

  it("criterion 14: offered on a run with no job running, an unreadable one too; a running run says to cancel first", async () => {
    for (const id of [DOOMED, APPLIED, FAILED, EXPIRED, KEPT, UNREADABLE]) {
      const { html } = await server.get(`/runs/${id}`);
      expect(html, id).toContain('data-testid="delete-run"');
      expect(html, id).not.toContain('data-testid="delete-later"');
      expectSafe(html);
    }
    const { html } = await server.get(`/runs/${RUNNING}`);
    expect(html).not.toContain('data-testid="delete-run"');
    expect(visibleText(html)).toContain("To delete this run, cancel the job first.");
  });

  it("D71: the runs list has no delete button", async () => {
    expect((await server.get("/")).html).not.toContain("Delete this run");
  });

  it("criterion 14: each refusal is a fixed sentence, never the engine's, and the run stays", async () => {
    engine.setDelete({ status: 409, code: "HTTP_CONFLICT" });
    for (const [id, words] of [[DOOMED, "The engine is working on this run, so this press did not delete it."], [RUNNING, "A job is running for this run, so it was not deleted."]] as const) {
      const res = await press(id);
      expect(res.redirect).toBeNull();
      expect(res.body).toContain(words);
      expect(res.body).not.toContain("The engine's own sentence");
      expect(await kept(id)).toBe(true);
    }
    engine.setDelete("drop");
    expect((await press(DOOMED)).body).toContain("whether the run was deleted is not known");
    engine.setDelete({ status: 500, code: "HTTP_INTERNAL_ERROR" });
    expect((await press(DOOMED)).body).toContain("The engine server failed. Details are withheld.");
    expect(await kept(DOOMED)).toBe(true);
    engine.setDelete("delete");
  });

  it("criterion 15: a delete lands on the list, which says so from the record; every page of the run is then 404", async () => {
    const res = await press(DOOMED);
    expect(res.redirect).toContain(`/?deleted=${DOOMED}`);
    expect(await kept(DOOMED)).toBe(false);
    for (let reload = 0; reload < 2; reload++) {
      const { status, html } = await server.get(`/?deleted=${DOOMED}`);
      expect(status).toBe(200);
      expect(visibleText(line(html)!).trim()).toBe("Run 46172839 was deleted.");
      expect(visibleText(html)).not.toContain("Doomed synthetic book");
      expectSafe(html);
    }
    for (const page of ["", "/profile", "/checks", "/review", "/readiness", "/download/pack", "/download/masked"]) {
      expect((await server.get(`/runs/${DOOMED}${page}`)).status, page).toBe(404);
    }
    // Pressed again from another tab that still shows the run: the same true line.
    expect((await press(DOOMED)).redirect).toContain(`/?deleted=${DOOMED}`);
  });

  it("criterion 15: a delete that could not finish is said as that, until its record says otherwise", async () => {
    engine.setDelete("unfinished");
    expect((await press(STUCK)).redirect).toContain(`/?deleted=${STUCK}`);
    engine.setDelete("delete");
    expect(visibleText(line((await server.get(`/?deleted=${STUCK}`)).html)!)).toContain("Run 76172839 is not fully deleted. Some of its files are still on this computer.");
    expect((await server.get(`/runs/${STUCK}`)).status).toBe(404);
    await writeFile(path.join(home, "deleted-runs", `${STUCK}.json`), JSON.stringify(deleteRecord(STUCK)));
    expect(visibleText(line((await server.get(`/?deleted=${STUCK}`)).html)!)).toContain("Run 76172839 was deleted.");
  });

  it("criterion 15: the address alone claims nothing", async () => {
    for (const query of [`deleted=${APPLIED}`, `deleted=${UNKNOWN}`, "deleted=..%2F..%2Fetc", "deleted=%3Cscript%3E", `deleted=${DOOMED}&deleted=${DOOMED}`, "deleted="]) {
      const { status, html } = await server.get(`/?${query}`);
      expect(status).toBe(200);
      expect(line(html), query).toBeNull();
    }
  });
});
