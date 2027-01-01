// Everything that must be there before PrepGate can start: the tools, the locked dependencies, the
// web build and the sample files. Each step first looks whether its work is done, from what is on
// the disk, so a later start does none of it and needs no network. A changed lockfile or source is
// seen by its bytes: what was made from other bytes is made again, never used in silence.
import { accessSync, constants, existsSync, lstatSync, readdirSync, readFileSync, writeFileSync } from "node:fs";
import { chmod, mkdir, rename, rm } from "node:fs/promises";
import path from "node:path";
import { ENGINE, hashOf, installEnv, readJson, REPO, runEnv, runToEnd, SAMPLE_FILES, SAMPLES_DIR, say, sha256OfFile, Stop, storeFolder, SYNTH, WEB } from "./common.mjs";
import { listenForStop, onStop, stopIfAsked } from "./stopping.mjs";

export const enginePython = path.join(ENGINE, ".venv", "bin", "python");
const synthPython = path.join(SYNTH, ".venv", "bin", "python");
const buildNote = path.join(WEB, ".next", "prepgate-build.json");
const buildId = path.join(WEB, ".next", "BUILD_ID");

export async function runStep(command, args, options = {}) {
  const { code, out } = await runToEnd(command, args, {
    env: ["uv", "pnpm"].includes(command) ? installEnv() : runEnv(),
    ...options,
    onStart: (child) =>
      onStop(() => {
        try {
          process.kill(-child.pid, "SIGTERM");
        } catch {
          // It has ended already.
        }
      }),
  });
  onStop(() => undefined);
  stopIfAsked();
  return { ok: code === 0, code, out };
}

// --- The tools ---

const numbers = (text) => /(\d+)\.(\d+)\.(\d+)/.exec(text)?.slice(1).map(Number) ?? null;
const atLeast = (found, needed) => (found[0] - needed[0] || found[1] - needed[1] || found[2] - needed[2]) >= 0;

/** uv and pnpm, held to the versions the repo's own files name. Node was checked by prepgate.cjs. */
async function checkTools() {
  const uvNeeded = numbers(/uv_build>=[\d.]+/.exec(readFileSync(path.join(ENGINE, "pyproject.toml"), "utf8"))[0]);
  const pnpmNeeded = numbers(readJson(path.join(WEB, "package.json")).packageManager);
  // From the repo's root, where no package.json asks pnpm to fetch another version of itself.
  const [uv, pnpm] = await Promise.all([runToEnd("uv", ["--version"], { env: installEnv() }), runToEnd("pnpm", ["--version"], { env: installEnv() })]);
  const wrong = [];
  const uvFound = uv.code === 0 ? numbers(uv.out) : null;
  if (!uvFound) wrong.push(`uv is missing. Install uv ${uvNeeded.join(".")} or later from docs.astral.sh/uv, then try again.`);
  else if (!atLeast(uvFound, uvNeeded)) wrong.push(`uv is too old. Update it to ${uvNeeded.join(".")} or later (docs.astral.sh/uv), then try again.`);
  const pnpmFound = pnpm.code === 0 ? numbers(pnpm.out) : null;
  const pnpmAdvice = `Install it with: npm install --global pnpm@${pnpmNeeded.join(".")}`;
  if (!pnpmFound) wrong.push(`pnpm is missing. ${pnpmAdvice}`);
  else if (pnpmFound[0] !== pnpmNeeded[0]) wrong.push(`PrepGate needs pnpm ${pnpmNeeded[0]}, and another version was found. ${pnpmAdvice}\nIf npm says the file already exists, Corepack looks after pnpm on this computer. Then use: corepack prepare pnpm@${pnpmNeeded.join(".")} --activate`);
  if (wrong.length > 0) throw new Stop(wrong.join("\n"));
  stopIfAsked();
}

/** WeasyPrint draws the evidence pack with Pango from the system. The engine loads it as it does for a pack. */
async function checkPdfLibrary() {
  const { code } = await runStep(enginePython, ["-I", "-m", "prepgate_engine.pack.library"]);
  if (code === 0) return;
  const mac = process.platform === "darwin";
  const packages = "libpango-1.0-0 libpangoft2-1.0-0 libharfbuzz-subset0";
  if (code === 3) throw new Stop(`The library that draws the PDF (Pango) is missing. Install it with: ${mac ? "brew install pango" : `sudo apt install ${packages}`}`);
  if (code === 4) {
    const chip = mac ? "\nOn a Mac with an Apple chip, Homebrew must be the one in /opt/homebrew: a library made for an Intel Mac does not load." : "";
    throw new Stop(`The library that draws the PDF (Pango) is on this computer, but it does not load. It, or a library it needs, is broken or of another kind. Install it again with: ${mac ? "brew reinstall pango" : `sudo apt install --reinstall ${packages}`}${chip}`);
  }
  throw new Stop("The part of the engine that draws the PDF does not start. This is not about Pango. To install the engine again, delete the folder engine/.venv and start PrepGate again.");
}

// --- What each step needs, looked up on the disk ---

/** uv compares the environment with the lockfile itself. Offline, and it changes nothing. */
const pythonReady = async (folder, python) => existsSync(python) && (await runStep("uv", ["sync", "--frozen", "--check", "--offline"], { cwd: folder })).ok;

/** pnpm keeps a copy of the lockfile it installed from. */
function webInstalled() {
  try {
    return readFileSync(path.join(WEB, "node_modules", ".pnpm", "lock.yaml")).equals(readFileSync(path.join(WEB, "pnpm-lock.yaml"))) && existsSync(path.join(WEB, "node_modules", "next", "package.json"));
  } catch {
    return false;
  }
}

/** Everything in web/ but what is made there, what only tests read, and prose. A new folder counts by itself. */
const NOT_BUILT = new Set(["node_modules", ".next", "tests", "next-env.d.ts", ".DS_Store"]);
const webHash = () => hashOf(WEB, ["."], (name, entry) => NOT_BUILT.has(name) || entry.name === ".DS_Store" || /\.(md|tsbuildinfo)$/.test(name));

/** The build is this source's when the note beside it says so, and names the build that is there. */
function webBuilt(hash) {
  const note = readJson(buildNote);
  return note !== null && note.source === hash && existsSync(buildId) && note.build === readFileSync(buildId, "utf8");
}

// --- The sample files (D75) ---

const synthHash = () => hashOf(SYNTH, ["pyproject.toml", "uv.lock", "src"], (_, entry) => entry.name === "__pycache__" || entry.name === ".DS_Store");
export const manifestOf = (name) => name.replace(/\.[a-z]+$/, ".manifest.json");

/** True when the folder holds the whole set, made by this generator, byte for byte as its manifests say. */
async function samplesReady(folder, hash) {
  if (readJson(path.join(folder, "made.json"))?.generator !== hash) return false;
  for (const name of SAMPLE_FILES) {
    const manifest = readJson(path.join(folder, manifestOf(name)));
    if (manifest === null) return false;
    for (const file of [manifest.file, ...manifest.side_files]) {
      if ((await sha256OfFile(path.join(folder, path.basename(file.name))).catch(() => null)) !== file.sha256) return false;
    }
  }
  return true;
}

/** Only names this step makes. A folder with anything else in it is a person's, and is left alone. */
function samplesAreOurs(folder) {
  try {
    if (!lstatSync(folder).isDirectory()) return false;
  } catch {
    return true;
  }
  const stems = SAMPLE_FILES.map((name) => name.replace(/\.[a-z]+$/, "."));
  return readdirSync(folder).every((name) => name === "made.json" || name === ".DS_Store" || stems.some((stem) => name.startsWith(stem)));
}

const MAKING = /^samples\.(?:making|old)\.(\d+)$/;

/** What a cut start left beside the samples. One whose process still runs is left alone. */
async function clearHalfMade(store) {
  for (const name of readdirSync(store)) {
    const pid = Number(MAKING.exec(name)?.[1] ?? 0);
    if (pid === 0) continue;
    try {
      if (pid !== process.pid) process.kill(pid, 0);
      else throw Object.assign(new Error(), { code: "ESRCH" });
    } catch (error) {
      if (error.code === "ESRCH") await rm(path.join(store, name), { recursive: true, force: true });
    }
  }
}

/** Written beside, then renamed: a half-made set never has the name the web app reads. */
async function makeSamples(store, hash) {
  const folder = path.join(store, SAMPLES_DIR);
  const making = path.join(store, `samples.making.${process.pid}`);
  const old = path.join(store, `samples.old.${process.pid}`);
  await mkdir(making, { mode: 0o700 });
  const { ok } = await runStep(synthPython, ["-I", "-m", "prepgate_synth", "build", "--set", "demo", "--out", making]);
  if (!ok) return false;
  for (const name of readdirSync(making)) await chmod(path.join(making, name), 0o600);
  writeFileSync(path.join(making, "made.json"), `${JSON.stringify({ schema: 1, generator: hash })}\n`, { mode: 0o600 });
  if (!(await samplesReady(making, hash))) return false;
  if (existsSync(folder)) await rename(folder, old);
  await rename(making, folder);
  await rm(old, { recursive: true, force: true });
  return true;
}

// --- The steps in order ---

const seconds = (since) => `${((Date.now() - since) / 1000).toFixed(0)} s`;

async function step(name, work, advice) {
  const began = Date.now();
  say(`  ${name}...`);
  if (!(await work())) throw new Stop(`This step failed: ${name}.\n${advice}`);
  say(`  Done in ${seconds(began)}.`);
}

const tryBy = (command) => `If it needs the internet, check the connection and try again. To see why it failed: ${command}`;

/** Makes the store folder, and sees that this user can write in it. */
async function openStore() {
  const store = storeFolder();
  try {
    await mkdir(store, { recursive: true, mode: 0o700 });
    accessSync(store, constants.R_OK | constants.W_OK | constants.X_OK);
    return store;
  } catch {
    const where = process.env.PREPGATE_HOME?.trim() ? "The folder PREPGATE_HOME names" : "The folder .local/prepgate";
    throw new Stop(`${where} cannot be used as the store. It is a file, or this user may not write there, or the disk is full. Nothing was started.`);
  }
}

/** Makes ready whatever is not. Returns the store folder. */
export async function makeReady() {
  if (REPO.includes("#")) throw new Stop("The path of the PrepGate folder has a # in it, and the web app cannot be built there. Rename or move the folder, then try again.");
  const store = await openStore();
  await checkTools();
  const source = webHash();
  const generator = synthHash();
  const [engineReady, synthReady] = await Promise.all([pythonReady(ENGINE, enginePython), pythonReady(SYNTH, synthPython)]);
  const built = webBuilt(source);
  const installed = webInstalled();
  const folder = path.join(store, SAMPLES_DIR);
  await clearHalfMade(store);
  const samples = await samplesReady(folder, generator);

  if (!existsSync(enginePython) || !existsSync(path.join(WEB, "node_modules"))) {
    say("First start: this needs the internet once and takes a few minutes. Later starts do not.");
  } else if (!engineReady || !synthReady || !installed || !built) {
    say("Something changed since the last start. This start updates it, and may need the internet.");
  }

  if (!engineReady) await step("Installing the engine", async () => (await runStep("uv", ["sync", "--frozen"], { cwd: ENGINE })).ok, tryBy("cd engine && uv sync --frozen"));
  await checkPdfLibrary();
  if (!synthReady) await step("Installing the sample generator", async () => (await runStep("uv", ["sync", "--frozen"], { cwd: SYNTH })).ok, tryBy("cd synth && uv sync --frozen"));
  // Also when only package.json changed: pnpm refuses one that does not fit its lockfile.
  if (!installed || !built) await step("Installing the web app", async () => (await runStep("pnpm", ["install", "--frozen-lockfile"], { cwd: WEB })).ok, tryBy("cd web && pnpm install --frozen-lockfile"));
  if (!built) {
    await step(
      "Building the web app",
      async () => {
        if (!(await runStep("pnpm", ["build"], { cwd: WEB })).ok) return false;
        // The hash from before the build: source edited meanwhile makes the next start build again.
        writeFileSync(buildNote, `${JSON.stringify({ source, build: readFileSync(buildId, "utf8") })}\n`);
        return true;
      },
      "To see why it failed: cd web && pnpm build",
    );
  }
  if (!samples) {
    if (samplesAreOurs(folder)) {
      await step("Making the sample files", () => makeSamples(store, generator), "Check that the disk has 200 MB free, then try again.");
    } else {
      say("  The samples folder in the store holds something PrepGate did not make, so it was left alone.");
      say("  Move it away and start again to get the sample files. PrepGate works without them.");
    }
  }
  return store;
}

/** `./prepgate prepare`: everything but the start. For a laptop that is about to go offline. */
export async function prepare() {
  listenForStop();
  await makeReady();
  say("PrepGate is ready to start. It needs no network from here on: ./prepgate");
  return 0;
}

