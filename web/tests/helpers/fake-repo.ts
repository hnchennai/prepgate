import { spawn, spawnSync, type ChildProcess } from "node:child_process";
import { chmodSync, cpSync, existsSync, mkdirSync, mkdtempSync, readdirSync, readFileSync, realpathSync, rmSync, symlinkSync, writeFileSync } from "node:fs";
import os from "node:os";
import path from "node:path";
import { freePort } from "./fake-engine";
import { REPO } from "./source";

// A small copy of the repo for the start command: the real `prepgate` and tools/, with stand-ins
// for uv, pnpm, the engine, Next.js and the generator. Nothing real is installed or built, no
// network is used, and what each stand-in was asked is written to a list.

const FAKE_UV = `
const fs = require("fs"), path = require("path");
const args = process.argv.slice(2), here = process.cwd();
if (args[0] === "--version") { console.log("uv " + (fake.FAKE_UV_VERSION || "0.10.6") + " (fake)"); process.exit(0); }
const name = path.basename(here), mark = path.join(here, ".venv", "synced"), lock = path.join(here, "uv.lock");
note("uv " + name + " " + args.join(" "));
sawEnv("uv");
if (args.includes("--check")) process.exit(fs.existsSync(mark) && fs.readFileSync(mark, "utf8") === fs.readFileSync(lock, "utf8") ? 0 : 1);
if (fake.FAKE_FAIL === "uv") { console.error("SECRET PATH " + here); process.exit(2); }
fs.mkdirSync(path.join(here, ".venv", "bin"), { recursive: true });
fs.copyFileSync(path.join(fake.FAKES, "python"), path.join(here, ".venv", "bin", "python"));
fs.chmodSync(path.join(here, ".venv", "bin", "python"), 0o755);
fs.copyFileSync(lock, mark);
`;

const FAKE_PNPM = `
const fs = require("fs"), path = require("path");
const args = process.argv.slice(2), here = process.cwd();
if (args[0] === "--version") { console.log(fake.FAKE_PNPM_VERSION || "11.2.2"); process.exit(0); }
note("pnpm " + args.join(" "));
sawEnv("pnpm");
if (args[0] === "install") {
  if (fake.FAKE_FAIL === "pnpm") process.exit(1);
  const bin = path.join(here, "node_modules", "next", "dist", "bin");
  fs.mkdirSync(bin, { recursive: true });
  fs.mkdirSync(path.join(here, "node_modules", ".pnpm"), { recursive: true });
  fs.copyFileSync(path.join(fake.FAKES, "next"), path.join(bin, "next"));
  fs.writeFileSync(path.join(here, "node_modules", "next", "package.json"), "{}");
  fs.copyFileSync(path.join(here, "pnpm-lock.yaml"), path.join(here, "node_modules", ".pnpm", "lock.yaml"));
}
if (args[0] === "build") {
  if (fake.FAKE_FAIL === "build") { console.error("SECRET PATH " + here); process.exit(1); }
  fs.mkdirSync(path.join(here, ".next"), { recursive: true });
  fs.writeFileSync(path.join(here, ".next", "BUILD_ID"), String(process.pid));
  if (fake.FAKE_BUILD_HANGS) setInterval(() => {}, 1000);
}
`;

// One python for both environments: the engine, the generator and the PDF library's check.
const FAKE_PYTHON = `
const fs = require("fs"), path = require("path"), http = require("http"), crypto = require("crypto");
const args = process.argv.slice(2);
if (args.includes("prepgate_engine.pack.library")) process.exit(Number(fake.FAKE_PANGO || 0));
if (args.includes("prepgate_synth")) {
  note("synth build");
  sawEnv("synth");
  const out = args[args.indexOf("--out") + 1];
  const sha = (b) => crypto.createHash("sha256").update(b).digest("hex");
  for (const [stem, ext] of [["nbfc_retail_100k", "csv"], ["psb_mis_extract", "xlsx"]]) {
    const data = Buffer.from(stem + " synthetic\\n"), side = Buffer.from("{}\\n");
    fs.writeFileSync(path.join(out, stem + "." + ext), data);
    if (fake.FAKE_FAIL === "synth") process.exit(3);
    fs.writeFileSync(path.join(out, stem + ".rows.jsonl"), side);
    fs.writeFileSync(path.join(out, stem + ".manifest.json"), JSON.stringify({ file: { name: stem + "." + ext, sha256: fake.FAKE_FAIL === "synth-half" ? sha(side) : sha(data) }, side_files: [{ name: stem + ".rows.jsonl", sha256: sha(side) }] }));
  }
  process.exit(0);
}
if (args.includes("gate")) {
  const bundle = args[args.indexOf("--bundle") + 1];
  note("gate " + JSON.stringify({ python: args.slice(0, args.indexOf("-m")), bundle, manifest: args[args.indexOf("--manifest") + 1], files: fs.readdirSync(bundle).sort(), columns: fs.readFileSync(path.join(bundle, "columns.json"), "utf8") }));
  if (!fake.FAKE_REPORT) { console.error("SECRET PATH"); process.exit(1); }
  fs.writeFileSync(args[args.indexOf("--report") + 1], fake.FAKE_REPORT);
  process.exit(JSON.parse(fake.FAKE_REPORT).passed ? 0 : 1);
}
note("engine " + args.join(" "));
// A stop that comes before the engine listens for one, as it does while Python loads it.
if (fake.FAKE_ENGINE_SLOW) { note("engine pid " + process.pid); setInterval(() => {}, 1000); return; }
if (fake.FAKE_ENGINE_CODE) { console.error("prepgate-engine: failed [" + fake.FAKE_ENGINE_CODE + "]: SECRET PATH"); process.exit(1); }
const port = Number(args[args.indexOf("--port") + 1]);
const server = http.createServer((q, s) => { s.end(JSON.stringify({ status: "ok", engine_version: "0.0.0" })); }).listen(port, "127.0.0.1");
note("engine pid " + process.pid);
sawEnv("engine");
for (const signal of ["SIGINT", "SIGTERM", "SIGHUP"]) process.on(signal, () => {
  note("engine got " + signal);
  server.close();
  // A deletion in progress: it must be waited for.
  setTimeout(() => { note("engine finished its deletion"); process.exit(0); }, Number(fake.FAKE_ENGINE_STOP_MS || 200));
});
if (fake.FAKE_ENGINE_DIES_MS) setTimeout(() => process.exit(1), Number(fake.FAKE_ENGINE_DIES_MS));
`;

const FAKE_NEXT = `
const http = require("http");
const args = process.argv.slice(2);
note("next " + args.join(" ") + " home=" + process.env.PREPGATE_HOME + " engine=" + process.env.PREPGATE_ENGINE_URL);
note("next pid " + process.pid);
sawEnv("next");
http.createServer((q, s) => s.end("ok")).listen(Number(args[args.indexOf("--port") + 1]), "127.0.0.1");
for (const signal of ["SIGINT", "SIGTERM", "SIGHUP"]) process.on(signal, () => { note("next got " + signal); if (!fake.FAKE_WEB_HANGS) process.exit(0); });
if (fake.FAKE_WEB_DIES_MS) setTimeout(() => process.exit(1), Number(fake.FAKE_WEB_DIES_MS));
`;

// The command gives a program few variables, so what a test asks of a stand-in is in a file beside it.
const program = (body: string, dir: string) => `#!${process.execPath}
// First of all: who runs, so that the clean-up can end it by its number.
require("fs").writeFileSync(${JSON.stringify(path.join(dir, "pids"))} + "/" + process.pid, "");
const asked = ${JSON.stringify(path.join(dir, "asked.json"))};
const fake = JSON.parse(require("fs").readFileSync(asked, "utf8"));
// It ends with the test: when the repo's folder is gone, or the test process is.
setInterval(() => {
  try { process.kill(Number(fake.OWNER), 0); if (require("fs").existsSync(asked)) return; } catch {}
  process.exit(1);
}, 500).unref();
const note = (t) => require("fs").appendFileSync(fake.CALLS, t + "\\n");
const sawEnv = (who) => note("env " + who + " " + JSON.stringify(process.env));
${body}`;

export interface Started {
  child: ChildProcess;
  output(): string;
  /** Resolves when the text is in the output, or fails with what was there. */
  says(text: string): Promise<void>;
  ended: Promise<number | null>;
}

export interface FakeRepo {
  dir: string;
  store: string;
  bin: string;
  webPort: number;
  enginePort: number;
  calls(): string[];
  /** Every variable the named stand-in was given, the last time it ran. */
  env(who: "uv" | "pnpm" | "synth" | "engine" | "next"): Record<string, string>;
  forgetCalls(): void;
  start(args?: string[], env?: Record<string, string>): Started;
  /** Runs to the end. */
  run(args: string[], env?: Record<string, string>): Promise<{ code: number | null; output: string }>;
  remove(): void;
}

export async function makeFakeRepo(folder = "prepgate-repo-"): Promise<FakeRepo> {
  const dir = realpathSync(mkdtempSync(path.join(os.tmpdir(), folder)));
  const [fakes, bin, callsFile] = [path.join(dir, "fakes"), path.join(dir, "bin"), path.join(dir, "calls.txt")];
  for (const folder of [fakes, bin, "pids", "engine", "synth/src", "config", "web/app", "web/tests"]) mkdirSync(path.resolve(dir, folder), { recursive: true });
  cpSync(path.join(REPO, "prepgate"), path.join(dir, "prepgate"));
  cpSync(path.join(REPO, "tools"), path.join(dir, "tools"), { recursive: true });
  for (const file of ["engine/pyproject.toml", "engine/uv.lock", "synth/pyproject.toml", "synth/uv.lock", "web/package.json", "web/pnpm-lock.yaml"]) cpSync(path.join(REPO, file), path.join(dir, file));
  writeFileSync(path.join(dir, "web/app/page.tsx"), "one");
  writeFileSync(path.join(dir, "synth/src/tape.py"), "one");
  for (const [file, body] of [[path.join(fakes, "python"), FAKE_PYTHON], [path.join(fakes, "next"), FAKE_NEXT], [path.join(bin, "uv"), FAKE_UV], [path.join(bin, "pnpm"), FAKE_PNPM]] as const) {
    writeFileSync(file, program(body, dir));
    chmodSync(file, 0o755);
  }
  symlinkSync(process.execPath, path.join(bin, "node"));
  const store = path.join(dir, "store");
  const [webPort, enginePort] = [await freePort(), await freePort()];
  const running = new Set<ChildProcess>();
  const lines = () => (existsSync(callsFile) ? readFileSync(callsFile, "utf8").split("\n").filter(Boolean) : []);

  const start = (args: string[] = ["--port", String(webPort), "--engine-port", String(enginePort)], env: Record<string, string> = {}): Started => {
    writeFileSync(path.join(dir, "asked.json"), JSON.stringify({ CALLS: callsFile, FAKES: fakes, OWNER: process.pid, ...env }));
    const child = spawn(path.join(dir, "prepgate"), args, {
      cwd: os.tmpdir(),
      env: { PATH: `${bin}:/usr/bin:/bin`, HOME: dir, PREPGATE_HOME: store, ...env } as unknown as NodeJS.ProcessEnv,
      stdio: ["ignore", "pipe", "pipe"],
    });
    running.add(child);
    let output = "";
    child.stdout.on("data", (d) => (output += String(d)));
    child.stderr.on("data", (d) => (output += String(d)));
    const ended = new Promise<number | null>((resolve) => child.once("close", (code) => (running.delete(child), resolve(code))));
    return {
      child,
      output: () => output,
      ended,
      async says(text) {
        const deadline = Date.now() + 15_000;
        while (!output.includes(text)) {
          if (Date.now() > deadline || child.exitCode !== null) throw new Error(`It never said "${text}". It said:\n${output}`);
          await new Promise((r) => setTimeout(r, 20));
        }
      },
    };
  };

  return {
    dir,
    store,
    bin,
    webPort,
    enginePort,
    calls: () => lines().filter((line) => !line.startsWith("env ")),
    env: (who) => JSON.parse(lines().findLast((line) => line.startsWith(`env ${who} `))!.slice(5 + who.length)) as Record<string, string>,
    forgetCalls: () => rmSync(callsFile, { force: true }),
    start,
    async run(args, env) {
      const it = start(args, env);
      return { code: await it.ended, output: it.output() };
    },
    remove() {
      for (const child of running) child.kill("SIGKILL");
      endStandIns(dir);
      rmSync(dir, { recursive: true, force: true });
    },
  };
}

/** Ends the stand-ins of this repo that still run: by the numbers they wrote down, never by a name. A
 * number can be another program's by now, so its command is read first. Asked again, as one may have
 * started another meanwhile. */
function endStandIns(dir: string) {
  const pids = path.join(dir, "pids");
  for (let i = 0; i < 5 && existsSync(pids); i++) {
    const left = readdirSync(pids).map(Number).filter((pid) => isAlive(pid) && commandOf(pid).includes(`${dir}/`));
    if (left.length === 0) return;
    for (const pid of left) if (isAlive(pid)) process.kill(pid, "SIGKILL");
  }
}

const commandOf = (pid: number) => spawnSync("/bin/ps", ["-ww", "-o", "command=", "-p", String(pid)], { encoding: "utf8" }).stdout ?? "";

/** A process that only stands for "the test". It ends with the one that started it, however that ends. */
export const OWNER = ["-e", "const from = process.ppid; setInterval(() => { if (process.ppid !== from) process.exit(); }, 200)"];

export function isAlive(pid: number): boolean {
  try {
    process.kill(pid, 0);
    return true;
  } catch {
    return false;
  }
}
