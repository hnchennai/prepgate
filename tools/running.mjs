// What a start left running, for the next start to name. A start command that is killed cannot stop
// its two programs, and they have sessions of their own. The note holds process numbers and the time
// each began. A number is used again by the system, so a program is only taken for ours when both fit.
import { execFileSync } from "node:child_process";
import { rmSync, writeFileSync } from "node:fs";
import path from "node:path";
import { readJson, runEnv } from "./common.mjs";

const noteOf = (store) => path.join(store, "started.json");

/** When the process began, as the system writes it. Null when there is none. */
function beganAt(pid) {
  if (!Number.isInteger(pid) || pid < 2) return null;
  try {
    return execFileSync("ps", ["-o", "lstart=", "-p", String(pid)], { env: runEnv({ LC_ALL: "C" }), stdio: ["ignore", "pipe", "ignore"] }).toString().trim() || null;
  } catch {
    return null;
  }
}

const marked = (pid) => ({ pid, began: beganAt(pid) });
const still = (entry) => typeof entry?.began === "string" && beganAt(entry.pid) === entry.began;

/** Written once both are started. Without it a later start only knows that a port is taken. */
export function noteStarted(store, { engine, web }) {
  try {
    writeFileSync(noteOf(store), `${JSON.stringify({ schema: 1, command: marked(process.pid), engine: marked(engine), web: marked(web) })}\n`, { mode: 0o600 });
  } catch {
    // PrepGate runs without the note.
  }
}

export const forgetStarted = (store) => rmSync(noteOf(store), { force: true });

/** `command`: the start command itself still runs. `pids`: the programs that do. Null when none does. */
export function leftRunning(store) {
  const note = readJson(noteOf(store));
  if (note?.schema !== 1) return null;
  const pids = [note.engine, note.web].filter(still).map((entry) => entry.pid);
  const command = still(note.command);
  return command || pids.length > 0 ? { command, pids } : null;
}
