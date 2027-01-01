import { spawn, spawnSync } from "node:child_process";
import { existsSync, mkdirSync, readdirSync, readFileSync, rmSync, statSync, symlinkSync, writeFileSync } from "node:fs";
import net from "node:net";
import path from "node:path";
import { afterEach, beforeEach, describe, expect, it } from "vitest";
import { isAlive, makeFakeRepo, OWNER, type FakeRepo } from "../helpers/fake-repo";
import { read, REPO } from "../helpers/source";

// Slice 6, part A: the one start command, `./prepgate`, on a small copy of the repo with stand-ins
// for uv, pnpm, the engine and Next.js. tests/offline runs the same command on the real ones.

let repo: FakeRepo;
beforeEach(async () => {
  repo = await makeFakeRepo();
});
afterEach(() => repo.remove());

const pidOf = (name: string) => Number(repo.calls().find((c) => c.startsWith(`${name} pid `))?.split(" ").at(-1));
const did = (call: string) => repo.calls().filter((c) => c.startsWith(call)).length;

/** Nothing but fixed words, the address, the store folder and whole seconds. */
function expectPlain(output: string) {
  const rest = output.replaceAll(repo.store, "<store>").replace(/http:\/\/127\.0\.0\.1:\d+/g, "<address>");
  expect(rest).not.toContain(repo.dir);
  expect(rest).not.toContain("SECRET");
  expect(rest).not.toMatch(/\/(Users|home|private|tmp|var)\//);
  expect(rest).not.toMatch(/\bat .*:\d+:\d+/);
  expect(rest).not.toContain("\u2014");
}

describe("start and stop (items 1 and 4)", { timeout: 30_000 }, () => {
  it.each(["SIGINT", "SIGQUIT", "SIGTERM", "SIGHUP"] as const)("%s stops both, once each, and waits for the engine's own stop", async (signal) => {
    const it = repo.start(undefined, { FAKE_ENGINE_STOP_MS: "600" });
    await it.says(`Open http://127.0.0.1:${repo.webPort}`);
    expect((await fetch(`http://127.0.0.1:${repo.webPort}/`)).status).toBe(200);
    const [engine, web] = [pidOf("engine"), pidOf("next")];
    it.child.kill(signal);
    expect(await it.ended).toBe(0);
    expect(repo.calls().filter((c) => c.includes(" got "))).toEqual(expect.arrayContaining(["engine got SIGTERM", "next got SIGTERM"]));
    expect(repo.calls().filter((c) => c.includes(" got "))).toHaveLength(2);
    expect(repo.calls()).toContain("engine finished its deletion");
    expect([isAlive(engine), isAlive(web)]).toEqual([false, false]);
    expect(it.output()).toContain("Stopped.");
    expectPlain(it.output());
  });

  it("a second Ctrl-C does not cut the engine's stop, and never reaches the engine", async () => {
    const it = repo.start(undefined, { FAKE_ENGINE_STOP_MS: "800" });
    await it.says("PrepGate is running");
    it.child.kill("SIGINT");
    await it.says("Stopping...");
    it.child.kill("SIGINT");
    it.child.kill("SIGTERM");
    expect(await it.ended).toBe(0);
    expect(repo.calls().filter((c) => c.startsWith("engine got"))).toEqual(["engine got SIGTERM"]);
    expect(repo.calls()).toContain("engine finished its deletion");
  });

  it("the engine and the web app are in sessions of their own, so Ctrl-C in the terminal is not theirs", async () => {
    const it = repo.start();
    await it.says("PrepGate is running");
    // A signal to the command's whole group, as a terminal sends it, would reach a child in the group.
    for (const name of ["engine", "next"]) expect(() => process.kill(-pidOf(name), 0)).not.toThrow();
    it.child.kill("SIGTERM");
    await it.ended;
  });

  it.each([
    ["engine", { FAKE_ENGINE_DIES_MS: "700" }, "The engine ended, so the web app is stopped too.", "next"],
    ["web app", { FAKE_WEB_DIES_MS: "700" }, "The web app ended, so the engine is stopped too.", "engine"],
  ])("when the %s ends, the other is stopped and the command says which", async (_, env, sentence, other) => {
    const it = repo.start(undefined, env as unknown as Record<string, string>);
    expect(await it.ended).toBe(1);
    expect(it.output()).toContain(sentence);
    expect(isAlive(pidOf(other))).toBe(false);
    if (other === "engine") expect(repo.calls()).toContain("engine finished its deletion");
    expectPlain(it.output());
  });

  it("an engine that refuses to start is named by its code, never by its own text", async () => {
    const inUse = repo.start(undefined, { FAKE_ENGINE_CODE: "SERVER_HOME_IN_USE" });
    expect(await inUse.ended).toBe(1);
    expect(inUse.output()).toContain("Another PrepGate uses this store. Stop that one first.");
    expect(inUse.output()).not.toContain("PrepGate is running");
    expectPlain(inUse.output());
  });

  it("gives both the same store, and each the other's address", async () => {
    const it = repo.start();
    await it.says("Press Ctrl-C to stop.");
    expect(it.output()).toContain(`The store is ${repo.store}`);
    const engine = repo.calls().find((c) => c.startsWith("engine -I"))!;
    expect(engine).toContain(`--home ${repo.store}`);
    expect(engine).toContain(`--port ${repo.enginePort} --web-origin http://127.0.0.1:${repo.webPort}`);
    const web = repo.calls().find((c) => c.startsWith("next start"))!;
    expect(web).toContain(`--hostname 127.0.0.1 --port ${repo.webPort} home=${repo.store} engine=http://127.0.0.1:${repo.enginePort}`);
    it.child.kill("SIGTERM");
    await it.ended;
  });
});

describe("a stop that takes long, or never came (fix round 1)", { timeout: 40_000 }, () => {
  const kill = (...pids: number[]) => pids.forEach((pid) => isAlive(pid) && process.kill(pid, "SIGKILL"));

  it("the web app has 10 seconds to stop and is then ended by force. The engine has no limit: 11.5 seconds are waited for", async () => {
    const it = repo.start(undefined, { FAKE_WEB_HANGS: "1", FAKE_ENGINE_STOP_MS: "11500" });
    await it.says("PrepGate is running");
    const web = pidOf("next");
    const began = Date.now();
    it.child.kill("SIGINT");
    while (isAlive(web)) await new Promise((r) => setTimeout(r, 50));
    const webTook = Date.now() - began;
    expect(webTook).toBeGreaterThan(9_500);
    expect(webTook).toBeLessThan(11_400);
    expect(repo.calls()).not.toContain("engine finished its deletion");
    expect(await it.ended).toBe(0);
    expect(repo.calls()).toContain("engine finished its deletion");
    expect(it.output()).toContain("Stopped.\n");
  });

  it("Ctrl-C before the engine is up is a clean stop, as nothing was begun", async () => {
    const it = repo.start(undefined, { FAKE_ENGINE_SLOW: "1" });
    await it.says("Starting the engine");
    while (!repo.calls().some((c) => c.startsWith("engine pid "))) await new Promise((r) => setTimeout(r, 20));
    it.child.kill("SIGINT");
    expect(await it.ended).toBe(0);
    expect(it.output()).toContain("Stopped.\n");
    expect(it.output()).not.toContain("did not finish");
  });

  it("after a kill -9 the next start says how to stop the two that still run, and stops nothing itself", async () => {
    const first = repo.start();
    await first.says("PrepGate is running");
    const [engine, web] = [pidOf("engine"), pidOf("next")];
    try {
      first.child.kill("SIGKILL");
      await first.ended;
      // Also on other ports: the store is the same one.
      for (const args of [undefined, ["--port", "4001", "--engine-port", "4002"]]) {
        const { code, output } = await repo.run(args ?? ["--port", String(repo.webPort), "--engine-port", String(repo.enginePort)]);
        expect(code).toBe(1);
        expect(output).toContain(`was ended by force, and what it started still runs. It was left alone. To stop it, type: kill ${engine} ${web}\n`);
        expectPlain(output);
      }
      expect([isAlive(engine), isAlive(web)]).toEqual([true, true]);
      expect(repo.calls().filter((c) => c.includes(" got "))).toEqual([]);
      // What the sentence says to type works, and the next start is an ordinary one.
      for (const pid of [engine, web]) process.kill(pid, "SIGTERM");
      while (isAlive(engine) || isAlive(web)) await new Promise((r) => setTimeout(r, 20));
      const next = repo.start();
      await next.says("PrepGate is running");
      next.child.kill("SIGTERM");
      expect(await next.ended).toBe(0);
    } finally {
      kill(engine, web);
    }
  });

  it("a process that only has the number of an old one is not named", async () => {
    const it1 = repo.start();
    await it1.says("PrepGate is running");
    const note = path.join(repo.store, "started.json");
    const left = JSON.parse(read(note)) as Record<string, { pid: number; began: string }>;
    it1.child.kill("SIGTERM");
    await it1.ended;
    expect(existsSync(note)).toBe(false);
    // This test's own process, with the time another one began.
    for (const name of ["command", "engine", "web"]) left[name] = { pid: process.pid, began: left[name]!.began };
    writeFileSync(note, JSON.stringify(left));
    const next = repo.start();
    await next.says("PrepGate is running");
    next.child.kill("SIGTERM");
    expect(await next.ended).toBe(0);
  });

  it("a second start on the same store says where to stop the first", async () => {
    const first = repo.start();
    await first.says("PrepGate is running");
    const { code, output } = await repo.run(["--port", "4001", "--engine-port", "4002"]);
    expect([code, output]).toEqual([1, "PrepGate already runs on this store. To stop it, press Ctrl-C in the terminal where you started it.\n"]);
    first.child.kill("SIGTERM");
    expect(await first.ended).toBe(0);
  });
});

describe("the person's shell (fix round 1, item 7)", { timeout: 30_000 }, () => {
  const SHELL = {
    NODE_USE_ENV_PROXY: "1", HTTP_PROXY: "http://127.0.0.1:9", http_proxy: "http://127.0.0.1:9", ALL_PROXY: "http://127.0.0.1:9", NODE_EXTRA_CA_CERTS: "/none", NODE_ENV: "development", PORT: "9",
    PYTHONPATH: "/planted", PYTHONSTARTUP: "/planted", LD_PRELOAD: "/planted", LD_LIBRARY_PATH: "/planted", DYLD_LIBRARY_PATH: "/planted", DYLD_FALLBACK_LIBRARY_PATH: "/planted", PREPGATE_WORKSPACE_KEY_OTHER: "SECRET", AWS_SECRET_ACCESS_KEY: "SECRET",
    PREPGATE_KEY_DIR: "/keys", PREPGATE_WORKSPACE_KEY_LOCAL: "SECRET", LANG: "en_IN.UTF-8",
  };
  // What macOS itself adds to every process, and what the shell does.
  const SYSTEM = ["__CF_USER_TEXT_ENCODING", "__CFBundleIdentifier", "PWD", "OLDPWD", "SHLVL", "_"];
  const names = (who: Parameters<FakeRepo["env"]>[0]) => Object.keys(repo.env(who)).filter((name) => !SYSTEM.includes(name)).sort();

  it("each program gets a short list of variables and nothing else", async () => {
    const it = repo.start(undefined, SHELL);
    await it.says("PrepGate is running");
    it.child.kill("SIGTERM");
    await it.ended;
    expect(names("next")).toEqual(["HOME", "LANG", "NEXT_TELEMETRY_DISABLED", "PATH", "PREPGATE_ENGINE_URL", "PREPGATE_HOME"]);
    // The masking key's place is for the engine alone.
    expect(names("engine")).toEqual(["HOME", "LANG", "NEXT_TELEMETRY_DISABLED", "PATH", "PREPGATE_KEY_DIR", "PREPGATE_WORKSPACE_KEY_LOCAL"]);
    expect(names("synth")).toEqual(["HOME", "LANG", "NEXT_TELEMETRY_DISABLED", "PATH"]);
    // The two that download may need the proxy and the certificate.
    for (const who of ["uv", "pnpm"] as const) expect(names(who)).toEqual(["ALL_PROXY", "HOME", "HTTP_PROXY", "LANG", "NEXT_TELEMETRY_DISABLED", "NODE_EXTRA_CA_CERTS", "PATH", "http_proxy"]);
    expect(repo.calls().find((c) => c.startsWith("engine -"))).toMatch(/^engine -I -m prepgate_engine serve /);
  });
});

// macOS takes DYLD_* away at /bin/sh, so the test above cannot see it. Here nothing stands in between.
it("no program is given the person's own library paths", () => {
  const planted = { DYLD_LIBRARY_PATH: "/planted", DYLD_FALLBACK_LIBRARY_PATH: "/planted", DYLD_INSERT_LIBRARIES: "", LD_LIBRARY_PATH: "/planted" };
  const code = `import(${JSON.stringify(path.join(REPO, "tools", "common.mjs"))}).then((m) => console.log(JSON.stringify([process.env, m.runEnv(), m.installEnv()].map((e) => Object.keys(e).filter((n) => /^(DY)?LD_/.test(n)).length))))`;
  const { stdout } = spawnSync(process.execPath, ["-e", code], { encoding: "utf8", env: { PATH: "/usr/bin:/bin", ...planted } as unknown as NodeJS.ProcessEnv });
  expect(JSON.parse(stdout)).toEqual([4, 0, 0]);
});

describe("what it checks before it starts (item 2)", { timeout: 30_000 }, () => {
  const without = (tool: string) => rmSync(path.join(repo.bin, tool));

  it("no Node: one sentence, from the shell", async () => {
    without("node");
    const { code, output } = await repo.run(["prepare"], { PATH: `${repo.bin}:/bin:/usr/bin` });
    // A machine with Node in /usr/bin has one, and that is not this case.
    if (existsSync("/usr/bin/node")) return;
    expect(code).toBe(1);
    expect(output).toBe("Node.js is missing. Install Node.js 22.12 or later from nodejs.org, then try again.\n");
  });

  it("an old Node: one sentence, with the version the web app's package.json asks for", async () => {
    const pkg = JSON.parse(read(path.join(repo.dir, "web/package.json"))) as Record<string, unknown>;
    writeFileSync(path.join(repo.dir, "web/package.json"), JSON.stringify({ ...pkg, engines: { node: ">=99.3.0" } }));
    const { code, output } = await repo.run(["prepare"]);
    expect([code, output]).toEqual([1, "Node.js is too old. Install Node.js 99.3 or later from nodejs.org, then try again.\n"]);
  });

  it.each([
    ["uv missing", () => without("uv"), {}, "uv is missing. Install uv 0.10.6 or later"],
    ["pnpm missing", () => without("pnpm"), {}, "pnpm is missing. Install it with: npm install --global pnpm@11.2.2"],
    ["uv too old", () => undefined, { FAKE_UV_VERSION: "0.9.30" }, "uv is too old. Update it to 0.10.6 or later"],
    ["another pnpm", () => undefined, { FAKE_PNPM_VERSION: "9.15.0" }, "PrepGate needs pnpm 11, and another version was found. Install it with: npm install --global pnpm@11.2.2"],
    // Where Corepack owns the pnpm command, npm stops with "file already exists".
    ["another pnpm, from Corepack", () => undefined, { FAKE_PNPM_VERSION: "12.31.0" }, "If npm says the file already exists, Corepack looks after pnpm on this computer. Then use: corepack prepare pnpm@11.2.2 --activate"],
    ["no Pango", () => undefined, { FAKE_PANGO: "3" }, "The library that draws the PDF (Pango) is missing. Install it with: "],
    // Fix round 3: with Pango installed, "missing, install it" led nowhere.
    ["a Pango that does not load", () => undefined, { FAKE_PANGO: "4" }, "(Pango) is on this computer, but it does not load."],
    ["a drawing part that does not start", () => undefined, { FAKE_PANGO: "1" }, "This is not about Pango."],
  ])("%s: a plain sentence, and nothing starts", async (_, arrange, env, sentence) => {
    arrange();
    const it = repo.start(undefined, env as unknown as Record<string, string>);
    expect(await it.ended).toBe(1);
    expect(it.output()).toContain(sentence);
    expect(did("engine")).toBe(0);
    expect(did("next")).toBe(0);
    expectPlain(it.output());
  });

  it.each(["web", "engine"] as const)("the %s port is taken: it says so before anything slow, and leaves the other program alone", async (which) => {
    const port = which === "web" ? repo.webPort : repo.enginePort;
    const other = net.createServer((s) => s.end()).listen(port, "127.0.0.1");
    await new Promise((r) => other.once("listening", r));
    try {
      const it = repo.start();
      expect(await it.ended).toBe(1);
      expect(it.output()).toContain(`Port ${port} is taken by another program, or by a PrepGate that still runs. It was left alone.`);
      // Every flag the person gave is in the command to type instead, and the next port is a free one.
      const [, web, engine] = /: \.\/prepgate --port (\d+) --engine-port (\d+)\n$/.exec(it.output())!.map(Number);
      expect(which === "web" ? engine : web).toBe(which === "web" ? repo.enginePort : repo.webPort);
      expect(which === "web" ? web : engine).toBeGreaterThan(port);
      expect(web).not.toBe(engine);
      expect(repo.calls()).toEqual([]);
      expect(other.listening).toBe(true);
    } finally {
      other.close();
    }
  });

  it("only the engine's port is taken, and no flag was given for the web app: the advice names one flag", async () => {
    const other = net.createServer((s) => s.end()).listen(repo.enginePort, "127.0.0.1");
    await new Promise((r) => other.once("listening", r));
    const web = net.createServer((s) => s.end());
    try {
      // The default web port may be in use on the machine that runs this: then both flags are right.
      const free = await new Promise((r) => web.once("error", () => r(false)).listen(3000, "127.0.0.1", () => web.close(() => r(true))));
      const { output } = await repo.run(["--engine-port", String(repo.enginePort)]);
      if (free) expect(output).toMatch(/: \.\/prepgate --engine-port \d+\n$/);
      else expect(output).toMatch(/: \.\/prepgate --port \d+ --engine-port \d+\n$/);
    } finally {
      other.close();
    }
  });

  it.each([
    ["a file", (at: string) => writeFileSync(at, "mine")],
    ["a folder this user may not write in", (at: string) => mkdirSync(at, { mode: 0o500 })],
  ])("a store path that is %s is named as that, not as a fault of PrepGate's files", async (_, arrange) => {
    arrange(repo.store);
    const { code, output } = await repo.run(["prepare"]);
    expect([code, output]).toEqual([1, "The folder PREPGATE_HOME names cannot be used as the store. It is a file, or this user may not write there, or the disk is full. Nothing was started.\n"]);
    expect(repo.calls()).toEqual([]);
  });

  it("another error of the disk is named by its code, without the path", async () => {
    await repo.run(["prepare"]);
    // The note beside the build is a folder, so it cannot be written.
    rmSync(path.join(repo.dir, "web/.next/prepgate-build.json"));
    mkdirSync(path.join(repo.dir, "web/.next/prepgate-build.json"));
    const { code, output } = await repo.run(["prepare"]);
    expect(code).toBe(1);
    expect(output).toContain("PrepGate could not read or write a file it needs (EISDIR).");
    expectPlain(output);
  });

  it("a # in the path of the PrepGate folder is refused before anything is installed", async () => {
    const odd = await makeFakeRepo("prepgate-#1-");
    try {
      const { code, output } = await odd.run(["prepare"]);
      expect([code, output]).toEqual([1, "The path of the PrepGate folder has a # in it, and the web app cannot be built there. Rename or move the folder, then try again.\n"]);
      expect(odd.calls()).toEqual([]);
    } finally {
      odd.remove();
    }
  });

  it("a relative store and a wrong option are refused in one sentence", async () => {
    for (const [args, env, sentence] of [
      [["prepare"], { PREPGATE_HOME: "store" }, "PREPGATE_HOME must be a full path"],
      [["--port", "0"], {}, "A port is a whole number from 1 to 65535."],
      [["--port", "3000", "--engine-port", "3000"], {}, "need two different ports"],
      [["--host", "0.0.0.0"], {}, "That option is not known."],
      [["stop"], {}, "That command is not known."],
    ] as const) {
      const { code, output } = await repo.run([...args], env as unknown as Record<string, string>);
      expect(code, args.join(" ")).toBe(1);
      expect(output).toContain(sentence);
      expect(output.trim().split("\n")).toHaveLength(1);
    }
  });
});

describe("the first start and later ones (item 3)", { timeout: 30_000 }, () => {
  it("the first installs, builds and makes the samples, and says it needs the internet once. The next does none of it", async () => {
    const first = await repo.run(["prepare"]);
    expect(first.code).toBe(0);
    expect(first.output).toContain("First start: this needs the internet once");
    for (const call of ["uv engine sync --frozen", "uv synth sync --frozen", "pnpm install --frozen-lockfile", "pnpm build", "synth build"]) expect(repo.calls(), call).toContain(call);
    expectPlain(first.output);
    repo.forgetCalls();
    const later = await repo.run(["prepare"]);
    expect(later.code).toBe(0);
    expect(later.output).toBe("PrepGate is ready to start. It needs no network from here on: ./prepgate\n");
    // The only calls left look, offline, and change nothing.
    expect(repo.calls().sort()).toEqual(["uv engine sync --frozen --check --offline", "uv synth sync --frozen --check --offline"]);
  });

  it.each([
    ["the engine's lockfile", "engine/uv.lock", ["uv engine sync --frozen"]],
    ["the web lockfile", "web/pnpm-lock.yaml", ["pnpm install --frozen-lockfile", "pnpm build"]],
    ["a page of the web app", "web/app/page.tsx", ["pnpm install --frozen-lockfile", "pnpm build"]],
    ["a new kind of file in web/", "web/new-folder/thing.css", ["pnpm install --frozen-lockfile", "pnpm build"]],
    ["the generator", "synth/src/tape.py", ["synth build"]],
  ])("a change to %s is noticed, and only what depends on it is made again", async (_, file, expected) => {
    await repo.run(["prepare"]);
    repo.forgetCalls();
    mkdirSync(path.dirname(path.join(repo.dir, file)), { recursive: true });
    writeFileSync(path.join(repo.dir, file), `${existsSync(path.join(repo.dir, file)) ? read(path.join(repo.dir, file)) : ""}\n# two\n`);
    expect((await repo.run(["prepare"])).code).toBe(0);
    expect(repo.calls().filter((c) => !c.includes("--check"))).toEqual(expected);
  });

  it("a test or a README changed in web/ builds nothing", async () => {
    await repo.run(["prepare"]);
    repo.forgetCalls();
    writeFileSync(path.join(repo.dir, "web/tests/x.test.ts"), "two");
    writeFileSync(path.join(repo.dir, "web/README.md"), "two");
    await repo.run(["prepare"]);
    expect(did("pnpm")).toBe(0);
  });

  it("a build made by hand from other source is not taken for this one's", async () => {
    await repo.run(["prepare"]);
    // Next.js names every build. This is another build, with the old note still beside it.
    writeFileSync(path.join(repo.dir, "web/.next/BUILD_ID"), "by-hand");
    repo.forgetCalls();
    await repo.run(["prepare"]);
    expect(did("pnpm build")).toBe(1);
  });

  it("source edited while the build runs makes the next start build again", async () => {
    await repo.run(["prepare"]);
    const build = path.join(repo.bin, "pnpm");
    writeFileSync(build, read(build).replace('if (args[0] === "build") {', 'if (args[0] === "build") { fs.appendFileSync(path.join(here, "app", "page.tsx"), "x");'));
    writeFileSync(path.join(repo.dir, "web/app/page.tsx"), "two");
    await repo.run(["prepare"]);
    repo.forgetCalls();
    await repo.run(["prepare"]);
    expect(did("pnpm build")).toBe(1);
  });

  it.each([
    ["uv", "This step failed: Installing the engine.", "cd engine && uv sync --frozen"],
    ["pnpm", "This step failed: Installing the web app.", "cd web && pnpm install --frozen-lockfile"],
    ["build", "This step failed: Building the web app.", "cd web && pnpm build"],
    ["synth", "This step failed: Making the sample files.", "200 MB free"],
  ])("a %s step that fails is named, with what to do, and the next start does it again", async (fail, sentence, advice) => {
    const { code, output } = await repo.run(["prepare"], { FAKE_FAIL: fail });
    expect(code).toBe(1);
    expect(output).toContain(sentence);
    expect(output).toContain(advice);
    expectPlain(output);
    expect((await repo.run(["prepare"])).code).toBe(0);
  });

  it("Ctrl-C during a step ends that step, starts nothing, and leaves no build that looks whole", async () => {
    const it = repo.start(["prepare"], { FAKE_BUILD_HANGS: "1" });
    await it.says("Building the web app...");
    while (!existsSync(path.join(repo.dir, "web/.next/BUILD_ID"))) await new Promise((r) => setTimeout(r, 20));
    const build = Number(read(path.join(repo.dir, "web/.next/BUILD_ID")));
    it.child.kill("SIGINT");
    expect(await it.ended).toBe(1);
    expect(it.output()).toContain("Stopped. Nothing was started.");
    expect(isAlive(build)).toBe(false);
    repo.forgetCalls();
    await repo.run(["prepare"]);
    expect(did("pnpm build")).toBe(1);
  });
});

describe("the sample files (item 5)", { timeout: 30_000 }, () => {
  const samples = () => path.join(repo.store, "samples");

  it("are made in the store, outside runs/, each with its manifest, for this user only", async () => {
    await repo.run(["prepare"]);
    expect(readdirSync(repo.store)).toEqual(["samples"]);
    expect(readdirSync(samples()).sort()).toEqual(["made.json", "nbfc_retail_100k.csv", "nbfc_retail_100k.manifest.json", "nbfc_retail_100k.rows.jsonl", "psb_mis_extract.manifest.json", "psb_mis_extract.rows.jsonl", "psb_mis_extract.xlsx"]);
    expect(statSync(samples()).mode & 0o777).toBe(0o700);
    for (const name of readdirSync(samples())) expect(statSync(path.join(samples(), name)).mode & 0o777, name).toBe(0o600);
  });

  it("a set cut half way never has the name the web app reads, and is cleared by the next start", async () => {
    const cut = await repo.run(["prepare"], { FAKE_FAIL: "synth" });
    expect(cut.code).toBe(1);
    expect(existsSync(samples())).toBe(false);
    expect(readdirSync(repo.store)).toHaveLength(1);
    await repo.run(["prepare"]);
    expect(readdirSync(repo.store)).toEqual(["samples"]);
  });

  it("a set whose bytes are not what its manifest says never gets the name the web app reads", async () => {
    const { code, output } = await repo.run(["prepare"], { FAKE_FAIL: "synth-half" });
    expect(code).toBe(1);
    expect(output).toContain("This step failed: Making the sample files.");
    expect(existsSync(samples())).toBe(false);
  });

  it("another start's half-made set is left alone while that start runs", async () => {
    mkdirSync(path.join(repo.store, `samples.making.${process.pid}`), { recursive: true });
    await repo.run(["prepare"]);
    expect(readdirSync(repo.store).sort()).toEqual(["samples", `samples.making.${process.pid}`]);
  });

  it.each([
    ["changed", (f: string) => writeFileSync(path.join(f, "nbfc_retail_100k.csv"), "other")],
    ["gone", (f: string) => rmSync(path.join(f, "psb_mis_extract.manifest.json"))],
  ])("a set with a file %s is made again", async (_, spoil) => {
    await repo.run(["prepare"]);
    repo.forgetCalls();
    spoil(samples());
    await repo.run(["prepare"]);
    expect(did("synth build")).toBe(1);
    expect(read(path.join(samples(), "nbfc_retail_100k.csv"))).toBe("nbfc_retail_100k synthetic\n");
  });

  it("a samples folder that holds a person's file, or is a link, is left alone, and PrepGate still starts", async () => {
    mkdirSync(samples(), { recursive: true });
    writeFileSync(path.join(samples(), "mine.csv"), "mine");
    const kept = await repo.run(["prepare"]);
    expect(kept.code).toBe(0);
    expect(kept.output).toContain("so it was left alone");
    expect(readFileSync(path.join(samples(), "mine.csv"), "utf8")).toBe("mine");
    rmSync(samples(), { recursive: true });
    const elsewhere = path.join(repo.dir, "elsewhere");
    mkdirSync(elsewhere);
    symlinkSync(elsewhere, samples());
    expect((await repo.run(["prepare"])).output).toContain("so it was left alone");
    expect(readdirSync(elsewhere)).toEqual([]);
  });
});

// A broken test must not leave its stand-ins on the machine (fix round 2). Both ways a test can break:
// its clean-up runs and the command is already gone, or the test process itself is ended.
describe("the stand-ins of these tests end with them", { timeout: 40_000 }, () => {
  const pids = () => repo.calls().flatMap((line) => /^(?:engine|next) pid (\d+)$/.exec(line)?.[1] ?? []).map(Number);
  const orphans = async (env: Record<string, string> = {}) => {
    const it = repo.start(undefined, env);
    await it.says("PrepGate is running");
    it.child.kill("SIGKILL");
    await it.ended;
    const two = pids();
    expect(two.map(isAlive)).toEqual([true, true]);
    return two;
  };

  it("the clean-up of a test ends what a killed command left", async () => {
    const two = await orphans();
    // Held still, so neither can end by itself: what ends them is the clean-up.
    for (const pid of two) process.kill(pid, "SIGSTOP");
    try {
      repo.remove();
      const deadline = Date.now() + 2_000;
      while (two.some(isAlive) && Date.now() < deadline) await new Promise((r) => setTimeout(r, 20));
      expect(two.map(isAlive)).toEqual([false, false]);
    } finally {
      for (const pid of two) if (isAlive(pid)) process.kill(pid, "SIGKILL");
    }
  });

  it("they end by themselves once the test process is gone, with no clean-up at all", async () => {
    const owner = spawn(process.execPath, OWNER, { stdio: "ignore" });
    try {
      const two = await orphans({ OWNER: String(owner.pid) });
      // Alive while their owner is: they do not end on their own.
      await new Promise((r) => setTimeout(r, 1_200));
      expect(two.map(isAlive)).toEqual([true, true]);
      owner.kill("SIGKILL");
      const deadline = Date.now() + 5_000;
      while (two.some(isAlive) && Date.now() < deadline) await new Promise((r) => setTimeout(r, 20));
      expect(two.map(isAlive)).toEqual([false, false]);
    } finally {
      owner.kill("SIGKILL");
    }
  });

  // Fix round 3: the owner of the test above outlived a killed one.
  it("the owner ends by itself when the test that started it is killed", async () => {
    const test = spawn(process.execPath, ["-e", `console.log(require("child_process").spawn(process.execPath, ${JSON.stringify(OWNER)}, { stdio: "ignore" }).pid); setTimeout(() => {}, 20000)`], { stdio: ["ignore", "pipe", "ignore"] });
    const owner = Number(await new Promise((r) => test.stdout.once("data", (d) => r(String(d)))));
    try {
      await new Promise((r) => setTimeout(r, 600));
      expect(isAlive(owner)).toBe(true);
      test.kill("SIGKILL");
      const deadline = Date.now() + 5_000;
      while (isAlive(owner) && Date.now() < deadline) await new Promise((r) => setTimeout(r, 20));
      expect(isAlive(owner)).toBe(false);
    } finally {
      test.kill("SIGKILL");
      if (isAlive(owner)) process.kill(owner, "SIGKILL");
    }
  });
});

describe("the files of the command", () => {
  it("prepgate can be run, and no file of it holds a banned word or an em dash", async () => {
    const { bannedWordsIn } = await import("../helpers/banned");
    expect(statSync(path.join(REPO, "prepgate")).mode & 0o111).toBe(0o111);
    const files = ["prepgate", ...readdirSync(path.join(REPO, "tools")).map((n) => path.join("tools", n))];
    expect(files.length).toBeGreaterThan(5);
    for (const file of files) {
      expect(bannedWordsIn(read(path.join(REPO, file))), file).toEqual([]);
      expect(read(path.join(REPO, file)), file).not.toContain("\u2014");
    }
  });

  it("the uv the command asks for is the one CI and the image use", () => {
    const asked = /uv_build>=([\d.]+)/.exec(read(path.join(REPO, "engine/pyproject.toml")))![1]!;
    expect(read(path.join(REPO, "engine/Dockerfile"))).toContain(`astral-sh/uv:${asked}`);
    expect(read(path.join(REPO, ".github/workflows/ci.yml"))).toContain(`version: "${asked}"`);
  });
});
