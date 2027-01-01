// Shared by the commands of `./prepgate`. No package is used here: this runs before any is installed.
import { spawn } from "node:child_process";
import { createHash } from "node:crypto";
import { createReadStream, readdirSync, readFileSync, readlinkSync } from "node:fs";
import path from "node:path";
import { fileURLToPath } from "node:url";

export const REPO = path.resolve(path.dirname(fileURLToPath(import.meta.url)), "..");
export const ENGINE = path.join(REPO, "engine");
export const SYNTH = path.join(REPO, "synth");
export const WEB = path.join(REPO, "web");
export const CONFIG = path.join(REPO, "config");

/** The two sample files, by the name of the set prepgate-synth writes. The web app knows the same two. */
export const SAMPLES_DIR = "samples";
export const SAMPLE_FILES = ["nbfc_retail_100k.csv", "psb_mis_extract.xlsx"];

/** Something a person can put right. The text is a fixed sentence, shown as it is. */
export class Stop extends Error {}

export const say = (line = "") => process.stdout.write(`${line}\n`);

/** The local store: PREPGATE_HOME, else .local/prepgate in the repo. The engine takes an absolute path only. */
export function storeFolder(env = process.env) {
  const given = env.PREPGATE_HOME?.trim();
  if (!given) return path.join(REPO, ".local", "prepgate");
  if (!path.isAbsolute(given)) throw new Stop("PREPGATE_HOME must be a full path that starts with /. Nothing was started.");
  return path.resolve(given);
}

// The person's shell reaches no program by itself. A proxy setting sent the web app's calls to the
// engine out to a proxy, and PYTHONPATH made the engine load another's module (fix round 1, item 7).
// So each program gets the names below, and what its own caller adds. Nothing else.
const RUN = ["PATH", "HOME", "USER", "LOGNAME", "TMPDIR", "LANG", "LC_ALL", "LC_CTYPE", "TZ"];
// uv and pnpm may need a proxy or a company certificate to download, and to find their own files.
const PROXY = ["HTTP_PROXY", "HTTPS_PROXY", "ALL_PROXY", "NO_PROXY"];
const INSTALL = [...PROXY, ...PROXY.map((name) => name.toLowerCase()), "SSL_CERT_FILE", "SSL_CERT_DIR", "NODE_EXTRA_CA_CERTS", "UV_CACHE_DIR", "UV_PYTHON_INSTALL_DIR", "UV_NATIVE_TLS", "PNPM_HOME", "COREPACK_HOME", "VOLTA_HOME", "XDG_CACHE_HOME", "XDG_DATA_HOME", "XDG_CONFIG_HOME"];

const pick = (names, more) => ({ ...Object.fromEntries(names.filter((name) => process.env[name] !== undefined).map((name) => [name, process.env[name]])), NEXT_TELEMETRY_DISABLED: "1", ...more });
/** For what PrepGate runs: the engine, the web app, the generator, the comparison. */
export const runEnv = (more = {}) => pick(RUN, more);
/** For uv and pnpm only. */
export const installEnv = () => pick([...RUN, ...INSTALL]);

/** Runs a program to its end and gives its exit code and output. Null code: it could not be run, or was killed. */
export function runToEnd(command, args, { cwd = REPO, env = runEnv(), onStart } = {}) {
  return new Promise((resolve) => {
    let out = "";
    // A group of its own: Ctrl-C reaches this command only, and it then ends the whole group.
    const child = spawn(command, args, { cwd, env, stdio: ["ignore", "pipe", "pipe"], detached: true });
    onStart?.(child);
    child.stdout.on("data", (data) => (out += data));
    child.stderr.resume();
    child.on("error", () => resolve({ code: null, out: "" }));
    child.on("close", (code) => resolve({ code, out }));
  });
}

/** One hash over every file below the given places: names and bytes. A link counts by where it points. */
export function hashOf(root, places, skip = () => false) {
  const hash = createHash("sha256");
  const walk = (at) => {
    const full = path.join(root, at);
    const entries = readdirSync(full, { withFileTypes: true }).sort((a, b) => (a.name < b.name ? -1 : 1));
    for (const entry of entries) {
      const name = path.join(at, entry.name);
      if (skip(name, entry)) continue;
      if (entry.isDirectory()) walk(name);
      else add(name, entry.isSymbolicLink() ? readlinkSync(path.join(root, name)) : readFileSync(path.join(root, name)));
    }
  };
  const add = (name, bytes) => hash.update(JSON.stringify([name, bytes.length])).update(bytes);
  for (const place of places) {
    try {
      add(place, readFileSync(path.join(root, place)));
    } catch (error) {
      if (error.code === "EISDIR") walk(place);
      else if (error.code === "ENOENT") add(place, "none");
      else throw error;
    }
  }
  return hash.digest("hex");
}

export async function sha256OfFile(file) {
  const hash = createHash("sha256");
  for await (const chunk of createReadStream(file)) hash.update(chunk);
  return hash.digest("hex");
}

export function readJson(file) {
  try {
    return JSON.parse(readFileSync(file, "utf8"));
  } catch {
    return null;
  }
}
