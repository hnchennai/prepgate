// `./prepgate`: starts the engine and the web app, waits until both answer, and stops both together.
import { spawn } from "node:child_process";
import http from "node:http";
import net from "node:net";
import path from "node:path";
import { CONFIG, ENGINE, runEnv, say, Stop, storeFolder, WEB } from "./common.mjs";
import { enginePython, makeReady } from "./prepare.mjs";
import { forgetStarted, leftRunning, noteStarted } from "./running.mjs";
import { listenForStop, onStop, stopAsked, stopIfAsked } from "./stopping.mjs";

const HOST = "127.0.0.1";
// The web app holds no work of its own: it is ended if it has not stopped by then. The engine is
// never ended by force and has no time limit here: it finishes the deletions it began, however long
// they take. Only its own rule for a job that never started a step (60 seconds) ends anything.
const WEB_STOP_MS = 10_000;
const SAY_WAITING_MS = 15_000;

/** True when something answers on the port, or it cannot be listened on. Whatever it is, it is left alone. */
async function portTaken(port) {
  const answers = await new Promise((resolve) => {
    const socket = net.connect({ host: HOST, port });
    socket.once("connect", () => {
      socket.destroy();
      resolve(true);
    });
    socket.once("error", () => resolve(false));
  });
  if (answers) return true;
  return new Promise((resolve) => {
    const server = net.createServer();
    server.once("error", () => resolve(true));
    server.listen({ host: HOST, port, exclusive: true }, () => server.close(() => resolve(false)));
  });
}

const FLAGS = { web: "--port", engine: "--engine-port" };

/** The command to type instead, with every flag the person gave: a free port for the one taken. */
async function takenSentence(which, ports, given) {
  const used = { ...ports };
  const flags = new Set(given);
  for (const each of ["web", "engine"]) {
    if (!(await portTaken(ports[each]))) continue;
    flags.add(each);
    let next = ports[each];
    do next = next < 65535 ? next + 1 : 1024;
    while (Object.values(used).includes(next) || (await portTaken(next)));
    used[each] = next;
  }
  const command = ["web", "engine"].filter((each) => flags.has(each)).map((each) => ` ${FLAGS[each]} ${used[each]}`);
  return `Port ${ports[which]} is taken by another program, or by a PrepGate that still runs. It was left alone. Stop it, or use another port: ./prepgate${command.join("")}`;
}

/** The programs of an earlier start from this store that still run. They are named, never stopped. */
function refuseWhileOneRuns(store) {
  const left = leftRunning(store);
  if (left === null) return;
  if (left.command) throw new Stop("PrepGate already runs on this store. To stop it, press Ctrl-C in the terminal where you started it.");
  throw new Stop(`An earlier start of PrepGate was ended by force, and what it started still runs. It was left alone. To stop it, type: kill ${left.pids.join(" ")}\nThen start PrepGate again.`);
}

/** A child with its own session, so Ctrl-C in the terminal reaches this command only, once. */
function launch(name, command, args, options) {
  const child = spawn(command, args, { ...options, stdio: ["ignore", "ignore", "pipe"], detached: true });
  // What the engine and the web app write is not shown: it can hold a path. Only a code is read.
  let tail = "";
  child.stderr.setEncoding("utf8");
  child.stderr.on("data", (text) => (tail = (tail + text).slice(-4096)));
  const program = { name, child, running: true, code: null, signal: null, tail: () => tail };
  program.ended = new Promise((resolve) => {
    const end = (code, signal = null) => {
      program.running = false;
      program.code = code;
      program.signal = signal;
      resolve(program);
    };
    child.once("error", () => end(null));
    child.once("exit", end);
  });
  return program;
}

const signal = (program, name) => {
  if (program.running && program.child.pid) program.child.kill(name);
};

/** One GET. True for a 200 whose body the caller accepts. */
function answers(port, pathname, accept) {
  return new Promise((resolve) => {
    const request = http.get({ host: HOST, port, path: pathname, timeout: 5_000, agent: false }, (response) => {
      let body = "";
      response.setEncoding("utf8");
      response.on("data", (text) => (body += text));
      response.on("end", () => resolve(response.statusCode === 200 && accept(body)));
      response.on("error", () => resolve(false));
    });
    request.on("timeout", () => request.destroy());
    request.on("error", () => resolve(false));
  });
}

const pause = (ms) => new Promise((resolve) => setTimeout(resolve, ms));

/** Waits until the program answers. False when it ended first, or a stop was asked for. */
async function comesUp(program, port, pathname, accept) {
  const began = Date.now();
  let said = false;
  while (program.running && !stopAsked()) {
    if (await answers(port, pathname, accept)) return program.running && !stopAsked();
    if (!said && Date.now() - began > SAY_WAITING_MS) {
      said = true;
      say(program.name === "engine" ? "  Still waiting. The engine may be finishing deletions from the last time." : "  Still waiting for the web app.");
    }
    await Promise.race([pause(100), program.ended]);
  }
  return false;
}

const ENDED = {
  SERVER_PORT_UNAVAILABLE: "Its port was taken by another program.",
  SERVER_HOME_IN_USE: "Another PrepGate uses this store. Stop that one first.",
};

/** Why a program ended, from the code it gave. Never its own text. */
function whyEnded(program) {
  if (program.name === "web app") return program.tail().includes("EADDRINUSE") ? ENDED.SERVER_PORT_UNAVAILABLE : "Start PrepGate again. If it ends again, run it by hand as web/README.md says, to see why.";
  const code = [...program.tail().matchAll(/failed \[([A-Z][A-Z0-9_]{0,63})\]/g)].at(-1)?.[1];
  if (code && ENDED[code]) return ENDED[code];
  return `${code ? `Its code is ${code}. ` : ""}Start PrepGate again: the engine finishes what was left.`;
}

/** Asks both to stop, once each, and waits for both. True when the engine ended its own way. */
async function stopBoth(engine, web) {
  const engineRan = engine.running;
  signal(web, "SIGTERM");
  signal(engine, "SIGTERM");
  const force = setTimeout(() => signal(web, "SIGKILL"), WEB_STOP_MS);
  const waiting = setTimeout(() => say("Still stopping. The engine is finishing a deletion. Please wait."), SAY_WAITING_MS);
  await Promise.all([engine.ended, web.ended]);
  clearTimeout(force);
  clearTimeout(waiting);
  // Ended by the signal itself: it came before the engine listened for one, so nothing was begun.
  return !engineRan || engine.code === 0 || engine.signal === "SIGTERM";
}

export async function start(ports, given = []) {
  listenForStop();
  refuseWhileOneRuns(storeFolder());
  // Before anything slow: a person should not wait for a build to be told this.
  if (await portTaken(ports.web)) throw new Stop(await takenSentence("web", ports, given));
  if (await portTaken(ports.engine)) throw new Stop(await takenSentence("engine", ports, given));

  const store = await makeReady();
  stopIfAsked();

  const webOrigin = `http://${HOST}:${ports.web}`;
  say("  Starting the engine and the web app...");
  // Where the masking key is, for the engine alone.
  const keys = Object.fromEntries(["PREPGATE_KEY_DIR", "PREPGATE_WORKSPACE_KEY_LOCAL"].filter((name) => process.env[name] !== undefined).map((name) => [name, process.env[name]]));
  // -I: no module from the current folder, PYTHONPATH or the person's own packages.
  const engine = launch("engine", enginePython, ["-I", "-m", "prepgate_engine", "serve", "--home", store, "--config", CONFIG, "--port", String(ports.engine), "--web-origin", webOrigin], { cwd: ENGINE, env: runEnv(keys) });
  const env = runEnv({ PREPGATE_HOME: store, PREPGATE_ENGINE_URL: `http://${HOST}:${ports.engine}` });
  const next = path.join(WEB, "node_modules", "next", "dist", "bin", "next");
  const web = launch("web app", process.execPath, [next, "start", "--hostname", HOST, "--port", String(ports.web)], { cwd: WEB, env });

  let stopped = null;
  const stop = () => (stopped ??= stopBoth(engine, web));
  onStop((times) => {
    if (times > 1) say("Still stopping. The engine finishes a deletion it has begun.");
    else say("\nStopping...");
    void stop();
  });

  try {
    noteStarted(store, { engine: engine.child.pid, web: web.child.pid });
    // Side by side. If one ends first, the other's wait is cut by the stop below.
    const bothUp = Promise.all([
      comesUp(engine, ports.engine, "/health", (body) => body.includes('"engine_version"')),
      comesUp(web, ports.web, "/", () => true),
    ]).then((up) => up.every(Boolean));
    if ((await Promise.race([bothUp, engine.ended.then(() => false), web.ended.then(() => false)])) && !stopAsked()) {
      say(`\nPrepGate is running. Open ${webOrigin}`);
      say(`The store is ${store}`);
      say("Press Ctrl-C to stop.");
    }
    const first = await Promise.race([engine.ended, web.ended]);
    if (stopAsked()) {
      const clean = await stop();
      say(clean ? "Stopped." : "Stopped. The engine did not finish. Start PrepGate again: it finishes what was left.");
      return clean ? 0 : 1;
    }
    const other = first === engine ? web : engine;
    process.stderr.write(`The ${first.name} ended, so the ${other.name} is stopped too. ${whyEnded(first)}\n`);
    await stop();
    return 1;
  } finally {
    // Whatever went wrong above, nothing this command started is left running.
    await stop();
    forgetStarted(store);
  }
}
