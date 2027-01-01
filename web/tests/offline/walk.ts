import { spawn, type ChildProcess } from "node:child_process";
import path from "node:path";
import { actionId, postAction } from "../helpers/actions";
import { visibleText } from "../helpers/next-server";
import { REPO } from "../helpers/source";
import { confirmHighRoles, draftBody, draftFromReview, parseReview, withAction, withText, type Draft, type Review } from "@/lib/review-view";
import { sampleFields, type Sample } from "@/lib/samples";
import { USE_CASES } from "@/lib/upload-rules";
import { loadsOf } from "../helpers/urls";

// Drives PrepGate as a person does: ./prepgate itself, the pages, and the server actions the
// buttons call. Every page it opens is kept, so a test can look at all of them together.

export interface Page {
  path: string;
  html: string;
  text: string;
  link: string | null;
}

/** Runs ./prepgate with the words given, to its end. */
export async function command(args: string[], env: Record<string, string>): Promise<{ code: number | null; out: string }> {
  const child = spawn(path.join(REPO, "prepgate"), args, { env: { ...process.env, ...env }, stdio: ["ignore", "pipe", "pipe"] });
  let out = "";
  child.stdout.on("data", (d) => (out += String(d)));
  child.stderr.on("data", (d) => (out += String(d)));
  const code = await new Promise<number | null>((resolve) => child.once("exit", resolve));
  return { code, out };
}

export class Running {
  readonly pages: Page[] = [];
  private constructor(
    private readonly child: ChildProcess,
    readonly url: string,
    readonly engineUrl: string,
    private readonly output: () => string,
  ) {}

  static async start(port: number, enginePort: number, env: Record<string, string>): Promise<Running> {
    const child = spawn(path.join(REPO, "prepgate"), ["--port", String(port), "--engine-port", String(enginePort)], {
      env: { ...process.env, ...env },
      stdio: ["ignore", "pipe", "pipe"],
    });
    let out = "";
    child.stdout.on("data", (d) => (out += String(d)));
    child.stderr.on("data", (d) => (out += String(d)));
    const deadline = Date.now() + 120_000;
    while (!out.includes("PrepGate is running.")) {
      if (child.exitCode !== null || child.signalCode !== null || Date.now() > deadline) throw new Error(`./prepgate did not come up:\n${out}`);
      await new Promise((r) => setTimeout(r, 50));
    }
    return new Running(child, `http://127.0.0.1:${port}`, `http://127.0.0.1:${enginePort}`, () => out);
  }

  said = () => this.output();

  /** Asks it to stop, as Ctrl-C does, and gives its exit code. */
  async stop(): Promise<number | null> {
    if (this.child.exitCode !== null) return this.child.exitCode;
    const ended = new Promise<number | null>((resolve) => this.child.once("exit", resolve));
    this.child.kill("SIGINT");
    return ended;
  }

  /** Opens a page, and each file it loads. Nothing may be named on another host. */
  async open(pathname: string): Promise<Page> {
    const res = await fetch(`${this.url}${pathname}`, { redirect: "manual", signal: AbortSignal.timeout(30_000) });
    const html = await res.text();
    if (res.status !== 200) throw new Error(`${pathname.replace(/[0-9a-f]{32}/, "<run>")} answered ${res.status}`);
    const page = { path: pathname, html, text: visibleText(html), link: res.headers.get("link") };
    this.pages.push(page);
    return page;
  }

  /** Fetches what the pages opened so far load, once each. */
  async loadEverything(): Promise<string[]> {
    const files = new Set(this.pages.flatMap((p) => loadsOf(p.html, p.link)).map((u) => new URL(u, this.url)).filter((u) => u.pathname.startsWith("/_next/")).map((u) => u.href));
    const bad: string[] = [];
    for (const file of files) {
      const res = await fetch(file);
      await res.arrayBuffer();
      if (res.status !== 200) bad.push(`${res.status} ${new URL(file).pathname}`);
    }
    if (files.size === 0) bad.push("no file was found on any page");
    return bad;
  }

  /** Chooses a sample and presses "Upload and inspect". Gives the run's id. */
  async uploadSample(sample: Sample): Promise<string> {
    const form = new FormData();
    form.set("sample", sample.word);
    form.set("synthetic", "yes");
    for (const { id } of USE_CASES) form.append("use_cases", id);
    for (const [name, value] of Object.entries(sampleFields(sample))) form.set(name, value);
    const res = await postAction(this.url, "/upload", actionId("uploadAndInspect"), [form]);
    const id = /^\/runs\/([0-9a-f]{32});/.exec(res.redirect ?? "")?.[1];
    if (id === undefined) throw new Error(`The upload did not open a run page (${res.status}).`);
    return id;
  }

  /** Opens the run page until its job has ended, as LiveRefresh does. */
  async untilDone(runId: string, done: string): Promise<Page> {
    const deadline = Date.now() + 240_000;
    for (;;) {
      const page = await this.open(`/runs/${runId}`);
      if (page.text.includes(done)) return page;
      const stopped = /data-testid="(stopped|expired|no-file|start-problem)"[\s\S]*/.exec(page.html)?.[0];
      if (stopped !== undefined || Date.now() > deadline) throw new Error(`The run did not get to "${done}". ${visibleText((stopped ?? "").replace(/^[^>]*>/, "")).slice(0, 300)}`);
      this.pages.pop();
      await new Promise((r) => setTimeout(r, 300));
    }
  }

  async review(runId: string): Promise<Review> {
    const res = await fetch(`${this.engineUrl}/runs/${runId}/review`);
    const review = parseReview(await res.json());
    if (review === null) throw new Error("The review could not be read.");
    return review;
  }

  private async action(runId: string, page: string, name: string, args: unknown[]) {
    return postAction(this.url, `/runs/${runId}${page}`, actionId(name), args);
  }

  async save(runId: string, draft: Draft): Promise<void> {
    const res = await this.action(runId, "/review", "saveReviewDraft", [runId, draftBody(draft)]);
    if (!res.body.includes('"kind":"saved"')) throw new Error("The review was not saved.");
  }

  async apply(runId: string): Promise<void> {
    const res = await this.action(runId, "/review", "applyReview", [runId]);
    if (res.redirect === null) throw new Error("Apply did not start.");
  }

  async remove(runId: string): Promise<string> {
    const res = await this.action(runId, "", "deleteRun", [runId]);
    if (res.redirect === null) throw new Error("The run was not deleted.");
    return res.redirect.split(";")[0]!;
  }
}

/** Keep one column with a reason. Its place comes from the file's own header. */
export const keepWithReason = (draft: Draft, position: number, reason: string) => withText(withAction(draft, position, "keep"), position, "keep_reason", reason);
export { confirmHighRoles, draftFromReview };
