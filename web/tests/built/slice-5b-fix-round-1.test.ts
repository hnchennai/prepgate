import { chmod, rm, writeFile } from "node:fs/promises";
import { mkdirSync } from "node:fs";
import path from "node:path";
import { afterAll, beforeAll, describe, expect, it } from "vitest";
import { bannedWordsIn } from "../helpers/banned";
import { actionId } from "../helpers/actions";
import { SENTINELS, writeBundle } from "../helpers/bundle";
import { writeExports } from "../helpers/downloads";
import { deleteRecord, startFakeEngine, type FakeEngine } from "../helpers/fake-engine";
import { makeHome, runRecord, writeRun } from "../helpers/fixtures";
import { serverMarkersIn } from "../helpers/markers";
import { reviewBody } from "../helpers/review";
import { startNextServer, visibleText, type NextServer } from "../helpers/next-server";
import { rawRequest } from "../helpers/raw-http";

// Slice 5b, fix round 1, on the built app: the states a page must not take for others, and the words.

const id = (n: number) => `${n}`.repeat(8) + "8d7c6b5a4f3e2d1c0b9a8f7e";
const [JOB_BAD, RUN_BAD, RAW_SHUT, INSPECTED, APPLIED, EXPIRED, STUCK, ASIDE, HELD] = [1, 2, 3, 4, 5, 6, 7, 8, 9].map(id) as [string, string, string, string, string, string, string, string, string];
const job = (kind: "inspect" | "apply", state: string) => ({ schema: 1, job: kind, state, error_code: null, started_at: "2026-12-26T09:00:00+00:00", finished_at: null, step: null, rows: 400, pid: null });

const [UNMASKED, RUNNING, SWEPT, EARLY] = ["ab", "cd", "ef", "ba"].map((two) => two.repeat(4) + "8d7c6b5a4f3e2d1c0b9a8f7e") as [string, string, string, string];
let engine: FakeEngine;
let home: string;
let server: NextServer;
const page = async (address: string) => {
  const { status, html } = await server.get(address);
  expect(status, address).toBe(200);
  expect(bannedWordsIn(html)).toEqual([]);
  expect(serverMarkersIn(html, [home, engine.url])).toEqual([]);
  for (const sentinel of SENTINELS) expect(html).not.toContain(sentinel);
  expect(html).not.toContain("\u2014");
  return { html, text: visibleText(html) };
};

beforeAll(async () => {
  home = await makeHome();
  engine = await startFakeEngine("0.1.0", 5_000, { home });
  for (const [run, record] of [[JOB_BAD, runRecord(JOB_BAD)], [RUN_BAD, "{not json"]] as const) {
    const dir = await writeRun(home, run, record, { raw: true });
    await writeBundle(dir);
    await writeFile(path.join(dir, "job.json"), run === JOB_BAD ? '{"schema": 1, "job": "app' : JSON.stringify(job("apply", "running")));
  }
  await chmod(path.join(await writeRun(home, RAW_SHUT, runRecord(RAW_SHUT), { raw: true, job: job("inspect", "failed") }), "raw"), 0);
  await writeBundle(await writeRun(home, INSPECTED, runRecord(INSPECTED), { raw: true, job: job("inspect", "done") }));
  const applied = await writeRun(home, APPLIED, runRecord(APPLIED), { job: job("apply", "done") });
  await writeBundle(applied);
  await writeExports(applied);
  const expired = await writeRun(home, EXPIRED, runRecord(EXPIRED), { raw: true });
  await writeFile(path.join(expired, "expired.json"), JSON.stringify({ schema: 1, expired_at: "2026-12-26T10:00:00+00:00", idle_limit_minutes: 180, raw_deleted: false }));
  await writeRun(home, HELD, runRecord(HELD), { raw: true });
  const swept = await writeRun(home, SWEPT, runRecord(SWEPT), { job: job("inspect", "done") });
  await writeFile(path.join(swept, "expired.json"), JSON.stringify({ schema: 1, expired_at: "2026-12-26T10:00:00+00:00", idle_limit_minutes: 180, raw_deleted: true }));
  await writeFile(
    path.join(swept, "raw_deletion.json"),
    JSON.stringify({ schema: 1, job: "inspect", when: "idle_limit", deleted_at: "2026-12-26T10:00:00+00:00", sha256: "a".repeat(64), size_bytes: 7, verified_absent: true, reason: null }),
  );
  await writeRun(home, RUNNING, runRecord(RUNNING), { raw: true, job: job("inspect", "running") });
  const early = await writeRun(home, EARLY, runRecord(EARLY), { job: { ...job("inspect", "done"), finished_at: "2026-12-26T09:59:00+00:00" } });
  await writeBundle(early);
  await writeFile(path.join(early, "expired.json"), JSON.stringify({ schema: 1, expired_at: "2026-12-26T10:00:00+00:00", idle_limit_minutes: 180, raw_deleted: true }));
  engine.setReview(EARLY, { body: reviewBody({ editable: false, not_editable_because: "expired" }) });
  const unmasked = await writeRun(home, UNMASKED, runRecord(UNMASKED), { job: job("apply", "done") });
  await writeBundle(unmasked);
  await writeExports(unmasked);
  await rm(path.join(unmasked, "bundle", "masked.csv"));
  mkdirSync(path.join(home, "deleted-runs"), { recursive: true });
  mkdirSync(path.join(home, "deleting", ASIDE), { recursive: true });
  for (const run of [STUCK, ASIDE]) await writeFile(path.join(home, "deleted-runs", `${run}.json`), JSON.stringify(deleteRecord(run, false)));
  server = await startNextServer({ PREPGATE_HOME: home, PREPGATE_ENGINE_URL: engine.url });
});
afterAll(async () => {
  await server?.stop();
  await engine?.close();
  await chmod(path.join(home, "runs", RAW_SHUT, "raw"), 0o700);
  await rm(home, { recursive: true, force: true });
});

const OFFERS = ["Start Inspect", "Cancel Inspect", "Cancel Apply", "Delete this run", "Open the review", "Inspect has not started"];

/** Whether the page reads itself again: the one `active` the browser is sent. */
const refreshes = (html: string) => {
  const found = [...html.matchAll(/\\"active\\":(true|false)/g)].map((m) => m[1]);
  expect(found).toHaveLength(1);
  return found[0] === "true";
};

describe("item 3: a state that cannot be read", () => {
  it.each([
    ["job.json", JOB_BAD, "This run's state could not be read"],
    ["run.json, while a job runs", RUN_BAD, "This run's record could not be read."],
  ])("%s: said, with nothing offered that starts, cancels or deletes", async (_, run, words) => {
    const { html, text } = await page(`/runs/${run}`);
    expect(text).toContain(words);
    expect(text).toContain("This page tries again by itself.");
    // Item 6 of round 2: and it does try again.
    expect(refreshes(html)).toBe(true);
    for (const offer of OFFERS) expect(text, offer).not.toContain(offer);
    expect(html).not.toContain("<dialog");
  });
  it("the readiness page does not say that Apply has not run", async () => {
    for (const run of [JOB_BAD, RUN_BAD]) {
      const { html, text } = await page(`/runs/${run}/readiness`);
      expect(text).toContain("This run's state could not be read.");
      expect(text).not.toContain("Apply has not run");
      // Round 3, item 5: and it does read itself again.
      expect(refreshes(html)).toBe(true);
    }
  });
});

it("item 7: raw/ that cannot be read is not said to be empty", async () => {
  const { text } = await page(`/runs/${RAW_SHUT}`);
  expect(text).toContain("could not be read, so whether the file is still there is not known.");
  expect(text).not.toContain("no longer in this run's folder");
});

it("item 15: a delete asked with no word of where it came from is refused before the engine is asked", async () => {
  const port = Number(new URL(server.url).port);
  const post = (headers: Record<string, string>) =>
    rawRequest(port, "POST", `/runs/${HELD}`, { host: `127.0.0.1:${port}`, "next-action": actionId("deleteRun"), accept: "text/x-component", "content-type": "text/plain;charset=UTF-8", ...headers }, JSON.stringify([HELD]));
  const asked = () => engine.requests.filter((r) => r.method === "DELETE").length;
  const refused = await post({});
  expect(refused.body).toContain("This was not asked from PrepGate's own page. Nothing was deleted.");
  expect(asked()).toBe(0);
  await post({ "sec-fetch-site": "same-origin" });
  expect(asked()).toBe(1);
});

it("round 2, item 4: a store that is not sound says what to check, its own folder too", async () => {
  const port = Number(new URL(server.url).port);
  engine.setDelete({ status: 500, code: "HTTP_DELETE_UNAVAILABLE" });
  const headers = { host: `127.0.0.1:${port}`, "next-action": actionId("deleteRun"), accept: "text/x-component", "content-type": "text/plain;charset=UTF-8", "sec-fetch-site": "same-origin" };
  const { body } = await rawRequest(port, "POST", `/runs/${INSPECTED}`, headers, JSON.stringify([INSPECTED]));
  expect(body).toContain('Check that PrepGate\'s folder is on one disk, has free space, holds no links to other folders, and still has its own \\"deleting\\" folder. If that folder is missing, restart the engine to make it again. Then try again.');
});

it("round 2, item 6: a page reads itself again while a job runs, and not while the run is at rest", async () => {
  expect(refreshes((await page(`/runs/${RUNNING}`)).html)).toBe(true);
  for (const run of [INSPECTED, APPLIED, EXPIRED, RAW_SHUT]) expect(refreshes((await page(`/runs/${run}`)).html), run).toBe(false);
});

it("round 2, items 3 and 6: the reason a run expired is on its page once, beside the file's record", async () => {
  const { text } = await page(`/runs/${SWEPT}`);
  expect(text).toContain("The uploaded file was deleted, and the engine checked it is gone.");
  expect(text.split("before Apply was started.").length - 1).toBe(1);
});

it.each(["", "/review", "/readiness"])("round 3, item 5: a run that expired before its limit gives the true reason on its page%s", async (at) => {
  const { text } = await page(`/runs/${EARLY}${at}`);
  expect(text).toContain("The uploaded file was no longer there to mask. Apply is not offered.");
  expect(text).not.toContain("before Apply was started.");
});

it("round 2, item 7: a done Apply whose masked file is gone is not ready for review", async () => {
  const { text } = await page(`/runs/${UNMASKED}`);
  expect(text).toContain("The masked file is not in this run's folder. Start a new run with the original file to write it again.");
  for (const words of ["Ready for review", "Not started", "Open the review"]) expect(text).not.toContain(words);
});

it("round 2, item 8: a state that stays unreadable has a way on", async () => {
  const { text } = await page(`/runs/${JOB_BAD}`);
  expect(text).toContain(
    "A job may be running on it, so nothing can be started, cancelled or deleted now. Nothing was changed. This page tries again by itself. If this stays, the run's record may be damaged: start a new run with the original file.",
  );
});

describe("the screens", () => {
  it("items 21, 27, 28: after Apply, Readiness then Downloads, what Inspect found, and an underlined way back", async () => {
    const { html, text } = await page(`/runs/${APPLIED}`);
    const at = ['data-testid="readiness-summary"', 'data-testid="downloads"'].map((mark) => html.indexOf(mark));
    expect(text).toContain("What Inspect found");
    expect(at[0]).toBeGreaterThan(0);
    expect(at[0]).toBeLessThan(at[1]!);
    expect(text).not.toContain("Inspect is done");
    const crumbs = [`/runs/${APPLIED}`, `/runs/${APPLIED}/readiness`].map(async (address) => {
      const link = /<header[\s\S]*?(<a [^>]*href="\/"[^>]*>)/.exec((await page(address)).html.split("<main")[1]!)![1]!;
      expect(link).toContain("underline");
    });
    await Promise.all(crumbs);
  });
  it("item 22: after Inspect the primary button opens the review", async () => {
    const { html, text } = await page(`/runs/${INSPECTED}`);
    const link = /<a [^>]*data-testid="review-link"[^>]*>/.exec(html)![0];
    expect(link).toContain('data-slot="button"');
    expect(link).toContain("bg-accent");
    expect(text).toContain("Inspect is done");
  });
  it("items 25, 27: an expired run whose file is still there says so, with the limit of its own record, once", async () => {
    const { text } = await page(`/runs/${EXPIRED}`);
    expect(text).toContain("Expired, raw file still in the run folder");
    expect(text).toContain("This run passed its 3-hour limit before Apply was started.");
    expect(text.split("before Apply was started.").length - 1).toBe(1);
    expect(text).toContain("If this stays, check the run folder and delete the file by hand.");
    const review = await page(`/runs/${EXPIRED}/readiness`);
    expect(review.text).toContain("This run passed its 3-hour limit before Apply was started.");
  });
  it("item 26: the runs list names every delete that has not ended, each once", async () => {
    const words = [
      `Run ${ASIDE.slice(0, 8)} is not fully deleted. Some of its files are still on this computer. The engine tries again each minute while it is running.`,
      `The delete of run ${STUCK.slice(0, 8)} is not finished. The engine tries again each minute while it is running.`,
    ];
    for (const address of ["/", `/?deleted=${ASIDE}`]) {
      const { text } = await page(address);
      for (const line of words) expect(text.split(line).length - 1, address).toBe(1);
    }
  });
  it("item 28: a refusal page has DESIGN.md's type and its own title", async () => {
    const { status, html } = await server.get(`/runs/${INSPECTED}/download/pack`);
    expect(status).toBe(404);
    expect(html).toContain("<title>File not sent. PrepGate</title>");
    expect(html).toContain("font:14px/1.5 Inter,");
    expect(html).toContain("h1{font-size:28px;line-height:1.2;");
    expect(html).not.toContain("Plex");
  });
});
